"""Approved providers for private tasks (prompts or tool results carrying credentials).

Not configured (default): private tasks prefer local models but may use any
provider (R7.5 behaviour). Configured: private tasks only go to the listed
providers; if none of them has an eligible model the task stops with a clear
message instead of sending the data elsewhere.

Source: env RF_PRIVATE_PROVIDERS (comma separated, overrides the file) or
routing_policy.json next to the local database (numbers and provider names only).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

LOCAL_PROVIDERS = ("ollama", "lm_studio", "bitnet")


def _policy_path() -> Path:
    from app.repository.db_connection import get_default_db_path
    return Path(os.path.dirname(get_default_db_path())) / "routing_policy.json"


def _normalize(values: Any) -> List[str]:
    if isinstance(values, str):
        values = values.split(",")
    seen: List[str] = []
    for value in values or []:
        name = str(value or "").strip().lower()
        if name and name not in seen:
            seen.append(name)
    return seen


def private_providers() -> Optional[List[str]]:
    env = os.environ.get("RF_PRIVATE_PROVIDERS")
    if env is not None and env.strip():
        return _normalize(env)
    try:
        data = json.loads(_policy_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    providers = data.get("private_providers") if isinstance(data, dict) else None
    return _normalize(providers) if providers is not None else None


def set_private_providers(providers: Optional[List[str]]) -> Dict[str, Any]:
    path = _policy_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"private_providers": _normalize(providers) if providers is not None else None}
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
    os.replace(tmp, path)
    return data


def filter_private(candidates: List[Dict[str, Any]], allowed: Optional[List[str]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Keep candidates whose provider is approved; return (kept, excluded model ids)."""
    if allowed is None:
        return candidates, []
    allowed_set = set(allowed)
    if "local" in allowed_set:
        allowed_set |= set(LOCAL_PROVIDERS)
    kept = [c for c in candidates if str(c.get("provider") or "").lower() in allowed_set]
    excluded = [str(c.get("model_id")) for c in candidates if c not in kept]
    return kept, excluded


def blocked_message(allowed: List[str], during_task: bool) -> str:
    where = "A tool result in this task contains a credential" if during_task else "This prompt contains a credential"
    names = ", ".join(allowed) if allowed else "none"
    return (f"{where}, so it may only be sent to approved providers ({names}), and none of their models is "
            "available. Select a model from those providers in Settings → Providers, or change the list "
            "of approved providers for private tasks.")
