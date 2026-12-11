"""Skyportal authentication and headless-agent API client."""

import json
import mimetypes
import os
import secrets
import socket
import tempfile
import time
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from skyportalai import _env
from skyportalai._client import DEFAULT_BASE_URL, MARKETING_BASE_URL, _validate_base_url, normalize_base_url
from skyportalai._exceptions import SkyportalError
from skyportalai._version import __version__

# Mirrors MAX_FILE_SIZE_BYTES on the server; checked here so an oversized file is
# refused before it is read into memory.
MAX_UPLOAD_BYTES = 10 * 1024 * 1024


def _encode_multipart(parts: List[Any]) -> Any:
    """Build a multipart/form-data body. urllib has no multipart support of its own."""
    boundary = "----SkyportalBoundary" + secrets.token_hex(16)
    buffer = bytearray()
    for filename, content, content_type in parts:
        # The filename is quoted into a header, so a quote or newline in it would
        # let a crafted name inject headers or a second part.
        safe_name = filename.replace('"', "").replace("\r", "").replace("\n", "")
        buffer += ("--" + boundary + "\r\n").encode()
        buffer += (
            'Content-Disposition: form-data; name="files"; filename="{}"\r\n'.format(safe_name)
        ).encode()
        buffer += ("Content-Type: " + content_type + "\r\n\r\n").encode()
        buffer += content
        buffer += b"\r\n"
    buffer += ("--" + boundary + "--\r\n").encode()
    return bytes(buffer), "multipart/form-data; boundary=" + boundary

PRODUCTION_MARKETING_URL = MARKETING_BASE_URL
PRODUCTION_APP_URL = DEFAULT_BASE_URL
CLI_USER_AGENT = f"Skyportal-CLI/{__version__} (+https://app.skyportal.ai)"

CLI_LOGIN_START_PATH = "/api/v1/cli/login/start/"
CLI_LOGIN_POLL_PATH = "/api/v1/cli/login/poll/"
# A deployment that predates the handshake answers these with 404/405, and an
# edge or WAF in front of one can answer 403; either way there is no handshake to
# be had, so the caller falls back to the manual key page instead of failing.
_NO_HANDSHAKE_STATUSES = frozenset({403, 404, 405})
# Poll failures that say nothing about the authorization itself: a 502 from a
# proxy, a throttle, a dropped connection. They cost time, not the login.
_TRANSIENT_POLL_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
_MIN_POLL_INTERVAL = 1
_MAX_POLL_INTERVAL = 30

_BUSY_CHAT_STATUSES = {"processing", "uninitialized"}
_IMMEDIATE_CHAT_STATUSES = {"awaiting_approval", "error"}
_PERMISSION_MODES = frozenset({"ask", "autoapprove"})
_TERMINAL_MESSAGE_SETTLEMENT_ATTEMPTS = 5
_TERMINAL_MESSAGE_SETTLEMENT_INITIAL_DELAY = 0.25
_TERMINAL_MESSAGE_SETTLEMENT_MAX_DELAY = 2.0


class _NoRedirectHandler(HTTPRedirectHandler):
    """Keep Bearer credentials from being forwarded through HTTP redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Keep this module-level callable patchable in tests while using a redirect-safe
# opener in production. urllib's default redirect handler copies Authorization
# headers to the redirected request, including redirects to a different host.
urlopen = build_opener(_NoRedirectHandler).open


class PortalError(RuntimeError):
    """Raised when communication with Skyportal fails."""

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        code: Optional[str] = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.code = code


@dataclass(frozen=True)
class DeviceLogin:
    """A browser handshake the CLI is waiting on."""

    device_code: str
    user_code: str
    verification_uri: str
    verification_uri_complete: str
    interval: int
    expires_in: int


@dataclass(frozen=True)
class ChatTurnResult:
    """Result of one headless Skyportal agent turn."""

    chat_id: int
    status: str
    messages: List[Dict[str, Any]]
    pending_approvals: List[Dict[str, Any]]
    latest_sequence: int


def _is_transient(error: PortalError) -> bool:
    """Whether a failed poll says nothing about the authorization's state."""
    # status_code is None for connection failures and timeouts.
    return error.status_code is None or error.status_code in _TRANSIENT_POLL_STATUSES


