#!/usr/bin/env python3
"""Compare the request token estimate with provider-reported usage on real providers.

Run by the user (it uses the provider keys already configured in the local app):
    cd ~/.runtimeforce && venv/bin/python scripts/measure_estimator.py

- at most 20 requests in total, max_tokens=16, read-only prompts (no tools are executed);
- one cloud model per provider among the models selected in Settings → Providers;
- prints only provider, model, estimated and reported input tokens; keys are never printed or logged.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import statistics
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

MAX_REQUESTS = 20
LOCAL = {"ollama", "lm_studio", "bitnet", "local"}
TOOL = {"type": "function", "function": {"name": "read_workspace_file", "description": "Read a file.",
        "parameters": {"type": "object", "properties": {"filepath": {"type": "string"}}, "required": ["filepath"]}}}
SAMPLES = [
    ("english", [{"role": "user", "content": "Summarise in one word: the deployment uses nginx as a reverse proxy "
                                             "on port 8080, a PostgreSQL 16 database and a Redis cache. " * 6}], None),
    ("russian", [{"role": "user", "content": "Ответь одним словом: сервис разворачивается через systemd, логи "
                                             "пишутся в journald, а резервные копии создаются каждую ночь. " * 6}], None),
    ("code", [{"role": "user", "content": "Reply OK.\n```python\n" + "def parse_config(path):\n    with open(path) as f:\n"
                                          "        return {k: v for k, v in (l.split('=', 1) for l in f if '=' in l)}\n" * 8 + "```"}], None),
    ("chat+system", [{"role": "system", "content": "You are a terse assistant. Answer with one word."},
                     {"role": "user", "content": "Earlier we fixed the KeyError in parse_config."},
                     {"role": "assistant", "content": "Yes, the database_url key was missing."},
                     {"role": "user", "content": "Is it fixed? One word."}], None),
    ("tools", [{"role": "user", "content": "Do not call any tool. Reply OK."}], [TOOL]),
]


def estimate(messages: List[Dict[str, Any]], tools: Optional[List[Dict[str, Any]]]) -> int:
    from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator
    return AgentLoopCoordinator._estimate_request_tokens(messages, tools)


async def measure(orchestrator: Any, models: List[Dict[str, str]], user_id: str,
                  max_requests: int = MAX_REQUESTS) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for model in models:
        for name, messages, tools in SAMPLES:
            if len(rows) >= max_requests:
                return rows
            usage, error = None, None
            async for event in orchestrator.stream_completion(messages, model["model_id"], model["provider"],
                                                              user_id=user_id, tools=tools, max_tokens=16):
                if event.get("status") == "usage":
                    usage = event
                elif event.get("status") == "error":
                    error = str(event.get("error_code") or "error")
            est = estimate(messages, tools)
            actual = int(usage["prompt_tokens"]) if usage else 0
            rows.append({"provider": model["provider"], "model": model["model_id"], "sample": name,
                         "estimated": est, "reported": actual,
                         "error": round(est / actual - 1, 3) if actual else None, "failure": error})
    return rows


def summary(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for provider in sorted({r["provider"] for r in rows}):
        errors = [r["error"] for r in rows if r["provider"] == provider and r["error"] is not None]
        out[provider] = {"samples": len(errors),
                         "median_error": round(statistics.median(errors), 3) if errors else None,
                         "max_abs_error": round(max(abs(e) for e in errors), 3) if errors else None,
                         "underestimates": sum(1 for e in errors if e < 0)}
    return out


def pick_models(keys_repo: Any, registry: Any, user_id: str) -> List[Dict[str, str]]:
    keys = keys_repo.get_all_provider_keys(user_id) or {}
    selected = keys_repo.get_all_selected_models(user_id) or {}
    models = []
    for provider in sorted(keys):
        if provider in LOCAL:
            continue
        for model_id in selected.get(provider) or []:
            meta = registry.get_model(model_id)
            if meta is None or "chat_completion" in (getattr(meta, "capabilities", None) or ["chat_completion"]):
                models.append({"model_id": model_id, "provider": provider})
                break
    return models


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--max-requests", type=int, default=MAX_REQUESTS)
    parser.add_argument("--json", help="write rows and summary to this file")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("LiteLLM").setLevel(logging.ERROR)

    from app import container as c
    keys_repo, registry = c.get_provider_keys_repo(), c.get_llm_registry()
    orchestrator = c.get_container().llm_orchestrator
    user_ids = keys_repo.list_user_ids()
    if not user_ids:
        print("No provider keys are configured; nothing to measure.")
        return 1
    user_id = user_ids[0]
    models = pick_models(keys_repo, registry, user_id)
    if not models:
        print("No cloud model is selected for a provider with a key; nothing to measure.")
        return 1
    rows = asyncio.run(measure(orchestrator, models, user_id, min(args.max_requests, MAX_REQUESTS)))
    for r in rows:
        print(f"{r['provider']:<11} {r['sample']:<12} estimated {r['estimated']:>5}  reported {r['reported']:>5}  "
              f"error {r['error'] if r['error'] is not None else '-':>7}  {r['failure'] or ''}")
    result = summary(rows)
    print(json.dumps(result, indent=2))
    if args.json:
        Path(args.json).write_text(json.dumps({"rows": rows, "summary": result}, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
