# Memory graph growth limits (M0, 2026-12-10)

- No per-prompt nodes. The context builder used to write a `MemoryQuery` node, a `CONTAINS_QUERY` edge and up to 12 `RETRIEVED` edges per prompt, never pruned. Now the session's single `Conversation` node holds the latest prompt and `last_retrieval` (time and node ids). Legacy `MemoryQuery` nodes and their edges and vectors are purged at startup.
- Caps (`app/services/memory/memory_compaction_service.py`): 300 nodes per session (compacted down to 225), 5,000 per project (down to 4,500), at most 4 edges per node per project. Checked after every context build with two count queries; work runs only when a cap is exceeded.
- Compaction: exact duplicates (same type, label and body) are merged keeping the newest; the oldest messages and tool results of an oversized session are folded into a `Summary` node (labels, up to 4,000 chars, indexed for search; the chat itself stays in the conversation tables); at most 8 summaries per session (oldest two merge); tool and terminal records unused for 30 days are dropped; over the project cap, least-used non-protected nodes go first (`Conversation`, `Summary`, `Decision` are protected); orphan edges are removed.
- Diagnostics (R6 bundle) report nodes, edges, vectors, nodes by type, caps, compaction counters and DB size.

200-prompt chat through the real builder (`tests/test_memory_growth.py`, 2 messages per prompt and a tool result every second prompt):

| | Before | After |
| --- | --- | --- |
| nodes | 701 (200 MemoryQuery) | 277 (cap 300) |
| edges | 3,081 | 276 |
| DB size | 1.84 MB | 0.70 MB |
| time for 200 prompts | 14.8 s | 7.5 s |

# Need-to-know retrieval (R7.2, 2026-12-10)

Implemented in `app/services/memory/memory_retrieval_service.py` and `ContextBuilderService`:
1. Gate: greetings, acknowledgements and prompts without content words get no memory; references to earlier work ("as before", "снова", "the error above") force retrieval.
2. Seeds: hybrid search top 8 plus an FTS5 keyword step (`memory_fts`, external content over `node_embeddings`, kept in sync by triggers; the 3 longest content terms, prefix match for Russian inflection). The old per-keyword `LIKE '%kw%'` scans over JSON are gone.
3. Relevance floors: absolute 0.34 and relative 0.5 × best. Relevance is content-word overlap with a crude stem, plus the vector score only when it is strong. Below the floor a node is excluded, not just ranked lower.
4. Expansion only from seeds above the floor: depth 1, depth 2 for debugging/architecture prompts, never through the session hub node, at most 5 neighbours per node; neighbours must pass a lower floor (0.25).
5. Rerank: relevance first; freshness, importance and usage only break ties (weight 0.1). Near-duplicates (word Jaccard > 0.8) are dropped.
6. Packing: whole nodes under a hard token budget (the caller's `max_context_tokens`, 3000 from the coordinator): L1 (label + 200 chars) for every selected node, the top 3 upgraded to L2 (1500 chars) while the budget allows; a node is never cut. Token counts use the language-aware estimator (`token_estimator.py`).
7. Per-request metrics in the builder result (`metrics`): gate decision, memory tokens, nodes injected, L2 nodes, assembly time.

Fixture `tests/memory_fixture.py`: one session with 5 topics (English and Russian) and 40 noise messages; 5 content prompts and 5 trivial ones.

| | Before | After |
| --- | --- | --- |
| memory tokens per content prompt (mean) | 1,095 | 156 |
| nodes injected per content prompt | 11 | 2.8 |
| precision (share of injected nodes on the asked topic) | 0.31 | 1.00 |
| recall (share of the topic's nodes injected) | 0.89 | 0.74 |
| memory tokens for trivial prompts (median) | 1,375 | 0 |
| assembly p95 | 23 ms | 13 ms |

Recall is lower by design (small, precise pack); the pull tools `memory_search` / `memory_expand` (R7.6, planned) are meant to recover the rest on demand. Planned, not done yet: per-node token counts stored at index time (R7.3), stale-file detection by content hash.

# Token estimator (R7.3, 2026-12-10)

`app/services/memory/token_estimator.py` replaces `len(text) // 4` (memory, project context, router) and `len(payload) / 2.2` (coordinator request preflight, usage meter).
- Primary: the cl100k BPE tokenizer bundled with LiteLLM (offline), plus a 10% margin. cl100k is the conservative reference: it counts Cyrillic denser than o200k (+34% on Russian prose), Llama 3 or Gemini.
- Fallback when the tokenizer cannot load: a character-class heuristic (Latin, Cyrillic, digit runs, punctuation) with a 15% margin; never more than 10% below cl100k, up to 65% above on JS/JSON (wastes budget, does not overflow).
- Token count per memory node is stored at index time (`node_embeddings.token_count`) and used by the packer to skip oversized nodes cheaply.

Measured against the cl100k count of the same text (`tests/test_token_estimator.py`):

| | Before | After |
| --- | --- | --- |
| R1 request bodies (19 requests), mean error | +150% (len/2.2 + framing) | +11% (min +11%, max +13%) |
| memory: `len // 4` on Russian prose | about −45% (undercount) | +10% |

Not measured yet: provider-reported `usage` (fake providers in R1 do not report it); planned with routing telemetry in R7.7.

# Pull tools (R7.6, 2026-12-10)

`memory_search(query)` and `memory_expand(node_id)` (`app/services/memory/memory_tools.py`) are offered together with workspace tools (not for desktop or browser-vision tasks, not for plain chat without tools). They are executed by the coordinator, not the workspace dispatcher, stay inside the current chat session, and their results are not written back into memory.
- Caps: search 600 tokens per call, expand 1,200 per call (cut at whole lines), per task 6 calls and 3,000 tokens; then the tool answers "budget used up".
- Schema cost: under 250 tokens per request.
- Fixture (R7.2 topics): recall of the push pack alone 0.74; push pack plus one `memory_search` with the user's prompt 0.79, precision still ≥ 0.75. The remaining misses share no words with the prompt (for example "6 passed" for the parse_config topic); a model that searches with its own follow-up query can find them, but that is not measured here.
- End-to-end: a fake model calls `memory_search` inside the real agent loop; the result returns to the model, no workspace tool runs, nothing is stored as a new memory node.
