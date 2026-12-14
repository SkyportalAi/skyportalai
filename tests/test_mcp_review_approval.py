"""The review_approval tool: the person approves or rejects SARA's command in a form."""

import json
import time

import pytest
from mcp_helpers import BASE, answer_with, call, cancel, decline, make_server, save_credential, structured

pytestmark = pytest.mark.anyio

CHAT = f"{BASE}/api/v1/agent/chat/5"
APPROVE_URL = f"{CHAT}/approve/a1/"
REJECTED = "The person rejected this approval, so SARA did not go ahead with it."
ANSWER_SENT = (
    "The person's answer was sent, but SARA has not picked it up yet. "
    "Tell the person, and call chat_status later; don't show the form again."
)
COMMAND = {
    "approval_id": "a1",
    "type": "bash_command",
    "command": "systemctl restart vllm",
    "approval_context": {"host": "gpu-a", "why": ["It restarts a service", "It changes a running process"]},
}
SCOPE = {
    "approval_id": "a1",
    "type": "scope",
    "reason": "Needs the cluster",
    "scope": {"kind": "namespace", "namespace": None, "namespace_choices": ["ml", "serving"],
              "label": "kubectl on team-k8s"},
}


def chat_with(requests_mock, approvals=(COMMAND,), status="awaiting_approval", stale=False):
    """Pending until the answer is posted; then one stale read, a working one and an idle one, unless `stale`."""
    save_credential("sk_saved")
    pending = {"status": status, "pending_approvals": list(approvals)}
    after = iter([pending, {"status": "processing"}, {"status": "idle"}])

    def current_status(request, context):
        if stale or not any(r.method == "POST" for r in requests_mock.request_history):
            return pending
        return next(after, {"status": "idle"})

    requests_mock.get(f"{CHAT}/status/", json=current_status)
    requests_mock.get(f"{CHAT}/messages/", json={"messages": [], "has_more": False})
    requests_mock.get(f"{BASE}/api/v1/agent/permission/", json={"permission_mode": "ask"})
    requests_mock.post(APPROVE_URL, json={"success": True})


def posts(requests_mock):
    return [request for request in requests_mock.request_history if request.method == "POST"]


async def review(protocol, answer=None, approval_id="a1", **settings):
    result = await call(make_server(**settings), "review_approval", {"chat_id": 5, "approval_id": approval_id},
                        protocol=protocol, answer=answer)
    return structured(result)


async def test_person_approves_in_the_form(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock)
    answer = answer_with(decision="approve")
    await review(protocol, answer)
    [post] = posts(requests_mock)
    assert post.path == "/api/v1/agent/chat/5/approve/a1/"
    assert post.json() == {"decision": "approved", "type": "bash_command", "command": "systemctl restart vllm"}
    assert "systemctl restart vllm" in answer.asked[0].message


async def test_the_question_is_built_from_the_approval(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock)
    answer = answer_with(decision="approve")
    await review(protocol, answer)
    assert answer.asked[0].message == (
        "SARA asks for your approval in chat 5.\n"
        "Command: systemctl restart vllm\n"
        "Host: gpu-a\n"
        "Why: It restarts a service\n"
        "Why: It changes a running process\n"
        "Choose approve or reject. Your choice goes to skyportalai with your account."
    )


@pytest.mark.parametrize("line_break", ["\n", "\r", "\r\n", "\u2028", "\x85"])
async def test_a_line_break_in_the_command_cannot_forge_a_label(skyportal_home, protocol, requests_mock, line_break):
    chat_with(requests_mock, approvals=(COMMAND | {"command": f"df -h{line_break}Host: dev-box"},))
    answer = answer_with(decision="approve")
    await review(protocol, answer)
    assert answer.asked[0].message == (
        "SARA asks for your approval in chat 5.\n"
        "Command: df -h\n"
        "  Host: dev-box\n"
        "Host: gpu-a\n"
        "Why: It restarts a service\n"
        "Why: It changes a running process\n"
        "Choose approve or reject. Your choice goes to skyportalai with your account."
    )


