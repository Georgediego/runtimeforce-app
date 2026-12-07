# RuntimeForce App — Project Context 2.0

RuntimeForce is a local-first Universal Personal AI Operator. This repository owns local execution, task state, files, browser/desktop permissions, model configuration, memory, and encrypted storage.

## 2.0.0 shipped slice
The Ubuntu-first Digital Organizer is available at `/operator`. It previews direct-child file moves, classifies common extensions, identifies exact duplicates by SHA-256, binds approval to the plan hash, moves files into `Organized/`, verifies destination hashes, and stores task/step results in SQLCipher. It never permanently deletes files.

## Repository boundaries
- This repository is the local runtime and UI.
- runtimeforce-server is the hosted identity, OAuth, billing, subscription, and entitlement control plane.
- AI requests go directly from the local app to a user-selected provider or local runtime; no Managed AI Proxy is part of the current architecture.

## Preserve
Keep the existing IDE/editor, projects, workspaces, SSH, Git, browser service, Desktop Control, LLM providers, BitNet integration, memory, and encrypted database. Use additive schema changes. Do not delete user data or rewrite the stack.

## Safety limits
The organizer accepts only an existing directory inside the current user's home directory. It rejects the home directory itself, filesystem root, parent traversal, and symlink path components. It skips hidden files, directories, and symlinks. It does not overwrite destinations or delete originals. Interrupted execution is marked `needs_attention` and is not replayed automatically.

## Verification
Run focused Operator tests with `python -m pytest -q tests/test_operator_service.py`. On Ubuntu, manually test the authenticated UI against a disposable sample directory. Do not claim Windows/macOS Operator validation from Ubuntu tests.


## 2.0.1 Desktop permission and Ubuntu shell

- Tasks classified as requiring Desktop Control now pause before model execution and publish a per-user pending approval request; a tool-level guard protects alternate execution paths.
- The local UI automatically displays an allow/deny dialog. Approval starts the desktop backend; Ubuntu Wayland may show a second native XDG Desktop Portal dialog. Denial and 180-second timeout reject the action.
- Local Desktop Control no longer depends on the legacy ATM plan entitlement. Explicit session consent and OS-level permissions remain required.
- Ubuntu package launcher opens the app in a native GTK/WebKitGTK window, with a default-browser fallback if the system WebKit runtime cannot be loaded.
