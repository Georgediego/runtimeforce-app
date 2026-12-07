# RuntimeForce Operator 2.0 — Ubuntu MVP

## Digital Organizer

Open `/operator` in the local app. Select an existing directory inside your home directory (for example `~/Downloads`), preview the plan, inspect every source/destination, and approve the exact plan hash.

The first workflow scans direct child files only. It skips hidden files, subfolders, symlinks, and existing `Organized/` content. It classifies common document, image, audio, video, archive, code, and other files. Exact duplicates are detected by SHA-256.

Approval revalidates the root, source hash, destination path, symlink status, and destination collision state before each move. Files are moved into `Organized/`, then SHA-256 is verified. No permanent deletion is implemented. The task and each step are stored in the existing encrypted local SQLCipher database.

## API

- `GET /api/v1/operator/tasks`
- `POST /api/v1/operator/tasks/organize` with `{"folder_path":"~/Downloads"}`
- `GET /api/v1/operator/tasks/{task_id}`
- `POST /api/v1/operator/tasks/{task_id}/approve` with the returned `plan_hash`
- `POST /api/v1/operator/tasks/{task_id}/cancel`
- `GET /api/v1/operator/capabilities`

All endpoints require the verified RuntimeForce account session.

## Limits

Ubuntu-first file workflow only. Direct-child files only. No semantic AI classification, recursive organization, permanent deletion, arbitrary shell execution, remote GUI, or claim of Windows/macOS Operator validation. Interrupted tasks are marked `needs_attention` and are never replayed automatically.
