"""The login and whoami tools of the MCP server."""

import subprocess

import anyio
import pytest
from mcp_helpers import BASE, EFFECTIVE, STARTED, FakePortal, call, make_server, save_credential, structured

from skyportalai.mcp import login as login_module
from skyportalai.mcp.login import LoginFlow, open_in_browser
from skyportalai.mcp.server import build_server
from skyportalai.mcp.session import ACCESS_TOKEN_REJECTED, KEY_REJECTED, SkyportalSession
from skyportalai.mcp.settings import ServerSettings
from skyportalai.shell.portal import CredentialStore, SkyportalClient

pytestmark = pytest.mark.anyio

EFFECTIVE_URL = f"{BASE}/api/v1/agent/permission/effective/"
START = ("POST", "/api/v1/cli/login/start/")
POLL = "/api/v1/cli/login/poll/"


def portal_with_login(*polls) -> FakePortal:
    portal = FakePortal()
    portal.route("POST", START[1], STARTED)
    portal.route("POST", POLL, *polls)
    portal.route("GET", "/api/v1/experiments/my-servers/", [])
    return portal


async def test_login_signs_in_without_showing_the_key(skyportal_home, protocol, requests_mock):
    portal_with_login({"status": "pending"}, {"status": "approved", "key": "sk_new"})
    requests_mock.get(EFFECTIVE_URL, json=EFFECTIVE)
    opened = []
    result = await call(make_server(opened), "login", protocol=protocol)
    assert structured(result)["status"] == "signed_in"
    assert structured(result)["username"] == "ana"
    assert structured(result)["message"] == "Signed in just now as ana."
    assert CredentialStore.load()["access_token"] == "sk_new"
    assert "sk_new" not in result.model_dump_json()
    assert opened == [STARTED["verification_uri_complete"]]


async def test_login_hands_back_the_link_while_waiting(skyportal_home, protocol):
    portal_with_login({"status": "pending"})
    result = structured(await call(make_server(), "login", protocol=protocol))
    assert result["status"] == "waiting"
    assert result["verification_url"] == STARTED["verification_uri_complete"]
    assert result["user_code"] == "BCDF-GHJK"
    assert "create an account" in result["message"]
    assert "device-secret" not in str(result)


async def test_login_hands_back_the_link_at_once_when_the_browser_does_not_open(skyportal_home, protocol):
    portal = portal_with_login({"status": "pending"})
    opened = []
    server = make_server(opened, browser=False, login_wait_seconds=5.0)
    result = structured(await call(server, "login", protocol=protocol))
    assert result["status"] == "waiting"
    assert result["verification_url"] == STARTED["verification_uri_complete"]
    assert result["user_code"] == "BCDF-GHJK"
    assert portal.calls.count(("POST", POLL)) == 1
    assert opened == [STARTED["verification_uri_complete"]]


async def test_login_waits_only_the_first_wait_when_the_browser_opened(skyportal_home, protocol):
    portal_with_login({"status": "pending"})
    server = make_server(login_first_wait_seconds=0.5, login_wait_seconds=5.0)
    started = anyio.current_time()
    result = structured(await call(server, "login", protocol=protocol))
    elapsed = anyio.current_time() - started
    assert result["status"] == "waiting"
    assert 0.5 <= elapsed < 4


async def test_login_reuses_the_code_and_waits_the_full_time_on_the_next_call(
    skyportal_home, protocol, requests_mock
):
    portal = portal_with_login({"status": "pending"})
    requests_mock.get(EFFECTIVE_URL, json=EFFECTIVE)
    opened = []
    server = make_server(opened, login_first_wait_seconds=0.05, login_wait_seconds=0.5)
    first = structured(await call(server, "login", protocol=protocol))
    assert first["status"] == "waiting"
    started = anyio.current_time()
    second = structured(await call(server, "login", protocol=protocol))
    elapsed = anyio.current_time() - started
    assert second["status"] == "waiting"
    assert 0.5 <= elapsed < 4
    portal.route("POST", POLL, {"status": "approved", "key": "sk_new"})
    third = structured(await call(server, "login", protocol=protocol))
    assert third["status"] == "signed_in"
    assert portal.calls.count(START) == 1
    assert len(opened) == 1


async def test_login_with_a_bad_base_url_is_a_tool_error(skyportal_home, protocol):
    server = build_server(ServerSettings(), session=SkyportalSession("not a url"), open_url=lambda url: True)
    result = await call(server, "login", protocol=protocol)
    assert result.is_error
    assert "Invalid base_url" in result.content[0].text


