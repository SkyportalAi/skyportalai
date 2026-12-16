"""The script that starts the Claude Code plugin's server, on a stand-in machine with no uv unless a test adds one."""

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import anyio
import pytest
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters
from mcp_helpers import list_tools, make_server

WINDOWS = os.name == "nt"
POSIX_ONLY = pytest.mark.skipif(WINDOWS, reason="tests the sh script")
WINDOWS_ONLY = pytest.mark.skipif(not WINDOWS, reason="tests the .cmd script")

PLUGIN = Path(__file__).resolve().parent.parent / "plugin"
STARTER = "skyportalai-mcp.cmd" if WINDOWS else "skyportalai-mcp"
UV = "uv.exe" if WINDOWS else "uv"
UV_RELEASES = "https://github.com/astral-sh/uv/releases/download"
MANUAL = "https://docs.astral.sh/uv/getting-started/installation/"
# What the script uses, and what the launcher uv writes for the server does.
TOOLS = ("uname", "sed", "mkdir", "mktemp", "curl", "sha256sum", "shasum", "cut", "tar", "gzip", "mv", "rm",
         "dirname", "realpath")
BUILDS = ("aarch64-apple-darwin", "x86_64-apple-darwin", "x86_64-unknown-linux-musl", "aarch64-unknown-linux-musl")
SERVER = ["tool", "run", "--no-build", "--python", ">=3.11,<3.15", "--from", "skyportalai[mcp]==9.8.7",
          "skyportalai-mcp"]

# Knows every word but the one in a file called "old" beside it, notes how it was called, and stands in for the server
# by sending its input back.
FAKE_UV = """
import json, os, sys
uv, *args = sys.argv[1:]
old = os.path.join(os.path.dirname(uv), "old")
if os.path.exists(old) and open(old).read() in args:
    sys.exit(2)
if "--help" in args:
    sys.exit(0)
with open(os.environ["FAKE_UV_LOG"], "a", encoding="utf-8") as log:
    env = {name: value for name, value in os.environ.items() if name.startswith("UV_")}
    log.write(json.dumps({"uv": uv, "args": args, "env": env}) + "\\n")
sys.stdout.write(sys.stdin.read())
sys.exit(int(os.environ.get("FAKE_UV_EXIT", "0")))
"""

# Windows only starts an .exe by that name, so there FAKE_UV runs inside one.
FAKE_UV_EXE = """
using System.Diagnostics;
class Uv {
    static int Main(string[] args) {
        string line = "-I \\"" + @"SCRIPT" + "\\" \\"" + Process.GetCurrentProcess().MainModule.FileName + "\\"";
        foreach (string arg in args) line += " \\"" + arg + "\\"";
        Process python = Process.Start(new ProcessStartInfo(@"PYTHON", line) { UseShellExecute = false });
        python.WaitForExit();
        return python.ExitCode;
    }
}
"""


@pytest.fixture(scope="session")
def fake_uv(tmp_path_factory) -> bytes:
    folder = tmp_path_factory.mktemp("uv")
    script = folder / "fake_uv.py"
    script.write_text(FAKE_UV, encoding="utf-8")
    if not WINDOWS:
        return f'#!/bin/sh\nexec "{sys.executable}" -I "{script}" "$0" "$@"\n'.encode()
    source = FAKE_UV_EXE.replace("SCRIPT", str(script)).replace("PYTHON", sys.executable)
    (folder / "uv.cs").write_text(source, encoding="utf-8")
    compiler = Path(os.environ["SystemRoot"], "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe")
    subprocess.run([compiler, "/nologo", "uv.cs"], cwd=folder, check=True)
    return (folder / "uv.exe").read_bytes()


