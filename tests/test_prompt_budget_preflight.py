from types import SimpleNamespace

from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator


class _Registry:
    def __init__(self, metadata):
        self.metadata = metadata

    def get_model(self, model_id):
        return self.metadata.get(model_id)


class _Router:
    def __init__(self, metadata):
        self.registry = _Registry(metadata)


def _coordinator(model_id="groq/test-model", context_window=0, max_input_tokens=7000):
    metadata = SimpleNamespace(
        context_window=context_window,
        max_output_tokens=4096,
        max_input_tokens=max_input_tokens,
    )
    instance = AgentLoopCoordinator.__new__(AgentLoopCoordinator)
    instance._llm_router = _Router({model_id: metadata})
    instance._model_request_limits = {}
    return instance


def test_coordinator_initializes_model_cooldown_state():
    coordinator = AgentLoopCoordinator(orchestrator_service=object())
    assert coordinator._cooldown_models == {}


def test_groq_request_budget_is_below_observed_tpm_limit():
    coordinator = _coordinator()
    assert coordinator._request_limit_for_model("groq/test-model", "groq") == 7000


def test_preflight_counts_tool_schemas_as_part_of_full_request():
    coordinator = _coordinator()
    messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "task"}]
    without_tools = coordinator._estimate_request_tokens(messages, [])
    with_tools = coordinator._estimate_request_tokens(
        messages, [{"type": "function", "function": {"name": "large_tool", "description": "x" * 5000}}]
    )
    assert with_tools > without_tools


