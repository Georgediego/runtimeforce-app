# RuntimeForce — Universal Personal AI Operator 2.0.1

RuntimeForce is a local-first personal AI Operator. Give it an outcome, review its plan, approve consequential actions, and inspect verified results. Version 2.0 starts with an Ubuntu-first Digital Organizer while preserving the existing development environment.

## Runtime boundary
- runtimeforce-app runs locally and owns Operator tasks, files, browser sessions, desktop permissions, local memory, provider settings, and encrypted local storage.
- runtimeforce-server is the hosted control plane for account identity, OAuth, subscriptions, billing, and entitlements.
- AI inference runs directly from the local app to the user's selected provider or a local model runtime. The SaaS server is not a Managed AI Proxy and does not store BYOK provider keys.

## Digital Organizer
Open `/operator` in the local app. Select a folder inside your home directory, preview every proposed move, and approve the exact plan. Files are moved into `Organized/`, never permanently deleted, and each destination is verified with SHA-256. The first release scans direct child files only and skips hidden files, subfolders, and symlinks.

On Ubuntu, the DEB launcher opens the Operator in a native GTK/WebKitGTK window. When a task needs local Desktop Control, the action pauses and an allow/deny dialog appears automatically; Wayland then requests the compositor's own permission.

## LLM orchestration and provider fallback

The local app routes AUTO/CODING/ATM model attempts through the agent coordinator and LiteLLM orchestrator. Provider/model failures are handled at candidate level:

- Provider quota and rate-limit failures skip the remaining candidates for that provider and continue with the next eligible provider.
- Gemini/Vertex tool calls must retain opaque provider metadata (including thought_signature) from the streamed assistant tool call into the replayed assistant history.
- Candidate text is buffered until that model attempt completes. If the attempt fails, its partial text and incomplete tool calls are discarded before another candidate is tried. This prevents mixed user-visible answers while allowing safe fallback after mid-stream failures.
- Context-limit partial output may be retained internally as a handoff checkpoint; it is not shown as a completed answer from the failed candidate.

These are implementation contracts, not a claim that every provider/model combination has passed end-to-end validation. Run the focused regression tests and verify a real tool round-trip with Gemini/Vertex before treating the integration as fully validated.
## Existing capabilities retained
The 2.0 transition preserves the editor, terminal, project isolation, SSH/SFTP, Git/GitHub, browser automation, Desktop Control, model routing, local models, and Microsoft BitNet integration. Their presence does not imply they are all orchestrated as general Operator actions.

## Documentation
- [Operator guide](docs/OPERATOR.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Getting started](docs/GETTING_STARTED.md)
- [Security](docs/SECURITY.md)
- [BitNet](docs/BITNET.md)
- [Workspace and SSH](docs/WORKSPACES_AND_SSH.md)
- [Git and GitHub](docs/GIT_AND_GITHUB.md)
- [Roadmap](docs/ROADMAP.md)

## License
Business Source License 1.1 (BUSL-1.1). See LICENSE.
