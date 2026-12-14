"""The chat reader: which of SARA's messages go back to the model."""

import pytest
from mcp_helpers import BASE

from skyportalai import Skyportal
from skyportalai.mcp.chat_reader import ChatReader, build_turn, reply_in_form
from skyportalai.types import ChatStatus, Message

MESSAGES_URL = f"{BASE}/api/v1/agent/chat/5/messages/"


def message(sequence, role="assistant", content=None, **extra):
    return {"role": role, "content": content if content is not None else f"m{sequence}", "sequence": sequence} | extra


@pytest.mark.parametrize("metadata, expected", [
    ({"host_collection_step": {"field": "hostname", "sensitive": False}}, True),
    ({"host_collection_step": {"field": "password", "sensitive": True}}, False),
    ({"host_collection_step": {"field": "hostname"}}, False),
    ({"provider_delete_confirmation_step": {"field": "provider_delete_confirmation"}}, True),
    ({"oblivus_delete_confirmation_step": {"field": "oblivus_delete_confirmation"}}, True),
    ({"provider_credential_step": {"field": "scope"}}, False),
    ({"host_collection_step": "hostname"}, False),
    ({"metadata": None}, False),
    ({}, False),
])
def test_reply_in_form_only_for_the_allowlist(metadata, expected):
    assert reply_in_form(Message.from_dict(message(3, content="q", metadata=metadata))) is expected


def test_reply_in_form_without_a_message_or_metadata():
    assert reply_in_form(None) is False
    assert reply_in_form(Message.from_dict(message(3, metadata="text"))) is False


@pytest.mark.parametrize("role", ["user", "tool"])
def test_a_message_that_is_not_sara_is_never_a_form(role):
    marked = message(3, role=role, metadata={"provider_delete_confirmation_step": {"field": "x"}})
    assert reply_in_form(Message.from_dict(marked)) is False


def test_new_messages_pages_and_keeps_the_cursor(requests_mock):
    first = requests_mock.get(f"{MESSAGES_URL}?after_sequence=0&limit=100", json={
        "messages": [message(1, role="user"), message(2)], "has_more": True})
    second = requests_mock.get(f"{MESSAGES_URL}?after_sequence=2&limit=100", json={
        "messages": [message(3)], "has_more": False})
    again = requests_mock.get(f"{MESSAGES_URL}?after_sequence=3&limit=100", json={"messages": [], "has_more": False})
    chat = Skyportal(api_key="k", base_url=BASE).chat
    reader = ChatReader()
    assert not reader.knows(5)
    assert [m.sequence for m in reader.new_messages(chat, 5)] == [1, 2, 3]
    assert reader.knows(5)
    assert (first.call_count, second.call_count, again.call_count) == (1, 1, 0)
    assert reader.new_messages(chat, 5) == []
    assert again.call_count == 1
    assert reader.last_question(5).sequence == 3
    assert reader.last_question(6) is None


def test_the_last_question_survives_a_read_with_nothing_new(requests_mock):
    requests_mock.get(f"{MESSAGES_URL}?after_sequence=0", json={"messages": [message(1), message(2, role="user")]})
    requests_mock.get(f"{MESSAGES_URL}?after_sequence=2", json={"messages": []})
    chat = Skyportal(api_key="k", base_url=BASE).chat
    reader = ChatReader()
    reader.new_messages(chat, 5)
    reader.new_messages(chat, 5)
    assert reader.last_question(5).sequence == 1


def test_skip_to_end_moves_the_cursor_past_the_history(requests_mock):
    requests_mock.get(f"{MESSAGES_URL}?after_sequence=0", json={"messages": [message(1), message(2)]})
    later = requests_mock.get(f"{MESSAGES_URL}?after_sequence=2", json={"messages": [message(3)]})
    chat = Skyportal(api_key="k", base_url=BASE).chat
    reader = ChatReader()
    reader.skip_to_end(chat, 5)
    assert reader.knows(5)
    assert [m.sequence for m in reader.new_messages(chat, 5)] == [3]
    assert later.call_count == 1


