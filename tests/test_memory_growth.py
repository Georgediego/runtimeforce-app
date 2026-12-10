"""M0: the memory graph stays bounded over a long chat."""
import asyncio
import hashlib
import os

import pytest

from app.repository.db_connection import DatabaseConnectionManager
from app.repository.decision_db_repository import DecisionDBRepository
from app.repository.embeddings_db_repository import EmbeddingsDBRepository
from app.repository.graph_db_repository import GraphDBRepository
from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator
from app.services.memory import memory_compaction_service as compaction_module
from app.services.memory.context_builder_service import ContextBuilderService
from app.services.memory.context_cache_service import ContextCacheService
from app.services.memory.graph_memory_service import GraphMemoryService
from app.services.memory.graph_traversal_service import GraphTraversalService
from app.services.memory.memory_compaction_service import MemoryCompactionService

TEST_MASTER_KEY = b"runtimeforce-test-master-key-32!"
PROMPTS = 200


class HashEmbedding:
    def get_embedding(self, text):
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        return [b / 255 for b in digest[:32]]


def _stack(tmp_path, with_compaction=True):
    db = DatabaseConnectionManager(str(tmp_path / "runtime.db"), master_key=TEST_MASTER_KEY)
    graph = GraphDBRepository(db)
    embeddings = EmbeddingsDBRepository(db, embedding_engine=HashEmbedding())
    memory = GraphMemoryService(graph, embeddings)
    compaction = MemoryCompactionService(graph, embeddings) if with_compaction else None
    builder = ContextBuilderService(memory, DecisionDBRepository(db), GraphTraversalService(graph),
                                    ContextCacheService(), embeddings, compaction=compaction)
    coordinator = AgentLoopCoordinator(None, graph_memory=memory)
    return db, builder, coordinator, compaction


def _count(db, sql, *params):
    return db.get_connection().execute(sql, params).fetchone()[0]


def _chat(db, builder, coordinator, prompts, session="s1", project="p1", user="u1"):
    sizes = []
    for n in range(prompts):
        prompt = f"Шаг {n}: проверь функцию parse_config в модуле settings и исправь ошибку {n % 7}"
        asyncio.run(builder.build_optimal_context(prompt, session, user, project))
        coordinator._persist_chat_message_memory(
            message_id=2 * n + 1, session_id=session, user_id=user, project_id=project, role="user", content=prompt)
        coordinator._persist_chat_message_memory(
            message_id=2 * n + 2, session_id=session, user_id=user, project_id=project, role="assistant",
            content=f"Готово: исправил ошибку {n} в parse_config, тесты прошли.")
        if n % 2 == 0:
            coordinator._persist_tool_result_memory(
                session_id=session, user_id=user, project_id=project, tool_id=f"call-{n}",
                tool_name="execute_command", arguments='{"command": "pytest -q"}',
                result={"success": True, "stdout": f"{n} passed"})
        sizes.append(_count(db, "SELECT count(*) FROM graph_nodes"))
    return sizes


