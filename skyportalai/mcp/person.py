"""The tools that hand a decision to the person: a form the client shows, never an input the model fills."""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Literal

import anyio
from mcp.server.mcpserver import (
    AcceptedElicitation,
    CancelledElicitation,
    Context,
    DeclinedElicitation,
    Elicit,
    ElicitationResult,
    Resolve,
)
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, create_model

from ..types import ChatStatus, Message, PendingApproval
from .chat_reader import PAGE_SIZE, ChatTurn, reply_in_form
from .chat_tools import read_turn, wait_for_turn
from .server import AppState, app_state
from .session import skyportal_errors

if TYPE_CHECKING:
    from .._client import Skyportal

ASKABLE_APPROVALS = ("bash_command", "plan", "scope", "")
NO_FORMS = "This client can't show forms. The person approves or rejects at browser_url."
NOT_PENDING = "This approval is no longer pending."
REJECTED = "The person rejected this approval, so SARA did not go ahead with it."
ANSWER_SENT = (
    "The person's answer was sent, but SARA has not picked it up yet. "
    "Tell the person, and call chat_status later; don't show the form again."
)
SEVERAL_TARGETS = "This approval covers several targets. The person approves or rejects at browser_url."
BROWSER_ONLY = "This kind of approval is answered at browser_url."
FORM_CLOSED = (
    "The person closed the form. The approval is still pending; they can answer later or at browser_url."
)
NO_REPLY_FORMS = "This client can't show forms. The person answers at browser_url."
QUESTION_CLOSED = "This question is no longer open, so no answer was sent."
REPLY_FORM_CLOSED = (
    "The person closed the form without answering. SARA's question is still open; "
    "they can answer later or at browser_url."
)


@dataclass(frozen=True)
class NotAsked:
    reason: str


class ReplyForm(BaseModel):
    answer: str


class ApprovalAnswer(BaseModel):
    decision: Literal["approve", "reject"]
    reason: str = ""


def namespace_answer(choices: tuple[str, ...]) -> type[ApprovalAnswer]:
    return create_model("NamespaceApprovalAnswer", __base__=ApprovalAnswer, namespace=(Literal[choices], ...))


def can_ask(ctx: Context) -> bool:
    """Whether the client can show a form, by the same rule the library applies."""
    capabilities = ctx.client_capabilities
    elicitation = capabilities.elicitation if capabilities is not None else None
    return elicitation is not None and (elicitation.form is not None or elicitation.url is None)


def field(label: str, value: object) -> str:
    """A labelled line whose own line breaks continue it, indented, so none starts like a label of the form."""
    first, *rest = str(value).splitlines() or [""]
    return "\n".join([f"{label}: {first}", *(f"  {line}" for line in rest)])


_BOLD = re.compile(r"(?<!\w)\*\*(?=\S)(.+?)(?<=\S)\*\*(?!\w)")


def plain(text: str) -> str:
    """SARA's prose without markdown bold, which a form shows as literal asterisks."""
    return _BOLD.sub(r"\1", text)


def approval_question(chat_id: int, approval: PendingApproval) -> str:
    if approval.type == "plan":
        what = field("Plan", plain(approval.reason or approval.command))
    elif approval.type == "scope":
        what = field("Access", plain(approval.scope.get("label") or approval.reason))
    else:
        what = field("Command", approval.command)
    lines = [f"SARA asks for your approval in chat {chat_id}.", what]
    if approval.host:
        lines.append(field("Host", approval.host))
    lines.extend(field("Why", plain(why)) for why in approval.why or ((approval.reason,) if approval.reason else ()))
    lines.append("Choose approve or reject. Your choice goes to skyportalai with your account.")
    return "\n".join(lines)


def is_pending(status: ChatStatus, approval_id: str) -> bool:
    return status.status == "awaiting_approval" and any(a.approval_id == approval_id for a in status.pending_approvals)


