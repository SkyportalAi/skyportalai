"""The MCP server's skeleton: its credential and base URL, its errors, its shared state and its entry point."""

import importlib.util
import os

import pytest
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_helpers import BASE, STARTED, FakePortal, call, make_server, save_credential, structured
from pydantic import BaseModel

from skyportalai import APIConnectionError, APIError, AuthenticationError
from skyportalai.mcp import __main__ as entry_point
from skyportalai.mcp.__main__ import main
from skyportalai.mcp.server import app_state
from skyportalai.mcp.session import SkyportalSession, skyportal_errors
from skyportalai.mcp.settings import MCP_USER_AGENT, ServerSettings, scrub_placeholder_env
from skyportalai.shell.portal import PortalError, SkyportalClient

AUTH_CHECK = f"{BASE}/api/v1/auth/check/"
SIGNED_IN = {"authenticated": True, "user": {"username": "ana"}}
START = "/api/v1/cli/login/start/"
POLL = "/api/v1/cli/login/poll/"


class StateSeen(BaseModel):
    base_url: str
    max_messages: int
    state_id: int


@pytest.mark.parametrize("value", ["", "   ", "${user_config.api_key}"])
def test_placeholders_count_as_unset(value):  # Review Focus 1
    env = {"SKYPORTALAI_API_KEY": value, "SKYPORTALAI_BASE_URL": "${user_config.base_url}", "PATH": "/bin"}
    scrub_placeholder_env(env)
    assert env == {"PATH": "/bin"}


def test_an_emptied_base_url_takes_the_access_token_with_it():
    env = {"SKYPORTALAI_BASE_URL": "${user_config.base_url}", "SKYPORTALAI_ACCESS_TOKEN": "tok_selfhosted", "PATH": "/bin"}
    scrub_placeholder_env(env)
    assert env == {"PATH": "/bin"}


def test_an_emptied_api_key_leaves_the_access_token():
    env = {"SKYPORTALAI_API_KEY": "", "SKYPORTALAI_BASE_URL": "https://self.test", "SKYPORTALAI_ACCESS_TOKEN": "tok"}
    scrub_placeholder_env(env)
    assert env == {"SKYPORTALAI_BASE_URL": "https://self.test", "SKYPORTALAI_ACCESS_TOKEN": "tok"}


def test_real_values_are_kept():
    env = {"SKYPORTALAI_API_KEY": "sk_live", "SKYPORTALAI_BASE_URL": "https://app.skyportal.ai"}
    scrub_placeholder_env(env)
    assert env == {"SKYPORTALAI_API_KEY": "sk_live", "SKYPORTALAI_BASE_URL": "https://app.skyportal.ai"}


def test_env_key_wins_over_the_saved_login(skyportal_home, monkeypatch, requests_mock):
    requests_mock.get(AUTH_CHECK, json=SIGNED_IN)
    save_credential("sk_saved")
    monkeypatch.setenv("SKYPORTALAI_API_KEY", "sk_env")
    SkyportalSession(BASE).api().me()
    assert requests_mock.last_request.headers["Authorization"] == "Bearer sk_env"
    assert requests_mock.last_request.headers["User-Agent"] == MCP_USER_AGENT


def test_a_new_login_is_used_without_restarting(skyportal_home, requests_mock):  # Review Focus 3
    requests_mock.get(AUTH_CHECK, json=SIGNED_IN)
    session = SkyportalSession(BASE)
    save_credential("sk_one")
    session.api().me()
    save_credential("sk_two")
    session.api().me()
    assert [r.headers["Authorization"] for r in requests_mock.request_history] == ["Bearer sk_one", "Bearer sk_two"]


def test_no_credential_asks_for_login(skyportal_home):
    with pytest.raises(ToolError, match="Call the login tool, or tell the person to run /skyportalai:setup"):
        SkyportalSession(BASE).api()


def test_a_login_for_another_deployment_keeps_its_own_message(skyportal_home):
    save_credential("sk_other", base_url="https://other.test")
    with pytest.raises(ToolError, match="another skyportalai deployment"):
        SkyportalSession(BASE).api()


def test_trailing_slash_matches_the_saved_login(skyportal_home, monkeypatch, requests_mock):
    requests_mock.get(AUTH_CHECK, json=SIGNED_IN)
    save_credential("sk_saved")
    monkeypatch.setenv("SKYPORTALAI_BASE_URL", BASE + "/")
    session = SkyportalSession()
    session.api().me()
    assert requests_mock.last_request.headers["Authorization"] == "Bearer sk_saved"
    assert session.chat_url() == f"{BASE}/agent/"