def pack(uv: bytes) -> bytes:
    """The archive uv's releases have for this system, good for every processor."""
    packed = io.BytesIO()
    if WINDOWS:
        with zipfile.ZipFile(packed, "w") as archive:
            for name in ("uv.exe", "uvw.exe", "uvx.exe"):
                archive.writestr(name, uv)
        return packed.getvalue()
    with tarfile.open(fileobj=packed, mode="w:gz") as archive:
        for build in BUILDS:
            entry = tarfile.TarInfo(f"uv-{build}/uv")
            entry.mode, entry.size = 0o755, len(uv)
            archive.addfile(entry, io.BytesIO(uv))
    return packed.getvalue()


class Releases:
    """uv's GitHub releases, served by this machine. `trouble` is what goes wrong with the next downloads."""

    def __init__(self, archive: bytes):
        self.archive = archive
        self.requests: list[str] = []
        self.trouble: str | None = None
        self.meeting: threading.Barrier | None = None
        releases = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                releases.requests.append(self.path)
                turn = releases.meeting.wait(timeout=20) if releases.meeting else None
                if releases.trouble == "missing":
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(releases.archive)))
                self.end_headers()
                start = releases.archive[:100]
                body = {"changed": releases.archive[::-1], "cut": start, "stalled": start}
                body = body.get(releases.trouble, releases.archive)
                if releases.meeting:
                    # One download begins when the other is about to end: if they shared a file, both would be ruined.
                    time.sleep(turn / 2)
                    split = 1 if turn else -1
                    self.wfile.write(body[:split])
                    body = body[split:]
                    time.sleep(1)
                self.wfile.write(body)
                if releases.trouble == "stalled":
                    with suppress(ConnectionError):
                        self.connection.recv(1)  # waits for the script to give up

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


