"""R7.4: QuotaTracker header parsing, 429 learning, persistence and proactive skipping."""
import asyncio
import json
import time

import httpx
import pytest

from app.repository.db_connection import DatabaseConnectionManager
from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator
from app.services.llm import quota_tracker as qt
from app.services.llm.llm_orchestrator_service import LLMOrchestratorService
from app.services.llm.llm_rotation_service import LLMRotationService
from app.services.llm.llm_router_service import LLMRouterService
from app.services.llm.quota_tracker import QuotaTracker, parse_429, parse_duration, parse_headers
from tests import reliability_harness as h

TEST_MASTER_KEY = b"runtimeforce-test-master-key-32!"


@pytest.mark.parametrize("value,seconds", [
    ("2.5s", 2.5), ("1m26.4s", 86.4), ("120ms", 0.12), ("7h3m", 25380), ("30", 30.0), (None, None),
])
def test_durations(value, seconds):
    assert parse_duration(value) == pytest.approx(seconds) if seconds is not None else parse_duration(value) is None


def test_openai_shape():
    w = parse_headers("openai", {"x-ratelimit-limit-requests": "500", "x-ratelimit-remaining-requests": "499",
                                 "x-ratelimit-reset-requests": "120ms", "x-ratelimit-limit-tokens": "30000",
                                 "x-ratelimit-remaining-tokens": "29000", "x-ratelimit-reset-tokens": "2s"})
    assert w["rpm"] == {"limit": 500, "remaining": 499, "reset_in": 0.12}
    assert w["tpm"] == {"limit": 30000, "remaining": 29000, "reset_in": 2.0}


def test_groq_shape_request_header_is_per_day():
    w = parse_headers("groq", {"x-ratelimit-limit-requests": "14400", "x-ratelimit-remaining-requests": "14370",
                               "x-ratelimit-reset-requests": "2m59.56s", "x-ratelimit-limit-tokens": "6000",
                               "x-ratelimit-remaining-tokens": "5997", "x-ratelimit-reset-tokens": "30ms"})
    assert w["rpd"]["limit"] == 14400 and w["tpm"]["limit"] == 6000 and "rpm" not in w


def test_anthropic_shape():
    reset = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 40))
    w = parse_headers("anthropic", {"anthropic-ratelimit-requests-limit": "50", "anthropic-ratelimit-requests-remaining": "49",
                                    "anthropic-ratelimit-requests-reset": reset, "anthropic-ratelimit-tokens-limit": "40000",
                                    "anthropic-ratelimit-tokens-remaining": "39000", "anthropic-ratelimit-tokens-reset": reset})
    assert w["rpm"]["limit"] == 50 and w["tpm"]["remaining"] == 39000
    assert 30 <= w["tpm"]["reset_in"] <= 41


def test_cerebras_and_openrouter_shapes():
    w = parse_headers("cerebras", {"x-ratelimit-limit-requests-day": "14400", "x-ratelimit-remaining-requests-day": "14000",
                                   "x-ratelimit-limit-tokens-minute": "60000", "x-ratelimit-remaining-tokens-minute": "59000",
                                   "x-ratelimit-reset-tokens-minute": "12.5"})
    assert w["rpd"]["limit"] == 14400 and w["tpm"] == {"limit": 60000, "remaining": 59000, "reset_in": 12.5}
    reset_ms = str(int((time.time() + 20) * 1000))
    w = parse_headers("openrouter", {"X-RateLimit-Limit": "20", "X-RateLimit-Remaining": "3", "X-RateLimit-Reset": reset_ms})
    assert w["rpm"]["limit"] == 20 and w["rpm"]["remaining"] == 3 and 15 < w["rpm"]["reset_in"] <= 20


def test_gemini_has_no_headers_and_learns_from_429():
    assert parse_headers("gemini", {"content-type": "text/event-stream"}) == {}
    error = ('litellm.RateLimitError: VertexAIException - {"error":{"code":429,"message":"Quota exceeded for metric: '
             'generate_content_free_tier_requests, limit: 50","status":"RESOURCE_EXHAUSTED","details":[{"violations":'
             '[{"quotaId":"GenerateRequestsPerDayPerProjectPerModel-FreeTier","quotaValue":"50"}]},{"retryDelay":"37s"}]}}')
    w = parse_429(error)
    assert w["rpd"] == {"limit": 50, "remaining": 0, "reset_in": 37}


def test_groq_tpm_429_is_learned():
    error = ("litellm.RateLimitError: GroqException - Rate limit reached for model `llama-3.3-70b-versatile` in organization "
             "`org_x` service tier `on_demand` on tokens per minute (TPM): Limit 6000, Used 5400, Requested 1650. "
             "Please try again in 10.5s.")
    w = parse_429(error)
    assert w["tpm"] == {"limit": 6000, "remaining": 600, "reset_in": None} or w["tpm"]["limit"] == 6000
    tracker = QuotaTracker()
    tracker.learn_from_error("groq", "groq/llama", error)
    assert tracker.safe_request_tokens("groq", "groq/llama") == int(6000 * 0.85)
    assert tracker.safe_request_tokens("cerebras") == qt.DEFAULT_REQUEST_TOKENS["cerebras"]


