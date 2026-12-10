"""
LLM Rotation Service — Robust Quota Exceeded (429) & Model Fallback Engine.
"""
import asyncio
import random
import time
import logging
from typing import Dict, Any, List, Optional, Set
from app.core.interfaces.rotation_service_interface import IRotationService
from app.core.events.event_bus import EventBus

logger = logging.getLogger("runtimeforce.service.llm.rotation")

INITIAL_RATE_LIMIT_COOLDOWN = 60
MAX_RATE_LIMIT_COOLDOWN = 300
TIMEOUT_COOLDOWN = 300
GENERIC_COOLDOWN = 180

# R2 backoff policy (seconds). Transient failures back off exponentially with
# jitter; Retry-After / "try again in" from the provider wins when present.
RATE_LIMIT_BASE = 20
SERVER_ERROR_BASE = 15
SERVER_ERROR_MAX_COOLDOWN = 600
TIMEOUT_BASE = 30
TIMEOUT_MAX_COOLDOWN = 600
STREAM_DROP_BASE = 15
STREAM_DROP_MAX_COOLDOWN = 300
GENERIC_BASE = 30
BILLING_COOLDOWN = 3600
DAILY_QUOTA_COOLDOWN = 3600
DAILY_QUOTA_MAX_COOLDOWN = 86400
PROVIDER_ERROR_WINDOW = 120
# A request rejected as invalid for one model is retried after this long, not
# never again: the cause is often our request shape, which a fix or a new
# conversation removes.
MODEL_REJECTION_COOLDOWN = 1800

PROVIDER_ERROR_THRESHOLD = 3
PROVIDER_DEGRADATION_SECONDS = 180

CONTEXT_LENGTH_MARKERS = [
    "contextwindowexceeded", "context_length_exceeded", "maximum context length",
    "context window", "prompt is too long", "input is too long", "reduce the length of the messages",
]

AUTH_MARKERS = [
    "invalid_api_key", "invalid api key", "incorrect api key", "api_key_invalid", "api key not valid",
    "authenticationerror", "unauthorized", "invalid x-api-key", "no auth credentials",
]

PERMISSION_MARKERS = [
    "permissiondeniederror", "permission_denied", "access denied", '"code":"forbidden"', "not allowed to use",
    "does not have access to model", "you do not have access",
]

DAILY_QUOTA_MARKERS = [
    "per day", "perday", "daily", "free-models-per-day", "requests per day", "(rpd)", "quota resets", "resets at",
]

SERVER_ERROR_MARKERS = [
    "internalservererror", "badgatewayerror", "serviceunavailableerror", "service unavailable",
    "overloaded", "bad gateway", "internal server error", "status code: 5", '"code": 500', '"code": 503',
]

BILLING_ERROR_MARKERS = [
    "credit_balance", "insufficient_funds", "insufficient_quota",
    "payment_required", "payment required", "402", "requires more credits", "a payment method is required",
    "no credits remaining", "no credits", "insufficient credit", "billing hard limit"
]

STRONG_RATE_LIMIT_MARKERS = [
    "rate_limit_exceeded", "tokens per minute", "requests per minute",
    "(tpm)", "(rpm)", "too large for model", "please reduce your message size",
    "429", "ratelimit", "free-models-per-day", "quota_exceeded", "quota exceeded",
    "resource_exhausted", "resourceexhausted", "quota metric", "ratelimiterror", "too many requests"
]

PERMANENT_FAILURE_MARKERS = AUTH_MARKERS

MODEL_SPECIFIC_ERROR_MARKERS = [
    "terms acceptance", "model_not_found", "does not exist", "not found",
    "badrequesterror", "invalid_argument", "unsupported_parameter", "only available through the batch api",
    "notfounderror", "deprecated"
]

TIMEOUT_MARKERS = [
    "timeout", "timed out", "deadline", "readtimeout", "connecttimeout",
    "upstream idle", "midstreamfallbackerror", "mid_stream", "stream dropped"
]

