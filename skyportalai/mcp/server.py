"""The skyportalai MCP server and the state its tools share."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

from mcp.server.mcpserver import Context, MCPServer

from .session import SkyportalSession
from .settings import ServerSettings

INSTRUCTIONS = (
    "Tools to ask SARA, the skyportalai agent, about the servers and Kubernetes clusters a team connected to "
    "skyportalai. SARA works on them under the team's rules. Approvals and answers to SARA's questions come from "
    "the person, in forms this server shows. Never decide them yourself."
)


@dataclass
class AppState:
    """What the tools share for as long as the server runs."""

    settings: ServerSettings
    session: SkyportalSession


def build_server(
    settings: ServerSettings | None = None,
    *,
    session: SkyportalSession | None = None,
    open_url: Callable[[str], bool] | None = None,
) -> MCPServer:
    """The server, with one state for every connection, as a single stdio process has."""
    state = AppState(settings=settings or ServerSettings(), session=session or SkyportalSession())

    @asynccontextmanager
    async def lifespan(_server: MCPServer) -> AsyncIterator[AppState]:
        yield state

    return MCPServer("skyportalai", instructions=INSTRUCTIONS, lifespan=lifespan)


def app_state(ctx: Context) -> AppState:
    return ctx.request_context.lifespan_context