def test_headroom_reserve_release_and_persistence(tmp_path):
    db = DatabaseConnectionManager(str(tmp_path / "runtime.db"), master_key=TEST_MASTER_KEY)
    tracker = QuotaTracker(db)
    tracker.observe_headers("groq", "groq/m", {"x-ratelimit-limit-tokens": "6000", "x-ratelimit-remaining-tokens": "2000",
                                               "x-ratelimit-reset-tokens": "30s"})
    assert tracker.headroom("groq", "groq/m", 1500)["ok"]
    tracker.reserve("groq", "groq/m", 1500)  # a parallel task is already using it
    blocked = tracker.headroom("groq", "groq/m", 1500)
    assert not blocked["ok"] and blocked["window"] == "tpm" and 25 <= blocked["wait"] <= 30
    assert "tokens per minute" in blocked["reason"]
    tracker.release("groq", "groq/m", 1500)
    assert tracker.headroom("groq", "groq/m", 1500)["ok"]
    restarted = QuotaTracker(db)
    assert restarted.snapshot()["groq/groq/m/tpm"]["remaining"] == 2000


def test_window_reset_allows_again():
    tracker = QuotaTracker()
    tracker.observe_headers("openai", "", {"x-ratelimit-limit-tokens": "100", "x-ratelimit-remaining-tokens": "0",
                                           "x-ratelimit-reset-tokens": "1ms"})
    time.sleep(0.01)
    assert tracker.headroom("openai", "openai/gpt", 50)["ok"]


def test_http_observer_reads_headers_with_model_context(monkeypatch):
    tracker = QuotaTracker()
    monkeypatch.setattr(qt, "_observer_installed", False)
    monkeypatch.setattr(httpx.AsyncClient, "send", httpx.AsyncClient.send)  # restored after the test
    qt.install_http_observer(tracker)

    def handler(request):
        return httpx.Response(200, headers={"x-ratelimit-limit-tokens": "6000", "x-ratelimit-remaining-tokens": "100"})

    async def call():
        token = qt.current_request.set(("groq", "groq/llama"))
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                await client.post("https://api.groq.com/openai/v1/chat/completions", json={})
                await client.get("https://example.com/")  # not a provider: ignored
        finally:
            qt.current_request.reset(token)

    asyncio.run(call())
    snap = tracker.snapshot()
    assert snap["groq/groq/llama/tpm"]["remaining"] == 100 and len(snap) == 1


# ------------------------------------------------------------ simulated TPM window

class GroqTPM:
    """Fake Groq that enforces 6000 tokens per minute like the real API and sends its headers."""

    def __init__(self, inner, limit=6000):
        self.inner, self.limit, self.used, self.rejected = inner, limit, 0, 0

    async def handle(self, request):
        provider = h.PROVIDER_OF_HOST.get(request.url.host, "")
        if provider != "groq":
            return await self.inner.handle(request)
        tokens = int(len(request.content) / 3)
        if self.used + tokens > self.limit:
            self.rejected += 1
            message = (f"Rate limit reached for model `llama-3.3-70b-versatile` on tokens per minute (TPM): "
                       f"Limit {self.limit}, Used {self.used}, Requested {tokens}. Please try again in 40s.")
            return httpx.Response(429, json={"error": {"message": message, "type": "tokens", "code": "rate_limit_exceeded"}},
                                  headers={"retry-after": "40"}, request=request)
        self.used += tokens
        response = await self.inner.handle(request)
        response.headers["x-ratelimit-limit-tokens"] = str(self.limit)
        response.headers["x-ratelimit-remaining-tokens"] = str(self.limit - self.used)
        response.headers["x-ratelimit-reset-tokens"] = "40s"
        return response


def _sequence(monkeypatch, with_tracker, tasks=12):
    task = next(t for t in h.TASKS if t.name == "read_file")
    providers = h.FakeProviders(task, h.Scenario("baseline"))
    groq = GroqTPM(providers)
    executed = []
    h._install_fakes(monkeypatch, groq, executed)
    monkeypatch.setattr(qt, "_observer_installed", False)
    monkeypatch.setattr(httpx.AsyncClient, "send", httpx.AsyncClient.send)
    tracker = QuotaTracker() if with_tracker else None
    if tracker:
        qt.install_http_observer(tracker)
    rotation = LLMRotationService()
    registry, keys = h.Registry(h.MODELS), h.ProviderKeys(h.MODELS)
    orchestrator = LLMOrchestratorService(keys, registry, rotation)
    orchestrator.quota_tracker = tracker
    coordinator = AgentLoopCoordinator(orchestrator, conversation_repo=h.ConversationRepo(), provider_keys_repo=keys,
                                       llm_router=LLMRouterService(registry, rotation), rotation_service=rotation,
                                       quota_tracker=tracker)
    completed = 0
    for n in range(tasks):
        events = []

        async def run():
            async for event in coordinator.run_agent_loop(
                    session_id=f"q{n}", messages=[{"role": "user", "content": task.prompt}],
                    driver=h.Driver(), strategy="auto", features=h.ALL_FEATURES):
                events.append(event)
        asyncio.run(run())
        streamed = "".join(str(e.get("content") or "") for e in events if e.get("status") == "streaming")
        completed += f"{h.FINAL_MARKER}:{task.name}" in streamed
        # the rotation's 429 cooldown is short-lived; clear it to model separate tasks minutes apart
        # inside the same TPM window (the window itself is what the tracker remembers)
        rotation._model_cooldowns.clear()
        rotation._provider_cooldowns.clear()
        coordinator._cooldown_models.clear()
    return groq.rejected, completed


def test_tracker_avoids_rate_limit_errors(monkeypatch):
    before, done_before = _sequence(monkeypatch, with_tracker=False)
    after, done_after = _sequence(monkeypatch, with_tracker=True)
    print(f"R74 groq_429_without_tracker={before} with_tracker={after} completed={done_before}/{done_after} of 12")
    assert done_after == 12
    assert after <= before // 2
