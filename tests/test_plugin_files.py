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
        assert frontmatter(PLUGIN / "skills" / name / "SKILL.md")["disallowed-tools"] == "Bash"


def run_guard(event: dict) -> subprocess.CompletedProcess:
    return subprocess.run(["sh", str(GUARD)], input=json.dumps(event), capture_output=True, text=True, check=False)


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX sh")
@pytest.mark.parametrize(
    "command, denied",
    [
        ("skyportalai chat approve 5 a1", True),
        ("cd /tmp && skyportalai  chat   reject 5 a1", True),
        ("cat ~/.skyportalai/credentials.json", True),
        ("type C:\\Users\\a\\.skyportalai\\credentials.json", True),
        ("skyportalai chat status 5", False),
        ("kubectl get pods -A", False),
    ],
)
def test_guard(command, denied):
    out = run_guard({"tool_name": "Bash", "tool_input": {"command": command}})
    assert out.returncode == 0
    assert ('"permissionDecision":"deny"' in out.stdout) is denied
