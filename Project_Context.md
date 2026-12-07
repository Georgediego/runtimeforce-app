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

## LLM orchestration reliability (2026-12-07)

### Current flow
- AgentLoopCoordinator selects enabled model candidates and calls LLMOrchestratorService.stream_completion().
- The orchestrator streams provider responses through LiteLLM and normalizes tool-call deltas.
- Tool calls are executed by the local tool dispatcher; the assistant tool-call record and tool results are then appended to the next model request.

### Provider fallback contract
- Provider rate limits/quotas are provider-level failures: skip other models from that provider for the current task and continue with another eligible provider.
- A failed candidate must never leak partial answer text or incomplete tool calls into the next candidate.
- Candidate text chunks are buffered in the coordinator. They are emitted to the UI only after that candidate stream completes without an error. On failure, the buffer and candidate tool calls are discarded before fallback.
- Context-limit failures are handled separately: partial text can be kept as an internal handoff checkpoint for the next candidate, but is not emitted as a completed user-facing answer.
- This avoids the former blanket PARTIAL_RESPONSE_FAILURE stop, which prevented fallback after any streamed text had started.

### Gemini / Vertex tool-call metadata
- Preserve provider_specific_fields, extra_content, direct thought_signature (when exposed), and the original tool-call ID from LiteLLM stream deltas.
- Replay the metadata unchanged in the assistant tool_calls history item before sending the tool result and continuing the conversation.
- The regression tests currently validate metadata copying and candidate-buffer commit/discard behavior. They do not replace a real Gemini/Vertex request/response/tool-result round-trip.

### Known validation gap / next work
- Run: PYTHONPATH=. python -m pytest tests/test_gemini_tool_signature_roundtrip.py tests/test_model_routing_and_workspace_paths.py tests/test_provider_cooldown_fallback.py -q
- Then test a real AUTO task that forces a Gemini/Vertex function call and a subsequent model turn. Confirm the exact thought_signature field survives LiteLLM parsing and request serialization.
- Test a simulated mid-stream provider failure after text has started: no partial text from the failed candidate should appear in the UI, and the next eligible provider should complete the task.
- Inspect the installed LiteLLM version and its Gemini/Vertex adapter behavior if the signature is still missing. Do not assume the signature's location or serialization contract without checking the actual object and outgoing request.
- Do not disable tools or remove Gemini/Vertex from AUTO as a permanent workaround. Any temporary provider exclusion must be explicitly recorded and reversible.
