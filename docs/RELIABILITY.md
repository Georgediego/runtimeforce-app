# Orchestrator reliability

## Status at a glance (2026-12-10)

Implemented means: in the code on `dev` and covered by the named tests. Numbers below come from those tests or from fake-provider simulations unless stated; live-provider numbers are not measured yet.

| Area | Status | Evidence |
| --- | --- | --- |
| Failure-injection matrix, 20 scenarios × 10 tasks (R1) | Implemented | `tests/reliability_harness.py`, `scripts/reliability_report.py`: 200/200 |
| Failover and retry policy (R2) | Implemented | `tests/test_failover_policy.py` |
| Tool-call history portable across 11 provider adapters (R3) | Implemented (fake wire formats, not live APIs) | `tests/test_provider_adapters_roundtrip.py` |
| Context caps, screenshot expiry, token budgets per task/day (R4) | Implemented | `tests/test_context_cost_guard.py` |
| Crash containment, self-check, systemd restart policy (R5) | Implemented | `tests/test_process_health.py` |
| Redacted diagnostics bundle (R6) | Implemented | `tests/test_diagnostics_bundle.py` |
| Memory graph compaction (M0) | Implemented | `tests/test_memory_growth.py` |
| Memory relevance gate, hybrid seeds, L1/L2 packing (R7.2) | Implemented | `tests/test_memory_retrieval.py` |
| Tokenizer-based estimates (R7.3) | Implemented | `tests/test_token_estimator.py` |
| Quota tracking from provider headers and 429s (R7.4) | Implemented | `tests/test_quota_tracker.py` |
| Task profile, context plan, per-candidate memory repack (R7.5) | Implemented | `tests/test_task_profile_routing.py` |
| `memory_search` / `memory_expand` tools (R7.6) | Implemented | `tests/test_memory_tools.py` |
| Routing and memory metrics in diagnostics (R7.7) | Implemented | `tests/test_route_telemetry.py` |
| Offline entitlement key refresh and rotation | Implemented | `tests/test_offline_entitlements.py` |
| Live-provider measurement of estimate error and limit errors | Planned | counters accumulate in `routing_metrics`; no live run yet |
| Per-step re-profiling, escalation after two failed tool steps, approved providers for private tasks, output cap from expected size | Implemented | `tests/test_r7_gaps.py` |
| Settings UI for approved private providers | Planned | API `GET/PUT /api/v1/models/private-providers` and env `RF_PRIVATE_PROVIDERS` exist; no UI yet |
| Memory across chats, editing or deleting single memory entries | Planned | — |

# Failure-injection suite (R1)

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

## R3 tool-call and history compatibility (2026-12-10)

`tests/test_provider_adapters_roundtrip.py`: fake endpoints for OpenAI, Groq, OpenRouter, Cerebras, SambaNova, DeepSeek, xAI, Anthropic, Gemini, Ollama (native /api/chat) and BitNet speak each provider's wire format and enforce its request rules (OpenAI-style id length/charset and call/result pairing, Anthropic tool_use id pattern and tool_result pairing, Gemini thought signatures, Ollama object arguments). Each adapter runs model → tool call → tool result → next turn on its own history, continues a task whose tool call came from Gemini, and hands its history to Gemini; pruned histories with orphan results or unanswered calls are covered too.

Before: 30/35 passed. Ollama tool calling failed on the second turn (arguments were sent as a JSON string), BitNet rejected Gemini-originated call ids (LiteLLM embeds the thought signature in the id, ~130 chars with `=` and `/`), and OpenAI/Ollama rejected histories where context pruning had separated a call from its result. After: 35/35.

`AgentLoopCoordinator._normalize_tool_history` (applied per request, stored history untouched): pairs calls and results (orphan result → plain note, unanswered call dropped), maps ids to a portable form for non-Gemini providers, and sends Ollama object arguments without provider metadata.

## R4 context and cost guard (2026-12-10)

`app/services/agent/context_guard.py`:
- retrieved memory capped at 12,000 characters, each replayed history message at 6,000 (head and tail kept, marker in between);
- only the newest screenshot stays attached; older ones become a text note. Screenshots are already downscaled to 1600 px JPEG at capture; no further downscaling because desktop click coordinates are given in screenshot space;
- usage meter: estimated tokens per task and per local day; defaults 600,000 per task and 5,000,000 per day (`RF_TASK_TOKEN_BUDGET`, `RF_DAILY_TOKEN_BUDGET`, 0 disables). Over budget, the task stops before sending, with a clear message. The meter file `usage_meter.json` next to the local DB holds numbers only.

Measured on the real loop with fake providers (`tests/test_context_cost_guard.py`):

