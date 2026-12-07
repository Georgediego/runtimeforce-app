# RuntimeForce 2.0 Architecture

RuntimeForce is evolving into a local-first Universal Personal AI Operator. The current executable Operator vertical slice is the Ubuntu-first Digital Organizer described in [OPERATOR.md](OPERATOR.md). Do not describe planned adapters as shipped capabilities.

## Local runtime — runtimeforce-app
The local FastAPI application owns Operator tasks and local project state:
- Task preview, exact-plan approval, execution journal, and verification
- Local files, browser sessions, desktop permissions, and model settings
- Existing editor, terminal, project, SSH/SFTP, Git/GitHub, and memory workflows
- Local models and direct BYOK provider requests

Application state remains in the existing SQLCipher-encrypted SQLite database. Operator task and step tables are additive.

## Hosted control plane — runtimeforce-server
The hosted service provides account registration/authentication, Google and GitHub OAuth, subscription plans, Creem billing, entitlements, website, support, and administration. It does not execute Operator tasks or host a Managed AI Proxy.

## Data flow
```
Local RuntimeForce
  ├── local files and encrypted task journal
  ├── local desktop and browser adapters
  ├── local model runtime
  ├── direct BYOK requests ─────────> selected AI provider
  └── HTTPS account/entitlement ────> RuntimeForce SaaS
```

Cloud inference sends the selected prompt/context directly from the local app to the configured provider. Local inference remains on the configured local runtime.

## Digital Organizer
The 2.0 organizer scans direct child files inside a user-selected directory under the home directory. It classifies by extension, detects exact duplicates by SHA-256, stores a preview and plan hash, and requires explicit approval. It moves files into `Organized/`, verifies hashes, and records each step in SQLCipher. It does not delete files.

## Retained Desktop Control
Desktop Control remains a separate permission-gated local interactive-session capability. Linux X11 uses PyAutoGUI/MSS; Wayland uses XDG Desktop Portal and PipeWire. It is not remote GUI control and is not yet a general-purpose Operator action adapter. Windows/macOS Operator validation is not claimed.

## Project boundaries
Projects continue to own workspace and Git settings. Workspace and SSH flows do not silently fall back to another project's configuration. The 2.0 Operator file workflow is independent of project workspace selection.
