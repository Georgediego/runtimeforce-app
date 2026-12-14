"""A text-only answer that announces the next step ("Executing...") must not end the task."""
import asyncio
import json

from app.services.agent import agent_loop_coordinator as coordinator_module
from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator, MAX_CONTINUATION_NUDGES
from app.services.ssh.ssh_connection_pool import SSHConnection

from tests.test_coordinator_candidate_failover import (
    FakeConversationRepo, FakeProviderKeys, FakeRouter, _model,
)

ANNOUNCE = (
    "Шаг 1 выполнен успешно. Версия Python: Python 3.12.3.\n\n"
    "Переходим к Шагу 2 (от flhunterbot): клонирование репозитория. Выполняю..."
)


class ScriptedOrchestrator:
    def __init__(self, script):
        self.script = list(script)
        self.requests = []

    async def stream_completion(self, messages, model_id, provider, **kwargs):
        self.requests.append(json.loads(json.dumps(messages, default=str)))
        step = self.script.pop(0) if self.script else {"text": "Готово."}
        if "tool" in step:
            yield {"status": "tool_calls", "calls": [
                {"id": f"call_{len(self.requests)}", "name": "execute_command",
                 "arguments": json.dumps({"command": step["tool"]})},
            ]}
            return
        yield {"status": "streaming", "content": step["text"]}


class Driver:
    root = "/home"


def _run(script, monkeypatch):
    executed = []

    async def dispatch(tool_name, arguments_json, driver, user_id="default_user"):
        command = json.loads(arguments_json)["command"]
        executed.append(command)
        return {"exit_code": 0, "stdout": f"ok:{command}\n", "stderr": ""}

    monkeypatch.setattr(coordinator_module.ToolDispatcherService, "dispatch", dispatch)
    models = [_model("gemini/model-b", "gemini")]
    orchestrator = ScriptedOrchestrator(script)
    coordinator = AgentLoopCoordinator(
        orchestrator, conversation_repo=FakeConversationRepo(),
        provider_keys_repo=FakeProviderKeys(models), llm_router=FakeRouter(models),
    )

    async def collect():
        return [
            event async for event in coordinator.run_agent_loop(
                session_id="s1",
                messages=[{"role": "user", "content": "Проверь версию Python на сервере и склонируй репозиторий бота"}],
                driver=Driver(), strategy="auto", features={"terminal": True},
            )
        ]

    return asyncio.run(collect()), executed, orchestrator


def test_announced_step_is_executed_instead_of_ending(monkeypatch):
    events, executed, orchestrator = _run([
        {"tool": "python3 --version"},
        {"text": ANNOUNCE},
        {"tool": "git clone https://example.invalid/repo.git"},
        {"text": "Готово: все шаги выполнены, репозиторий склонирован."},
    ], monkeypatch)
    assert executed == ["python3 --version", "git clone https://example.invalid/repo.git"]
    nudge = json.dumps(orchestrator.requests[2], ensure_ascii=False)
    assert "did not call any tool" in nudge
    assert events[-1]["status"] == "done"
    assert any(e.get("label") == "Continuing the task..." for e in events)


def test_continuation_nudges_are_bounded(monkeypatch):
    script = [{"tool": "id"}] + [{"text": "Перехожу к следующему шагу. Выполняю..."}] * 10
    events, executed, orchestrator = _run(script, monkeypatch)
    nudges = sum(
        1 for m in orchestrator.requests[-1]
        if m.get("role") == "user" and "did not call any tool" in str(m.get("content"))
    )
    assert nudges == MAX_CONTINUATION_NUDGES
    assert events[-1]["status"] == "done"


def test_question_to_user_is_a_valid_stop(monkeypatch):
    events, executed, orchestrator = _run([
        {"tool": "id"},
        {"text": "Для шага 2 нужен токен GitHub. Пришлёте его?"},
    ], monkeypatch)
    assert len(orchestrator.requests) == 2


def test_root_password_failure_explains_prohibit_password():
    from paramiko import AuthenticationException, BadAuthenticationType

    root = SSHConnection("w", "149.33.7.188", 22, "root", password="x")
    message = root._describe_auth_failure(AuthenticationException("Authentication failed."))
    assert "PermitRootLogin prohibit-password" in message and "root@149.33.7.188:22" in message

    key_only = SSHConnection("w", "h", 22, "flhunterbot", password="x")
    message = key_only._describe_auth_failure(BadAuthenticationType("Bad authentication type", ["publickey"]))
    assert "does not accept password login" in message and "publickey" in message
