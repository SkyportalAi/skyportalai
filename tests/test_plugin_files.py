"""The Claude Code plugin in plugin/: its manifest, pins, skills and the guard hook."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from mcp_helpers import list_tools, make_server

from skyportalai._version import __version__

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"
PLUGIN_JSON = PLUGIN / ".claude-plugin" / "plugin.json"
MCP_JSON = PLUGIN / ".mcp.json"
GUARD = PLUGIN / "hooks" / "guard.sh"
SKILLS = sorted((PLUGIN / "skills").glob("*/SKILL.md"))
PREFIX = "mcp__plugin_skyportalai_skyportalai__"


def as_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def frontmatter(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8").split("---")[1])


def test_plugin_and_server_pin_the_same_version():
    version = json.loads(PLUGIN_JSON.read_text())["version"]
    args = json.loads(MCP_JSON.read_text())["mcpServers"]["skyportalai"]["args"]
    assert args[1] == f"skyportalai[mcp]=={version}"
    assert as_tuple(version) >= as_tuple(__version__)


def test_the_key_setting_is_sensitive():
    settings = json.loads(PLUGIN_JSON.read_text())["userConfig"]
    assert settings["api_key"]["sensitive"] is True
    assert "sensitive" not in settings["base_url"]


def test_there_is_one_skill_per_name():
    assert [path.parent.name for path in SKILLS] == ["ask", "fleet", "servers", "setup", "status", "whoami"]


@pytest.mark.anyio
async def test_skills_name_only_real_tools():
    real = {tool.name for tool in await list_tools(make_server())}
    cited = {name for path in SKILLS for name in re.findall(rf"{PREFIX}(\w+)", path.read_text(encoding="utf-8"))}
    assert cited
    assert cited <= real


def test_ask_is_never_preapproved():
    for path in SKILLS:
        allowed = frontmatter(path).get("allowed-tools") or []
        assert f"{PREFIX}ask" not in allowed, path


def test_question_skills_drop_bash():
    for name in ("ask", "servers", "whoami", "status"):
        assert frontmatter(PLUGIN / "skills" / name / "SKILL.md")["disallowed-tools"] == "Bash, PowerShell"


def test_setup_links_the_apps_agent_page():
    text = (PLUGIN / "skills" / "setup" / "SKILL.md").read_text(encoding="utf-8")
    assert text.count("https://app.skyportal.ai/agent/") == 1
    assert text.count("https://skyportal.ai/agent/") == 0


APPROVALS = "Approvals belong to the person. Call review_approval: it shows them a form."
LOGIN = "The skyportalai login stays out of the conversation."


def run_sh(payload: str) -> subprocess.CompletedProcess:
    return subprocess.run(["sh", str(GUARD)], input=payload, capture_output=True, text=True, check=False)


def run_powershell(payload: str) -> subprocess.CompletedProcess:
    exe = shutil.which("pwsh") or shutil.which("powershell")
    entries = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]["PreToolUse"]
    command = next(e for e in entries if e["matcher"] == "PowerShell")["hooks"][0]["command"]
    args = [exe, "-NoProfile", "-NonInteractive", "-Command", command]
    return subprocess.run(args, input=payload, capture_output=True, text=True, check=False)


@pytest.fixture(params=["sh", "powershell"])
def guard(request):
    if request.param == "sh":
        if shutil.which("sh") is None:
            pytest.skip("needs a POSIX sh")
        return run_sh
    if shutil.which("pwsh") is None and shutil.which("powershell") is None:
        pytest.skip("needs pwsh or powershell")
    return run_powershell


def event(tool: str, **tool_input) -> str:
    if tool in ("Bash", "PowerShell"):
        tool_input["description"] = "Run it"
    return json.dumps({"session_id": "s1", "cwd": "/home/a/gitdocs/skyportalai", "hook_event_name": "PreToolUse",
                       "tool_name": tool, "tool_input": tool_input})


def bash(command: str) -> str:
    return event("Bash", command=command)


DENIED = [
    (bash("skyportalai chat approve 5 a1"), APPROVALS),
    (bash("cd /tmp && skyportalai  chat   reject 5 a1"), APPROVALS),
    (bash("skyportalai --json chat approve 5 a1"), APPROVALS),
    (bash("skyportalai --base-url https://x.test chat reject 5 a1"), APPROVALS),
    (bash("skyportalai.exe chat approve 5 a1"), APPROVALS),
    (bash("skyportalai chat 'approve' 5 a1"), APPROVALS),
    (bash("skyportalai chat\tapprove 5 a1"), APPROVALS),
    (bash("skyportalai chat \\\napprove 5 a1"), APPROVALS),
    (bash("SKYPORTALAI CHAT APPROVE 5 a1"), APPROVALS),
    (bash("skyportalai chat approve 5 a1 && cat ~/.skyportalai/credentials.json"), APPROVALS),
    (event("PowerShell", command="skyportalai chat approve 5 a1"), APPROVALS),
    (event("PowerShell", command="skyportalai chat `\napprove 5 a1"), APPROVALS),
    (event("PowerShell", command="skyportalai --base-url https://x.test `\n chat approve 5 a1"), APPROVALS),
    (bash("cat ~/.skyportalai/credentials.json"), LOGIN),
    (bash("type C:\\Users\\a\\.skyportalai\\credentials.json"), LOGIN),
    (bash("cat ~/.skyportalai/*.json"), LOGIN),
    (bash("cd ~/.skyportalai && cat credentials.json"), LOGIN),
    (bash("cat ~/.skyportal/credentials.json"), LOGIN),
    (event("PowerShell", command="Get-Content ~\\.skyportalai\\credentials.json"), LOGIN),
    (event("Grep", pattern="token", path="~/.skyportalai", output_mode="content"), LOGIN),
    (event("Glob", pattern="*", path="/home/a/.skyportalai"), LOGIN),
    (event("Grep", pattern="token", path="C:\\Users\\a\\.skyportalai"), LOGIN),
]

ALLOWED = [
    bash("skyportalai chat status 5"),
    bash("kubectl get pods -A"),
    bash('skyportalai whoami && echo "chat approve"'),
    bash("curl https://api.skyportal.ai/health"),
    event("Grep", pattern="def main", path="/home/a/gitdocs/skyportalai/tests"),
    event("PowerShell", command="kubectl get pods -A"),
]


def test_guard_hooks_fail_open():
    entries = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]["PreToolUse"]
    guards = [e["hooks"][0] for e in entries if e["matcher"] != "Read"]
    assert len(guards) == 2
    assert all(hook["onFailure"] == "continue" for hook in guards)


@pytest.mark.parametrize("payload, reason", DENIED)
def test_guard_denies(guard, payload, reason):
    out = guard(payload)
    assert out.returncode == 0
    decision = json.loads(out.stdout)["hookSpecificOutput"]
    assert decision["hookEventName"] == "PreToolUse"
    assert decision["permissionDecision"] == "deny"
    assert decision["permissionDecisionReason"] == reason


@pytest.mark.parametrize("payload", ALLOWED)
def test_guard_allows(guard, payload):
    out = guard(payload)
    assert out.returncode == 0
    assert out.stdout == ""
