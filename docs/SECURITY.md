# Security & Data Handling — RuntimeForce 2.0

This document describes current behavior, not a promise that every planned Operator capability is already implemented.

## Data boundary
The SaaS server does not receive local project files, task journals, prompts, local memory, SSH private keys, local model configuration, or BYOK provider keys during normal local execution. Cloud model prompts/context are sent directly to the selected provider; provider policies apply.

## Local encryption
- SQLCipher 4 encrypts the local SQLite database.
- Supported credential values retain an additional AES-256-GCM layer.
- The database key is derived from the local MASTER_KEY using HKDF-SHA256.
- SQLCipher is mandatory; the app fails closed if the driver is unavailable.
- Keep a secure backup of the master key. Losing it makes the encrypted database unrecoverable.

## Operator file-operation policy
- User explicitly selects a root folder; it must be a directory inside the user's home directory.
- The home directory itself, filesystem root, parent traversal, and symbolic-link path components are rejected.
- Only direct child regular files are scanned. Hidden files, directories, and symlinks are skipped.
- The preview records source, destination, size, category, and SHA-256. Approval is bound to the exact preview plan hash.
- Before each move, the runtime rechecks the source hash, resolved destination boundary, symlink status, and overwrite condition.
- Files move into `Organized/`; no permanent deletion is implemented.
- Destination hashes are verified and step outcomes are persisted.
- Interrupted execution is marked `needs_attention`; actions are never replayed automatically.

The current organizer is not a complete sandbox against a hostile local process racing filesystem path changes. Avoid concurrent external mutation of the selected folder while a task runs.

## Desktop and cloud permissions
Wayland permissions are granted by the compositor through XDG Desktop Portal. RuntimeForce must not bypass OS consent. Cloud inference necessarily transfers the request content to the selected provider.


## Just-in-time Desktop Control consent

- A task classified as requiring desktop access creates a pending approval request before model execution and waits for the user's decision (maximum wait: 180 seconds). A tool-level guard provides the same protection for other execution paths.
- The local UI polls the authenticated permission endpoint and displays an allow/deny dialog automatically.
- Allowing the request arms Desktop Control for the current local session; Wayland still requires compositor-controlled XDG Desktop Portal permission.
- Denying the request fails the pending tool call. No setting or stored preference silently grants desktop access.
- Desktop Control is a local capability protected by explicit user consent and OS permissions, not the legacy ATM subscription flag.