def test_page_order_does_not_change_what_is_read(requests_mock):
    chat = Skyportal(api_key="k", base_url=BASE).chat
    rows = [message(1), message(2, role="user"), message(3), message(4), message(5, role="tool")]
    results = []
    for order in (rows, rows[::-1]):
        requests_mock.get(f"{MESSAGES_URL}?after_sequence=0", json={"messages": order})
        reader = ChatReader()
        found = reader.new_messages(chat, 5)
        turn = build_turn(5, ChatStatus.from_dict({"status": "idle"}), found, reader.last_question(5),
                          f"{BASE}/agent/", 2)
        results.append(([m.sequence for m in found], turn.messages, reader.last_question(5).sequence,
                        reader._cursors[5]))
    assert results[0] == results[1] == ([1, 2, 3, 4, 5], ["m3", "m4"], 4, 5)


def test_a_newest_first_page_with_more_ends_on_the_empty_page(requests_mock):
    first = requests_mock.get(f"{MESSAGES_URL}?after_sequence=0", json={
        "messages": [message(n) for n in range(100, 0, -1)], "has_more": True})
    second = requests_mock.get(f"{MESSAGES_URL}?after_sequence=100", json={"messages": [], "has_more": False})
    reader = ChatReader()
    found = reader.new_messages(Skyportal(api_key="k", base_url=BASE).chat, 5)
    assert [m.sequence for m in found] == list(range(1, 101))
    assert (first.call_count, second.call_count) == (1, 1)
    assert reader.last_question(5).sequence == 100
    turn = build_turn(5, ChatStatus.from_dict({"status": "idle"}), found, None, f"{BASE}/agent/", 20)
    assert turn.messages == [f"m{n}" for n in range(81, 101)]


def test_a_page_that_does_not_advance_ends_the_read(requests_mock):
    stuck = requests_mock.get(f"{MESSAGES_URL}?after_sequence=0", json={"messages": [], "has_more": True})
    assert ChatReader().new_messages(Skyportal(api_key="k", base_url=BASE).chat, 5) == []
    assert stuck.call_count == 1


def test_build_turn_keeps_only_sara_and_caps():
    new = [Message.from_dict(message(n, content=f"sara {n}")) for n in range(1, 31)]
    new += [Message.from_dict(message(40, role="user", content="typed in the browser")),
            Message.from_dict(message(41, role="tool", content="stdout of a command")),
            Message.from_dict(message(42, content="   "))]
    turn = build_turn(5, ChatStatus.from_dict({"status": "idle"}), new, None, f"{BASE}/agent/", 20)
    assert turn.messages == [f"sara {n}" for n in range(11, 31)]
    assert turn.state == "answered"
    assert turn.approvals == [] and turn.question_sequence is None


@pytest.mark.parametrize("approval, summary", [
    ({"approval_id": "a", "type": "bash_command", "command": "ls", "reason": "r"}, "ls"),
    ({"approval_id": "a", "type": "scope", "scope": {"label": "prod / ml"}, "reason": "r"}, "prod / ml"),
    ({"approval_id": "a", "type": "plan", "reason": "restart vllm"}, "restart vllm"),
    ({"approval_id": "a", "type": "plan"}, "plan"),
])
def test_an_approval_summary_falls_back_from_the_command(approval, summary):
    status = ChatStatus.from_dict({"status": "awaiting_approval", "pending_approvals": [approval]})
    turn = build_turn(5, status, [], None, f"{BASE}/agent/", 20)
    assert turn.state == "needs_approval"
    assert turn.approvals[0].summary == summary


@pytest.mark.parametrize("status, state", [
    ("idle", "answered"), ("processing", "working"), ("uninitialized", "working"),
    ("awaiting_approval", "needs_approval"), ("error", "failed"), ("", "failed"),
])
def test_build_turn_maps_the_status_to_a_state(status, state):
    assert build_turn(5, ChatStatus.from_dict({"status": status}), [], None, f"{BASE}/agent/", 20).state == state
