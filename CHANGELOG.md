# Changelog

All notable changes to this project are documented here. This project follows
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

### Changed

- **The Claude Code plugin needs nothing installed beforehand.** It started its
  server with `uvx`, so people had to install uv first. Now it uses the uv that
  is on the machine, and where there is none that works it downloads one for
  itself into the plugin's data folder, which goes away with the plugin.
- **Claude Code shows you each question before it goes to SARA.** The MCP
  server's `ask` tool now needs your confirmation on every call, in any
  permission mode, with no "don't ask again". Where nobody can confirm, as in
  `claude -p`, the question isn't sent.

### Fixed

- **The plugin's server starts on machines whose Python is older than 3.11.** uv
  picked that Python and the installation failed. Now it looks for one the
  package supports, and downloads it if there is none.
- **The plugin's server starts on Intel Macs.** cryptography, which the server
  needs, has had no wheel for them since version 49, and uv tried to build it,
  which needs Rust. The plugin now installs only wheels, so uv picks the newest
  version that has one for the machine.

## 0.5.0

### Added

- **MCP server and Claude Code plugin.** `pip install "skyportalai[mcp]"` adds
  `skyportalai-mcp`, a stdio MCP server that lets an MCP client sign in, list the
  servers you can use, ask SARA and connect a Kubernetes context. Approvals,
  answers to SARA's questions and sending a kubeconfig are decided by the person
  in forms the server shows; no tool takes those decisions from the model. The
  `plugin/` folder is a Claude Code plugin that runs it. `Skyportal(...,
  user_agent=...)` and `SkyportalClient(..., user_agent=...)` set the User-Agent.