def test_two_hundred_prompts_stay_under_the_session_cap(tmp_path):
    db, builder, coordinator, compaction = _stack(tmp_path)
    sizes = _chat(db, builder, coordinator, PROMPTS)
    nodes = _count(db, "SELECT count(*) FROM graph_nodes")
    edges = _count(db, "SELECT count(*) FROM graph_edges")
    print(f"M0 after {PROMPTS} prompts: nodes={nodes} edges={edges} max_nodes={max(sizes)} "
          f"db={os.path.getsize(db.db_path)} stats={compaction.stats}")
    assert max(sizes) <= compaction_module.SESSION_NODE_CAP + 3  # one prompt adds at most 3 nodes before the check
    assert nodes <= compaction_module.SESSION_NODE_CAP
    assert edges <= nodes * compaction_module.EDGES_PER_NODE_CAP
    assert _count(db, "SELECT count(*) FROM graph_nodes WHERE node_type='MemoryQuery'") == 0
    assert _count(db, "SELECT count(*) FROM graph_edges WHERE relation_type IN ('RETRIEVED','CONTAINS_QUERY')") == 0
    # nothing orphaned, and the condensed history is still searchable memory
    assert _count(db, "SELECT count(*) FROM graph_edges WHERE source_id NOT IN (SELECT id FROM graph_nodes) "
                      "OR target_id NOT IN (SELECT id FROM graph_nodes)") == 0
    assert _count(db, "SELECT count(*) FROM node_embeddings WHERE node_id NOT IN (SELECT id FROM graph_nodes)") == 0
    summaries = _count(db, "SELECT count(*) FROM graph_nodes WHERE node_type='Summary'")
    assert 1 <= summaries <= compaction_module.MAX_SUMMARIES_PER_SESSION
    # the newest messages are kept verbatim
    assert _count(db, "SELECT count(*) FROM graph_nodes WHERE id='chat-message-400'") == 1


def test_session_node_carries_only_the_latest_retrieval(tmp_path):
    db, builder, coordinator, _ = _stack(tmp_path)
    _chat(db, builder, coordinator, 5)
    rows = db.get_connection().execute(
        "SELECT attributes_json FROM graph_nodes WHERE node_type='Conversation'").fetchall()
    assert len(rows) == 1
    assert '"last_retrieval"' in rows[0][0] and "Шаг 4" in rows[0][0]


def test_legacy_query_nodes_are_purged(tmp_path):
    db, builder, coordinator, compaction = _stack(tmp_path)
    _chat(db, builder, coordinator, 3)
    graph = builder.graph_memory.graph_repo
    graph.add_node("memory-query-old1", "u1", "p1", "MemoryQuery", "old", {"session_id": "s1"})
    graph.add_edge("edge-query-old1", "memory-query-old1", "chat-message-1", "RETRIEVED")
    assert compaction.purge_legacy() == 1
    assert _count(db, "SELECT count(*) FROM graph_edges WHERE id='edge-query-old1'") == 0


def test_project_cap_and_stale_tool_output(tmp_path, monkeypatch):
    monkeypatch.setattr(compaction_module, "PROJECT_NODE_CAP", 60)
    monkeypatch.setattr(compaction_module, "PROJECT_COMPACT_TO", 50)
    db, builder, coordinator, compaction = _stack(tmp_path)
    for session in ("a", "b", "c"):
        _chat(db, builder, coordinator, 12, session=session)
    assert _count(db, "SELECT count(*) FROM graph_nodes WHERE project_id='p1'") <= 60
    assert _count(db, "SELECT count(*) FROM graph_nodes WHERE node_type='Conversation'") == 3  # protected
    db.get_connection().execute("UPDATE graph_nodes SET last_used_at=datetime('now','-40 days') WHERE node_type='ToolResult'")
    assert compaction.drop_stale("u1", "p1") >= 1
    assert _count(db, "SELECT count(*) FROM graph_nodes WHERE node_type='ToolResult'") == 0


def test_duplicates_are_merged(tmp_path):
    db, builder, coordinator, compaction = _stack(tmp_path)
    for n in range(3):
        coordinator._persist_tool_result_memory(
            session_id="s1", user_id="u1", project_id="p1", tool_id=f"same-{n}", tool_name="git_status",
            arguments="{}", result={"success": True, "message": "clean"})
    assert compaction.deduplicate("u1", "p1", "s1") == 2


def test_graph_size_is_reported(tmp_path):
    db, builder, coordinator, compaction = _stack(tmp_path)
    _chat(db, builder, coordinator, 2)
    size = compaction.graph_size()
    assert size["nodes"] >= 5 and size["edges"] >= 4 and size["nodes_by_type"]["ChatMessage"] == 4
    assert size["caps"]["session_nodes"] == compaction_module.SESSION_NODE_CAP
