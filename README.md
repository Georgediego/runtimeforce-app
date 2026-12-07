# RuntimeForce — Universal Personal AI Operator

RuntimeForce is a local-first Universal Personal AI Operator. The user defines the goal; RuntimeForce determines how to accomplish it by combining available computer, browser, development, network, and connected-service capabilities. It should help perform any task a person can perform with a computer, subject to actual technical access, platform permissions, account authorization, and applicable safety requirements.

RuntimeForce is not limited to an IDE, file organizer, browser assistant, or a predefined set of workflows. These are capabilities and entry points of one general-purpose operator.

## Product principles
- User intent defines the task. RuntimeForce must not invent product-level restrictions on task categories, locations, websites, or workflows.
- The Operator plans, selects and combines tools, executes multi-step work, observes results, handles failures, and verifies outcomes.
- Local computer work and internet work are equal parts of the product: filesystem, desktop applications, terminal, browser, websites, development tools, SSH/SFTP, Git/GitHub, APIs, and connected services.
- Existing specialized interfaces remain useful, but they must not become hard boundaries that prevent the Operator from using their underlying capabilities.
- Ask for clarification only when required information is missing. Request explicit confirmation when an action is consequential, irreversible, externally visible, or requires a permission the user has not granted.
- OS permissions, authentication, provider capabilities, network access, and security controls are real execution constraints—not product restrictions on what users may ask.

## Current implementation
RuntimeForce 2.0 contains an Ubuntu-first Digital Organizer service as one concrete Operator workflow; its UI and API are currently retired. Its current file-scanning and move restrictions describe that implementation only; they do not define the Operator's overall scope. Browser automation, Desktop Control, terminal, editor, workspaces, SSH/SFTP, Git/GitHub, LLM providers, local models, memory, and encrypted storage are existing capabilities with varying levels of integration into general Operator execution (see the status table in `docs/OPERATOR.md`). Documentation must distinguish shipped behavior from planned or incomplete orchestration.

## Runtime boundary
- `runtimeforce-app` is the local runtime and owns local execution, files, browser and desktop interaction, task state, memory, provider settings, and encrypted local storage.
- `runtimeforce-server` is the hosted control plane for account identity, OAuth, subscriptions, billing, and entitlements.
- AI inference runs from the local app to the selected provider or configured local runtime. The SaaS server is not a Managed AI Proxy and does not store BYOK provider keys.
- The app verifies the signed-in account with runtimeforce.dev. If that server is unreachable, it keeps working with the last server-signed entitlements for your plan's offline grace period (requires the matching server release).

## Documentation
- [Product principles](docs/PRODUCT_PRINCIPLES.md)
- [Operator guide](docs/OPERATOR.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Getting started](docs/GETTING_STARTED.md)
- [Security](docs/SECURITY.md)
- [BitNet](docs/BITNET.md)
- [Workspace and SSH](docs/WORKSPACES_AND_SSH.md)
- [Git and GitHub](docs/GIT_AND_GITHUB.md)
- [Roadmap](docs/ROADMAP.md)

## LLM orchestration and provider fallback
- Provider quota/rate-limit failures skip remaining models from that provider for the current attempt and continue with another eligible provider.
- Gemini/Vertex tool-call metadata, including thought signatures when exposed by LiteLLM, must survive tool-call history reconstruction.
- Candidate output is buffered until the attempt completes; failed partial text and incomplete tool calls are discarded before fallback.
- Covered by coordinator-level regression tests, including a Gemini tool round-trip through LiteLLM's real wire format with only the HTTP transport replaced (`tests/test_coordinator_candidate_failover.py`). A live-provider round-trip is not automated.

## License
Business Source License 1.1 (BUSL-1.1). See LICENSE.
