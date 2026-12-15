"""The marketplace file at the repo root: it is what lets people install the Claude Code plugin by name."""

import json
import re
import subprocess
from pathlib import Path

import pytest

from skyportalai._version import __version__

ROOT = Path(__file__).resolve().parent.parent
MARKETPLACE = ROOT / ".claude-plugin" / "marketplace.json"


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def entry() -> dict:
    (only,) = read(MARKETPLACE)["plugins"]
    return only


def as_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=False)


def test_the_names_match_the_install_command():
    """`/plugin install skyportalai@skyportalai` is the plugin's name, then the marketplace's."""
    assert read(MARKETPLACE)["name"] == "skyportalai"
    assert entry()["name"] == read(ROOT / "plugin" / ".claude-plugin" / "plugin.json")["name"]


def test_people_get_a_release_and_not_main():
    source = entry()["source"]
    assert source["source"] == "git-subdir"
    assert source["url"] == "https://github.com/SkyportalAi/skyportalai.git"
    assert (ROOT / source["path"] / ".claude-plugin" / "plugin.json").is_file()
    assert as_tuple(source["ref"].removeprefix("v")) <= as_tuple(__version__)


def test_the_commit_is_the_release_tags():
    """Claude Code installs `sha` and ignores `ref`, so a stale sha would keep people on the old release."""
    source = entry()["source"]
    assert re.fullmatch(r"[0-9a-f]{40}", source["sha"])
    if not git("tag", "--list").stdout.strip():
        pytest.skip("this checkout has no tags")
    assert git("rev-parse", f"{source['ref']}^{{commit}}").stdout.strip() == source["sha"]


def test_the_version_is_only_in_the_plugin():
    """Claude Code reads plugin.json's version first, so one in the entry could only be wrong."""
    assert "version" not in entry()
