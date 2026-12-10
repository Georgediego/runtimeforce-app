# Orchestrator reliability: failure-injection suite (R1)

`tests/reliability_harness.py` runs the real `AgentLoopCoordinator`, `LLMOrchestratorService`, router, rotation service and LiteLLM. Only the provider HTTP APIs (Groq/OpenRouter OpenAI-style SSE, Gemini SSE) and tool execution are faked. The fake Gemini rejects tool calls without a thought signature, like the real API.

Scenarios (20): baseline, 429 rate limit, 429 provider quota, 402 no credits, 401 bad key, 403 forbidden, 500, 502, 503, timeout, dropped stream, partial text then failure, stream dropped inside a tool call, malformed tool-call JSON, empty response, context-length error, very slow stream, provider switch to Gemini mid-task, all providers down, all keys invalid.

Tasks (10): list files, read file, write file, run command, git status, search, browser read, desktop step, SSH read-only command, multi-step read+write.

Each run is classified as completed, clear_error (actionable message), hang, or silent; duplicated tool executions and partial output of a failed candidate reaching the UI or stored history are counted separately.

Run:
- fast subset (part of the normal suite): `pytest tests/test_reliability_failure_injection.py`
- full matrix: `RF_RELIABILITY_FULL=1 pytest tests/test_reliability_failure_injection.py`, or `PYTHONPATH=. venv/bin/python scripts/reliability_report.py --json report.json`

## Results 2026-12-10

| | before | after |
| --- | --- | --- |
| Runs OK (completed or clear message) | 182/200 | 200/200 |
| Completed when a healthy provider exists | 162/180 | 180/180 |
| Hangs | 1 | 0 |
| Silent or unclear endings | 17 | 0 |
| Duplicated tool executions | 0 | 0 |
| Partial output leaks | 0 | 0 |

Fixed:
- Any prompt mentioning a browser or website was treated as "build and test a web app" and required files, a local server, Chromium, a screenshot and UI inspection. Reading a page looped up to 24 model calls and failed. Now only build/test tasks need that evidence; reading needs one successful browser action, and reminders are capped at two before a clear message.
- A task stopped while waiting for Desktop Control approval left a pending dialog and a stale event behind; the next task could wait on it. Cancelled waits now clean up (other waiters keep the dialog).

Known gaps for R2: a bad key reports "retry in 1799s" instead of "replace the key"; a Gemini 503 is described as an interrupted stream.

## R2 failover and retry policy (2026-12-10)

Classification order: context length → bad key (401) → no access to the model (403) → daily quota → no credits (402 / billing 429) → rate limit → server error (5xx, also when wrapped in a mid-stream error) → request rejected by the model → interrupted stream → timeout.

| Failure | Before | After |
| --- | --- | --- |
| 429 "try again in 20s" | model paused 180 s | paused 21 s (Retry-After header, "try again in", Gemini retryDelay) |
| Repeated transient errors | fixed 180/300 s, counted twice (orchestrator and coordinator) | exponential backoff with ±20% jitter, counted once, reset on success |
| 401 bad key | "rejected the request…; retry in 1799s" (model paused 30 min) | provider disabled until the key is changed: "the API key was rejected (update it in Settings → Providers)" |
| 403 no access | generic error, retried after 180 s | that model disabled until the key changes, with instructions |
| 402 / no credits | provider retried every 180 s, message with countdown | provider paused 1 h, message says top up or pick a free model, no countdown |
| Daily quota | treated as no credits | provider paused until the reported reset (default 1 h) |
| Context length | model paused 30 min | not paused; coordinator compacts or hands off |
| Gemini 503 inside a stream | "stream interrupted" | "the provider's server failed" |
| 3 server errors on one provider within 2 min | — | provider paused with backoff |
| Retry loop | bounded only by 25 iterations × candidates | at most 40 model requests per task, then a clear message |
