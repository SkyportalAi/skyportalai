"""The `login` and `whoami` tools: sign in through the browser without the key reaching the model."""

import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from typing import Literal

import anyio
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel

from .. import _env
from .._exceptions import AuthenticationError, SkyportalError
from ..shell.portal import DeviceLogin, PortalError, SkyportalClient
from ..types import EffectivePermissions
from .server import app_state
from .session import SkyportalSession, skyportal_errors

KEY_REJECTED = (
    "The API key in the plugin settings was rejected. "
    "Change it in the plugin settings, or clear it to sign in with the browser."
)


def open_in_browser(url: str) -> bool:
    """Open a link in the default browser without letting the browser write to the MCP stream."""
    try:
        if sys.platform == "win32":
            os.startfile(url)
        else:
            opener = "open" if sys.platform == "darwin" else "xdg-open"
            subprocess.Popen(
                [opener, url],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
    except OSError:
        return False
    return True


class LoginFlow:
    """The device code waiting for approval, kept from one `login` call to the next."""

    def __init__(self, open_url: Callable[[str], bool], clock: Callable[[], float] = time.monotonic):
        self._open_url = open_url
        self._clock = clock
        self._lock = threading.Lock()
        self._login: DeviceLogin | None = None
        self._expires_at = 0.0

    def current(self, portal: SkyportalClient) -> DeviceLogin | None:
        """The code to approve: the pending one, or a new one that opens the browser. None without code login."""
        with self._lock:
            if self._login is not None and self._clock() < self._expires_at:
                return self._login
            self._login = None
            login = portal.begin_device_login()
            if login is None:
                return None
            self._open_url(login.verification_uri_complete)
            self._login = login
            self._expires_at = self._clock() + login.expires_in
            return login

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


def _signed_in_as(session: SkyportalSession) -> str | None:
    try:
        return _effective_permissions(session).username
    except (SkyportalError, ToolError):
        return None


def _check_saved_login(session: SkyportalSession) -> LoginResult | None:
    """A result when no browser is needed. None when there is no credential that works."""
    try:
        permissions = _effective_permissions(session)
    except ToolError:
        return None
    except AuthenticationError:
        if _env.get("SKYPORTALAI_API_KEY"):
            return LoginResult(status="unavailable", message=KEY_REJECTED)
        return None
    return LoginResult(
        status="already_signed_in",
        username=permissions.username,
        message=f"Already signed in as {permissions.username}.",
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


async def login(ctx: Context) -> LoginResult:
    """Sign in to skyportalai in the browser. The API key is saved on this machine and never shown."""
    state = app_state(ctx)
    session, flow, settings = state.session, state.login, state.settings
    portal = session.portal()
    with skyportal_errors(session):
        existing = await anyio.to_thread.run_sync(_check_saved_login, session)
        if existing is not None:
            return existing
        handshake = await anyio.to_thread.run_sync(flow.current, portal)
        if handshake is None:
            return LoginResult(
                status="unavailable",
                message=f"This skyportalai deployment has no browser login. Create an API key at {portal.api_key_url()}.",
            )
        deadline = anyio.current_time() + settings.login_wait_seconds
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
                    message=f"Signed in{f' as {username}' if username else ''}.",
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
