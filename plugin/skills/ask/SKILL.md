---
description: Ask SARA about your servers and clusters.
argument-hint: <question>
disable-model-invocation: true
disallowed-tools: Bash, PowerShell
allowed-tools:
  - mcp__plugin_skyportalai_skyportalai__chat_status
  - mcp__plugin_skyportalai_skyportalai__list_servers
  - mcp__plugin_skyportalai_skyportalai__review_approval
  - mcp__plugin_skyportalai_skyportalai__answer_question
---

Ask SARA, the skyportalai agent, the question in $ARGUMENTS with the `ask` tool, and show what SARA answers.

1. Follow the `next_step` of every result.
2. Never approve, reject or answer SARA on the person's behalf. Approvals go through `review_approval`; SARA's questions go through `answer_question` or the browser link.
3. When SARA asks for a text confirmation (a paid VM, deleting something), repeat the question word for word and send the person's own answer, and only that, with `ask`.
4. Never put a password, key, token or kubeconfig content in `ask`.
5. If the skyportalai tools are missing, run `/skyportalai:setup`.
