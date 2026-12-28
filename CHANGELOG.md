## [Unreleased]

### Added
- Design system: shared tokens (`design/tokens.css`) for colour, type, spacing (4px baseline), radii, elevation and motion in light and dark themes; IBM Plex Sans/Mono; flat graphite surfaces with one green accent instead of neon, glass and glows; consistent buttons, fields, dialogs, toasts, tabs, cards and focus rings; sentence-case labels; nothing smaller than 11px.
- The interface works offline: Tailwind is compiled at build time and Lucide, Marked, Prism, xterm.js, Monaco and the fonts are served from `app/static` instead of CDNs (`scripts/build_assets.sh` rebuilds them).
- Lossless context compaction, step 1: when a tool output has to be shortened to fit a model's context, the prompt keeps its head and tail, up to three diagnostic lines from the cut part (errors, exit codes, warnings) and a `ref` to the complete output, which stays in the local encrypted memory. New agent tool `recall_output(ref, grep | start_line/end_line)` reads the needed part back (per-call and per-task token caps, scoped to the chat), so the agent no longer repeats a command to see output it already had. Works the same for every provider; the bookkeeping key never reaches a provider request.
- Lossless context compaction: when shortened outputs still do not fit, each stored output keeps only its `ref` line in the prompt instead of being cut further, so no tool result loses its way back. `recall_output` calls no longer count toward the 16 tool calls per run (they have their own per-task budget).

## [2.3.0] - 2026-12-15

### Added
- Agent tool `github_git`: clone, fetch, pull, push and ls-remote against GitHub with the GitHub account connected in RuntimeForce, so private repositories work in local and SSH workspaces, optionally as another user on the host (`run_as`). The token is sent over stdin and exported only inside the shell that runs git: it never appears in a command line, `.git/config`, logs or the model context, and git sends it to `https://github.com/` only.
- Linked repositories: a project can link any number of GitHub repositories to any of its workspaces, local and SSH, in any combination (Project Settings → Git & GitHub: tick any number of repositories in "Your GitHub Repositories" — linked ones stay ticked — then, under Repository links, each row is "repository → workspace" with a folder and, on SSH, an optional user; "+ Add link" adds rows without limit; "Link & check out" processes all new rows; × on a linked row unlinks and keeps the files). A missing or empty folder is cloned; an existing folder gets `git init` + fetch + checkout of the default branch, keeping its files; an existing checkout of the same repository is just linked.
- Git panel shows only the repositories linked to the current project ("repository · workspace"); it no longer scans the file system, which could show repositories and workspaces of other projects. Git commands of a linked repository run as its user on the host (git refuses repositories owned by another user), and `origin` follows the linked repository instead of the project's single remote.
- Git panel Push and Pull work in SSH workspaces with the connected GitHub account (before: "Token authentication is not supported for SSH workspaces yet"), and an existing origin pointing to the same GitHub repository is no longer rewritten.

### Fixed
- An existing checkout whose `origin` uses an SSH host alias from `~/.ssh/config` (for example `git@github.com-app:owner/repo.git`) was treated as another repository, and Git panel push/pull could rewrite such an origin to HTTPS. GitHub remotes are now compared by `owner/repo`, host aliases included.
- The agent no longer ends a task after announcing the next step without doing it ("Шаг 1 выполнен. Переходим к шагу 2... Выполняю..." and then nothing). Such an answer is treated as unfinished: the model is told to call the tools for that step, up to three times per task; a question to the user is still a valid stop.
- `sudo -iu USER` (combined flags) without a command is recognised as an interactive shell, both by the agent's shell guard and by the terminal, which now switches to that user.
- SSH authentication errors say why: the methods the server accepts (e.g. only `publickey`), and for root with a password that many servers refuse root password login (`PermitRootLogin prohibit-password`, the Ubuntu default) even when the password is right.

## [2.2.0] - 2026-12-14

### Added
- Terminal prompt shows where commands really run: `user@host:dir` of the primary workspace (it always showed the local `dm@dm-u:~$`, even for an SSH server), and it updates when the primary workspace or project changes.
- The terminal remembers `cd`, `su [-] USER`, `sudo -i` and `exit`: every command still runs in a fresh shell, but the terminal applies the remembered directory and user to each command (`su - USER -c '…'` when logged in as root, `sudo -u USER -H` otherwise) and keeps that state per workspace across reloads.
- Settings gear next to the Explorer and Git panel titles: opens that panel's settings (Workspaces & SSH, Git & GitHub) directly in a modal, without going through Project Settings.
- `GET /api/v1/workspaces/identity`: user, host, root and home of a workspace, without running a command.

### Fixed
- The agent could report command output that never happened (for example `su - flhunterbot` followed by "`whoami` → `flhunterbot`" while the shell was still `root`). Final answers are now held back until a grounding check compares every quoted command output (inline `` `cmd` → `output` `` and `$ cmd` transcripts) with the real stdout/stderr; a contradicted answer is sent back to the model with the actual results, and if it repeats, the answer is shown with a warning that lists the real output.
- Commands that need an interactive terminal (`su - USER`, `sudo -i`, bare `bash`, `ssh host`, `exit`) are no longer run: each call is a fresh non-interactive shell, so they "succeeded" with no effect. The tool result explains how to run as another user (`su - USER -c 'CMD'`, `sudo -u USER -H bash -lc 'CMD'`); `cd`/`export`-only commands get a note that the change does not persist.
- A repeated command inside a task returned the result of its first run even after other commands changed the system (for example `ufw status` before and after `ufw enable`). A cached result is now reused only when nothing ran in between, and it is marked as cached.
- Commands whose arguments arrived as a JSON string were missing from the session terminal log.
- Command results name the workspace they ran in.

## [2.1.0] - 2026-12-14

