# RuntimeForce Roadmap — 2.0

## Product direction
RuntimeForce is a Universal Personal AI Operator: it accepts an outcome, prepares an inspectable plan, checks policy, executes approved actions, verifies postconditions, and reports evidence. The first 2.0 vertical slice is the Ubuntu-first Digital Organizer.

## Implemented in 2.0.0
- Dedicated Operator task workspace.
- Authenticated task preview, listing, inspection, approval, and cancellation APIs.
- Durable task and per-file step journal in the existing encrypted database.
- Deterministic file classification and exact duplicate detection by SHA-256.
- Approval bound to the preview hash.
- Reversible moves into `Organized/` with source revalidation and destination hash verification.
- Home-directory path restrictions and symlink rejection.

## Next priorities
1. Add explicit startup reconciliation and a user-visible recovery report for interrupted operations.
2. Add Local-only / Hybrid / Cloud-allowed policy at the inference boundary.
3. Add cross-platform capability contracts and honest Windows/macOS adapter status.
4. Integrate browser tasks with approved URL scope, untrusted-page handling, and artifact verification.
5. Add desktop semantic perception and action adapters with per-action approvals.
6. Add inspectable, editable, disableable, and deletable workflow memory.
7. Add remote-node pairing; SSH must not be presented as remote GUI control.

## Not shipped
General autonomous control of arbitrary desktop apps, recursive file organization, voice-first operation, mobile apps, autonomous purchases/money movement, remote GUI through SSH alone, and production validation on Windows/macOS are not part of 2.0.0.
