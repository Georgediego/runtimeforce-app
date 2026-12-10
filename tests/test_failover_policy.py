"""R2: failure classification, cooldowns from Retry-After, backoff, actionable reasons, attempt cap."""
import pytest

from app.services.agent import agent_loop_coordinator as coordinator_module
from app.services.llm import llm_rotation_service as rotation_module
from app.services.llm.llm_rotation_service import LLMRotationService
from tests import reliability_harness as h

# Real strings captured from LiteLLM 1.83 in the R1 harness.
ERRORS = {
    "rate_limit": 'litellm.RateLimitError: RateLimitError: GroqException - {"error":{"message":"Rate limit reached for model. Please try again in 20s.","type":"tokens","code":"rate_limit_exceeded"}}',
    "quota": 'litellm.RateLimitError: RateLimitError: GroqException - {"error":{"message":"You exceeded your current quota for this provider (daily limit). Quota resets at midnight UTC.","code":"insufficient_quota"}}',
    "billing_error": 'litellm.APIError: APIError: GroqException - {"error":{"message":"This request requires more credits, or fewer max_tokens. You can only afford 6.","code":402}}',
    "auth": 'litellm.BadRequestError: GroqException - {"error":{"message":"Invalid API Key","type":"invalid_request_error","code":"invalid_api_key"}}',
    "permission": 'litellm.PermissionDeniedError: Vertex_ai_betaException - b\'{"error":{"message":"Access denied: your key is not allowed to use this model.","code":"forbidden"}}\'',
    "server": 'litellm.MidStreamFallbackError: litellm.ServiceUnavailableError: Vertex_ai_betaException - b\'{"error":{"message":"Service unavailable, model overloaded"}}\'',
    "context_length": 'litellm.ContextWindowExceededError: litellm.BadRequestError: ContextWindowExceededError: GroqException - {"error":{"message":"This model\'s maximum context length is 8192 tokens."}}',
    "midstream": "litellm.MidStreamFallbackError: litellm.APIConnectionError: APIConnectionError: GroqException - Connection reset by peer",
    "model_specific": 'litellm.BadRequestError: Vertex_ai_betaException BadRequestError - {"error": {"code": 400, "message": "Function call is missing a thought_signature in functionCall parts.", "status": "INVALID_ARGUMENT"}}',
    "timeout": "timeout",
}
OPENAI_BILLING_429 = 'litellm.RateLimitError: OpenAIException - {"error":{"message":"You exceeded your current quota, please check your plan and billing details.","type":"insufficient_quota"}}'
GEMINI_DAILY_429 = 'litellm.RateLimitError: VertexAIException - {"error":{"code":429,"message":"Quota exceeded for metric: generate_content_free_tier_requests, limit: 50, quotaId: GenerateRequestsPerDayPerProjectPerModel-FreeTier","status":"RESOURCE_EXHAUSTED","details":[{"retryDelay":"37s"}]}}'


@pytest.mark.parametrize("expected,error", ERRORS.items())
def test_real_provider_errors_are_classified(expected, error):
    assert LLMRotationService.classify_error(error) == expected


def test_billing_and_daily_quota_429s_are_told_apart():
    assert LLMRotationService.classify_error(OPENAI_BILLING_429) == "billing_error"
    assert LLMRotationService.classify_error(GEMINI_DAILY_429) == "quota"


@pytest.mark.parametrize("text,seconds", [
    ("Please try again in 20s.", 20),
    ("Please try again in 1m30s", 90),
    ("try again in 7.5s", 7.5),
    ('"retryDelay":"37s"', 37),
    ("retry-after: 12", 12),
    ("no hint here", None),
])
def test_retry_after_is_parsed(text, seconds):
    assert LLMRotationService.parse_retry_after(text) == seconds


def test_rate_limit_pause_follows_the_provider_hint():
    rotation = LLMRotationService()
    report = rotation.report_failure("groq/m", "groq", ERRORS["rate_limit"])
    assert report["cooldown"] == 21
    report = rotation.report_failure("groq/m2", "groq", "litellm.RateLimitError: 429", retry_after=5)
    assert report["cooldown"] == 6