### Reliability (R1–R6)
- Failure-injection suite: the real agent loop against fake Groq/OpenRouter/Gemini endpoints, 20 failure scenarios × 10 tasks. Before 182/200 runs ended with a completed task or a clear message (1 hang, 17 silent endings); now 200/200.
- Failover: errors are classified (bad key, no access, quota, no credits, rate limit, server error, context length, interrupted stream, timeout). Retry-After and "try again in" are honoured (a 429 now pauses a model 21 s instead of 180 s), backoff has jitter, a bad key disables the provider with "update it in Settings → Providers", and a task stops after 40 model requests with a clear message.
- Tool-call history works across providers: calls and results are paired, ids are made portable, Ollama gets object arguments. Adapter checks for 11 providers: 30/35 → 35/35 (fake wire formats).
- Context and cost guard: memory and history caps, only the newest screenshot stays attached (a 6-screenshot task sends 0.52 MB instead of 1.72 MB), token budgets per task (600k) and per day (5M), configurable.
- Process health: an unexpected error ends the task with a message instead of a stuck stream; startup self-check with /health 503 on fatal problems; systemd restart policy with backoff.
- "Copy diagnostics" in Settings → Updates: versions, health, provider states, usage, quotas, memory size, recent log lines; secrets are redacted (test plants 19 secrets, 0 leak).

### Routing and memory (R7)
- Memory graph no longer grows without bound: duplicates merged, old sessions summarised, caps per session and project. A 200-prompt chat: 701 → 277 nodes, 1.84 → 0.70 MB.
- Need-to-know memory: trivial prompts get no memory; others get the most relevant entries (hybrid vector + keyword search) packed to a budget. Memory per prompt 1,095 → 145 tokens, precision 0.31 → 1.00, recall 0.89 → 0.74.
- Token counts use a real tokenizer (cl100k, offline) with a language-aware fallback; request estimate error +150% → +11%.
- Provider quotas are learned from rate-limit headers and 429 bodies; requests that would exceed a window wait or go to another model (simulated Groq window: 10 → 0 rate-limit errors).
- Task profile and context plan: models whose context window cannot fit even the shrunk request are skipped with the reason; models without quota headroom, weaker models for complex tasks and cloud models for prompts containing credentials are tried later; memory is repacked for small-window models instead of dropped.
- `memory_search` and `memory_expand` tools let the agent pull more memory from the current chat (capped per call and per task).
- Routing and memory metrics (estimate vs provider-reported usage, limit errors per 100 tasks, memory tokens, routing time) in the diagnostics bundle. Tokens per request in a memory-heavy chat: 1,472 → 672.

### Offline
- The offline verification key is refreshed while online (daily, and immediately when a new offline token is signed by an unknown key), so a server key rotation no longer breaks offline use. After a rotation the previous key only verifies older tokens, for at most 30 days.

### Release
- The version lives in `app/config.py`; `scripts/set_version.py` (run by semantic-release) updates it, `debian/changelog`, this file and the packaging README; a test checks they agree.

### Interface refresh (2.1)
- First run: the empty chat explains what the operator does, offers example tasks and, when no model is connected, a "connect a model" step that opens Providers.
- Accessibility: navigation icons are real buttons with names, every control has an accessible name, visible keyboard focus everywhere, settings is a labelled dialog, smallest text is 11px, muted text meets WCAG AA (5.4:1 dark, 5.1:1 light), reduced-motion support.
- Narrow windows and phones: the chat takes the full width, side panels open as drawers (Esc or a tap on the chat closes them), settings stacks its tabs on top, workspace tabs show icons only.
- Empty lists (sessions, projects, files) say what to do instead of staying blank. Setup assistant copy no longer says "Start Coding".

### Workspaces and SSH
- Several workspaces per project: local folders and SSH hosts are connected at the same time. The primary one is the default; agent tools take an optional `workspace` argument (name or id), so one task can, for example, read a file locally and deploy it to a server. The explorer shows each workspace as its own root and the editor saves to the workspace a file was opened from.
- The agent no longer falls back to chat when a workspace is connected: core workspace tools are always offered (before, a prompt such as "you have SSH access now, try again" got no tools and the model asked for credentials). The system prompt lists every connected workspace with its type, `user@host` and root, and forbids asking for credentials RuntimeForce already holds.
- SSH workspaces created from the UI were saved without credentials (the plaintext password/key was dropped), so every connection failed with "No authentication methods available". Credentials are now encrypted on save, the connection is tested before saving, and a public key pasted instead of a private one is rejected.
- Workspaces can be edited (name, path, host, port, user, password or key); empty secret fields keep the stored ones and a replaced key is deleted when unused.
- SSH file tree: `~` is resolved to the remote home (single-quoted `~` and SFTP never expanded it, so the tree was empty); listing is one round-trip; Paramiko no longer blocks the event loop; the sudo password goes through stdin instead of the command line.
- The workspace "Test" button works (its endpoint was missing: `Not Found`) and reports the real reason on failure (authentication, host/port, missing key, missing folder).
- Workspace lists no longer send encrypted passwords to the browser; file and workspace names in the explorer are HTML-escaped.
- UI modules are served with `Cache-Control: no-cache`, so an update never runs with stale JavaScript.

## [2.0.1] - 2026-12-08

### Fixed
- A fresh installation crashed on first start with `no such table: projects`: the workspace migration caught the stdlib `sqlite3.OperationalError`, but the database is SQLCipher, which raises its own class. The migration now checks the schema first. A test boots the app on an empty home directory.

## [2.0.0] - 2026-12-08

RuntimeForce 2.0: the local-first Personal AI Operator. Includes the unreleased 2.0 development work listed below.

### Manual model list
- Manual mode with the Free filter showed no models: discovery tags Gemini and Groq models as tier "unknown" and the UI hid every unknown model, while the router treats both providers as free. `/api/v1/models` now returns the router's classified tier (`catalog_tier` keeps the raw value), so Gemini, Groq and OpenRouter `:free` models appear under Free.
- When the manual list is empty, it explains why per provider or model: nothing selected, no API key, key rejected, no credits (402), provider unreachable, model hidden by the Free/Pro/Local filter or the plan. `/api/v1/models` adds `provider_status` and per-model `unavailable_reason`; paused models are marked in the list.

