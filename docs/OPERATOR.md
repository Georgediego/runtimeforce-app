# RuntimeForce Universal Personal AI Operator

## Purpose
The Operator is RuntimeForce's central experience. The user describes an outcome; the agent determines which available capabilities are needed and composes them into a complete workflow. A task may span local files, desktop applications, terminal, browser, websites, APIs, development tools, SSH/SFTP, Git/GitHub, and connected services.

RuntimeForce must not impose arbitrary product-level restrictions based on task category, selected IDE project, local workspace, website, or predefined workflow templates. Actual tool availability, authentication, OS permissions, provider support, and required confirmations are execution constraints—not product boundaries.

## Execution lifecycle
1. Understand the requested outcome and constraints.
2. Inspect the environment and available tools.
3. Plan steps and dependencies.
4. Request only missing information or specific required permissions/confirmations.
5. Execute by composing tools across local and online environments.
6. Observe results, recover from failures, and adapt.
7. Verify the outcome and report evidence.

## Capability status for the general agent loop
Status is based on source and tests as of 2026-12-07. "Implemented" means the agent loop can call it as a tool; a UI feature alone does not count.

| Capability | Status | What the agent loop can do today | Gaps |
| --- | --- | --- | --- |
| Workspace files | Implemented | `read_workspace_file`, `write_workspace_file`, `apply_code_patch`, `scan_workspace`, `search_grep` in the selected workspace; paths outside it after user approval of the exact operation | — |
| Terminal | Implemented | `execute_command` through the command approval dialog | — |
| Git | Partially integrated | `git_status`, `git_diff`, `git_log`, `git_commit` (commit requires approval) | No push, branch, merge, or GitHub API tools; these run only via `execute_command` with approval |
| Browser | Partially integrated | Isolated headless Chromium: launch, navigate, inspect, screenshot, click, fill, type, press, scroll; external-site clicks/presses require approval | No user browser profile or saved logins, no downloads/uploads, no multi-tab handling |
| Desktop Control | Implemented | Screenshot, windows, launch, mouse, keyboard, scroll, screen recording with local consent (X11 / Wayland portal) | — |
| SSH/SFTP | Partially integrated | When the selected workspace is an SSH workspace, the file and terminal tools run on that host (SFTP for files) | No tool to choose another host or transfer files between local and remote in one task |
| Memory | Partially integrated | Relevant chat and tool memory of the current chat is retrieved into context automatically (skipped for trivial prompts); `memory_search` and `memory_expand` tools are offered with workspace tools; tool results are stored and the graph is compacted | No tool or UI to edit or delete individual memory entries; no memory across chats |
| Digital Organizer | Not exposed | `OperatorService` (preview, plan-hash approval, verified moves) exists with tests | Its HTTP API and UI were retired on 2026-12-07 and it is not an agent tool |
| Offline use | Implemented (needs the matching server release) | When runtimeforce.dev is unreachable, the app keeps working with the last server-signed entitlements for the plan's offline grace period (no longer than the paid period) | Requires one successful online check first; the grace period is set per plan; nothing unsigned is trusted offline |
| Connected services / APIs | Planned | — | No generic authenticated API or service adapter |

## Digital Organizer (service only)
The Ubuntu-first Digital Organizer is one concrete workflow, not the scope of the Operator. Its service scans direct child files of a user-selected directory inside the home directory; skips hidden files, subfolders, symlinks, and existing `Organized/` content; classifies common file types; detects exact duplicates by SHA-256; requires approval of the exact plan hash; moves files into `Organized/`; verifies destination hashes; and stores task/step results in encrypted local SQLCipher storage. It does not permanently delete files.

These limits apply only to this Organizer implementation. They do not restrict other Operator tasks from using other directories, applications, websites, or tools when the relevant capability and permissions are available.

The former `/operator` page and `/api/v1/operator/*` endpoints were removed (commit `e9c0c9a1`). Until the Organizer is exposed again, as a UI or as an agent tool, it is not a user-reachable feature.

## Desktop permissions
Desktop interaction may require explicit local-session permission. On Wayland, the desktop environment may also request XDG Desktop Portal permission. These mechanisms protect the user's computer; they do not limit the kinds of tasks users may request.
