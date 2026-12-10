"""R7.7: routing/memory telemetry and estimate error against provider-reported usage."""
import asyncio
import json

import httpx

from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator
from app.services.agent.route_telemetry import RouteTelemetry
from app.services.llm.llm_orchestrator_service import LLMOrchestratorService
from app.services.llm.llm_rotation_service import LLMRotationService
from app.services.llm.llm_router_service import LLMRouterService
from tests import reliability_harness as h


def test_summary_math():
    t = RouteTelemetry()
    t.record_attempt(model="groq/a", provider="groq", estimated_input=1100, actual_input=1000)
    t.record_attempt(model="groq/a", provider="groq", estimated_input=900, actual_input=1000, outcome="error",
                     error_type="rate_limit")
    t.record_task(outcome="ok", limit_errors=1, memory={"memory_tokens": 0, "gate": "skip", "assembly_ms": 3})
    t.record_task(outcome="ok", limit_errors=0, memory={"memory_tokens": 150, "gate": "retrieve", "assembly_ms": 12})
    s = t.summary()
    assert s["estimate_error_vs_usage"]["samples"] == 2 and s["estimate_error_vs_usage"]["underestimates"] == 1
    assert s["limit_errors_per_100_tasks"] == 50.0
    assert s["memory_tokens"]["trivial_median"] == 0 and s["memory_assembly_ms_p95"] == 12
    assert s["attempt_errors"] == {"rate_limit": 1}


def _usage_provider(providers):
    """Groq answers carry a usage chunk counted with o200k, like OpenAI-compatible APIs report it."""
    import litellm  # noqa: F401
    import tiktoken
    enc = tiktoken.get_encoding("o200k_base")
    inner = providers.handle

    async def handle(request):
        response = await inner(request)
        if h.PROVIDER_OF_HOST.get(request.url.host) != "groq" or response.status_code != 200:
            return response
        body = json.loads(request.content)
        prompt_tokens = sum(len(enc.encode(m.get("content") if isinstance(m.get("content"), str) else json.dumps(m.get("content") or "")))
                            + 4 for m in body["messages"])
        prompt_tokens += len(enc.encode(json.dumps(body.get("tools") or [], separators=(",", ":")))) if body.get("tools") else 0
        prompt_tokens += sum(len(enc.encode(json.dumps(m.get("tool_calls"), separators=(",", ":")))) for m in body["messages"] if m.get("tool_calls"))
        usage = {"id": "u", "object": "chat.completion.chunk", "created": 0, "model": "m", "choices": [],
                 "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": 7, "total_tokens": prompt_tokens + 7}}
        chunks = [c for c in response.stream._chunks if c != b"data: [DONE]\n\n"]
        chunks += [f"data: {json.dumps(usage)}\n\n".encode(), b"data: [DONE]\n\n"]
        return httpx.Response(200, headers=response.headers, stream=h._Stream(chunks), request=request)
    providers.handle = handle


def test_estimates_are_compared_with_provider_usage(monkeypatch):
    telemetry = RouteTelemetry()
    for task in h.TASKS[:6]:
        providers = h.FakeProviders(task, h.Scenario("baseline"))
        h._install_fakes(monkeypatch, providers, [])
        _usage_provider(providers)
        rotation = LLMRotationService()
        registry, keys = h.Registry(h.MODELS), h.ProviderKeys(h.MODELS)
        coordinator = AgentLoopCoordinator(
            LLMOrchestratorService(keys, registry, rotation), conversation_repo=h.ConversationRepo(),
            provider_keys_repo=keys, llm_router=LLMRouterService(registry, rotation), rotation_service=rotation,
            route_telemetry=telemetry)

        async def run():
            async for _ in coordinator.run_agent_loop(
                    session_id=task.name, messages=[{"role": "user", "content": task.prompt}], driver=h.Driver(),
                    strategy="auto", features=h.ALL_FEATURES):
                pass
        asyncio.run(run())
    s = telemetry.summary()
    err = s["estimate_error_vs_usage"]
    print(f"R77 usage_samples={err['samples']} median_err={err['median']} p95_abs={err['p95_abs']} under={err['underestimates']} "
          f"tasks={s['tasks']} limit_errors_per_100={s['limit_errors_per_100_tasks']}")
    assert s["tasks"] == 6 and err["samples"] >= 6
    assert err["underestimates"] == 0
    assert err["median"] < 0.35
    assert s["limit_errors_per_100_tasks"] == 0.0
