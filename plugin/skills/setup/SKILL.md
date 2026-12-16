---
description: Sign in to skyportalai, see the servers you can use and ask SARA a first question.
disable-model-invocation: true
allowed-tools:
  - mcp__plugin_skyportalai_skyportalai__login
  - mcp__plugin_skyportalai_skyportalai__whoami
  - mcp__plugin_skyportalai_skyportalai__list_servers
  - mcp__plugin_skyportalai_skyportalai__connect_kubernetes_cluster
---

Set up skyportalai for the person, in this order.

1. If the skyportalai tools are missing, finish the installation. Run `"${CLAUDE_PLUGIN_ROOT}/scripts/skyportalai-mcp" --prepare "${CLAUDE_PLUGIN_DATA}"` with Bash, or `& "${CLAUDE_PLUGIN_ROOT}/scripts/skyportalai-mcp.cmd" --prepare "${CLAUDE_PLUGIN_DATA}"` with PowerShell, and a timeout of 600000 ms. It downloads what the server needs, up to about 70 MB, and prints `ready` at the end. Then tell them to run `/mcp reconnect all` and `/skyportalai:setup` again, or to open a new session in 15 minutes where there is no `/mcp`. If it fails, show its error and how to install uv themselves (https://docs.astral.sh/uv/getting-started/installation/).
2. Call `login` first, without calling `whoami` before it: `login` says whether the person is already signed in. Show the link and the code. While it returns `waiting`, ask them to open the link, remind them that anyone who creates an account has to open the link again afterwards, and call `login` again when they say they are done.
3. Call `list_servers`. If there are none, offer to connect the current Kubernetes context with `connect_kubernetes_cluster` (the person confirms in a form), or point them to https://app.skyportal.ai/agent/ (the `/agent/` page of the base URL, if they set one in the plugin settings) to connect a server over SSH.
4. Suggest a first question: "Which GPU is idle, and which process holds its memory?"