def find_pending(api: "Skyportal", chat_id: int, approval_id: str) -> PendingApproval | None:
    status = api.chat.get_status(chat_id)
    if not is_pending(status, approval_id):
        return None
    return next(a for a in status.pending_approvals if a.approval_id == approval_id)


def wait_until_closed(
    state: AppState, api: "Skyportal", chat_id: int, still_open: Callable[[ChatStatus], bool]
) -> ChatTurn:
    """After the person's answer, wait for the chat to stop listing it, then for SARA's turn, within ask_wait_seconds.

    A status read just after the answer can still list it, and waiting on that would answer it a second time.
    """
    deadline = time.monotonic() + state.settings.ask_wait_seconds
    while True:
        status = api.chat.get_status(chat_id)
        if not still_open(status):
            return wait_for_turn(state, api, chat_id, deadline - time.monotonic())
        if time.monotonic() >= deadline:
            return read_turn(state, api, chat_id, status).model_copy(update={"next_step": ANSWER_SENT})
        time.sleep(state.settings.poll_interval)


async def ask_about_approval(ctx: Context, chat_id: int, approval_id: str) -> Elicit[ApprovalAnswer] | NotAsked:
    if not can_ask(ctx):
        return NotAsked(NO_FORMS)
    state = app_state(ctx)

    def look() -> PendingApproval | None:
        with state.session.api() as api:
            return find_pending(api, chat_id, approval_id)

    with skyportal_errors(state.session):
        approval = await anyio.to_thread.run_sync(look)
    if approval is None:
        return NotAsked(NOT_PENDING)
    batch = approval.raw.get("batch_commands")
    if isinstance(batch, list) and len(batch) > 1:
        return NotAsked(SEVERAL_TARGETS)
    if approval.type not in ASKABLE_APPROVALS:
        return NotAsked(BROWSER_ONLY)
    question = approval_question(chat_id, approval)
    choices = approval.scope.get("namespace_choices") if approval.type == "scope" else None
    if approval.type == "scope" and approval.scope.get("namespace") is None and choices:
        return Elicit(question, namespace_answer(tuple(choices)))
    return Elicit(question, ApprovalAnswer)


def current_turn(state: AppState, api: "Skyportal", chat_id: int, next_step: str) -> ChatTurn:
    turn = read_turn(state, api, chat_id, api.chat.get_status(chat_id))
    return turn.model_copy(update={"next_step": next_step})


def settle(state: AppState, chat_id: int, approval_id: str, answer: ApprovalAnswer | None) -> ChatTurn:
    """Send the person's answer (None rejects with no reason) if the approval is still pending, then wait."""
    with state.session.api() as api:
        approval = find_pending(api, chat_id, approval_id)
        if approval is None:
            return current_turn(state, api, chat_id, NOT_PENDING)
        approval_type = approval.type or "bash_command"
        approved = answer is not None and answer.decision == "approve"
        if approved:
            api.chat.approve(chat_id, approval_id, approval_type=approval_type,
                             command=(approval.command or None) if approval_type == "bash_command" else None,
                             namespace=getattr(answer, "namespace", None))
        else:
            api.chat.reject(chat_id, approval_id, approval_type=approval_type,
                            reason=(answer.reason if answer is not None else "") or None)
        turn = wait_until_closed(state, api, chat_id, lambda status: is_pending(status, approval_id))
        if approved:
            return turn
        return turn.model_copy(update={"next_step": f"{REJECTED} {turn.next_step}"})


