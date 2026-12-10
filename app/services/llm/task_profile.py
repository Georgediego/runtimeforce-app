"""R7.5 TaskProfile and ContextPlan (rules only, no model call).

TaskProfile: complexity, tools needed, vision, privacy, expected output size,
destructive intent. ContextPlan: a priced list of what goes into a request
(system, tools, history, memory, prompt, attachments, output reserve) and the
shrink order used to fit a candidate: memory pack, then history, then tools.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from app.services.memory.token_estimator import estimate_tokens

DESTRUCTIVE = re.compile(
    r"\b(rm\s+-rf|drop\s+(table|database)|truncate\s+table|git\s+push\s+(-f|--force)|reset\s+--hard|"
    r"delete\s+(all|the|every)|wipe|format\s+(disk|drive)|mkfs|force[- ]push)\b|"
    r"(удали(ть)?\s+(все|всё|базу|таблиц|ветк|репозитор)|сотри|очисти\s+(базу|диск)|форматир)", re.I)
HIGH = re.compile(
    r"\b(architect\w*|design|refactor\w*|migrat\w*|debug\w*|root cause|race condition|concurren\w*|security|"
    r"optimi[sz]\w*|algorithm|prove|multi-?step|end-to-end|across (the )?(whole|entire))\b|"
    r"(архитектур|спроектир|рефактор|миграц|отлад|первопричин|гонк|безопасност|оптимизир|алгоритм|сквозн)", re.I)
LOW = re.compile(
    r"^\s*(what is|what's|define|translate|summari[sz]e|rename|list|show|explain briefly|"
    r"что такое|переведи|перечисли|покажи|переименуй|кратко)\b", re.I)
LARGE_OUTPUT = re.compile(r"\b(write|generate|create|implement|build|full|complete|entire)\b|(напиши|сгенерируй|создай|реализуй|полн)", re.I)
SECRET = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|gsk_[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_-]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"(password|passwd|пароль|token|secret)\s*[:=]\s*\S{6,})", re.I)

OUTPUT_RESERVE = {"small": 512, "medium": 1500, "large": 4096}
QUALITY_BAR = {"low": 0, "medium": 0, "high": 90}


@dataclass
class TaskProfile:
    complexity: str = "medium"
    needs_tools: bool = False
    tool_groups: List[str] = field(default_factory=list)
    needs_vision: bool = False
    privacy: str = "normal"          # "sensitive" when the prompt carries credentials
    expected_output: str = "medium"
    destructive: bool = False
    confidence: float = 0.6
    elapsed_ms: float = 0.0

    @property
    def quality_bar(self) -> int:
        return QUALITY_BAR[self.complexity]

    @property
    def output_reserve(self) -> int:
        return OUTPUT_RESERVE[self.expected_output]

    def as_dict(self) -> Dict[str, Any]:
        return {k: getattr(self, k) for k in ("complexity", "needs_tools", "tool_groups", "needs_vision",
                                             "privacy", "expected_output", "destructive", "confidence")}


def _tool_groups(tool_names: List[str]) -> List[str]:
    groups = set()
    for name in tool_names:
        if name.startswith("browser_"):
            groups.add("browser")
        elif name.startswith("desktop_"):
            groups.add("desktop")
        elif name.startswith("git_"):
            groups.add("git")
        elif name in ("execute_command",):
            groups.add("shell")
        else:
            groups.add("workspace")
    return sorted(groups)


def profile_task(prompt: str, tool_names: Optional[List[str]] = None, needs_vision: bool = False) -> TaskProfile:
    started = time.perf_counter()
    text = prompt or ""
    tool_names = list(tool_names or [])
    destructive = bool(DESTRUCTIVE.search(text))
    high_hits = len(HIGH.findall(text))
    words = len(text.split())
    if high_hits >= 1 or words > 250:
        complexity, confidence = "high", 0.7 if high_hits else 0.5
    elif LOW.search(text) and words <= 40 and not tool_names:
        complexity, confidence = "low", 0.7
    else:
        complexity, confidence = "medium", 0.5
    if destructive and complexity == "low":
        complexity = "medium"  # irreversible steps always get at least a medium model
    expected = "large" if (LARGE_OUTPUT.search(text) and words > 6) or complexity == "high" else (
        "small" if complexity == "low" else "medium")
    result = TaskProfile(
        complexity=complexity, needs_tools=bool(tool_names), tool_groups=_tool_groups(tool_names),
        needs_vision=needs_vision, privacy="sensitive" if SECRET.search(text) else "normal",
        expected_output=expected, destructive=destructive, confidence=confidence,
    )
    result.elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
    return result


@dataclass
class ContextPlan:
    system_tokens: int
    tools_tokens: int
    history_tokens: int
    memory_tokens: int
    prompt_tokens: int
    attachment_tokens: int
    output_reserve: int

    @property
    def total(self) -> int:
        return (self.system_tokens + self.tools_tokens + self.history_tokens + self.memory_tokens
                + self.prompt_tokens + self.attachment_tokens + self.output_reserve)

    @property
    def minimum(self) -> int:
        """After every shrink step (no memory, no history, compact tools)."""
        return self.system_tokens + self.prompt_tokens + self.attachment_tokens + self.output_reserve + self.tools_tokens // 3

    def fit(self, limit: int) -> Dict[str, Any]:
        """Shrink memory, then history, then tools until the plan fits `limit`."""
        memory, history, tools = self.memory_tokens, self.history_tokens, self.tools_tokens
        base = self.system_tokens + self.prompt_tokens + self.attachment_tokens + self.output_reserve
        steps = []
        if base + tools + history + memory > limit:
            memory = max(0, limit - base - tools - history)
            steps.append("memory")
        if base + tools + history + memory > limit:
            history = max(0, limit - base - tools)
            steps.append("history")
        if base + tools + history + memory > limit:
            tools = max(self.tools_tokens // 3, limit - base)
            steps.append("tools")
        total = base + tools + history + memory
        return {"fits": total <= limit, "memory_budget": memory, "history_budget": history,
                "tools_budget": tools, "total": total, "shrunk": steps}

    def as_dict(self) -> Dict[str, int]:
        return {"system": self.system_tokens, "tools": self.tools_tokens, "history": self.history_tokens,
                "memory": self.memory_tokens, "prompt": self.prompt_tokens, "attachments": self.attachment_tokens,
                "output_reserve": self.output_reserve, "total": self.total, "minimum": self.minimum}


def plan_context(system_prompt: str, tools: Optional[List[Dict[str, Any]]], history: List[Dict[str, Any]],
                 memory_text: str, prompt: str, profile: TaskProfile, attachments: int = 0,
                 base_system_tokens: int = 0) -> ContextPlan:
    system_core = system_prompt.replace(memory_text, "") if memory_text else system_prompt
    return ContextPlan(
        system_tokens=base_system_tokens + estimate_tokens(system_core),
        tools_tokens=estimate_tokens(json.dumps(tools or [], ensure_ascii=False, separators=(",", ":"))),
        history_tokens=sum(estimate_tokens(m.get("content") if isinstance(m.get("content"), str) else "") for m in history),
        memory_tokens=estimate_tokens(memory_text),
        prompt_tokens=estimate_tokens(prompt),
        attachment_tokens=attachments * 1100,  # one downscaled screenshot ~ 1-1.5k tokens
        output_reserve=profile.output_reserve,
    )


# --- per-step re-profiling (R7 gaps) ----------------------------------------

FAILED_STEPS_TO_ESCALATE = 2
MAX_ESCALATIONS = 2
OUTPUT_FLOOR = 2048


def reprofile_step(profile: TaskProfile, tool_texts: List[str], failed_steps: int) -> tuple:
    """Update the profile from what the last step produced. Changes only ever make the
    task stricter: privacy becomes sensitive when a tool result carries a credential,
    complexity rises after failed steps. Returns (profile, list of changed fields)."""
    from dataclasses import replace

    changes: Dict[str, Any] = {}
    if profile.privacy != "sensitive" and any(SECRET.search(str(t or "")) for t in tool_texts):
        changes["privacy"] = "sensitive"
    order = ["low", "medium", "high"]
    if failed_steps >= FAILED_STEPS_TO_ESCALATE and profile.complexity != "high":
        changes["complexity"] = "high"
    elif failed_steps >= 1 and profile.complexity == "low":
        changes["complexity"] = "medium"
    if changes.get("complexity") and order.index(changes["complexity"]) < order.index(profile.complexity):
        changes.pop("complexity")
    return (replace(profile, **changes) if changes else profile), sorted(changes)


def output_cap(profile: TaskProfile) -> int:
    """max_tokens from the expected output size: small 2048, medium 3000, large uncapped (0)."""
    if profile.expected_output == "large":
        return 0
    return max(OUTPUT_FLOOR, profile.output_reserve * 2)
