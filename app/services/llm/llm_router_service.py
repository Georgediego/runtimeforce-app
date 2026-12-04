"""
LLM Router Service — Validated 2026 Production Matrix with Gemini 3.1 Preview / 2.5 Flash Support.
"""
import logging
import re
from typing import List, Dict, Any, Optional
from app.core.interfaces.rotation_service_interface import IRotationService
from app.services.llm.llm_registry_service import LLMRegistryService, ModelMetadata

logger = logging.getLogger("runtimeforce.service.llm.router")

NON_TEXT_CAPABILITIES = {"audio", "speech", "image_generation", "video", "music", "moderation", "embedding"}

AUTOSELECT_MATRIX: Dict[str, List[str]] = {
    "groq": [
        "llama-3.3-70b-versatile",
        "llama-3.1-8b-instant",
        "qwen-2.5-coder-32b",
        "mixtral-8x7b-32768"
    ],
    "gemini": [
        "gemini-2.5-flash",
        "gemini-2.0-flash",
        "gemini-3.1-pro-preview",
        "gemini-1.5-flash",
        "gemini-1.5-pro"
    ],
    "cerebras": [
        "llama3.1-8b",
        "llama3.3-70b",
        "llama3.1-70b"
    ],
    "sambanova": [
        "Meta-Llama-3.1-8B-Instruct",
        "Qwen2.5-Coder-32B-Instruct"
    ],
    "openrouter": [
        "google/gemini-2.0-flash-exp:free",
        "meta-llama/llama-3.3-70b-instruct:free",
        "qwen/qwen-2.5-coder-32b-instruct:free",
        "mistralai/mistral-small-24b-instruct-2501:free",
        "anthropic/claude-3.5-sonnet",
        "openai/gpt-4o",
        "deepseek/deepseek-chat"
    ],
    "openai": [
        "gpt-4o",
        "gpt-4o-mini",
        "o1-mini"
    ],
    "anthropic": [
        "claude-3-5-sonnet-20241022",
        "claude-3-5-haiku-20241022",
        "claude-3-opus-20240229"
    ],
    "deepseek": [
        "deepseek-chat",
        "deepseek-coder"
    ],
    "xai": [
        "grok-2-1212",
        "grok-2-vision-1212",
        "grok-beta"
    ],
    "ollama": [
        "qwen2.5-coder:latest",
        "qwen2.5-coder:7b",
        "llama3.1:latest",
        "llama3.2:latest",
        "deepseek-r1:latest"
    ],
    "lm_studio": []
}

class LLMRouterService:
    def __init__(self, registry_service: LLMRegistryService, rotation_service: Optional[IRotationService] = None):
        self.registry = registry_service
        self.rotation_service = rotation_service

    @staticmethod
    def is_text_model(model: Any) -> bool:
        mid = (getattr(model, "id", None) or str(model) or "").lower()
        caps = set(getattr(model, "capabilities", []) or [])
        if NON_TEXT_CAPABILITIES.intersection(caps):
            return False
            
        blacklisted_substrings = [
            "whisper", "transcribe", "transcription", "diarize", "tts", "dall-e", "dalle",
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
            (100, ("gemini-3", "gemini-2.5-pro", "gpt-oss-120b", "gpt-4.1", "o3", "o1", "claude-3.7", "claude-sonnet-4", "deepseek-r1", "deepseek-reasoner", "qwen3-235b", "grok-3")),
            (92, ("llama-3.3-70b", "llama3.3-70b", "qwen2.5-72b", "qwen-2.5-72b", "qwen3-", "gemini-2.5-flash", "gpt-4o", "claude-3.5-sonnet", "mistral-large", "command-r-plus")),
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
        if tier in ("free", "local") or model_id.endswith(":free"):
            return True
        if str(model.provider or "").lower() == "openrouter":
            pricing = model.pricing or {}
            try:
                return float(pricing.get("input", 1) or 0) == 0 and float(pricing.get("output", 1) or 0) == 0
            except (TypeError, ValueError):
                return False
        return False

    def autoselect_models_for_provider(self, provider_id: str) -> List[str]:
        """Enable only a small set of strong, cost-conscious models for a provider."""
        provider = provider_id.lower().strip()
        available = self.registry.get_available_models(provider_filter=provider)
        obsolete_markers = (
            "gemini-1.5", "gemini-2.0", "llama-3.1-8b", "llama3.1-8b",
            "gpt-3.5", "mixtral-8x7b", "claude-3-opus-20240229",
            "o1-mini", "allam-2-7b",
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
        required_capability: str = "chat_completion"
    ) -> List[str]:
        strategy_clean = (strategy or "auto").strip().lower()

        if strategy_clean == "manual":
            # MANUAL + auto means use the normal automatic candidate ranking.
            # A concrete MANUAL selection remains strictly locked with no fallback.
            if not model_lock or model_lock.strip().lower() in ("auto", "none", ""):
                logger.info("[LLMRouter] MANUAL selector is auto; using automatic model routing.")
                strategy_clean = "auto"
            else:
                if enabled_models is not None and model_lock not in enabled_models:
                    raise ValueError(f"Selected model '{model_lock}' is not enabled in Settings -> Providers.")
                logger.info(f"[LLMRouter] MANUAL strategy active: locked strictly to '{model_lock}'")
                return [model_lock]

        all_models = self.registry.get_available_models(required_capability=required_capability)
        candidates = []
        enabled_set = set(enabled_models) if enabled_models is not None else None
        prompt_tokens_est = len(user_prompt) // 4 if user_prompt else 0

        for m in all_models:
            if not self.is_text_model(m):
                continue
            if enabled_set is not None and m.id not in enabled_set:
                continue
            if self.rotation_service and not self.rotation_service.is_model_available(m.id):
                continue
            if self.rotation_service and not self.rotation_service.is_provider_available(m.provider):
                continue
            has_key = (m.provider in provider_keys or m.provider == "local" or m.tier == "local")
            if not has_key:
                continue

            if m.context_window > 0 and prompt_tokens_est > 0 and m.context_window < prompt_tokens_est:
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
        needs_code = strategy_clean == "coding" or bool(re.search(
            r"code|coding|program|repository|repo|file|build|test|debug|deploy|"
            r"код|программ|репозитор|файл|создай|исправ|собери|протестир|отлад|разработ",
            prompt_lower,
        ))
        needs_long_context = len(user_prompt or "") >= 6000 or bool(re.search(
            r"long context|large document|entire codebase|whole project|длинн.{0,15}контекст|больш.{0,15}(?:документ|проект|текст)",
            prompt_lower,
        ))

        if strategy_clean == "coding":
            candidates.sort(key=lambda m: (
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
            fit = 0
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
            return (-fit, -quality, -smart_score, 0 if is_free else 1, -context_score)

        candidates.sort(key=router_score)
        return [m.id for m in candidates]