async def test_login_keeps_the_code_between_calls(skyportal_home, protocol):
    portal = portal_with_login({"status": "pending"})
    opened = []
    server = make_server(opened)
    first = structured(await call(server, "login", protocol=protocol))
    second = structured(await call(server, "login", protocol=protocol))
    assert first["user_code"] == second["user_code"]
    assert portal.calls.count(START) == 1
    assert len(opened) == 1


async def test_login_skips_the_browser_when_the_key_works(skyportal_home, protocol, requests_mock):
    save_credential("sk_ok")
    requests_mock.get(EFFECTIVE_URL, json=EFFECTIVE)
    portal = FakePortal()
    opened = []
    result = structured(await call(make_server(opened), "login", protocol=protocol))
    assert result["status"] == "already_signed_in"
    assert result["username"] == "ana"
    assert result["message"] == "Already signed in as ana. Nothing changed."
    assert START not in portal.calls
    assert opened == []


async def test_login_replaces_a_revoked_key(skyportal_home, protocol, requests_mock):  # Review Focus 2
    save_credential("sk_revoked")
    requests_mock.get(EFFECTIVE_URL, [{"status_code": 401, "json": {}}, {"json": EFFECTIVE}])
    portal_with_login({"status": "approved", "key": "sk_fresh"})
    opened = []
    result = structured(await call(make_server(opened), "login", protocol=protocol))
    assert result["status"] == "signed_in"
    assert CredentialStore.load()["access_token"] == "sk_fresh"
    assert opened == [STARTED["verification_uri_complete"]]
    assert requests_mock.request_history[-1].headers["Authorization"] == "Bearer sk_fresh"


@pytest.mark.parametrize(
    ("variable", "value", "status", "message"),
    [
        ("SKYPORTALAI_API_KEY", "sk_typo", 401, KEY_REJECTED),
        ("SKYPORTALAI_ACCESS_TOKEN", "tok_old", 401, ACCESS_TOKEN_REJECTED),
        ("SKYPORTALAI_ACCESS_TOKEN", "tok_old", 403, ACCESS_TOKEN_REJECTED),
        ("SKYPORTALAI_API_KEY", "agt_deploy", None, KEY_REJECTED),
    ],
)
async def test_login_does_not_open_the_browser_for_a_rejected_env_credential(
    skyportal_home, protocol, requests_mock, monkeypatch, variable, value, status, message
):
    monkeypatch.setenv(variable, value)
    if status:
        requests_mock.get(EFFECTIVE_URL, status_code=status, json={})
    portal = FakePortal()
    opened = []
    result = structured(await call(make_server(opened), "login", protocol=protocol))
    assert result["status"] == "unavailable"
    assert result["message"] == message
    assert value not in str(result)
    assert opened == []
    assert portal.calls == []


async def test_whoami_with_a_rejected_plugin_key_points_to_the_settings(
    skyportal_home, protocol, requests_mock, monkeypatch
):
    monkeypatch.setenv("SKYPORTALAI_API_KEY", "sk_typo")
    requests_mock.get(EFFECTIVE_URL, status_code=401, json={})
    result = await call(make_server(), "whoami", protocol=protocol)
    assert result.is_error
    assert KEY_REJECTED in result.content[0].text


async def test_login_is_not_signed_in_when_the_new_key_cannot_read_the_account(skyportal_home, protocol, requests_mock):
    portal_with_login({"status": "approved", "key": "sk_new"})
    requests_mock.get(EFFECTIVE_URL, status_code=401, json={})
    result = await call(make_server(), "login", protocol=protocol)
    assert result.is_error
    assert "signed_in" not in result.content[0].text


async def test_denied_login_is_an_error(skyportal_home, protocol):
    portal_with_login({"status": "denied"})
    result = await call(make_server(), "login", protocol=protocol)
    assert result.is_error
    assert "denied" in result.content[0].text
    assert CredentialStore.load() is None


async def test_login_without_the_code_endpoint(skyportal_home, protocol):
    FakePortal().route("POST", START[1], 404)
    result = structured(await call(make_server(), "login", protocol=protocol))
    assert result["status"] == "unavailable"
    assert SkyportalClient(BASE).api_key_url() in result["message"]
    assert "the `api_key` setting of the skyportalai plugin in Claude Code" in result["message"]
    assert "Never paste the key into the chat." in result["message"]


def test_flow_reuses_the_code_until_it_expires(skyportal_home):
    portal = FakePortal()
    portal.route("POST", START[1], STARTED)
    now = [1000.0]
    opened = []
    flow = LoginFlow(lambda url: opened.append(url) or True, clock=lambda: now[0])
    client = SkyportalClient(BASE)
    first = flow.current(client)
    now[0] += 599
    assert flow.current(client).login == first.login
    assert portal.calls.count(START) == 1
    assert len(opened) == 1
    now[0] += 2
    flow.current(client)
    assert portal.calls.count(START) == 2
    assert len(opened) == 2


