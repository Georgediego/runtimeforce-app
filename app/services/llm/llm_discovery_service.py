"""
Service for discovering models via external Provider APIs with strict Free-Tier & Chat-only whitelisting.
"""
import logging
import asyncio
import httpx
from typing import List, Dict, Any, Optional
from app.services.llm.llm_registry_service import ModelMetadata, LLMRegistryService

logger = logging.getLogger("runtimeforce.service.llm.discovery")

class DiscoveryError(Exception):
    pass

NO_TOOL_CALLING_MODEL_MARKERS = {
    "groq": ("allam-2-7b",),
}

NON_CHAT_MODEL_MARKERS = (
    "whisper", "transcribe", "transcription", "diarize", "audio", "tts", "orpheus", "canopylabs",
    "realtime", "embedding", "moderation", "dall-e", "gpt-image", "sora",
)


PROVIDER_DISCOVERY = {
    "groq": {
        "url": "https://api.groq.com/openai/v1/models",
        "headers": lambda k: {"Authorization": f"Bearer {k}"},
        "parser": "openai",
    },
    "openrouter": {
        "url": "https://openrouter.ai/api/v1/models",
        "headers": lambda k: {"Authorization": f"Bearer {k}"},
        "parser": "openrouter",
    },
    "sambanova": {
        "url": "https://api.sambanova.ai/v1/models",
        "headers": lambda k: {"Authorization": f"Bearer {k}"},
        "parser": "openai",
    },
    "cerebras": {
        "url": "https://api.cerebras.ai/v1/models",
        "headers": lambda k: {"Authorization": f"Bearer {k}"},
        "parser": "openai",
    },
    "gemini": {
        "url": "https://generativelanguage.googleapis.com/v1beta/models",
        "headers": lambda k: {"x-goog-api-key": k},
        "parser": "gemini",
    },
    "openai": {
        "url": "https://api.openai.com/v1/models",
        "headers": lambda k: {"Authorization": f"Bearer {k}"},
        "parser": "openai",
    },
    "anthropic": {
        "url": "https://api.anthropic.com/v1/models",
        "headers": lambda k: {"x-api-key": k, "anthropic-version": "2023-06-01"},
        "parser": "anthropic",
    },
    "deepseek": {
        "url": "https://api.deepseek.com/v1/models",
        "headers": lambda k: {"Authorization": f"Bearer {k}"},
        "parser": "openai",
    },
    "xai": {
        "url": "https://api.x.ai/v1/models",
        "headers": lambda k: {"Authorization": f"Bearer {k}"},
        "parser": "openai",
    },
}

FALLBACK_XAI_MODELS = ["grok-2-1212", "grok-2-vision-1212", "grok-beta"]

