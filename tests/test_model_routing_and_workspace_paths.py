import asyncio
import pytest

from app.services.agent.role_router_service import RoleRouterService
from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator
from app.services.llm.llm_discovery_service import LLMDiscoveryService
from app.services.llm.llm_registry_service import LLMRegistryService, ModelMetadata, classify_model_tier
from app.services.llm.llm_router_service import LLMRouterService
from app.services.workspace.workspace_local_driver import WorkspaceLocalDriver


def test_auto_select_prefers_strong_free_models_and_skips_weak_legacy_models():
    registry = LLMRegistryService()
    registry.clear_provider_models("groq")
    registry.register_model(ModelMetadata(
        id="groq/llama-3.3-70b-versatile", provider="groq",
        name="llama-3.3-70b-versatile", context_window=128000,
        tier="free", capabilities=["chat_completion", "code", "reasoning"],
    ))
    registry.register_model(ModelMetadata(
        id="groq/qwen-2.5-coder-32b", provider="groq",
        name="qwen-2.5-coder-32b", context_window=32768,
        tier="free", capabilities=["chat_completion", "code"],
    ))
    registry.register_model(ModelMetadata(
        id="groq/llama-3.1-8b-instant", provider="groq",
        name="llama-3.1-8b-instant", context_window=128000,
        tier="free", capabilities=["chat_completion", "code"],
    ))

    selected = LLMRouterService(registry).autoselect_models_for_provider("groq")

    assert selected == [
        "groq/llama-3.3-70b-versatile",
        "groq/qwen-2.5-coder-32b",
    ]


def test_auto_route_never_uses_models_outside_the_enabled_pool():
    registry = LLMRegistryService()
    registry.clear_provider_models("groq")
    registry.register_model(ModelMetadata(
        id="groq/llama-3.3-70b-versatile", provider="groq",
        name="llama-3.3-70b-versatile", context_window=128000,
        tier="free", capabilities=["chat_completion", "code", "reasoning"],
    ))
    registry.register_model(ModelMetadata(
        id="groq/qwen-2.5-coder-32b", provider="groq",
        name="qwen-2.5-coder-32b", context_window=32768,
        tier="free", capabilities=["chat_completion", "code"],
    ))
    router = LLMRouterService(registry)

    routed = router.build_route(
        strategy="auto", model_lock=None, plan="free",
        provider_keys={"groq": "configured"}, scores={},
        user_prompt="Fix this Python code", enabled_models=["groq/qwen-2.5-coder-32b"],
    )

    assert routed == ["groq/qwen-2.5-coder-32b"]


def test_manual_lock_must_be_enabled_in_settings():
    registry = LLMRegistryService()
    registry.clear_provider_models("groq")
    registry.register_model(ModelMetadata(
        id="groq/llama-3.3-70b-versatile", provider="groq",
        name="llama-3.3-70b-versatile", tier="free",
    ))
    router = LLMRouterService(registry)

    with pytest.raises(ValueError, match="not enabled"):
        router.build_route(
            strategy="manual", model_lock="groq/llama-3.3-70b-versatile",
            plan="free", provider_keys={"groq": "configured"}, scores={},
            enabled_models=[],
        )


def test_discovery_marks_groq_allam_as_not_supporting_tool_calls():
    registry = LLMRegistryService()
    discovery = LLMDiscoveryService(registry)
    discovery._parse_openai("groq", {
        "data": [
            {"id": "allam-2-7b"},
            {"id": "llama-3.3-70b-versatile"},
        ]
    })

    assert registry.get_model("groq/allam-2-7b").supports_function_calling is False
    assert registry.get_model("groq/llama-3.3-70b-versatile").supports_function_calling is True


