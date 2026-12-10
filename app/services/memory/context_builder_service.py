"""
Builds the project memory context and records a compact trace of real SQLite operations.
"""
import asyncio
import hashlib
import json
import logging
import time
from typing import Dict, Any, List, Optional, Callable
from app.core.interfaces.context_builder_interface import IContextBuilder
from app.services.memory.graph_memory_service import GraphMemoryService
from app.services.memory.graph_traversal_service import GraphTraversalService
from app.services.memory.context_cache_service import ContextCacheService
from app.services.memory.intent_analyzer_service import IntentAnalyzerService
from app.services.memory.memory_ranking_service import MemoryRankingService
from app.services.memory.token_budget_allocator import TokenBudgetAllocator
from app.services.memory import memory_retrieval_service as retrieval
from app.repository.decision_db_repository import DecisionDBRepository
from app.repository.embeddings_db_repository import EmbeddingsDBRepository

logger = logging.getLogger("runtimeforce.service.memory.context_builder")


class ContextBuilderService(IContextBuilder):
    def __init__(
        self,
        graph_memory: GraphMemoryService,
        decision_repo: DecisionDBRepository,
        graph_traversal: GraphTraversalService,
        context_cache: ContextCacheService,
        embeddings_repo: EmbeddingsDBRepository,
        compaction: Optional[Any] = None,
    ):
        self.compaction = compaction
        self.last_metrics: Dict[str, Any] = {}
        self.graph_memory = graph_memory
        self.decision_repo = decision_repo
        self.graph_traversal = graph_traversal
        self.context_cache = context_cache
        self.embeddings_repo = embeddings_repo

    def _expand(self, seeds: List[Dict[str, Any]], project_id: str, user_id: str,
                session_id: str, depth: int) -> tuple:
        """Neighbours of relevant seeds; never walk through the session hub; limited fan-out."""
        if not seeds or depth <= 0:
            return [], 0
        conn = self.graph_memory.graph_repo.db.get_connection()
        visited = {str(n["id"]) for n in seeds}
        frontier = list(visited)
        found: List[Dict[str, Any]] = []
        edge_count = 0
        for _level in range(depth):
            next_frontier: List[str] = []
            for node_id in frontier:
                rows = conn.execute(
                    """
                    SELECT n.id, n.label, n.node_type, n.attributes_json, n.score_importance,
                           n.usage_count, n.last_used_at, ne.text_content, ne.token_count, e.weight
                    FROM graph_edges AS e
                    JOIN graph_nodes AS n ON n.id = CASE WHEN e.source_id=? THEN e.target_id ELSE e.source_id END
                    LEFT JOIN node_embeddings AS ne ON ne.node_id = n.id
                    WHERE (e.source_id=? OR e.target_id=?)
                      AND n.project_id=? AND n.user_id=?
                      AND json_extract(n.attributes_json, '$.session_id')=?
                      AND n.node_type NOT IN ('Conversation')
                    ORDER BY e.weight DESC LIMIT ?
                    """,
                    (node_id, node_id, node_id, project_id, user_id, session_id, retrieval.FAN_OUT),
                ).fetchall()
                edge_count += len(rows)
                for row in rows:
                    item = dict(row)
                    if item["id"] in visited:
                        continue
                    visited.add(item["id"])
                    item["_seed"] = False
                    found.append(item)
                    next_frontier.append(item["id"])
            frontier = next_frontier
            if not frontier:
                break
        return found, edge_count

    def calculate_token_budget(self, total_budget: int = 128000) -> Dict[str, int]:
        return TokenBudgetAllocator.calculate_allocation(total_budget)

    async def build_optimal_context(
        self,
        user_prompt: str,
        session_id: str,
        user_id: str,
        project_id: str,
        max_token_budget: int = 128000,
        max_context_tokens: int = 8000,
        trace_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        trace: List[Dict[str, Any]] = []
        pipeline_started = time.perf_counter()

        async def emit(item: Dict[str, Any]) -> None:
            trace.append(item)
            if trace_callback:
                trace_callback(item)
            # Yield control so the WebSocket can forward this operation immediately.
            await asyncio.sleep(0)

        async def begin(operation: str, label: str, detail: str, **extra: Any) -> float:
            await emit({
                "phase": "started", "operation": operation, "label": label,
                "detail": detail, "duration_ms": 0, **extra,
            })
            return time.perf_counter()

        async def record(operation: str, label: str, detail: str, started: float, **extra: Any) -> None:
            item = {
                "phase": "completed", "operation": operation, "label": label,
                "detail": detail,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            }
            item.update(extra)
            await emit(item)

        logger.info(f"Pipeline start: Building context for session={session_id}, project={project_id}")
        budget = self.calculate_token_budget(max_token_budget)

        # Persist only the current chat session footprint. No project-wide bridge is
        # created, so graph traversal cannot jump into another chat session.
        persist_started = await begin(
            "graph_persist", "Persisting project memory graph",
            "Updating the current conversation node",
        )
        graph_persisted = False
        session_node_id = ""
        session_attributes: Dict[str, Any] = {}
        try:
            session_key = hashlib.sha256(f"{user_id}:{project_id}:{session_id}".encode("utf-8")).hexdigest()[:24]
            session_node_id = f"session-{session_key}"
            # M0: no per-prompt nodes. The session's single Conversation node holds
            # the latest prompt and, below, the latest retrieval.
            session_attributes = {
                "source": "orchestrator_context",
                "session_id": session_id,
                "last_prompt": (user_prompt or "")[:2000],
                "selected_memory_nodes": 0,
            }
            self.graph_memory.record_entity(
                node_id=session_node_id,
                user_id=user_id,
                project_id=project_id,
                node_type="Conversation",
                label=(user_prompt or "Conversation context")[:120],
                attributes=session_attributes,
            )
            graph_persisted = True
        except Exception:
            logger.exception("Failed to persist project/session graph footprint")
        await record(
            "graph_persist", "Persisting project memory graph",
            "Session conversation node saved" if graph_persisted else "Graph persistence failed; see local service log",
            persist_started,
            active_node_ids=[session_node_id] if graph_persisted else [],
            node_count=1 if graph_persisted else 0,
            edge_count=0,
        )

        stage_started = await begin("intent", "Memory gate", "Deciding whether this request needs memory")
        needed, gate_reason = retrieval.gate(user_prompt)
        query_terms = retrieval.terms_of(user_prompt)
        depth = retrieval.depth_for(user_prompt)
        await record("intent", "Memory gate",
                     f"{'retrieve' if needed else 'skip'}: {gate_reason} · {len(query_terms)} content terms · depth {depth}",
                     stage_started)

        quick_nodes: List[Dict[str, Any]] = []
        selected_nodes: List[Dict[str, Any]] = []
        traversal_node_count = traversal_edge_count = 0
        cache_hit = False
        if needed:
            stage_started = await begin("hybrid_search", "Hybrid memory search", "Seeds from vectors and FTS5 keywords")
            quick_nodes = self.embeddings_repo.hybrid_search(
                user_prompt, project_id, top_k=retrieval.SEED_TOP_K, user_id=user_id, session_id=session_id
            )
            strongest = sorted(query_terms, key=len, reverse=True)[:retrieval.FTS_TERMS]
            keyword_search = getattr(self.embeddings_repo, "keyword_search", None)
            fts_nodes = keyword_search(strongest, project_id, user_id, session_id, retrieval.FTS_LIMIT) if callable(keyword_search) else []
            by_id: Dict[str, Dict[str, Any]] = {}
            for node in [*quick_nodes, *fts_nodes]:
                node_id = str(node.get("node_id") or node.get("id") or "")
                if node_id and node_id not in by_id:
                    node["id"] = node_id
                    node["_seed"] = True
                    by_id[node_id] = node
            seeds = retrieval.select(list(by_id.values()), query_terms)
            await record(
                "hybrid_search", "Hybrid memory search",
                f"{len(quick_nodes)} vector + {len(fts_nodes)} keyword candidates · {len(seeds)} above the relevance floor",
                stage_started, candidate_count=len(by_id), active_node_ids=[n["id"] for n in seeds],
            )

            stage_started = await begin("graph_traversal", "Graph expansion", f"Depth {depth} from relevant seeds only")
            expanded, traversal_edge_count = self._expand(seeds, project_id, user_id, session_id, depth)
            traversal_node_count = len(expanded)
            selected_nodes = retrieval.select([*seeds, *expanded], query_terms)
            await record(
                "graph_traversal", "Graph expansion",
                f"{len(seeds)} seeds · {traversal_node_count} neighbours · {len(selected_nodes)} selected",
                stage_started, seed_count=len(seeds), node_count=traversal_node_count,
                edge_count=traversal_edge_count,
                active_node_ids=[str(n.get("id")) for n in selected_nodes],
            )

        decisions: List[Dict[str, Any]] = []  # legacy decisions are project-wide; never mixed into a session

        stage_started = await begin(
            "context_assembly", "Assembling memory context",
            "Packing whole nodes under the memory budget",
            active_node_ids=[str(n.get("id")) for n in selected_nodes[:12] if n.get("id")],
        )
        memory_candidates = list(selected_nodes)  # scored, before packing: callers repack per model budget
        compiled_context, packed_nodes, initial_tokens = retrieval.pack(selected_nodes, max_context_tokens)
        selected_nodes = packed_nodes
        self.last_metrics = {
            "gate": "retrieve" if needed else "skip", "gate_reason": gate_reason,
            "memory_tokens": initial_tokens, "nodes_injected": len(packed_nodes),
            "l2_nodes": sum(1 for n in packed_nodes if n.get("disclosure_level") == 2),
            "budget_tokens": max_context_tokens,
            "assembly_ms": round((time.perf_counter() - pipeline_started) * 1000, 1),
        }

        # M0: the latest retrieval is one rolling record on the session node,
        # not a new node plus edges per prompt.
        matched_ids = [str(node.get("id")) for node in selected_nodes[:12] if node.get("id")]
        if graph_persisted:
            try:
                session_attributes.update({
                    "selected_memory_nodes": len(matched_ids),
                    "last_retrieval": {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "node_ids": matched_ids},
                })
                self.graph_memory.graph_repo.add_node(
                    session_node_id, user_id, project_id, "Conversation",
                    (user_prompt or "Conversation context")[:120], session_attributes,
                )
            except Exception:
                logger.exception("Failed to record the latest retrieval for session %s", session_id)
        compaction_result = {}
        if self.compaction is not None:
            try:
                compaction_result = await asyncio.to_thread(
                    self.compaction.maybe_compact, user_id, project_id, session_id,
                )
            except Exception:
                logger.exception("Memory compaction failed for session %s", session_id)

        active_node_ids = ([session_node_id] if session_node_id else []) + matched_ids
        active_edge_ids = []
        if active_node_ids:
            placeholders = ",".join("?" for _ in active_node_ids)
            try:
                conn = self.graph_memory.graph_repo.db.get_connection()
                rows = conn.execute(
                    f"SELECT id FROM graph_edges WHERE source_id IN ({placeholders}) AND target_id IN ({placeholders})",
                    (*active_node_ids, *active_node_ids),
                ).fetchall()
                active_edge_ids = [str(row["id"]) for row in rows]
            except Exception:
                logger.exception("Failed to resolve active SQLite graph edges")
        # Volatile context cache intentionally not updated; SQLite remains authoritative.
        await record(
            "context_ready", "Memory context assembled",
            f"{len(selected_nodes)} nodes injected · {initial_tokens} estimated tokens",
            stage_started, active_node_ids=active_node_ids, active_edge_ids=active_edge_ids,
        )
        return {
            "session_id": session_id,
            "project_id": project_id,
            "cache_hit": cache_hit,
            "budget": budget,
            "compiled_memory_context": compiled_context,
            "memory_candidates": memory_candidates,
            "nodes_count": len(active_node_ids),
            "active_node_ids": active_node_ids,
            "active_edge_ids": active_edge_ids,
            "decisions_count": len(decisions),
            "trace": trace,
            "metrics": dict(self.last_metrics),
            "graph_stats": {
                "candidate_nodes": len(quick_nodes),
                "traversed_nodes": traversal_node_count,
                "traversed_edges": traversal_edge_count,
                "selected_nodes": len(active_node_ids),
                "decisions": len(decisions),
                "context_tokens": initial_tokens,
                "compaction": compaction_result,
            },
        }
