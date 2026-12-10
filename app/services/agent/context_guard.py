"""R4 context and cost guard.

* Hard caps on what is injected into a request: retrieved memory, each
  replayed history message, and screenshots (only the newest stays attached).
* A usage meter that counts estimated tokens per task and per day, with safe
  default budgets. Counts are kept in a small JSON file next to the local DB;
  it holds numbers only, never prompt text.

Budgets can be changed with RF_TASK_TOKEN_BUDGET / RF_DAILY_TOKEN_BUDGET
(0 disables a budget).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger("runtimeforce.service.agent.context_guard")

MEMORY_CONTEXT_MAX_CHARS = 12_000
HISTORY_MESSAGE_MAX_CHARS = 6_000
MAX_ATTACHED_SCREENSHOTS = 1
DEFAULT_TASK_TOKEN_BUDGET = 600_000
DEFAULT_DAILY_TOKEN_BUDGET = 5_000_000
EXPIRED_SCREENSHOT_NOTE = "[Earlier screenshot removed to save context; take a new screenshot if needed.]"


def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return default


def cap_text(text: Any, max_chars: int, note: str) -> str:
    """Keep the head and tail of oversized text, with a visible marker in between."""
    text = str(text or "")
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    half = max(1, (max_chars - len(note) - 2) // 2)
    return f"{text[:half]}\n{note}\n{text[-half:]}"


def cap_memory_context(text: Any) -> str:
    return cap_text(text, MEMORY_CONTEXT_MAX_CHARS, "[Retrieved memory trimmed to its size cap.]")


def cap_history_message(message: Dict[str, Any]) -> Dict[str, Any]:
    content = message.get("content")
    if isinstance(content, str) and len(content) > HISTORY_MESSAGE_MAX_CHARS:
        message = dict(message)
        message["content"] = cap_text(content, HISTORY_MESSAGE_MAX_CHARS, "[Earlier message trimmed to its size cap.]")
    return message


def _has_image(content: Any) -> bool:
    return isinstance(content, list) and any(
        isinstance(part, dict) and part.get("type") == "image_url" for part in content
    )


def expire_screenshots(messages: List[Dict[str, Any]], keep: int = MAX_ATTACHED_SCREENSHOTS) -> List[Dict[str, Any]]:
    """Return a copy where only the newest `keep` messages still carry images."""
    image_indices = [i for i, m in enumerate(messages) if _has_image(m.get("content"))]
    expired = set(image_indices[:-keep] if keep > 0 else image_indices)
    if not expired:
        return messages
    result = []
    for index, message in enumerate(messages):
        if index in expired:
            parts = [p for p in message["content"] if not (isinstance(p, dict) and p.get("type") == "image_url")]
            texts = [str(p.get("text") or "") for p in parts if isinstance(p, dict)]
            message = dict(message)
            message["content"] = (" ".join(t for t in texts if t) + "\n" + EXPIRED_SCREENSHOT_NOTE).strip()
        result.append(message)
    return result


def estimate_output_tokens(text: str, tool_calls: Optional[List[Dict[str, Any]]] = None) -> int:
    payload = str(text or "") + json.dumps(tool_calls or [], ensure_ascii=False, default=str)
    from app.services.memory.token_estimator import estimate_tokens
    return estimate_tokens(payload) + 8


class UsageMeter:
    """Estimated token usage per task and per local day, with budgets."""

    def __init__(self, path: Optional[str] = None, task_budget: Optional[int] = None,
                 daily_budget: Optional[int] = None):
        self.path = path
        self.task_budget = _env_int("RF_TASK_TOKEN_BUDGET", DEFAULT_TASK_TOKEN_BUDGET) if task_budget is None else task_budget
        self.daily_budget = _env_int("RF_DAILY_TOKEN_BUDGET", DEFAULT_DAILY_TOKEN_BUDGET) if daily_budget is None else daily_budget
        self._lock = threading.Lock()
        self._tasks: Dict[str, Dict[str, int]] = {}
        self._day = time.strftime("%Y-%m-%d")
        self._daily = {"input": 0, "output": 0, "requests": 0}
        self._load()

    # -- persistence (numbers only)
    def _load(self) -> None:
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if data.get("day") == self._day:
                self._daily = {k: int(data.get(k, 0)) for k in ("input", "output", "requests")}
        except Exception:
            logger.debug("Usage meter file unreadable; starting from zero", exc_info=True)

    def _save(self) -> None:
        if not self.path:
            return
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump({"day": self._day, **self._daily}, handle)
            os.replace(tmp, self.path)
        except Exception:
            logger.debug("Could not persist usage meter", exc_info=True)

    def _roll_day(self) -> None:
        today = time.strftime("%Y-%m-%d")
        if today != self._day:
            self._day = today
            self._daily = {"input": 0, "output": 0, "requests": 0}

    # -- accounting
    def task_total(self, task_id: str) -> int:
        task = self._tasks.get(task_id) or {}
        return int(task.get("input", 0) + task.get("output", 0))

    def daily_total(self) -> int:
        self._roll_day()
        return int(self._daily["input"] + self._daily["output"])

    def check(self, task_id: str, planned_tokens: int) -> Optional[str]:
        """Return a user-facing reason if sending `planned_tokens` would exceed a budget."""
        with self._lock:
            if self.task_budget and self.task_total(task_id) + planned_tokens > self.task_budget:
                return (
                    f"This task reached its token budget (~{self.task_budget:,} tokens). "
                    "Stopped to avoid runaway cost; split the task into smaller steps or raise RF_TASK_TOKEN_BUDGET."
                )
            if self.daily_budget and self.daily_total() + planned_tokens > self.daily_budget:
                return (
                    f"Today's token budget (~{self.daily_budget:,} tokens) is used up. "
                    "It resets at local midnight; raise RF_DAILY_TOKEN_BUDGET to allow more."
                )
            return None

    def record(self, task_id: str, input_tokens: int = 0, output_tokens: int = 0) -> None:
        with self._lock:
            self._roll_day()
            if task_id not in self._tasks and len(self._tasks) >= 64:
                self._tasks.pop(next(iter(self._tasks)))  # oldest finished/abandoned task
            task = self._tasks.setdefault(task_id, {"input": 0, "output": 0, "requests": 0})
            task["input"] += max(0, int(input_tokens))
            task["output"] += max(0, int(output_tokens))
            self._daily["input"] += max(0, int(input_tokens))
            self._daily["output"] += max(0, int(output_tokens))
            if input_tokens:
                task["requests"] += 1
                self._daily["requests"] += 1
            self._save()

    def finish_task(self, task_id: str) -> Dict[str, int]:
        with self._lock:
            return self._tasks.pop(task_id, {"input": 0, "output": 0, "requests": 0})

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            self._roll_day()
            return {
                "day": self._day, **self._daily,
                "daily_budget": self.daily_budget, "task_budget": self.task_budget,
                "active_tasks": len(self._tasks),
            }


def default_usage_path() -> str:
    from app.repository.db_connection import get_default_db_path
    return os.path.join(os.path.dirname(get_default_db_path()), "usage_meter.json")