### Provider failover
- Gemini: add Google's placeholder `thought_signature` to tool calls in history that have none (for example calls made earlier by Groq). Gemini 2.5 rejected such requests with "Function call is missing a thought_signature", which then disabled Gemini.
- A model whose request is rejected is paused for 30 minutes instead of being blacklisted until the app restarts.
- Errors that arrive without output keep the provider's real error, so "no credits" (402), auth, and rejections are classified correctly instead of as an empty response.
- When no selected model can answer, the error lists every selected model and why it was not used (rate limit with retry time, no credits, rejected request, missing key, plan, Free/Pro/Local filter, unknown pricing, no tool or image support) and where to fix it. The router and coordinator also log these reasons.

### Offline use
- When runtimeforce.dev is unreachable, keep working with server-signed entitlements: the app stores the RS256 `offline_token` from each entitlements response, pins the server public key, and accepts the token only if it verifies, is unexpired, and was issued for the current access token. Unsigned cached entitlements are no longer trusted offline. Requires the matching server release.
- Pin `PyJWT` explicitly in requirements.

### Security
- Remove the unused `jwt_token` parameter from the AES-256-GCM credential layer and BYOK key service; keys were always derived from the local master key only, and the signature no longer suggests otherwise.

### Plans
- Treat a negative plan limit (`-1`) as unlimited for projects, SSH hosts, and Git repositories, matching the server's four-tier catalog (Enterprise); `0` and missing limits still block.

### Documentation
- Align README, Project_Context, docs, and in-app text with the claims audit: Operator identity in the app title and setup assistant, no credits or settings sync in sign-in copy, LOCAL mode no longer called "100% offline", current Organizer reachability, Git agent-tool scope, Gemini round-trip test coverage, and the fact that the app needs runtimeforce.dev to verify accounts (offline use is planned).
- Add a source-verified capability status table for the agent loop (implemented, partially integrated, not exposed, planned) to `docs/OPERATOR.md` and `docs/ROADMAP.md`.
- Stop documenting the retired `/operator` page and `/api/v1/operator/*` endpoints as available.

### Added
- Confirmation-based action policy for agent tools: file access outside the selected workspace runs after the user approves the exact operation, through a driver scoped to that location without project credentials; `git_commit` shows repository, staged paths, and message in one approval; writes to security-sensitive files require approval inside the workspace too.
- Agent clicks and key presses on external (non-local) websites require approval showing the exact action and page URL; session approval applies per site origin.
- The approval dialog distinguishes non-shell actions, which can be approved once or for the session only.

### Removed
- Remove the unused `AgentSafetyGuardService`, whose protected-directory list blocked every absolute path and whose workspace check rejected all out-of-workspace access.

### Security
- Wrap every tool result in model history as a delimited `untrusted_data` JSON envelope and add an untrusted-data policy to all system prompts; label retrieved memory and screenshot text as data, not instructions.
- Stop silently re-rooting absolute paths outside the workspace into the workspace (`/etc/hosts` became `<root>/etc/hosts`); such paths now go through the approval policy.

### Changed
- Translate remaining Russian code strings, UI text, and comments to English (coordinator status and limit messages, relative-time labels, chat send error, CSS/HTML/JS comments); Russian intent-routing patterns stay because they are functional.
- Run the GitHub Actions test workflow only on manual dispatch; tests run locally with `PYTHONPATH=. python -m pytest tests -q`.

### Tests
- Add a coordinator-level failover regression test: a failed candidate's partial text and incomplete tool call never reach the UI, chat history, tool execution, or the next candidate's request.
- Validate the Gemini tool round-trip through the real LiteLLM wire format (model -> function call with `thoughtSignature` -> tool result -> next turn) with only the HTTP transport replaced.

### Fixed
- Give desktop screen-recording tasks launch, window discovery, and screenshot tools so the recorded application can be opened and verified.

### Documentation
- Establish the Universal Personal AI Operator as the product-wide principle: users define tasks and the Operator composes available local, browser, desktop, remote, and connected-service capabilities.
- Clarify that Digital Organizer restrictions are implementation-specific and do not define global Operator scope.
- Align architecture, security, onboarding, Operator, feature guides, and roadmap with user authority and honest implementation status.

**Earlier 2.0 development work (2026-12-07, not released separately):**

### Added
- Automatically request Desktop Control approval as soon as a task is classified as requiring local desktop access; task execution waits for the user's decision.
- Show an in-app permission dialog and trigger the operating-system portal prompt when required.

### Changed
- Decouple local Desktop Control availability from the legacy ATM plan feature; explicit local user approval and OS permissions remain mandatory.
- Launch Ubuntu builds in a native GTK/WebKitGTK desktop window instead of an external browser, with a browser fallback when the system WebKit runtime is unavailable.

**Initial 2.0 development work (2026-12-07, not released separately):**

### Added
- Introduce the RuntimeForce Universal Personal AI Operator task workspace.
- Add a durable, account-scoped Operator task journal in the existing encrypted SQLCipher database.
- Add an Ubuntu-first Digital Organizer with deterministic file classification, exact SHA-256 duplicate detection, reviewable move plans, explicit approval, and post-move hash verification.
- Add authenticated Operator task, approval, cancellation, history, and capability endpoints.

### Security
- Restrict file organization to an explicitly selected folder inside the user's home directory.
- Reject path traversal, symbolic-link paths, changed source files, path escapes, and destination overwrites.
- Never permanently delete files; approved moves go into Organized/.
- Bind approval to the exact preview plan hash and persist per-file results.

### Changed
- Set local application version to 2.0.0 and add the /operator entry point.
- Preserve the existing IDE, SSH, Git, browser, Desktop Control, model, memory, and BitNet capabilities.

### Documentation
- Add the Operator guide and update the product documentation for the 2.0 boundary.

### Validation
- Focused Operator unit tests cover preview/execute verification, duplicate detection, path restrictions, approval integrity, and interrupted-task handling.
- Ubuntu desktop validation remains a required manual release check.

**Also included (previously listed as unreleased):**

