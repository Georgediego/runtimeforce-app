"""R7.3: token estimates against the BPE reference (cl100k) and R1 request bodies."""
import json
import os

import pytest

from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator
from app.services.memory import token_estimator as te
from tests import reliability_harness as h

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _corpus():
    samples = {
        "en_docs": open(os.path.join(ROOT, "docs", "RELIABILITY.md"), encoding="utf-8").read()[:6000],
        "python": open(os.path.join(ROOT, "app", "services", "memory", "memory_retrieval_service.py"), encoding="utf-8").read()[:6000],
        "js": open(os.path.join(ROOT, "app", "static", "js", "components", "settings_ui_controller.js"), encoding="utf-8").read()[:6000],
        "ru_prose": "Миграция базы данных падает с ошибкой: столбец уже существует. Я сделал миграцию идемпотентной. " * 40,
        "ru_mixed": "Проверь функцию parse_config в settings.py: KeyError 'database_url' при запуске pytest -q (3 failed). " * 30,
        "json": json.dumps([{"role": "tool", "content": {"path": "src/app.py", "lines": list(range(40)), "ok": True}}] * 15),
    }
    return samples


def _reference(text):
    import litellm  # noqa: F401
    import tiktoken
    return len(tiktoken.get_encoding("cl100k_base").encode(text, disallowed_special=()))


@pytest.mark.parametrize("name", list(_corpus()))
def test_estimate_is_within_fifteen_percent_and_never_below(name):
    text = _corpus()[name]
    reference = _reference(text)
    estimate = te.estimate_tokens(text)
    assert reference <= estimate <= reference * 1.15, (name, reference, estimate)


@pytest.mark.parametrize("name", list(_corpus()))
def test_heuristic_fallback_is_safe(name, monkeypatch):
    text = _corpus()[name]
    reference = _reference(text)
    monkeypatch.setattr(te, "_encoder", None)
    monkeypatch.setattr(te, "_encoder_failed", True)
    estimate = te.estimate_tokens(text)
    # fallback only: may waste budget (up to +65%), must not underestimate by more than 10%
    assert reference * 0.9 <= estimate <= reference * 1.65, (name, reference, estimate)


def test_node_token_counts_are_stored_at_index_time(tmp_path):
    from tests.memory_fixture import build
    db, builder, topic_of = build(tmp_path, filler=0)
    rows = db.get_connection().execute("SELECT text_content, token_count FROM node_embeddings").fetchall()
    assert rows and all(row[1] == te.count_tokens(row[0]) for row in rows)


def test_request_estimates_on_r1_bodies(monkeypatch):
    """Old len/2.2 vs new estimate, against the BPE count of the same request messages."""
    bodies = []
    original = h._install_fakes

    def install(mp, providers, executed):
        original(mp, providers, executed)
        handle = providers.handle

        async def recording(request):
            body = json.loads(request.content or b"{}")
            if "messages" in body:
                bodies.append(body)
            return await handle(request)
        providers.handle = recording

    monkeypatch.setattr(h, "_install_fakes", install)
    for task in h.TASKS:
        h.run_one(task, h.Scenario("baseline"), monkeypatch)
    old_errors, new_errors = [], []
    for body in bodies:
        messages, tools = body["messages"], body.get("tools") or []
        payload = json.dumps({"messages": messages, "tools": tools}, ensure_ascii=False, separators=(",", ":"))
        reference = _reference(payload)
        old = int(len(payload) / 2.2) + len(messages) * 16 + len(tools) * 32
        new = AgentLoopCoordinator._estimate_request_tokens(messages, tools)
        old_errors.append(old / reference - 1)
        new_errors.append(new / reference - 1)
    mean = lambda values: sum(values) / len(values)
    print(f"R73 requests={len(bodies)} old_mean_err={mean(old_errors):+.2f} new_mean_err={mean(new_errors):+.2f} "
          f"new_min={min(new_errors):+.2f} new_max={max(new_errors):+.2f}")
    assert min(new_errors) >= 0.0  # never underestimates
    assert mean(new_errors) < 0.15
