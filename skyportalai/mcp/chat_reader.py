"""What of a SARA chat goes back to the model, and where the chat stands."""

import threading
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel

from ..types import ChatStatus, Message

if TYPE_CHECKING:
    from ..resources.chat import ChatResource

PAGE_SIZE = 100

ANSWERED = (
    "Show SARA's answer. If SARA asks the person to confirm something, such as starting a paid VM, "
    "repeat the question word for word and wait for their own answer."
)
WORKING = "SARA is still working. Tell the person, and call chat_status when they ask for an update."
NEEDS_APPROVAL = (
    "Call review_approval with this chat_id and each approval_id. "
    "The person decides in a form; never approve or reject for them."
)
NEEDS_REPLY = (
    "Call answer_question with this chat_id and question_sequence. "
    "The person types the answer in a form; never answer for them."
)


class ApprovalSummary(BaseModel):
    approval_id: str
    type: str
    summary: str


class ChatTurn(BaseModel):
    chat_id: int
    state: Literal["answered", "working", "needs_approval", "needs_reply", "reply_in_browser", "failed"]
    messages: list[str]
    approvals: list[ApprovalSummary] = []
    question_sequence: int | None = None
    browser_url: str
    next_step: str


def reply_in_form(message: Message | None) -> bool:
    """Whether SARA's question is one of the two the person may answer in a form."""
    if message is None or message.role != "assistant":
        return False
    metadata = message.raw.get("metadata")
    if not isinstance(metadata, dict):
        return False
    step = metadata.get("host_collection_step")
    if isinstance(step, dict) and step.get("sensitive") is False:
        return True
    return any(key.endswith("_delete_confirmation_step") for key in metadata)


class ChatReader:
    """Where this server has read each chat up to, and the last thing SARA said in it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cursors: dict[int, int] = {}
        self._last_assistant: dict[int, Message] = {}

    def knows(self, chat_id: int) -> bool:
        with self._lock:
            return chat_id in self._cursors

    def last_question(self, chat_id: int) -> Message | None:
        with self._lock:
            return self._last_assistant.get(chat_id)

    def new_messages(self, chat: "ChatResource", chat_id: int) -> list[Message]:
        """The messages after the cursor, oldest first whatever order the pages come in."""
        with self._lock:
            cursor = self._cursors.get(chat_id, 0)
        found: list[Message] = []
        while True:
            page = chat.get_messages(chat_id, after_sequence=cursor, limit=PAGE_SIZE)
            found.extend(page.messages)
            newest = max((message.sequence for message in page.messages), default=cursor)
            if not page.has_more or newest <= cursor:
                cursor = max(cursor, newest)
                break
            cursor = newest
        found.sort(key=lambda message: message.sequence)
        self._remember(chat_id, cursor, found)
        return found

    def skip_to_end(self, chat: "ChatResource", chat_id: int) -> None:
        """Move the cursor past what the chat already holds, so the next read starts at what comes after."""
        self.new_messages(chat, chat_id)

    def _remember(self, chat_id: int, cursor: int, found: list[Message]) -> None:
        with self._lock:
            self._cursors[chat_id] = max(cursor, self._cursors.get(chat_id, 0))
            assistant = [message for message in found if message.role == "assistant"]
            if assistant:
                self._last_assistant[chat_id] = assistant[-1]


def _summary(approval) -> str:
    return approval.command or str(approval.scope.get("label") or "") or approval.reason or approval.type


def build_turn(
    chat_id: int,
    status: ChatStatus,
    new: list[Message],
    question: Message | None,
    browser_url: str,
    max_messages: int,
) -> ChatTurn:
    """What the model sees: SARA's own words, the newest `max_messages` of them, and what to do next."""
    texts = [message.content for message in new if message.role == "assistant" and message.content.strip()]
    messages = texts[-max_messages:] if max_messages > 0 else []
    state: str
    approvals: list[ApprovalSummary] = []
    question_sequence = None
    if status.status == "idle":
        state, next_step = "answered", ANSWERED
    elif status.status in ("processing", "uninitialized"):
        state, next_step = "working", WORKING
    elif status.status == "awaiting_approval":
        state, next_step = "needs_approval", NEEDS_APPROVAL
        approvals = [
            ApprovalSummary(approval_id=a.approval_id, type=a.type, summary=_summary(a))
            for a in status.pending_approvals
        ]
    elif status.status == "awaiting_input" and question is not None and reply_in_form(question):
        state, next_step = "needs_reply", NEEDS_REPLY
        question_sequence = question.sequence
    elif status.status == "awaiting_input":
        state = "reply_in_browser"
        next_step = (
            f"SARA is waiting for the person to reply in chat {chat_id}, at browser_url. "
            "Show them SARA's last message, and don't answer for them."
        )
    else:
        state = "failed"
        next_step = f"SARA stopped ({status.status}). The person can open the chat at browser_url."
    return ChatTurn(
        chat_id=chat_id,
        state=state,
        messages=messages,
        approvals=approvals,
        question_sequence=question_sequence,
        browser_url=browser_url,
        next_step=next_step,
    )
