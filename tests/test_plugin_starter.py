"""The script the Claude Code plugin starts its server with, on a stand-in machine that has no uv unless a test adds one."""

import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tarfile
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent / "plugin"
UV_RELEASES = "https://github.com/astral-sh/uv/releases/download"
MANUAL = "https://docs.astral.sh/uv/getting-started/installation/"
UNIX_TOOLS = ("uname sed mkdir mktemp curl sha256sum shasum cut tar gzip mv rm").split()
BUILDS = ("aarch64-apple-darwin", "x86_64-apple-darwin", "x86_64-unknown-linux-musl", "aarch64-unknown-linux-musl")

# Accepts our command like a real uv, notes how it was called, and stands in for the server by sending its input back.
FAKE_UV = """
import json, os, sys
uv, *args = sys.argv[1:]
if "--help" in args:
    sys.exit(0)
with open(os.environ["FAKE_UV_LOG"], "a", encoding="utf-8") as log:
    env = {name: value for name, value in os.environ.items() if name.startswith("UV_")}
    log.write(json.dumps({"uv": uv, "args": args, "env": env}) + "\\n")
sys.stdout.write(sys.stdin.read())
sys.exit(int(os.environ.get("FAKE_UV_EXIT", "0")))
"""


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
                if releases.meeting:
                    releases.meeting.wait(timeout=20)
                if releases.trouble == "missing":
                    return self.send_error(404)
                self.send_response(200)
                self.send_header("Content-Length", str(len(releases.archive)))
                self.end_headers()
                body = {"changed": releases.archive[::-1], "cut": releases.archive[:100]}
                self.wfile.write(body.get(releases.trouble, releases.archive))

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


