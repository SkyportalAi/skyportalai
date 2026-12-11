"""The tools that hand a decision to the person: a form the client shows, never an input the model fills."""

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

from ..types import PendingApproval
from .chat_reader import ChatTurn
from .chat_tools import read_turn, wait_for_turn
from .server import AppState, app_state
from .session import skyportal_errors

if TYPE_CHECKING:
    from .._client import Skyportal

ASKABLE_APPROVALS = ("bash_command", "plan", "scope", "")
NO_FORMS = "This client can't show forms. The person approves or rejects at browser_url."
NOT_PENDING = "This approval is no longer pending."
BROWSER_ONLY = "This kind of approval is answered at browser_url."
FORM_CLOSED = (
    "The person closed the form. The approval is still pending; they can answer later or at browser_url."
)


@dataclass(frozen=True)
class NotAsked:
    reason: str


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


def approval_question(chat_id: int, approval: PendingApproval) -> str:
    if approval.type == "plan":
        what = f"Plan: {approval.reason or approval.command}"
    elif approval.type == "scope":
        what = f"Access: {approval.scope.get('label') or approval.reason}"
    else:
        what = f"Command: {approval.command}"
    lines = [f"SARA asks for your approval in chat {chat_id}.", what]
    if approval.host:
        lines.append(f"Host: {approval.host}")
    lines.extend(f"Why: {why}" for why in approval.why or ((approval.reason,) if approval.reason else ()))
    lines.append("Choose approve or reject. Your choice goes to skyportalai with your account.")
    return "\n".join(lines)


def find_pending(api: "Skyportal", chat_id: int, approval_id: str) -> PendingApproval | None:
    status = api.chat.get_status(chat_id)
    if status.status != "awaiting_approval":
        return None
    return next((a for a in status.pending_approvals if a.approval_id == approval_id), None)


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
        if answer is not None and answer.decision == "approve":
            api.chat.approve(chat_id, approval_id, approval_type=approval_type,
                             namespace=getattr(answer, "namespace", None))
        else:
            api.chat.reject(chat_id, approval_id, approval_type=approval_type,
                            reason=(answer.reason if answer is not None else "") or None)
        return wait_for_turn(state, api, chat_id)


async def review_approval(
    ctx: Context,
    decision: Annotated[ElicitationResult[ApprovalAnswer], Resolve(ask_about_approval)],
    chat_id: int,
    approval_id: str,
) -> ChatTurn:
    """Show the person SARA's pending approval in a form, so they approve or reject it. The decision is theirs: it never comes from you. Follow next_step in the result."""  # noqa: E501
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