@pytest.mark.parametrize(
    "error, message",
    [
        (AuthenticationError("401"),
         "skyportalai rejected the saved credential. Call the login tool to sign in again."),
        (APIConnectionError("timed out"), f"Can't reach skyportalai at {BASE}."),
        (APIError("API request failed with status 500."), "API request failed with status 500."),
        (PortalError("The login was denied in the browser."), "The login was denied in the browser."),
    ],
)
def test_sdk_failures_reach_the_model_as_tool_errors(error, message):
    with pytest.raises(ToolError) as raised:
        with skyportal_errors(SkyportalSession(BASE)):
            raise error
    assert str(raised.value) == message


def test_a_tool_call_waits_less_than_claude_code_lets_it_run():
    settings = ServerSettings()
    assert (settings.ask_wait_seconds, settings.login_wait_seconds) == (100.0, 100.0)
    assert settings.login_first_wait_seconds == 30.0


def refusal_text(error):
    with pytest.raises(ToolError) as raised:
        with skyportal_errors(SkyportalSession(BASE)):
            raise error
    return str(raised.value)


def refused(status, body):
    return APIError(f"API request failed with status {status}.", status_code=status, body=body)


def test_a_4xx_refusal_reaches_the_model_with_the_backends_text():
    error = refused(400, {"success": False, "error": "  You do not have access to this server  "})
    assert refusal_text(error) == "skyportalai refused the request: You do not have access to this server"


def test_a_refusal_never_shows_the_userinfo_of_a_url():
    error = refused(400, {"error": "Cluster server URL 'https://admin:hunter2@k8s.example.com:6443' is private."})
    text = refusal_text(error)
    assert text == "skyportalai refused the request: Cluster server URL 'https://k8s.example.com:6443' is private."
    assert "hunter2" not in text and "admin:" not in text


def test_a_refusal_is_cut_to_500_characters():
    text = refusal_text(refused(422, {"error": "x" * 900}))
    assert text == "skyportalai refused the request: " + "x" * 500


@pytest.mark.parametrize(
    "error",
    [
        refused(500, {"error": "boom"}),
        refused(400, "<html>Bad Request</html>"),
        refused(400, ["error"]),
        refused(400, {"detail": "x"}),
        refused(400, {"error": ""}),
        refused(400, {"error": 7}),
    ],
)
def test_other_failures_keep_the_generic_text(error):
    assert refusal_text(error) == str(error)


@pytest.mark.anyio
async def test_every_connection_gets_the_one_server_state(protocol):
    server = make_server(max_messages=3)

    @server.tool()
    async def probe(ctx: Context) -> StateSeen:
        state = app_state(ctx)
        return StateSeen(base_url=state.session.base_url, max_messages=state.settings.max_messages,
                         state_id=id(state))

    first = structured(await call(server, "probe", protocol=protocol))
    second = structured(await call(server, "probe", protocol=protocol))
    assert first == second
    assert (first["base_url"], first["max_messages"]) == (BASE, 3)


def test_the_server_tells_the_model_who_decides():
    server = make_server()
    assert server.name == "skyportalai"
    assert server.instructions == (
        "Tools to ask SARA, the skyportalai agent, about the servers and Kubernetes clusters a team connected to "
        "skyportalai. SARA works on them under the team's rules. Approvals and answers to SARA's questions come "
        "from the person, in forms this server shows. Never decide them yourself."
    )


def test_fake_portal_answers_in_turn_then_repeats_the_last():
    portal = FakePortal()
    portal.route("POST", START, STARTED)
    portal.route("POST", POLL, {"status": "pending"}, {"status": "approved", "key": "sk_new"})
    client = SkyportalClient(BASE)
    handshake = client.begin_device_login()
    assert [client.poll_device_login(handshake) for _ in range(3)] == [None, "sk_new", "sk_new"]
    assert portal.calls == [("POST", START)] + [("POST", POLL)] * 3


def test_fake_portal_answers_an_int_with_that_error_status():
    FakePortal().route("POST", START, 404, 500)
    client = SkyportalClient(BASE)
    assert client.begin_device_login() is None
    with pytest.raises(PortalError) as raised:
        client.begin_device_login()
    assert raised.value.status_code == 500


def test_main_scrubs_and_serves_stdio(monkeypatch):
    served = []

    def run(server, transport):
        served.append((server.name, transport, os.environ.get("SKYPORTALAI_API_KEY")))

    monkeypatch.setattr(MCPServer, "run", run)
    monkeypatch.setenv("SKYPORTALAI_API_KEY", "${user_config.api_key}")
    main()
    assert served == [("skyportalai", "stdio", None)]


def test_without_the_mcp_extra_the_script_prints_the_install_hint(monkeypatch, capsys):
    real_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        entry_point.importlib.util, "find_spec", lambda name, *a: None if name == "mcp" else real_find_spec(name, *a)
    )
    with pytest.raises(SystemExit) as exit_info:
        main()
    assert exit_info.value.code == 1
    err = capsys.readouterr().err
    assert 'pip install "skyportalai[mcp]"' in err
    assert "missing: mcp" in err
