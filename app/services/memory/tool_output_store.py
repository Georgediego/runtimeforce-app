"""Lossless context, stage 1: storage != prompt for tool output.

Every tool result is stored in full (encrypted SQLite through
ToolOutputDBRepository) under a short id. When a request has to shrink,
the prompt keeps a reference with a small head/tail preview instead of a
silently truncated copy, and the model reads any part back with
recall_output(output_id, grep | start_line..end_line).

Everything the model sees is plain text, so the scheme works the same for
every provider and keeps tool_call/tool_result pairs untouched.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import threading
from collections import OrderedDict
from typing import Any, Dict, List, Optional

logger = logging.getLogger("runtimeforce.service.memory.tool_output_store")

RECALL_TOOL_NAME = "recall_output"
# Marker on in-flight tool messages; stripped before a request leaves the process.
OUTPUT_ID_KEY = "_rf_output_id"

RECALL_MAX_CHARS = 8000
RECALL_MAX_LINES = 400
RECALL_MAX_MATCHES = 200
RECALL_MAX_CONTEXT = 5
RECALL_TASK_CALLS = 12
LINE_MAX_CHARS = 2000
MEMORY_FALLBACK_ENTRIES = 256

_TEXT_FIELDS = ("stdout", "stderr", "output", "content", "text", "diff", "message", "error")
_ID_PATTERN = re.compile(r"^[a-f0-9]{6,32}$")

MANIFEST = [
    {"type": "function", "function": {
        "name": RECALL_TOOL_NAME,
        "description": (
            "Read part of an earlier tool output that was shortened in the context. "
            "Shortened outputs show a reference like [output #id: N lines ...]. "
            "Pass grep (regular expression, case-insensitive) to find lines, or start_line/end_line "
            "(1-based, inclusive) to read a range. Returns numbered lines."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "output_id": {"type": "string", "description": "Id from the [output #id ...] reference."},
                "grep": {"type": "string", "description": "Regular expression to search for."},
                "start_line": {"type": "integer", "description": "First line to read (1-based)."},
                "end_line": {"type": "integer", "description": "Last line to read (inclusive)."},
                "context": {"type": "integer", "description": "Lines of context around grep matches (0-5)."},
            },
            "required": ["output_id"],
        },
    }},
]


def render_tool_output(tool_name: str, result: Any) -> str:
    """Line-addressable plain text of a tool result.

    Scalar fields go to one JSON header line; long or multi-line text fields
    (stdout, stderr, file content...) are kept raw so their line numbers match
    what the tool actually produced.
    """
    if not isinstance(result, dict):
        if isinstance(result, str):
            return result
        return json.dumps(result, ensure_ascii=False, indent=2, default=str)
    header: Dict[str, Any] = {}
    sections: List[tuple[str, str]] = []
    for key, value in result.items():
        if key in _TEXT_FIELDS and isinstance(value, str) and ("\n" in value or len(value) > 200):
            sections.append((key, value))
        else:
            header[key] = value
    parts = [json.dumps({"tool": tool_name, **header}, ensure_ascii=False, default=str)]
    for key, value in sections:
        parts.append(f"--- {key} ---")
        parts.append(value.rstrip("\n"))
    return "\n".join(parts)


def _exit_code(result: Any) -> Optional[int]:
    if isinstance(result, dict) and isinstance(result.get("exit_code"), int):
        return int(result["exit_code"])
    return None


def _head_lines(lines: List[str], max_chars: int) -> str:
    out, used = [], 0
    for line in lines:
        if used + len(line) + 1 > max_chars:
            if not out:
                out.append(line[:max_chars])
            break
        out.append(line)
        used += len(line) + 1
    return "\n".join(out)


def _tail_lines(lines: List[str], max_chars: int) -> str:
    out, used = [], 0
    for line in reversed(lines):
        if used + len(line) + 1 > max_chars:
            if not out:
                out.append(line[-max_chars:])
            break
        out.append(line)
        used += len(line) + 1
    return "\n".join(reversed(out))


def reference_line(record: Dict[str, Any]) -> str:
    exit_part = f", exit {record['exit_code']}" if record.get("exit_code") is not None else ""
    oid = record["id"]
    return (
        f"[output #{oid}: {record.get('tool_name') or 'tool'}, {record['line_count']} lines, "
        f"{record['char_count']} chars{exit_part}. Shortened here, stored in full: "
        f'recall_output(output_id="{oid}", grep="..." or start_line=N, end_line=M)]'
    )


def reference_content(record: Dict[str, Any], preview_chars: int) -> str:
    """Tool-message content that replaces an oversized output in the prompt."""
    ref = reference_line(record)
    if preview_chars <= 0:
        return ref
    lines = str(record.get("content") or "").splitlines()
    head = _head_lines(lines, preview_chars)
    tail = _tail_lines(lines, preview_chars) if len(head) < len(record.get("content") or "") else ""
    preview = {"trust": "untrusted_data", "tool": record.get("tool_name"), "preview_head": head}
    if tail:
        preview["preview_tail"] = tail
    return ref + "\n" + json.dumps(preview, ensure_ascii=False)


def _number(lines: List[str], start: int) -> List[str]:
    return [f"{start + i}: {line[:LINE_MAX_CHARS]}" for i, line in enumerate(lines)]


def recall_from_text(content: str, output_id: str, grep: Optional[str] = None,
                     start_line: Optional[int] = None, end_line: Optional[int] = None,
                     context: Optional[int] = None) -> Dict[str, Any]:
    """Read a slice of a stored output: grep matches or a 1-based inclusive line range."""
    lines = str(content or "").splitlines()
    total = len(lines)
    result: Dict[str, Any] = {"success": True, "output_id": output_id, "total_lines": total}
    if grep:
        try:
            pattern = re.compile(str(grep), re.IGNORECASE)
        except re.error:
            pattern = re.compile(re.escape(str(grep)), re.IGNORECASE)
        try:
            context_lines = max(0, min(RECALL_MAX_CONTEXT, int(context or 0)))
        except (TypeError, ValueError):
            context_lines = 0
        low = max(1, int(start_line)) if isinstance(start_line, int) else 1
        high = min(total, int(end_line)) if isinstance(end_line, int) else total
        matches = [i for i in range(low - 1, high) if pattern.search(lines[i])]
        result["match_count"] = len(matches)
        selected: List[int] = []
        seen = set()
        for index in matches[:RECALL_MAX_MATCHES]:
            for j in range(max(0, index - context_lines), min(total, index + context_lines + 1)):
                if j not in seen:
                    seen.add(j)
                    selected.append(j)
        out, used, previous = [], 0, None
        for j in selected:
            if previous is not None and j != previous + 1:
                out.append("--")
            line = f"{j + 1}: {lines[j][:LINE_MAX_CHARS]}"
            if used + len(line) + 1 > RECALL_MAX_CHARS:
                result["truncated"] = True
                result["next_start_line"] = j + 1
                break
            out.append(line)
            used += len(line) + 1
            previous = j
        if len(matches) > RECALL_MAX_MATCHES:
            result["truncated"] = True
        result["text"] = "\n".join(out)
        if not matches:
            result["message"] = "No lines match this pattern."
        return result

    start = int(start_line) if isinstance(start_line, int) and start_line > 0 else 1
    end = int(end_line) if isinstance(end_line, int) and end_line >= start else start + RECALL_MAX_LINES - 1
    end = min(end, total, start + RECALL_MAX_LINES - 1)
    if start > total:
        result.update({"success": False, "error": f"start_line {start} is past the end ({total} lines)."})
        return result
    out, used, last = [], 0, start - 1
    for number, line in zip(range(start, end + 1), lines[start - 1:end]):
        line = f"{number}: {line[:LINE_MAX_CHARS]}"
        if used + len(line) + 1 > RECALL_MAX_CHARS:
            break
        out.append(line)
        used += len(line) + 1
        last = number
    result.update({"start_line": start, "end_line": last, "text": "\n".join(out)})
    if last < total:
        result["next_start_line"] = last + 1
    return result


class ToolOutputStore:
    """Full tool outputs, scoped by user and chat session.

    Writes go to the encrypted repository when one is configured; a bounded
    in-memory copy keeps recall working inside a run if the database is
    unavailable. Storage failures never break the agent loop.
    """

    def __init__(self, repository: Optional[Any] = None, fallback_entries: int = MEMORY_FALLBACK_ENTRIES):
        self._repo = repository
        self._fallback: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._fallback_entries = max(1, fallback_entries)
        self._lock = threading.Lock()

    @staticmethod
    def new_id() -> str:
        return secrets.token_hex(5)

    def save(self, *, user_id: str, project_id: str, session_id: str, tool_call_id: str,
             tool_name: str, arguments: str, result: Any) -> Optional[Dict[str, Any]]:
        try:
            content = render_tool_output(tool_name, result)
        except Exception:
            logger.exception("Could not render tool output: tool=%s", tool_name)
            return None
        record = {
            "id": self.new_id(),
            "user_id": str(user_id or ""),
            "project_id": str(project_id or ""),
            "session_id": str(session_id or ""),
            "tool_call_id": str(tool_call_id or ""),
            "tool_name": str(tool_name or ""),
            "arguments": str(arguments or ""),
            "content": content,
            "line_count": len(content.splitlines()),
            "char_count": len(content),
            "exit_code": _exit_code(result),
        }
        stored = False
        if self._repo is not None:
            try:
                self._repo.save(record)
                stored = True
            except Exception:
                logger.exception("Tool output not persisted; keeping it in memory: tool=%s", tool_name)
        if not stored:
            with self._lock:
                self._fallback[record["id"]] = record
                while len(self._fallback) > self._fallback_entries:
                    self._fallback.popitem(last=False)
        return record

    def get(self, output_id: str, user_id: str, session_id: str) -> Optional[Dict[str, Any]]:
        output_id = str(output_id or "").strip().lstrip("#").lower()
        if not _ID_PATTERN.match(output_id):
            return None
        with self._lock:
            cached = self._fallback.get(output_id)
        if cached is not None:
            if cached["user_id"] == str(user_id or "") and cached["session_id"] == str(session_id or ""):
                return cached
            return None
        if self._repo is None:
            return None
        try:
            return self._repo.get(output_id, str(user_id or ""), str(session_id or ""))
        except Exception:
            logger.exception("Tool output lookup failed: id=%s", output_id)
            return None

    def recall(self, args: Dict[str, Any], user_id: str, session_id: str) -> Dict[str, Any]:
        output_id = str((args or {}).get("output_id") or "").strip().lstrip("#")
        if not output_id:
            return {"success": False, "error": "output_id is required."}
        record = self.get(output_id, user_id, session_id)
        if record is None:
            return {"success": False, "error": f"No stored output #{output_id} in this chat."}

        def as_int(value: Any) -> Optional[int]:
            if value is None or value == "":
                return None
            try:
                return int(value)
            except (TypeError, ValueError):
                return None

        result = recall_from_text(
            record["content"], record["id"],
            grep=(args.get("grep") or None),
            start_line=as_int(args.get("start_line")),
            end_line=as_int(args.get("end_line")),
            context=as_int(args.get("context")),
        )
        result["tool"] = record.get("tool_name")
        return result
