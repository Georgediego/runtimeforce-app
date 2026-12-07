"""Manual mode model list: the Free filter must show Gemini, Groq and OpenRouter ':free' models.

Regression (2026-12-08): discovery tags Gemini and Groq models with tier "unknown";
the router treats those providers as free, but the UI hid every "unknown" model,
so Manual + Free showed an empty list.
"""
import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.api.http import model_http_router
from app.services.llm.llm_registry_service import LLMRegistryService, ModelMetadata
from app.services.llm.llm_rotation_service import LLMRotationService

ROOT = Path(__file__).resolve().parents[1]


def _m(model_id, provider, tier):
    return ModelMetadata(id=model_id, provider=provider, name=model_id.split("/", 1)[1], context_window=128000,
                         max_output_tokens=4096, capabilities=["chat_completion"], tier=tier)


CATALOG = [
    _m("gemini/gemini-2.5-flash", "gemini", "unknown"),
    _m("groq/openai/gpt-oss-120b", "groq", "unknown"),
    _m("openrouter/deepseek/deepseek-chat-v3:free", "openrouter", "free"),
    _m("openrouter/openai/gpt-4o", "openrouter", "standard"),
    _m("openai/gpt-4o", "openai", "pro"),
]


class Keys:
    def get_all_provider_keys(self, user_id):
        return {}


class Discovery:
    def __init__(self, errors):
        self.last_errors = errors

    async def discover_all(self, keys):
        return None


class Router:
    def __init__(self, rotation):
        self.rotation_service = rotation


def _list(monkeypatch, errors=None, rotation=None):
    registry = LLMRegistryService()
    registry._models.clear()
    for model in CATALOG:
        registry.register_model(model)
    rotation = rotation or LLMRotationService()
    monkeypatch.setattr(model_http_router, "get_llm_router", lambda: Router(rotation))
    monkeypatch.setattr(model_http_router.AESCryptoService, "decrypt", staticmethod(lambda value: value))

    class KeysWith(Keys):
        def get_all_provider_keys(self, user_id):
            return {"gemini": "k", "groq": "k", "openrouter": "k"}

    return asyncio.run(model_http_router.list_models(
        user_id="u", registry=registry, discovery=Discovery(errors or {}), keys_repo=KeysWith(),
    ))


def test_api_returns_the_router_tier_for_free_providers(monkeypatch):
    data = _list(monkeypatch)
    tiers = {m["id"]: m["tier"] for models in data["models"].values() for m in models}
    assert tiers["gemini/gemini-2.5-flash"] == "free"
    assert tiers["groq/openai/gpt-oss-120b"] == "free"
    assert tiers["openrouter/deepseek/deepseek-chat-v3:free"] == "free"
    assert tiers["openrouter/openai/gpt-4o"] == "pro"
    assert tiers["openai/gpt-4o"] == "pro"


def test_api_reports_why_a_provider_has_no_usable_models(monkeypatch):
    rotation = LLMRotationService()
    rotation.report_failure("openrouter/openai/gpt-4o", "openrouter", "402 requires more credits")
    data = _list(monkeypatch, errors={"gemini": "the API key was rejected; update it in Settings → Providers"},
                 rotation=rotation)
    assert data["provider_status"]["gemini"].startswith("the API key was rejected")
    assert "no usable credits" in data["provider_status"]["openrouter"]
    model = next(m for m in data["models"]["openrouter"] if m["id"] == "openrouter/openai/gpt-4o")
    assert "no usable credits" in model["unavailable_reason"]


def test_discovery_records_http_errors(monkeypatch):
    import httpx
    from app.services.llm.llm_discovery_service import LLMDiscoveryService

    class Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None):
            return httpx.Response(402, request=httpx.Request("GET", url))

    monkeypatch.setattr("app.services.llm.llm_discovery_service.httpx.AsyncClient", Client)
    discovery = LLMDiscoveryService(LLMRegistryService())
    asyncio.run(discovery.discover_provider("openrouter", "sk-or-test"))
    assert "no credits" in discovery.last_errors["openrouter"]


NODE_HARNESS = r"""
import { orchestratorUIController as ui } from "./components/orchestrator_ui.js";
const store = {};
globalThis.localStorage = { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); } };
const catalog = JSON.parse(process.argv[2]);
const models = Object.entries(catalog.models).flatMap(([p, list]) => list.map((m) => ({ ...m, provider: p })));
ui._features = { local_byok: true, local_models: true, full_pro_byok: false };
store.rf_filter_tier_pro = "false";
store.rf_filter_tier_local = "false";
const shown = (await ui._filterModelsByTier(models)).map((m) => m.id);
const selected = new Set(["gemini/gemini-2.5-flash", "openrouter/openai/gpt-4o", "groq/llama-x"]);
const reasons = ui._emptyManualListReasons(models, selected, { ...catalog, providers_with_keys: ["gemini", "openrouter"] });
const noneSelected = ui._emptyManualListReasons(models, new Set(), catalog);
console.log(JSON.stringify({ shown, reasons, noneSelected }));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_ui_free_filter_shows_free_models_and_explains_empty_lists(monkeypatch, tmp_path):
    data = _list(monkeypatch)
    data["provider_status"] = {"openrouter": "the provider account has no usable credits"}
    js = tmp_path / "js"
    (js / "components").mkdir(parents=True)
    (js / "core").mkdir()
    shutil.copy(ROOT / "app/static/js/components/orchestrator_ui.js", js / "components/orchestrator_ui.js")
    (js / "core/api_http_client.js").write_text("export const modelsApi = {}, keysApi = {}, billingApi = {};")
    (js / "components/toast_ui_controller.js").write_text("export const showToast = () => {};")
    (js / "core/event_bus.js").write_text("export const eventBus = { on() {}, emit() {} };")
    (js / "package.json").write_text('{"type": "module"}')
    (js / "harness.js").write_text(NODE_HARNESS)
    result = subprocess.run(["node", str(js / "harness.js"), json.dumps(data)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert sorted(out["shown"]) == [
        "gemini/gemini-2.5-flash", "groq/openai/gpt-oss-120b", "openrouter/deepseek/deepseek-chat-v3:free",
    ]
    reasons = " | ".join(out["reasons"])
    assert "openrouter/openai/gpt-4o: hidden because it is a pro model and the pro filter is off" in reasons
    assert "groq: no API key" in reasons
    assert "openrouter: the provider account has no usable credits" in reasons
    assert out["noneSelected"][0].startswith("No models are selected")