### Fixed
- Buffer candidate model output until a stream completes, discard partial text and incomplete tool calls on failure, and allow AUTO to continue to another eligible provider without mixing answers.
- Preserve Gemini/Vertex tool-call provider metadata, including thought signatures when exposed by LiteLLM, through assistant tool-call history reconstruction.

### Documentation
- Document provider fallback, candidate-output buffering, Gemini/Vertex signature handling, and the remaining end-to-end validation requirements.

## [1.1.29] - 2026-12-05

### Added
- Replace command approval scope dropdown with visible action buttons and add a project-wide, process-session command grant.
- Add Pillow to the local desktop dependencies and keep the Desktop Control enable action available to surface actionable diagnostics.
- Integrate cross-platform local Desktop Control tools into ATM: screenshots, mouse, keyboard, scrolling, application launch, and platform-native MP4 screen recording.
- Add explicit local-session consent controls, existing ATM plan entitlement, and vision-capable model routing for GUI tasks.
- Add a Linux Wayland backend using XDG Desktop Portal RemoteDesktop/ScreenCast and PipeWire, with compositor-mediated permission prompts and non-persistent sessions.
- Retain the existing Windows, macOS, and Linux X11 desktop automation backend; use GStreamer for Wayland capture and recording.
- Add multimodal screenshot handoff to ATM so the selected vision model can inspect the actual desktop.

- Add an independent Local filter to MODEL CONTROL and apply it consistently to model selectors and AUTO routing.

