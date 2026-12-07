from app.core.security.entitlements import chat_strategy_feature, feature_enabled, tool_feature_key, provider_feature_key


def test_chat_strategy_maps_to_admin_feature_keys():
    assert chat_strategy_feature("auto") == "auto"
    assert chat_strategy_feature("manual") == "manual"
    assert chat_strategy_feature("coding") == "atm"
    assert chat_strategy_feature("atm") == "atm"
    assert chat_strategy_feature("local") == "local_models"


def test_unknown_chat_strategy_is_not_granted():
    assert chat_strategy_feature("unknown-mode") is None


def test_feature_requires_server_verified_explicit_true():
    assert feature_enabled({"valid": True, "features": {"git": True}}, "git")
    assert not feature_enabled({"valid": False, "features": {"git": True}}, "git")
    assert not feature_enabled({"valid": True, "features": {"git": False}}, "git")
    assert not feature_enabled({"valid": True, "features": {}}, "git")
    assert not feature_enabled({"valid": True, "features": {"git": 1}}, "git")

def test_agent_tools_map_to_plan_features():
    assert tool_feature_key("execute_command") == "terminal"
    assert tool_feature_key("write_workspace_file") == "editor"
    assert tool_feature_key("apply_code_patch") == "editor"
    assert tool_feature_key("git_commit") == "git"
    assert tool_feature_key("unknown_tool") is None

def test_provider_access_uses_separate_local_free_and_full_pro_byok_flags():
    assert provider_feature_key("ollama") == "local_models"
    assert provider_feature_key("lm_studio") == "local_models"
    assert provider_feature_key("gemini") == "local_byok"
    assert provider_feature_key("openrouter") == "local_byok"
    assert provider_feature_key("groq") == "local_byok"
    assert provider_feature_key("sambanova") == "full_pro_byok"
    assert provider_feature_key("cerebras") == "full_pro_byok"
    assert provider_feature_key("openai") == "full_pro_byok"
    assert provider_feature_key("anthropic") == "full_pro_byok"
    assert provider_feature_key("deepseek") == "full_pro_byok"
    assert provider_feature_key("xai") == "full_pro_byok"


def test_custom_admin_defined_features_are_enforced_without_a_static_allowlist():
    assert feature_enabled(
        {"valid": True, "features": {"custom_export": True}},
        "custom_export",
    )
    assert not feature_enabled(
        {"valid": True, "features": {"custom_export": False}},
        "custom_export",
    )


def test_every_agent_tool_has_a_plan_feature_mapping_or_local_permission():
    from app.tools.tool_registry_manifest import AGENT_TOOLS_MANIFEST

    local_permission_tools = {
        "desktop_control_status", "desktop_screenshot", "desktop_click",
        "desktop_move", "desktop_type", "desktop_keypress", "desktop_scroll",
        "desktop_windows", "desktop_launch", "desktop_record_start",
        "desktop_record_stop", "desktop_record_status",
    }
    for entry in AGENT_TOOLS_MANIFEST:
        tool_name = entry["function"]["name"]
        if tool_name in local_permission_tools:
            assert tool_feature_key(tool_name) is None
        else:
            assert tool_feature_key(tool_name), f"Missing plan feature mapping for {tool_name}"


def test_desktop_tools_use_explicit_local_approval_not_atm_entitlement():
    desktop_tools = (
        "desktop_control_status", "desktop_screenshot", "desktop_click",
        "desktop_move", "desktop_type", "desktop_keypress", "desktop_scroll",
        "desktop_windows", "desktop_launch", "desktop_record_start",
        "desktop_record_stop", "desktop_record_status",
    )
    for tool_name in desktop_tools:
        assert tool_feature_key(tool_name) is None


def test_plan_limits_support_unlimited_and_fail_closed():
    from app.core.security.entitlements import limit_reached

    assert limit_reached(1, 1) is True
    assert limit_reached(5, 4) is False
    assert limit_reached(-1, 10_000) is False  # -1 = unlimited (Enterprise)
    assert limit_reached(0, 0) is True  # 0 = not included
    assert limit_reached(None, 0) is True  # missing limits never grant access
    assert limit_reached("bogus", 0) is True


def test_project_service_still_enforces_finite_project_limits():
    from app.services.project.project_service import ProjectService

    class Repo:
        def list_projects(self, user_id):
            return [{"id": str(i)} for i in range(50)]

        def create_project(self, **kwargs):
            return True

        def get_project(self, project_id, user_id):
            return {"id": project_id}

    service = ProjectService.__new__(ProjectService)
    service.repo = Repo()
    service.workspace_repo = None
    blocked = ProjectService.create_project(service, "u", {"name": "x"}, plan="studio", max_projects=20)
    assert blocked.get("status") == "limit_reached"
