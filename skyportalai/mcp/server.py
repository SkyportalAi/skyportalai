"""The skyportalai MCP server and the state its tools share."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from mcp.server.mcpserver import Context, MCPServer

from .session import SkyportalSession
from .settings import ServerSettings

if TYPE_CHECKING:
    from .chat_reader import ChatReader
    from .login import LoginFlow

INSTRUCTIONS = (
    "Tools to ask SARA, the skyportalai agent, about the servers and Kubernetes clusters a team connected to "
    "skyportalai. SARA works on them under the team's rules. Approvals and answers to SARA's questions come from "
    "the person, in forms this server shows. Never decide them yourself."
)
# Claude Code asks the person before every call to a tool with this mark, in any permission mode.
PERSON_CONFIRMS = {"anthropic/requiresUserInteraction": True}


@dataclass
class AppState:
    """What the tools share for as long as the server runs."""

    settings: ServerSettings
    session: SkyportalSession
    login: "LoginFlow"
    reader: "ChatReader"


def build_server(
    settings: ServerSettings | None = None,
    *,
    session: SkyportalSession | None = None,
    open_url: Callable[[str], bool] | None = None,
) -> MCPServer:
    """The server, with one state for every connection, as a single stdio process has."""
    # The tool modules import app_state from here, so they can only be imported once this module is loaded.
    from .chat_reader import ChatReader
    from .chat_tools import ask, chat_status
    from .clusters import connect_kubernetes_cluster
    from .login import LoginFlow, login, open_in_browser, whoami
    from .person import answer_question, review_approval
    from .servers import list_servers

    state = AppState(
        settings=settings or ServerSettings(),
        session=session or SkyportalSession(),
        login=LoginFlow(open_url or open_in_browser),
        reader=ChatReader(),
    )

    @asynccontextmanager
    async def lifespan(_server: MCPServer) -> AsyncIterator[AppState]:
        yield state

    server = MCPServer("skyportalai", instructions=INSTRUCTIONS, lifespan=lifespan)
    server.add_tool(login)
    server.add_tool(whoami)
    server.add_tool(list_servers)
    server.add_tool(ask, meta=PERSON_CONFIRMS)
    server.add_tool(chat_status)
    server.add_tool(review_approval)
    server.add_tool(answer_question)
    server.add_tool(connect_kubernetes_cluster)
    return server


def app_state(ctx: Context) -> AppState:
    return ctx.request_context.lifespan_context