### Fixed
- Use a more conservative full-request token estimate for multilingual prompts and correctly learn provider-reported TPM limits.
- Normalize structured WebSocket errors so generation diagnostics no longer display \`[object Object]\`.
- Keep provider cooldowns recoverable and continue with other eligible providers when available.

## [1.1.28] - 2026-11-27

### Added
- Preflight full LLM requests, including tool schemas, against model input and provider request budgets before generation.
- Compact older conversation history when needed while preserving the active task and tool results.

### Fixed
- Fall back to another eligible model when the current model cannot fit the request; respect model availability and plan filters.
- Restore model cooldown state initialization and prevent AUTO generation from failing before model selection.
- Harden command approval state handling and provider cooldown fallback.
- Improve real Memory Graph activity rendering and reduce background rendering cost.

## [1.1.27] - 2026-11-26

### Changed
- Keep real Memory Graph activity pulses visible longer and smoothly accelerate sphere rotation during activity while slowing it during idle periods.
- Show only real active SQLite memory relationships during graph activity.

## [1.1.26] - 2026-11-23

### Changed
- Use the RuntimeForce server as the single authentication authority for the local IDE.
- Replace local provider sign-in choices with one secure handoff to the central server session.
- Refresh the local sign-in overlay to match the unified RuntimeForce account card.

## [1.1.23] - 2026-11-22

### Fixed
- Show an immediate loading indicator in Providers & BYOK and load independent provider data concurrently; reuse the model catalog briefly to avoid duplicate database/API reads.
- Stop BitNet streams from waiting indefinitely without data; surface a recoverable local-engine timeout instead.

### Changed
- Keep Local Models, Free Providers and Additional BYOK Providers collapsed by default while preserving their requested order.
- Use a folder-tree icon for the Explorer sidebar entry.

## [1.1.22] - 2026-11-20

### Added
- Connect externally managed Microsoft BitNet runtimes through the OpenAI-compatible local-engine interface.
- Add the BitNet setup guide, including Ubuntu installation, systemd autostart and RuntimeForce connection instructions.

### Fixed
- Pass the saved BitNet server URL to ATM Critic validation so the secondary validation request uses the same configured local runtime.

## [1.1.21] - 2026-11-18

### Fixed
- Keep the last working provider model catalog when live discovery returns no usable models.
- Verify provider model selections are persisted before confirming the save; restore the previous selection and show the error when persistence fails.

### Changed
- Refresh Groq, SambaNova and Cerebras model catalogs from live provider discovery without outdated fixed allowlists.
- Require Full Pro BYOK for SambaNova and Cerebras.

### Added
- Add provider setup guides and direct API-key dashboard links for cloud and local model providers.


### Fixed
- Discover the current Groq chat model catalog instead of filtering against an outdated hard-coded model list.
- Remove stale fixed model allowlists for Groq, SambaNova and Cerebras so supported chat models are not silently hidden.
- Classify SambaNova and Cerebras as paid providers throughout API-key entitlement checks, model discovery, preseeded catalog entries, model filters and runtime routing; require Full Pro BYOK.

### Changed
- Arrange provider settings as collapsible Local Models, Free Providers and Additional BYOK Providers sections.
- Display prominent setup-guide and API-key links for every cloud provider; provider guides use absolute runtimeforce.dev URLs from the local IDE.

### Added
- Added setup-guide and provider-dashboard links to cloud provider cards, plus Ollama and LM Studio guides in the local-model section.


## [1.1.20] - 2026-11-16

### Fixed
- Allow the local stable updater to download and install public GitHub releases without requiring an authenticated account or plan entitlement; retain local-origin request validation.


## [1.1.19] - 2026-11-16

### Added
- Encrypt the complete local SQLite database with SQLCipher, serialize first-run migrations across processes, verify encrypted backups, and preserve the source database on failure.
- Migrate legacy workspace references into independent project-owned workspace records while preserving existing paths and SSH settings.
- Add public documentation and automated tests for project workspace isolation and disconnected project creation.

### Changed
- Scope Git status, initialization, diff, commit, log, branches, push and pull to the selected project workspace.
- Keep new projects disconnected from existing workspaces, SSH hosts, GitHub remotes and inherited local context.
- Apply each project's configured GitHub repository to its own workspace origin and use the project's current branch for push and pull.
- Refresh project-scoped Git status on project switches and open Providers & BYOK from the generation error action.

### Fixed
- Reject legacy workspace references owned by another project and remove the global workspace fallback.
- Validate project ownership when creating workspace bindings.
- Convert configured GitHub HTTPS remotes to SSH for SSH workspaces.
- Use the RuntimeForce SaaS GitHub token bridge for repository operations.
- Refresh project workspace and Git panels after project creation.
- Prevent stale Git status from a previous project from appearing in the newly selected project.
## [1.1.18] - 2026-11-15

### Added
- Show dynamic plan upgrade guidance for unavailable chat modes, agent tools, BYOK providers and Git settings.

### Changed
- Rename the user-facing Automated Team Mode label to ATM.
- Remove the deprecated Runtime Graph widget and its assets.
- Refresh the public-facing product feature descriptions.

### Fixed
- Enforce the separate Full Pro BYOK entitlement for additional cloud providers.
- Keep plan-denied Git & GitHub settings consistent with the shared upgrade dialog.


## [1.1.17] - 2026-11-13

### Changed
- Replace purple and magenta Runtime Graph accents with a cohesive neon emerald and lime palette.
- Replace placeholder graph markers with distinct hand-drawn vector icons for each object type.
- Keep real graph relationships highlighted after a run completes until the next run begins.
- Remove the LIVE MEMORY OPERATIONS overlay so the 3D graph has the full widget area.

### Fixed
- Delete session-owned graph nodes, their relationships and embeddings, and invalidate the session context cache when a chat is deleted.

## [1.1.16] - 2026-11-10

### Added
- Add a live 3D Runtime Graph sphere built from real SQLite memory nodes and relationships, workspace topology, providers, models, chat modes, and agent roles.
- Add live host resource monitoring and command-approval safeguards for shell execution.
- Add IDE error reporting and developer inbox feedback with remote resolution notifications.

### Changed
- Keep the graph continuously rotating, accelerate it during assistant generation, and visualize real agent and memory activity throughout the full response lifecycle.
- Preserve the assigned color of every activated graph node while keeping untouched nodes green.
- Improve workspace navigation, editor language detection, and agent execution visibility.

### Fixed
- Improve cancellation and Stop acknowledgement so pending approvals, running commands, and chat WebSocket state are cleaned up reliably.
- Improve memory graph retrieval, persistence, live event delivery, and graph refresh behavior.

## [1.1.15] - 2026-11-07

### Changed
- Remove the bottom border from the centered workspace toolbar.

### Fixed
- Start stable update checks independently of authentication completion so slow or failed sign-in initialization cannot block update detection.


## [1.1.14] - 2026-11-07

### Changed
- Restore the Chat, Editor, and Terminal toolbar between the left and right sidebars.
- Keep the active workspace tab emerald with a compact pill treatment.
- Darken chat message surfaces for more comfortable reading.
- Apply translucent emerald glass styling to confirmation, prompt, and settings dialogs.
- Limit Agent Trace to 160px and scroll its event list internally.

### Fixed
- Remove the extra focus frame around the chat composer.
- Persist database message IDs in the live chat UI so edit and delete actions target the correct records.
- Edit user messages in place, remove the later conversation branch, and regenerate without inserting a duplicate user message.
- Cascade message edits/deletions through SQLite history, session-scoped graph summaries, embeddings, and context cache.
- Restrict message read/edit/delete operations to the authenticated session owner.


## [1.1.13] - 2026-11-07

### Changed
- Align the workspace sidebar toggles with the Explorer and right-sidebar columns in the global header.
- Restyle the selected Chat/Editor/Terminal tab with a soft emerald neon glow and remove the visual divider beneath the active tab.
- Unify Projects and Sessions card borders with the Agent Workflow glass-card treatment.
- Replace near-black dark-theme surfaces with a restrained forest-green palette.

### Fixed
- Disable clipped hover tooltips on sidebar navigation and panel controls.


## [1.1.12] - 2026-11-06

### Fixed
- Preserve the original dark and light base gradients beneath the restored subtle aurora highlights on workflow, trace, tools, and glass cards.


## [1.1.11] - 2026-11-06

### Changed
- Move the complete workspace navigation bar, including both sidebar toggles and Chat/Editor/Terminal tabs, into the global header.
- Restore Agent Trace to its dedicated card in the right sidebar.
- Restore a subtle emerald aurora wash across glass cards while preserving each card's theme surface.


## [1.1.10] - 2026-11-06

### Changed
- Move Agent Trace into the global header and render its five latest events in a compact emerald glass strip capped at 160px.
- Restyle Chat, Editor, and Terminal tabs as rounded translucent emerald controls in both themes.


## [1.1.9] - 2026-11-06

### Changed
- Limit Agent Trace to the five most recent events and align timeline dots slightly left.
- Standardize structural interface card borders with the emerald glass border tokens in dark and light themes.


## [1.1.8] - 2026-11-06

### Fixed
- Keep the icon-led empty Active Tools state visible after session changes and tool cleanup.
- Avoid CSS selector escaping for tool IDs when updating existing activity rows.
- Pause Agent Trace and active-tool animations while the document is hidden.


## [1.1.7] - 2026-11-06

### Changed
- Add color-matched animated timeline dots to Agent Trace entries and refine the vertical event line.
- Replace the empty Active Tools message with a clear icon-led state and show a semantic icon for each active tool.
- Prevent Agent Workflow, Agent Trace, and Active Tools cards from shrinking when Manual or ATM controls expand.


## [1.1.6] - 2026-11-06

### Changed
- Restore AGENT TRACE as a standalone glass card with its heading and LIVE EVENTS label inside the card, separate from AGENT WORKFLOW.
- Apply the translucent emerald glass treatment to the AUTO, ATM, LOCAL, and MANUAL strategy selector in dark and light themes.


## [1.1.5] - 2026-11-06

### Changed
- Restyle MANUAL and ATM model dropdowns with translucent emerald glass surfaces in dark and light themes.
- Move AGENT TRACE and LIVE EVENTS inside the Agent Workflow card.
- Give trace event badges consistent widths and distinct colors for phases, model attempts, tools, completion, errors, and other states.
- Log the start of model reasoning and response streaming once per generation without exposing private reasoning content.
- Replace the empty Active Tools message with a quiet, styled waiting state.


## [1.1.4] - 2026-11-06

### Changed
- Combine Agent Workflow and Model Control into one panel and remove the redundant outer wrapper.
- Hide duplicate role/model metadata and graph tool events already represented by Agent Trace and Active Tools.
- Keep existing workflow, model selection, progress, and live trace hooks intact.


## [1.1.3] - 2026-11-06

### Changed
- Move Free/Pro filters, Manual model selection, ATM role model controls, orchestration status, and progress into Agent Workflow.
- Replace the standalone Orchestrator card with an integrated workflow control surface.
- Restyle Agent Trace and Active Tools with matching emerald glass panels while preserving their live data hooks.


## [1.1.2] - 2026-11-06

### Fixed
- Prevent the Agent Workflow panel from being clipped and overlapped by Agent Trace.
- Give the workflow and trace log separate vertical space while preserving existing element IDs and behavior.

## [1.1.1] - 2026-11-06

### Changed
- Establish the first RuntimeForce neon-glass design foundation with shared visual tokens, a restrained aurora background, and reusable glass surfaces.
- Keep the existing layout, DOM hooks, frontend behavior, and backend unchanged.

## [1.1.0] - 2026-11-06

### Added
- Add a live Agent Workflow graph to the IDE sidebar, showing the real execution lifecycle across Context, Plan, Build, Verify, and Result stages.
- Stream actual chat orchestration events into the graph, including the active agent role, selected model, and running/completed tool calls.
- Add an emerald glass visual layer with translucent panels, backdrop blur, subtle green glow, animated stage indicators, and responsive layout.

### Changed
- Refresh the Agent Trace controller to render execution events safely through DOM text nodes and reset graph state when the active session changes.
- Improve dark-theme surfaces and focus/hover states with the RuntimeForce emerald accent while retaining a readable light-theme graph.

### Accessibility
- Respect the operating system's reduced-motion preference by disabling decorative graph animations.


## [1.0.9] - 2026-11-06

### Fixed
- Replace Git-based automatic updates with public HTTPS release downloads, so updates work on any local branch without a GitHub account, SSH key, or configured Git remote.
- Validate downloaded release archives and preserve local environment files, virtual environments, databases, projects, and runtime data during installation.
- Restore replaced application files if dependency installation fails, then restart the IDE after a successful update.
- Align FastAPI version metadata with the current IDE release.


## [1.0.8] - 2026-11-06

### Fixed
- Isolate chat state by active project. Switching projects now clears the previous project's messages, traces, tools, terminal session, and selected chat before loading the new project's sessions.
- Prevent stale asynchronous session-list and chat-history responses from a previously active project from overwriting the currently selected project's interface.
- Clear the chat view when a project has no sessions or when no project is selected, instead of leaving messages from the previous project visible.
- Refresh the active chat immediately after deleting the selected project and switch the interface to the next available project.
- Keep project deletion scoped to project-owned database records, including project settings, workspace database bindings, chat sessions and related history, while preserving shared workspace resources and other projects' data.
- Keep shared physical workspace folders, local files, and Git repositories untouched when a project is deleted.
- Restrict project graph-memory relationships to the owning project so one project's memory does not leak into another project's context.

### Security
- Preserve project isolation when multiple projects share the same physical workspace: deleting one project's database binding does not remove the shared folder or the remaining projects' workspace access.
- Keep global provider settings, API keys, SSH credentials, account authentication, and external GitHub repositories outside project-deletion cleanup.


## [1.0.6] - 2026-11-05

### Added
- Add a one-click stable IDE updater that checks the local Git checkout, applies only a fast-forward update from GitHub main, installs dependencies, and restarts the running Uvicorn process.

### Fixed
- Translate the remaining manual update-check progress message to English.
- Explain the automatic update action in the release notification while retaining manual commands as a fallback.

## [1.0.5] - 2026-11-05

### Fixed
- Allow public IDE version checks without requiring a live SaaS authentication request.

## [1.0.4] - 2026-11-05

### Fixed
- Use English for the GitHub update-check failure status in Settings.

## [1.0.3] - 2026-11-05

### Fixed
- Fall back to the GitHub Contents API when the raw GitHub changelog endpoint is unreachable.
- Keep the stable IDE version check independent from the SaaS server version.

## [1.0.2] - 2026-11-05

### Fixed
- Remove the duplicate Software Updates heading in Settings.
- Use English consistently for update-check labels, status messages, and actions.

## [1.0.1] - 2026-11-05

### Fixed
- Keep the installed IDE version visible when the remote stable-version lookup is unavailable.
- Show an explicit unavailable state instead of leaving both version fields blank or presenting an unverified latest version.

## [1.0.0] - 2026-11-05

### Added
- Release the local-first RuntimeForce IDE with local and SSH workspaces, AI-assisted coding, project memory, terminal, Git/GitHub workflows, and configurable cloud or local model providers.
- Add server-verified account authentication and dynamic plan entitlements while keeping projects, prompts, local database, and BYOK credentials on the user's computer.
- Add manual stable-release update checks, twice-daily notifications, and four-hour snoozing without interrupting active work or modifying local project data.

### Fixed
- Allow MANUAL mode with `auto` to use automatic model routing while keeping explicitly selected MANUAL models pinned without fallback.
- Restore local data access through normalized verified account email identity and preserve existing local SQLite data.
- Improve chat streaming, model routing, GitHub repository workflows, and local-model timeout handling.

### Removed
- Remove the retired X.com and Reddit social integrations and their Social Drafts interface.

## [0.6.10] - 2026-11-05

### Fixed
- Treat MANUAL mode with the model selector set to `auto` as automatic routing, while keeping an explicitly selected MANUAL model strictly locked with no fallback.
- Add regression tests for MANUAL auto-routing and strict concrete-model selection.

### Changed
- Update checks now read the latest stable version directly from `Georgediego/runtimeforce-app` `main/CHANGELOG.md`.
- Run automatic version checks at most twice per day, defer update reminders for four hours, and wait for an idle UI before displaying a pending update.
- Add Settings → Software Updates with installed/latest versions, status, and a manual check action.
- Keep updates user-initiated: the IDE only displays safe Git commands and never replaces running code or modifies the local database automatically.


## [0.6.9] - 2026-11-04

### Fixed
- Show generation errors only after the stream ends without a final answer; add authenticated one-click diagnostic reports to errors@runtimeforce.dev.
- Start the thinking indicator immediately and render its rotating glow as a closed ring with a crescent highlight.

## [0.6.8] - 2026-11-04

### Fixed
- Increase local Ollama and LM Studio generation timeout to 900 seconds for slow CPU-only hardware. Cloud timeouts unchanged.

## [0.6.7] - 2026-11-04

### Fixed
- Use the verified, normalized account email as the WebSocket local-data identity so chat routing can access saved provider API keys and selected models.
- Increase local Ollama and LM Studio generation timeout from 45 to 300 seconds for slower CPU-only hardware.


## [0.6.6] - 2026-11-04

### Fixed
- Prevent stale MANUAL model selections from overriding AUTO, ATM, and LOCAL routing; keep strict model locking exclusive to MANUAL.
- Preserve ATM as the user-facing mode (internally routed as `coding`) and return strategy-specific routing errors when no eligible model is available.
- Add a chat action to open model/provider selection after a generation error.
- Add regression coverage for AUTO routing with a stale manual model lock and MANUAL selection validation.

## [0.6.5] - 2026-11-04

### Fixed
- Remove the stale social interface import and public export left behind after deleting the X.com/Reddit Social Drafts module; restore IDE startup.

## [0.6.4] - 2026-11-04

### Removed
- Remove X.com and Reddit sign-in, account linking, publishing, media upload, token refresh, and connected-account management from both IDE and SaaS.
- Remove the X-only Social Drafts UI, API, services, and obsolete local OAuth/social-draft storage.
- Keep Google and GitHub authentication and GitHub repository access.

## [0.6.3] - 2026-11-03

### Changed
- Reduce IDE update checks to one check at startup and then once every eight hours; remove extra checks on tab visibility changes and short retry loops.
- Postpone update reminders for eight hours to match the reduced notification frequency.

## [0.6.2] - 2026-11-03

### Added
- Automatically check the stable RuntimeForce IDE release published on GitHub main and notify the user inside the IDE when an update is available.
- Add platform-specific update commands with one-click copying; reminders can be postponed for four hours and are retried after active generation, authentication, or other dialogs finish.
- Keep updates manual so running work is not interrupted and local projects, settings, and SQLite data are never overwritten.
- Add `requirements-dev.txt` for a reproducible test environment and remove a stale test dependency on the retired OAuth repository.


## [0.6.1] - 2026-11-03

### Fixed
- Use the verified, normalized account email as the local SQLite ownership key instead of the SaaS UUID, restoring access to existing local projects, provider settings, sessions, and drafts after account identity synchronization.
- Reject authenticated SaaS responses without a verified email rather than falling back to a UUID and silently creating a second local data identity.
- Add regression tests for email normalization and missing-email rejection.


### Security
- Verify IDE access tokens against the official RuntimeForce SaaS authentication endpoint; do not trust locally decoded JWT claims.
- Pin authentication and entitlement requests to `https://runtimeforce.dev`.
- Require verified account entitlements for WebSocket chat and local social-draft operations.
- Remove retired local OAuth routes, token storage, and embedded OAuth credentials.

