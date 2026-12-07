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

## Current implemented workflow: Digital Organizer
The Ubuntu-first Digital Organizer is one concrete workflow, not the scope of the Operator. Open `/operator`, select an existing directory inside the user's home directory, preview proposed moves, and approve the exact plan hash.

This implementation scans direct child files only; skips hidden files, subfolders, symlinks, and existing `Organized/` content; classifies common file types; detects exact duplicates by SHA-256; moves files into `Organized/`; verifies destination hashes; and stores task/step results in encrypted local SQLCipher storage. It does not permanently delete files.

These limits apply only to this Organizer implementation. They do not restrict other Operator tasks from using other directories, applications, websites, or tools when the relevant capability and permissions are available.

## Existing capability families
RuntimeForce contains editor/projects, terminal, workspaces, SSH/SFTP, Git/GitHub, browser automation, Desktop Control, cloud and local LLM providers, Microsoft BitNet, memory, and encrypted storage. Check current source to determine which capabilities are callable by the general Operator; an existing UI feature is not automatically an integrated Operator tool.

## Desktop permissions
Desktop interaction may require explicit local-session permission. On Wayland, the desktop environment may also request XDG Desktop Portal permission. These mechanisms protect the user's computer; they do not limit the kinds of tasks users may request.

## Organizer API
- `GET /api/v1/operator/tasks`
- `POST /api/v1/operator/tasks/organize`
- `GET /api/v1/operator/tasks/{task_id}`
- `POST /api/v1/operator/tasks/{task_id}/approve`
- `POST /api/v1/operator/tasks/{task_id}/cancel`
- `GET /api/v1/operator/capabilities`

These Organizer endpoints are not the complete future API contract for universal task execution.