def test_strict_whitelist_intersects_frontend_and_saved_settings():
    class FakeRepo:
        def get_all_selected_models(self, user_id):
            return {"groq": ["groq/model-a", "groq/model-b"]}

    coordinator = object.__new__(AgentLoopCoordinator)
    coordinator._provider_keys_repo = FakeRepo()

    assert coordinator._resolve_strict_whitelist(
        ["groq/model-a", "groq/model-c"], "user-1"
    ) == ["groq/model-a"]
    assert coordinator._resolve_strict_whitelist(None, "user-1") == [
        "groq/model-a", "groq/model-b"
    ]
    assert coordinator._resolve_strict_whitelist([], "user-1") == []

    class EmptyRepo:
        def get_all_selected_models(self, user_id):
            return {}

    coordinator._provider_keys_repo = EmptyRepo()
    assert coordinator._resolve_strict_whitelist(None, "user-1") == []


def test_workspace_alias_maps_to_project_root_and_still_blocks_traversal(tmp_path):
    driver = WorkspaceLocalDriver(str(tmp_path))

    assert driver._resolve("/workspace/index.html") == str(tmp_path / "index.html")
    assert driver._resolve("/workspace") == str(tmp_path)

    with pytest.raises(PermissionError):
        driver._resolve("/workspace/../../etc/passwd")


def test_role_router_classifies_workspace_operations_and_general_tasks():
    router = RoleRouterService()

    workspace = asyncio.run(router.classify_and_route(
        "Перемести все PDF-файлы в папку Documents и переименуй их по дате"
    ))
    assert workspace["role"] == "Operator"
    assert workspace["task_type"] == "workspace_management"
    assert "tool_use" in workspace["suggested_capabilities"]
    assert workspace["requires_tool_calling"] is True

    writing = asyncio.run(router.classify_and_route("Напиши короткое письмо клиенту"))
    assert writing["role"] == "Writer"
    assert writing["task_type"] == "writing"

    general = asyncio.run(router.classify_and_route("Объясни, как работает DNS"))
    assert general["role"] == "Engineer"
    assert general["task_type"] == "general"


def test_workspace_file_operations_are_advertised_in_auto_mode():
    manifest = [
        {"function": {"name": name}}
        for name in (
            "execute_command", "read_workspace_file", "write_workspace_file",
            "scan_workspace", "search_grep", "apply_code_patch",
            "git_status", "git_diff", "git_commit", "git_log",
        )
    ]
    selected = AgentLoopCoordinator._select_tools_for_request(
        manifest,
        "Перемести документы в папку Archive и переименуй их",
        "AUTO",
        workspace_task=True,
        desktop_task=False,
    )
    names = {item["function"]["name"] for item in selected}
    assert {
        "execute_command", "read_workspace_file", "write_workspace_file",
        "scan_workspace", "search_grep", "apply_code_patch",
    } <= names
    assert "git_commit" not in names


def test_provider_rate_limit_errors_are_classified_for_cross_provider_fallback():
    assert AgentLoopCoordinator._is_provider_rate_limit_error(
        'litellm.RateLimitError: GroqException - rate limit reached for input tokens per minute'
    ) is True
    assert AgentLoopCoordinator._is_provider_rate_limit_error(
        '{"error":{"message":"Limit 7000, Used 4038, Requested 4359 (ITPM)"}}'
    ) is True
    assert AgentLoopCoordinator._is_provider_rate_limit_error(
        "Invalid API key"
    ) is False


def test_russian_execute_followups_resume_the_previous_task():
    assert AgentLoopCoordinator._is_short_followup_request("Выполняй") is True
    assert AgentLoopCoordinator._is_resume_followup_request("Выполняй") is True
    assert AgentLoopCoordinator._is_resume_followup_request("Приступай") is True


def test_filesystem_requests_never_trigger_desktop_control():
    assert AgentLoopCoordinator._is_desktop_interaction_request(
        "Создай папку SK и помести туда файлы на грузинском языке"
    ) is False
    assert AgentLoopCoordinator._is_desktop_interaction_request(
        "Выполняй: создай папку SK и перемести туда файлы"
    ) is False
    assert AgentLoopCoordinator._is_desktop_interaction_request(
        "Сделай снимок экрана и покажи рабочий стол"
    ) is True
    assert AgentLoopCoordinator._is_desktop_interaction_request(
        "Нажми кнопку в открытом приложении"
    ) is True


