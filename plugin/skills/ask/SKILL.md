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

Ask SARA, the skyportalai agent, this question with the `ask` tool: $ARGUMENTS

Then show what SARA answers.

1. Follow the `next_step` of every result.
2. Never approve, reject or answer SARA on the person's behalf. Approvals go through `review_approval`; SARA's questions go through `answer_question` or the browser link.
3. When SARA asks the person something (a text confirmation, a paid VM, deleting something), show SARA's question to the person word for word, wait for their reply, and send only their words with `ask`. An earlier blanket "go ahead" is not an answer.
4. Never put a password, key, token or kubeconfig content in `ask`.
5. If the skyportalai tools are missing, tell the person to run `/skyportalai:setup`.
