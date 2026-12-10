import json
import logging
import re
from typing import Dict, Any, List
from app.repository.db_connection import DatabaseConnectionManager
from app.services.memory.token_estimator import count_tokens
from app.core.interfaces.embedding_search_interface import IEmbeddingSearch
from app.core.interfaces.embedding_engine_interface import IEmbeddingEngine

logger = logging.getLogger("runtimeforce.repository.embeddings")

SCHEMA = """
CREATE TABLE IF NOT EXISTS node_embeddings (
    node_id TEXT PRIMARY KEY,
    text_content TEXT NOT NULL,
    vector_json TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS memory_embedding_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# R7.2: keyword retrieval through FTS5 instead of LIKE '%kw%' scans over JSON.
FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    text_content, content='node_embeddings', content_rowid='rowid',
    tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS memory_fts_ai AFTER INSERT ON node_embeddings BEGIN
    INSERT INTO memory_fts(rowid, text_content) VALUES (new.rowid, new.text_content);
END;
CREATE TRIGGER IF NOT EXISTS memory_fts_ad AFTER DELETE ON node_embeddings BEGIN
    INSERT INTO memory_fts(memory_fts, rowid, text_content) VALUES ('delete', old.rowid, old.text_content);
END;
CREATE TRIGGER IF NOT EXISTS memory_fts_au AFTER UPDATE OF text_content ON node_embeddings BEGIN
    INSERT INTO memory_fts(memory_fts, rowid, text_content) VALUES ('delete', old.rowid, old.text_content);
    INSERT INTO memory_fts(rowid, text_content) VALUES (new.rowid, new.text_content);
END;
"""

