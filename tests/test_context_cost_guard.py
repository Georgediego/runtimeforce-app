"""R4: long tasks stay inside the context window and the token budget."""
import base64
import json

import pytest

from app.services.agent import agent_loop_coordinator as coordinator_module
from app.services.agent.context_guard import (
    EXPIRED_SCREENSHOT_NOTE, MEMORY_CONTEXT_MAX_CHARS, UsageMeter, cap_history_message,
    cap_memory_context, expire_screenshots,
)
from tests import reliability_harness as h

BIG_OUTPUT = "line of tool output with some data 0123456789\n" * 700  # ~32k chars per step
TINY_JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8" + b"x" * 60_000).decode()


def _long_run(monkeypatch, task, meter, dispatch_result):
    """Run a task through the real loop; record every provider request body."""
    requests = []
    original_install = h._install_fakes

    def install(mp, providers, executed):
        original_install(mp, providers, executed)
        original_handle = providers.handle

        async def recording_handle(request):
            requests.append((h.PROVIDER_OF_HOST.get(request.url.host, ""), request.content.decode("utf-8", "replace")))
            return await original_handle(request)

        providers.handle = recording_handle

        async def dispatch(name, arguments_json, driver, user_id="default_user"):
            executed.append((name, json.dumps(json.loads(arguments_json or "{}"), ensure_ascii=False)))
            return dispatch_result(name)

        mp.setattr(coordinator_module.ToolDispatcherService, "dispatch", staticmethod(dispatch))

    monkeypatch.setattr(h, "_install_fakes", install)
    monkeypatch.setattr(coordinator_module, "UsageMeter", lambda path=None: meter)
    return h.run_one(task, h.Scenario("baseline"), monkeypatch), requests


READ_TASK = h.Task(
    "long_read", "Read the fifteen log files logs/part01.log … logs/part15.log and summarize all of them.",
    [("read_workspace_file", {"path": f"logs/part{i:02d}.log"}) for i in range(1, 16)],
)


def test_long_task_stays_under_context_limit_and_task_budget(monkeypatch):
    meter = UsageMeter(path=None, task_budget=600_000, daily_budget=0)
    result, requests = _long_run(
        monkeypatch, READ_TASK, meter, lambda name: {"success": True, "content": BIG_OUTPUT},
    )
    assert result.outcome == "completed", result.message
    assert "context" not in result.message.lower()
    limits = {"groq": 7000, "openrouter": 14000, "gemini": 24000}  # coordinator per-request ceilings
    assert len(requests) >= 16
    for provider, body in requests:
        assert len(body) / 2.2 <= limits[provider] * 1.05, (provider, len(body))
    snapshot = meter.snapshot()
    assert 0 < snapshot["input"] + snapshot["output"] < 600_000
    assert snapshot["requests"] == len(requests)


def test_task_stops_with_a_clear_message_when_its_budget_is_used(monkeypatch):
    meter = UsageMeter(path=None, task_budget=40_000, daily_budget=0)
    result, requests = _long_run(
        monkeypatch, READ_TASK, meter, lambda name: {"success": True, "content": BIG_OUTPUT},
    )
    assert result.outcome == "clear_error"
    assert "token budget" in result.message
    assert meter.snapshot()["input"] <= 40_000
    assert len(requests) < 16


def test_daily_budget_blocks_new_requests(monkeypatch):
    meter = UsageMeter(path=None, task_budget=0, daily_budget=1_000)
    result, requests = _long_run(
        monkeypatch, h.TASKS[1], meter, lambda name: {"success": True, "content": "hi"},
    )
    assert result.outcome == "clear_error" and "Today's token budget" in result.message
    assert requests == []


def test_only_the_newest_screenshot_is_sent(monkeypatch):
    steps = [("desktop_screenshot", {"reason": f"check step {i}"}) for i in range(1, 7)]
    task = h.Task("desktop_long", "Take a screenshot of my desktop and describe what windows are open.", steps)
    meter = UsageMeter(path=None, task_budget=0, daily_budget=0)
    result, requests = _long_run(
        monkeypatch, task, meter,
        lambda name: {"success": True, "message": "screenshot taken", "image_data_url": TINY_JPEG},
    )
    marker = TINY_JPEG.split(",", 1)[1][:64]  # provider-neutral: OpenAI data URL or Gemini inline_data
    image_counts = [body.count(marker) for _provider, body in requests]
    assert result.outcome == "completed", result.message
    assert max(image_counts) == 1, image_counts


# ---------------------------------------------------------------- unit checks

def test_expire_screenshots_keeps_text_and_newest_image():
    image = lambda n: {"role": "user", "content": [{"type": "text", "text": f"shot {n}"},
                                                    {"type": "image_url", "image_url": {"url": TINY_JPEG}}]}
    messages = [{"role": "system", "content": "s"}, image(1), image(2), image(3)]
    out = expire_screenshots(messages)
    assert out[1]["content"] == f"shot 1\n{EXPIRED_SCREENSHOT_NOTE}"
    assert isinstance(out[3]["content"], list)
    assert isinstance(messages[1]["content"], list)  # input untouched


def test_memory_and_history_caps_keep_head_and_tail():
    memory = "HEAD" + "m" * 50_000 + "TAIL"
    capped = cap_memory_context(memory)
    assert len(capped) <= MEMORY_CONTEXT_MAX_CHARS and capped.startswith("HEAD") and capped.endswith("TAIL")
    message = cap_history_message({"role": "assistant", "content": "A" + "x" * 40_000 + "Z"})
    assert len(message["content"]) <= 6_000 and message["content"].endswith("Z")


def test_meter_persists_numbers_only_and_resets_daily(tmp_path, monkeypatch):
    path = tmp_path / "usage_meter.json"
    meter = UsageMeter(path=str(path), task_budget=0, daily_budget=0)
    meter.record("t1", input_tokens=1200, output_tokens=300)
    data = json.loads(path.read_text())
    assert set(data) == {"day", "input", "output", "requests"}
    assert UsageMeter(path=str(path)).daily_total() == 1500
    data["day"] = "2000-01-01"
    path.write_text(json.dumps(data))
    assert UsageMeter(path=str(path)).daily_total() == 0
