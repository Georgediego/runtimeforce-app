# RuntimeForce Architecture

## Product architecture
RuntimeForce is a local-first Universal Personal AI Operator. The user supplies an outcome; a unified agent loop plans and executes it by composing reusable capabilities across local computer interaction, browser and internet, development tools, remote systems, and authorized external services.

The Operator is not limited to a predefined task catalogue. Capabilities may be exposed through specialized interfaces and also made available as reusable adapters to the general agent. Integration status must be described accurately.

## Local runtime — runtimeforce-app
The local FastAPI application owns agent orchestration, task state, local filesystem and OS interaction, browser sessions, Desktop Control, editor, terminal, projects, workspaces, SSH/SFTP, Git/GitHub, model configuration, direct BYOK provider requests, local inference, memory, and encrypted SQLCipher storage.

Prefer reusable in-process tool adapters within the existing modular application. Do not add microservices or heavyweight rewrites without a demonstrated need.

## Hosted control plane — runtimeforce-server
The hosted service provides account registration/authentication, Google and GitHub OAuth, subscriptions, Creem billing, entitlements, website, support, and administration. It does not execute local Operator tasks or host a Managed AI Proxy in the current architecture.

## Operator execution flow
```
User goal -> inspect context -> plan -> request required permission
         -> compose local / desktop / terminal / browser / API / remote tools
         -> observe -> recover -> verify -> report
```
The tool categories are illustrative, not a closed list.

## Inference and data flow
Cloud inference sends prompts/context from the local app directly to the configured provider. Local inference uses the configured local runtime. Account and entitlement requests go to RuntimeForce SaaS over HTTPS; every authenticated request is verified there (10-second cache). Each entitlements response also carries an RS256 `offline_token` bound to the access token; when the server is unreachable, the app accepts only that signed token, verified with the server public key cached while online (refreshed daily and when a new token is signed by an unknown key), until it expires (the plan's `offline_grace_hours`, never past the paid period). See `app/core/security/offline_entitlements.py`. The SaaS server does not receive local project files, local memory, SSH private keys, or BYOK provider keys during normal local execution.

## Digital Organizer
The current Organizer scans direct child files inside a user-selected directory under the home directory, classifies by extension, detects exact duplicates by SHA-256, creates a preview and plan hash, requires approval, moves files into `Organized/`, verifies hashes, and records steps in SQLCipher. This is one workflow; its path and scanning rules are not global Operator restrictions. Its former `/operator` UI and API were retired on 2026-12-07; the service is currently not user-reachable (see the capability table in `docs/OPERATOR.md`).

## Desktop permissions
Desktop Control uses the existing in-process service. A task requiring desktop access requests explicit local-session permission. On Wayland, XDG Desktop Portal and PipeWire provide OS-mediated access. RuntimeForce must not bypass OS consent. Permission checks protect relevant actions; they must not prohibit a task category.

## Project and workspace boundaries
Projects retain isolated workspace and Git settings. A task is not inherently restricted to the currently selected IDE project. The Operator may use another resource only through an authorized capability and must never silently borrow another project's credentials or workspace.