class EmbeddingsDBRepository(IEmbeddingSearch):
    def __init__(self, db_manager: DatabaseConnectionManager, embedding_engine: IEmbeddingEngine):
        self.db = db_manager
        self.embedding_engine = embedding_engine
        self.init_schema()

    def init_schema(self):
        conn = self.db.get_connection()
        conn.executescript(SCHEMA)
        conn.commit()
        self._ensure_stable_vectors()
        self.fts_available = self._ensure_fts()
        self._ensure_token_counts()

    def _ensure_token_counts(self) -> None:
        """R7.3: token count per node, computed at index time."""
        conn = self.db.get_connection()
        columns = {row[1] for row in conn.execute("PRAGMA table_info(node_embeddings)").fetchall()}
        if "token_count" not in columns:
            conn.execute("ALTER TABLE node_embeddings ADD COLUMN token_count INTEGER")
            conn.commit()

    def _ensure_fts(self) -> bool:
        conn = self.db.get_connection()
        try:
            existed = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_fts'"
            ).fetchone()
            conn.executescript(FTS_SCHEMA)
            if not existed:
                conn.execute("INSERT INTO memory_fts(memory_fts) VALUES ('rebuild')")
            conn.commit()
            return True
        except Exception as exc:
            logger.warning("FTS5 unavailable; keyword memory search disabled: %s", exc)
            return False

    @staticmethod
    def _fts_query(terms: List[str]) -> str:
        parts = []
        for term in terms:
            clean = re.sub(r"[^\w.-]", "", term)
            if len(clean) < 3:
                continue
            # Prefix match tolerates Russian and English inflection.
            stem = clean[:max(4, len(clean) - 2)] if len(clean) >= 7 and re.search(r"[а-яё]", clean) else clean
            parts.append('"' + stem.replace('"', "") + '"*')
        return " OR ".join(parts)

    def keyword_search(
        self, terms: List[str], project_id: str, user_id: str, session_id: str, limit: int = 8,
    ) -> List[Dict[str, Any]]:
        """FTS5 lookup of the strongest terms inside one chat session."""
        if not getattr(self, "fts_available", False) or not session_id:
            return []
        query = self._fts_query(terms)
        if not query:
            return []
        try:
            rows = self.db.get_connection().execute(
                """
                SELECT gn.id AS node_id, gn.label, gn.node_type, gn.attributes_json,
                       gn.score_importance, gn.usage_count, gn.last_used_at,
                       ne.text_content, ne.token_count, bm25(memory_fts) AS rank
                FROM memory_fts
                JOIN node_embeddings AS ne ON ne.rowid = memory_fts.rowid
                JOIN graph_nodes AS gn ON gn.id = ne.node_id
                WHERE memory_fts MATCH ? AND gn.project_id = ? AND gn.user_id = ?
                  AND json_extract(gn.attributes_json, '$.session_id') = ?
                ORDER BY rank LIMIT ?
                """,
                (query, project_id, user_id, session_id, int(limit)),
            ).fetchall()
        except Exception as exc:
            logger.warning("FTS memory search failed: %s", exc)
            return []
        return [dict(row) for row in rows]

    def _ensure_stable_vectors(self) -> None:
        """Rebuild legacy vectors once because Python hash() changes between processes."""
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT value FROM memory_embedding_meta WHERE key='vector_algorithm'"
        ).fetchone()
        if row and row["value"] == "stable-blake2b-v2":
            return

        rows = conn.execute(
            "SELECT node_id, text_content FROM node_embeddings"
        ).fetchall()
        rebuilt = 0
        for item in rows:
            try:
                vector = self.embedding_engine.get_embedding(str(item["text_content"] or "")[:5000])
                conn.execute(
                    "UPDATE node_embeddings SET vector_json=? WHERE node_id=?",
                    (json.dumps(vector), item["node_id"]),
                )
                rebuilt += 1
            except Exception as exc:
                conn.execute(
                    "UPDATE node_embeddings SET vector_json=NULL WHERE node_id=?",
                    (item["node_id"],),
                )
                logger.warning("Could not rebuild memory vector for %s: %s", item["node_id"], exc)

        conn.execute(
            """
            INSERT INTO memory_embedding_meta (key, value)
            VALUES ('vector_algorithm', 'stable-blake2b-v2')
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
            """
        )
        conn.commit()
        if rows:
            logger.info("Rebuilt %s legacy Graph Memory vectors using stable embeddings", rebuilt)

    def index_text(self, node_id: str, text_content: str) -> bool:
        # Lexical memory must survive even when an embedding model is unavailable.
        stored_text = str(text_content or "")[:5000]
        if not stored_text:
            return False
        vector_json = None
        try:
            vector_json = json.dumps(self.embedding_engine.get_embedding(stored_text))
        except Exception as exc:
            logger.warning("Embedding unavailable for memory node %s; storing lexical text: %s", node_id, exc)

        try:
            conn = self.db.get_connection()
            conn.execute(
                """
                INSERT INTO node_embeddings (node_id, text_content, vector_json, token_count)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(node_id) DO UPDATE SET
                    text_content=excluded.text_content,
                    vector_json=excluded.vector_json,
                    token_count=excluded.token_count
                """,
                (node_id, stored_text, vector_json, count_tokens(stored_text))
            )
            conn.commit()
            return True
        except Exception as exc:
            logger.error("Failed to persist memory text for node %s: %s", node_id, exc)
            return False

    def hybrid_search(
        self, query: str, project_id: str, top_k: int = 10,
        user_id: str = "",
        session_id: str = "",
    ) -> List[Dict[str, Any]]:
        """Return memory candidates from exactly one chat session."""
        terms = list(dict.fromkeys(
            token.lower() for token in re.findall(r"[\w-]{3,}", query or "")
        ))[:12]
        try:
            query_vec = self.embedding_engine.get_embedding(query) if query else []
        except Exception as exc:
            logger.warning("Memory query embedding failed; using lexical retrieval: %s", exc)
            query_vec = []

        conn = self.db.get_connection()
        scope_sql = "gn.project_id = ?"
        scope_params: list = [project_id]
        if user_id:
            scope_sql += " AND gn.user_id = ?"
            scope_params.append(user_id)
        if not session_id:
            return []
        scope_sql += " AND json_extract(gn.attributes_json, '$.session_id') = ?"
        scope_params.append(session_id)

        rows = conn.execute(
            f"""
            SELECT gn.id AS node_id, gn.label, gn.node_type, gn.attributes_json,
                   gn.score_importance, gn.usage_count, gn.last_used_at,
                   ne.text_content, ne.token_count, ne.vector_json
            FROM graph_nodes AS gn
            LEFT JOIN node_embeddings AS ne ON ne.node_id = gn.id
            WHERE {scope_sql}
            ORDER BY gn.score_importance DESC, gn.usage_count DESC, gn.last_used_at DESC
            """,
            scope_params,
        ).fetchall()

        ranked = []
        for row in rows:
            item = dict(row)
            searchable = " ".join((
                str(item.get("label") or ""),
                str(item.get("node_type") or ""),
                str(item.get("text_content") or ""),
                str(item.get("attributes_json") or ""),
            )).lower()
            lexical_hits = sum(1 for term in terms if term in searchable)
            lexical_score = lexical_hits / max(1, len(terms))
            vector_score = 0.0
            vector_json = item.get("vector_json")
            if query_vec and vector_json:
                try:
                    stored_vec = json.loads(vector_json)
                    if len(stored_vec) == len(query_vec):
                        vector_score = sum(float(a) * float(b) for a, b in zip(query_vec, stored_vec))
                except (TypeError, ValueError):
                    vector_score = 0.0
            item["score"] = (0.65 * vector_score) + (0.35 * lexical_score)
            item["vector_score"] = vector_score
            item["lexical_score"] = lexical_score
            item.pop("vector_json", None)
            ranked.append(item)

        ranked.sort(key=lambda item: item.get("score", 0.0), reverse=True)
        return ranked[:max(1, int(top_k))]

    def get_text_for_nodes(
        self, node_ids: List[str], project_id: str, user_id: str,
        session_id: str = "",
    ) -> Dict[str, str]:
        """Load indexed text only for nodes in the requested chat session."""
        ids = list(dict.fromkeys(str(value) for value in node_ids if value))
        if not ids or not session_id:
            return {}
        placeholders = ",".join("?" for _ in ids)
        rows = self.db.get_connection().execute(
            f"""
            SELECT ne.node_id, ne.text_content
            FROM node_embeddings AS ne
            JOIN graph_nodes AS gn ON gn.id = ne.node_id
            WHERE gn.project_id = ? AND gn.user_id = ?
              AND json_extract(gn.attributes_json, '$.session_id') = ?
              AND ne.node_id IN ({placeholders})
            """,
            [project_id, user_id, session_id, *ids],
        ).fetchall()
        return {str(row["node_id"]): str(row["text_content"] or "") for row in rows}