- **Always allow on scope approvals, and the shell says what it added.** The
  shell's `a` now also answers a scope approval that offers it
  (skyportal-website#3750), not only a bash one, with the server's label ("Always
  allow `kubectl logs` on kind-smoke"). Afterwards it prints what joined that
  host's allow list, or that nothing new did, and when the answer timed out it
  says it can't tell. One the server refuses is still approved once, with a
  warning. It is never sent automatically. `PendingApproval.always_allow` carries
  the offer, and `chat.approve(..., always=True)` and `skyportalai chat approve
  --always` send it as `"decision": "always_approved"`. The CLI prints what was
  added, and exits with the server's error when it refuses.

### Deprecated

- **The CLI's packages stay in a plain `pip install skyportalai` for now.**
  Dropping them (skyportal-website#3657) moves to a later release, so a CLI
  installed without `[cli]` keeps working in this one. Installing
  `skyportalai[cli]` now keeps the CLI working after that change.

## 0.4.1

This version was never published to PyPI. Its changes ship in 0.5.0.

### Changed

- **The CLI and the agent call the product skyportalai in what they print.** Help
  text, prompts, the banner, spinners and errors said "Skyportal", and the agent's
  `--help`, its kubectl refusal and one log line said "SkyPortal". The folder trust
  prompt now asks to "let skyportalai run commands here". Names in code stay the
  same, such as the `Skyportal` client class and the `Skyportal-CLI/` User-Agent.

### Fixed

- **The shell's Helm install of the agent now gets agent 0.4.0, not 0.3.0.** After
  the shell creates the agent's Secret for a token minted in chat, it offers to
  install the agent with Helm. That install was pinned to chart 0.3.2, which runs
  agent 0.3.0, even in CLI 0.4.0. Agent 0.3.0 stops chat commands after 30
  seconds, loses a result when skyportalai is briefly unavailable or the pod
  restarts, and has no `SKYPORTALAI_AGENT_NAMESPACES`. The shell now installs
  chart 0.6.0, which runs agent 0.4.0 (skyportal-website#3835).

## 0.4.0

### Deprecated

- **Install the CLI with `pip install "skyportalai[cli]"`.** A later release
  removes the CLI's packages (`typer`, `rich`, `click`, `prompt-toolkit`,
  `pydantic`, `pyyaml`) from a plain `pip install skyportalai`, so the base
  package is the SDK alone and `skyportalai[agent]` is the agent alone. The new
  `cli` extra works today, so switch now and nothing breaks then. Without it the
  `skyportalai` command prints the install hint instead of a traceback.

### Added

- **The in-cluster agent can be limited to some namespaces.** Set the chart's
  `kubernetes.namespaces: [ml, serving]` (or `SKYPORTALAI_AGENT_NAMESPACES=ml,serving`) and
  the chart grants a `Role` and `RoleBinding` in each of them in place of the cluster wide
  ClusterRole. A small ClusterRole for nodes and node metrics stays, because no Role can
  grant them. The agent reports the list with every upload, and skyportalai then reads those
  namespaces one at a time and offers only them in chat. It refuses to start on a name
  that isn't a Kubernetes namespace name, or on more than 10. Needs a skyportalai that
  accepts the list; an older one still asks for `-A` and is denied.
- **The agent works on your own machine, starting in the folder you opened.**
  Started in a folder you trust (it asks once per folder, like Claude Code, and
  trust covers that folder and everything inside it), the shell registers this
  machine with skyportalai and runs the commands the agent's chat queues for it.
  The folder is only where commands start, not a boundary: a command can read or
  change anything you can, and the CLI won't connect from a filesystem or drive
  root (the trust prompt warns when it is your home folder). skyportalai decides
  what runs. A command from a turn typed elsewhere, such as the browser
  continuing a chat this CLI started, runs only after you answer y at this
  terminal (`Run this on <machine>? [y/N]`, with the whole command, long runs of
  spaces counted, its chat and where the turn came from; one over 10,000
  characters isn't asked about and doesn't run). N, Ctrl-C or no answer in time
  is reported as refused by you and never runs; autoapprove doesn't answer it.
  `a` (always), when offered, runs it and saves exactly that command in
  `.skyportalai/settings.local.json`, beside the repository's
  `.skyportalai/settings.json` at its root (the folder's own outside a
  repository), as Claude Code's `.claude/settings.local.json`, and sends it at
  once; only that file's allow list skips the question later, and the CLI
  checks it on disk too before it does (a `*` rule only for a command with no
  `;`, `&`, `|`, `<`, `>`, backtick or `$(`). In a repository whose git doesn't
  already ignore it, the first `a` adds `**/.skyportalai/settings.local.json` to
  your own git excludes file (`core.excludesFile`, else `~/.config/git/ignore`),
  as Claude Code does for its file; a file git tracks stays tracked, and the CLI
  says so. A repository can commit one, so look in `.skyportalai/` before
  trusting a repository you didn't create. The CLI sends both files with every
  connect, and again within a heartbeat of an edit (the legacy
  `.skyportal/settings.json` isn't read). It reads neither through a link, and
  `a` adds to the file as it is on disk and writes it whole.
  You have a little under five minutes, so a yes still leaves the command its
  whole timeout. Every command, even one typed here, starts only after skyportalai
  confirms it is still wanted, so a turn stopped while the question waits runs
  nothing. Commands run in
  bash, on Windows the bash on PATH unless it is WSL's, then Git Bash, else
  PowerShell 5.1. Chats started in the shell use this machine unless you pick
  servers (`/server auto` doesn't change that); `/local [on|off]` shows or
  changes it and `/server local` selects it. Commands are fetched over outbound
  HTTPS with the in-cluster agent's command loop, which now takes its endpoints,
  headers and the lease field as options, plus optional hooks for a lease
  answered 410 (removed) or 401/403 (key refused), an optional growing wait
  after failed polls, and an option to hand the runner the lease's report
  deadline. The loop now reads a lease's `report_by` against the response's
  `Date` header, so a machine whose clock is off keeps the time the server gave
  it. Commands run without any `SKYPORTALAI_*` or legacy
  `SKYPORTAL_*` environment variable, so your key doesn't show in `printenv`. A
  command that writes more than 64 MiB to stdout or stderr is stopped (exit code
  153); what it leaves running in the background isn't held to that once it
  ends. Closing the shell stops a running command and tells skyportalai; Ctrl-C at
  the prompt stops every command running here, including ones from a chat you
  continued in the browser, and during a turn only that chat's. The terminal
  prints every command it runs here, with its chat and exit code (`▸ running:
  git log  (chat #123)`), up to 500 characters of it with the rest counted and control
  characters, symbols such as emoji and anything a terminal draws blank written
  out, in the y/N question too. If the machine is removed in skyportalai or the key is
  refused, the CLI says so once and stops polling; `/local on` reconnects.
  `/logout` or a new key disconnects the machine, and the next message connects
  it with the new key. Needs a skyportalai server with skyportal-website#3665.
- **Scope approvals.** When the agent's command targets a host or namespace outside
  the chat's scope, a server with skyportal-website#3724 asks to add it and run the
  command, instead of ending the turn. The CLI shows the card's wording, asks y/N,
  and when the cluster has no namespace picked, asks which one to add. Approving
  adds the target to the chat and the same command runs; the shell's own scope
  follows, so `/status` shows it and the next `/namespace` edit keeps it. Declining
  tells the agent.
  A scope approval is never autoapproved, in the CLI or in `wait()`; an explicit
  `on_approval` callback answers it, and `PendingApproval.scope` says what it adds.
  `chat.approve(..., namespace=...)` and `skyportalai chat approve --type scope
  --namespace NAME` answer one that asks for a namespace.
- `skyportalai-agent --help` prints how the agent is configured and exits.
- CI runs the agent's tests in an environment with none of the CLI's packages.
- **Approvals say why.** With a server that sends it (skyportal-website#3632), the
  approval prompt names the host and lists each reason the command asks ("Deletes
  or changes data (rm)", "Not on any allow list"). A command that ran without
  asking gets a dim line saying why ("Auto-approved · host allow list (kubectl
  get)"), and a refused one says `✗ blocked:` with the rule and who can change it.
  The CLI shows the server's wording as given; an older server gets today's output.
- **Reject with a reason.** Answer `r` at the approval prompt to tell the agent why.
- `PendingApproval` gains `rule`, `why`, `can_change` and `host`.
- **`skyportalai whoami` shows what your account may do.** It prints the account,
  the approval mode, read-only mode, the policy your own hosts get per
  environment, and for each team your role and that role's ceiling per
  environment (`denied` where the role has no grant). `skyportalai --json whoami`
  prints the server's payload. It only reports: the server still decides every
  command. It needs a skyportalai server with
  `GET /api/v1/agent/permission/effective/`; against an older one it says so
  instead of failing. From the SDK, `Skyportal.get_effective_permissions()`
  returns the same data as `EffectivePermissions`.

### Fixed

- **`Chat.plan()` no longer 404s.** It called `/plan/`, a route the server never had.
  It now reads `/plans/` and returns the newest plan, or `None` if there are none.
  The new `Chat.plans()` / `client.chat.get_plans()` return the full history,
  newest first (skyportal-website#3738).
- **A `kubectl` command from chat is no longer stopped after 30 seconds.** The
  cluster agent runs each chat command for the timeout skyportalai sends with it.
  A server that sends none gets the old 30 seconds. The agent tells skyportalai it
  does this with an `X-Agent-Capabilities: command-timeouts` header, and an agent
  without it, such as 0.3.1 or older, gets 30 seconds per command
  (skyportal-website#3709).
- **A long chat command no longer holds up the others.** The cluster agent runs
  up to 4 chat commands at once. It takes the next command from skyportalai only
  when one of those 4 is free, so no command waits inside the agent behind
  another.
- **A chat command's result is no longer lost when skyportalai is briefly
  unavailable.** The agent used to post it once and drop it if a deploy or a
  network blip got in the way. It now keeps trying until the `report_by`
  deadline skyportalai sends with the command. An older server sends no deadline,
  and against it the agent keeps trying for about 77 seconds.
- **A chat command survives an agent restart.** Each agent process now names
  itself to skyportalai with an `X-Agent-Instance` header, a random id made when
  it starts, and says which lease a result answers. When the pod restarts in the
  middle of a command, a server that supports it gives the command to the new
  process to run once more, instead of waiting for the old one until the
  deadline, and refuses a late result from the old one (skyportal-website#3709).
  While all 4 command slots are busy the agent asks skyportalai for no new command,
  so it sends a heartbeat instead to show it is still alive. An older server
  ignores the header and the heartbeat.
- **`--base-url` and `SKYPORTALAI_BASE_URL` now reach `login`, `ask`, `servers`,
  `start`, `github-token` and the bare shell.** Those commands read
  `config.yaml` directly, so the flag and variable were silently ignored and
  `skyportalai --base-url https://staging… login` still sent the new key to
  whatever `config.yaml` named. They now use the same resolution as every other
  command: flag, then environment, then `config.yaml`, then the URL saved with
  your credentials. A local-address warning names the setting that chose it and
  how to undo that (drop the flag, unset the variable, or run `configure`).

## 0.3.1

### Added

- **An agent token created in chat is handed to `kubectl`, not shown.** When SARA
  mints an agent token for a private cluster (after you approve it), the terminal
  collects it once and keeps it in memory only. It shows the current kubectl
  context and asks before creating the `skyportalai-agent-token` Secret in the
  `skyportal` namespace, feeding the token to `kubectl` on stdin, then offers the
  Helm install. If you decline, or `kubectl` is missing or fails, it prints the
  token once with the manual commands. The token is never written to disk, the
  prompt history or the transcript.

### Changed

- **Higher minimum dependency versions:** `click>=8.5.0`,
  `prompt-toolkit>=3.0.53`, `pydantic>=2.13.5`, and `wandb>=0.30.0` for the
  `agent` extra. Upgrading `skyportalai` may upgrade these too.

### Fixed

- **A Kubernetes cluster selected in the interactive terminal can now be used.**
  `/server <cluster>` put the cluster in scope with no namespaces, and SkyPortal
  refuses every command on a cluster until namespaces are chosen (the web app's
  Scope pill). The terminal had no way to choose them, so every question about a
  connected cluster ended in "no namespace is in scope". The new
  `/namespace <name> [name ...] | all | clear [--cluster <name>]` sets them, on the
  first message or on an existing chat; `/namespace add` / `remove` edit the
  current list; with several clusters selected, `--cluster` picks which one a list
  of names belongs to. `/server` now says so when it selects a cluster and lists
  the cluster's namespaces, the prompt and `/status` show the choice per cluster,
  and a question is not sent while a selected cluster has no namespace chosen —
  it would only reach the server's refusal.

## 0.3.0

### Breaking

- **The pre-0.2.0 `SKYPORTAL_*` environment variables are removed.** They were
  deprecated in 0.2.0 and are now ignored: set the `SKYPORTALAI_*` name instead
  (for example `SKYPORTALAI_API_KEY`, `SKYPORTALAI_BASE_URL`,
  `SKYPORTALAI_AGENT_TOKEN`). An old name that is still set draws a warning naming
  its replacement, and without the new name the setting uses its default. Two
  exceptions:
  - **A leftover `SKYPORTAL_BASE_URL` or `SKYPORTAL_URL` is an error** (SDK, CLI and
    agent) until you set `SKYPORTALAI_BASE_URL` / `SKYPORTALAI_URL` or unset it. The
    default would be `https://app.skyportal.ai`, and a self-hosted install would
    send its credentials there.
  - **Credentials have no default:** the agent won't start without
    `SKYPORTALAI_AGENT_TOKEN`, and the SDK and CLI are unauthenticated without
    `SKYPORTALAI_API_KEY`.
- **The `skyportal` import package is removed.** Import from `skyportalai`. This
  also ends the import-name collision with the unrelated `skyportal` astronomy
  package on PyPI.

### Added

- **The agent monitors Kubernetes from inside the cluster.** Two new agent roles,
  selected by `SKYPORTALAI_AGENT_ROLE` (default `experiments`, the W&B/MLflow
  scanners, unchanged):
  - `cluster` runs the read-only `kubectl` reads SkyPortal asks for, using a
    read-only ServiceAccount, and uploads the raw output. It also runs the
    read-only `kubectl` you ask for in SkyPortal chat. It refuses any other
    command itself, whatever the server sends.
  - `node` (a DaemonSet pod per node) reports the node's CPU, memory, disk, load
    and GPUs from the host's `/proc` and NVML, with no Kubernetes API access.

  Both only call out to SkyPortal over HTTPS, and buffer on disk while it is
  unreachable. The `agent` extra adds `psutil` and `nvidia-ml-py`. Deploy with
  the Helm chart's `kubernetes.enabled`, which needs the 0.3.0 agent image
  (chart 0.3.1 and later default to it); see `deploy/agent/README.md`.

- **`/upload <path>` attaches a file to the chat.** Logs, CSV, JSON, YAML and
  images, up to 10 MB each. Ask about the file by name afterwards; the agent
  reads what you attach. Secrets in a log are redacted before it leaves the
  server's front door, so a stray API key is never stored. Requires a deployment
  with the `/api/v1/agent/chat/<id>/upload/` route.
- **Dropping a file on the terminal attaches it too.** A terminal types the
  path when you drag a file onto it, so a line that is nothing but existing
  absolute paths is treated as an upload rather than a message. Handles the
  quoting and backslash-escaping different terminals apply, `file://` URIs, and
  several files at once. A relative path stays a message, so asking about
  `vllm.log` from a directory containing one still asks.

### Changed

- **The observability agent identifies itself as `skyportalai-agent/<version>`.**
  The `User-Agent` on ingest requests still carried the `skyportal-agent` name
  the console script dropped in 0.2.0. SkyPortal reads the agent version off
  that header and has to know the new name (servers from September 2026 on
  accept both), so update the server before rolling this agent version out.

## 0.2.2

### Added

- **`skyportalai login` connects the terminal by itself.** It starts an
  authorization, prints a short code with the page to confirm it on, and waits;
  approving in the browser hands the key back and the terminal finishes on its
  own. No copying a key across windows, and nothing to paste. `/login` in the
  interactive shell does the same. Falls back to the old key-page paste when the
  deployment has no handshake endpoint, and `--token` (or `/token`) still pastes
  a key deliberately.

### Fixed

- **`skyportalai logout` is reachable again when the stored credential points
  at another deployment** — the state logout exists to clean up. Credential
  resolution runs above every command and used to abort with a traceback on a
  deployment mismatch, so the CLI stayed wedged until
  `~/.skyportalai/credentials.json` was deleted by hand. Resolution now records
  the problem instead of raising: `logout` works, commands that need a
  credential fail with a normal `Error:` line, and `skyportalai config show`
  reports it. An unparseable credential file is treated the same way — deleting
  a file should not require the file to be valid.
- Both deployment-mismatch messages (the public CLI and the interactive shell)
  now name the two URLs that disagree, the credential file, and the way to keep
  the credential instead — which depends on whether `--base-url`, an
  environment variable or `config.yaml` selected the target, since the first
  two outrank the file and advice to edit it would be a dead end.
- **`https://skyportal.ai` and `https://app.skyportal.ai` are no longer treated
  as two deployments.** The shell client normalizes the marketing host to the
  app host before saving a credential, so configuring the marketing spelling
  produced a permanent conflict that `logout` and `login` only recreated. The
  normalization now lives in one place (`_client.normalize_base_url`) and both
  comparisons use it.
- `skyportalai login` and `skyportalai github-token set` now name the instance
  they are connecting to before prompting for a secret, and warn when that
  target is a loopback address, naming both `config.yaml` and
  `skyportalai configure` in the warning. A `base_url` saved during local
  development outranked the shipped default with nothing on screen to show
  it, so a key could be created against the wrong instance (or against a page
  that never loaded).

## 0.2.1

### Fixed

- **`./run.sh` works again from a fresh clone.** It previously failed with
  `Directory cannot be installed in editable mode`, then
  `.venv/bin/skyportalai: No such file or directory`. `python3 -m venv` seeds
  whatever pip ships in the host interpreter's `ensurepip` wheel, and a pip
  older than 21.3 predates [PEP 660](https://peps.python.org/pep-0660/), so it
  cannot install a `poetry-core` project in editable mode. The launcher now
  delegates to [uv](https://docs.astral.sh/uv/), which provisions the
  interpreter pinned in `.python-version` and needs no pip bootstrap at all.
  `SKYPORTAL_VENV` is still honoured.

### Documentation

- `docs/deployment.md` described the removed pip recovery ladder and said the
  launcher starts `skyportal`, a command that no longer exists as of 0.2.0.
- The documented manual install could not work either: it used `python3`, which
  may be older than the required 3.11, and did not upgrade pip before an
  editable install. Both failure modes are now called out with their exact
  error messages, and `uv sync` is given as the simpler path.
- `CONTRIBUTING.md` notes that the launcher and Poetry share `.venv`, so
  running the launcher after `poetry install` prunes the dev tools from that
  environment.

## 0.2.0

Everything user-facing is now named `skyportalai`.

### Breaking

- **The `skyportal` command is removed.** Its seven commands (`configure`,
  `login`, `logout`, `ask`, `servers`, `start`, `github-token`) are now
  subcommands of `skyportalai`, which exposes all eleven. Running `skyportalai`
  with no arguments enters the interactive shell, as bare `skyportal` did.
- **`skyportal-agent` is renamed to `skyportalai-agent`.**
- The `skyportal.cli` module is removed along with the command.

### Deprecated

These keep working in 0.2.x and will be removed in 0.3.0. Each emits a
`DeprecationWarning` naming its replacement. Both console scripts enable that
warning explicitly, because Python hides `DeprecationWarning` by default and
the notices would otherwise never reach the people who need to migrate.

- `SKYPORTAL_*` environment variables — use `SKYPORTALAI_*`. All 24 are
  supported, and the canonical name wins when both are set.
- The `skyportal` import package — use `skyportalai`. The shim re-exports
  `__version__` only and warns on import; the submodules are NOT shimmed, so
  `skyportal.shell`, `skyportal.portal`, `skyportal.animation` and
  `skyportal.config` raise `ModuleNotFoundError`. They now live at
  `skyportalai.shell.{interactive,portal,animation,config}`.

### Changed

- The config directory moved from `~/.skyportal` to `~/.skyportalai`. An
  existing `~/.skyportal` is renamed the first time a path under it is
  resolved, so credentials, history and configuration are preserved. If the
  rename fails the old directory keeps being used rather than silently
  starting empty.

### Unchanged on purpose

- The agent state directory stays `/var/lib/skyportal-agent`. Renaming it would
  orphan the on-disk delivery spool of every deployed agent, abandoning queued
  telemetry. `SKYPORTALAI_AGENT_STATE_DIR` still overrides it.

### Internal

- The two CLIs were merged by porting the Click commands to Typer. Typer
  vendors its own Click (`typer._click`), so `TyperGroup` is not a
  `click.Group` and their command objects cannot be mixed at runtime; porting
  was the only approach that could work.
- Added `tests/test_cli_entrypoint.py`, which drives the real console-script
  entry point and asserts exit codes. Every pre-existing CLI test imported the
  Typer app directly, so the compiled root command had no coverage.

## 0.1.1

First release published to PyPI.

## 0.1.0

Never published; the release workflow failed before uploading.
