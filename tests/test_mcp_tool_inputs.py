"""What the model may fill in for each tool: never a decision, an answer or a confirmation."""

import pytest
from mcp_helpers import list_tools, make_server

pytestmark = pytest.mark.anyio

EXPECTED_INPUTS = {
    "login": set(),
    "whoami": set(),
    "list_servers": set(),
    "ask": {"question", "server_ids", "chat_id"},
    "chat_status": {"chat_id"},
    "review_approval": {"chat_id", "approval_id"},
    "answer_question": {"chat_id", "question_sequence"},
    "connect_kubernetes_cluster": {"context", "name"},
}


async def test_tool_inputs_are_exactly_these():
    tools = await list_tools(make_server())
    assert {tool.name: set(tool.input_schema.get("properties", {})) for tool in tools} == EXPECTED_INPUTS
