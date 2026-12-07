"""AUTO provider failover and per-provider failure explanations.

Reproduces the 2026-12-08 report: Gemini, OpenRouter and Groq selected, but the
error named only Groq. Gemini had been paused for the whole process after a
thought_signature rejection, and OpenRouter after a 402 "no credits" reply.
"""
import asyncio
import json

import httpx
import pytest

from app.services.agent import agent_loop_coordinator as coordinator_module
from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator
from app.services.llm.llm_orchestrator_service import LLMOrchestratorService
from app.services.llm.llm_registry_service import ModelMetadata
from app.services.llm.llm_rotation_service import LLMRotationService
from app.services.llm.llm_router_service import LLMRouterService
from tests.test_coordinator_candidate_failover import (
    FakeConversationRepo, FakeDriver, FakeProviderKeys, FakeRouter, _sse,
)

GROQ_429 = 'litellm.RateLimitError: RateLimitError: GroqException - {"error":{"message":"Rate limit reached for model `openai/gpt-oss-120b`","code":"rate_limit_exceeded"}}'
GEMINI_400 = ("litellm.BadRequestError: Vertex_ai_betaException BadRequestError - b'{\\n  \"error\": {\\n    \"code\": 400,\\n"
              "    \"message\": \"Function call is missing a thought_signature in functionCall parts.\",\\n    \"status\": \"INVALID_ARGUMENT\"'")
OPENROUTER_402 = ('litellm.APIError: APIError: OpenrouterException - {"error":{"message":"This request requires more credits, '
                  'or fewer max_tokens. You requested up to 2048 tokens, but can only afford 6.","code":402}}')


def _model(model_id, provider, tier="free"):
    return ModelMetadata(
        id=model_id, provider=provider, name=model_id, context_window=128000, max_output_tokens=4096,
        capabilities=["chat_completion", "function_calling"], tier=tier,
    )


GROQ_A = _model("groq/openai/gpt-oss-120b", "groq")
GROQ_B = _model("groq/qwen/qwen3-32b", "groq")
GEMINI = _model("gemini/gemini-2.5-flash", "gemini")
OPENROUTER = _model("openrouter/deepseek/deepseek-chat", "openrouter", tier="pro")
OPENROUTER_UNKNOWN = _model("openrouter/some/model", "openrouter", tier="")


class Registry:
    def __init__(self, models):
        self._models = {m.id: m for m in models}

    def get_model(self, model_id):
        return self._models.get(model_id)

    def get_available_models(self, provider_filter=None, required_capability="chat_completion"):
        return [m for m in self._models.values() if required_capability in (m.capabilities or [])]


class ScriptedOrchestrator:
    """Returns a scripted error per model; models without a script answer."""

    def __init__(self, errors):
        self.errors = errors
        self.tried = []

    async def stream_completion(self, messages, model_id, provider, **kwargs):
        self.tried.append(model_id)
        if model_id in self.errors:
            yield {"status": "error", "error_code": "STREAM_FAILED", "error": self.errors[model_id]}
            return
        yield {"status": "streaming", "content": f"answer from {model_id}"}


def _run(coordinator):
    async def collect():
        return [e async for e in coordinator.run_agent_loop(
            session_id="s1", messages=[{"role": "user", "content": "Explain recursion in one paragraph"}],
            driver=FakeDriver(), strategy="auto",
            features={"local_byok": True, "full_pro_byok": True, "local_models": True},
        )]
    return asyncio.run(collect())


def _coordinator(orchestrator, models, router=None, rotation=None):
    return AgentLoopCoordinator(
        orchestrator, conversation_repo=FakeConversationRepo(),
        provider_keys_repo=FakeProviderKeys(models),
        llm_router=router or FakeRouter(models), rotation_service=rotation,
    )


def _error(events):
    return next(e["error"] for e in events if e.get("status") == "error")


def test_rate_limit_on_one_provider_moves_to_the_next_provider():
    orchestrator = ScriptedOrchestrator({GROQ_A.id: GROQ_429})
    models = [GROQ_A, GROQ_B, GEMINI, OPENROUTER]
    events = _run(_coordinator(orchestrator, models, rotation=LLMRotationService()))

    # Groq's second model is skipped (provider-level limit); Gemini answers.
    assert orchestrator.tried == [GROQ_A.id, GEMINI.id]
    streamed = "".join(e.get("content", "") for e in events if e.get("status") == "streaming")
    assert streamed == f"answer from {GEMINI.id}"


def test_when_every_provider_fails_the_error_names_each_one():
    orchestrator = ScriptedOrchestrator({GROQ_A.id: GROQ_429, GEMINI.id: GEMINI_400, OPENROUTER.id: OPENROUTER_402})
    events = _run(_coordinator(orchestrator, [GROQ_A, GEMINI, OPENROUTER], rotation=LLMRotationService()))
    message = _error(events)

    assert "• groq/openai/gpt-oss-120b: rate limit reached" in message
    assert "• gemini/gemini-2.5-flash: the provider rejected the request: Function call is missing a thought_signature" in message
    assert "• openrouter/deepseek/deepseek-chat: the provider account has no usable credits" in message
    assert "Settings → Providers" in message


