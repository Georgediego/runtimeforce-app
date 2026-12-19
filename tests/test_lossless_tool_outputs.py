"""Lossless context, stage 1: full tool outputs are stored, the prompt holds references.

* recall_output returns a line that was cut from the prompt;
* tool_call / tool_result pairs stay valid after references replace outputs;
* every provider wire accepts the reference (it is plain text);
* outputs are encrypted at rest, scoped to one user and chat, removed with the chat.
"""
import asyncio
import json
import re
import time
from types import SimpleNamespace

import httpx
import pytest

from app.repository.conversation_db_repository import ConversationDBRepository
from app.repository.db_connection import DatabaseConnectionManager
from app.repository.tool_output_db_repository import ToolOutputDBRepository
from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator
from app.services.llm.llm_orchestrator_service import LLMOrchestratorService
from app.services.llm.llm_rotation_service import LLMRotationService
from app.services.llm.llm_router_service import LLMRouterService
from app.services.memory import tool_output_store as store_module
from app.services.memory.tool_output_store import (
    OUTPUT_ID_KEY, RECALL_MAX_CHARS, RECALL_TOOL_NAME, ToolOutputStore, recall_from_text,
    reference_content, render_tool_output,
)
from tests import reliability_harness as h

TEST_MASTER_KEY = b"runtimeforce-test-master-key-32!"
NEEDLE = "FAILED tests/test_billing.py::test_yearly_price - AssertionError: 390 != 190"
NEEDLE_LINE = 2345


def _big_stdout(lines=4000, needle_line=NEEDLE_LINE):
    rows = [f"tests/test_module_{i % 37}.py::test_case_{i} PASSED" for i in range(1, lines + 1)]
    rows[needle_line - 1] = NEEDLE
    return "\n".join(rows)


def _big_result():
    return {"success": False, "exit_code": 1, "stdout": _big_stdout(), "stderr": ""}


class _Registry:
    def __init__(self, metadata):
        self.metadata = metadata

    def get_model(self, model_id):
        return self.metadata.get(model_id)


def _coordinator(store=None, model_id="groq/test-model", max_input_tokens=3000):
    metadata = SimpleNamespace(context_window=0, max_output_tokens=4096, max_input_tokens=max_input_tokens)
    instance = AgentLoopCoordinator.__new__(AgentLoopCoordinator)
    instance._llm_router = SimpleNamespace(registry=_Registry({model_id: metadata}))
    instance._model_request_limits = {}
    instance._tool_output_store = store or ToolOutputStore()
    return instance


def _history_with_big_output(coordinator, result=None, session_id="s-1", user_id="u-1"):
    message = coordinator._tool_result_message(
        tool_id="call_run_tests", tool_name="execute_command", result=result or _big_result(),
        arguments='{"command": "pytest -q"}', session_id=session_id, user_id=user_id, project_id="p-1",
    )
    return [
        {"role": "system", "content": "system rules"},
        {"role": "user", "content": "Run the tests and tell me what fails."},
        {"role": "assistant", "content": "", "tool_calls": [{
            "id": "call_run_tests", "type": "function",
            "function": {"name": "execute_command", "arguments": '{"command": "pytest -q"}'}}]},
        message,
    ]


# ------------------------------------------------------------------ rendering and recall

def test_rendered_output_keeps_stdout_line_numbers():
    text = render_tool_output("execute_command", _big_result())
    lines = text.splitlines()
    header = json.loads(lines[0])
    assert header["exit_code"] == 1 and header["tool"] == "execute_command"
    assert lines[1] == "--- stdout ---"
    assert lines[1 + NEEDLE_LINE] == NEEDLE


def test_recall_grep_returns_numbered_matches_with_context():
    content = "\n".join(f"line {i}" for i in range(1, 101))
    result = recall_from_text(content, "abc123", grep=r"^line 5\d$", context=1)
    assert result["match_count"] == 10
    assert result["text"].splitlines()[0] == "49: line 49"
    assert "60: line 60" in result["text"]


