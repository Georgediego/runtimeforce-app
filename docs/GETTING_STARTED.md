# Getting Started — RuntimeForce

RuntimeForce is a Universal Personal AI Operator. Delegate tasks involving your local computer, installed applications, terminal, browser, websites, development tools, remote systems, or authorized services. Describe the outcome; the Operator should determine a practical way to achieve it using available capabilities.

## Start with a task
1. Start RuntimeForce and sign in.
2. Open a chat.
3. Describe the desired outcome and important constraints in natural language.
4. Follow the progress trace (ATM mode adds an Architect planning step before execution).
5. Grant specific permissions or confirm consequential actions when requested.
6. Let the Operator execute the workflow.
7. Review the result and verification evidence.

Do not assume every task must use the selected IDE project or a predefined workflow.

## Existing development capabilities
RuntimeForce retains the editor, projects, terminal, workspaces, SSH/SFTP, Git/GitHub, browser automation, Desktop Control, model providers, local models including optional BitNet, memory, and encrypted local storage. Some capabilities may still require integration into the general Operator tool loop; report such gaps honestly.

## Digital Organizer example
The Ubuntu-first Digital Organizer is one workflow implemented as a service. It previews direct-child file moves from a selected directory inside the home directory, skips hidden files/subfolders/symlinks, moves files into `Organized/`, and verifies SHA-256 hashes. Those are Organizer-specific rules, not global limits on other tasks. Its former `/operator` UI and API were retired on 2026-12-07; the service is currently not user-reachable (see the capability table in `docs/OPERATOR.md`).

## Permissions and privacy
Desktop interaction may require in-app approval and an OS permission prompt (for example, XDG Desktop Portal on Wayland). Cloud inference sends prompts and selected context directly to the configured provider. Local inference remains on the configured local runtime. The app currently needs a connection to runtimeforce.dev to verify your account, including when you use local models; offline use is planned.

See [Product Principles](PRODUCT_PRINCIPLES.md), [Operator](OPERATOR.md), [Architecture](ARCHITECTURE.md), and [Security](SECURITY.md).