class Machine:
    """A person's computer with the plugin installed, in a home folder whose name has a space and an accent."""

    def __init__(self, tmp_path: Path):
        self.home = tmp_path / "João Silva"
        self.data = self.home / "data"
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.log = tmp_path / "uv.log"
        self.fake_uv = tmp_path / "fake_uv.py"
        self.fake_uv.write_text(FAKE_UV, encoding="utf-8")
        for tool in UNIX_TOOLS:
            if found := shutil.which(tool):
                (self.bin / tool).symlink_to(found)
        self.releases = Releases(self._archive())
        self.starter = self._install_plugin()

    def _archive(self) -> bytes:
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w:gz") as tar:
            for build in BUILDS:
                entry = tarfile.TarInfo(f"uv-{build}/uv")
                entry.mode, entry.size = 0o755, len(self._uv())
                tar.addfile(entry, io.BytesIO(self._uv()))
        return packed.getvalue()

    def _install_plugin(self) -> Path:
        """Copy the plugin as version 9.8.7, with its downloads pointed at this machine."""
        root = self.home / "plugin"
        (root / ".claude-plugin").mkdir(parents=True)
        (root / "scripts").mkdir()
        manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        text = json.dumps(manifest | {"version": "9.8.7"}, indent=2)
        (root / ".claude-plugin" / "plugin.json").write_text(text, encoding="utf-8")
        script = (PLUGIN / "scripts" / "skyportalai-mcp").read_bytes().decode()
        assert script.count(UV_RELEASES) == 1
        script = script.replace(UV_RELEASES, self.releases.url)
        script = re.sub(r"\b[0-9a-f]{64}\b", hashlib.sha256(self.releases.archive).hexdigest(), script)
        script = script.replace("/usr/local/bin", "/none").replace("/opt/homebrew/bin", "/none")
        starter = root / "scripts" / "skyportalai-mcp"
        starter.write_bytes(script.encode())
        starter.chmod(0o755)
        return starter

    def _uv(self) -> bytes:
        return f'#!/bin/sh\nexec "{sys.executable}" -I "{self.fake_uv}" "$0" "$@"\n'.encode()

    def add_tool(self, folder: Path, name: str, script: bytes) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        tool = folder / name
        tool.unlink(missing_ok=True)
        tool.write_bytes(script)
        tool.chmod(0o755)
        return tool

    def add_uv(self, folder: Path) -> Path:
        return self.add_tool(folder, "uv", self._uv())

    def add_old_uv(self, folder: Path) -> Path:
        return self.add_tool(folder, "uv", b"#!/bin/sh\nexit 2\n")

    def start(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        """Run the starter as Claude Code does, with "ping" where the MCP messages go."""
        env = {"HOME": str(self.home), "PATH": str(self.bin), "CLAUDE_PLUGIN_DATA": str(self.data),
               "FAKE_UV_LOG": str(self.log)} | env
        return subprocess.run([str(self.starter), *args], input="ping", env=env, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=60, check=False)

    @property
    def runs(self) -> list[dict]:
        """How uv was asked to start the server, one entry per time."""
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []


@pytest.fixture
def machine(tmp_path):
    made = Machine(tmp_path)
    yield made
    made.releases.server.shutdown()


SERVER = ["tool", "run", "--python", ">=3.11,<3.15", "--from", "skyportalai[mcp]==9.8.7", "skyportalai-mcp"]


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
    uv, = machine.data.glob("uv-*/uv")
    env = {"UV_CACHE_DIR": str(machine.data / "cache"), "UV_PYTHON_INSTALL_DIR": str(machine.data / "python"),
           "UV_TOOL_DIR": str(machine.data / "tools"), "UV_PYTHON_PREFERENCE": "only-managed"}
    assert machine.runs == [{"uv": str(uv), "args": SERVER, "env": env}] * 2
    assert list(machine.data.iterdir()) == [uv.parent]


def test_ignores_a_uv_that_cannot_run_the_server(machine):
    machine.add_old_uv(machine.bin)
    assert machine.start().stdout == "ping"
    uv, = machine.data.glob("uv-*/uv")
    assert [run["uv"] for run in machine.runs] == [str(uv)]


@pytest.mark.parametrize("trouble, reason", [
    ("missing", "could not download uv"), ("cut", "could not download uv"), ("changed", "does not match its checksum")])
def test_a_bad_download_never_runs(machine, trouble, reason):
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
    assert [path.name.split("-")[0] for path in machine.data.iterdir()] == ["uv"]


def test_clears_what_earlier_starts_left(machine):
    for left in ("fetch.abc123", "uv-0.0.1"):
        machine.add_tool(machine.data / left, "uv", b"")
    assert machine.start().stdout == "ping"
    uv, = machine.data.glob("uv-*/uv")
    assert list(machine.data.iterdir()) == [uv.parent]


def test_prepare_prints_ready(machine):
    out = machine.start("--prepare", str(machine.home / "elsewhere"), CLAUDE_PLUGIN_DATA="")
    assert (out.returncode, out.stdout) == (0, "ready\n")
    assert [run["args"] for run in machine.runs] == [SERVER]
    assert list((machine.home / "elsewhere").glob("uv-*/uv"))


def test_prepare_fails_with_the_server(machine):
    machine.add_uv(machine.bin)
    out = machine.start("--prepare", str(machine.data), FAKE_UV_EXIT="3")
    assert (out.returncode, out.stdout) == (3, "")


def test_downloads_with_wget_when_there_is_no_curl(machine):
    if shutil.which("wget") is None:
        pytest.skip("needs wget")
    (machine.bin / "curl").unlink()
    (machine.bin / "wget").symlink_to(shutil.which("wget"))
    assert machine.start().stdout == "ping"


@pytest.mark.parametrize("system, build", [
    ("Darwin arm64", "aarch64-apple-darwin"), ("Darwin x86_64", "x86_64-apple-darwin"),
    ("Linux x86_64", "x86_64-unknown-linux-musl"), ("Linux aarch64", "aarch64-unknown-linux-musl")])
def test_each_system_gets_its_own_uv(machine, system, build):
    machine.add_tool(machine.bin, "uname", f'#!/bin/sh\n[ "$1" = -sm ] && echo "{system}"\n'.encode())
    assert machine.start().stdout == "ping"
    path, = machine.releases.requests
    assert path.endswith(f"/uv-{build}.tar.gz")


def test_a_system_without_a_uv_build_gets_the_manual_way(machine):
    machine.add_tool(machine.bin, "uname", b"#!/bin/sh\necho FreeBSD amd64\n")
    out = machine.start()
    assert out.returncode != 0
    assert "FreeBSD amd64" in out.stderr
    assert MANUAL in out.stderr
    assert machine.releases.requests == []