LINK = "https://api.test/cli/authorize/"
LOCAL_LINK = "http://127.0.0.1:8935/cli/authorize/?code=X"
SHELL_LINKS = [
    "https://app.skyportal.ai/$(calc)",
    'https://app.skyportal.ai/"x',
    "https://app.skyportal.ai/a b",
    "https://app.skyportal.ai/`id`",
    "https://app.skyportal.ai/a;b",
    "http://evil.example\\@127.0.0.1/",
    "http://evil.example@127.0.0.1/",
]
REFUSED_LINKS = ["file:///etc/passwd", "javascript:alert(1)", "http://example.com/x"]


class FakeOpener:
    def __init__(self, code=0, timeout=False):
        self.code, self.timeout, self.launched, self.waited = code, timeout, [], []

    def popen(self, argv, **kwargs):
        self.launched.append((argv, kwargs))
        return self

    def wait(self, timeout=None):
        self.waited.append(timeout)
        if self.timeout:
            raise subprocess.TimeoutExpired("opener", timeout)
        return self.code


@pytest.fixture
def opener(monkeypatch):
    fake = FakeOpener()
    monkeypatch.setattr(subprocess, "Popen", fake.popen)
    monkeypatch.setattr(login_module.platform, "release", lambda: "6.1.0-generic")
    for name in ("WSL_DISTRO_NAME", "WSL_INTEROP", "DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    return fake


def on(monkeypatch, platform, *, which=None, **env):
    monkeypatch.setattr(login_module.sys, "platform", platform)
    monkeypatch.setattr(login_module.shutil, "which", lambda name: (which or {}).get(name))
    for name, value in env.items():
        monkeypatch.setenv(name, value)


def test_open_in_browser_keeps_the_mcp_stream_clean(monkeypatch, opener):  # Review Focus 4
    on(monkeypatch, "linux", DISPLAY=":0")
    assert open_in_browser(LINK) is True
    (argv, kwargs), = opener.launched
    assert argv == ["xdg-open", LINK]
    assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
    assert kwargs["start_new_session"] is True


def test_open_in_browser_reports_a_missing_opener(monkeypatch, opener):
    def missing(*args, **kwargs):
        raise FileNotFoundError("xdg-open")

    on(monkeypatch, "linux", DISPLAY=":0")
    monkeypatch.setattr(subprocess, "Popen", missing)
    assert open_in_browser(LINK) is False


def test_an_opener_that_fails_means_no_browser(monkeypatch, opener):
    on(monkeypatch, "linux", DISPLAY=":0")
    opener.code = 3
    assert open_in_browser(LINK) is False
    assert opener.waited == [login_module.OPENER_CHECK_SECONDS]


def test_an_opener_still_running_means_a_browser_is_starting(monkeypatch, opener):
    on(monkeypatch, "linux", DISPLAY=":0")
    opener.timeout = True
    assert open_in_browser(LINK) is True


def test_macos_uses_open_and_checks_its_exit(monkeypatch, opener):
    on(monkeypatch, "darwin")
    assert open_in_browser(LINK) is True
    assert opener.launched[0][0] == ["open", LINK]
    opener.code = 1
    assert open_in_browser(LINK) is False


@pytest.mark.parametrize("display", ["DISPLAY", "WAYLAND_DISPLAY"])
def test_linux_with_a_display_opens_with_xdg_open(monkeypatch, opener, display):
    on(monkeypatch, "linux", **{display: ":0"})
    assert open_in_browser(LINK) is True
    assert opener.launched[0][0] == ["xdg-open", LINK]


def test_linux_without_a_display_runs_nothing(monkeypatch, opener):
    on(monkeypatch, "linux", DISPLAY="")
    assert open_in_browser(LINK) is False
    assert opener.launched == []


def test_wsl_without_an_opener_runs_nothing(monkeypatch, opener):
    on(monkeypatch, "linux", WSL_DISTRO_NAME="Ubuntu", DISPLAY=":0")
    assert open_in_browser(LINK) is False
    assert opener.launched == []


RUNDLL = "/mnt/c/Windows/System32/rundll32.exe"
RUNDLL_PATHS = {"rundll32.exe": RUNDLL}


def test_wsl_opens_the_link_with_rundll32_and_checks_its_exit(monkeypatch, opener):
    on(monkeypatch, "linux", which=RUNDLL_PATHS, WSL_DISTRO_NAME="Ubuntu", DISPLAY=":0")
    assert open_in_browser(LINK) is True
    assert [argv for argv, _ in opener.launched] == [[RUNDLL, "url.dll,FileProtocolHandler", LINK]]
    assert opener.waited == [login_module.OPENER_CHECK_SECONDS]


def test_wsl_rundll32_still_running_means_a_browser_is_starting(monkeypatch, opener):
    on(monkeypatch, "linux", which=RUNDLL_PATHS, WSL_INTEROP="/run/WSL/1_interop")
    opener.timeout = True
    assert open_in_browser(LINK) is True


def test_wsl_rundll32_that_fails_means_no_browser(monkeypatch, opener):
    on(monkeypatch, "linux", which=RUNDLL_PATHS, WSL_DISTRO_NAME="Ubuntu")
    opener.code = 1
    assert open_in_browser(LINK) is False


def test_wsl_never_uses_wslview_or_explorer(monkeypatch, opener):
    paths = RUNDLL_PATHS | {"wslview": "/usr/bin/wslview", "explorer.exe": "/mnt/c/Windows/explorer.exe"}
    on(monkeypatch, "linux", which=paths, WSL_DISTRO_NAME="Ubuntu")
    assert open_in_browser(LINK) is True
    on(monkeypatch, "linux", which={k: v for k, v in paths.items() if k != "rundll32.exe"}, WSL_DISTRO_NAME="Ubuntu")
    assert open_in_browser(LINK) is False
    assert [argv[0] for argv, _ in opener.launched] == [RUNDLL]


def test_wsl_is_found_by_the_kernel_release(monkeypatch, opener):
    on(monkeypatch, "linux", which=RUNDLL_PATHS, DISPLAY=":0")
    monkeypatch.setattr(login_module.platform, "release", lambda: "5.15.167.4-microsoft-standard-WSL2")
    assert open_in_browser(LINK) is True
    assert opener.launched[0][0][0] == RUNDLL


def test_windows_opens_with_startfile(monkeypatch, opener):
    opened = []
    monkeypatch.setattr(login_module.os, "startfile", opened.append, raising=False)
    on(monkeypatch, "win32")
    assert open_in_browser(LINK) is True
    assert opened == [LINK]
    assert opener.launched == []


def test_windows_reports_a_failed_startfile(monkeypatch, opener):
    def fail(url):
        raise OSError("no handler")

    monkeypatch.setattr(login_module.os, "startfile", fail, raising=False)
    on(monkeypatch, "win32")
    assert open_in_browser(LINK) is False


@pytest.mark.parametrize("platform", ["win32", "wsl", "linux"])
def test_only_web_links_are_opened(monkeypatch, opener, platform):
    started = []
    monkeypatch.setattr(login_module.os, "startfile", started.append, raising=False)
    if platform == "wsl":
        on(monkeypatch, "linux", which=RUNDLL_PATHS, WSL_DISTRO_NAME="Ubuntu")
    else:
        on(monkeypatch, platform, DISPLAY=":0")
    for link in REFUSED_LINKS:
        assert open_in_browser(link) is False
    assert started == []
    assert opener.launched == []
    assert open_in_browser(LOCAL_LINK) is True
    assert open_in_browser(LINK) is True


@pytest.mark.parametrize("platform", ["win32", "wsl", "linux"])
def test_a_link_with_shell_syntax_is_never_handed_to_an_opener(monkeypatch, opener, platform):
    started = []
    monkeypatch.setattr(login_module.os, "startfile", started.append, raising=False)
    if platform == "wsl":
        on(monkeypatch, "linux", which=RUNDLL_PATHS, WSL_DISTRO_NAME="Ubuntu")
    else:
        on(monkeypatch, platform, DISPLAY=":0")
    for link in SHELL_LINKS:
        assert open_in_browser(link) is False
    assert started == [] and opener.launched == []
    assert open_in_browser("https://app.skyportal.ai/cli/authorize/?code=6H2W-S9MK") is True
    assert open_in_browser("http://127.0.0.1:8935/cli/authorize/?code=6H2W-S9MK") is True


async def test_whoami_reports_roles(skyportal_home, protocol, requests_mock):
    save_credential("sk_ok")
    requests_mock.get(EFFECTIVE_URL, json=EFFECTIVE)
    account = structured(await call(make_server(), "whoami", protocol=protocol))
    assert account["username"] == "ana"
    assert account["email"] == "ana@example.com"
    assert account["permission_mode"] == "ask"
    assert account["read_only"] is False
    assert account["environments"] == {"Dev": "unrestricted", "Production": "read_only"}
    assert account["teams"][0]["name"] == "ml"
    assert account["teams"][0]["role"] == "maintainer"
    assert account["teams"][0]["environments"] == {"Production": "read_only", "Research": None, "Staging": "standard"}
    assert "sk_ok" not in str(account)


async def test_whoami_without_login_is_a_tool_error(skyportal_home, protocol):
    result = await call(make_server(), "whoami", protocol=protocol)
    assert result.is_error
    assert "Call the login tool" in result.content[0].text