### Added
- Add the BUSL-1.1 license with a RuntimeForce-specific limited production-use grant.
- Add GitHub Actions checks for Python compilation and pytest.

### Changed
- Keep social OAuth credentials on the SaaS control plane; retain only local social-draft generation and publishing workflows.
- Document local-first data handling, BYOK network boundaries, and stable-main installation policy.

## [0.6.0] - 2026-11-02
- Git push and pull use the linked GitHub OAuth account through a short-lived authenticated server bridge; no project PAT is required.
- Social Drafts can attach up to four images or one MP4 video before publishing to X.com.
- The IDE starts OAuth account linking using its authenticated RuntimeForce session, so a separate browser login cookie is not required.


### Added
- Added Studio Social Drafts: generate X.com copy from recent Git history and local project memory, review/edit it, and publish through the connected RuntimeForce account.
- Added automatic draft preparation after a successful Git push.
- Added a GitHub repository picker backed by the linked GitHub OAuth account; the IDE no longer requires a project PAT field.

### Fixed
- Social account status and disconnect actions now use the RuntimeForce account service as the single source of truth.
- GitHub and X OAuth initiated from the IDE link to the existing signed-in account instead of creating a separate local connection.
- Reddit remains disabled in the IDE until application approval.

### Changed
- Cloud social OAuth tokens remain on the account service; the IDE receives only the RuntimeForce session token and safe account metadata.


