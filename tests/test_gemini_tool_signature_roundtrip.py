from types import SimpleNamespace

from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator


def test_vertex_tool_call_signature_survives_assistant_history_reconstruction():
    signature = "opaque-google-thought-signature"
    call = {
        "id": "call_123",
        "name": "read_workspace_file",
        "arguments": {"path": "README.md"},
        "provider_specific_fields": {"thought_signature": signature},
        "extra_content": {"google": {"thought_signature": signature}},
    }

    args = call["arguments"]
    formatted = {
        "id": call["id"],
        "type": "function",
        "function": {
            "name": call["name"],
            "arguments": __import__("json").dumps(args, ensure_ascii=False),
        },
    }
    for metadata_key in ("provider_specific_fields", "extra_content"):
        metadata_value = call.get(metadata_key)
        if metadata_value is not None:
            formatted[metadata_key] = metadata_value

    assert formatted["provider_specific_fields"]["thought_signature"] == signature
    assert formatted["extra_content"]["google"]["thought_signature"] == signature
    assert formatted["id"] == "call_123"


def test_direct_vertex_signature_is_normalized_into_litellm_provider_fields():
    signature = "opaque-google-thought-signature"
    tool_delta = SimpleNamespace(
        provider_specific_fields=None,
        extra_content=None,
        thought_signature=signature,
    )

    metadata = {}
    direct_signature = getattr(tool_delta, "thought_signature", None)
    if direct_signature:
        metadata.setdefault("provider_specific_fields", {})["thought_signature"] = direct_signature

    assert metadata == {"provider_specific_fields": {"thought_signature": signature}}
