"""R7.2: need-to-know retrieval on a fixture session with unrelated topics."""
import statistics

import pytest

from app.services.memory import memory_retrieval_service as retrieval
from tests.memory_fixture import QUERIES, build, evaluate


@pytest.fixture(scope="module")
def rows(tmp_path_factory):
    db, builder, topic_of = build(tmp_path_factory.mktemp("mem"))
    result = evaluate(builder, topic_of)
    for row in result:
        print(f"{row['prompt'][:48]:48} topic={row['topic']} nodes={row['nodes']} tokens={row['tokens']} "
              f"precision={row['precision']:.2f} recall={row['recall']} ms={row['ms']:.0f}")
    return result


def test_trivial_prompts_get_no_memory(rows):
    for row in rows:
        if row["topic"] is None:
            assert row["tokens"] == 0 and row["nodes"] == 0, row["prompt"]


def test_relevant_prompts_get_their_topic_and_little_else(rows):
    content = [r for r in rows if r["topic"]]
    for row in content:
        assert row["nodes"] >= 1, row["prompt"]
        assert row["precision"] >= 0.75, (row["prompt"], row["precision"])
    assert statistics.mean(r["recall"] for r in content) >= 0.6


def test_russian_prompt_finds_russian_memory(rows):
    row = next(r for r in rows if r["topic"] == "migration")
    assert "user_email" in row["context"] and row["precision"] == 1.0


def test_nodes_are_never_cut_and_budget_holds(tmp_path):
    db, builder, topic_of = build(tmp_path)
    for budget in (60, 150, 400):
        for row in evaluate(builder, topic_of, budget=budget):
            assert row["tokens"] <= budget
            if row["context"]:
                assert "[...graph memory capped...]" not in row["context"]
                assert all(line.startswith(("###", "(", "- [", "  ")) for line in row["context"].splitlines())


def test_assembly_latency(rows):
    assert sorted(r["ms"] for r in rows)[int(len(rows) * 0.95) - 1] < 150


@pytest.mark.parametrize("prompt,needed", [
    ("привет", False), ("Спасибо!", False), ("ok", False), ("", False),
    ("исправь ошибку как раньше", True), ("fix the same error again", True),
    ("Refactor parse_config", True),
])
def test_gate(prompt, needed):
    assert retrieval.gate(prompt)[0] is needed


def test_depth_rules():
    assert retrieval.depth_for("Почему падает тест? Отладь ошибку") == 2
    assert retrieval.depth_for("Rename the button label") == 1


def test_relevance_floor_drops_everything_weak():
    nodes = [{"id": "a", "label": "nginx proxy", "text_content": "proxy_pass 8080", "node_type": "ChatMessage"},
             {"id": "b", "label": "button color", "text_content": "green", "node_type": "ChatMessage"}]
    assert retrieval.select(nodes, retrieval.terms_of("database migration")) == []
    assert [n["id"] for n in retrieval.select(nodes, retrieval.terms_of("nginx proxy"))] == ["a"]
