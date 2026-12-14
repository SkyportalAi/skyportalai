"""How the MCP server behaves, and the environment the plugin starts it with."""

import os
from collections.abc import MutableMapping
from dataclasses import dataclass

from .._version import __version__

MCP_USER_AGENT = f"skyportalai-mcp/{__version__}"

# The plugin passes its settings in these variables. One the person left empty arrives
# empty or as the unexpanded `${user_config.<name>}` reference.
_BASE_URL = "SKYPORTALAI_BASE_URL"
_PLUGIN_SETTINGS = ("SKYPORTALAI_API_KEY", _BASE_URL)
# A token from the shell belongs to a host the plugin's empty base URL no longer names.
_ACCESS_TOKEN = "SKYPORTALAI_ACCESS_TOKEN"


@dataclass(frozen=True)
class ServerSettings:
    """How long the tools wait on skyportalai, and how much of a chat they return."""

    # Claude Code moves a tool call that runs past about two minutes to the background.
    ask_wait_seconds: float = 100.0
    login_wait_seconds: float = 100.0
    login_first_wait_seconds: float = 30.0  # for a new code, when the browser opened; never beyond login_wait_seconds
    poll_interval: float = 1.0
    login_poll_interval: float | None = None  # None waits the interval skyportalai asks for
    max_messages: int = 20


def _is_placeholder(value: str) -> bool:
    value = value.strip()
    return not value or (value.startswith("${") and value.endswith("}"))


def scrub_placeholder_env(environ: MutableMapping[str, str] = os.environ) -> None:
    """Unset plugin settings left empty, so a blank or `${...}` key falls back to the saved login."""
    for name in _PLUGIN_SETTINGS:
        if name in environ and _is_placeholder(environ[name]):
            del environ[name]
            if name == _BASE_URL:
                environ.pop(_ACCESS_TOKEN, None)
