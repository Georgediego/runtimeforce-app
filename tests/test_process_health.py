"""R5: bounded resources over many tasks, readable failures, health probe."""
import asyncio
import gc
import os
import threading

import pytest

from app.core import self_check
from app.repository.conversation_db_repository import ConversationDBRepository
from app.repository.db_connection import DatabaseConnectionManager
from app.services.agent import agent_loop_coordinator as coordinator_module
from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator
from app.services.llm.llm_orchestrator_service import LLMOrchestratorService
from app.services.llm.llm_rotation_service import LLMRotationService
from app.services.llm.llm_router_service import LLMRouterService
from tests import reliability_harness as h

TEST_MASTER_KEY = b"runtimeforce-test-master-key-32!"


def _rss_kb():
    with open("/proc/self/status") as handle:
        return next(int(line.split()[1]) for line in handle if line.startswith("VmRSS:"))


def _fds():
    return len(os.listdir("/proc/self/fd"))


@pytest.fixture
def db(tmp_path):
    return DatabaseConnectionManager(str(tmp_path / "runtime.db"), master_key=TEST_MASTER_KEY)


def _coordinator(monkeypatch, task, db):
    providers = h.FakeProviders(task, h.Scenario("baseline"))
    executed = []
    h._install_fakes(monkeypatch, providers, executed)
    rotation = LLMRotationService()
    registry, keys = h.Registry(h.MODELS), h.ProviderKeys(h.MODELS)
    coordinator = AgentLoopCoordinator(
        LLMOrchestratorService(keys, registry, rotation),
        conversation_repo=ConversationDBRepository(db), provider_keys_repo=keys,
        llm_router=LLMRouterService(registry, rotation), rotation_service=rotation,
    )
    return coordinator, providers


async def _run(coordinator, session_id, prompt):
    events = []
    async for event in coordinator.run_agent_loop(
        session_id=session_id, messages=[{"role": "user", "content": prompt}],
        driver=h.Driver(), strategy="auto", features=h.ALL_FEATURES,
    ):
        events.append(event)
    return events


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="needs /proc")
def test_fifty_consecutive_tasks_keep_resources_bounded(monkeypatch, db):
    tasks = [t for t in h.TASKS if t.name in ("read_file", "write_file", "run_command", "search", "multi_step")]
    coordinator, providers = _coordinator(monkeypatch, tasks[0], db)

    def run_batch(start, count):
        for n in range(start, start + count):
            task = tasks[n % len(tasks)]
            providers.task = task
            events = asyncio.run(_run(coordinator, f"soak-{n}", task.prompt))
            streamed = "".join(str(e.get("content") or "") for e in events if e.get("status") == "streaming")
            assert f"{h.FINAL_MARKER}:{task.name}" in streamed, events[-3:]

    run_batch(0, 10)  # warm-up: imports, caches, first DB pages
    gc.collect()
    rss0, threads0, fds0 = _rss_kb(), threading.active_count(), _fds()
    db_size0 = os.path.getsize(db.db_path)
    run_batch(10, 50)
    gc.collect()
    rss1, threads1, fds1 = _rss_kb(), threading.active_count(), _fds()
    db_size1 = os.path.getsize(db.db_path)
    print(f"SOAK rss {rss0}->{rss1} KB threads {threads0}->{threads1} fds {fds0}->{fds1} db {db_size0}->{db_size1}")

    assert threads1 <= threads0 + 2
    assert fds1 <= fds0 + 5
    assert rss1 - rss0 < 60_000  # < 60 MB for 50 tasks
    assert db_size1 - db_size0 < 3_000_000  # chat rows only, ~ tens of KB per task
    # per-process bookkeeping must not grow with the number of tasks
    assert len(coordinator._usage_meter._tasks) <= 64
    assert len(coordinator._cooldown_models) <= len(h.MODELS)


def test_unhandled_exception_ends_the_task_with_a_clear_message(monkeypatch, db):
    task = h.TASKS[1]
    coordinator, _ = _coordinator(monkeypatch, task, db)

    def boom(*args, **kwargs):
        raise KeyError("unexpected")

    monkeypatch.setattr(coordinator, "_prepare_messages_for_model", boom)
    events = asyncio.run(_run(coordinator, "crash-1", task.prompt))
    assert events[-1] == {"status": "done"}
    error = next(e for e in events if e.get("error_code") == "INTERNAL_ERROR")
    assert "internal error (KeyError)" in error["error"] and "retry" in error["error"]
    stored = ConversationDBRepository(db).get_session_messages("crash-1")
    assert any("internal error" in str(m.get("content")) for m in stored)


class _Container:
    def __init__(self, db):
        self.db_manager = db


def test_health_reports_states_without_secrets(db):
    report = self_check.run_self_check(_Container(db))
    names = {c["name"]: c["state"] for c in report["checks"]}
    assert names["database"] == names["data_dir"] == names["encryption_key"] == "ok"
    assert names["provider_config"] == "warn" and report["status"] == "degraded"
    assert TEST_MASTER_KEY.decode() not in str(report)


def test_self_check_fails_fast_with_a_readable_message(db, monkeypatch):
    monkeypatch.setattr(db, "_master_key", b"short")
    report = self_check.run_self_check(_Container(db))
    assert report["status"] == "fail"
    assert self_check.fatal_summary(report) == "RuntimeForce cannot start. encryption_key: master key missing or invalid"


def test_health_endpoint_returns_503_when_the_database_is_broken(monkeypatch):
    from fastapi.testclient import TestClient
    from app import main

    class Broken:
        db_path = "/nonexistent/runtime.db"
        _master_key = b"x" * 32

        def get_connection(self):
            raise RuntimeError("file is not a database")

    monkeypatch.setattr(main.container, "db_manager", Broken())
    response = TestClient(main.app).get("/health")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "fail"
    assert any(c["name"] == "database" and "file is not a database" in c["detail"] for c in body["checks"])


def test_restart_policy_drop_in_is_installed_once(tmp_path):
    from app.core import service_unit
    unit_dir = tmp_path / "systemd" / "user"
    assert service_unit.ensure_restart_policy(str(tmp_path), reload=False) == "skipped"
    unit_dir.mkdir(parents=True)
    (unit_dir / service_unit.UNIT_NAME).write_text("[Service]\nRestart=on-failure\nRestartSec=3\n")
    assert service_unit.ensure_restart_policy(str(tmp_path), reload=False) == "installed"
    text = (unit_dir / f"{service_unit.UNIT_NAME}.d" / service_unit.DROPIN_NAME).read_text()
    assert "StartLimitBurst=10" in text and "RestartMaxDelaySec=120" in text
    assert service_unit.ensure_restart_policy(str(tmp_path), reload=False) == "current"
