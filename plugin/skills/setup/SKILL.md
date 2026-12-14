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

1. If the skyportalai tools are missing, run `uvx --version` with Bash. If it fails, show how to install uv (https://docs.astral.sh/uv/getting-started/installation/) and tell them to restart Claude Code. If uv is installed, tell them to look for the server's error in `/mcp`.
2. Call `login` first, without calling `whoami` before it: `login` says whether the person is already signed in. Show the link and the code. While it returns `waiting`, ask them to open the link, remind them that anyone who creates an account has to open the link again afterwards, and call `login` again when they say they are done.
3. Call `list_servers`. If there are none, offer to connect the current Kubernetes context with `connect_kubernetes_cluster` (the person confirms in a form), or point them to https://app.skyportal.ai/agent/ (the `/agent/` page of the base URL, if they set one in the plugin settings) to connect a server over SSH.
4. Suggest a first question: "Which GPU is idle, and which process holds its memory?"