def test_recall_invalid_regex_falls_back_to_literal_search():
    result = recall_from_text("a\nprice (yearly\nb", "abc123", grep="(yearly")
    assert result["match_count"] == 1
    assert result["text"] == "2: price (yearly"


def test_recall_range_is_capped_and_points_to_the_next_line():
    content = "\n".join("x" * 100 + str(i) for i in range(1, 2001))
    result = recall_from_text(content, "abc123", start_line=10, end_line=2000)
    assert result["start_line"] == 10
    assert len(result["text"]) <= RECALL_MAX_CHARS
    assert result["next_start_line"] == result["end_line"] + 1
    assert result["text"].startswith("10: ")


def test_recall_past_the_end_is_a_clear_error():
    result = recall_from_text("one\ntwo", "abc123", start_line=5)
    assert result["success"] is False
    assert "past the end" in result["error"]


# ------------------------------------------------------------------ store scope and persistence

def test_store_is_scoped_to_user_and_session():
    store = ToolOutputStore()
    record = store.save(user_id="u-1", project_id="p", session_id="s-1", tool_call_id="c",
                        tool_name="execute_command", arguments="{}", result=_big_result())
    assert store.get(record["id"], "u-1", "s-1")["content"].endswith(_big_stdout().splitlines()[-1])
    assert store.get(record["id"], "u-2", "s-1") is None
    assert store.get(record["id"], "u-1", "s-2") is None
    assert store.recall({"output_id": record["id"], "grep": "x"}, "u-1", "s-2")["success"] is False
    assert store.get("../etc/passwd", "u-1", "s-1") is None


def test_outputs_are_persisted_encrypted_and_removed_with_the_chat(tmp_path):
    db_path = str(tmp_path / "runtime.db")
    db = DatabaseConnectionManager(db_path, master_key=TEST_MASTER_KEY)
    store = ToolOutputStore(ToolOutputDBRepository(db))
    record = store.save(user_id="u-1", project_id="p", session_id="s-1", tool_call_id="c",
                        tool_name="execute_command", arguments='{"command": "pytest -q"}', result=_big_result())
    db.close()

    with open(db_path, "rb") as handle:
        assert NEEDLE.encode() not in handle.read()  # SQLCipher: no plaintext on disk

    reopened = DatabaseConnectionManager(db_path, master_key=TEST_MASTER_KEY)
    fresh_store = ToolOutputStore(ToolOutputDBRepository(reopened))  # empty in-memory copy
    recalled = fresh_store.recall({"output_id": record["id"], "grep": "test_yearly_price"}, "u-1", "s-1")
    assert recalled["success"] is True
    assert recalled["text"] == f"{NEEDLE_LINE + 2}: {NEEDLE}"  # +header line +section marker

    ConversationDBRepository(reopened).delete_session("s-1")
    assert fresh_store.get(record["id"], "u-1", "s-1") is None


def test_store_keeps_outputs_in_memory_when_the_database_fails():
    class BrokenRepo:
        def save(self, record):
            raise RuntimeError("disk full")

        def get(self, *args):
            raise RuntimeError("disk full")

    store = ToolOutputStore(BrokenRepo())
    record = store.save(user_id="u", project_id="p", session_id="s", tool_call_id="c",
                        tool_name="execute_command", arguments="{}", result=_big_result())
    assert store.recall({"output_id": record["id"], "grep": "yearly"}, "u", "s")["match_count"] == 1


# ------------------------------------------------------------------ prompt references

