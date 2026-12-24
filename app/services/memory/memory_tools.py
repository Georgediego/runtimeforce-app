"""R7.6 pull tools: the agent asks for more memory instead of us pushing it.

memory_search(query): L1 lines of the most relevant nodes in this chat session.
memory_expand(node_id): full text (L2) of one node plus its neighbours' labels.
Both stay inside the current session (same isolation as push retrieval) and
have per-call token caps; the coordinator enforces per-task caps.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from app.services.memory import memory_retrieval_service as retrieval
from app.services.memory.token_estimator import estimate_tokens

SEARCH_CALL_TOKENS = 600
EXPAND_CALL_TOKENS = 1200
TASK_CALLS = 6
TASK_TOKENS = 3000
RECALL_CALL_TOKENS = 2000
RECALL_TASK_CALLS = 12
RECALL_TASK_TOKENS = 16000
RECALL_MAX_GREP_MATCHES = 60
MEMORY_TOOL_NAMES = ("memory_search", "memory_expand", "recall_output")
RECALL_FIELDS = ("stdout", "output", "content", "stderr", "error", "message", "diff", "text")

MANIFEST = [
    {"type": "function", "function": {
        "name": "memory_search",
        "description": "Search this chat's memory (earlier messages, tool results, summaries) when the injected "
                       "memory is not enough. Returns short entries with ids; use memory_expand for full text.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    }},
    {"type": "function", "function": {
        "name": "memory_expand",
        "description": "Full text of one memory entry returned by memory_search, plus related entry labels.",
        "parameters": {"type": "object", "properties": {"node_id": {"type": "string"}}, "required": ["node_id"]},
    }},
]

# Offered whenever memory exists: shortened tool output points at it.
RECALL_MANIFEST = [
    {"type": "function", "function": {
        "name": "recall_output",
        "description": "Read a shortened tool output by its ref, filtered by grep regex or a line range; "
                       "use it instead of repeating the command.",
        "parameters": {"type": "object", "properties": {
            "ref": {"type": "string"}, "grep": {"type": "string"},
            "start_line": {"type": "integer"}, "end_line": {"type": "integer"},
        }, "required": ["ref"]},
    }},
]


def output_lines(result_json: str) -> List[str]:
    """Readable lines of a stored tool result (its text fields first, else the JSON)."""
    try:
        result = json.loads(result_json or "")
    except (ValueError, TypeError):
        return str(result_json or "").splitlines()
    if isinstance(result, dict):
        chunks = []
        for field in RECALL_FIELDS:
            value = result.get(field)
            if isinstance(value, str) and value.strip():
                chunks.append(value if len(chunks) == 0 else f"--- {field} ---\n{value}")
        if chunks:
            return "\n".join(chunks).splitlines()
    return json.dumps(result, ensure_ascii=False, indent=1).splitlines()


def _fit(lines: List[str], budget: int) -> tuple[List[str], bool]:
    """Keep whole lines that fit the token budget."""
    kept, used = [], 0
    for line in lines:
        cost = estimate_tokens(line) + 1
        if used + cost > budget:
            return kept, True
        kept.append(line)
        used += cost
    return kept, False


class MemoryTools:
    def __init__(self, embeddings_repo: Any, graph_repo: Any):
        self.embeddings_repo = embeddings_repo
        self.graph_repo = graph_repo

    def search(self, query: str, project_id: str, user_id: str, session_id: str,
               budget: int = SEARCH_CALL_TOKENS) -> Dict[str, Any]:
        terms = retrieval.terms_of(query)
        if not terms:
            return {"success": True, "results": [], "message": "Query has no content words."}
        nodes = self.embeddings_repo.hybrid_search(query, project_id, top_k=12, user_id=user_id, session_id=session_id)
        keyword = getattr(self.embeddings_repo, "keyword_search", None)
        if callable(keyword):
            nodes += keyword(sorted(terms, key=len, reverse=True)[:4], project_id, user_id, session_id, 12)
        by_id: Dict[str, Dict[str, Any]] = {}
        for node in nodes:
            node_id = str(node.get("node_id") or node.get("id") or "")
            if node_id and node_id not in by_id:
                node["id"], node["_seed"] = node_id, True
                by_id[node_id] = node
        # The agent asked explicitly: a lower floor than push retrieval, but still a floor.
        selected = retrieval.select(list(by_id.values()), terms, absolute_floor=0.25, relative_floor=0.3)
        results, used = [], 0
        for node in selected:
            line = {"id": node["id"], "type": node.get("node_type"), "text": retrieval.render(node, 1)}
            cost = estimate_tokens(json.dumps(line, ensure_ascii=False))
            if used + cost > budget:
                break
            results.append(line)
            used += cost
        return {"success": True, "results": results, "tokens": used,
                "message": f"{len(results)} memory entries" if results else "No matching memory in this chat."}

    def expand(self, node_id: str, project_id: str, user_id: str, session_id: str,
               budget: int = EXPAND_CALL_TOKENS) -> Dict[str, Any]:
        conn = self.graph_repo.db.get_connection()
        row = conn.execute(
            """
            SELECT n.id, n.label, n.node_type, n.attributes_json, ne.text_content
            FROM graph_nodes AS n LEFT JOIN node_embeddings AS ne ON ne.node_id = n.id
            WHERE n.id=? AND n.project_id=? AND n.user_id=? AND json_extract(n.attributes_json, '$.session_id')=?
            """, (str(node_id), project_id, user_id, session_id)).fetchone()
        if not row:
            return {"success": False, "error": "No memory entry with this id in this chat."}
        node = dict(row)
        attrs = json.loads(node.get("attributes_json") or "{}")
        full = str(attrs.get("content") or attrs.get("summary") or attrs.get("result") or node.get("text_content") or "")
        neighbours = conn.execute(
            """
            SELECT n.id, n.label FROM graph_edges AS e
            JOIN graph_nodes AS n ON n.id = CASE WHEN e.source_id=? THEN e.target_id ELSE e.source_id END
            WHERE (e.source_id=? OR e.target_id=?) AND n.node_type <> 'Conversation'
              AND json_extract(n.attributes_json, '$.session_id')=? LIMIT 5
            """, (node["id"], node["id"], node["id"], session_id)).fetchall()
        text = full
        while text and estimate_tokens(text) > budget:  # cut at whole lines, never mid-line
            lines = text.splitlines()
            text = "\n".join(lines[:max(1, len(lines) * 3 // 4)]) if len(lines) > 1 else text[: len(text) * 3 // 4]
        truncated = text != full
        return {"success": True, "id": node["id"], "type": node.get("node_type"), "label": node.get("label"),
                "text": text + ("\n[truncated to the memory_expand cap]" if truncated else ""),
                "related": [{"id": r[0], "label": str(r[1])[:120]} for r in neighbours],
                "tokens": estimate_tokens(text)}

    def recall(self, ref: str, project_id: str, user_id: str, session_id: str,
               grep: Optional[str] = None, start_line: Optional[int] = None, end_line: Optional[int] = None,
               budget: int = RECALL_CALL_TOKENS) -> Dict[str, Any]:
        """Lossless read-back of a stored tool output, sliced by regex or line range."""
        conn = self.graph_repo.db.get_connection()
        row = conn.execute(
            """
            SELECT id, attributes_json FROM graph_nodes
            WHERE id=? AND project_id=? AND user_id=? AND node_type IN ('ToolResult', 'ToolError')
              AND json_extract(attributes_json, '$.session_id')=?
            """, (str(ref or ""), project_id, user_id, session_id)).fetchone()
        if not row:
            return {"success": False, "error": "No stored tool output with this ref in this chat."}
        attrs = json.loads(row[1] or "{}")
        lines = output_lines(str(attrs.get("result") or ""))
        total = len(lines)
        header = {"success": True, "ref": row[0], "tool": attrs.get("tool_name"), "total_lines": total}
        if grep:
            try:
                pattern = re.compile(str(grep), re.IGNORECASE)
            except re.error as exc:
                return {"success": False, "error": f"Invalid grep pattern: {exc}"}
            matches = [f"{number}: {line}" for number, line in enumerate(lines, start=1) if pattern.search(line)]
            selected, cut = _fit(matches[:RECALL_MAX_GREP_MATCHES], budget)
            text = "\n".join(selected)
            more = len(matches) - len(selected)
            return {**header, "matches": len(matches), "text": text or "No matching lines.",
                    "note": f"{more} more matching lines; narrow the pattern or use a line range." if more > 0 else "",
                    "tokens": estimate_tokens(text)}
        start = max(1, int(start_line or 1))
        end = min(total, int(end_line or total)) if total else 0
        if total and start > total:
            return {**header, "text": "", "error": f"start_line is beyond the last line ({total})."}
        window = [f"{number}: {lines[number - 1]}" for number in range(start, end + 1)]
        selected, cut = _fit(window, budget)
        last = start + len(selected) - 1
        text = "\n".join(selected)
        return {**header, "start_line": start, "end_line": last, "text": text,
                "note": f"Continue with start_line={last + 1}." if cut else "",
                "tokens": estimate_tokens(text)}
