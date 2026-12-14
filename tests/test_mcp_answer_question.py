"""The answer_question tool: the person answers one of SARA's questions in a form."""

import pytest
from mcp_helpers import (
    BASE,
    answer_with,
    call,
    cancel,
    decline,
    make_server,
    message,
    save_credential,
    serve_messages,
    structured,
)

pytestmark = pytest.mark.anyio

CHAT = f"{BASE}/api/v1/agent/chat/5"
DELETE_STEP = {"provider_delete_confirmation_step": {"vm_name": "gpu-box-3"}}
SECRET_STEP = {"host_collection_step": {"sensitive": True, "field": "ssh_key"}}
PLAIN_STEP = {"host_collection_step": {"sensitive": False, "field": "hostname"}}
QUESTION = "Type the VM name to delete it."
CLOSED = "closed the form"
CLOSED_QUESTION = "This question is no longer open, so no answer was sent."


def question(sequence=41, metadata=DELETE_STEP, text=QUESTION):
    return message(sequence, text=text, metadata=metadata)


def stream(prompt=None):
    """The way the backend writes a first question: the intro, the prompt, then the tool's own result."""
    return [message(40, text="Deleting gpu-box-3."), prompt or question(), message(42, role="tool", text="Asked.")]


def chat_with(requests_mock, history, statuses=()):
    """awaiting_input until the answer is posted; then each of `statuses`, SARA replying when it reads idle."""
    save_credential("sk_saved")
    serve_messages(requests_mock, history, "awaiting_input")
    after = iter(statuses)
    last = {"status": "idle"}

    def current_status(request, context):
        nonlocal last
        if not posts(requests_mock):
            return {"status": "awaiting_input"}
        last = next(after, last)
        if last["status"] == "idle" and not any(m["role"] == "assistant" and m["sequence"] > 41 for m in history):
            history.append(message(max(m["sequence"] for m in history) + 1, text="Deleted gpu-box-3."))
        return last

    def accepted(request, context):
        history.append(message(max(m["sequence"] for m in history) + 1, role="user", text=request.json()["message"]))
        return {"status": "processing"}

    requests_mock.get(f"{CHAT}/status/", json=current_status)
    requests_mock.post(f"{CHAT}/message/", json=accepted, status_code=202)


def posts(requests_mock):
    return [r for r in requests_mock.request_history if r.method == "POST"]


async def answer_the_question(protocol, answer=None, sequence=41, **settings):
    result = await call(make_server(**settings), "answer_question", {"chat_id": 5, "question_sequence": sequence},
                        protocol=protocol, answer=answer)
    return structured(result)


async def test_person_answers_a_delete_confirmation(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, stream(), [{"status": "idle"}])
    answer = answer_with(answer="gpu-box-3-confirm")
    result = await call(make_server(ask_wait_seconds=5), "answer_question", {"chat_id": 5, "question_sequence": 41},
                        protocol=protocol, answer=answer)
    [post] = posts(requests_mock)
    assert post.path == "/api/v1/agent/chat/5/message/" and post.json() == {"message": "gpu-box-3-confirm"}
    assert "gpu-box-3-confirm" not in result.model_dump_json()
    turn = structured(result)
    assert (turn["state"], turn["messages"][-1]) == ("answered", "Deleted gpu-box-3.")


async def test_the_question_shown_is_sara_s_own_words(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, stream(), [{"status": "idle"}])
    answer = answer_with(answer="gpu-box-3-confirm")
    await answer_the_question(protocol, answer)
    assert answer.asked[0].message == (
        "SARA asks: Type the VM name to delete it.\n\nYour answer goes to skyportalai, not to the AI assistant."
    )
    assert list(answer.asked[0].requested_schema["properties"]) == ["answer"]


async def test_markdown_bold_is_dropped_from_the_question(skyportal_home, protocol, requests_mock):
    chat_with(
        requests_mock,
        stream(question(metadata=PLAIN_STEP, text="**Hostname** of the new server? Not 2**10.")),
        [{"status": "idle"}],
    )
    answer = answer_with(answer="gpu-box-4")
    await answer_the_question(protocol, answer)
    assert answer.asked[0].message.startswith("SARA asks: Hostname of the new server? Not 2**10.\n")


async def test_a_host_form_question_that_is_not_secret_uses_the_form(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, stream(question(metadata=PLAIN_STEP, text="Which hostname?")), [{"status": "idle"}])
    await answer_the_question(protocol, answer_with(answer="gpu-box-4"))
    assert [p.json() for p in posts(requests_mock)] == [{"message": "gpu-box-4"}]


async def test_a_trailing_tool_result_does_not_block_the_form(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, [question(), message(42, role="tool")], [{"status": "idle"}])
    answer = answer_with(answer="gpu-box-3-confirm")
    await answer_the_question(protocol, answer)
    assert len(answer.asked) == 1 and len(posts(requests_mock)) == 1