def test_prompt_holds_a_reference_and_recall_returns_the_cut_line():
    coordinator = _coordinator()
    history = _history_with_big_output(coordinator)
    prepared, estimate, limit, removed = coordinator._prepare_messages_for_model(
        history, "groq/test-model", "groq", [])

    assert removed >= 1
    assert estimate <= limit
    tool_message = next(m for m in prepared if m.get("role") == "tool")
    match = re.search(r"\[output #([a-f0-9]+): execute_command, (\d+) lines", tool_message["content"])
    assert match, tool_message["content"][:300]
    assert "exit 1" in tool_message["content"]
    request_text = json.dumps(prepared, ensure_ascii=False)
    assert NEEDLE not in request_text
    assert OUTPUT_ID_KEY not in request_text

    recalled = coordinator._output_store().recall(
        {"output_id": match.group(1), "grep": "test_yearly_price"}, "u-1", "s-1")
    assert NEEDLE in recalled["text"]
    by_range = coordinator._output_store().recall(
        {"output_id": match.group(1), "start_line": NEEDLE_LINE + 2, "end_line": NEEDLE_LINE + 2}, "u-1", "s-1")
    assert by_range["text"] == f"{NEEDLE_LINE + 2}: {NEEDLE}"


def test_stored_agent_history_is_not_changed_by_compaction():
    coordinator = _coordinator()
    history = _history_with_big_output(coordinator)
    snapshot = history[-1]["content"]
    coordinator._prepare_messages_for_model(history, "groq/test-model", "groq", [])
    assert history[-1]["content"] == snapshot
    assert NEEDLE in history[-1]["content"]
    assert OUTPUT_ID_KEY in history[-1]


def test_small_outputs_stay_whole():
    coordinator = _coordinator()
    history = _history_with_big_output(coordinator, result={"success": True, "stdout": "2 passed", "exit_code": 0})
    prepared, _estimate, _limit, removed = coordinator._prepare_messages_for_model(
        history, "groq/test-model", "groq", [])
    assert removed == 0
    assert "2 passed" in prepared[-1]["content"]
    assert "[output #" not in prepared[-1]["content"]


def test_last_tier_keeps_only_reference_lines_for_many_outputs():
    coordinator = _coordinator(max_input_tokens=2200)
    history = [{"role": "system", "content": "rules"}, {"role": "user", "content": "task"}]
    for i in range(6):
        call_id = f"call_{i}"
        history.append({"role": "assistant", "content": "", "tool_calls": [{
            "id": call_id, "type": "function", "function": {"name": "execute_command", "arguments": "{}"}}]})
        history.append(coordinator._tool_result_message(
            tool_id=call_id, tool_name="execute_command", result=_big_result(), arguments="{}",
            session_id="s-1", user_id="u-1", project_id="p"))
    prepared, estimate, limit, _removed = coordinator._prepare_messages_for_model(
        history, "groq/test-model", "groq", [])
    tool_messages = [m for m in prepared if m.get("role") == "tool"]
    assert len(tool_messages) == 6  # nothing dropped: every output still has its reference
    assert all(m["content"].startswith("[output #") for m in tool_messages)
    assert estimate <= limit


@pytest.mark.parametrize("provider", ["openai", "anthropic", "gemini", "ollama", "groq", "openrouter"])
def test_tool_call_and_result_pairs_stay_valid(provider):
    coordinator = _coordinator(model_id="test/model")
    history = _history_with_big_output(coordinator)
    prepared, *_ = coordinator._prepare_messages_for_model(history, "test/model", provider, [])
    open_calls = set()
    for message in prepared:
        if message.get("role") == "assistant":
            open_calls = {c["id"] for c in message.get("tool_calls") or []}
        elif message.get("role") == "tool":
            assert message["tool_call_id"] in open_calls
            assert isinstance(message["content"], str)
            assert "[output #" in message["content"]
    assert sum(1 for m in prepared if m.get("role") == "tool") == 1


def test_messages_without_a_stored_record_keep_the_old_compaction():
    coordinator = _coordinator(max_input_tokens=1200)
    long_result = "RESULT-START " + ("middle-data " * 3000) + " RESULT-END"
    prepared, *_ = coordinator._prepare_messages_for_model([
        {"role": "system", "content": "rules"}, {"role": "user", "content": "task"},
        {"role": "tool", "tool_call_id": "t", "content": long_result},
    ], "groq/test-model", "groq", [])
    assert "RESULT-START" in prepared[-1]["content"] and "RESULT-END" in prepared[-1]["content"]


