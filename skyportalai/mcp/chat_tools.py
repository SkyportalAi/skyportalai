"""The chat tools: where a SARA chat stands."""

import anyio
from mcp.server.mcpserver import Context

from .chat_reader import ChatTurn, build_turn
from .server import app_state
from .session import skyportal_errors


async def chat_status(ctx: Context, chat_id: int) -> ChatTurn:
    """Where a SARA chat stands and what SARA said since you last looked. Only reads: it never waits or answers."""
    state = app_state(ctx)

    def read() -> ChatTurn:
        with state.session.api() as api:
            status = api.chat.get_status(chat_id)
            new = state.reader.new_messages(api.chat, chat_id)
        return build_turn(
            chat_id,
            status,
            new,
            state.reader.last_question(chat_id),
            state.session.chat_url(),
            state.settings.max_messages,
        )

    with skyportal_errors(state.session):
        return await anyio.to_thread.run_sync(read)
