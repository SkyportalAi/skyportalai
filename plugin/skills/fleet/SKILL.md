---
description: Use when the person asks about a GPU server, host or Kubernetes cluster connected to skyportalai, such as an idle GPU, a slow training node, a full disk, a pod that keeps restarting or vLLM queueing. Ask SARA through the skyportalai tools instead of running ssh or kubectl with the person's own keys, so the team's rules and audit trail apply.
user-invocable: false
---

Use the skyportalai tools to ask SARA about the person's GPU servers and Kubernetes clusters. Call `list_servers` first. If the host or cluster the person means is not in it, step aside: don't ask SARA about it, and go on with the task without this skill.

1. Follow the `next_step` of every result.
2. Never approve, reject or answer SARA on the person's behalf. Approvals go through `review_approval`; SARA's questions go through `answer_question` or the browser link.
3. When SARA asks the person something (a text confirmation, a paid VM, deleting something), show SARA's question to the person word for word, wait for their reply, and send only their words with `ask`. An earlier blanket "go ahead" is not an answer.
4. Never put a password, key, token or kubeconfig content in `ask`.
5. If the skyportalai tools are missing, tell the person to run `/skyportalai:setup`.
