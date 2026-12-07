from types import SimpleNamespace

from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator
from app.services.llm.llm_orchestrator_service import LLMOrchestratorService


def test_streaming_tool_delta_preserves_vertex_signature_metadata():
    signature = "opaque-google-thought-signature"
    delta = SimpleNamespace(
        provider_specific_fields={"thought_signature": signature},
        extra_content={"google": {"thought_signature": signature}},
        thought_signature=None,
    )
    normalized = {"id": "call_123", "name": "read_workspace_file", "arguments": ""}
    LLMOrchestratorService._preserve_tool_call_metadata(normalized, delta)

    assert normalized["provider_specific_fields"]["thought_signature"] == signature
    assert normalized["extra_content"]["google"]["thought_signature"] == signature


def test_assistant_tool_history_replays_vertex_signature_metadata_unchanged():
    signature = "opaque-google-thought-signature"
    call = {
        "id": "call_123",
        "name": "read_workspace_file",
        "arguments": {"path": "README.md"},
        "provider_specific_fields": {"thought_signature": signature},
        "extra_content": {"google": {"thought_signature": signature}},
    }

    formatted = AgentLoopCoordinator._format_tool_call_for_history(call, "fallback")

    assert formatted["id"] == "call_123"
    assert formatted["function"]["name"] == "read_workspace_file"
    assert formatted["provider_specific_fields"]["thought_signature"] == signature
    assert formatted["extra_content"]["google"]["thought_signature"] == signature


def test_direct_vertex_signature_is_stored_in_litellm_provider_fields():
    signature = "opaque-google-thought-signature"
    delta = SimpleNamespace(
        provider_specific_fields=None,
        extra_content=None,
        thought_signature=signature,
    )
    normalized = {}
    LLMOrchestratorService._preserve_tool_call_metadata(normalized, delta)

    assert normalized == {"provider_specific_fields": {"thought_signature": signature}}



def test_failed_candidate_stream_is_discarded_before_provider_fallback():
    partial_chunks = [
        {"status": "streaming", "content": "Incomplete answer "},
        {"status": "streaming", "content": "from failed provider"},
    ]

    text, committed = AgentLoopCoordinator._resolve_candidate_stream_output(
        partial_chunks, discard=True
    )

    assert text == ""
    assert committed == []


def test_successful_candidate_stream_is_committed_as_one_complete_answer():
    chunks = [
        {"status": "streaming", "content": "Complete "},
        {"status": "streaming", "content": "answer"},
    ]

    text, committed = AgentLoopCoordinator._resolve_candidate_stream_output(
        chunks, discard=False
    )

    assert text == "Complete answer"
    assert committed == chunks