## [0.5.2] - 2026-11-02

### Fixed
- BYOK key management no longer depends on a successful cloud entitlement check; authenticated users can manage their locally stored provider keys.
- Local editor, terminal, and Ollama/LM Studio discovery remain available without plan-feature verification.
- Cloud model requests now fail clearly when the required BYOK API key is missing instead of silently relying on an implicit provider key.
- Low-spec and CPU-only hardware notices are informational and never block local model selection.
- Terminal prompt displays the current OS username and hostname.
- Unified translucent styling for IDE modals, toasts, and tooltips.

### Changed
- IDE version metadata is aligned to 0.5.2.

## [0.5.1] - 2026-11-02

### Fixed
- Removed obsolete automated tests for the retired credit balance service and Managed AI proxy/routing paths.
- Documented `python -m pytest -q` as the standard test command so the repository root is reliably added to Python's import path.

## [0.5.0] - 2026-11-02

### Removed
- Removed the Managed AI server-proxy route and all server-managed model candidates from local orchestration.
- Removed the local AI credit balance service and UI integration.

### Added
- Added server-verified dynamic entitlement loading with plan-configured offline grace.
- Project creation limits now come from the current plan's server-managed limits instead of hard-coded plan names.

### Changed
- Local BYOK keys and model routing remain on the user's computer; provider API calls go directly to the configured provider or local runtime.
- BYOK key storage no longer depends on a fixed Studio/Expert plan tier.

