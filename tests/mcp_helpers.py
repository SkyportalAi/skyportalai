"""An in-memory skyportalai-mcp server and client, and a stand-in for the login client's network."""

import json
from io import BytesIO
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import urlsplit

import mcp.types as types
from mcp.client import Client
from mcp.server.mcpserver import MCPServer

from skyportalai.mcp.server import build_server
from skyportalai.mcp.session import SkyportalSession
from skyportalai.mcp.settings import ServerSettings
from skyportalai.shell import portal
from skyportalai.shell.portal import CredentialStore

BASE = "https://api.test"

STARTED = {"device_code": "device-secret", "user_code": "BCDF-GHJK",
           "verification_uri": "https://api.test/cli/authorize/",
           "verification_uri_complete": "https://api.test/cli/authorize/?code=BCDF-GHJK",
           "interval": 5, "expires_in": 600}
EFFECTIVE = {"account": {"username": "ana", "email": "ana@example.com"}, "permission_mode": "ask",
             "read_only_mode": False, "own_environments": {"Dev": "unrestricted", "Production": "read_only"},
             "teams": [{"name": "ml", "role": "maintainer",
                        "environments": {"Production": "read_only", "Research": None, "Staging": "standard"}}]}


def save_credential(token: str, base_url: str = BASE) -> None:
    """Save a login the way `skyportalai login` does."""
    CredentialStore.save({"access_token": token, "token_type": "Bearer", "base_url": base_url})


def make_server(opened: list[str] | None = None, *, browser: bool = True, **settings) -> MCPServer:
    """A server for BASE that barely waits, and lists in `opened` the links it would open in a browser.

    `browser=False` is a machine where opening the link fails."""
    links = [] if opened is None else opened

    def open_url(url: str) -> bool:
        links.append(url)
        return browser

    quick = {"ask_wait_seconds": 0.05, "login_wait_seconds": 0.05, "poll_interval": 0, "login_poll_interval": 0}
    return build_server(ServerSettings(**(quick | settings)), session=SkyportalSession(BASE), open_url=open_url)


async def call(server: MCPServer, tool: str, args: dict | None = None, *, protocol: str,
               answer=None) -> types.CallToolResult:
    async with Client(server, mode=protocol, elicitation_callback=answer, raise_exceptions=True) as client:
        return await client.call_tool(tool, args or {})


async def list_tools(server: MCPServer) -> list[types.Tool]:
    async with Client(server, raise_exceptions=True) as client:
        return (await client.list_tools()).tools


class _Answer:
    """A person at the form: gives the same answer each time, and keeps what they were asked in `asked`."""

    def __init__(self, action: str, content: dict | None = None):
        self.action = action
        self.content = content
        self.asked: list[types.ElicitRequestParams] = []

    async def __call__(self, context, params: types.ElicitRequestParams) -> types.ElicitResult:
        self.asked.append(params)
        return types.ElicitResult(action=self.action, content=self.content)


def answer_with(**content) -> _Answer:
    return _Answer("accept", content)


def decline() -> _Answer:
    return _Answer("decline")


def cancel() -> _Answer:
    return _Answer("cancel")


def structured(result: types.CallToolResult) -> dict:
    """What the tool returned. A failed call fails the test with its error text."""
    assert not result.is_error, result.content
    return result.structured_content


class _Response:
    status = 200

    def __init__(self, payload):
        self._body = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return None

    def read(self) -> bytes:
        return self._body


class FakePortal:
    """Answers SkyportalClient's requests from routes until the test ends, keeping each one in `calls`."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self._routes: dict[tuple[str, str], list] = {}
        # tests/conftest.py stops this patch when the test ends.
        mock.patch.object(portal, "urlopen", self._open).start()

    def route(self, method: str, path: str, *responses) -> None:
        """Answer each request with the next response, repeating the last. An int is an HTTP error status."""
        self._routes[(method, path)] = list(responses)

    def _open(self, request, timeout=None):
        key = (request.get_method(), urlsplit(request.full_url).path)
        self.calls.append(key)
        responses = self._routes.get(key)
        assert responses, f"FakePortal has no route for {key[0]} {key[1]}"
        response = responses.pop(0) if len(responses) > 1 else responses[0]
        if isinstance(response, int):
            raise HTTPError(request.full_url, response, "error", hdrs=None, fp=BytesIO(b"{}"))
        return _Response(response)


def message(sequence, role="assistant", text=None, **extra):
    return {"role": role, "content": text or f"m{sequence}", "sequence": sequence} | extra


def serve_messages(requests_mock, messages, status="idle", **status_extra):
    """The chat's status, and its messages as the API pages them: the newest `limit` after the cursor, newest first."""
    chat = f"{BASE}/api/v1/agent/chat/5"
    requests_mock.get(f"{chat}/status/", json={"status": status} | status_extra)

    def page(request, context):
        after = int(request.qs["after_sequence"][0])
        limit = int(request.qs["limit"][0])
        newer = sorted((m for m in messages if m["sequence"] > after), key=lambda m: -m["sequence"])
        return {"messages": newer[:limit], "has_more": len(newer) > limit}

    requests_mock.get(f"{chat}/messages/", json=page)
