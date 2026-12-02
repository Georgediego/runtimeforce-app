# RuntimeForce Architecture

## Components

RuntimeForce has two separate applications and Git repositories.

### Local IDE — runtimeforce-app

The local IDE is a FastAPI application with a browser-based interface. It owns local project state and coordinates:

- Local filesystem workspaces
- Project-specific SSH workspaces
- Editor and terminal operations
- Git operations in the selected project workspace
- Project context and local memory
- Local model runtimes and direct BYOK provider requests
- Agent workflows, including Auto, Manual, Local and ATM

The local IDE stores application state in a local SQLCipher-encrypted SQLite database. The database key is derived from a per-user MASTER_KEY stored under `$XDG_CONFIG_HOME/runtimeforce/.env` (normally `~/.config/runtimeforce/.env`); supported credential fields retain additional AES-256-GCM encryption. Legacy keys from the previous app-root or `~/.runtimeforce/.env` locations are migrated without changing the key. Existing plaintext databases are integrity-checked, exported, verified, and atomically replaced on first startup after the SQLCipher upgrade. An encrypted pre-migration backup is retained.

### Hosted control plane — runtimeforce-server

The hosted service provides:

- Account registration and authentication
- Google and GitHub account OAuth flows
- Subscription checkout and billing
- Plan definitions, feature entitlements and usage limits
- Website, account pages and administration

The hosted service is not the user's project filesystem and does not execute commands on the user's VPS.

## Data flow

```text
Local IDE
  ├── Local project files and SQLite
  ├── Local shell and terminal
  ├── Project-specific SSH workspace
  ├── Local model runtime (Ollama / LM Studio)
  ├── Direct BYOK requests ───────────────> Selected AI provider
  └── HTTPS account / entitlement calls ──> RuntimeForce SaaS
```

For cloud inference, prompts and the context selected for a request leave the local machine and are sent directly to the configured provider. Local model inference stays on the configured local runtime.

## ATM Desktop Control

Desktop Control is part of the local ATM tool registry and dispatcher. It operates the local interactive desktop session, independently of the selected project workspace; it never sends mouse or keyboard actions to an SSH workspace or VPS.

- The user must explicitly enable Desktop Control in Settings. The session is disarmed by default and loses its armed state when the local IDE process restarts.
- ATM uses screenshots as multimodal tool results and must be routed to a model whose registry metadata includes the `vision` capability. Text-only models do not receive desktop tools.
- Supported actions include screenshots, mouse movement/clicks, keyboard input, scrolling, application launch, window enumeration where supported, and MP4 recording (GStreamer on Wayland; FFmpeg on the other desktop backends).
- Linux X11 uses PyAutoGUI/MSS. Linux Wayland uses the XDG Desktop Portal RemoteDesktop + ScreenCast interfaces and a PipeWire stream; the compositor displays its own permission dialog and the user selects the screen and grants pointer/keyboard access. Portal permissions are non-persistent and the session closes on disarm or app restart. No compositor or desktop security restrictions are bypassed.
- On Wayland, screenshots and MP4 recording use GStreamer with the portal-provided PipeWire file descriptor. Window enumeration is intentionally unavailable on Wayland. Text entry uses the session clipboard and requires `wl-clipboard`.
- Ubuntu Wayland packages: `sudo apt install xdg-desktop-portal xdg-desktop-portal-gnome pipewire gstreamer1.0-tools gstreamer1.0-pipewire gstreamer1.0-plugins-good gstreamer1.0-plugins-ugly wl-clipboard`. Python portal communication uses the pinned `dbus-next` dependency. The local IDE process must run as the signed-in desktop user so it can access that user's session D-Bus and Wayland socket.
- macOS requires Accessibility and Screen Recording permissions. Windows must run inside the signed-in interactive user session and cannot control the secure UAC desktop. X11, Windows and macOS retain the PyAutoGUI/MSS backend; those platforms require FFmpeg for MP4 recording. GUI actions execute in the same interactive user session as the local IDE process.
- The existing Admin-managed `atm` plan entitlement gates the tools and the local enable action.

## Project boundaries

A project is the boundary for its workspace and Git configuration.

- Workspace records are associated with a project ID and local user ID.
- Project-specific workspace resolution does not fall back to another project's active workspace.
- Git API requests carry a project ID and resolve the driver for that project.
- Repository remotes, branch preferences and versioning settings are stored on the project record.
- A new project is created disconnected. Workspace, SSH and GitHub configuration is added afterward.

### Existing project migration

Legacy shared workspace references are migrated into separate project-owned database records while preserving their configured path and SSH target. The migration does not copy files or remote directories. Projects that previously referenced the same physical path continue to share that path until the owner changes one project's workspace location.
## Authentication and entitlements

The hosted service is authoritative for account identity, plan status, feature flags and limits. Protected operations verify the account and entitlements against the hosted service. Locally decoded token claims are not an independent source of subscription authority.

## Protocols

The local chat UI communicates with the local app using WebSockets. App-to-server authentication and entitlement requests use HTTPS. Direct cloud model requests use the selected provider's API protocol.