def test_transient_failures_back_off_exponentially_and_reset_on_success(monkeypatch):
    monkeypatch.setattr(rotation_module.random, "uniform", lambda a, b: 1.0)
    rotation = LLMRotationService()
    pauses = [rotation.report_failure("groq/m", "groq", ERRORS["midstream"])["cooldown"] for _ in range(6)]
    assert pauses == [15, 30, 60, 120, 240, 300]
    rotation.report_success("groq/m", "groq")
    assert rotation.report_failure("groq/m", "groq", ERRORS["midstream"])["cooldown"] == 15


def test_jitter_stays_within_twenty_percent():
    for _ in range(50):
        pause = LLMRotationService().report_failure("groq/m", "groq", ERRORS["timeout"])["cooldown"]
        assert 24 <= pause <= 36


def test_bad_key_disables_the_provider_and_says_what_to_fix():
    rotation = LLMRotationService()
    report = rotation.report_failure("groq/a", "groq", ERRORS["auth"])
    assert report["type"] == "auth" and report.get("permanent")
    assert not rotation.is_model_available("groq/b")
    reason = rotation.unavailability_reason("groq/b")
    assert "Settings → Providers" in reason and "retry in" not in reason


def test_forbidden_model_is_disabled_until_the_key_changes():
    rotation = LLMRotationService()
    rotation.report_failure("gemini/pro", "gemini", ERRORS["permission"])
    assert not rotation.is_model_available("gemini/pro")
    assert rotation.is_model_available("gemini/flash")
    assert "no access to this model" in rotation.unavailability_reason("gemini/pro")
    import asyncio
    asyncio.run(rotation._on_byok_key_updated(provider="gemini"))
    assert rotation.is_model_available("gemini/pro")


def test_no_credits_pauses_the_provider_without_a_misleading_countdown():
    rotation = LLMRotationService()
    rotation.report_failure("openrouter/a", "openrouter", ERRORS["billing_error"])
    reason = rotation.unavailability_reason("openrouter/b")
    assert "no usable credits" in reason and "retry in" not in reason


def test_daily_quota_pauses_the_provider_until_reset():
    rotation = LLMRotationService()
    report = rotation.report_failure("gemini/flash", "gemini", GEMINI_DAILY_429)
    assert report["type"] == "quota" and report["cooldown"] == 37
    assert not rotation.is_model_available("gemini/other")
    assert "daily quota" in rotation.unavailability_reason("gemini/other")


def test_context_length_does_not_pause_the_model():
    rotation = LLMRotationService()
    assert rotation.report_failure("groq/m", "groq", ERRORS["context_length"])["cooldown"] == 0
    assert rotation.is_model_available("groq/m")


def test_repeated_server_errors_pause_the_whole_provider(monkeypatch):
    monkeypatch.setattr(rotation_module.random, "uniform", lambda a, b: 1.0)
    rotation = LLMRotationService()
    for model in ("groq/a", "groq/b", "groq/c"):
        rotation.report_failure(model, "groq", ERRORS["server"])
    assert not rotation.is_provider_available("groq")
    assert "server errors" in rotation.unavailability_reason("groq/d")


def test_all_keys_invalid_message_tells_the_user_what_to_fix(monkeypatch):
    scenario = next(s for s in h.SCENARIOS if s.name == "all_keys_invalid")
    result = h.run_one(h.TASKS[3], scenario, monkeypatch)
    assert result.outcome == "clear_error"
    assert "API key was rejected" in result.message
    assert "no access to this model" in result.message
    assert "no usable credits" in result.message


def test_task_stops_with_a_clear_message_at_the_attempt_cap(monkeypatch):
    monkeypatch.setattr(coordinator_module, "MAX_MODEL_ATTEMPTS_PER_TASK", 1)
    multi_step = next(t for t in h.TASKS if t.name == "multi_step")
    result = h.run_one(multi_step, h.Scenario("baseline"), monkeypatch)
    assert result.outcome == "clear_error"
    assert "Stopped after 1 model requests" in result.message