class LLMDiscoveryService:
    def __init__(self, registry_service: LLMRegistryService):
        self.registry = registry_service
        # provider -> why its model list could not be refreshed (shown in the UI).
        self.last_errors: Dict[str, str] = {}

    async def discover_local_provider(self, base_url: str, provider_name: str = "local") -> Dict[str, Any]:
        clean_url = base_url.rstrip("/")
        p_name = (provider_name or "local").lower().strip()
        
        async with httpx.AsyncClient(timeout=3.0) as client:
            try:
                resp = await client.get(f"{clean_url}/api/tags")
                if resp.status_code == 200:
                    data = resp.json()
                    if "models" in data:
                        parsed = self._parse_ollama_format(data["models"], p_name)
                        for m in parsed:
                            meta = ModelMetadata(
                                id=m["id"], provider=p_name, name=m["name"],
                                context_window=m["context_window"], max_output_tokens=m["max_output_tokens"],
                                tier="local", capabilities=m["capabilities"],
                                description=m["description"], supports_function_calling=True
                            )
                            self.registry.register_model(meta)
                        return {"type": "ollama_compatible", "models": parsed}
            except Exception:
                pass

            try:
                resp = await client.get(f"{clean_url}/v1/models")
                if resp.status_code == 200:
                    data = resp.json()
                    if "data" in data:
                        parsed = self._parse_openai_format(data["data"], p_name)
                        for m in parsed:
                            meta = ModelMetadata(
                                id=m["id"], provider=p_name, name=m["name"],
                                context_window=m["context_window"], max_output_tokens=m["max_output_tokens"],
                                tier="local", capabilities=m["capabilities"],
                                description=m["description"], supports_function_calling=True
                            )
                            self.registry.register_model(meta)
                        return {"type": "openai_compatible", "models": parsed}
            except Exception:
                pass

        raise DiscoveryError(f"Could not detect local LLM provider at {base_url}")

    def _parse_ollama_format(self, models: list, provider_name: str) -> List[Dict[str, Any]]:
        result = []
        for model in models:
            name = model.get("name")
            if not name:
                continue
            details = model.get("details", {}) or {}
            caps = ["chat_completion", "text", "code"]
            display_name = name.split(":")[0]
            model_id = f"{provider_name}/{name}" if not name.startswith(f"{provider_name}/") else name
            result.append({
                "id": model_id,
                "name": display_name,
                "tier": "local",
                "context_window": details.get("context_length", 8192) or 8192,
                "max_output_tokens": 4096,
                "pricing": {"input": 0.0, "output": 0.0},
                "capabilities": caps,
                "description": f"Local model ({details.get('parameter_size', 'unknown')})"
            })
        return result

    def _parse_openai_format(self, models: list, provider_name: str) -> List[Dict[str, Any]]:
        result = []
        for model in models:
            model_id = model.get("id")
            if not model_id or ":batch" in model_id.lower():
                continue
            full_id = f"{provider_name}/{model_id}" if not model_id.startswith(f"{provider_name}/") else model_id
            result.append({
                "id": full_id,
                "name": model_id,
                "tier": "local",
                "context_window": 8192,
                "max_output_tokens": 4096,
                "pricing": {"input": 0.0, "output": 0.0},
                "capabilities": ["chat_completion", "text", "code"],
                "description": "Local OpenAI-compatible model"
            })
        return result

    async def discover_provider(self, provider: str, api_key: str):
        if api_key and (api_key.startswith("http://") or api_key.startswith("https://") or provider in ("ollama", "lm_studio")):
            try:
                await self.discover_local_provider(api_key, provider_name=provider)
                return
            except Exception as e:
                logger.debug(f"Background local scan skipped for {provider}: {e}")
                return

        discovery = PROVIDER_DISCOVERY.get(provider)
        if not discovery or not api_key or not api_key.strip():
            if provider == "xai" and api_key and api_key.strip():
                self._register_xai_fallbacks()
            return

        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                headers = discovery["headers"](api_key)
                resp = await client.get(discovery["url"], headers=headers)

                if resp.status_code != 200:
                    logger.warning(f"[Discovery] Provider '{provider}' returned HTTP {resp.status_code}.")
                    self.last_errors[provider] = (
                        "the API key was rejected; update it in Settings → Providers" if resp.status_code in (401, 403)
                        else "the provider account has no credits; top it up or use free models" if resp.status_code == 402
                        else "the provider rate-limited the model list request; retry shortly" if resp.status_code == 429
                        else f"the provider returned HTTP {resp.status_code} for its model list"
                    )
                    if provider == "xai":
                        self._register_xai_fallbacks()
                    return

                data = resp.json()

                # Parse into a temporary registry first. A successful HTTP response
                # can still contain an empty/invalid catalog; never erase the last
                # known-good provider models until replacement models are available.
                staged_registry = LLMRegistryService()
                # Exclude preseeded fallback entries from the staged API result.
                staged_registry._models.clear()
                staged_discovery = LLMDiscoveryService(staged_registry)
                parser_name = discovery["parser"]
                if parser_name == "openai":
                    staged_discovery._parse_openai(provider, data)
                elif parser_name == "openrouter":
                    staged_discovery._parse_openrouter(provider, data)
                elif parser_name == "gemini":
                    staged_discovery._parse_gemini(provider, data)
                elif parser_name == "anthropic":
                    staged_discovery._parse_anthropic(provider, data)

                discovered_models = staged_registry.get_available_models(provider_filter=provider)
                if not discovered_models:
                    logger.warning(
                        "[Discovery] Provider '%s' returned no usable chat models; "
                        "keeping the last known-good catalog.",
                        provider,
                    )
                    return

                self.registry.clear_provider_models(provider)
                for model in discovered_models:
                    self.registry.register_model(model)
                self.last_errors.pop(provider, None)

        except Exception as e:
            logger.warning(f"Discovery check for {provider} encountered non-critical error: {e}")
            self.last_errors[provider] = "the provider could not be reached to list its models"
            if provider == "xai":
                self._register_xai_fallbacks()

    def _register_xai_fallbacks(self):
        self.registry.clear_provider_models("xai")
        for mid in FALLBACK_XAI_MODELS:
            model_id = f"xai/{mid}"
            caps = ["chat_completion", "text", "code", "reasoning"]
            meta = ModelMetadata(
                id=model_id, provider="xai", name=mid,
                context_window=128000, max_output_tokens=8192,
                tier="standard", capabilities=caps,
                supports_function_calling=True,
                description="xAI Grok model"
            )
            self.registry.register_model(meta)

    def _parse_openai(self, provider: str, data: dict):
        for item in data.get("data", []):
            mid = item.get("id", "")
            if not mid or ":batch" in mid.lower():
                continue
            
            mid_lower = mid.lower()

            # /v1/models also returns audio, transcription, image and other
            # non-chat endpoints. Do not expose them as chat-completion models.
            if any(marker in mid_lower for marker in NON_CHAT_MODEL_MARKERS):
                continue

            # OpenAI has deprecated the o3-mini model family; do not route new chats to it.
            if provider == "openai" and mid_lower.startswith("o3-mini"):
                continue

            model_id = mid if mid.startswith(f"{provider}/") else f"{provider}/{mid}"
            caps = ["chat_completion", "text", "code"]
            if any(x in mid_lower for x in [
                "reason", "think", "r1", "o1", "o3", "70b", "gpt-oss",
                "qwen3", "gemini-2.5", "gemini-3", "grok-3",
            ]):
                caps.append("reasoning")

            reported_context = (
                item.get("context_window") or item.get("context_length")
                or item.get("max_context_length") or 0
            )
            reported_input = item.get("max_input_tokens") or item.get("input_token_limit")
            # Groq model metadata does not consistently expose TPM limits.
            safe_input = int(reported_input) if reported_input else (7000 if provider == "groq" else None)
            meta = ModelMetadata(
                id=model_id, provider=provider, name=mid,
                context_window=int(reported_context or 0),
                max_input_tokens=safe_input,
                tier=("pro" if provider in {"openai", "anthropic", "deepseek", "xai", "sambanova", "cerebras"} else "unknown"),
                capabilities=caps,
                supports_function_calling=bool(
                    item.get("supports_function_calling")
                    if item.get("supports_function_calling") is not None
                    else (
                        "tools" in (item.get("supported_parameters") or [])
                        if isinstance(item.get("supported_parameters"), list)
                        else not any(marker in mid_lower for marker in NO_TOOL_CALLING_MODEL_MARKERS.get(provider, ()))
                    )
                )
            )
            self.registry.register_model(meta)

    def _parse_openrouter(self, provider: str, data: dict):
        for item in data.get("data", []):
            mid = item.get("id", "")
            if not mid or ":batch" in mid.lower():
                continue
            model_id = mid if mid.startswith(f"{provider}/") else f"{provider}/{mid}"
            pricing = item.get("pricing", {}) or {}
            inp = float(pricing.get("prompt", 0) or 0)
            out = float(pricing.get("completion", 0) or 0)
            is_free = (inp == 0 and out == 0) or ":free" in mid.lower()
            
            desc = (item.get("description") or "").lower()
            ml = mid.lower()

            if any(bad in ml for bad in ["audio", "image", "tts", "whisper", "video"]):
                continue

            caps = ["chat_completion", "text", "code"]
            if any(x in ml or x in desc for x in ["reason", "think"]):
                caps.append("reasoning")

            meta = ModelMetadata(
                id=model_id, provider=provider, name=mid,
                context_window=item.get("context_length", 0) or 0,
                pricing={"input": inp * 1000, "output": out * 1000},
                capabilities=caps,
                tier="free" if is_free else "standard",
                description=(item.get("description") or "")[:200],
                supports_function_calling=True
            )
            self.registry.register_model(meta)

    def _parse_gemini(self, provider: str, data: dict):
        unstable_markers = [
            "customtools", "preview", "image", "robotics", "live", 
            "audio", "embed", "tuning", "aqa", "vision", "bidi", "exp-", "3."
        ]

        for item in data.get("models", []):
            name = item.get("name", "")
            if not name or ":batch" in name.lower():
                continue
            mid = name.replace("models/", "")
            mid_lower = mid.lower()
            
            if any(marker in mid_lower for marker in unstable_markers):
                if "gemini-2.0-flash-exp" not in mid_lower:
                    continue

            methods = item.get("supportedGenerationMethods", [])
            if "generateContent" not in methods:
                continue
            model_id = mid if mid.startswith(f"{provider}/") else f"{provider}/{mid}"
            
            caps = ["chat_completion", "text", "code"]
            if "pro" in mid_lower or "2.5" in mid_lower:
                caps.append("reasoning")
            if any(marker in mid_lower for marker in ("gemini-1.5", "gemini-2.0", "gemini-2.5")):
                caps.append("vision")

            meta = ModelMetadata(
                id=model_id, provider=provider, name=mid,
                context_window=item.get("inputTokenLimit", 1000000),
                max_output_tokens=item.get("outputTokenLimit", 8192),
                tier="unknown", capabilities=caps,
                supports_function_calling=True
            )
            self.registry.register_model(meta)

    def _parse_anthropic(self, provider: str, data: dict):
        for item in data.get("data", []):
            mid = item.get("id", "")
            if not mid or ":batch" in mid.lower():
                continue
            model_id = mid if mid.startswith(f"{provider}/") else f"{provider}/{mid}"
            caps = ["chat_completion", "text", "reasoning", "code"]
            meta = ModelMetadata(
                id=model_id, provider=provider, name=mid,
                context_window=200000, max_output_tokens=8192,
                tier="pro", capabilities=caps,
                supports_function_calling=True
            )
            self.registry.register_model(meta)

    async def discover_all(self, provider_keys: Dict[str, str]):
        keys_copy = dict(provider_keys or {})
        if "ollama" not in keys_copy or not keys_copy["ollama"]:
            keys_copy["ollama"] = "http://localhost:11434"
        if "lm_studio" not in keys_copy or not keys_copy["lm_studio"]:
            keys_copy["lm_studio"] = "http://localhost:1234"

        tasks = [
            self.discover_provider(p, k)
            for p, k in keys_copy.items() if k and str(k).strip()
        ]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