class Machine:
    """A person's computer with the plugin installed, in a home folder whose name has a space and an accent."""

    def __init__(self, tmp_path: Path, uv: bytes | None = None, version: str = "9.8.7"):
        """Without a stand-in `uv`, the plugin downloads the real one."""
        self.uv = uv
        self.home = tmp_path / "João Silva"
        self.data = self.home / "data"
        self.project = tmp_path / "project"
        self.project.mkdir()
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        for tool in () if WINDOWS else TOOLS:
            if found := shutil.which(tool):
                (self.bin / tool).symlink_to(found)
        self.log = tmp_path / "uv.log"
        self.releases = Releases(pack(uv)) if uv else None
        self.plugin = self.home / "plugin"
        self._install_plugin(version)

    def _install_plugin(self, version: str) -> None:
        """Copy the plugin as `version`, blind to the uv of Homebrew and of /usr/local, and with a stand-in uv,
        downloading it from this machine."""
        root = self.plugin
        (root / ".claude-plugin").mkdir(parents=True)
        manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        text = json.dumps(manifest | {"version": version}, indent=2)
        (root / ".claude-plugin" / "plugin.json").write_text(text, encoding="utf-8")
        shutil.copytree(PLUGIN / "scripts", root / "scripts")
        for path in (root / "scripts").iterdir():
            script = path.read_bytes().decode()
            assert script.count(UV_RELEASES) == 1
            if self.releases:
                checksum = hashlib.sha256(self.releases.archive).hexdigest()
                script = re.sub(r"\b[0-9a-f]{64}\b", checksum, script.replace(UV_RELEASES, self.releases.url))
            script = script.replace("/usr/local/bin", "/none").replace("/opt/homebrew/bin", "/none")
            path.write_bytes(script.encode())

    def add_uv(self, folder: Path, name: str = UV) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        uv = folder / name
        uv.write_bytes(self.uv)
        uv.chmod(0o755)
        return uv

    def replace_uname(self, answer: str) -> None:
        (self.bin / "uname").unlink()
        (self.bin / "uname").write_text(f'#!/bin/sh\necho "{answer}"\n', encoding="utf-8")
        (self.bin / "uname").chmod(0o755)

    def env(self, **extra: str) -> dict[str, str]:
        """The variables a program started on this machine sees."""
        # What every Windows has: without PATHEXT, PowerShell opens a .cmd in a window of its own.
        windows = {name: os.environ[name] for name in ("SystemRoot", "ComSpec", "PATHEXT")} if WINDOWS else {}
        path = [str(self.bin), *([os.path.join(windows["SystemRoot"], "System32")] if WINDOWS else [])]
        return {"HOME": str(self.home), "USERPROFILE": str(self.home), "APPDATA": str(self.home / "Roaming"),
                "LOCALAPPDATA": str(self.home / "Local"), "PATH": os.pathsep.join(path),
                "CLAUDE_PLUGIN_DATA": str(self.data), "FAKE_UV_LOG": str(self.log), **windows} | extra

    def run(self, command: list, **env: str) -> subprocess.CompletedProcess:
        """Run `command` from the project's folder with "ping" where the MCP messages go, as Claude Code does."""
        return subprocess.run(command, cwd=self.project, input="ping", env=self.env(**env), capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=60, check=False)

    def start(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        return self.run([self.plugin / "scripts" / STARTER, *args], **env)

    @property
    def private_uv(self) -> Path:
        uv, = self.data.glob(f"uv-*/{UV}")
        return uv

    @property
    def runs(self) -> list[dict]:
        """How uv was asked to start the server, one entry per time."""
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def machine(tmp_path, fake_uv):
    made = Machine(tmp_path, fake_uv)
    yield made
    made.releases.server.shutdown()


def test_uses_the_machines_uv(machine):
    uv = machine.add_uv(machine.bin)
    out = machine.start()
    assert (out.returncode, out.stdout) == (0, "ping")
    assert machine.runs == [{"uv": str(uv), "args": SERVER, "env": {}}]
    assert machine.releases.requests == []
    assert not machine.data.exists()


def test_finds_a_uv_outside_the_path(machine):
    uv = machine.add_uv(machine.home / ".local" / "bin")
    assert machine.start().stdout == "ping"
    assert [run["uv"] for run in machine.runs] == [str(uv)]
    assert machine.releases.requests == []


def test_downloads_its_own_uv_once(machine):
    starts = [machine.start(), machine.start()]
    assert [(out.returncode, out.stdout) for out in starts] == [(0, "ping")] * 2
    assert len(machine.releases.requests) == 1
    env = {"UV_CACHE_DIR": str(machine.data / "cache"), "UV_PYTHON_INSTALL_DIR": str(machine.data / "python"),
           "UV_TOOL_DIR": str(machine.data / "tools"), "UV_PYTHON_PREFERENCE": "only-managed"}
    assert machine.runs == [{"uv": str(machine.private_uv), "args": SERVER, "env": env}] * 2
    assert list(machine.data.iterdir()) == [machine.private_uv.parent]


# uv has --no-build since 0.2.12 and --python-preference since 0.2.22, the first one that downloads the right Python.
@pytest.mark.parametrize("unknown", ["tool", "--no-build", "--python-preference"])
def test_ignores_a_uv_too_old_to_run_the_server(machine, unknown):
    machine.add_uv(machine.bin)
    (machine.bin / "old").write_text(unknown, encoding="utf-8")
    assert machine.start().stdout == "ping"
    assert [run["uv"] for run in machine.runs] == [str(machine.private_uv)]


@pytest.mark.parametrize("trouble, reason", [
    ("missing", "could not download uv"), ("cut", "could not download uv"), ("stalled", "could not download uv"),
    ("changed", "does not match its checksum")])
def test_a_bad_download_never_runs(machine, trouble, reason):
    starter = machine.plugin / "scripts" / STARTER
    # A stalled download then fails in 3 s.
    starter.write_bytes(starter.read_bytes().replace(b"--speed-time 5", b"--speed-time 1"))
    machine.releases.trouble = trouble
    out = machine.start()
    assert out.returncode != 0
    assert out.stdout == ""
    assert reason in out.stderr
    assert MANUAL in out.stderr
    assert machine.runs == []
    assert list(machine.data.iterdir()) == []
    machine.releases.trouble = None
    assert machine.start().stdout == "ping"


def test_two_sessions_can_start_at_once(machine):
    machine.releases.meeting = threading.Barrier(2)
    with ThreadPoolExecutor(2) as pool:
        starts = list(pool.map(lambda _: machine.start(), range(2)))
    assert [(out.returncode, out.stdout) for out in starts] == [(0, "ping")] * 2
    assert len(machine.releases.requests) == 2
    assert list(machine.data.iterdir()) == [machine.private_uv.parent]


def test_clears_what_earlier_starts_left(machine):
    machine.add_uv(machine.data / "fetch.abc123")
    machine.add_uv(machine.data / "uv-0.0.1")
    assert machine.start().stdout == "ping"
    assert list(machine.data.iterdir()) == [machine.private_uv.parent]


def test_prepare_prints_ready(machine):
    folder = machine.data.as_posix()
    out = machine.start("--prepare", folder, CLAUDE_PLUGIN_DATA="")
    assert (out.returncode, out.stdout) == (0, "ready\n")
    assert [(run["uv"], run["args"]) for run in machine.runs] == [(str(machine.private_uv), SERVER)]


def test_prepare_fails_with_the_server(machine):
    machine.add_uv(machine.bin)
    out = machine.start("--prepare", str(machine.data), FAKE_UV_EXIT="3")
    assert (out.returncode, out.stdout) == (3, "")


def test_says_when_there_is_nowhere_to_put_uv(machine):
    out = machine.start(CLAUDE_PLUGIN_DATA="")
    assert out.returncode != 0
    assert "cannot write to" in out.stderr
    assert machine.releases.requests == []


@POSIX_ONLY
def test_downloads_with_wget_when_there_is_no_curl(machine):
    if shutil.which("wget") is None:
        pytest.skip("needs wget")
    (machine.bin / "curl").unlink()
    (machine.bin / "wget").symlink_to(shutil.which("wget"))
    assert machine.start().stdout == "ping"


@POSIX_ONLY
@pytest.mark.parametrize("system, build", [
    ("Darwin arm64", "aarch64-apple-darwin"), ("Darwin x86_64", "x86_64-apple-darwin"),
    ("Linux x86_64", "x86_64-unknown-linux-musl"), ("Linux aarch64", "aarch64-unknown-linux-musl")])
def test_each_system_gets_its_own_uv(machine, system, build):
    machine.replace_uname(system)
    assert machine.start().stdout == "ping"
    path, = machine.releases.requests
    assert path.endswith(f"/uv-{build}.tar.gz")


@POSIX_ONLY
def test_a_system_without_a_uv_build_gets_the_manual_way(machine):
    machine.replace_uname("FreeBSD amd64")
    out = machine.start()
    assert out.returncode != 0
    assert "FreeBSD amd64" in out.stderr
    assert MANUAL in out.stderr
    assert machine.releases.requests == []


@WINDOWS_ONLY
@pytest.mark.parametrize("processor, build", [
    ("AMD64", "x86_64-pc-windows-msvc"), ("ARM64", "aarch64-pc-windows-msvc")])
def test_each_windows_processor_gets_its_own_uv(machine, processor, build):
    seen = machine.run([os.environ["ComSpec"], "/d", "/c", "echo", "%PROCESSOR_ARCHITECTURE%"],
                       PROCESSOR_ARCHITECTURE=processor).stdout.strip()
    if seen != processor:
        pytest.skip(f"this Windows tells cmd.exe the processor is {seen}, whatever it is handed")
    assert machine.start(PROCESSOR_ARCHITECTURE=processor).stdout == "ping"
    path, = machine.releases.requests
    assert path.endswith(f"/uv-{build}.zip")


@WINDOWS_ONLY
def test_programs_planted_in_the_project_never_run(machine):
    for name in ("uv.exe", "curl.exe", "certutil.exe", "findstr.exe", "tar.exe"):
        machine.add_uv(machine.project, name)
    assert machine.start().stdout == "ping"
    assert [run["uv"] for run in machine.runs] == [str(machine.private_uv)]


def test_the_plugins_server_is_this_script(machine):
    server = json.loads((PLUGIN / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["skyportalai"]
    command = server["command"].replace("${CLAUDE_PLUGIN_ROOT}", machine.plugin.as_posix())
    out = machine.run([shutil.which(command), *server.get("args", [])])
    assert (out.returncode, out.stdout) == (0, "ping")
    assert [run["args"] for run in machine.runs] == [SERVER]


@pytest.mark.parametrize("shell", ["bash", "powershell"])
def test_the_setup_skills_command_finishes_the_installation(machine, shell):
    text = (PLUGIN / "skills" / "setup" / "SKILL.md").read_text(encoding="utf-8")
    commands = dict(zip(["bash", "powershell"], re.findall("`([^`]+ --prepare [^`]+)`", text), strict=True))
    if not WINDOWS:
        if shell == "powershell":
            pytest.skip("macOS and Linux have Bash")
        start = ["/bin/sh", "-c"]
    elif shell == "powershell":
        start = [shutil.which("powershell"), "-NoProfile", "-NonInteractive", "-Command"]
    else:
        start = [Path(os.environ["ProgramFiles"], "Git", "bin", "bash.exe"), "-c"]
        if not start[0].exists():
            pytest.skip("needs Git Bash")
    command = commands[shell].replace("${CLAUDE_PLUGIN_ROOT}", machine.plugin.as_posix())
    command = command.replace("${CLAUDE_PLUGIN_DATA}", machine.data.as_posix())
    out = machine.run([*start, command], CLAUDE_PLUGIN_DATA="")
    assert (out.returncode, out.stdout) == (0, "ready\n")
    assert [run["uv"] for run in machine.runs] == [str(machine.private_uv)]


def test_the_windows_script_has_windows_line_endings():
    """cmd.exe can miss a label in a file without them."""
    lines = (PLUGIN / "scripts" / "skyportalai-mcp.cmd").read_bytes().splitlines(keepends=True)
    assert all(line.endswith(b"\r\n") for line in lines)


WHEELS = os.environ.get("PLUGIN_STARTER_WHEELS")


@pytest.mark.skipif(not WHEELS, reason="downloads uv, Python and packages: set PLUGIN_STARTER_WHEELS to a built wheel")
@pytest.mark.parametrize("has_uv", [False, True], ids=["without uv", "with uv"])
@pytest.mark.anyio
async def test_a_clean_machine_gets_a_server_that_answers(tmp_path, has_uv):
    # CI builds the wheel with a local version, which PyPI never has, so uv cannot take PyPI's in its place.
    wheels = Path(WHEELS).resolve()
    wheel, = wheels.glob("skyportalai-*.whl")
    machine = Machine(tmp_path, version=wheel.name.split("-")[1])
    env = machine.env(UV_FIND_LINKS=str(wheels), SKYPORTALAI_CREDENTIALS_PATH=str(tmp_path / "credentials.json"))
    if has_uv:
        uv = shutil.which("uv")
        assert uv, "this machine's uv stands in for the person's"
        shutil.copy(uv, machine.bin)
        if not WINDOWS:
            # Brings the system's Python into view. Apple's is 3.9, too old for the server.
            env["PATH"] += ":/usr/bin:/bin"
    server = StdioServerParameters(command=str(machine.plugin / "scripts" / STARTER), cwd=machine.project, env=env)
    started = time.monotonic()
    with anyio.fail_after(300):
        async with Client(server, raise_exceptions=True) as client:
            tools = (await client.list_tools()).tools
    print(f"\nThe server answered {time.monotonic() - started:.1f} s after the first start.")
    assert [tool.model_dump() for tool in tools] == [tool.model_dump() for tool in await list_tools(make_server())]
    if has_uv:
        assert not machine.data.exists()
    else:
        assert {path.name for path in machine.home.iterdir()} == {"data", "plugin"}