def _device_login_key(payload: Dict[str, Any]) -> Optional[str]:
    """The API key of an approved handshake, None while pending, PortalError once it cannot succeed."""
    status = str(payload.get("status") or "")
    if status == "approved":
        key = str(payload.get("key") or "")
        if not key:
            raise PortalError("skyportalai approved the login but returned no API key")
        return key
    if status == "denied":
        raise PortalError("The login was denied in the browser. Nothing was saved.")
    if status == "expired":
        raise PortalError(
            "The login request expired before it was approved. "
            "Run 'skyportalai login' again."
        )
    return None


def _local_client_name() -> str:
    """The machine name shown on the approval page, so a user can recognise it."""
    try:
        return socket.gethostname()[:60]
    except OSError:
        return ""


class CredentialStore:
    """Persist API credentials with user-only file permissions."""

    @classmethod
    def get_path(cls) -> Path:
        return _env.config_path("credentials.json", "SKYPORTALAI_CREDENTIALS_PATH")

    @classmethod
    def load(cls) -> Optional[Dict[str, Any]]:
        path = cls.get_path()
        if not path.exists():
            return None
        try:
            with path.open(encoding="utf-8") as credentials_file:
                credentials = json.load(credentials_file)
        except (OSError, json.JSONDecodeError) as error:
            raise PortalError(f"Could not read skyportalai credentials from {path}: {error}") from error
        if not isinstance(credentials, dict):
            raise PortalError(f"Invalid skyportalai credentials in {path}: expected an object")
        return credentials

    @classmethod
    def save(cls, credentials: Dict[str, Any]) -> None:
        path = cls.get_path()
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, temporary_name = tempfile.mkstemp(
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as credentials_file:
                json.dump(credentials, credentials_file)
                credentials_file.flush()
                os.fsync(credentials_file.fileno())
            if os.name != "nt":
                temporary_path.chmod(0o600)
            os.replace(temporary_path, path)
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                temporary_path.unlink()
            except FileNotFoundError:
                pass
            raise

    @classmethod
    def clear(cls) -> None:
        try:
            cls.get_path().unlink()
        except FileNotFoundError:
            pass


class SkyportalClient:
    """Client for Skyportal API-key authentication and headless chat APIs."""

    def __init__(self, base_url: str, timeout: int = 30, user_agent: str = CLI_USER_AGENT):
        if timeout <= 0:
            raise PortalError("Request timeout must be greater than zero")
        self.base_url = normalize_base_url(base_url)
        try:
            _validate_base_url(self.base_url)
        except SkyportalError as error:
            raise PortalError(str(error)) from error
        self.timeout = timeout
        self.user_agent = user_agent

    def login(
        self,
        open_browser: bool = True,
        authorization_callback: Optional[Callable[[str, Optional[str]], None]] = None,
    ) -> Dict[str, Any]:
        """Open the page where a user can create a CLI API key."""
        verification_url = self.api_key_url()
        if authorization_callback:
            authorization_callback(verification_url, None)
        browser_opened = False
        if open_browser:
            try:
                browser_opened = bool(webbrowser.open(verification_url))
            except webbrowser.Error:
                browser_opened = False
        return {
            "verification_url": verification_url,
            "browser_opened": browser_opened,
        }

    def begin_device_login(self) -> Optional[DeviceLogin]:
        """Start a browser handshake, or None if this deployment has no endpoint.

        Returning None rather than raising is what lets `login` keep working
        against a Skyportal that has not deployed the handshake yet: the caller
        falls back to the key page and a pasted credential.
        """
        body = {"client_name": _local_client_name(), "client_version": __version__}
        try:
            payload = self._request(
                "POST", CLI_LOGIN_START_PATH, json_body=body, authenticated=False
            )
        except PortalError as error:
            if error.status_code in _NO_HANDSHAKE_STATUSES:
                return None
            raise
        if not isinstance(payload, dict):
            raise PortalError("skyportalai returned an unexpected login response")
        try:
            device_code = payload["device_code"]
            user_code = payload["user_code"]
            verification_uri = payload["verification_uri"]
            if not isinstance(device_code, str) or not device_code:
                raise PortalError("skyportalai returned an incomplete login response")
            if not isinstance(user_code, str) or not user_code:
                raise PortalError("skyportalai returned an incomplete login response")
            if not isinstance(verification_uri, str) or not verification_uri:
                raise PortalError("skyportalai returned an incomplete login response")
            return DeviceLogin(
                device_code=device_code,
                user_code=user_code,
                verification_uri=verification_uri,
                verification_uri_complete=str(
                    payload.get("verification_uri_complete") or verification_uri
                ),
                interval=int(payload.get("interval") or _MIN_POLL_INTERVAL),
                expires_in=int(payload.get("expires_in") or 600),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise PortalError("skyportalai returned an incomplete login response") from error

    def await_device_login(
        self,
        handshake: DeviceLogin,
        sleep: Callable[[float], None] = time.sleep,
    ) -> str:
        """Poll until the browser approves the handshake, returning the new API key."""
        interval = min(max(handshake.interval, _MIN_POLL_INTERVAL), _MAX_POLL_INTERVAL)
        deadline = time.monotonic() + max(handshake.expires_in, interval)
        backoff = interval
        while True:
            try:
                payload = self._request(
                    "POST",
                    CLI_LOGIN_POLL_PATH,
                    json_body={"device_code": handshake.device_code},
                    authenticated=False,
                )
            except PortalError as error:
                # One bad poll must not discard an approval the user may have
                # already given: a 502 or a dropped connection at second 30 of
                # 600 costs a retry, not the login. Anything that describes the
                # request itself (a 400, a vanished endpoint) still stops.
                if not _is_transient(error) or time.monotonic() >= deadline:
                    raise
                sleep(backoff)
                backoff = min(backoff * 2, _MAX_POLL_INTERVAL)
                continue
            backoff = interval
            payload = payload if isinstance(payload, dict) else {}
            key = _device_login_key(payload)
            if key is not None:
                return key
            if time.monotonic() >= deadline:
                raise PortalError(
                    "Timed out waiting for the browser to approve this login. "
                    "Run 'skyportalai login' again."
                )
            # The server may ask for a slower cadence than it first advertised.
            try:
                interval = min(max(int(payload.get("interval") or interval), _MIN_POLL_INTERVAL), _MAX_POLL_INTERVAL)
            except (TypeError, ValueError) as error:
                raise PortalError("skyportalai returned an invalid poll interval") from error
            sleep(interval)

    def poll_device_login(self, handshake: DeviceLogin) -> Optional[str]:
        """Poll the handshake once: the new API key once approved, None while it is still pending."""
        try:
            payload = self._request(
                "POST",
                CLI_LOGIN_POLL_PATH,
                json_body={"device_code": handshake.device_code},
                authenticated=False,
            )
        except PortalError as error:
            if _is_transient(error):
                return None
            raise
        return _device_login_key(payload if isinstance(payload, dict) else {})

    def open_verification_page(self, url: str) -> bool:
        """Open a handshake URL in the browser, reporting whether that worked."""
        try:
            return bool(webbrowser.open(url))
        except webbrowser.Error:
            return False

    def api_key_url(self) -> str:
        """Return the account API-key page used by the CLI."""
        return "{}/keys/?{}".format(self.base_url, urlencode({"source": "cli"}))

    def billing_url(self) -> str:
        """Return the billing/upgrade page the web chat's quota modal links to."""
        return "{}/billing/?{}".format(self.base_url, urlencode({"upgrade": "true"}))

    def set_access_token(self, access_token: str, validate: bool = True) -> None:
        """Validate and persist an API key or short-lived access token."""
        token = access_token.strip()
        if not token:
            raise PortalError("The API credential cannot be empty")
        self._reject_agent_token(token)
        if validate:
            self.validate_access_token(token)
        CredentialStore.save(
            {
                "access_token": token,
                "token_type": "Bearer",
                "base_url": self.base_url,
            }
        )

    def validate_access_token(self, access_token: str) -> None:
        """Verify a credential without replacing the current saved credential."""
        self._reject_agent_token(access_token)
        self._request(
            "GET",
            "/api/v1/experiments/my-servers/",
            authenticated=False,
            bearer_token=access_token,
        )

    def is_authenticated(self) -> bool:
        token = self._env_access_token()
        if not token:
            credentials = CredentialStore.load()
            if credentials:
                stored_base_url = credentials.get("base_url")
                if stored_base_url not in (None, self.base_url):
                    return False
                token = credentials.get("access_token")
        return bool(token and not token.startswith("agt_"))

    def logout(self) -> None:
        """Remove locally stored API credentials."""
        CredentialStore.clear()

    def get_github_token_status(self) -> Dict[str, Any]:
        """Return whether a GitHub PAT is saved and its masked value."""
        return self._request("GET", "/api/v1/agent/github-token/")

    def save_github_token(self, token: str, repo: Optional[str] = None) -> Dict[str, Any]:
        """Validate and persist a GitHub Personal Access Token on the server.

        Raises PortalError with status_code=400 when the token is invalid or
        lacks the required scopes (the server validates it against GitHub).
        """
        body: Dict[str, Any] = {"token": token}
        if repo is not None:
            body["repo"] = repo
        return self._request("POST", "/api/v1/agent/github-token/save/", json_body=body)

    def delete_github_token(self) -> None:
        """Remove the stored GitHub Personal Access Token from the server."""
        self._request("DELETE", "/api/v1/agent/github-token/delete/")

    def collect_agent_token(self, handle: str) -> Dict[str, Any]:
        """Redeem a one-time agent-token delivery from chat; the raw key comes back exactly once."""
        # The handle goes in the body, never the URL: request paths end up in logs.
        return self._request("POST", "/api/v1/agent-tokens/collect/", json_body={"handle": handle})

    def get_permission_mode(self) -> str:
        """Return the account's shared agent-approval mode."""
        payload = self._request("GET", "/api/v1/agent/permission/")
        return self._parse_permission_mode(payload)

    def set_permission_mode(self, mode: str) -> str:
        """Persist ``ask`` or ``autoapprove`` for the authenticated account."""
        if mode not in _PERMISSION_MODES:
            raise PortalError("Permission mode must be 'ask' or 'autoapprove'")
        payload = self._request(
            "PUT",
            "/api/v1/agent/permission/",
            json_body={"permission_mode": mode},
        )
        return self._parse_permission_mode(payload)

    @staticmethod
    def _parse_permission_mode(payload: Any) -> str:
        mode = payload.get("permission_mode") if isinstance(payload, dict) else None
        if mode not in _PERMISSION_MODES:
            raise PortalError("skyportalai returned an invalid permission mode")
        return str(mode)

    def agents(self) -> List[Dict[str, str]]:
        """Describe the single Skyportal ReAct agent."""
        return [{"id": "skyportal", "name": "skyportalai agent", "status": "ready"}]

    def servers(self) -> Any:
        """List servers owned by the authenticated user."""
        return self._request("GET", "/api/v1/experiments/my-servers/")

    def create_chat(
        self,
        message: str,
        server_id: Optional[int] = None,
        *,
        server_ids: Optional[List[int]] = None,
        active_server_id: Optional[int] = None,
        active_host_id: Optional[int] = None,
        selected_namespaces: Optional[Dict[Any, List[str]]] = None,
        local_session: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Create a headless chat and atomically scope its first turn; `local_session` binds it to this CLI."""
        if server_id is not None and server_ids is not None:
            raise PortalError("Use server_id or server_ids, not both")
        if server_ids is None and (
            active_server_id is not None
            or active_host_id is not None
            or selected_namespaces is not None
            or local_session is not None
        ):
            raise PortalError(
                "server_ids is required with active_server_id, active_host_id, "
                "selected_namespaces or local_session"
            )
        body: Dict[str, Any] = {"message": message}
        if server_id is not None:
            body["server_id"] = server_id
        if server_ids is not None:
            deduped = list(dict.fromkeys(int(value) for value in server_ids))
            body["selected_server_ids"] = deduped
            if active_server_id is None and deduped:
                active_server_id = deduped[0]
        if active_server_id is not None:
            body["active_server_id"] = active_server_id
        if active_host_id is not None:
            body["active_host_id"] = active_host_id
        if selected_namespaces is not None:
            body["selected_namespaces"] = selected_namespaces
        if local_session is not None:
            body["local_session"] = local_session
        return self._request("POST", "/api/v1/agent/chat/", json_body=body)

    def send_chat_message(
        self, chat_id: int, message: str, local_session: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Send a follow-up message to a headless chat, binding it to this CLI's session when given."""
        body: Dict[str, Any] = {"message": message}
        if local_session is not None:
            body["local_session"] = local_session
        return self._request(
            "POST",
            "/api/v1/agent/chat/{}/message/".format(chat_id),
            json_body=body,
        )

    def connect_local_machine(
        self,
        instance: str,
        *,
        machine_id: str,
        name: str,
        platform: str,
        shell: str,
        repo: Optional[Dict[str, str]],
        repo_settings: Optional[Dict[str, str]] = None,
        local_settings: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """Register this machine (on first use) and open this process's session on it."""
        body: Dict[str, Any] = {"machine_id": machine_id, "name": name, "platform": platform, "shell": shell}
        if repo is not None:
            body["repo"] = repo
        if repo_settings is not None:
            body["repo_settings"] = repo_settings
        if local_settings is not None:
            body["local_settings"] = local_settings
        return self._request(
            "POST", "/api/v1/agent/local/connect/", json_body=body, extra_headers={"X-Agent-Instance": instance},
        )

    def local_machine_heartbeat(self, server_id: int, instance: str, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Tell Skyportal this session is alive; `timeout` replaces the client's own for each socket operation."""
        return self._request(
            "POST",
            "/api/v1/agent/local/{}/heartbeat/".format(server_id),
            json_body={},
            extra_headers={"X-Agent-Instance": instance},
            timeout=timeout,
        )

    def start_local_command(self, server_id: int, instance: str, command_id: object) -> Dict[str, Any]:
        """Ask Skyportal whether a leased command may start now; a PortalError says it may not."""
        return self._request(
            "POST",
            "/api/v1/agent/local/{}/commands/{}/start/".format(server_id, command_id),
            json_body={},
            extra_headers={"X-Agent-Instance": instance},
        )

    def disconnect_local_machine(self, server_id: int, instance: str) -> Dict[str, Any]:
        """Close this session; Skyportal withdraws the commands it still held."""
        return self._request(
            "POST",
            "/api/v1/agent/local/{}/disconnect/".format(server_id),
            json_body={},
            extra_headers={"X-Agent-Instance": instance},
        )

    def bearer_token(self) -> str:
        """The credential this client sends, for a component that talks to Skyportal over its own transport."""
        return self._access_token()

    def upload_chat_files(self, chat_id: int, paths: List[str]) -> Dict[str, Any]:
        """Attach files to a chat. Logs, CSV, JSON, YAML and images all work."""
        parts = []
        for raw_path in paths:
            path = Path(raw_path).expanduser()
            if not path.is_file():
                raise PortalError("No such file: {}".format(raw_path))
            size = path.stat().st_size
            if size == 0:
                raise PortalError("{} is empty".format(path.name))
            # Checked before reading so a huge file is refused rather than loaded
            # into memory only to be rejected by the server.
            if size > MAX_UPLOAD_BYTES:
                raise PortalError(
                    "{} is {:.0f} MB; the limit is {} MB".format(
                        path.name, size / 1e6, MAX_UPLOAD_BYTES // 1_000_000
                    )
                )
            guessed = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            parts.append((path.name, path.read_bytes(), guessed))

        body, content_type = _encode_multipart(parts)
        return self._request(
            "POST",
            "/api/v1/agent/chat/{}/upload/".format(chat_id),
            body=body,
            content_type=content_type,
        )

    def chat_status(
        self,
        chat_id: int,
        *,
        after_sequence: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Get workflow status, optionally with incremental messages."""
        path = "/api/v1/agent/chat/{}/status/".format(chat_id)
        if after_sequence is not None:
            path += "?" + urlencode({"after_sequence": after_sequence})
        return self._request("GET", path)

    def get_execution_status(self, chat_id: int) -> Dict[str, Any]:
        """Get detailed execution state for an explicit status inspection."""
        return self._request(
            "GET",
            "/api/v1/agent/chat/{}/execution-status/".format(chat_id),
        )

    def chat_messages(self, chat_id: int, after_sequence: int = 0) -> Dict[str, Any]:
        """Get messages created after the supplied sequence cursor."""
        query = urlencode({"after_sequence": after_sequence, "limit": 500})
        return self._request(
            "GET",
            "/api/v1/agent/chat/{}/messages/?{}".format(chat_id, query),
        )

    def submit_chat_approval(
        self,
        chat_id: int,
        approval: Dict[str, Any],
        decision: str,
        *,
        autoapproved: bool = False,
        rejection_reason: Optional[str] = None,
        namespace: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Approve or reject one pending headless-agent action.

        ``namespace`` is the pick for a scope approval that asks for one
        (skyportal-website#3724).
        """
        approval_id = quote(str(approval.get("approval_id", "")), safe="")
        body: Dict[str, Any] = {
            "decision": decision,
            "type": approval.get("type", "bash_command"),
        }
        if approval.get("command"):
            body["command"] = approval["command"]
        if autoapproved:
            body["autoapproved"] = True
        if rejection_reason and decision == "rejected":
            body["rejection_reason"] = rejection_reason
        if namespace and decision == "approved":
            body["namespace"] = namespace
        return self._request(
            "POST",
            "/api/v1/agent/chat/{}/approve/{}/".format(chat_id, approval_id),
            json_body=body,
        )

    def select_chat_server(self, chat_id: int, server_id: int) -> Dict[str, Any]:
        """Select an owned server for subsequent agent execution."""
        return self._request(
            "POST",
            "/api/v1/agent/chat/{}/select-server/".format(chat_id),
            json_body={"server_id": server_id},
        )

    def select_chat_servers(
        self,
        chat_id: int,
        server_ids: List[int],
        *,
        active_server_id: Optional[int] = None,
        active_host_id: Optional[int] = None,
        selected_namespaces: Optional[Dict[Any, List[str]]] = None,
    ) -> Dict[str, Any]:
        """Replace an existing chat's complete multi-server scope."""
        deduped = list(dict.fromkeys(int(value) for value in server_ids))
        body: Dict[str, Any] = {"selected_server_ids": deduped}
        if active_server_id is None and deduped:
            active_server_id = deduped[0]
        if active_server_id is not None:
            body["active_server_id"] = active_server_id
        if active_host_id is not None:
            body["active_host_id"] = active_host_id
        if selected_namespaces is not None:
            body["selected_namespaces"] = selected_namespaces
        return self._request(
            "POST",
            "/api/v1/agent/chat/{}/select-servers/".format(chat_id),
            json_body=body,
        )

    def wait_for_chat(
        self,
        chat_id: int,
        after_sequence: int = 0,
        timeout: Optional[float] = None,
        poll_interval: float = 1,
        on_progress: Optional[Callable[[List[Dict[str, Any]]], None]] = None,
        on_status: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> ChatTurnResult:
        """Poll a headless chat until it completes, pauses, or fails.

        While the workflow is busy, persisted messages are fetched alongside
        its lightweight status. ``on_progress`` receives each newly observed
        message batch at most once, while ``on_status`` receives each current
        workflow snapshot so interactive clients can display the active plan
        step or command without exposing private model reasoning. Callback
        failures never interrupt the remote turn. The returned result retains
        all observed messages regardless of callback delivery, and
        ``latest_sequence`` covers that complete set so renderers can
        deduplicate by sequence. The timeout is an idle deadline and is
        extended by a new message batch or a real workflow-status transition.
        ``None`` disables that deadline.
        """
        deadline = time.monotonic() + timeout if timeout is not None else None
        state: Dict[str, Any] = {"status": "processing", "pending_approvals": []}
        previous_status: Optional[str] = None
        latest_sequence = after_sequence
        result_messages: List[Dict[str, Any]] = []

        def fetch_new_messages(
            *,
            deliver_progress: bool,
            payload: Optional[Dict[str, Any]] = None,
        ) -> tuple[List[Dict[str, Any]], bool]:
            """Fetch, order, and record messages strictly beyond the local cursor."""
            nonlocal deadline, latest_sequence

            if not isinstance(payload, dict) or "messages" not in payload:
                payload = self.chat_messages(chat_id, after_sequence=latest_sequence)
            raw_messages = payload.get("messages", []) if isinstance(payload, dict) else []
            sequenced: List[tuple[int, Dict[str, Any]]] = []
            for message in raw_messages if isinstance(raw_messages, list) else []:
                if not isinstance(message, dict):
                    continue
                try:
                    sequence = int(message.get("sequence"))
                except (TypeError, ValueError):
                    continue
                if sequence > latest_sequence:
                    sequenced.append((sequence, message))

            batch: List[Dict[str, Any]] = []
            batch_sequences = set()
            for sequence, message in sorted(sequenced, key=lambda item: item[0]):
                if sequence in batch_sequences:
                    continue
                batch_sequences.add(sequence)
                batch.append(message)

            if batch:
                latest_sequence = max(batch_sequences)
                if timeout is not None:
                    deadline = time.monotonic() + timeout

                result_messages.extend(batch)
                if deliver_progress and on_progress is not None:
                    try:
                        on_progress(batch)
                    except Exception:
                        # Progress rendering is additive and the complete
                        # batch remains available in the final result.
                        pass

            has_more = bool(payload.get("has_more")) if isinstance(payload, dict) else False
            return batch, has_more

        while True:
            if deadline is not None and time.monotonic() >= deadline:
                raise PortalError(
                    "skyportalai has made no progress for {} seconds. Chat #{} remains available.".format(
                        f"{timeout:g}", chat_id
                    )
                )

            state = self.chat_status(chat_id, after_sequence=latest_sequence)
            if on_status is not None:
                try:
                    on_status(state)
                except Exception:
                    pass
            status = str(state.get("status", "unknown"))
            if (
                timeout is not None
                and previous_status is not None
                and status != previous_status
            ):
                deadline = time.monotonic() + timeout
            previous_status = status

            if status not in _BUSY_CHAT_STATUSES:
                break

            while True:
                batch, has_more = fetch_new_messages(
                    deliver_progress=True,
                    payload=state,
                )
                state = {}
                if not has_more or not batch:
                    break
            time.sleep(poll_interval)

        # Approval and error states already contain the information the caller
        # needs to act. One persisted-message fetch is useful context, but a
        # consistency-settlement delay would only make the prompt/error noisy.
        if status in _IMMEDIATE_CHAT_STATUSES:
            fetch_new_messages(deliver_progress=False, payload=state)
        else:
            # A terminal status write can win a short race with its final
            # persisted message. Settle that race with a small fixed budget
            # independent of the (possibly disabled or exhausted) idle timeout.
            settlement_delay = _TERMINAL_MESSAGE_SETTLEMENT_INITIAL_DELAY
            messages_seen_before_terminal = bool(result_messages)
            for attempt in range(_TERMINAL_MESSAGE_SETTLEMENT_ATTEMPTS):
                batch, has_more = fetch_new_messages(
                    deliver_progress=False,
                    payload=state,
                )
                state = {}
                if batch:
                    while has_more:
                        next_batch, has_more = fetch_new_messages(deliver_progress=False)
                        if not next_batch:
                            break
                    break
                # Earlier rows can be only the user's own prompt or an
                # intermediate thought/tool call. Always allow one short
                # retry after an empty terminal fetch so those rows cannot
                # suppress the final assistant-message settlement entirely.
                if messages_seen_before_terminal and attempt >= 1:
                    break
                if attempt + 1 < _TERMINAL_MESSAGE_SETTLEMENT_ATTEMPTS:
                    time.sleep(settlement_delay)
                    settlement_delay = min(
                        settlement_delay * 2,
                        _TERMINAL_MESSAGE_SETTLEMENT_MAX_DELAY,
                    )

        pending = state.get("pending_approvals", [])
        if not isinstance(pending, list):
            pending = []
        return ChatTurnResult(
            chat_id=chat_id,
            status=status,
            messages=result_messages,
            pending_approvals=[item for item in pending if isinstance(item, dict)],
            latest_sequence=latest_sequence,
        )

    def begin_chat_turn(
        self,
        message: str,
        chat_id: Optional[int] = None,
        server_id: Optional[int] = None,
        *,
        server_ids: Optional[List[int]] = None,
        active_server_id: Optional[int] = None,
        active_host_id: Optional[int] = None,
        selected_namespaces: Optional[Dict[Any, List[str]]] = None,
        local_session: Optional[Dict[str, Any]] = None,
    ) -> int:
        """Start or continue a chat and return its ID without waiting.

        Splitting this from the wait lets an interactive caller hold the chat
        ID up front, so it can cancel the turn while the agent is still working.
        """
        if chat_id is None:
            if (
                server_ids is None
                and active_server_id is None
                and active_host_id is None
                and selected_namespaces is None
                and local_session is None
            ):
                started = self.create_chat(message, server_id=server_id)
            else:
                started = self.create_chat(
                    message,
                    server_id=server_id,
                    server_ids=server_ids,
                    active_server_id=active_server_id,
                    active_host_id=active_host_id,
                    selected_namespaces=selected_namespaces,
                    local_session=local_session,
                )
            try:
                return int(started["chat_id"])
            except (KeyError, TypeError, ValueError) as error:
                raise PortalError("skyportalai did not return a valid chat ID") from error
        self.send_chat_message(chat_id, message, local_session=local_session)
        return chat_id

    def cancel_chat(self, chat_id: int, reason: Optional[str] = None) -> Dict[str, Any]:
        """Ask the server to cancel the active workflow for a chat."""
        body: Dict[str, Any] = {}
        if reason:
            body["reason"] = reason
        return self._request(
            "POST",
            "/api/v1/agent/chat/{}/cancel/".format(chat_id),
            json_body=body,
        )

    def run_chat_turn(
        self,
        message: str,
        chat_id: Optional[int] = None,
        after_sequence: int = 0,
        server_id: Optional[int] = None,
        timeout: Optional[float] = None,
        poll_interval: float = 1,
        on_progress: Optional[Callable[[List[Dict[str, Any]]], None]] = None,
        on_status: Optional[Callable[[Dict[str, Any]], None]] = None,
        *,
        server_ids: Optional[List[int]] = None,
        active_server_id: Optional[int] = None,
        active_host_id: Optional[int] = None,
        selected_namespaces: Optional[Dict[Any, List[str]]] = None,
    ) -> ChatTurnResult:
        """Start or continue a chat and wait for the resulting agent turn."""
        chat_id = self.begin_chat_turn(
            message,
            chat_id=chat_id,
            server_id=server_id,
            server_ids=server_ids,
            active_server_id=active_server_id,
            active_host_id=active_host_id,
            selected_namespaces=selected_namespaces,
        )
        return self.wait_for_chat(
            chat_id,
            after_sequence=after_sequence,
            timeout=timeout,
            poll_interval=poll_interval,
            on_progress=on_progress,
            on_status=on_status,
        )

    @staticmethod
    def assistant_text(messages: List[Dict[str, Any]]) -> str:
        """Extract text from the newest assistant message."""
        assistants = [message for message in messages if message.get("role") == "assistant"]
        if not assistants:
            return ""
        latest = max(assistants, key=lambda message: int(message.get("sequence", 0)))
        content = latest.get("content", [])
        if isinstance(content, str):
            return content
        if not isinstance(content, list):
            return ""
        return "\n".join(
            str(block.get("text", ""))
            for block in content
            if isinstance(block, dict) and block.get("type") == "text" and block.get("text")
        )

    def _access_token(self) -> str:
        token = self._env_access_token()
        if not token:
            credentials = CredentialStore.load()
            if not credentials or not credentials.get("access_token"):
                raise PortalError("Not connected. Run 'skyportalai login' first.")
            stored_url = credentials.get("base_url")
            # self.base_url is already normalized, so the stored value has to be
            # too: a credential saved as the marketing host names this same
            # deployment, and re-running login would only save it again.
            if stored_url is not None and normalize_base_url(str(stored_url)) != self.base_url:
                raise PortalError(
                    "Stored credentials belong to another skyportalai deployment "
                    "({}), but this session targets {}. Run 'skyportalai logout' to "
                    "clear them ({}), or 'skyportalai login' to replace them.".format(
                        stored_url, self.base_url, CredentialStore.get_path()
                    )
                )
            token = str(credentials["access_token"])
        self._reject_agent_token(token)
        return token

    @staticmethod
    def _env_access_token() -> Optional[str]:
        token = _env.get("SKYPORTALAI_ACCESS_TOKEN")
        if token:
            return token
        return _env.get("SKYPORTALAI_API_KEY")

    def _reject_agent_token(self, token: str) -> None:
        if token.startswith("agt_"):
            raise PortalError(
                "Agent deployment tokens (agt_) only upload observability data and cannot "
                "authenticate the skyportalai CLI. Create an account API key (sk_) at {}.".format(
                    self.api_key_url()
                )
            )

    def _request(
        self,
        method: str,
        path: str,
        json_body: Optional[Dict[str, Any]] = None,
        authenticated: bool = True,
        bearer_token: Optional[str] = None,
        body: Optional[bytes] = None,
        content_type: Optional[str] = None,
        extra_headers: Optional[Dict[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> Any:
        headers = {
            "Accept": "application/json",
            "User-Agent": self.user_agent,
            **(extra_headers or {}),
        }
        data = None
        if body is not None:
            data = body
            headers["Content-Type"] = content_type or "application/octet-stream"
        elif json_body is not None:
            data = json.dumps(json_body).encode()
            headers["Content-Type"] = "application/json"
        if bearer_token:
            headers["Authorization"] = "Bearer " + bearer_token
        elif authenticated:
            headers["Authorization"] = "Bearer " + self._access_token()

        request = Request(
            "{}{}".format(self.base_url, path),
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with urlopen(request, timeout=timeout or self.timeout) as response:
                status = response.status
                content = response.read()
                if status >= 300:
                    raise PortalError(
                        "skyportalai request failed ({})".format(status),
                        status_code=status,
                    )
                try:
                    return json.loads(content.decode()) if content else {}
                except (json.JSONDecodeError, UnicodeDecodeError) as error:
                    raise PortalError(
                        "skyportalai returned a non-JSON response ({})".format(status),
                        status_code=status,
                    ) from error
        except HTTPError as error:
            code = None
            try:
                payload = json.loads(error.read().decode())
                code = payload.get("code") if isinstance(payload, dict) else None
                message = (
                    payload.get("error_description")
                    or payload.get("error")
                    or payload.get("message")
                    or payload.get("detail")
                )
            except (json.JSONDecodeError, UnicodeDecodeError):
                message = None
            raise PortalError(
                str(message) if message else "skyportalai request failed ({})".format(error.code),
                status_code=error.code,
                code=str(code) if code else None,
            ) from error
        except URLError as error:
            raise PortalError("Could not connect to skyportalai: {}".format(error.reason)) from error
        except TimeoutError as error:
            raise PortalError("Could not connect to skyportalai: request timed out") from error
