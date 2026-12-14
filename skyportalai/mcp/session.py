"""The skyportalai deployment the server talks to, with the credential read again on every call."""

import re
from collections.abc import Iterator
from contextlib import contextmanager

from mcp.server.mcpserver.exceptions import ToolError

from .. import _env
from .._client import DEFAULT_BASE_URL, Skyportal, normalize_base_url
from .._exceptions import APIConnectionError, APIError, AuthenticationError, SkyportalError
from ..shell.portal import CredentialStore, PortalError, SkyportalClient
from .settings import MCP_USER_AGENT

NOT_SIGNED_IN = "Not signed in to skyportalai. Call the login tool, or tell the person to run /skyportalai:setup."
KEY_REJECTED = (
    "The API key in the plugin settings was rejected. "
    "Change it in the plugin settings, or clear it to sign in with the browser."
)
ACCESS_TOKEN_REJECTED = (
    "The access token in SKYPORTALAI_ACCESS_TOKEN was rejected. Replace it, or unset it to sign in with the browser."
)
REFUSAL_LIMIT = 500
_USERINFO = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^/\s]*@")
# In the order the client reads them.
ENV_CREDENTIALS = {"SKYPORTALAI_ACCESS_TOKEN": ACCESS_TOKEN_REJECTED, "SKYPORTALAI_API_KEY": KEY_REJECTED}


class SkyportalSession:
    """One skyportalai deployment. A login made elsewhere while the server runs counts from the next call."""

    def __init__(self, base_url: str | None = None):
        self.base_url = normalize_base_url(base_url or _env.get("SKYPORTALAI_BASE_URL") or DEFAULT_BASE_URL)

    def portal(self) -> SkyportalClient:
        return SkyportalClient(self.base_url, user_agent=MCP_USER_AGENT)

    def api(self) -> Skyportal:
        """An SDK client with the credential in effect right now."""
        try:
            portal = self.portal()
            if not _has_credential():
                raise ToolError(NOT_SIGNED_IN)
            token = portal.bearer_token()
        except PortalError as error:
            raise ToolError(str(error)) from error
        return Skyportal(api_key=token, base_url=self.base_url, user_agent=MCP_USER_AGENT)

    def credential_source(self) -> str | None:
        """Where the credential in use comes from: an environment variable, "saved", or None. Same order as the client."""
        for name in ENV_CREDENTIALS:
            if _env.get(name):
                return name
        saved = CredentialStore.load()
        return "saved" if saved and saved.get("access_token") else None

    def rejected_env_message(self) -> str | None:
        """What to tell the person when the credential from the environment fails, or None for the saved login."""
        return ENV_CREDENTIALS.get(self.credential_source())

    def chat_url(self) -> str:
        return f"{self.base_url}/agent/"


def refusal_text(error: APIError) -> str | None:
    """Everything the backend said when it refused a request (a 4xx with an `error` text), without URL userinfo."""
    body = error.body
    if error.status_code is None or not 400 <= error.status_code < 500 or not isinstance(body, dict):
        return None
    text = body.get("error")
    if not isinstance(text, str) or not text.strip():
        return None
    return _USERINFO.sub(r"\1", text.strip())


def refusal_line(text: str) -> str:
    return "skyportalai refused the request: " + text[:REFUSAL_LIMIT]


def refusal_message(error: APIError) -> str | None:
    text = refusal_text(error)
    return None if text is None else refusal_line(text)


def _has_credential() -> bool:
    """Whether any credential is set or saved, even one that is no good here."""
    if SkyportalClient._env_access_token():
        return True
    saved = CredentialStore.load()
    return bool(saved and saved.get("access_token"))


@contextmanager
def skyportal_errors(session: SkyportalSession) -> Iterator[None]:
    """Turn a failure of the SDK or the login client into an error the model can read."""
    try:
        yield
    except AuthenticationError as error:
        env_message = session.rejected_env_message()
        if env_message:
            raise ToolError(env_message) from error
        raise ToolError("skyportalai rejected the saved credential. Call the login tool to sign in again.") from error
    except APIConnectionError as error:
        raise ToolError(f"Can't reach skyportalai at {session.base_url}.") from error
    except APIError as error:
        raise ToolError(refusal_message(error) or str(error)) from error
    except (SkyportalError, PortalError) as error:
        raise ToolError(str(error)) from error
