"""R7.7 routing and memory telemetry (in memory, numbers and model ids only).

One record per model attempt; one per task. Summaries feed the diagnostics
bundle: tokens per request, estimate error against provider-reported usage,
limit errors per 100 tasks, memory tokens and assembly latency, routing time.
"""
from __future__ import annotations

import collections
import statistics
import threading
import time
from typing import Any, Dict, List, Optional

LIMIT_ERROR_TYPES = {"context_length", "rate_limit", "quota"}


def _p(values: List[float], q: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, max(0, int(round(q * len(ordered))) - 1))], 3)


class RouteTelemetry:
    def __init__(self, capacity: int = 500):
        self._attempts: collections.deque = collections.deque(maxlen=capacity)
        self._tasks: collections.deque = collections.deque(maxlen=capacity)
        self._lock = threading.Lock()

    def record_attempt(self, *, model: str, provider: str, estimated_input: int, actual_input: int = 0,
                       actual_output: int = 0, outcome: str = "ok", error_type: str = "",
                       latency_ms: int = 0, profile: Optional[Dict[str, Any]] = None) -> None:
        with self._lock:
            self._attempts.append({
                "at": time.time(), "model": model, "provider": provider, "estimated_input": int(estimated_input),
                "actual_input": int(actual_input or 0), "actual_output": int(actual_output or 0),
                "outcome": outcome, "error_type": error_type, "latency_ms": int(latency_ms or 0),
                "complexity": (profile or {}).get("complexity"),
            })

    def record_task(self, *, outcome: str, limit_errors: int, memory: Optional[Dict[str, Any]] = None,
                    route_ms: float = 0.0, attempts: int = 0) -> None:
        with self._lock:
            memory = memory or {}
            self._tasks.append({
                "at": time.time(), "outcome": outcome, "limit_errors": int(limit_errors), "attempts": int(attempts),
                "memory_tokens": int(memory.get("memory_tokens") or 0), "memory_nodes": int(memory.get("nodes_injected") or 0),
                "memory_gate": memory.get("gate"), "assembly_ms": float(memory.get("assembly_ms") or 0.0),
                "route_ms": float(route_ms or 0.0),
            })

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            attempts, tasks = list(self._attempts), list(self._tasks)
        sent = [a["estimated_input"] for a in attempts if a["estimated_input"]]
        errors = [a["estimated_input"] / a["actual_input"] - 1 for a in attempts if a["actual_input"] and a["estimated_input"]]
        trivial = [t["memory_tokens"] for t in tasks if t["memory_gate"] == "skip"]
        return {
            "attempts": len(attempts), "tasks": len(tasks),
            "request_tokens_estimated": {"median": _p(sent, 0.5), "p95": _p(sent, 0.95)},
            "estimate_error_vs_usage": {
                "samples": len(errors),
                "median": _p(errors, 0.5),
                "p95_abs": _p([abs(e) for e in errors], 0.95),
                "underestimates": sum(1 for e in errors if e < 0),
            },
            "limit_errors_per_100_tasks": round(100 * sum(t["limit_errors"] for t in tasks) / len(tasks), 1) if tasks else None,
            "memory_tokens": {"median": _p([t["memory_tokens"] for t in tasks], 0.5),
                              "p95": _p([t["memory_tokens"] for t in tasks], 0.95),
                              "trivial_median": _p(trivial, 0.5)},
            "memory_assembly_ms_p95": _p([t["assembly_ms"] for t in tasks if t["assembly_ms"]], 0.95),
            "route_ms_p95": _p([t["route_ms"] for t in tasks if t["route_ms"]], 0.95),
            "outcomes": dict(collections.Counter(t["outcome"] for t in tasks)),
            "attempt_errors": dict(collections.Counter(a["error_type"] for a in attempts if a["error_type"])),
        }