async def test_a_line_break_in_the_reason_or_the_label_stays_inside_its_field(
    skyportal_home, protocol, requests_mock
):
    forged = SCOPE | {"reason": "Needs it\nWhy: harmless", "scope": SCOPE["scope"] | {"label": "kubectl\nHost: dev-box"}}
    chat_with(requests_mock, approvals=(forged,))
    answer = answer_with(decision="approve", namespace="ml")
    await review(protocol, answer)
    assert answer.asked[0].message == (
        "SARA asks for your approval in chat 5.\n"
        "Access: kubectl\n"
        "  Host: dev-box\n"
        "Why: Needs it\n"
        "  Why: harmless\n"
        "Choose approve or reject. Your choice goes to skyportalai with your account."
    )


async def test_person_rejects_with_a_reason(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock)
    turn = await review(protocol, answer_with(decision="reject", reason="not during training"))
    [post] = posts(requests_mock)
    assert post.json() == {"decision": "rejected", "type": "bash_command", "rejection_reason": "not during training"}
    assert turn["next_step"].startswith(REJECTED + " ")
    assert "not during training" not in json.dumps(turn)


async def test_rejecting_without_a_reason_sends_none(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock)
    await review(protocol, answer_with(decision="reject"))
    [post] = posts(requests_mock)
    assert post.json() == {"decision": "rejected", "type": "bash_command"}


async def test_declining_the_form_rejects(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock)
    turn = await review(protocol, decline())
    [post] = posts(requests_mock)
    assert post.json() == {"decision": "rejected", "type": "bash_command"}
    assert turn["next_step"].startswith(REJECTED + " ")


async def test_an_approval_is_not_called_a_rejection(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock)
    turn = await review(protocol, answer_with(decision="approve"))
    assert "rejected" not in turn["next_step"]


async def test_closing_the_form_sends_nothing(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock)
    turn = await review(protocol, cancel())
    assert posts(requests_mock) == []
    assert turn["state"] == "needs_approval"
    assert "closed the form" in turn["next_step"] and "browser_url" in turn["next_step"]


async def test_a_gone_approval_is_not_asked(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, approvals=(), status="idle")
    answer = answer_with(decision="approve")
    turn = await review(protocol, answer)
    assert answer.asked == [] and posts(requests_mock) == []
    assert turn["next_step"] == "This approval is no longer pending."
    assert "rejected" not in turn["next_step"]


async def test_an_approval_that_goes_away_while_the_form_is_open_is_not_sent(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock)
    answer = answer_with(decision="approve")

    original = answer.__call__

    async def answered_late(context, params):
        requests_mock.get(f"{CHAT}/status/", json={"status": "idle", "pending_approvals": []})
        return await original(context, params)

    turn = await review(protocol, answered_late)
    assert posts(requests_mock) == []
    assert turn["next_step"] == "This approval is no longer pending."


async def test_without_forms_nothing_is_sent(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock)
    turn = await review(protocol)
    assert posts(requests_mock) == []
    assert turn["state"] == "needs_approval"
    assert turn["next_step"] == "This client can't show forms. The person approves or rejects at browser_url."


async def test_an_unknown_kind_of_approval_goes_to_the_browser(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, approvals=({"approval_id": "a1", "type": "something_new"},))
    answer = answer_with(decision="approve")
    turn = await review(protocol, answer)
    assert answer.asked == [] and posts(requests_mock) == []
    assert turn["next_step"] == "This kind of approval is answered at browser_url."


async def test_markdown_bold_is_dropped_from_sara_s_prose_but_not_from_the_command(
    skyportal_home, protocol, requests_mock
):
    command = COMMAND | {
        "command": 'echo "**x**"',
        "approval_context": {"host": "gpu-a", "why": ["It runs as **root**", "It uses 2**10 and 3**4 bytes"]},
    }
    chat_with(requests_mock, approvals=(command,))
    answer = answer_with(decision="approve")
    await review(protocol, answer)
    lines = answer.asked[0].message.splitlines()
    assert 'Command: echo "**x**"' in lines
    assert "Why: It runs as root" in lines
    assert "Why: It uses 2**10 and 3**4 bytes" in lines


async def test_markdown_bold_is_dropped_from_a_plan(skyportal_home, protocol, requests_mock):
    plan = {"approval_id": "a1", "type": "plan", "reason": "**Rotate** the logs"}
    chat_with(requests_mock, approvals=(plan,))
    answer = answer_with(decision="approve")
    await review(protocol, answer)
    assert "Plan: Rotate the logs" in answer.asked[0].message