| | Before | After |
| --- | --- | --- |
| 6-screenshot desktop task, images in the last request | 6 | 1 |
| same task, bytes sent to providers | 1.72 MB | 0.52 MB |
| 15-step task with 32 KB tool output per step | completed, max request 6.7k tokens (Groq limit 7k), 68k tokens total | same, now counted by the meter |
| runaway task | bounded only by iteration/tool caps | stops at the task budget |

## R5 process health (2026-12-10)

- Soak (`tests/test_process_health.py`): 50 consecutive mocked tasks after a 10-task warm-up on one coordinator with a real SQLCipher DB: RSS +0.2 MB, threads 2→2, open files 9→9, DB +200 KB (chat rows). Per-process maps (usage meter, cooldowns) are bounded. No leak found.
- Unhandled exception inside the agent loop: before, it escaped to the WebSocket handler, which sent the raw exception text (e.g. `'unexpected'`), closed the socket and saved nothing. After, `run_agent_loop` ends the task with "The task stopped because of an internal error (KeyError)…", saves it to the chat and emits `done`.
- `/health` runs the self-check: database, data directory writable, encryption key, provider configuration (count only), UI files, process stats. 200 with `ok`/`degraded`, 503 with `fail`. No secret values.
- Startup self-check: a fatal check stops startup with one readable line ("RuntimeForce cannot start. database: …").
- systemd: restart delay 5 s growing to 120 s, at most 10 starts per 10 minutes. New installs get it from the installer (server dev, not deployed yet) and the .deb unit; existing installs get a drop-in `~/.config/systemd/user/runtimeforce-app.service.d/10-restart-policy.conf` written by the app at startup.

## R6 diagnostics bundle (2026-12-10)

Settings → Software Updates → **Copy diagnostics** (`GET /api/v1/support/diagnostics`, login required, `no-store`). One JSON document: versions (app, commit, Python, LiteLLM, FastAPI, httpx, SQLCipher), the `/health` self-check, provider states and cooldowns, token usage, the last 100 warnings/errors from an in-memory log buffer, and the traces of the last 5 tasks (chat ids replaced by task-1…5). Prompts and file contents are not collected.

Redaction (`app/services/support/diagnostics_bundle.py`): exact values of every provider key of every user, the master key (raw, hex, base64) and secret-looking environment variables; then patterns for API-key prefixes, bearer tokens, JWTs, PEM private keys, `name=value` with secret-looking names, credentials in URLs and query strings, and long opaque tokens; the home directory becomes `~`.

`tests/test_diagnostics_bundle.py` plants secrets in provider keys, environment variables, provider errors, cooldown reasons, task traces and log lines (including a key with no recognizable shape) and checks that none appears in the bundle, while model names, retry times and error types stay readable.

## R7.4 QuotaTracker (2026-12-10)

