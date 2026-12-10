"""Shared fixture: one chat session with memory on several unrelated topics."""
import asyncio
import time

from app.repository.db_connection import DatabaseConnectionManager
from app.repository.decision_db_repository import DecisionDBRepository
from app.repository.embeddings_db_repository import EmbeddingsDBRepository
from app.repository.graph_db_repository import GraphDBRepository
from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator
from app.services.memory.context_builder_service import ContextBuilderService
from app.services.memory.context_cache_service import ContextCacheService
from app.services.memory.graph_memory_service import GraphMemoryService
from app.services.memory.graph_traversal_service import GraphTraversalService
from app.services.memory.local_embedding_service import LocalEmbeddingService

TEST_MASTER_KEY = b"runtimeforce-test-master-key-32!"
USER, PROJECT, SESSION = "u1", "p1", "s1"

TOPICS = {
    "config": [
        ("user", "parse_config in settings.py raises KeyError 'database_url' when the env file is missing"),
        ("assistant", "The KeyError comes from parse_config reading settings['database_url'] without a default; I added a fallback."),
        ("tool", "read_workspace_file settings.py: def parse_config(path): data = load(path); return data['database_url']"),
        ("assistant", "Fixed parse_config: it now returns None for database_url and logs a warning; tests in test_settings.py pass."),
        ("tool", "execute_command pytest tests/test_settings.py: 6 passed"),
    ],
    "deploy": [
        ("user", "Deploy the site behind nginx with a reverse proxy to port 8080 and enable gzip"),
        ("assistant", "I wrote /etc/nginx/sites-available/app with proxy_pass http://127.0.0.1:8080 and gzip on."),
        ("tool", "execute_command nginx -t: syntax is ok, test is successful"),
        ("assistant", "nginx reloaded; the site answers on port 80 and proxies to the app on 8080."),
    ],
    "styles": [
        ("user", "Make the submit button green and round its corners in styles.css"),
        ("assistant", "Changed .btn-submit to background #2e7d32 and border-radius 8px in styles.css."),
        ("tool", "write_workspace_file styles.css: .btn-submit { background: #2e7d32; border-radius: 8px; }"),
    ],
    "migration": [
        ("user", "Миграция базы данных падает с ошибкой: столбец user_email уже существует"),
        ("assistant", "Ошибка миграции: столбец user_email добавлялся дважды. Я сделал миграцию идемпотентной через проверку PRAGMA table_info."),
        ("tool", "execute_command alembic upgrade head: миграция 0042 применена успешно"),
        ("assistant", "Миграция базы данных теперь проходит, столбец user_email создаётся один раз."),
    ],
    "billing": [
        ("user", "Add a monthly invoice PDF export to the billing page"),
        ("assistant", "Invoice export uses weasyprint; the billing page has a Download PDF button for each month."),
        ("tool", "execute_command pip install weasyprint: Successfully installed weasyprint-62.3"),
    ],
}

QUERIES = [
    # prompt, relevant topic (None: memory should not be injected)
    ("Why does parse_config fail with KeyError database_url again?", "config"),
    ("Почему снова падает миграция базы данных с user_email?", "migration"),
    ("Check the nginx reverse proxy config for port 8080", "deploy"),
    ("Make the submit button in styles.css a bit darker", "styles"),
    ("How is the invoice PDF export implemented on the billing page?", "billing"),
    ("привет", None),
    ("спасибо!", None),
    ("ok", None),
    ("Thanks, that works", None),
    ("Write a haiku about autumn leaves", None),
]


class HashEngine(LocalEmbeddingService):
    """The production engine without the network tokenizer (hash vectorizer path)."""

    def __init__(self):
        self.model_path = None
        self.session = None
        self.tokenizer = None


def build(tmp_path, filler: int = 40):
    db = DatabaseConnectionManager(str(tmp_path / "runtime.db"), master_key=TEST_MASTER_KEY)
    graph = GraphDBRepository(db)
    embeddings = EmbeddingsDBRepository(db, embedding_engine=HashEngine())
    memory = GraphMemoryService(graph, embeddings)
    builder = ContextBuilderService(memory, DecisionDBRepository(db), GraphTraversalService(graph),
                                    ContextCacheService(), embeddings)
    coordinator = AgentLoopCoordinator(None, graph_memory=memory)
    topic_of = {}
    message_id = 0
    items = [(topic, role, text) for topic, entries in TOPICS.items() for role, text in entries]
    items += [("filler", "user", f"Rename variable tmp{n} to buffer{n} in utils_{n}.py") for n in range(filler)]
    for topic, role, text in items:
        if role == "tool":
            name, _, body = text.partition(" ")
            message_id += 1
            coordinator._persist_tool_result_memory(
                session_id=SESSION, user_id=USER, project_id=PROJECT, tool_id=f"t{message_id}",
                tool_name=name, arguments="{}", result={"success": True, "message": body[:80], "stdout": body})
            node_id = memory.scoped_node_id(USER, PROJECT, "tool-result", f"{SESSION}:t{message_id}")
        else:
            message_id += 1
            coordinator._persist_chat_message_memory(
                message_id=message_id, session_id=SESSION, user_id=USER, project_id=PROJECT, role=role, content=text)
            node_id = f"chat-message-{message_id}"
        topic_of[node_id] = topic
    return db, builder, topic_of


def evaluate(builder, topic_of, budget=3000):
    rows = []
    for prompt, topic in QUERIES:
        started = time.perf_counter()
        result = asyncio.run(builder.build_optimal_context(prompt, SESSION, USER, PROJECT, max_context_tokens=budget))
        ms = (time.perf_counter() - started) * 1000
        injected = [n for n in result["active_node_ids"] if n in topic_of]
        relevant_total = sum(1 for t in topic_of.values() if t == topic) if topic else 0
        hits = sum(1 for n in injected if topic and topic_of[n] == topic)
        from app.services.memory.token_estimator import estimate_tokens
        rows.append({
            "prompt": prompt, "topic": topic, "nodes": len(injected),
            "tokens": estimate_tokens(result["compiled_memory_context"]),
            "precision": (hits / len(injected)) if injected else (1.0 if topic is None else 0.0),
            "recall": (hits / relevant_total) if relevant_total else None,
            "ms": ms, "context": result["compiled_memory_context"],
        })
    return rows
