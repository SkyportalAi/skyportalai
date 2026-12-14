"""The chat tools: ask SARA, and where a SARA chat stands."""

from typing import TYPE_CHECKING

import anyio
from mcp.server.mcpserver import Context

from .._exceptions import APIError, WaitTimeoutError
from ..types import ChatStatus
from .chat_reader import ChatTurn, build_turn
from .server import AppState, app_state
from .session import skyportal_errors

if TYPE_CHECKING:
    from .._client import Skyportal

HELD_STATUSES = ("processing", "uninitialized", "awaiting_approval", "awaiting_input")
NOT_SENT = "Your question was not sent: SARA has not finished in this chat. Ask again once the chat is answered."
CONFLICT = 409


def read_turn(state: AppState, api: "Skyportal", chat_id: int, status: ChatStatus) -> ChatTurn:
    """What SARA said since this server last read the chat, with where the chat stands."""
    new = state.reader.new_messages(api.chat, chat_id)
    return build_turn(
        chat_id,
        status,
        new,
        state.reader.last_question(chat_id),
        state.session.chat_url(),
        state.settings.max_messages,
    )


def held_turn(state: AppState, api: "Skyportal", chat_id: int, status: ChatStatus) -> ChatTurn:
    """The chat as it stands, saying the question was not sent."""
    turn = read_turn(state, api, chat_id, status)
    return turn.model_copy(update={"next_step": f"{NOT_SENT} {turn.next_step}"})


def wait_for_turn(state: AppState, api: "Skyportal", chat_id: int, timeout: float | None = None) -> ChatTurn:
    """Wait a bounded time (ask_wait_seconds unless `timeout`) for SARA's turn to settle, then read it. Blocks: run it in a thread."""
    seconds = state.settings.ask_wait_seconds if timeout is None else max(timeout, 0.0)
    try:
        status = api.chat.wait(chat_id, poll_interval=state.settings.poll_interval, timeout=seconds)
    except WaitTimeoutError:
        status = api.chat.get_status(chat_id)
    return read_turn(state, api, chat_id, status)


async def ask(ctx: Context, question: str, server_ids: list[int] | None = None, chat_id: int | None = None) -> ChatTurn:
    """Ask SARA, the skyportalai agent, about the team's servers and clusters, or continue a chat with chat_id. server_ids (from list_servers) scope a new chat. Never put passwords, API keys, tokens or kubeconfig contents in the question. Follow next_step in the result."""
    state = app_state(ctx)

    def converse() -> ChatTurn:
        with state.session.api() as api:
            if chat_id is None:
                target = api.chat.create_chat(question, server_ids=server_ids or None).chat_id
            else:
                target = chat_id
                status = api.chat.get_status(target)
                if status.status in HELD_STATUSES:
                    return held_turn(state, api, target, status)
                if not state.reader.knows(target):
                    state.reader.skip_to_end(api.chat, target)
                try:
                    api.chat.send_message(target, question)
                except APIError as error:
                    if error.status_code != CONFLICT:
                        raise
                    return held_turn(state, api, target, api.chat.get_status(target))
            return wait_for_turn(state, api, target)

    with skyportal_errors(state.session):
        return await anyio.to_thread.run_sync(converse)


async def chat_status(ctx: Context, chat_id: int) -> ChatTurn:
    """Where a SARA chat stands and what SARA said since you last looked. Only reads: it never waits or answers."""
    state = app_state(ctx)

    def read() -> ChatTurn:
        with state.session.api() as api:
            return read_turn(state, api, chat_id, api.chat.get_status(chat_id))

    with skyportal_errors(state.session):
        return await anyio.to_thread.run_sync(read)
