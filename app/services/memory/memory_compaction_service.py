"""M0: keep the memory graph bounded.

* Per-prompt MemoryQuery nodes are no longer written; the last retrieval of a
  session lives in its Conversation node. Legacy MemoryQuery nodes and their
  edges are purged once.
* Per-session and per-project node caps. Over the session cap, the oldest
  messages and tool results are folded into one Summary node (the chat itself
  stays in the conversation tables; only the memory copy is condensed).
* Exact duplicates are merged; low-importance nodes (tool output, terminal
  records) unused for STALE_DAYS are dropped; orphan edges are removed and
  edges are capped per project.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger("runtimeforce.service.memory.compaction")

SESSION_NODE_CAP = 300
SESSION_COMPACT_TO = 225            # hysteresis: compaction runs rarely, not on every prompt
PROJECT_NODE_CAP = 5000
PROJECT_COMPACT_TO = 4500
EDGES_PER_NODE_CAP = 4
STALE_DAYS = 30
MAX_SUMMARIES_PER_SESSION = 8
SUMMARY_MAX_CHARS = 4000
COMPACTABLE_TYPES = ("ChatMessage", "ToolResult", "ToolError", "TerminalCmd", "Error")
LOW_IMPORTANCE_TYPES = ("ToolResult", "ToolError", "TerminalCmd", "Error")
PROTECTED_TYPES = ("Conversation", "Summary", "Decision")
LEGACY_TYPES = ("MemoryQuery",)


class MemoryCompactionService:
    def __init__(self, graph_repo: Any, embeddings_repo: Any = None):
        self.graph_repo = graph_repo
        self.embeddings_repo = embeddings_repo
        self.stats = {"runs": 0, "summarized": 0, "deduplicated": 0, "stale_dropped": 0,
                      "project_trimmed": 0, "orphan_edges": 0, "legacy_purged": 0}

    @property
    def _conn(self):
        return self.graph_repo.db.get_connection()

    # ------------------------------------------------------------------ helpers
    def _delete_nodes(self, node_ids: List[str]) -> int:
        if not node_ids:
            return 0
        conn = self._conn
        for start in range(0, len(node_ids), 400):
            chunk = node_ids[start:start + 400]
            marks = ",".join("?" for _ in chunk)
            conn.execute(f"DELETE FROM graph_edges WHERE source_id IN ({marks}) OR target_id IN ({marks})", [*chunk, *chunk])
            try:
                conn.execute(f"DELETE FROM node_embeddings WHERE node_id IN ({marks})", chunk)
            except Exception:
                pass  # embeddings table may not exist in minimal setups
            conn.execute(f"DELETE FROM graph_nodes WHERE id IN ({marks})", chunk)
        conn.commit()
        return len(node_ids)

    def _session_rows(self, user_id: str, project_id: str, session_id: str, types=None, order="created_at, rowid"):
        sql = ("SELECT id, node_type, label, attributes_json, created_at FROM graph_nodes "
               "WHERE user_id=? AND project_id=? AND json_extract(attributes_json, '$.session_id')=?")
        params: List[Any] = [user_id, project_id, session_id]
        if types:
            sql += f" AND node_type IN ({','.join('?' for _ in types)})"
            params += list(types)
        return self._conn.execute(sql + f" ORDER BY {order}", params).fetchall()

    def counts(self, user_id: str, project_id: str, session_id: str = "") -> Dict[str, int]:
        conn = self._conn
        project_nodes = conn.execute(
            "SELECT count(*) FROM graph_nodes WHERE user_id=? AND project_id=?", (user_id, project_id)).fetchone()[0]
        session_nodes = conn.execute(
            "SELECT count(*) FROM graph_nodes WHERE user_id=? AND project_id=? "
            "AND json_extract(attributes_json, '$.session_id')=?", (user_id, project_id, session_id)).fetchone()[0] if session_id else 0
        return {"project_nodes": int(project_nodes), "session_nodes": int(session_nodes)}

    # ------------------------------------------------------------------ steps
    def purge_legacy(self) -> int:
        rows = self._conn.execute(
            f"SELECT id FROM graph_nodes WHERE node_type IN ({','.join('?' for _ in LEGACY_TYPES)})", LEGACY_TYPES,
        ).fetchall()
        removed = self._delete_nodes([str(r[0]) for r in rows])
        self.stats["legacy_purged"] += removed
        if removed:
            logger.info("[Memory] Purged %s legacy per-prompt MemoryQuery nodes", removed)
        return removed

    def deduplicate(self, user_id: str, project_id: str, session_id: str) -> int:
        seen: Dict[str, str] = {}
        duplicates: List[str] = []
        for row in self._session_rows(user_id, project_id, session_id, COMPACTABLE_TYPES, order="created_at DESC, rowid DESC"):
            try:
                attrs = json.loads(row["attributes_json"] or "{}")
            except ValueError:
                attrs = {}
            body = attrs.get("content") or attrs.get("result") or attrs.get("command") or ""
            key = hashlib.sha256(f"{row['node_type']}\0{row['label']}\0{body}".encode("utf-8")).hexdigest()
            if key in seen:
                duplicates.append(str(row["id"]))  # keep the newest copy
            else:
                seen[key] = str(row["id"])
        removed = self._delete_nodes(duplicates)
        self.stats["deduplicated"] += removed
        return removed

    def summarize_session(self, user_id: str, project_id: str, session_id: str) -> int:
        total = self.counts(user_id, project_id, session_id)["session_nodes"]
        if total <= SESSION_NODE_CAP:
            return 0
        rows = self._session_rows(user_id, project_id, session_id, COMPACTABLE_TYPES)
        excess = total - SESSION_COMPACT_TO
        victims = rows[:max(0, excess - 1)]  # -1: the new Summary node takes one slot
        if not victims:
            return 0
        lines, used = [], 0
        for row in victims:
            line = " ".join(str(row["label"] or "").split())[:200]
            if line and used + len(line) + 3 <= SUMMARY_MAX_CHARS:
                lines.append(f"- {line}")
                used += len(line) + 3
        summary = (f"Condensed memory of {len(victims)} earlier items "
                   f"({victims[0]['created_at']} … {victims[-1]['created_at']}):\n" + "\n".join(lines))
        summary_id = f"summary-{session_id}-c{time.time_ns()}"
        self.graph_repo.add_node(summary_id, user_id, project_id, "Summary", f"Summary of {len(victims)} earlier items",
                                 {"session_id": session_id, "summary": summary, "source": "memory_compaction",
                                  "compacted_items": len(victims)}, importance=0.8)
        if self.embeddings_repo is not None:
            try:
                self.embeddings_repo.index_text(summary_id, summary)
            except Exception:
                logger.debug("Could not index summary", exc_info=True)
        session_node = self._conn.execute(
            "SELECT id FROM graph_nodes WHERE user_id=? AND project_id=? AND node_type='Conversation' "
            "AND json_extract(attributes_json, '$.session_id')=? LIMIT 1", (user_id, project_id, session_id)).fetchone()
        if session_node:
            edge_key = hashlib.sha256(f"{session_node[0]}:{summary_id}".encode()).hexdigest()[:24]
            self.graph_repo.add_edge(f"edge-summary-{edge_key}", session_node[0], summary_id, "CONTAINS", 1.0)
        removed = self._delete_nodes([str(r["id"]) for r in victims])
        self.stats["summarized"] += removed
        self._fold_summaries(user_id, project_id, session_id)
        logger.info("[Memory] Session %s: %s items condensed into %s", session_id, removed, summary_id)
        return removed

    def _fold_summaries(self, user_id: str, project_id: str, session_id: str) -> None:
        rows = self._session_rows(user_id, project_id, session_id, ("Summary",))
        if len(rows) <= MAX_SUMMARIES_PER_SESSION:
            return
        oldest = rows[:2]
        texts = []
        for row in oldest:
            try:
                texts.append(str(json.loads(row["attributes_json"] or "{}").get("summary") or ""))
            except ValueError:
                pass
        merged = "\n".join(texts)
        if len(merged) > SUMMARY_MAX_CHARS:
            merged = merged[:SUMMARY_MAX_CHARS // 2] + "\n…\n" + merged[-SUMMARY_MAX_CHARS // 2:]
        target = str(oldest[-1]["id"])
        attrs = json.loads(oldest[-1]["attributes_json"] or "{}")
        attrs["summary"] = merged
        self.graph_repo.add_node(target, user_id, project_id, "Summary", "Summary of earlier items", attrs, importance=0.8)
        self._delete_nodes([str(oldest[0]["id"])])

    def drop_stale(self, user_id: str, project_id: str) -> int:
        rows = self._conn.execute(
            f"SELECT id FROM graph_nodes WHERE user_id=? AND project_id=? "
            f"AND node_type IN ({','.join('?' for _ in LOW_IMPORTANCE_TYPES)}) "
            f"AND usage_count<=1 AND last_used_at < datetime('now', ?)",
            (user_id, project_id, *LOW_IMPORTANCE_TYPES, f"-{STALE_DAYS} days"),
        ).fetchall()
        removed = self._delete_nodes([str(r[0]) for r in rows])
        self.stats["stale_dropped"] += removed
        return removed

    def trim_project(self, user_id: str, project_id: str) -> int:
        total = self.counts(user_id, project_id)["project_nodes"]
        if total <= PROJECT_NODE_CAP:
            return 0
        rows = self._conn.execute(
            f"SELECT id FROM graph_nodes WHERE user_id=? AND project_id=? "
            f"AND node_type NOT IN ({','.join('?' for _ in PROTECTED_TYPES)}) "
            f"ORDER BY (node_type IN ({','.join('?' for _ in LOW_IMPORTANCE_TYPES)})) DESC, "
            f"usage_count ASC, last_used_at ASC LIMIT ?",
            (user_id, project_id, *PROTECTED_TYPES, *LOW_IMPORTANCE_TYPES, total - PROJECT_COMPACT_TO),
        ).fetchall()
        removed = self._delete_nodes([str(r[0]) for r in rows])
        self.stats["project_trimmed"] += removed
        return removed

    def clean_edges(self, user_id: str, project_id: str) -> int:
        conn = self._conn
        removed = conn.execute(
            "DELETE FROM graph_edges WHERE source_id NOT IN (SELECT id FROM graph_nodes) "
            "OR target_id NOT IN (SELECT id FROM graph_nodes)").rowcount or 0
        nodes = self.counts(user_id, project_id)["project_nodes"]
        cap = max(100, nodes * EDGES_PER_NODE_CAP)
        edges = conn.execute(
            "SELECT count(*) FROM graph_edges e JOIN graph_nodes n ON n.id=e.source_id WHERE n.user_id=? AND n.project_id=?",
            (user_id, project_id)).fetchone()[0]
        if edges > cap:
            removed += conn.execute(
                "DELETE FROM graph_edges WHERE id IN (SELECT e.id FROM graph_edges e JOIN graph_nodes n ON n.id=e.source_id "
                "WHERE n.user_id=? AND n.project_id=? AND e.relation_type<>'CONTAINS' "
                "ORDER BY e.weight ASC, e.created_at ASC LIMIT ?)", (user_id, project_id, edges - cap)).rowcount or 0
        conn.commit()
        self.stats["orphan_edges"] += removed
        return removed

    # ------------------------------------------------------------------ entry point
    def maybe_compact(self, user_id: str, project_id: str, session_id: str) -> Dict[str, int]:
        """Cheap check on every prompt; work only when a cap is exceeded."""
        result = {"summarized": 0, "deduplicated": 0, "stale_dropped": 0, "project_trimmed": 0, "edges_removed": 0}
        counts = self.counts(user_id, project_id, session_id)
        if counts["session_nodes"] <= SESSION_NODE_CAP and counts["project_nodes"] <= PROJECT_NODE_CAP:
            return result
        self.stats["runs"] += 1
        result["deduplicated"] = self.deduplicate(user_id, project_id, session_id)
        result["summarized"] = self.summarize_session(user_id, project_id, session_id)
        result["stale_dropped"] = self.drop_stale(user_id, project_id)
        result["project_trimmed"] = self.trim_project(user_id, project_id)
        result["edges_removed"] = self.clean_edges(user_id, project_id)
        return result

    def graph_size(self) -> Dict[str, Any]:
        conn = self._conn
        by_type = conn.execute(
            "SELECT node_type, count(*) FROM graph_nodes GROUP BY node_type ORDER BY count(*) DESC LIMIT 20").fetchall()
        size = {
            "nodes": conn.execute("SELECT count(*) FROM graph_nodes").fetchone()[0],
            "edges": conn.execute("SELECT count(*) FROM graph_edges").fetchone()[0],
            "nodes_by_type": {str(r[0]): int(r[1]) for r in by_type},
            "caps": {"session_nodes": SESSION_NODE_CAP, "project_nodes": PROJECT_NODE_CAP},
            "compaction": dict(self.stats),
        }
        try:
            size["embeddings"] = conn.execute("SELECT count(*) FROM node_embeddings").fetchone()[0]
        except Exception:
            size["embeddings"] = None
        return size
