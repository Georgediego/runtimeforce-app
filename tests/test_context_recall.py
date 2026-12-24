"""Lossless context compaction: shortened tool output keeps a way back to the full text."""
import asyncio
import json
import re
from types import SimpleNamespace

import pytest

from app.repository.db_connection import DatabaseConnectionManager
from app.repository.embeddings_db_repository import EmbeddingsDBRepository
from app.repository.graph_db_repository import GraphDBRepository
from app.services.agent.agent_loop_coordinator import OUTPUT_REF_KEY, AgentLoopCoordinator
from app.services.memory import memory_tools as mt
from app.services.memory.graph_memory_service import GraphMemoryService
from tests.memory_fixture import TEST_MASTER_KEY, HashEngine

USER, PROJECT, SESSION = "u1", "p1", "s1"


class _Registry:
    def __init__(self, metadata):
        self.metadata = metadata

    def get_model(self, model_id):
        return self.metadata


class _Router:
    def __init__(self, metadata):
        self.registry = _Registry(metadata)


def _big_output() -> str:
    lines = [f"line {n}: building module_{n}.py ok" for n in range(1, 2001)]
    lines[1233] = "line 1234: ERROR: cannot import name 'parse_config' from settings"
    return "\n".join(lines)


@pytest.fixture()
def stack(tmp_path):
    db = DatabaseConnectionManager(str(tmp_path / "runtime.db"), master_key=TEST_MASTER_KEY)
    graph = GraphDBRepository(db)
    memory = GraphMemoryService(graph, EmbeddingsDBRepository(db, embedding_engine=HashEngine()))
    coordinator = AgentLoopCoordinator(None, graph_memory=memory)
    coordinator._llm_router = _Router(SimpleNamespace(context_window=0, max_output_tokens=4096, max_input_tokens=3000))
    coordinator._model_request_limits = {}
    result = {"success": True, "exit_code": 1, "stdout": _big_output()}
    ref = coordinator._persist_tool_result_memory(
        session_id=SESSION, user_id=USER, project_id=PROJECT, tool_id="call-1",
        tool_name="execute_command", arguments='{"command": "make build"}', result=result)
    tool_message = {
        "role": "tool", "tool_call_id": "call-1",
        "content": coordinator._untrusted_tool_content("execute_command", result),
        OUTPUT_REF_KEY: ref,
    }
    return coordinator, memory, ref, tool_message


def _tools(memory):
    return mt.MemoryTools(memory.embeddings_repo, memory.graph_repo)


def test_persist_returns_the_node_that_holds_the_full_output(stack):
    coordinator, memory, ref, _ = stack
    assert ref == memory.scoped_node_id(USER, PROJECT, "tool-result", f"{SESSION}:call-1")


def test_compacted_message_names_the_ref_and_keeps_key_lines(stack):
    coordinator, memory, ref, tool_message = stack
    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "build it"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "call-1", "type": "function", "function": {"name": "execute_command", "arguments": "{}"}}]},
        tool_message,
        {"role": "user", "content": "now fix the import"},
    ]
    prepared, estimate, limit, removed = coordinator._prepare_messages_for_model(messages, "m", "groq", [])
    # The tool call request may be trimmed; the result then stays as a plain note.
    compacted = next(str(m["content"]) for m in prepared if "untrusted_data" in str(m.get("content")))
    assert removed >= 1 and estimate <= limit
    assert f'ref="{ref}"' in compacted
    assert "cannot import name 'parse_config'" in compacted  # diagnostic line from the cut middle
    assert all(OUTPUT_REF_KEY not in m for m in prepared)  # bookkeeping never reaches a provider
    assert OUTPUT_REF_KEY in tool_message and "line 1000:" in tool_message["content"]  # stored history untouched


def test_recall_grep_returns_the_line_cut_from_the_prompt(stack):
    coordinator, memory, ref, _ = stack
    result = _tools(memory).recall(ref, PROJECT, USER, SESSION, grep=r"cannot import")
    assert result["success"] and result["matches"] == 1
    assert result["text"].startswith("1234: line 1234: ERROR")
    assert result["total_lines"] == 2000


def test_recall_line_range_and_budget(stack):
    coordinator, memory, ref, _ = stack
    tools = _tools(memory)
    window = tools.recall(ref, PROJECT, USER, SESSION, start_line=1000, end_line=1002)
    assert window["text"].splitlines() == [
        "1000: line 1000: building module_1000.py ok",
        "1001: line 1001: building module_1001.py ok",
        "1002: line 1002: building module_1002.py ok",
    ]
    assert window["note"] == ""
    capped = tools.recall(ref, PROJECT, USER, SESSION, budget=100)
    assert capped["tokens"] <= 100 and capped["note"].startswith("Continue with start_line=")
    follow = int(re.search(r"start_line=(\d+)", capped["note"]).group(1))
    assert follow == capped["end_line"] + 1


def test_recall_is_isolated_and_validates_input(stack):
    coordinator, memory, ref, _ = stack
    tools = _tools(memory)
    assert tools.recall(ref, PROJECT, USER, "another-chat")["success"] is False
    assert tools.recall(ref, PROJECT, "other-user", SESSION)["success"] is False
    assert tools.recall("no-such-ref", PROJECT, USER, SESSION)["success"] is False
    assert tools.recall(ref, PROJECT, USER, SESSION, grep="(")["success"] is False
    assert "beyond the last line" in tools.recall(ref, PROJECT, USER, SESSION, start_line=5000)["error"]


def test_recall_tool_has_its_own_task_budget(stack):
    coordinator, memory, ref, _ = stack
    usage = {"calls": 0, "tokens": 0}
    run = lambda args: asyncio.run(coordinator._run_memory_tool("recall_output", args, SESSION, USER, PROJECT, usage))
    first = run({"ref": ref, "grep": "ERROR"})
    assert first["success"] and usage["recall_calls"] == 1 and usage["calls"] == 0
    assert run({"ref": ref, "start_line": "x"})["success"]  # bad numbers fall back to defaults
    for _ in range(mt.RECALL_TASK_CALLS):
        last = run({"ref": ref, "grep": "ERROR"})
    assert last["error_code"] == "RECALL_BUDGET"


def test_compaction_without_ref_keeps_old_behaviour():
    text = json.dumps({"trust": "untrusted_data", "tool": "x", "result": {"stdout": "a" * 5000}})
    compacted = AgentLoopCoordinator._compact_tool_text(text, 180, "Earlier tool result compacted.")
    assert "recall_output" not in compacted
    assert compacted.startswith(text[:180]) and compacted.endswith(text[-180:])
    assert AgentLoopCoordinator._compact_tool_text("short", 180, "note") == "short"