class LLMRotationService(IRotationService):
    def __init__(self, event_bus: Optional[EventBus] = None):
        self._model_cooldowns: Dict[str, float] = {}
        self._provider_cooldowns: Dict[str, float] = {}
        self._provider_permanent_failures: set = set()
        self._provider_error_counts: Dict[str, List[float]] = {}
        self._model_failure_streaks: Dict[str, int] = {}
        self._session_blacklisted_models: Set[str] = set()
        self._billing_blacklisted_models: Set[str] = set()
        # Last human-readable reason per model and provider, for error messages.
        self._model_reasons: Dict[str, str] = {}
        self._provider_reasons: Dict[str, str] = {}
        self._provider_reason_types: Dict[str, str] = {}
        # Models the key may not use (HTTP 403); cleared when the key changes.
        self._permission_denied_models: Dict[str, str] = {}
        self._event_bus = event_bus

        if self._event_bus:
            self._event_bus.subscribe("byok.key.updated", self._on_byok_key_updated)

    async def _on_byok_key_updated(self, **kwargs):
        provider = kwargs.get("provider", "").lower()
        logger.info(f"[Rotation] BYOK key updated for '{provider}'. Clearing blacklists...")
        if provider:
            to_remove = [m for m in self._billing_blacklisted_models if m.startswith(f"{provider}/")]
            for m in to_remove:
                self._billing_blacklisted_models.remove(m)
            self._provider_permanent_failures.discard(provider)
            self._provider_cooldowns.pop(provider, None)
            for model_id in [m for m in self._permission_denied_models if m.startswith(f"{provider}/")]:
                self._permission_denied_models.pop(model_id, None)
        else:
            self._billing_blacklisted_models.clear()
            self._provider_permanent_failures.clear()
            self._permission_denied_models.clear()

    @staticmethod
    def classify_error(error_str: str) -> str:
        """Map a provider error to a failure type; the order matters (see R2 in docs/RELIABILITY.md)."""
        if not error_str:
            return "generic"
        e = error_str.lower()

        if any(marker in e for marker in CONTEXT_LENGTH_MARKERS):
            return "context_length"
        if any(marker in e for marker in AUTH_MARKERS):
            return "auth"
        if any(marker in e for marker in PERMISSION_MARKERS):
            return "permission"
        # A daily/periodic quota resets by itself; a missing balance does not.
        if any(marker in e for marker in DAILY_QUOTA_MARKERS) and any(
            marker in e for marker in ("quota", "429", "ratelimit", "rate limit", "resource_exhausted", "limit")
        ):
            return "quota"
        # Account-level billing errors take precedence over generic RateLimitError
        # wording, otherwise rotation wastes attempts on the same key.
        if any(marker in e for marker in BILLING_ERROR_MARKERS):
            return "billing_error"
        if any(marker in e for marker in STRONG_RATE_LIMIT_MARKERS):
            return "rate_limit"
        if any(marker in e for marker in SERVER_ERROR_MARKERS):
            return "server"
        if any(marker in e for marker in MODEL_SPECIFIC_ERROR_MARKERS):
            return "model_specific"
        if "midstreamfallbackerror" in e or "mid_stream" in e or "midstream" in e or "stream dropped" in e:
            return "midstream"
        if any(marker in e for marker in TIMEOUT_MARKERS):
            return "timeout"
        if "empty_response" in e:
            return "empty"
        return "generic"

    @staticmethod
    def parse_retry_after(error: str) -> Optional[float]:
        """Seconds until the provider allows another request, if the error says so."""
        import re

        text = str(error or "")
        match = re.search(r"retry[-_ ]after[\"'\]:=\s]+(\d+(?:\.\d+)?)", text, re.IGNORECASE)
        if match:
            return float(match.group(1))
        match = re.search(r'"?retryDelay"?\s*[:=]\s*"?(\d+(?:\.\d+)?)s', text)
        if match:
            return float(match.group(1))
        match = re.search(
            r"(?:try again|retry)\s+in\s+(?:(\d+)\s*h)?\s*(?:(\d+)\s*m(?!s))?\s*(?:(\d+(?:\.\d+)?)\s*s)?",
            text, re.IGNORECASE,
        )
        if match and any(match.groups()):
            hours, minutes, seconds = (float(g) if g else 0.0 for g in match.groups())
            total = hours * 3600 + minutes * 60 + seconds
            return total if total > 0 else None
        return None

    def _backoff(self, key: str, base: float, cap: float) -> float:
        """Exponential backoff with +-20% jitter; the streak resets on success."""
        streak = self._model_failure_streaks.get(key, 0) + 1
        self._model_failure_streaks[key] = streak
        delay = min(cap, base * (2 ** (streak - 1)))
        return round(delay * random.uniform(0.8, 1.2), 1)

    def report_success(self, model_id: str, provider: str = "") -> None:
        self._model_failure_streaks.pop(model_id, None)
        self._model_failure_streaks.pop(f"provider:{(provider or '').lower()}", None)

    def report_failure(self, model_id: str, provider: str, error: str, retry_after: Optional[float] = None) -> Dict[str, Any]:
        err_type = self.classify_error(error)
        p = (provider or "").lower()
        hinted = retry_after if retry_after and retry_after > 0 else self.parse_retry_after(error)
        now = time.time()

        if err_type == "context_length":
            # The request was too big for this model, not a model or provider fault.
            # Do not pause it; the coordinator compacts or hands off to a larger window.
            self._model_reasons[model_id] = "the request is larger than this model's context window"
            return {"cooldown": 0, "type": err_type}

        if err_type == "auth":
            if p == "runtimeforce-managed":
                duration = GENERIC_COOLDOWN
                self._model_cooldowns[model_id] = now + duration
                return {"cooldown": duration, "type": "upstream_auth"}
            self.mark_provider_permanent_failure(provider)
            return {"cooldown": 0, "type": "auth", "permanent": True}

        if err_type == "permission":
            # The key works but may not use this model: disable the model until the key changes.
            self._permission_denied_models[model_id] = (
                "your API key has no access to this model (enable it in the provider's console, "
                "or deselect it in Settings → Providers)"
            )
            logger.warning("[Rotation] %s: key has no access to this model; disabled until the key changes.", model_id)
            return {"cooldown": 0, "type": err_type, "permanent": True}

        if err_type == "billing_error":
            # A depleted balance belongs to the provider account, not one model.
            duration = BILLING_COOLDOWN
            self._provider_cooldowns[p] = now + duration
            self._provider_reasons[p] = (
                "the provider account has no usable credits (top up the account or select a free model in Settings → Providers)"
            )
            self._provider_reason_types[p] = "billing_error"
            logger.warning("[Rotation] Provider '%s' has no usable API credits. Paused for %ds.", p, duration)
            self._publish_event_safe("orchestrator.provider_billing_cooldown", provider=p, cooldown=duration)
            return {"cooldown": duration, "type": err_type, "permanent": True}

        if err_type == "quota":
            duration = min(DAILY_QUOTA_MAX_COOLDOWN, hinted) if hinted else DAILY_QUOTA_COOLDOWN
            self._provider_cooldowns[p] = now + duration
            self._provider_reasons[p] = "the provider's daily quota for this key is used up"
            self._provider_reason_types[p] = "quota"
            logger.warning("[Rotation] Provider '%s' quota exhausted; paused for %ds.", p, duration)
            self._publish_event_safe("orchestrator.rate_limited", model_id=model_id, provider=provider, cooldown=duration)
            return {"cooldown": duration, "type": err_type}

        if err_type == "rate_limit":
            duration = (hinted + 1.0) if hinted else self._backoff(model_id, RATE_LIMIT_BASE, MAX_RATE_LIMIT_COOLDOWN)
            self._model_cooldowns[model_id] = now + duration
            self._model_reasons[model_id] = "rate limit reached"
            logger.warning("[Rotation] Rate limit on %s; paused for %.0fs.", model_id, duration)
            self._publish_event_safe("orchestrator.rate_limited", model_id=model_id, provider=provider, cooldown=duration)
            return {"cooldown": duration, "type": "rate_limit"}

        if err_type == "model_specific":
            duration = MODEL_REJECTION_COOLDOWN
            self._model_cooldowns[model_id] = now + duration
            self._model_reasons[model_id] = f"the provider rejected the request: {self.short_error(error)}"
            logger.warning("[Rotation] Model %s rejected the request; paused for %ds (%s).", model_id, duration, err_type)
            self._publish_event_safe("orchestrator.model_blacklisted", model_id=model_id, reason=err_type)
            return {"cooldown": duration, "type": err_type}

        if err_type == "server":
            duration = hinted + 1.0 if hinted else self._backoff(model_id, SERVER_ERROR_BASE, SERVER_ERROR_MAX_COOLDOWN)
            self._model_cooldowns[model_id] = now + duration
            self._model_reasons[model_id] = f"the provider's server failed: {self.short_error(error, 80)}"
            # Several server errors across a provider's models in a short window pause the provider.
            recent = [t for t in self._provider_error_counts.get(p, []) if now - t < PROVIDER_ERROR_WINDOW] + [now]
            self._provider_error_counts[p] = recent
            if len(recent) >= PROVIDER_ERROR_THRESHOLD:
                provider_pause = self._backoff(f"provider:{p}", SERVER_ERROR_BASE, SERVER_ERROR_MAX_COOLDOWN)
                self._provider_cooldowns[p] = now + provider_pause
                self._provider_reasons[p] = "the provider keeps returning server errors"
                self._provider_reason_types[p] = "server"
            return {"cooldown": duration, "type": err_type}

        base, cap, reason = {
            "timeout": (TIMEOUT_BASE, TIMEOUT_MAX_COOLDOWN, "the request timed out"),
            "midstream": (STREAM_DROP_BASE, STREAM_DROP_MAX_COOLDOWN, "the response stream was interrupted"),
            "empty": (STREAM_DROP_BASE, STREAM_DROP_MAX_COOLDOWN, "the model returned an empty answer"),
        }.get(err_type, (GENERIC_BASE, GENERIC_COOLDOWN, f"the last request failed: {self.short_error(error)}"))
        duration = self._backoff(model_id, base, cap)
        self._model_cooldowns[model_id] = now + duration
        self._model_reasons[model_id] = reason
        if err_type == "midstream":
            self._publish_event_safe("orchestrator.stream_dropped", model_id=model_id, provider=provider)
        logger.info("[Rotation] Model %s paused for %.0fs (%s).", model_id, duration, err_type)
        return {"cooldown": duration, "type": err_type}

    def mark_model_failed(self, model_id: str, provider: str, error: str) -> None:
        self.report_failure(model_id, provider, error)

    def is_model_available(self, model_id: str) -> bool:
        if model_id in self._session_blacklisted_models or model_id in self._billing_blacklisted_models:
            return False
        if model_id in self._permission_denied_models:
            return False

        if model_id in self._model_cooldowns:
            if time.time() < self._model_cooldowns[model_id]:
                return False
            del self._model_cooldowns[model_id]

        provider = model_id.split("/", 1)[0] if "/" in model_id else "unknown"
        if provider in self._provider_permanent_failures:
            return False
        if provider in self._provider_cooldowns:
            if time.time() < self._provider_cooldowns[provider]:
                return False
        return True

    def is_provider_available(self, provider: str) -> bool:
        p = (provider or "").lower()
        if p in self._provider_permanent_failures:
            return False
        if p in self._provider_cooldowns and time.time() < self._provider_cooldowns[p]:
            return False
        return True

    def is_provider_degraded(self, provider: str) -> bool:
        return (provider or "").lower() in self._provider_cooldowns

    def _publish_event_safe(self, event_name: str, **kwargs) -> None:
        if not self._event_bus:
            return
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._event_bus.publish(event_name, **kwargs))
        except RuntimeError:
            logger.debug(f"[Rotation] No running event loop to publish '{event_name}'")

    @staticmethod
    def short_error(error: str, limit: int = 160) -> str:
        """Extract the provider's message from a LiteLLM error string."""
        import re

        text = str(error or "").strip()
        match = re.search(r'"message"\s*:\s*"((?:[^"\\]|\\.)*)"', text)
        if match:
            text = match.group(1)
        text = " ".join(text.replace("\\n", " ").split())
        return text if len(text) <= limit else text[: limit - 1] + "…"

    def unavailability_reason(self, model_id: str) -> Optional[str]:
        """Explain why a model is unavailable right now, or None if it is available."""
        now = time.time()
        provider = model_id.split("/", 1)[0].lower() if "/" in model_id else "unknown"
        if provider in self._provider_permanent_failures:
            return "the API key was rejected (update it in Settings → Providers)"
        if model_id in self._billing_blacklisted_models:
            return "the provider account has no usable credits"
        if model_id in self._permission_denied_models:
            return self._permission_denied_models[model_id]
        until = self._provider_cooldowns.get(provider, 0)
        if until > now:
            reason = self._provider_reasons.get(provider, "provider paused after errors")
            if self._provider_reason_types.get(provider) == "billing_error":
                return reason  # waiting does not help; the message says what to do
            return f"{reason}; retry in {self._format_wait(until - now)}"
        until = self._model_cooldowns.get(model_id, 0)
        if until > now:
            reason = self._model_reasons.get(model_id, "paused after an error")
            return f"{reason}; retry in {self._format_wait(until - now)}"
        return None

    @staticmethod
    def _format_wait(seconds: float) -> str:
        seconds = max(1, int(seconds))
        if seconds < 120:
            return f"{seconds}s"
        if seconds < 7200:
            return f"{seconds // 60} min"
        return f"{seconds // 3600} h {seconds % 3600 // 60} min"

    def mark_provider_permanent_failure(self, provider: str) -> None:
        p = (provider or "").lower()
        if p not in self._provider_permanent_failures:
            self._provider_permanent_failures.add(p)
            logger.warning(f"[Rotation] Provider '{p}' marked PERMANENTLY failed (auth)")
            self._publish_event_safe("rotation.provider_permanent_failure", provider=p)

    def mark_provider_cooldown(self, provider: str, duration: float) -> None:
        p = (provider or "").lower()
        self._provider_cooldowns[p] = time.time() + duration
        logger.info(f"[Rotation] Provider cooldown: {p} for {duration}s")

    def get_available_models(self, all_models: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        available = [m for m in all_models if self.is_model_available(m.get("model_id", ""))]
        by_provider: Dict[str, List[Dict[str, Any]]] = {}
        for m in available:
            p = m.get("provider", "unknown")
            by_provider.setdefault(p, []).append(m)
        providers = list(by_provider.keys())
        if len(providers) <= 1:
            return available
        result = []
        max_len = max(len(lst) for lst in by_provider.values())
        for i in range(max_len):
            for p in providers:
                if i < len(by_provider[p]):
                    result.append(by_provider[p][i])
        return result

    def get_status(self) -> Dict[str, Any]:
        now = time.time()
        return {
            "model_cooldowns": {
                k: max(0, int(v - now)) for k, v in self._model_cooldowns.items() if v > now
            },
            "provider_cooldowns": {
                k: max(0, int(v - now)) for k, v in self._provider_cooldowns.items() if v > now
            },
            "permanent_failures": list(self._provider_permanent_failures),
            "permission_denied_models": dict(self._permission_denied_models),
            "provider_reasons": dict(self._provider_reasons),
            "blacklisted_models": list(self._session_blacklisted_models),
            "billing_blacklisted_models": list(self._billing_blacklisted_models)
        }