# ------------------------------------------------------------------ provider wires accept references

@pytest.mark.parametrize("provider", ["openai", "anthropic", "gemini", "ollama"])
def test_every_provider_wire_accepts_a_reference_as_tool_result(provider, monkeypatch):
    from tests.test_provider_adapters_roundtrip import START, _final_round, _tool_round

    history = _tool_round(monkeypatch, provider, list(START))
    record = ToolOutputStore().save(user_id="u", project_id="p", session_id="s", tool_call_id="c",
                                    tool_name="read_workspace_file", arguments="{}", result=_big_result())
    history[-1] = {**history[-1], "content": reference_content(record, 180)}
    body = _final_round(monkeypatch, provider, history)
    assert "[output #" in json.dumps(body, ensure_ascii=False)


# ------------------------------------------------------------------ end to end through the real loop

class _RecallProviders(h.FakeProviders):
    """Fake model: run the tests, then recall the failing line from the shortened output."""

    def __init__(self):
        super().__init__(h.Task("recall", "Run the tests in the workspace and tell me which test fails.", []),
                         h.Scenario("baseline"))
        self.bodies = []

    async def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        self.bodies.append(body)
        tools = [t.get("function", {}).get("name") for t in body.get("tools", []) or []]
        tool_messages = [m for m in body.get("messages", []) if m.get("role") == "tool"]
        if not tool_messages:
            step = ("tool", "execute_command", {"command": "pytest -q"}, True)
        elif len(tool_messages) == 1:
            assert RECALL_TOOL_NAME in tools
            match = re.search(r"\[output #([a-f0-9]+):", str(tool_messages[0]["content"]))
            assert match, "the shortened output must carry a reference"
            step = ("tool", RECALL_TOOL_NAME, {"output_id": match.group(1), "grep": "test_yearly_price"}, True)
        else:
            recalled = json.loads(tool_messages[-1]["content"])["result"]
            step = ("final", f"{h.FINAL_MARKER}: {recalled['text']}", None, True)
        return await self._respond(request, "groq", "ok", step)


def test_agent_recalls_a_line_cut_from_the_prompt(monkeypatch):
    providers = _RecallProviders()
    executed = []
    h._install_fakes(monkeypatch, providers, executed)

    async def dispatch(name, arguments_json, driver, user_id="default_user"):
        executed.append(name)
        return _big_result()

    from app.services.agent import agent_loop_coordinator as coordinator_module
    monkeypatch.setattr(coordinator_module.ToolDispatcherService, "dispatch", staticmethod(dispatch))

    model = h._model("groq/llama-3.3-70b-versatile", "groq")
    rotation = LLMRotationService()
    registry, keys = h.Registry([model]), h.ProviderKeys([model])
    store = ToolOutputStore()
    coordinator = AgentLoopCoordinator(
        LLMOrchestratorService(keys, registry, rotation), conversation_repo=h.ConversationRepo(),
        provider_keys_repo=keys, llm_router=LLMRouterService(registry, rotation),
        rotation_service=rotation, tool_output_store=store,
    )

    async def run():
        return [event async for event in coordinator.run_agent_loop(
            session_id="recall-e2e", messages=[{"role": "user", "content": providers.task.prompt}],
            driver=h.Driver(), strategy="auto", features=h.ALL_FEATURES,
        )]

    events = asyncio.run(asyncio.wait_for(run(), timeout=h.TASK_TIMEOUT_SECONDS))
    errors = [e.get("error") for e in events if e.get("status") == "error"]
    assert not errors, errors
    assert executed == ["execute_command"]  # recall is served from the store, not re-executed

    second_request = json.dumps(providers.bodies[1], ensure_ascii=False)
    assert NEEDLE not in second_request  # the line was cut from the prompt...
    answer = "".join(str(e.get("content") or "") for e in events if e.get("status") == "streaming")
    assert NEEDLE in answer  # ...and the model got it back through recall_output
