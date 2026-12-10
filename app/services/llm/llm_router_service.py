"""
LLM Router Service — task-aware routing constrained to user-enabled models.
"""
from app.services.memory.token_estimator import estimate_tokens
import logging
import re
import time
from typing import List, Dict, Any, Optional
from app.core.interfaces.rotation_service_interface import IRotationService
from app.services.llm.llm_registry_service import LLMRegistryService, ModelMetadata, classify_model_tier, tier_exclusion_reason

logger = logging.getLogger("runtimeforce.service.llm.router")

NON_TEXT_CAPABILITIES = {"audio", "speech", "image_generation", "video", "music", "moderation", "embedding"}

class LLMRouterService:
    def __init__(self, registry_service: LLMRegistryService, rotation_service: Optional[IRotationService] = None):
        self.registry = registry_service
        self.rotation_service = rotation_service
        self.last_route_exclusions: Dict[str, str] = {}

    @staticmethod
    def is_text_model(model: Any) -> bool:
        mid = (getattr(model, "id", None) or str(model) or "").lower()
        caps = set(getattr(model, "capabilities", []) or [])
        if NON_TEXT_CAPABILITIES.intersection(caps):
            return False
            
        blacklisted_substrings = [
            "whisper", "transcribe", "transcription", "diarize", "tts", "orpheus", "canopylabs", "dall-e", "dalle",
            "embedding", "embed", "audio", "speech", "realtime", "guard", "moderation",
            "music", "video", "gpt-image", "sora", "sdxl", "stable-diffusion",
            ":batch", "customtools", "robotics", "bidi"
        ]
        return not any(kw in mid for kw in blacklisted_substrings)

    @staticmethod
    def model_quality_score(model: ModelMetadata) -> int:
        """Conservative model-family prior; observed telemetry can refine it later."""
        model_id = f"{model.id} {model.name}".lower()
        ranked_families = (
            (100, ("gemini-3", "gemini-2.5-pro", "gpt-oss-120b", "gpt-4.1", "o3", "o1", "claude-3.7", "claude-3-7", "claude-sonnet-4", "deepseek-r1", "deepseek-reasoner", "qwen3-235b", "grok-3")),
            (92, ("llama-3.3-70b", "llama3.3-70b", "qwen2.5-72b", "qwen-2.5-72b", "qwen3-", "gemini-2.5-flash", "gpt-4o", "claude-3.5-sonnet", "claude-3-5-sonnet", "mistral-large", "command-r-plus")),
            (82, ("qwen-2.5-coder-32b", "qwen2.5-coder-32b", "qwen2.5-32b", "deepseek-v3", "gpt-4o-mini", "claude-3.5-haiku")),
            (68, ("70b", "72b", "120b", "235b", "32b", "27b", "24b")),
            (52, ("14b", "13b", "8x7b")),
        )
        for score, markers in ranked_families:
            if any(marker in model_id for marker in markers):
                return score
        if re.search(r"(?:^|[-_/])(?:8b|7b|3b|1\.5b)(?:[-_:/.]|$)", model_id):
            return 30
        return 45

    @staticmethod
    def _is_free_model(model: ModelMetadata) -> bool:
        model_id = str(model.id or "").lower()
        tier = str(model.tier or "").lower()
        return classify_model_tier(model) == "free"

    def autoselect_models_for_provider(self, provider_id: str) -> List[str]:
        """Enable only a small set of strong, cost-conscious models for a provider."""
        provider = provider_id.lower().strip()
        available = self.registry.get_available_models(provider_filter=provider)
        obsolete_markers = (
            "gemini-1.5", "gemini-2.0", "llama-3.1-8b", "llama3.1-8b",
            "gpt-3.5", "mixtral-8x7b", "claude-3-opus-20240229",
            "o1-mini", "o1-pro", "gpt-4.5", "claude-3-opus", "claude-opus", "allam-2-7b",
        )
        ranked = []
        for model in available:
            if not self.is_text_model(model):
                continue
            model_id = str(model.id or "").lower()
            if any(marker in model_id for marker in obsolete_markers):
                continue
            quality = self.model_quality_score(model)
            if quality < 55:
                continue
            free = self._is_free_model(model)
            pricing = model.pricing or {}
            try:
                input_cost = float(pricing.get("input", 0) or 0)
                output_cost = float(pricing.get("output", 0) or 0)
            except (TypeError, ValueError):
                input_cost, output_cost = 0.0, 0.0
            # OpenRouter reports USD per token. Leave unusually expensive models
            # available for manual selection, but do not auto-enable them.
            if provider == "openrouter" and not free and (input_cost > 0.00002 or output_cost > 0.00008):
                continue
            ranked.append((model.id, free, quality, int(model.context_window or 0), input_cost + output_cost))
        ranked.sort(key=lambda item: (
            0 if item[1] else 1,
            -item[2],
            -item[3],
            item[4],
            item[0].lower(),
        ))
        return [item[0] for item in ranked[:3]]

    def build_route(
        self,
        strategy: str,
        model_lock: Optional[str],
        plan: str,
        provider_keys: Dict[str, str],
        scores: Dict[str, Dict[str, Any]],
        user_prompt: str = "",
        enabled_models: Optional[List[str]] = None,
        required_capability: str = "chat_completion",
        preferred_capabilities: Optional[List[str]] = None,
        task_type: Optional[str] = None,
        allowed_model_tiers: Optional[List[str]] = None,
        profile: Optional[Any] = None,
        request_plan: Optional[Any] = None,
    ) -> List[str]:
        route_started = time.perf_counter()
        strategy_clean = (strategy or "auto").strip().lower()

        if strategy_clean == "manual":
            # MANUAL + auto means use the normal automatic candidate ranking.
            # A concrete MANUAL selection remains strictly locked with no fallback.
            if not model_lock or model_lock.strip().lower() in ("auto", "none", ""):
                logger.info("[LLMRouter] MANUAL selector is auto; using automatic model routing.")
                strategy_clean = "auto"
            else:
                if not self.is_text_model(model_lock):
                    raise ValueError(f"Selected model '{model_lock}' is not a supported text-generation model.")
                if enabled_models is not None and model_lock not in enabled_models:
                    raise ValueError(f"Selected model '{model_lock}' is not enabled in Settings -> Providers.")
                if allowed_model_tiers is not None:
                    allowed_tiers = {str(t).lower() for t in allowed_model_tiers}
                    selected_metadata = self.registry.get_model(model_lock)
                    selected_tier = classify_model_tier(selected_metadata) if selected_metadata else "unknown"
                    if selected_tier not in allowed_tiers:
                        raise ValueError(f"Selected model '{model_lock}' is excluded by the active model tier filters.")
                logger.info(f"[LLMRouter] MANUAL strategy active: locked strictly to '{model_lock}'")
                return [model_lock]

        all_models = self.registry.get_available_models(required_capability=required_capability)
        candidates = []
        enabled_set = set(enabled_models) if enabled_models is not None else None
        # Why each selected model was left out of this route (model_id -> reason).
        # Read by the coordinator right after build_route to explain failures.
        exclusions: Dict[str, str] = {}
        self.last_route_exclusions = exclusions
        if enabled_set is not None:
            available_ids = {m.id for m in all_models}
            for model_id in enabled_set - available_ids:
                exclusions[model_id] = (
                    "does not support images, which this task needs" if required_capability == "vision"
                    else "is not in the model catalog (refresh models in Settings → Providers)"
                )
        if strategy_clean == "local":
            allowed_tiers = {"local"}
        else:
            allowed_tiers = (
                {str(t).strip().lower() for t in allowed_model_tiers if str(t).strip()}
                if allowed_model_tiers is not None else {"free", "pro", "local"}
            )
            allowed_tiers.intersection_update({"free", "pro", "local"})
            if not allowed_tiers:
                raise ValueError("No model tiers are enabled. Select Free, Pro, or Local.")
        prompt_tokens_est = estimate_tokens(user_prompt) if user_prompt else 0
        preferred = {
            str(capability).strip().lower()
            for capability in (preferred_capabilities or [])
            if str(capability).strip()
        }
        task_defaults = {
            "workspace_management": {"code", "reasoning", "tool_use"},
            "coding": {"code", "reasoning"},
            "software_analysis": {"reasoning", "code"},
            "architecture": {"reasoning", "code"},
            "ui_design": {"code"},
            "research": {"reasoning"},
            "writing": {"text"},
        }
        preferred.update(task_defaults.get(str(task_type or "").lower(), set()))

        def capability_fit(model: ModelMetadata) -> int:
            model_capabilities = set(model.capabilities or [])
            score = sum(3 for capability in preferred if capability in model_capabilities)
            if "tool_use" in preferred and getattr(model, "supports_function_calling", False):
                score += 5
            return score

        for m in all_models:
            if enabled_set is not None and m.id not in enabled_set:
                continue
            if not self.is_text_model(m):
                exclusions[m.id] = "is not a text-generation model"
                continue
            model_tier = classify_model_tier(m)
            if model_tier not in allowed_tiers:
                exclusions[m.id] = tier_exclusion_reason(model_tier)
                continue
            if self.rotation_service and (
                not self.rotation_service.is_model_available(m.id)
                or not self.rotation_service.is_provider_available(m.provider)
            ):
                reason_fn = getattr(self.rotation_service, "unavailability_reason", None)
                exclusions[m.id] = (reason_fn(m.id) if callable(reason_fn) else None) or "temporarily paused after an error"
                continue
            configured_providers = {
                str(provider).strip().lower()
                for provider, value in (provider_keys or {}).items()
                if value and str(value).strip()
            }
            provider_id = str(m.provider or "").strip().lower()
            has_key = (
                provider_id in configured_providers
                or provider_id == "local"
                or classify_model_tier(m) == "local"
            )
            if not has_key:
                exclusions[m.id] = "has no API key (add one in Settings → Providers)"
                continue

            # R7.5: the whole request (system, tools, prompt, attachments, output
            # reserve; memory and history can shrink) must fit, not just the prompt.
            needed = int(getattr(request_plan, "minimum", 0) or 0) or prompt_tokens_est
            if m.context_window > 0 and needed > 0 and m.context_window < needed:
                exclusions[m.id] = f"context window is too small for this request (needs ~{needed} tokens)"
                continue

            candidates.append(m)

        if not candidates:
            raise ValueError(f"No enabled models available for strategy '{strategy_clean}'. Please select models in Settings -> Providers.")



        if strategy_clean == "local":
            local_candidates = [
                m for m in candidates 
                if getattr(m, "tier", "") == "local" or getattr(m, "provider", "") == "local" or str(getattr(m, "id", "")).startswith("local/")
            ]
            if not local_candidates:
                raise ValueError("No enabled local models available. Please enable local models in Settings -> Providers.")
            return [m.id for m in local_candidates]

        prompt_lower = (user_prompt or "").lower()
        needs_reasoning = bool(re.search(
            r"reason|reasoning|logic|mathemat|architecture|architect|debug|analy[sz]|"
            r"рассуж|логик|математ|архитектур|сложн|отлад|проанализ",
            prompt_lower,
        ))
        needs_code = strategy_clean in ("coding", "atm") or bool(re.search(
            r"code|coding|program|repository|repo|file|build|test|debug|deploy|"
            r"код|программ|репозитор|файл|создай|исправ|собери|протестир|отлад|разработ",
            prompt_lower,
        ))
        needs_long_context = len(user_prompt or "") >= 6000 or bool(re.search(
            r"long context|large document|entire codebase|whole project|длинн.{0,15}контекст|больш.{0,15}(?:документ|проект|текст)",
            prompt_lower,
        ))

        quality_bar = int(getattr(profile, "quality_bar", 0) or 0)
        sensitive = getattr(profile, "privacy", "normal") == "sensitive"
        tracker = getattr(self, "quota_tracker", None)
        planned = int(getattr(request_plan, "total", 0) or 0)

        def demote(m: ModelMetadata) -> tuple:
            """Soft rules: never exclude, only order (R2 failover stays the safety net)."""
            no_headroom = 0
            if tracker is not None and planned:
                try:
                    no_headroom = 0 if tracker.headroom(str(m.provider or "").lower(), m.id, planned)["ok"] else 1
                except Exception:
                    no_headroom = 0
            below_bar = 1 if quality_bar and self.model_quality_score(m) < quality_bar else 0
            not_local = 1 if sensitive and classify_model_tier(m) != "local" else 0
            return (no_headroom, not_local, below_bar)

        if strategy_clean in ("coding", "atm"):
            candidates.sort(key=lambda m: (
                *demote(m),
                -capability_fit(m),
                0 if "code" in (m.capabilities or []) else 1,
                -self.model_quality_score(m),
                -int(m.context_window or 0),
            ))
            return [m.id for m in candidates]

        def router_score(m: ModelMetadata):
            capabilities = set(m.capabilities or [])
            model_id = m.id.lower()
            supports_reasoning = "reasoning" in capabilities or any(marker in model_id for marker in (
                "deepseek-r1", "deepseek-reasoner", "gemini-2.5", "gemini-3",
                "gpt-oss", "o1", "o3", "qwen3", "grok-3",
            ))
            fit = capability_fit(m)
            if needs_reasoning:
                fit += 3 if supports_reasoning else -1
            if needs_code:
                fit += 2 if "code" in capabilities else 0
            if needs_long_context:
                fit += 2 if int(m.context_window or 0) >= 128000 else 0
            quality = self.model_quality_score(m)
            smart_score = float(scores.get(m.id, {}).get("total", 50.0))
            is_free = self._is_free_model(m)
            context_score = int(m.context_window or 0)
            if not needs_long_context:
                context_score = min(context_score, 128000)
            return (*demote(m), -fit, -quality, -smart_score, 0 if is_free else 1, -context_score)

        candidates.sort(key=router_score)
        self.last_route_ms = round((time.perf_counter() - route_started) * 1000, 2)
        return [m.id for m in candidates]
