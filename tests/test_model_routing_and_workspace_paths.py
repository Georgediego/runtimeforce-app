import pytest

from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator
from app.services.llm.llm_discovery_service import LLMDiscoveryService
from app.services.llm.llm_registry_service import LLMRegistryService, ModelMetadata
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
