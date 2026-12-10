"""R7.6: memory_search / memory_expand pull tools."""
import asyncio
import json
import statistics

import pytest

from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator
from app.services.memory import memory_tools as mt
from app.services.memory.token_estimator import estimate_tokens
from tests.memory_fixture import PROJECT, QUERIES, SESSION, USER, build


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    db, builder, topic_of = build(tmp_path_factory.mktemp("tools"))
    tools = mt.MemoryTools(builder.embeddings_repo, builder.graph_memory.graph_repo)
    return db, builder, topic_of, tools


def test_search_finds_the_topic_within_the_call_cap(stack):
    db, builder, topic_of, tools = stack
    result = tools.search("nginx reverse proxy 8080", PROJECT, USER, SESSION)
    assert result["success"] and result["results"]
    assert all(topic_of.get(r["id"]) == "deploy" for r in result["results"])
    assert result["tokens"] <= mt.SEARCH_CALL_TOKENS
    small = tools.search("parse_config KeyError database_url", PROJECT, USER, SESSION, budget=60)
    assert small["tokens"] <= 60


def test_search_is_isolated_to_the_session(stack):
    db, builder, topic_of, tools = stack
    assert tools.search("nginx reverse proxy", PROJECT, USER, "another-chat")["results"] == []
    assert tools.search("nginx reverse proxy", PROJECT, "other-user", SESSION)["results"] == []


def test_expand_returns_full_text_and_neighbours(stack):
    db, builder, topic_of, tools = stack
    hit = tools.search("migration user_email", PROJECT, USER, SESSION)["results"][0]
    result = tools.expand(hit["id"], PROJECT, USER, SESSION)
    assert result["success"] and "user_email" in result["text"] and result["tokens"] <= mt.EXPAND_CALL_TOKENS
    assert isinstance(result["related"], list)
    assert tools.expand(hit["id"], PROJECT, USER, "another-chat")["success"] is False
    assert tools.expand("no-such-node", PROJECT, USER, SESSION)["success"] is False


def test_per_task_caps(stack):
    db, builder, topic_of, tools = stack
    coordinator = AgentLoopCoordinator(None, graph_memory=builder.graph_memory)
    usage = {"calls": 0, "tokens": 0}
    results = [asyncio.run(coordinator._run_memory_tool("memory_search", {"query": "parse_config settings"},
                                                        SESSION, USER, PROJECT, usage)) for _ in range(mt.TASK_CALLS + 1)]
    assert all(r["success"] for r in results[:mt.TASK_CALLS])
    assert results[-1]["error_code"] == "MEMORY_TOOL_BUDGET"
    assert usage["tokens"] <= mt.TASK_TOKENS


def test_pull_recovers_recall(stack):
    """Push pack alone vs push pack plus one memory_search with the user's prompt."""
    db, builder, topic_of, tools = stack
    push, combined = [], []
    for prompt, topic in QUERIES:
        if not topic:
            continue
        result = asyncio.run(builder.build_optimal_context(prompt, SESSION, USER, PROJECT, max_context_tokens=3000))
        injected = {n for n in result["active_node_ids"] if n in topic_of}
        pulled = {r["id"] for r in tools.search(prompt, PROJECT, USER, SESSION)["results"]}
        total = sum(1 for t in topic_of.values() if t == topic)
        push.append(sum(1 for n in injected if topic_of[n] == topic) / total)
        combined.append(sum(1 for n in injected | pulled if topic_of.get(n) == topic) / total)
        precision = sum(1 for n in injected | pulled if topic_of.get(n) == topic) / max(1, len(injected | pulled))
        assert precision >= 0.75, prompt
    print(f"R76 recall push={statistics.mean(push):.2f} push+pull={statistics.mean(combined):.2f}")
    assert statistics.mean(combined) > statistics.mean(push)  # measured 0.74 -> 0.79; see docs/MEMORY_GRAPH.md


def test_tools_are_offered_only_with_tool_tasks_and_memory():
    names = [t["function"]["name"] for t in mt.MANIFEST]
    assert names == ["memory_search", "memory_expand"]
    assert estimate_tokens(json.dumps(mt.MANIFEST)) < 250  # schema cost per request


def test_agent_loop_runs_memory_search_end_to_end(tmp_path, monkeypatch):
    from tests import reliability_harness as h
    from app.services.llm.llm_orchestrator_service import LLMOrchestratorService
    from app.services.llm.llm_rotation_service import LLMRotationService
    from app.services.llm.llm_router_service import LLMRouterService

    db, builder, topic_of = build(tmp_path, filler=5)
    task = h.Task("pull", "Read README.md and check what we configured for nginx earlier in this project.",
                  [("memory_search", {"query": "nginx reverse proxy port"})])
    providers = h.FakeProviders(task, h.Scenario("baseline"))
    executed = []
    h._install_fakes(monkeypatch, providers, executed)
    bodies = []
    handle = providers.handle

    async def recording(request):
        bodies.append(request.content.decode("utf-8", "replace"))
        return await handle(request)
    providers.handle = recording
    rotation = LLMRotationService()
    registry, keys = h.Registry(h.MODELS), h.ProviderKeys(h.MODELS)
    coordinator = AgentLoopCoordinator(
        LLMOrchestratorService(keys, registry, rotation), conversation_repo=h.ConversationRepo(),
        provider_keys_repo=keys, llm_router=LLMRouterService(registry, rotation), rotation_service=rotation,
        graph_memory=builder.graph_memory)
    events = []

    async def run():
        async for event in coordinator.run_agent_loop(
                session_id=SESSION, messages=[{"role": "user", "content": task.prompt}], driver=h.Driver(),
                strategy="auto", features=h.ALL_FEATURES, user_id=USER, project_id=PROJECT):
            events.append(event)
    asyncio.run(run())
    end = next(e for e in events if e.get("status") == "tool_end" and e.get("tool_name") == "memory_search")
    assert "proxy_pass" in end["result"] or "nginx" in end["result"]
    assert executed == []  # never went to the workspace dispatcher
    assert '"memory_search"' in bodies[0]  # the tool was offered
    assert any("nginx" in b for b in bodies[1:])  # its result went back to the model
    stored = db.get_connection().execute(
        "SELECT count(*) FROM graph_nodes WHERE json_extract(attributes_json, '$.tool_name')='memory_search'").fetchone()[0]
    assert stored == 0
    streamed = "".join(str(e.get("content") or "") for e in events if e.get("status") == "streaming")
    assert f"{h.FINAL_MARKER}:pull" in streamed