`app/services/llm/quota_tracker.py`: per provider (and model) windows rpm, tpm, rpd, tpd with limit, remaining and reset, persisted in the local DB (`quota_windows`, numbers only) and shared by all tasks in the process.
- Sources: response headers (OpenAI/Groq/DeepSeek/xAI `x-ratelimit-*`, Groq's request header counted per day, Cerebras `*-minute/*-day`, Anthropic `anthropic-ratelimit-*`, OpenRouter `X-RateLimit-*` with epoch-ms reset) read by an httpx observer (headers of known provider hosts only, never bodies; LiteLLM does not expose streaming response headers); and 429 messages (Groq/OpenAI "tokens per minute (TPM): Limit, Used, Requested", Gemini `quotaId` + `quotaValue` + `retryDelay`).
- The coordinator skips a candidate whose known window cannot fit the planned request (no request is sent; the reason says which quota and when it resets) and reserves in-flight tokens so parallel tasks do not exhaust one provider. The per-request token ceiling is the learned TPM limit × 0.85, replacing the hard-coded `get_provider_safe_budget` table (kept only as the default before anything is learned).
- Limits are estimates; the R2 reactive failover remains the safety net. Quota windows are in the diagnostics bundle.

Simulation (`tests/test_quota_tracker.py`): fake Groq enforcing 6000 tokens per minute with real-shaped headers and 429 text, 12 consecutive tasks inside one window: 429 responses 10 without the tracker, 0 with it; 12/12 tasks completed.

## R7.5 TaskProfile and ContextPlan (2026-12-10)

`app/services/llm/task_profile.py`, used by the coordinator before routing and by `LLMRouterService.build_route`.
- TaskProfile (rules, 0.05 ms): complexity low/medium/high, tools needed and tool groups, vision, privacy (`sensitive` when the prompt carries a credential), expected output size, destructive intent (`rm -rf`, `drop table`, force push, "удали все…"; never low complexity).
- ContextPlan: priced items (system, tool schemas, history, memory pack, prompt, screenshots, output reserve by expected size) and `fit(limit)` that shrinks memory, then history, then tools.
- Router: excludes a model only when even the shrunk request (`minimum`) does not fit its context window (before: only the prompt length was checked), with "needs ~N tokens" in the reason. Soft ordering, never exclusion: models without quota headroom (R7.4) go last; for high complexity models with quality prior below 90 go after stronger ones; for sensitive prompts local models go first.
- Coordinator: the memory pack is repacked per candidate to the budget its request limit leaves (`fit(limit)["memory_budget"]`, at most 25% of the limit and 3000 tokens) instead of the whole memory section being dropped when a small-window model is tried.
- Overhead: profile + plan + route over 50 models p95 1.8 ms (route alone 1.3 ms); target was 30 ms.

Planned, not done: per-step profile recomputation inside the loop, escalation to the next quality tier after a failed verification, privacy routing to an approved-provider list (today: local models are only preferred, not enforced), output reserve driving `max_tokens`.

## R7.7 Metrics (2026-12-10)

- The orchestrator asks providers for usage (`stream_options.include_usage`, dropped where unsupported) and emits a `usage` event; LiteLLM maps it for Groq, OpenRouter and Gemini.
- `app/services/agent/route_telemetry.py` keeps the last 500 attempts and tasks in memory (model ids and numbers only): estimated vs provider-reported input tokens, error type, latency, task outcome, limit errors (context length, rate limit, quota) per task, memory tokens/nodes/gate and assembly time, routing time. `summary()` is in the diagnostics bundle under `routing_metrics`.

R7 before/after (before = dev 2c6e7f4c, the start of R7; same fixtures):

| Metric | Before | After | Source |
| --- | --- | --- | --- |
| tokens per request, real loop with a memory fixture, 10 prompts | 1,472 | 672 | measurement script, cl100k count of the first request |
| tokens per request, trivial prompts | 1,451 | 558 | same |
| memory tokens per content prompt | 1,095 | 145 | `tests/test_memory_retrieval.py` fixture |
| memory precision / recall | 0.31 / 0.89 | 1.00 / 0.74 (0.79 with one memory_search) | same |
| memory assembly p95 | 23 ms | 13 ms | same |
| graph after a 200-prompt chat | 701 nodes, 3,081 edges, 1.84 MB | 277 nodes, 276 edges, 0.70 MB | `tests/test_memory_growth.py` |
| request estimate error | +150% (len/2.2) | +11% vs cl100k; +17% median vs simulated o200k usage, never below | `tests/test_token_estimator.py`, `tests/test_route_telemetry.py` |
| rate-limit errors, 12 tasks in one Groq TPM window | 10 | 0 | `tests/test_quota_tracker.py` |
| routing overhead p95 (50 models) | 1.3 ms | 1.8 ms | R7.5 measurement |
| R1 matrix | 200/200 | 200/200 | `scripts/reliability_report.py` |

Not yet measured against real providers: estimate error and limit errors per 100 tasks come from simulations; the live numbers accumulate in `routing_metrics` of the diagnostics bundle as the app is used.

## R7 gaps closed (2026-12-10)

`tests/test_r7_gaps.py`, real agent loop with fake providers.
- Per-step re-profiling: after each tool step the profile can only get stricter. A credential in a tool result makes the task private; one failed step raises low to medium complexity, two consecutive failed steps raise it to high. The context plan is recomputed from the current conversation, so memory repacking sees the grown history.
- Escalation: after two consecutive steps whose tool calls all failed, the next request goes to the strongest remaining candidate with a higher quality prior (at most two escalations per task; never in Manual mode or with a locked model). Test: weak model, two failed steps, the third request goes to the stronger model.
- Approved providers for private tasks: not configured by default (local models are only preferred, as in R7.5). When configured (`PUT /api/v1/models/private-providers`, `routing_policy.json` next to the database, or env `RF_PRIVATE_PROVIDERS`; `local` means any local runtime), a prompt with a credential goes only to listed providers, and a credential appearing in a tool result moves the rest of the task to them. If none is available the task stops with `PRIVATE_PROVIDERS_ONLY` before anything is sent. No settings UI yet.
- Output cap: `max_tokens` follows the expected output size (small 2,048, medium 3,000, large up to the model maximum, before: always up to 4,096). Lower `max_tokens` also lowers the TPM reserved per request. If an answer is cut off (`finish_reason=length`), the cap is lifted for the rest of the task; the cut answer itself is not retried.
