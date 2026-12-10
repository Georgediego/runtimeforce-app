"""R1: the real orchestrator loop under injected provider failures.

Default run: every failure scenario with two tasks (fast). Full matrix
(10 tasks x 20 scenarios): RF_RELIABILITY_FULL=1, or scripts/reliability_report.py.
Targets: >= 9/10 tasks complete or end with an actionable message; no hangs,
no silent failures, no duplicated tool executions, no partial output of a
failed candidate in the UI stream or stored history.
"""
import os

import pytest

from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator
from tests import reliability_harness as h

FULL = os.environ.get("RF_RELIABILITY_FULL") == "1"
TASKS = h.TASKS if FULL else [t for t in h.TASKS if t.name in ("run_command", "browser_read")]


@pytest.mark.parametrize("scenario", h.SCENARIOS, ids=lambda s: s.name)
def test_orchestrator_survives_injected_failures(scenario, monkeypatch):
    results = []
    for task in TASKS:
        with monkeypatch.context() as mp:
            results.append(h.run_one(task, scenario, mp))
    summary = h.summarize(results)
    details = [(r.task, r.outcome, r.message[:200]) for r in results]
    assert summary["hangs"] == 0, details
    assert summary["silent"] == 0, details
    assert summary["duplicates"] == 0, details
    assert summary["leaks"] == 0, details
    assert summary["ok"] >= len(results) * 0.9, details
    if scenario.expect == "complete":
        assert all(r.outcome == "completed" for r in results), details


@pytest.mark.parametrize("prompt,build", [
    ("Open https://example.com in the browser and tell me the page title.", False),
    ("Find the price of the cheapest flight on this website.", False),
    ("Открой сайт example.com и скажи заголовок страницы", False),
    ("Build a todo app and test it in the browser on localhost.", True),
    ("Create a landing page and verify it in the browser.", True),
    ("Создай веб-приложение и протестируй его в браузере", True),
])
def test_browser_evidence_checklist_applies_only_to_building_web_apps(prompt, build, monkeypatch):
    missing_for_read = AgentLoopCoordinator._browser_task_missing_steps({"browser_navigate"}, build_task=False)
    assert missing_for_read == []
    assert AgentLoopCoordinator._browser_task_missing_steps(set(), build_task=False) == ["open the page in the browser"]
    assert "create the app files" in AgentLoopCoordinator._browser_task_missing_steps({"browser_navigate"}, build_task=True)
    result = h.run_one(
        h.Task("probe", prompt, [("browser_navigate", {"url": "https://example.com"})]),
        h.Scenario("baseline"), monkeypatch,
    )
    if build:
        assert result.outcome == "clear_error" and "Try again" in result.message
    else:
        assert result.outcome == "completed", result
