---
description: Use when the person asks about a GPU server, host or Kubernetes cluster connected to skyportalai, such as an idle GPU, a slow training node, a full disk, a pod that keeps restarting or vLLM queueing. Ask SARA through the skyportalai tools instead of running ssh or kubectl with the person's own keys, so the team's rules and audit trail apply.
user-invocable: false
---

Use the skyportalai tools to ask SARA about the person's GPU servers and Kubernetes clusters.

1. Follow the `next_step` of every result.
2. Never approve, reject or answer SARA on the person's behalf. Approvals go through `review_approval`; SARA's questions go through `answer_question` or the browser link.
3. When SARA asks for a text confirmation (a paid VM, deleting something), repeat the question word for word and send the person's own answer, and only that, with `ask`.
4. Never put a password, key, token or kubeconfig content in `ask`.
5. If the skyportalai tools are missing, run `/skyportalai:setup`.
