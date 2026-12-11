"""The ask tool of the MCP server."""

import pytest
from mcp_helpers import BASE, call, make_server, save_credential, structured

pytestmark = pytest.mark.anyio

CHATS = f"{BASE}/api/v1/agent/chat"
CHAT = f"{CHATS}/5"


def message(sequence, role="assistant", text=None, **extra):
    return {"role": role, "content": text or f"m{sequence}", "sequence": sequence} | extra


def serve_messages(requests_mock, messages, status="idle", **status_extra):
    """The chat's status, and its messages the way the API pages them: newest first, after the cursor."""
    requests_mock.get(f"{CHAT}/status/", json={"status": status} | status_extra)

    def page(request, context):
        after = int(request.qs["after_sequence"][0])
        newer = sorted((m for m in messages if m["sequence"] > after), key=lambda m: -m["sequence"])
        return {"messages": newer, "has_more": False}

    requests_mock.get(f"{CHAT}/messages/", json=page)


def sent_messages(requests_mock):
    return [r for r in requests_mock.request_history if r.method == "POST" and r.url.endswith("/message/")]


async def test_ask_starts_a_scoped_chat(skyportal_home, protocol, requests_mock):
    save_credential("sk_saved")
    requests_mock.post(f"{CHATS}/", json={"chat_id": 5, "status": "processing"}, status_code=202)
    serve_messages(requests_mock, [message(1, role="user"), message(2, text="GPU 0 is idle.")])
    result = await call(
        make_server(), "ask", {"question": "Which GPU is idle?", "server_ids": [7]}, protocol=protocol
    )
    created = requests_mock.request_history[0]
    assert (created.method, created.json()["selected_server_ids"]) == ("POST", [7])
    turn = structured(result)
    assert turn["state"] == "answered"
    assert turn["messages"] == ["GPU 0 is idle."]
    assert turn["chat_id"] == 5 and turn["browser_url"] == f"{BASE}/agent/"


async def test_ask_without_server_ids_leaves_the_scope_out(skyportal_home, protocol, requests_mock):
    save_credential("sk_saved")
    requests_mock.post(f"{CHATS}/", json={"chat_id": 5, "status": "processing"}, status_code=202)
    serve_messages(requests_mock, [message(2)])
    await call(make_server(), "ask", {"question": "Hi", "server_ids": []}, protocol=protocol)
    assert requests_mock.request_history[0].json() == {"message": "Hi"}


@pytest.mark.parametrize(
    ("status", "state"),
    [("awaiting_input", "reply_in_browser"), ("awaiting_approval", "needs_approval"), ("processing", "working")],
)
async def test_ask_holds_the_message_while_the_chat_is_busy(
    status, state, skyportal_home, protocol, requests_mock
):
    save_credential("sk_saved")
    serve_messages(
        requests_mock,
        [message(1, text="Pick one.")],
        status,
        pending_approvals=[{"approval_id": "a1", "type": "bash_command", "command": "df -h"}],
    )
    result = await call(make_server(), "ask", {"question": "And now?", "chat_id": 5}, protocol=protocol)
    assert structured(result)["state"] == state
    assert not sent_messages(requests_mock)


async def test_ask_reports_working_after_the_wait(skyportal_home, protocol, requests_mock):
    save_credential("sk_saved")
    requests_mock.post(f"{CHATS}/", json={"chat_id": 5, "status": "processing"}, status_code=202)
    serve_messages(requests_mock, [message(1, role="user")], "processing")
    turn = structured(await call(make_server(), "ask", {"question": "Check the nodes"}, protocol=protocol))
    assert (turn["state"], turn["messages"]) == ("working", [])
    assert "chat_status" in turn["next_step"]


async def test_ask_returns_the_approval_it_stopped_at(skyportal_home, protocol, requests_mock):
    save_credential("sk_saved")
    requests_mock.post(f"{CHATS}/", json={"chat_id": 5, "status": "processing"}, status_code=202)
    requests_mock.get(f"{BASE}/api/v1/agent/permission/", json={"permission_mode": "ask"})
    serve_messages(
        requests_mock,
        [message(2, text="I need to restart vllm.")],
        "awaiting_approval",
        pending_approvals=[{"approval_id": "a1", "type": "bash_command", "command": "systemctl restart vllm"}],
    )
    turn = structured(await call(make_server(), "ask", {"question": "Fix vllm"}, protocol=protocol))
    assert turn["state"] == "needs_approval"
    assert turn["messages"] == ["I need to restart vllm."]
    assert [a["approval_id"] for a in turn["approvals"]] == ["a1"]
    assert not [r for r in requests_mock.request_history if "/approve/" in r.url]


async def test_ask_continues_without_replaying_history(skyportal_home, protocol, requests_mock):
    save_credential("sk_saved")
    history = [message(1, role="user"), message(2, text="Old 1"), message(3, text="Old 2")]
    serve_messages(requests_mock, history)
    requests_mock.post(
        f"{CHAT}/message/",
        json=lambda request, context: history.extend(
            [message(4, role="user", text="Disk?"), message(5, text="Disk is 91% full.")]
        )
        or {"status": "processing"},
        status_code=202,
    )
    turn = structured(await call(make_server(), "ask", {"question": "Disk?", "chat_id": 5}, protocol=protocol))
    assert turn["messages"] == ["Disk is 91% full."]
    assert [r.json() for r in sent_messages(requests_mock)] == [{"message": "Disk?"}]


async def test_ask_keeps_its_place_across_turns(skyportal_home, protocol, requests_mock):
    save_credential("sk_saved")
    history = [message(1, role="user"), message(2, text="Old")]
    serve_messages(requests_mock, history)

    def reply(request, context):
        sequence = len(history) + 1
        history.extend([message(sequence, role="user"), message(sequence + 1, text=f"Answer {sequence + 1}")])
        return {"status": "processing"}

    requests_mock.post(f"{CHAT}/message/", json=reply, status_code=202)
    server = make_server()
    first = structured(await call(server, "ask", {"question": "one", "chat_id": 5}, protocol=protocol))
    second = structured(await call(server, "ask", {"question": "two", "chat_id": 5}, protocol=protocol))
    assert first["messages"] == ["Answer 4"]
    assert second["messages"] == ["Answer 6"]


async def test_ask_needs_a_login(skyportal_home, protocol):
    result = await call(make_server(), "ask", {"question": "Hi"}, protocol=protocol)
    assert result.is_error
    assert "Not signed in" in result.content[0].text
