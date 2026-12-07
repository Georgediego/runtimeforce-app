# Getting Started — RuntimeForce 2.0

RuntimeForce 2.0 introduces the local-first Operator experience while preserving the existing development workspace. The first executable outcome workflow is Digital Organizer on Ubuntu.

## Run the first task
1. Start the local app and sign in.
2. Open **Operator** from the left sidebar or navigate to `/operator`.
3. Select a disposable test folder inside your home directory.
4. Click **Preview organization** and inspect every source, destination, duplicate label, and file size.
5. Click **Approve and organize** only after reviewing the full plan.
6. Confirm the result summary and SHA-256 verification count.
7. Inspect `Organized/`. Move files back manually if you want to reverse the test.

The organizer scans direct child files only. It skips hidden files, subfolders, and symbolic links. It never permanently deletes files.

## Ubuntu desktop notes
The file organizer does not require screenshot or keyboard permissions. Existing Desktop Control is a separate capability. On Wayland, the compositor must grant XDG Desktop Portal access; RuntimeForce does not bypass that consent.

## Models and privacy
The Digital Organizer uses deterministic local metadata and hashing; it does not send file contents to a cloud model. For other existing AI features, prompts and selected context go directly to the configured provider or local runtime.

See [Operator](OPERATOR.md), [Architecture](ARCHITECTURE.md), and [Security](SECURITY.md).


## Ubuntu Operator desktop window

The Ubuntu package opens the Operator workspace in a native GTK/WebKitGTK window. Install through the DEB package so the GTK/WebKit runtime dependencies are installed automatically. Start RuntimeForce from the desktop application menu; do not run the launcher with sudo.

When a task needs Desktop Control, RuntimeForce displays an in-app allow/deny dialog automatically. On Wayland, approving the in-app request is followed by the compositor's system permission prompt. Denying either request prevents the pending desktop action.