def test_desktop_tool_selection_does_not_force_screenshot_for_app_launch():
    manifest = [
        {"function": {"name": name}}
        for name in (
            "desktop_control_status", "desktop_screenshot", "desktop_windows",
            "desktop_launch", "desktop_click", "desktop_type",
        )
    ]
    selected = AgentLoopCoordinator._select_tools_for_request(
        manifest, "Запусти приложение Calculator", "AUTO",
        workspace_task=False, desktop_task=True,
    )
    names = {item["function"]["name"] for item in selected}
    assert "desktop_launch" in names
    assert "desktop_screenshot" not in names
    assert "desktop_windows" not in names


def test_workspace_task_routing_prefers_enabled_tool_capable_models():
    registry = LLMRegistryService()
    registry.clear_provider_models("groq")
    llama_model = LLMRegistryService().get_model("groq/llama-3.3-70b-versatile")
    llama_model.tier = "free"
    coder_model = LLMRegistryService().get_model("groq/qwen-2.5-coder-32b")
    coder_model.tier = "free"
    registry.register_model(llama_model)
    registry.register_model(coder_model)
    registry.get_model("groq/qwen-2.5-coder-32b").supports_function_calling = False
    router = LLMRouterService(registry)

    routed = router.build_route(
        strategy="auto", model_lock=None, plan="free",
        provider_keys={"groq": "configured"}, scores={},
        user_prompt="Move project files into folders",
        enabled_models=[
            "groq/llama-3.3-70b-versatile",
            "groq/qwen-2.5-coder-32b",
        ],
        preferred_capabilities=["code", "reasoning", "tool_use"],
        task_type="workspace_management",
    )

    assert routed[0] == "groq/llama-3.3-70b-versatile"


def test_groq_discovery_excludes_orpheus_speech_models():
    registry = LLMRegistryService()
    discovery = LLMDiscoveryService(registry)

    discovery._parse_openai("groq", {
        "data": [
            {"id": "llama-3.3-70b-versatile"},
            {"id": "canopylabs/orpheus-v1-english"},
        ]
    })

    assert registry.get_model("groq/llama-3.3-70b-versatile") is not None
    assert registry.get_model("groq/canopylabs/orpheus-v1-english") is None


def test_router_rejects_orpheus_even_if_it_is_manually_selected():
    registry = LLMRegistryService()
    router = LLMRouterService(registry)

    with pytest.raises(ValueError, match="supported text-generation"):
        router.build_route(
            strategy="manual",
            model_lock="groq/canopylabs/orpheus-v1-english",
            plan="free",
            provider_keys={"groq": "configured"},
            scores={},
            enabled_models=["groq/canopylabs/orpheus-v1-english"],
        )



def test_free_provider_tier_classification_and_openrouter_explicit_free_marker():
    groq_model = ModelMetadata(
        id="groq/llama-3.3-70b-versatile", provider="groq",
        name="llama-3.3-70b-versatile", tier="unknown",
    )
    gemini_model = ModelMetadata(
        id="gemini/gemini-3.1-pro-preview", provider="gemini",
        name="gemini-3.1-pro-preview", tier="unknown",
    )
    free_openrouter = ModelMetadata(
        id="openrouter/vendor/model:free", provider="openrouter",
        name="vendor/model:free", tier="free",
    )
    local_model = ModelMetadata(
        id="ollama/qwen3:8b", provider="ollama",
        name="qwen3:8b", tier="local",
    )

    assert classify_model_tier(groq_model) == "free"
    assert classify_model_tier(gemini_model) == "free"
    assert classify_model_tier(free_openrouter) == "free"
    assert classify_model_tier(local_model) == "local"