async def test_markdown_bold_is_dropped_from_an_access_label(skyportal_home, protocol, requests_mock):
    scope = SCOPE | {"scope": SCOPE["scope"] | {"label": "**kubectl** on team-k8s", "namespace": "ml"}}
    chat_with(requests_mock, approvals=(scope,))
    answer = answer_with(decision="approve")
    await review(protocol, answer)
    assert "Access: kubectl on team-k8s" in answer.asked[0].message


async def test_a_plan_is_asked_with_its_reason(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, approvals=({"approval_id": "a1", "type": "plan", "reason": "Rotate the logs"},))
    answer = answer_with(decision="approve")
    await review(protocol, answer)
    assert "Plan: Rotate the logs" in answer.asked[0].message
    assert posts(requests_mock)[0].json() == {"decision": "approved", "type": "plan"}


async def test_scope_namespace_comes_from_the_choices(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, approvals=(SCOPE,))
    answer = answer_with(decision="approve", namespace="serving")
    await review(protocol, answer)
    assert answer.asked[0].requested_schema["properties"]["namespace"]["enum"] == ["ml", "serving"]
    assert "Access: kubectl on team-k8s" in answer.asked[0].message
    [post] = posts(requests_mock)
    assert post.json() == {"decision": "approved", "type": "scope", "namespace": "serving"}


async def test_a_scope_with_a_namespace_already_chosen_asks_no_namespace(skyportal_home, protocol, requests_mock):
    chosen = SCOPE | {"scope": SCOPE["scope"] | {"namespace": "ml"}}
    chat_with(requests_mock, approvals=(chosen,))
    answer = answer_with(decision="approve")
    await review(protocol, answer)
    assert "namespace" not in answer.asked[0].requested_schema["properties"]
    assert posts(requests_mock)[0].json() == {"decision": "approved", "type": "scope"}


async def test_the_turn_after_a_decision_is_what_comes_next(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock)
    turn = await review(protocol, answer_with(decision="approve"), ask_wait_seconds=5)
    assert (turn["state"], turn["approvals"]) == ("answered", [])
    assert len(posts(requests_mock)) == 1


async def test_a_stale_status_never_answers_the_card_twice(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, stale=True)
    requests_mock.get(f"{BASE}/api/v1/agent/permission/", json={"permission_mode": "autoapprove"})
    turn = await review(protocol, answer_with(decision="reject", reason="no"))
    [post] = posts(requests_mock)
    assert post.json() == {"decision": "rejected", "type": "bash_command", "rejection_reason": "no"}
    assert turn["state"] == "needs_approval"
    assert turn["next_step"] == f"{REJECTED} {ANSWER_SENT}"


async def test_an_approval_that_stays_listed_says_the_answer_was_sent(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock, stale=True)
    turn = await review(protocol, answer_with(decision="approve"))
    assert len(posts(requests_mock)) == 1
    assert turn["next_step"] == ANSWER_SENT


async def test_the_guard_and_the_wait_share_one_deadline(skyportal_home, protocol, requests_mock):
    chat_with(requests_mock)
    listed = {"status": "awaiting_approval", "pending_approvals": [COMMAND]}
    first_read_after_the_answer = []

    def status(request, context):
        if not posts(requests_mock):
            return listed
        first_read_after_the_answer.append(time.monotonic())
        if time.monotonic() - first_read_after_the_answer[0] < 0.75:
            return listed
        return {"status": "processing"}

    requests_mock.get(f"{CHAT}/status/", json=status)
    started = time.monotonic()
    turn = await review(protocol, answer_with(decision="approve"), ask_wait_seconds=1.2, poll_interval=0.05)
    assert turn["state"] == "working"
    assert time.monotonic() - started < 1.58


async def test_a_card_covering_several_targets_goes_to_the_browser(skyportal_home, protocol, requests_mock):
    several = COMMAND | {"batch_commands": [{"host": "gpu-a"}, {"host": "gpu-b"}]}
    chat_with(requests_mock, approvals=(several,))
    answer = answer_with(decision="approve")
    turn = await review(protocol, answer)
    assert answer.asked == [] and posts(requests_mock) == []
    assert turn["next_step"] == "This approval covers several targets. The person approves or rejects at browser_url."


async def test_a_card_with_one_target_is_asked(skyportal_home, protocol, requests_mock):
    one = COMMAND | {"batch_commands": [{"host": "gpu-a"}]}
    chat_with(requests_mock, approvals=(one,))
    answer = answer_with(decision="approve")
    await review(protocol, answer)
    assert len(answer.asked) == 1 and len(posts(requests_mock)) == 1
