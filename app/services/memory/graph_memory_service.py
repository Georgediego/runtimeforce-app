"""
Service for Managing Knowledge Graph Entities, Auto-Relations, and Working Memory.
"""
import hashlib
import logging
from typing import Dict, Any, List, Optional
from app.repository.graph_db_repository import GraphDBRepository
from app.repository.embeddings_db_repository import EmbeddingsDBRepository

logger = logging.getLogger("runtimeforce.service.memory.graph")

class GraphMemoryService:
    def __init__(self, graph_repo: GraphDBRepository, embeddings_repo: EmbeddingsDBRepository):
        self.graph_repo = graph_repo
        self.embeddings_repo = embeddings_repo

    @staticmethod
    def scoped_node_id(user_id: str, project_id: str, node_type: str, natural_key: str) -> str:
        """Build deterministic graph IDs that cannot collide across users or projects."""
        digest = hashlib.sha256(
            f"{user_id}:{project_id}:{node_type}:{natural_key}".encode("utf-8")
        ).hexdigest()[:24]
        prefix = "".join(char.lower() if char.isalnum() else "-" for char in node_type).strip("-")
        return f"{prefix or 'node'}-{digest}"

    def record_entity(
        self,
        node_id: str,
        user_id: str,
        project_id: str,
        node_type: str,
        label: str,
        attributes: Optional[Dict[str, Any]] = None,
        text_for_search: str = ""
    ) -> bool:
        success = self.graph_repo.add_node(node_id, user_id, project_id, node_type, label, attributes)
        if success and text_for_search:
            self.embeddings_repo.index_text(node_id, text_for_search)
        return success

    def link_entities(
        self,
        source_id: str,
        target_id: str,
        relation_type: str,
        weight: float = 1.0
    ) -> bool:
        edge_key = hashlib.sha256(
            f"{source_id}:{target_id}:{relation_type}".encode("utf-8")
        ).hexdigest()[:24]
        edge_id = f"edge-{edge_key}"
        return self.graph_repo.add_edge(edge_id, source_id, target_id, relation_type, weight)

    def get_working_memory_context(
        self,
        project_id: str,
        user_id: str,
        session_id: str,
        query: str = ""
    ) -> Dict[str, Any]:
        if not session_id:
            return {"top_nodes": [], "hybrid_search": [], "edges": []}

        hybrid_results = self.embeddings_repo.hybrid_search(
            query, project_id, top_k=12, user_id=user_id, session_id=session_id
        ) if query else []
        node_ids = [str(item.get("node_id")) for item in hybrid_results if item.get("node_id")]
        edges = []
        if node_ids:
            placeholders = ",".join("?" for _ in node_ids)
            rows = self.graph_repo.db.get_connection().execute(
                f"""
                SELECT edge.id, edge.source_id, edge.target_id, edge.relation_type, edge.weight
                FROM graph_edges AS edge
                JOIN graph_nodes AS source ON source.id=edge.source_id
                JOIN graph_nodes AS target ON target.id=edge.target_id
                WHERE source.project_id=? AND source.user_id=?
                  AND target.project_id=? AND target.user_id=?
                  AND json_extract(source.attributes_json, '$.session_id')=?
                  AND json_extract(target.attributes_json, '$.session_id')=?
                  AND edge.source_id IN ({placeholders})
                  AND edge.target_id IN ({placeholders})
                """,
                [project_id, user_id, project_id, user_id, session_id, session_id, *node_ids, *node_ids],
            ).fetchall()
            edges = [dict(row) for row in rows]
        return {
            "top_nodes": hybrid_results[:10],
            "hybrid_search": hybrid_results,
            "edges": edges,
        }
