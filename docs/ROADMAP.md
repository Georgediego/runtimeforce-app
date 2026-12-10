# RuntimeForce Roadmap

## Product direction
Build a dependable Universal Personal AI Operator that can complete tasks a person can perform with a computer. Users define outcomes; the agent plans, composes tools, acts across local and online environments, recovers from failures, and verifies results.

The product must not be narrowed to an IDE, Digital Organizer, browser assistant, or fixed list of task templates. The roadmap expands reliable execution capability and integration; it does not decide which tasks users are allowed to request.

## Current foundation
- Local-first FastAPI runtime and encrypted task/state storage.
- Agent orchestration and LiteLLM provider integration.
- Implemented as agent tools: workspace files, terminal, Desktop Control (with Wayland portal consent).
- Partially integrated: Git (no push/GitHub API tools), browser (isolated Chromium, no profile/downloads), SSH/SFTP (only the selected SSH workspace), memory (automatic retrieval with a relevance gate, plus `memory_search`/`memory_expand` tools offered with workspace tools; scoped to the current chat; no UI or tool to edit or delete individual entries).
- Confirmation gates for out-of-workspace file access, git commits, security-sensitive writes, and external website interactions; tool output is treated as untrusted data.
- Not exposed: Ubuntu-first Digital Organizer service (its UI/API were retired; not an agent tool).
- Planned: generic connected-service/API adapters.

See the capability table in `docs/OPERATOR.md` for details.

## Strategic engineering priorities
1. **Unified tool execution:** make existing capabilities discoverable and callable through a consistent Operator tool contract.
2. **Cross-environment tasks:** support coherent workflows spanning local files, desktop apps, terminal, browser, websites, APIs, and remote systems.
3. **Reliable observation and control:** capture state, inspect results, detect unexpected outcomes, recover, and verify postconditions.
4. **General browser execution:** robust interaction across user-requested sites, including authentication, untrusted-page handling, downloads/uploads, and verification.
5. **Desktop interaction:** semantic perception and reliable keyboard/mouse/window operations through platform-native permission mechanisms.
6. **Tool and workflow memory:** inspectable, editable, disableable, and deletable memory under user control.
7. **Remote execution:** safe access to authorized remote machines and services, accurately distinguishing SSH/SFTP from remote GUI.
8. **Cross-platform adapters:** establish and validate equivalent capability adapters for supported operating systems.

## Reliability requirements
- Multi-step task state and resumability.
- Per-step observability, useful error recovery, and clear task status.
- Verification evidence rather than unsupported success claims.
- Scoped permissions and confirmation for consequential actions.
- Provider fallback without mixed partial answers; preserve provider-specific tool-call metadata.

## Status discipline
Label every roadmap item as implemented, partially integrated, or planned based on source and tests. Never turn an implementation gap into a permanent product restriction or claim planned capabilities are shipped.