def test_compaction_removes_old_chat_history_but_preserves_active_task_and_tool_results():
    coordinator = _coordinator(max_input_tokens=700)
    messages = [
        {"role": "system", "content": "system rules"},
        {"role": "user", "content": "old task " + ("x" * 3000)},
        {"role": "assistant", "content": "old answer " + ("y" * 3000)},
        {"role": "user", "content": "current task"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "tool-1", "type": "function", "function": {"name": "scan_workspace", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "tool-1", "content": "current tool result"},
    ]
    prepared, estimate, limit, removed = coordinator._prepare_messages_for_model(
        messages, "groq/test-model", "groq", []
    )
    assert removed == 2
    assert estimate <= limit
    assert prepared[0]["role"] == "system"
    assert any(m.get("content") == "current task" for m in prepared)
    assert any(m.get("role") == "tool" and m.get("content") == "current tool result" for m in prepared)


def test_oversized_active_prompt_is_not_silently_truncated():
    coordinator = _coordinator(max_input_tokens=1200)
    messages = [
        {"role": "system", "content": "system rules"},
        {"role": "user", "content": "current task " + ("important " * 2000)},
    ]
    prepared, estimate, limit, removed = coordinator._prepare_messages_for_model(
        messages, "groq/test-model", "groq", []
    )
    assert estimate > limit
    assert removed == 0
    assert prepared[-1]["content"] == messages[-1]["content"]


def test_preflight_compacts_oversized_current_tool_output_and_preserves_edges():
    coordinator = _coordinator(max_input_tokens=1200)
    long_result = "RESULT-START " + ("middle-data " * 3000) + " RESULT-END"
    messages = [
        {"role": "system", "content": "system rules"},
        {"role": "user", "content": "current task"},
        {"role": "tool", "tool_call_id": "current-tool", "content": long_result},
    ]
    prepared, estimate, limit, removed = coordinator._prepare_messages_for_model(
        messages, "groq/test-model", "groq", []
    )
    compacted = prepared[-1]["content"]
    assert estimate <= limit
    assert removed >= 1
    assert "RESULT-START" in compacted
    assert "RESULT-END" in compacted
    assert len(compacted) < 1300



def test_context_compaction_reduces_many_small_tool_results():
    coordinator = _coordinator(max_input_tokens=5000)
    messages = [
        {"role": "system", "content": "Core rules"},
        {"role": "user", "content": "Create app and verify it"},
        *[
            {"role": "tool", "tool_call_id": f"tool-{i}", "content": f"RESULT-{i}-START " + ("output " * 1200) + f" RESULT-{i}-END"}
            for i in range(5)
        ],
    ]
    prepared, estimate, limit, removed = coordinator._prepare_messages_for_model(
        messages, "groq/test-model", "groq", []
    )
    assert estimate <= limit - max(1024, int(limit * 0.15))
    assert removed >= 1
    assert any("Earlier tool result compacted" in str(item.get("content")) for item in prepared)


def test_groq_tpm_error_limit_is_parsed_for_future_preflight():
    limit, requested = AgentLoopCoordinator._reported_request_limit(
        'Request too large for model: Limit 8000, Requested 11649'
    )
    assert limit == 8000
    assert requested == 11649


def test_prompt_estimate_uses_conservative_non_english_budget():
    messages = [{"role": "user", "content": "Создание видео демонстраций " * 100}]
    estimate = AgentLoopCoordinator._estimate_request_tokens(messages, [])
    serialized_length = len(__import__("json").dumps(
        {"messages": messages, "tools": []}, ensure_ascii=False, separators=(",", ":")
    ))
    assert estimate >= int(serialized_length / 2.2)


def test_output_budget_reserves_capacity_within_provider_request_limit():
    coordinator = _coordinator(max_input_tokens=7000)
    assert coordinator._output_budget_for_request("groq/test-model", 6000, 7000) == 1000
    assert coordinator._output_budget_for_request("groq/test-model", 6600, 7000) == 0


def test_tool_catalog_is_reduced_for_normal_coding_and_git_is_opt_in():
    manifest = [
        {"function": {"name": name}}
        for name in (
            "execute_command", "read_workspace_file", "write_workspace_file",
            "scan_workspace", "search_grep", "apply_code_patch",
            "git_status", "git_diff", "git_commit", "git_log",
            "desktop_screenshot",
        )
    ]
    selected = AgentLoopCoordinator._select_tools_for_request(
        manifest, "Исправь ошибку в коде", "CODING", True, False
    )
    names = {item["function"]["name"] for item in selected}
    assert "execute_command" in names
    assert "apply_code_patch" in names
    assert "git_status" not in names
    assert "desktop_screenshot" not in names

    git_selected = AgentLoopCoordinator._select_tools_for_request(
        manifest, "Сделай git commit", "CODING", True, False
    )
    git_names = {item["function"]["name"] for item in git_selected}
    assert {"git_status", "git_diff", "git_commit", "git_log"} <= git_names


def test_prompt_preflight_drops_optional_memory_context_before_rejecting():
    coordinator = _coordinator(max_input_tokens=700)
    messages = [
        {
            "role": "system",
            "content": "Core runtime rules.\n\n### KNOWLEDGE GRAPH & DECISION MEMORY:\n"
                       + ("old memory context " * 500),
        },
        {"role": "user", "content": "Current task"},
    ]
    prepared, estimate, limit, removed = coordinator._prepare_messages_for_model(
        messages, "groq/test-model", "groq", []
    )
    assert estimate <= limit
    assert removed >= 1
    assert "KNOWLEDGE GRAPH & DECISION MEMORY" not in prepared[0]["content"]
    assert prepared[-1]["content"] == "Current task"

def test_desktop_task_does_not_receive_workspace_or_git_tool_schemas():
    manifest = [
        {"function": {"name": name}}
        for name in (
            "execute_command", "read_workspace_file", "write_workspace_file",
            "scan_workspace", "search_grep", "apply_code_patch",
            "git_status", "git_diff", "git_commit", "git_log",
            "desktop_control_status", "desktop_screenshot", "desktop_windows",
            "desktop_launch", "desktop_record_start", "desktop_record_stop",
            "desktop_record_status",
        )
    ]
    selected = AgentLoopCoordinator._select_tools_for_request(
        manifest, "Создай видео демонстрацию: открой RuntimeForce IDE и запиши экран",
        "AUTO", True, True,
    )
    names = {item["function"]["name"] for item in selected}
    assert names == {
        "desktop_control_status", "desktop_screenshot", "desktop_windows",
        "desktop_launch", "desktop_record_start", "desktop_record_stop",
        "desktop_record_status",
    }


def test_prompt_compaction_reserves_minimum_output_tokens():
    coordinator = _coordinator(max_input_tokens=24000)
    messages = [
        {
            "role": "system",
            "content": "Core rules.\n\n### KNOWLEDGE GRAPH & DECISION MEMORY:\n"
                       + ("memory " * 19500),
        },
        {"role": "user", "content": "current task"},
    ]
    initial_estimate = coordinator._estimate_request_tokens(messages, [])
    assert 24000 - max(1024, int(24000 * 0.15)) < initial_estimate <= 24000
    prepared, estimate, limit, removed = coordinator._prepare_messages_for_model(
        messages, "groq/test-model", "groq", []
    )
    assert limit == 24000
    assert estimate <= limit - max(1024, int(limit * 0.15))
    assert removed >= 1
    assert "KNOWLEDGE GRAPH & DECISION MEMORY" not in prepared[0]["content"]

def test_context_limit_errors_are_recoverable_handoffs():
    assert AgentLoopCoordinator._is_context_limit_error(
        "Prompt exceeds model request budget: estimated 6595 input tokens, limit 7000"
    )
    assert AgentLoopCoordinator._is_context_limit_error(
        "maximum context length exceeded"
    )
    assert not AgentLoopCoordinator._is_context_limit_error(
        "Invalid API key"
    )


def test_tool_schema_compaction_preserves_names_and_parameters():
    tools = [{
        "type": "function",
        "function": {
            "name": "execute_command",
            "description": "A very long description " * 100,
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Run a command " * 100}
                },
                "required": ["command"],
            },
        },
    }]
    compact = AgentLoopCoordinator._compact_tool_schemas(tools)
    function = compact[0]["function"]
    assert function["name"] == "execute_command"
    assert "command" in function["parameters"]["properties"]
    assert function["parameters"]["required"] == ["command"]
    assert len(function["description"]) < len(tools[0]["function"]["description"])
    assert "description" not in function["parameters"]["properties"]["command"]
