"""scripts/measure_estimator.py: capped, numbers only, works through the real orchestrator path."""
import asyncio
import importlib.util
import json
from pathlib import Path

import httpx

from app.services.llm.llm_orchestrator_service import LLMOrchestratorService
from app.services.llm.llm_rotation_service import LLMRotationService
from tests import reliability_harness as h

spec = importlib.util.spec_from_file_location(
    "measure_estimator", Path(__file__).resolve().parent.parent / "scripts" / "measure_estimator.py")
me = importlib.util.module_from_spec(spec)
spec.loader.exec_module(me)


def test_measure_is_capped_and_reports_errors(monkeypatch):
    import litellm
    import tiktoken
    monkeypatch.setattr(litellm, "disable_aiohttp_transport", True, raising=False)
    enc = tiktoken.get_encoding("o200k_base")
    sent = []

    async def handle(self, request):
        body = json.loads(request.content)
        sent.append(body)
        prompt = sum(len(enc.encode(str(m.get("content") or ""))) + 4 for m in body["messages"])
        chunks = [{"id": "1", "object": "chat.completion.chunk", "created": 0, "model": "m",
                   "choices": [{"index": 0, "delta": {"content": "OK"}, "finish_reason": "stop"}]},
                  {"id": "1", "object": "chat.completion.chunk", "created": 0, "model": "m", "choices": [],
                   "usage": {"prompt_tokens": prompt, "completion_tokens": 1, "total_tokens": prompt + 1}}]
        content = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=content.encode(),
                              request=request)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    orchestrator = LLMOrchestratorService(h.ProviderKeys(h.MODELS), h.Registry(h.MODELS), LLMRotationService())
    models = [{"model_id": h.GROQ.id, "provider": "groq"}, {"model_id": h.OPENROUTER.id, "provider": "openrouter"}]
    rows = asyncio.run(me.measure(orchestrator, models, "u", max_requests=7))
    assert len(rows) == len(sent) == 7
    assert all(b["max_tokens"] == 16 for b in sent)
    assert all(r["reported"] > 0 and r["error"] is not None for r in rows)
    s = me.summary(rows)
    assert set(s) == {"groq", "openrouter"} and s["groq"]["samples"] == 5
    assert s["groq"]["underestimates"] == 0  # our estimate stays above an o200k count
    printed = json.dumps(rows)
    assert "test-key" not in printed and "api_key" not in printed


def test_pick_models_skips_local_and_unselected():
    class Keys:
        def get_all_provider_keys(self, user_id):
            return {"groq": "enc", "ollama": "http://x", "gemini": "enc"}

        def get_all_selected_models(self, user_id):
            return {"groq": [h.GROQ.id], "ollama": ["ollama/q"], "gemini": []}
    assert me.pick_models(Keys(), h.Registry(h.MODELS), "u") == [{"model_id": h.GROQ.id, "provider": "groq"}]
