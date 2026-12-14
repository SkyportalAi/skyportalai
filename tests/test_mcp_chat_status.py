"""The chat_status tool of the MCP server."""

import pytest
from mcp_helpers import BASE, call, make_server, save_credential, structured

pytestmark = pytest.mark.anyio

CHAT = f"{BASE}/api/v1/agent/chat/5"
WAITING_FOR_REPLY = (
    "SARA is waiting for the person to reply in chat 5, at browser_url. "
    "Show them SARA's last message, and don't answer for them."
)


def message(sequence, role="assistant", **extra):
    return {"role": role, "content": f"m{sequence}", "sequence": sequence} | extra


def chat_with(requests_mock, status, messages=(), **status_extra):
    save_credential("sk_saved")
    requests_mock.get(f"{CHAT}/status/", json={"status": status} | status_extra)
    requests_mock.get(f"{CHAT}/messages/", json={"messages": list(messages), "has_more": False})


async def status_of(protocol, server=None):
    return structured(await call(server or make_server(), "chat_status", {"chat_id": 5}, protocol=protocol))


async def test_chat_status_never_writes(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, "awaiting_approval", [message(1)], pending_approvals=[
        {"approval_id": "a1", "type": "bash_command", "command": "systemctl restart vllm"}])
    turn = await status_of(protocol)
    assert {request.method for request in requests_mock.request_history} == {"GET"}
    assert turn["state"] == "needs_approval"
    assert turn["approvals"][0] == {"approval_id": "a1", "type": "bash_command", "summary": "systemctl restart vllm"}
    assert turn["messages"] == ["m1"]
    assert turn["next_step"] == (
        "Call review_approval with this chat_id and each approval_id. "
        "The person decides in a form; never approve or reject for them."
    )
    assert turn["chat_id"] == 5 and turn["browser_url"] == f"{BASE}/agent/"


async def test_chat_status_of_an_idle_chat_returns_what_is_new(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, "idle", [message(1, role="user"), message(2)])
    server = make_server()
    first = await status_of(protocol, server)
    assert (first["state"], first["messages"]) == ("answered", ["m2"])
    requests_mock.get(f"{CHAT}/messages/?after_sequence=2", json={"messages": [message(3)]})
    second = await status_of(protocol, server)
    assert second["messages"] == ["m3"]


async def test_chat_status_of_a_working_chat(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, "processing")
    turn = await status_of(protocol)
    assert (turn["state"], turn["messages"]) == ("working", [])
    assert "chat_status" in turn["next_step"]


async def test_chat_status_offers_a_form_for_a_delete_confirmation(skyportal_home, protocol, requests_mock):
    marked = message(41, metadata={"provider_delete_confirmation_step": {"field": "provider_delete_confirmation"}})
    chat_with(requests_mock, "awaiting_input", [message(40), marked])
    turn = await status_of(protocol)
    assert (turn["state"], turn["question_sequence"]) == ("needs_reply", 41)
    assert turn["next_step"] == (
        "Call answer_question with this chat_id and question_sequence. "
        "The person types the answer in a form; never answer for them."
    )


async def test_chat_status_sends_secrets_to_the_browser(skyportal_home, protocol, requests_mock):
    secret = message(8, metadata={"host_collection_step": {"field": "password", "sensitive": True}})
    chat_with(requests_mock, "awaiting_input", [secret])
    turn = await status_of(protocol)
    assert (turn["state"], turn["question_sequence"]) == ("reply_in_browser", None)
    assert turn["browser_url"] == f"{BASE}/agent/"
    assert turn["next_step"] == WAITING_FOR_REPLY


async def test_chat_status_waiting_for_input_with_no_question_does_not_say_sara_asked(
    skyportal_home, protocol, requests_mock
):
    chat_with(requests_mock, "awaiting_input", [message(1, role="user"), message(2, role="tool")])
    turn = await status_of(protocol)
    assert (turn["state"], turn["question_sequence"]) == ("reply_in_browser", None)
    assert turn["next_step"] == WAITING_FOR_REPLY
    assert "asked" not in turn["next_step"]


async def test_chat_status_of_a_chat_that_stopped(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, "error")
    turn = await status_of(protocol)
    assert turn["state"] == "failed"
    assert turn["next_step"] == "SARA stopped (error). The person can open the chat at browser_url."


async def test_chat_status_on_an_unknown_chat_returns_the_tail(skyportal_home, protocol, requests_mock):
    save_credential("sk_saved")
    requests_mock.get(f"{CHAT}/status/", json={"status": "idle"})
    pages = [(0, range(1, 16), True), (15, range(16, 31), True), (30, range(31, 46), False)]
    for after, numbers, more in pages:
        requests_mock.get(f"{CHAT}/messages/?after_sequence={after}", json={
            "messages": [message(n, role="assistant" if n % 2 else "user") for n in numbers], "has_more": more})
    turn = await status_of(protocol)
    assert turn["messages"] == [f"m{n}" for n in range(1, 46, 2)][-20:]
    assert len(turn["messages"]) == 20
    assert all(int(text[1:]) % 2 for text in turn["messages"])


async def test_chat_status_caps_at_the_configured_number(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, "idle", [message(n) for n in range(1, 11)])
    turn = await status_of(protocol, make_server(max_messages=3))
    assert turn["messages"] == ["m8", "m9", "m10"]


async def test_chat_status_needs_a_login(skyportal_home, protocol):
    result = await call(make_server(), "chat_status", {"chat_id": 5}, protocol=protocol)
    assert result.is_error
    assert "Not signed in" in result.content[0].text
