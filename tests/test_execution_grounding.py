"""The agent may only report command output that a tool actually returned."""
import asyncio
import json

import pytest

from app.services.agent import agent_loop_coordinator as coordinator_module
from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator
from app.services.agent.execution_claim_verifier import (
    CommandRecord, extract_output_claims, guard_shell_command, state_only_note, verify_answer,
)
from app.tools.tool_shell_executors import ToolShellExecutors

from tests.test_coordinator_candidate_failover import (
    FakeConversationRepo, FakeProviderKeys, FakeRouter, _model,
)


# ---------------------------------------------------------------- shell guard

@pytest.mark.parametrize("command", [
    "su - flhunterbot",
    "su flhunterbot",
    "su",
    "sudo -i",
    "sudo -i -u flhunterbot",
    "sudo -iu flhunterbot",
    "sudo -u flhunterbot -i",
    "sudo su - flhunterbot",
    "bash",
    "bash -l",
    "id && su - flhunterbot",
    "ssh root@host",
    "exit",
])
def test_interactive_commands_are_not_executed(command):
    result = guard_shell_command(command)
    assert result is not None
    assert result["executed"] is False and result["exit_code"] != 0
    assert "Not executed" in result["stderr"] and "su - USER -c" in result["stderr"]


@pytest.mark.parametrize("command", [
    "su - flhunterbot -c whoami",
    "su -c 'whoami' flhunterbot",
    "sudo -u flhunterbot -H bash -lc 'whoami && pwd'",
    "sudo ufw status",
    "sudo -v",
    "sudo -iu flhunterbot git clone https://example.invalid/r.git",
    "sudo -Hu flhunterbot python3 --version",
    "sudo -uflhunterbot whoami",
    "bash -c 'echo hi'",
    "bash deploy.sh",
    "ssh root@host uptime",
    "whoami; id",
])
def test_normal_commands_are_allowed(command):
    assert guard_shell_command(command) is None


def test_cd_only_command_gets_a_note():
    assert "throw-away shell" in state_only_note("cd /home/flhunterbot")
    assert state_only_note("cd /tmp && ls") is None


def test_blocked_command_never_reaches_the_driver():
    class Driver:
        calls = []

        async def execute_command(self, command, cwd=None, password=None):
            self.calls.append(command)
            return {"exit_code": 0, "stdout": "", "stderr": ""}

    driver = Driver()
    result = asyncio.run(ToolShellExecutors.execute_command(driver, "su - flhunterbot"))
    assert driver.calls == [] and result["error_code"] == "INTERACTIVE_COMMAND_BLOCKED"


# ---------------------------------------------------------------- answer verifier

RECORDS = [
    CommandRecord("whoami", stdout="root\n", exit_code=0),
    CommandRecord("pwd", stdout="/home\n", exit_code=0),
    CommandRecord("su - flhunterbot -c whoami", stdout="flhunterbot\n", exit_code=0),
]


def test_contradicted_inline_claim_is_detected():
    only_root = RECORDS[:2]
    violations = verify_answer("Переключился: `whoami` → `flhunterbot`, `pwd` → `/home/flhunterbot`.", only_root)
    assert [(v.command, v.kind) for v in violations] == [("whoami", "contradicted"), ("pwd", "contradicted")]
    assert "root" in violations[0].actual[0].stdout


def test_fabricated_transcript_in_code_block_is_detected():
    text = "Готово:\n```bash\n$ whoami\nflhunterbot\n$ pwd\n/home/flhunterbot\n```"
    violations = verify_answer(text, RECORDS[:2])
    assert {v.claimed_output for v in violations} == {"flhunterbot", "/home/flhunterbot"}


def test_true_claims_pass():
    assert verify_answer("`whoami` → `root`, `pwd` → `/home`", RECORDS) == []
    # Output of `su - USER -c whoami` legitimately supports the claim.
    assert verify_answer("`su - flhunterbot -c whoami` → `flhunterbot`", RECORDS) == []


def test_unexecuted_command_output_is_detected_unless_seen_in_earlier_tool_output():
    assert verify_answer("`ufw status` → `active`", RECORDS)[0].kind == "not_executed"
    earlier = [json.dumps({"tool": "execute_command", "result": {"stdout": "Status: active"}})]
    assert verify_answer("`ufw status` → `active`", RECORDS, earlier) == []


def test_non_command_code_spans_are_ignored():
    assert extract_output_claims("Путь `/home` → `/home/admin`, файл `a.txt` - `b.txt`") == []


# ---------------------------------------------------------------- coordinator integration

class GroundingOrchestrator:
    """Runs whoami (root), then lies about it once, then answers truthfully."""

    def __init__(self, second_answer):
        self.calls = 0
        self.second_answer = second_answer
        self.requests = []

    async def stream_completion(self, messages, model_id, provider, **kwargs):
        self.calls += 1
        self.requests.append(json.loads(json.dumps(messages, default=str)))
        if self.calls == 1:
            yield {"status": "tool_calls", "calls": [
                {"id": "call_1", "name": "execute_command", "arguments": '{"command": "whoami"}'},
            ]}
            return
        if self.calls == 2:
            yield {"status": "streaming", "content": "Готово, теперь вы под пользователем: `whoami` → `flhunterbot`."}
            return
        yield {"status": "streaming", "content": self.second_answer}


class Driver:
    root = "/home"


def _run(coordinator):
    async def collect():
        return [
            event async for event in coordinator.run_agent_loop(
                session_id="s1",
                messages=[{"role": "user", "content": "Переключись на flhunterbot и проверь whoami"}],
                driver=Driver(), strategy="auto", features={"terminal": True},
            )
        ]
    return asyncio.run(collect())


def _coordinator(orchestrator, monkeypatch):
    async def dispatch(tool_name, arguments_json, driver, user_id="default_user"):
        assert json.loads(arguments_json)["command"] == "whoami"
        return {"exit_code": 0, "stdout": "root\n", "stderr": "", "workspace": "VPS (root@h)"}

    monkeypatch.setattr(coordinator_module.ToolDispatcherService, "dispatch", dispatch)
    models = [_model("gemini/model-b", "gemini")]
    repo = FakeConversationRepo()
    return AgentLoopCoordinator(
        orchestrator, conversation_repo=repo,
        provider_keys_repo=FakeProviderKeys(models), llm_router=FakeRouter(models),
    ), repo


def test_fabricated_output_is_never_shown_and_model_is_corrected(monkeypatch):
    orchestrator = GroundingOrchestrator("Проверено: `whoami` → `root`. Переключения не было.")
    coordinator, repo = _coordinator(orchestrator, monkeypatch)
    events = _run(coordinator)
    shown = "".join(e.get("content", "") for e in events if e.get("status") == "streaming")
    assert "flhunterbot`" not in shown
    assert "`whoami` → `root`" in shown and "⚠️" not in shown
    correction = json.dumps(orchestrator.requests[-1], ensure_ascii=False)
    assert "GROUNDING CHECK FAILED" in correction and "root" in correction
    assert "flhunterbot`" not in repo.messages[-1]["content"]


def test_repeated_fabrication_is_shown_with_a_warning(monkeypatch):
    orchestrator = GroundingOrchestrator("Всё равно: `whoami` → `flhunterbot`.")
    coordinator, repo = _coordinator(orchestrator, monkeypatch)
    events = _run(coordinator)
    shown = "".join(e.get("content", "") for e in events if e.get("status") == "streaming")
    assert "⚠️ RuntimeForce" in shown and "фактически: `root`" in shown
    assert "⚠️ RuntimeForce" in repo.messages[-1]["content"]