def test_models_dropped_before_routing_are_explained_too():
    """The reported case: only Groq reached the candidate list, yet Gemini and OpenRouter were selected."""
    models = [GROQ_A, GEMINI, OPENROUTER, OPENROUTER_UNKNOWN]
    rotation = LLMRotationService()
    rotation.report_failure(GEMINI.id, "gemini", GEMINI_400)
    rotation.report_failure(OPENROUTER.id, "openrouter", OPENROUTER_402)
    router = LLMRouterService(Registry(models), rotation)
    orchestrator = ScriptedOrchestrator({GROQ_A.id: GROQ_429})

    events = _run(_coordinator(orchestrator, models, router=router, rotation=rotation))
    message = _error(events)

    assert orchestrator.tried == [GROQ_A.id]
    assert "groq/openai/gpt-oss-120b: rate limit reached" in message
    assert "gemini/gemini-2.5-flash: the provider rejected the request" in message and "retry in" in message
    assert "openrouter/deepseek/deepseek-chat: the provider account has no usable credits" in message
    assert "openrouter/some/model: has unknown pricing" in message


def test_rejected_model_is_paused_not_banned_until_restart(monkeypatch):
    rotation = LLMRotationService()
    rotation.report_failure(GEMINI.id, "gemini", GEMINI_400)
    assert rotation.is_model_available(GEMINI.id) is False
    later = coordinator_module.time.time() + 1801
    monkeypatch.setattr("app.services.llm.llm_rotation_service.time.time", lambda: later)
    assert rotation.is_model_available(GEMINI.id) is True


def test_gemini_history_from_other_providers_gets_placeholder_signatures():
    history = [
        {"role": "user", "content": "list files"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "call_groq", "type": "function", "function": {"name": "scan_workspace", "arguments": "{}"}},
            {"id": "call_gem", "type": "function", "function": {"name": "scan_workspace", "arguments": "{}"},
             "provider_specific_fields": {"thought_signature": "real-signature"}},
        ]},
        {"role": "tool", "tool_call_id": "call_groq", "content": "[]"},
    ]
    patched = AgentLoopCoordinator._with_gemini_thought_signatures(history, "gemini")
    calls = patched[1]["tool_calls"]
    assert calls[0]["provider_specific_fields"]["thought_signature"] == AgentLoopCoordinator.GEMINI_DUMMY_THOUGHT_SIGNATURE
    assert calls[1]["provider_specific_fields"]["thought_signature"] == "real-signature"
    assert "provider_specific_fields" not in history[1]["tool_calls"][0]  # stored history untouched
    assert AgentLoopCoordinator._with_gemini_thought_signatures(history, "groq") is history


def test_gemini_wire_request_carries_a_signature_for_foreign_tool_calls(monkeypatch):
    import litellm

    monkeypatch.setattr(litellm, "disable_aiohttp_transport", True, raising=False)
    captured = []

    async def handle(self, request):
        captured.append(json.loads(request.content))
        payload = {"candidates": [{"content": {"role": "model", "parts": [{"text": "ok"}]}, "finishReason": "STOP", "index": 0}]}
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse(payload), request=request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    model = _model("gemini/gemini-2.5-flash", "gemini")
    keys = FakeProviderKeys([model])
    orchestrator = LLMOrchestratorService(keys, Registry([model]))
    history = [
        {"role": "user", "content": "list files"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_groq", "type": "function", "function": {"name": "scan_workspace", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "call_groq", "content": "[]"},
        {"role": "user", "content": "now summarize"},
    ]
    messages = AgentLoopCoordinator._with_gemini_thought_signatures(history, "gemini")

    async def consume():
        return [e async for e in orchestrator.stream_completion(messages, model.id, "gemini")]

    asyncio.run(consume())
    parts = [p for c in captured[0]["contents"] for p in c.get("parts", [])]
    call_parts = [p for p in parts if "functionCall" in p or "function_call" in p]
    assert call_parts and call_parts[0]["thoughtSignature"] == AgentLoopCoordinator.GEMINI_DUMMY_THOUGHT_SIGNATURE


def test_plan_exclusions_are_explained():
    orchestrator = ScriptedOrchestrator({GROQ_A.id: GROQ_429})

    async def collect():
        coordinator = _coordinator(orchestrator, [GROQ_A, OPENROUTER], rotation=LLMRotationService())
        return [e async for e in coordinator.run_agent_loop(
            session_id="s1", messages=[{"role": "user", "content": "Explain recursion"}],
            driver=FakeDriver(), strategy="auto", features={},
        )]

    message = _error(asyncio.run(collect()))
    assert "openrouter/deepseek/deepseek-chat: is not included in your current plan" in message