async def review_approval(
    ctx: Context,
    decision: Annotated[ElicitationResult[ApprovalAnswer], Resolve(ask_about_approval)],
    chat_id: int,
    approval_id: str,
) -> ChatTurn:
    """Show the person SARA's pending approval in a form, so they approve or reject it. The decision is theirs: it never comes from you. Follow next_step in the result."""
    state = app_state(ctx)

    def reread(next_step: str) -> ChatTurn:
        with state.session.api() as api:
            return current_turn(state, api, chat_id, next_step)

    def respond() -> ChatTurn:
        match decision:
            case AcceptedElicitation(data=NotAsked(reason=reason)):
                return reread(reason)
            case AcceptedElicitation(data=answer):
                return settle(state, chat_id, approval_id, answer)
            case DeclinedElicitation():
                return settle(state, chat_id, approval_id, None)
            case CancelledElicitation():
                return reread(FORM_CLOSED)
        raise ToolError("The form gave an answer this server doesn't know.")

    with skyportal_errors(state.session):
        return await anyio.to_thread.run_sync(respond)


def current_question(api: "Skyportal", chat_id: int, question_sequence: int) -> Message | None:
    """SARA's question, if the chat still waits on it, a form may answer it and only tool results came after it."""
    if api.chat.get_status(chat_id).status != "awaiting_input":
        return None
    page = api.chat.get_messages(chat_id, after_sequence=question_sequence - 1, limit=PAGE_SIZE)
    if page.has_more:
        return None
    asked = [message for message in page.messages if message.sequence == question_sequence]
    others = [message for message in page.messages if message.sequence != question_sequence]
    if len(asked) != 1 or not reply_in_form(asked[0]) or any(message.role != "tool" for message in others):
        return None
    return asked[0]


def question_still_open(api: "Skyportal", chat_id: int, question_sequence: int) -> Callable[[ChatStatus], bool]:
    """True while the chat still waits on the question: no status change and no word from SARA since."""

    def still_open(status: ChatStatus) -> bool:
        if status.status != "awaiting_input":
            return False
        page = api.chat.get_messages(chat_id, after_sequence=question_sequence, limit=PAGE_SIZE)
        return not any(message.role == "assistant" for message in page.messages)

    return still_open


async def ask_for_reply(ctx: Context, chat_id: int, question_sequence: int) -> Elicit[ReplyForm] | NotAsked:
    if not can_ask(ctx):
        return NotAsked(NO_REPLY_FORMS)
    state = app_state(ctx)

    def look() -> Message | None:
        with state.session.api() as api:
            return current_question(api, chat_id, question_sequence)

    with skyportal_errors(state.session):
        question = await anyio.to_thread.run_sync(look)
    if question is None:
        return NotAsked(QUESTION_CLOSED)
    return Elicit(f"SARA asks: {plain(question.content)}\n\nYour answer goes to skyportalai, not to the AI assistant.", ReplyForm)


async def answer_question(
    ctx: Context,
    reply: Annotated[ElicitationResult[ReplyForm], Resolve(ask_for_reply)],
    chat_id: int,
    question_sequence: int,
) -> ChatTurn:
    """Show the person SARA's question in a form, so they type the answer. The answer is theirs: it never comes from you. Follow next_step in the result."""
    state = app_state(ctx)

    def reread(next_step: str) -> ChatTurn:
        with state.session.api() as api:
            return current_turn(state, api, chat_id, next_step)

    def send(answer: ReplyForm) -> ChatTurn:
        with state.session.api() as api:
            if current_question(api, chat_id, question_sequence) is None:
                return current_turn(state, api, chat_id, QUESTION_CLOSED)
            api.chat.send_message(chat_id, answer.answer)
            return wait_until_closed(
                state, api, chat_id, question_still_open(api, chat_id, question_sequence)
            )

    def respond() -> ChatTurn:
        match reply:
            case AcceptedElicitation(data=NotAsked(reason=reason)):
                return reread(reason)
            case AcceptedElicitation(data=answer):
                return send(answer)
            case DeclinedElicitation() | CancelledElicitation():
                return reread(REPLY_FORM_CLOSED)
        raise ToolError("The form gave an answer this server doesn't know.")

    with skyportal_errors(state.session):
        return await anyio.to_thread.run_sync(respond)
