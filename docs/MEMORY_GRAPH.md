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