## [0.4.5] - 2026-11-02

### Fixed
- OpenAI model discovery now excludes transcription, audio, realtime, embedding, image-generation, and other non-chat model IDs from chat routing.
- Deprecated OpenAI `o3-mini` model IDs are no longer offered for new chat requests.
- Provider autoselection now matches complete model IDs, preventing `gpt-4o` from accidentally selecting `gpt-4o-transcribe-diarize`.
- AI thinking orbit uses a fixed square box centered on the avatar, keeping its circular path perfectly round.

### Notes
- OpenAI API requests still require an active API billing balance. A valid API key alone does not provide credits.

## [0.4.4] - 2026-11-02

### Fixed
- Wait for local SaaS authentication/session synchronization to finish before requesting projects, preventing the startup race that caused `401 Authentication required` during project loading.

### Notes
- Existing SQLite files and records are not modified by this fix. Legacy identity migration remains a separate, non-destructive step.

## [0.4.3] - 2026-10-31

### Fixed
- Managed AI upstream authentication failures no longer mark the local `runtimeforce-managed` proxy as permanently unauthorized. The cooldown applies only to the failing route, so the local app does not confuse a server-side provider-key error with its own account authentication.
- Managed AI failure summaries now include the safe upstream provider name and failure category, making it clear which Admin-configured provider needs attention without exposing credentials.
- FastAPI version metadata now matches the `0.4.3` app release.

### Notes
- If all Admin-selected providers return `AuthenticationError`, check and replace the affected API key in the server Admin provider settings. The local app does not receive or store those keys.
- Automated coverage verifies upstream provider diagnostics and that Managed AI authentication errors do not permanently disable the proxy route.
- Documented server-side fallback for recoverable pre-output failures, including the rule to skip same-provider models on provider-wide quota or authentication errors.

## [0.4.2] - 2026-10-31

### Fixed
- Manual and ATM model menus stay open while the page or menu is scrolled, reposition within the viewport, and close after model selection or an outside click.
- Manual and ATM model choices use the same delegated selection handler, so portaled options update the selected model consistently.
- Managed AI errors now preserve safe upstream failure types from the server stream, making provider authentication, rate-limit, and empty-response failures distinguishable in the local trace.

### Notes
- Verified the local Manual and ATM menus with scroll and selection interactions. A live Studio request reached the server-managed OpenAI route and exposed that provider failure types were being dropped by the local client; this release preserves those safe diagnostics.

## [0.4.1] - 2026-10-30

### Fixed
- Managed AI routing now uses an authenticated session token as the signal to try the server. The server validates the real subscription, so a stale local plan claim no longer blocks a Studio account from reaching its configured server models.
- Replaced the misleading local Groq/Gemini setup instruction with errors that reflect both local and Managed AI routing.

### Notes
- This patch release fixes the entitlement handoff between the local app and server. Free accounts remain denied by the server and can still use local provider routes.

## [0.4.0] - 2026-10-30

### Added
- Server-backed Managed AI model catalog in the MANUAL and ATM selectors. Models shown here come from active provider keys and model IDs selected by the server administrator.
- Managed AI streaming client for the server's authenticated `/api/v1/chat/stream` endpoint, including tool calls, server model-attempt status, and fallback events.

### Changed
- Paid Pro, Studio, Expert, and Enterprise sessions prefer the server-managed model catalog in AUTO, CODING, and ATM modes; AUTO makes a coarse code/analytics classification from the latest user prompt, and the local-only mode continues to use local runtimes.
- Explicit Managed AI model selections stay pinned to the server catalog. Explicit local Manual selections keep their local route first, with Managed AI as fallback.
- WebSocket authentication now sends the bearer token in the first WebSocket message instead of the URL query string, keeping it out of URL access logs.
- Chat status shows operational phases and attempted models while keeping provider-supplied hidden reasoning out of the UI.
- Custom model dropdowns are portaled to the document viewport so the right sidebar's scroll container no longer clips them.

### Removed
- The obsolete Consilium strategy guard and its retired-mode test.

### Security
- Managed AI plan authorization and selected-model enforcement are performed by the server on every catalog and streaming request. The local app's JWT claim decoder still does not verify signatures and is not an entitlement authority.

### Notes
- Requires runtimeforce-server `>= 2.10.0` for the Managed AI catalog and streaming routes.
- Automated tests cover proxy payloads, plan rejection, selected-model enforcement, Studio routing, and provider fallback behavior. Live provider credentials and deployment behavior require manual verification.

## [0.3.1] - 2026-10-30

### Changed
- Updated the contacts page to identify Creem as the Merchant of Record for billing questions.
- Aligned FastAPI version metadata with the changelog-driven app version, so API metadata and the UI report the same release.

### Documentation
- Rewrote the README, project context, and roadmap to describe the current app/server boundary and verified implementation details.
- Added focused development guidance and removed an obsolete rules document that contradicted the checked-in implementation.

### Notes
- This patch release changes app metadata, contacts wording, and documentation. It does not change the local app API contract.
- The existing server compatibility baseline remains `>= 2.8.0`.

## [0.3.0] - 2026-10-26

### Added
- Manual model selection dropdowns for ATM and MANUAL.
- GitHub repositories and branches listing API.
- Secure git token passing via process environment.
- Light theme sync with the server.
- Version from CHANGELOG.

### Changed
- Ticket generation uses crypto.getRandomValues.
- Selected models are enforced on the server.

### Fixed
- Shared SQLite connection no longer closed by the OAuth repository.
- ATM architect context call.

### Removed
- Consilium mode.
- Ghost agent services.
- Support bot.
- JS shims.
- Billing & Credits tab.

### Notes
- Requires server >= 2.8.0.

## [0.2.0] - 2026-10-14
- Initial release.
