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
