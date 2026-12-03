import sqlite3

from app.repository.embeddings_db_repository import EmbeddingsDBRepository
from app.services.memory.graph_memory_service import GraphMemoryService
from app.services.memory.local_embedding_service import LocalEmbeddingService


class FakeDB:
    def __init__(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row

    def get_connection(self):
        return self.connection


class FakeEmbeddingEngine:
    def get_embedding(self, text):
        if "embedding-failure" in text:
            raise RuntimeError("Embedding unavailable")
        return [1.0, 0.0] if "alpha" in text.lower() else [0.0, 1.0]


def make_repository():
    db = FakeDB()
    db.get_connection().execute(
        """
        CREATE TABLE graph_nodes (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            node_type TEXT NOT NULL,
            label TEXT NOT NULL,
            attributes_json TEXT,
            score_importance REAL DEFAULT 1.0,
            usage_count INTEGER DEFAULT 1,
            last_used_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    db.get_connection().executemany(
        """
        INSERT INTO graph_nodes
            (id, user_id, project_id, node_type, label, attributes_json)
        VALUES (?, ?, ?, 'Note', ?, '{"session_id":"session-a"}')
        """,
        [
            ("alpha-owner", "user-a", "project-a", "Alpha project decision"),
            ("alpha-other-user", "user-b", "project-a", "Alpha private note"),
            ("alpha-other-project", "user-a", "project-b", "Alpha unrelated project"),
        ],
    )
    db.get_connection().commit()
    repo = EmbeddingsDBRepository(db, FakeEmbeddingEngine())
    repo.index_text("alpha-owner", "Alpha decision: keep the graph persistent")
    repo.index_text("alpha-other-user", "Alpha private note")
    repo.index_text("alpha-other-project", "Alpha other project")
    return repo


def test_hybrid_search_is_scoped_to_user_and_project():
    repo = make_repository()

    results = repo.hybrid_search("alpha decision", "project-a", user_id="user-a", session_id="session-a")

    assert results
    assert {item["node_id"] for item in results} == {"alpha-owner"}


def test_hybrid_search_falls_back_to_lexical_when_embedding_fails():
    repo = make_repository()

    results = repo.hybrid_search(
        "embedding-failure alpha decision",
        "project-a",
        user_id="user-a",
        session_id="session-a",
    )

    assert results
    assert results[0]["node_id"] == "alpha-owner"


def test_get_text_for_nodes_respects_user_and_project_scope():
    repo = make_repository()

    text = repo.get_text_for_nodes(
        ["alpha-owner", "alpha-other-user", "alpha-other-project"],
        "project-a",
        "user-a",
        session_id="session-a",
    )

    assert set(text) == {"alpha-owner"}
    assert "persistent" in text["alpha-owner"]



def test_scoped_graph_node_ids_do_not_collide_between_projects_or_users():
    first = GraphMemoryService.scoped_node_id("user-a", "project-a", "file", "src/main.py")
    other_project = GraphMemoryService.scoped_node_id("user-a", "project-b", "file", "src/main.py")
    other_user = GraphMemoryService.scoped_node_id("user-b", "project-a", "file", "src/main.py")

    assert len({first, other_project, other_user}) == 3


def test_fallback_embeddings_are_deterministic():
    service = LocalEmbeddingService.__new__(LocalEmbeddingService)

    first = service._hash_vectorizer_fallback("RuntimeForce graph memory survives restart")
    second = service._hash_vectorizer_fallback("RuntimeForce graph memory survives restart")

    assert first == second


def test_hybrid_search_fails_closed_without_session_id():
    repo = make_repository()
    assert repo.hybrid_search("alpha decision", "project-a", user_id="user-a") == []


def test_hybrid_search_never_returns_another_chat_session():
    repo = make_repository()
    conn = repo.db.get_connection()
    conn.execute(
        """
        INSERT INTO graph_nodes
            (id, user_id, project_id, node_type, label, attributes_json)
        VALUES ('alpha-other-session', 'user-a', 'project-a', 'Note',
                'Alpha decision from another chat', '{"session_id":"session-b"}')
        """
    )
    conn.commit()
    repo.index_text("alpha-other-session", "Alpha decision from another chat")
    results = repo.hybrid_search(
        "alpha decision", "project-a", user_id="user-a", session_id="session-a"
    )
    assert "alpha-other-session" not in {item["node_id"] for item in results}