def test_auto_routes_unknown_metadata_from_free_providers_as_free():
    registry = LLMRegistryService()
    registry.clear_all()
    registry.register_model(ModelMetadata(
        id="gemini/gemini-2.5-flash", provider="gemini",
        name="Gemini Flash", tier="unknown",
    ))
    registry.register_model(ModelMetadata(
        id="groq/llama-3.3-70b-versatile", provider="groq",
        name="Llama 3.3 70B", tier="unknown",
    ))
    router = LLMRouterService(registry)

    routed = router.build_route(
        strategy="auto", model_lock=None, plan="free",
        provider_keys={"gemini": "configured", "groq": "configured"},
        scores={}, enabled_models=[
            "gemini/gemini-2.5-flash",
            "groq/llama-3.3-70b-versatile",
        ],
        allowed_model_tiers=["free"],
    )

    assert set(routed) == {
        "gemini/gemini-2.5-flash",
        "groq/llama-3.3-70b-versatile",
    }


def test_router_enforces_tier_filters_for_auto_and_atm():
    registry = LLMRegistryService()
    registry.clear_all()
    registry.register_model(ModelMetadata(
        id="openrouter/vendor/free-model:free", provider="openrouter",
        name="free-model", tier="free",
    ))
    registry.register_model(ModelMetadata(
        id="openai/gpt-paid", provider="openai",
        name="gpt-paid", tier="pro",
    ))
    registry.register_model(ModelMetadata(
        id="ollama/qwen3:8b", provider="ollama",
        name="qwen3:8b", tier="local",
    ))
    router = LLMRouterService(registry)

    for mode in ("auto", "coding"):
        routed = router.build_route(
            strategy=mode, model_lock=None, plan="pro",
            provider_keys={"openrouter": "key", "openai": "key", "ollama": "http://localhost:11434"},
            scores={}, enabled_models=[
                "openrouter/vendor/free-model:free", "openai/gpt-paid", "ollama/qwen3:8b"
            ],
            allowed_model_tiers=["free"],
        )
        assert routed == ["openrouter/vendor/free-model:free"]

    with pytest.raises(ValueError, match="No model tiers are enabled"):
        router.build_route(
            strategy="auto", model_lock=None, plan="pro",
            provider_keys={"openai": "key"}, scores={},
            enabled_models=["openai/gpt-paid"], allowed_model_tiers=[],
        )



def test_local_mode_is_local_only_even_when_tier_filters_are_disabled():
    registry = LLMRegistryService()
    registry.clear_all()
    registry.register_model(ModelMetadata(
        id="ollama/qwen3:8b", provider="ollama",
        name="qwen3:8b", tier="local",
    ))
    registry.register_model(ModelMetadata(
        id="openai/gpt-paid", provider="openai",
        name="gpt-paid", tier="pro",
    ))
    routed = LLMRouterService(registry).build_route(
        strategy="local", model_lock=None, plan="pro",
        provider_keys={"ollama": "http://localhost:11434", "openai": "key"},
        scores={}, enabled_models=["ollama/qwen3:8b", "openai/gpt-paid"],
        allowed_model_tiers=[],
    )
    assert routed == ["ollama/qwen3:8b"]

def test_auto_route_respects_free_only_tier_filter():
    registry = LLMRegistryService()
    registry.clear_provider_models("groq")
    registry.clear_provider_models("openrouter")
    registry.register_model(ModelMetadata(
        id="groq/free-model", provider="groq", name="Free model",
        context_window=32000, tier="free",
        capabilities=["chat_completion", "code", "text"],
    ))
    registry.register_model(ModelMetadata(
        id="openrouter/anthropic/paid-model", provider="openrouter", name="Paid model",
        context_window=128000, tier="pro",
        capabilities=["chat_completion", "code", "text", "reasoning"],
    ))

    routed = LLMRouterService(registry).build_route(
        strategy="auto",
        model_lock=None,
        plan="free",
        provider_keys={"groq": "configured", "openrouter": "configured"},
        scores={},
        user_prompt="Explain this code",
        allowed_model_tiers=["free"],
    )

    assert routed == ["groq/free-model"]

