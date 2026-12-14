"""The `login` and `whoami` tools: sign in through the browser without the key reaching the model."""

import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from typing import Literal, NamedTuple
from urllib.parse import urlsplit

import anyio
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel

from .._client import describe_base_url
from .._exceptions import AuthenticationError
from ..shell.portal import DeviceLogin, PortalError, SkyportalClient
from ..types import EffectivePermissions
from .server import app_state
from .session import SkyportalSession, skyportal_errors
from .settings import ServerSettings

OPENER_CHECK_SECONDS = 2.0


_PLAIN_URL = re.compile(r"[A-Za-z0-9\-._~:/?#\[\]&=+%]+")


def _may_open(url: str) -> bool:
    """Only a link a browser should open: plain URL text, https or http on a loopback host.

    Some openers pass the link to a shell, so a quote, `$`, backtick or space must never reach one.
    """
    if not _PLAIN_URL.fullmatch(url):
        return False
    try:
        scheme = urlsplit(url).scheme
        return scheme == "https" or (scheme == "http" and describe_base_url(url)[1])
    except ValueError:
        return False


def _in_wsl() -> bool:
    if sys.platform != "linux":
        return False
    return bool(os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP")) or (
        "microsoft" in platform.release().lower()
    )


def _start(argv: list[str], *, wait: bool) -> bool:
    """Start an opener with its output away from the MCP stream. With wait, True unless it exits with an error."""
    try:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        if not wait:
            return True
        try:
            return process.wait(timeout=OPENER_CHECK_SECONDS) == 0
        except subprocess.TimeoutExpired:
            return True
    except OSError:
        return False


def open_in_browser(url: str) -> bool:
    """Open a link in the default browser. True only when a browser is opening it."""
    if not _may_open(url):
        return False
    if sys.platform == "win32":
        try:
            os.startfile(url)
        except OSError:
            return False
        return True
    if _in_wsl():
        wslview = shutil.which("wslview")
        if wslview:
            return _start([wslview, url], wait=True)
        explorer = shutil.which("explorer.exe")
        return _start([explorer, url], wait=False) if explorer else False
    if sys.platform == "darwin":
        return _start(["open", url], wait=True)
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    return _start(["xdg-open", url], wait=True)


class Pending(NamedTuple):
    login: DeviceLogin
    new: bool
    browser_opened: bool


class LoginFlow:
    """The device code waiting for approval, kept from one `login` call to the next."""

    def __init__(self, open_url: Callable[[str], bool], clock: Callable[[], float] = time.monotonic):
        self._open_url = open_url
        self._clock = clock
        self._lock = threading.Lock()
        self._login: DeviceLogin | None = None
        self._browser_opened = False
        self._expires_at = 0.0

    def current(self, portal: SkyportalClient) -> Pending | None:
        """The code to approve: the pending one, or a new one that opens the browser. None without code login."""
        with self._lock:
            if self._login is not None and self._clock() < self._expires_at:
                return Pending(self._login, new=False, browser_opened=self._browser_opened)
            self._login = None
            login = portal.begin_device_login()
            if login is None:
                return None
            self._browser_opened = self._open_url(login.verification_uri_complete)
            self._login = login
            self._expires_at = self._clock() + login.expires_in
            return Pending(login, new=True, browser_opened=self._browser_opened)

    def forget(self) -> None:
        with self._lock:
            self._login = None


class LoginResult(BaseModel):
    status: Literal["signed_in", "already_signed_in", "waiting", "unavailable"]
    username: str | None = None
    verification_url: str | None = None
    user_code: str | None = None
    message: str


class TeamAccess(BaseModel):
    name: str
    role: str
    environments: dict[str, str | None]


class Account(BaseModel):
    username: str
    email: str
    permission_mode: str
    read_only: bool
    environments: dict[str, str]
    teams: list[TeamAccess]


def _account(permissions: EffectivePermissions) -> Account:
    return Account(
        username=permissions.username,
        email=permissions.email,
        permission_mode=permissions.permission_mode,
        read_only=permissions.read_only_mode,
        environments=permissions.own_environments,
        teams=[TeamAccess(name=t.name, role=t.role, environments=t.environments) for t in permissions.teams],
    )


def _effective_permissions(session: SkyportalSession) -> EffectivePermissions:
    with session.api() as api:
        return api.get_effective_permissions()


def _signed_in_as(session: SkyportalSession) -> str:
    return _effective_permissions(session).username


def _check_saved_login(session: SkyportalSession) -> LoginResult | None:
    """A result when no browser is needed. None when there is no credential that works."""
    try:
        permissions = _effective_permissions(session)
    except (ToolError, AuthenticationError):
        env_message = session.rejected_env_message()
        if env_message:
            return LoginResult(status="unavailable", message=env_message)
        return None
    return LoginResult(
        status="already_signed_in",
        username=permissions.username,
        message=f"Already signed in as {permissions.username}. Nothing changed.",
    )


def _waiting(login: DeviceLogin) -> LoginResult:
    url = login.verification_uri_complete
    return LoginResult(
        status="waiting",
        verification_url=url,
        user_code=login.user_code,
        message=(
            f"Open {url} and approve the code {login.user_code}. "
            "If you create an account there, open the link again after signing up. Then call login again."
        ),
    )


def _wait_seconds(pending: Pending, settings: ServerSettings) -> float:
    """How long to wait for approval: not at all when the person has no browser to approve in."""
    if not pending.new:
        return settings.login_wait_seconds
    if not pending.browser_opened:
        return 0.0
    return min(settings.login_first_wait_seconds, settings.login_wait_seconds)


async def login(ctx: Context) -> LoginResult:
    """Sign in to skyportalai in the browser, or say that the person is already signed in. The API key is saved on this machine and never shown."""
    state = app_state(ctx)
    session, flow, settings = state.session, state.login, state.settings
    with skyportal_errors(session):
        portal = session.portal()
        existing = await anyio.to_thread.run_sync(_check_saved_login, session)
        if existing is not None:
            return existing
        pending = await anyio.to_thread.run_sync(flow.current, portal)
        if pending is None:
            return LoginResult(
                status="unavailable",
                message=(
                    "This skyportalai deployment has no browser login. "
                    f"Create an API key at {portal.api_key_url()} and have the person put it in this server's settings "
                    "(the `api_key` setting of the skyportalai plugin in Claude Code). Never paste the key into the chat."
                ),
            )
        handshake = pending.login
        deadline = anyio.current_time() + _wait_seconds(pending, settings)
        pause = settings.login_poll_interval if settings.login_poll_interval is not None else handshake.interval
        while True:
            try:
                key = await anyio.to_thread.run_sync(portal.poll_device_login, handshake)
            except PortalError:
                flow.forget()
                raise
            if key is not None:
                await anyio.to_thread.run_sync(portal.set_access_token, key, True)
                flow.forget()
                username = await anyio.to_thread.run_sync(_signed_in_as, session)
                return LoginResult(
                    status="signed_in",
                    username=username,
                    message=f"Signed in just now as {username}.",
                )
            if anyio.current_time() >= deadline:
                return _waiting(handshake)
            await anyio.sleep(pause)


async def whoami(ctx: Context) -> Account:
    """Show the signed-in account, its approval mode and what its roles allow in each environment."""
    session = app_state(ctx).session
    with skyportal_errors(session):
        permissions = await anyio.to_thread.run_sync(_effective_permissions, session)
    return _account(permissions)
