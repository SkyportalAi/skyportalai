"""The skyportalai deployment the server talks to, with the credential read again on every call."""

from collections.abc import Iterator
from contextlib import contextmanager

from mcp.server.mcpserver.exceptions import ToolError

from .. import _env
from .._client import DEFAULT_BASE_URL, Skyportal, describe_base_url, normalize_base_url
from .._exceptions import APIConnectionError, AuthenticationError, SkyportalError
from ..shell.portal import CredentialStore, PortalError, SkyportalClient
from .settings import MCP_USER_AGENT

NOT_SIGNED_IN = "Not signed in to skyportalai. Call the login tool, or run /skyportalai:setup."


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

    def chat_url(self) -> str:
        return f"{self.base_url}/agent/"

    def is_loopback(self) -> bool:
        return describe_base_url(self.base_url)[1]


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
        raise ToolError("skyportalai rejected the saved credential. Call the login tool to sign in again.") from error
    except APIConnectionError as error:
        raise ToolError(f"Can't reach skyportalai at {session.base_url}.") from error
    except (SkyportalError, PortalError) as error:
        raise ToolError(str(error)) from error