@pytest.mark.parametrize("newer", [message(43), message(43, role="user")])
async def test_a_newer_message_means_the_question_is_not_answered(skyportal_home, protocol, requests_mock, newer):
    chat_with(requests_mock, [question(), message(42, role="tool"), newer])
    answer = answer_with(answer="gpu-box-3-confirm")
    await answer_the_question(protocol, answer)
    assert answer.asked == [] and posts(requests_mock) == []


async def test_a_newer_question_is_not_answered(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, [question(), message(42, role="tool"), question(43, text="And the disk?")])
    answer = answer_with(answer="gpu-box-3-confirm")
    turn = await answer_the_question(protocol, answer)
    assert answer.asked == [] and posts(requests_mock) == []
    assert turn["next_step"] == CLOSED_QUESTION


async def test_many_messages_after_the_question_is_not_answered(skyportal_home, protocol, requests_mock):
    history = stream() + [message(sequence) for sequence in range(42, 150)]
    chat_with(requests_mock, history)
    answer = answer_with(answer="gpu-box-3-confirm")
    await answer_the_question(protocol, answer)
    assert answer.asked == [] and posts(requests_mock) == []


async def test_a_secret_question_never_uses_the_form(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, stream(question(metadata=SECRET_STEP, text="Paste the SSH key.")))
    answer = answer_with(answer="-----BEGIN KEY-----")
    turn = await answer_the_question(protocol, answer)
    assert answer.asked == [] and posts(requests_mock) == []
    assert turn["state"] == "reply_in_browser"


async def test_a_message_that_is_not_sara_s_question_is_not_answered(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, [message(41, role="user", metadata=DELETE_STEP)])
    answer = answer_with(answer="gpu-box-3-confirm")
    await answer_the_question(protocol, answer)
    assert answer.asked == [] and posts(requests_mock) == []


async def test_a_chat_that_is_not_waiting_is_not_asked(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, stream())
    requests_mock.get(f"{CHAT}/status/", json={"status": "idle"})
    answer = answer_with(answer="gpu-box-3-confirm")
    turn = await answer_the_question(protocol, answer)
    assert answer.asked == [] and posts(requests_mock) == []
    assert turn["state"] == "answered"


async def test_closing_the_reply_form_sends_nothing(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, stream())
    turn = await answer_the_question(protocol, cancel())
    assert posts(requests_mock) == []
    assert CLOSED in turn["next_step"] and "browser_url" in turn["next_step"]


async def test_declining_the_reply_form_sends_nothing(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, stream())
    turn = await answer_the_question(protocol, decline())
    assert posts(requests_mock) == []
    assert CLOSED in turn["next_step"]


async def test_without_forms_nothing_is_sent(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, stream())
    turn = await answer_the_question(protocol)
    assert posts(requests_mock) == []
    assert turn["next_step"] == "This client can't show forms. The person answers at browser_url."


async def test_a_question_answered_while_the_form_is_open_is_not_sent(skyportal_home, protocol, requests_mock):
    history = stream()
    chat_with(requests_mock, history)
    answer = answer_with(answer="gpu-box-3-confirm")
    original = answer.__call__

    async def answered_late(context, params):
        history.append(message(43, role="user"))
        history.append(message(44))
        return await original(context, params)

    turn = await answer_the_question(protocol, answered_late)
    assert posts(requests_mock) == []
    assert turn["next_step"] == CLOSED_QUESTION


async def test_a_stale_awaiting_input_after_the_answer_waits_for_sara(skyportal_home, protocol, requests_mock):
    stale = {"status": "awaiting_input"}
    chat_with(requests_mock, stream(), [stale, stale, {"status": "processing"}, {"status": "idle"}])
    turn = await answer_the_question(protocol, answer_with(answer="gpu-box-3-confirm"), ask_wait_seconds=5)
    assert len(posts(requests_mock)) == 1
    assert (turn["state"], turn["messages"][-1]) == ("answered", "Deleted gpu-box-3.")


async def test_a_status_that_stays_stale_returns_without_a_second_post(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, stream(), [{"status": "awaiting_input"}])
    turn = await answer_the_question(protocol, answer_with(answer="gpu-box-3-confirm"))
    assert len(posts(requests_mock)) == 1
    assert "Deleted gpu-box-3." not in turn["messages"]
    assert turn["next_step"] == (
        "The person's answer was sent, but SARA has not picked it up yet. "
        "Tell the person, and call chat_status later; don't show the form again."
    )


async def test_a_new_question_from_sara_closes_the_wait(skyportal_home, protocol, requests_mock):
    history = stream()
    chat_with(requests_mock, history, [{"status": "awaiting_input"}])
    def next_question(request, context):
        history.append(message(43, role="user", text=request.json()["message"]))
        history.append(question(44, text="Really delete it?"))
        return {"status": "processing"}

    requests_mock.post(f"{CHAT}/message/", json=next_question, status_code=202)
    turn = await answer_the_question(protocol, answer_with(answer="gpu-box-3-confirm"), ask_wait_seconds=5)
    assert len(posts(requests_mock)) == 1
    assert turn["state"] == "needs_reply" and turn["question_sequence"] == 44
    assert turn["messages"][-1] == "Really delete it?"
