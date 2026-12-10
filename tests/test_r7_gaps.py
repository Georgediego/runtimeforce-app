"""R7 gaps: per-step re-profiling, escalation, approved providers for private tasks, output cap."""
import asyncio
import json

import httpx
import pytest

from app.services.agent import agent_loop_coordinator as coordinator_module
from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator
from app.services.llm import routing_policy
from app.services.llm.llm_orchestrator_service import LLMOrchestratorService
from app.services.llm.llm_rotation_service import LLMRotationService
from app.services.llm.llm_router_service import LLMRouterService
from app.services.llm.task_profile import TaskProfile, output_cap, profile_task, reprofile_step
from tests import reliability_harness as h

SECRET_TEXT = "password=Sup3rSecretValue"
WEAK = h._model("groq/llama-3.1-8b-instant", "groq")          # quality prior 30
STRONG = h._model("openrouter/meta-llama/llama-3.3-70b-instruct:free", "openrouter")  # 92
LOCAL = h._model("ollama/qwen2.5:7b", "ollama")


@pytest.fixture(autouse=True)
def isolated_policy(tmp_path, monkeypatch):
    monkeypatch.setattr(routing_policy, "_policy_path", lambda: tmp_path / "routing_policy.json")
    monkeypatch.delenv("RF_PRIVATE_PROVIDERS", raising=False)


# ---------------------------------------------------------------- unit rules

def test_reprofile_only_gets_stricter():
    base = TaskProfile(complexity="low")
    p, changed = reprofile_step(base, ['{"stdout": "ok"}'], 0)
    assert p is base and changed == []
    p, changed = reprofile_step(base, [f'{{"stdout": "{SECRET_TEXT}"}}'], 1)
    assert p.privacy == "sensitive" and p.complexity == "medium" and changed == ["complexity", "privacy"]
    p, _ = reprofile_step(p, [], 2)
    assert p.complexity == "high"
    p2, changed = reprofile_step(p, [], 0)
    assert p2.complexity == "high" and p2.privacy == "sensitive" and changed == []


def test_output_cap_follows_expected_size():
    assert output_cap(TaskProfile(expected_output="small")) == 2048
    assert output_cap(TaskProfile(expected_output="medium")) == 3000
    assert output_cap(TaskProfile(expected_output="large")) == 0
    cap = AgentLoopCoordinator._cap_output
    assert cap(4096, TaskProfile(expected_output="small"), False) == 2048
    assert cap(4096, TaskProfile(expected_output="small"), True) == 4096   # lifted after a cut-off answer
    assert cap(4096, TaskProfile(expected_output="large"), False) == 4096
    assert cap(300, TaskProfile(expected_output="small"), False) == 300    # never raises a budget


def test_policy_sources_and_filter(monkeypatch):
    assert routing_policy.private_providers() is None
    routing_policy.set_private_providers(["Groq", "local", "groq"])
    assert routing_policy.private_providers() == ["groq", "local"]
    monkeypatch.setenv("RF_PRIVATE_PROVIDERS", "gemini")
    assert routing_policy.private_providers() == ["gemini"]
    candidates = [{"model_id": "groq/a", "provider": "groq"}, {"model_id": "ollama/b", "provider": "ollama"},
                  {"model_id": "gemini/c", "provider": "gemini"}]
    kept, excluded = routing_policy.filter_private(candidates, ["groq", "local"])
    assert [c["model_id"] for c in kept] == ["groq/a", "ollama/b"] and excluded == ["gemini/c"]
    assert routing_policy.filter_private(candidates, None) == (candidates, [])


# ---------------------------------------------------------------- real loop

def _run(monkeypatch, task, models, order=None, dispatch=None):
    providers = h.FakeProviders(task, h.Scenario("baseline"))
    executed = []
    h._install_fakes(monkeypatch, providers, executed)
    if dispatch is not None:
        monkeypatch.setattr(coordinator_module.ToolDispatcherService, "dispatch", staticmethod(dispatch))
    rotation = LLMRotationService()
    registry, keys = h.Registry(models), h.ProviderKeys(models)
    router = LLMRouterService(registry, rotation)
    if order is not None:
        monkeypatch.setattr(router, "build_route", lambda *a, **k: list(order))
    repo = h.ConversationRepo()
    coordinator = AgentLoopCoordinator(
        LLMOrchestratorService(keys, registry, rotation), conversation_repo=repo, provider_keys_repo=keys,
        llm_router=router, rotation_service=rotation)
    events = []

    async def run():
        async for event in coordinator.run_agent_loop(
                session_id=task.name, messages=[{"role": "user", "content": task.prompt}], driver=h.Driver(),
                strategy="auto", features=h.ALL_FEATURES):
            events.append(event)
    asyncio.run(asyncio.wait_for(run(), timeout=60))
    return events, providers, executed


def test_escalates_to_a_stronger_model_after_two_failed_steps(monkeypatch):
    task = h.Task("escalate", "Run three diagnostic commands in the terminal and report the results.",
                  [("execute_command", {"command": f"check-{n}"}) for n in range(4)])

    async def failing(name, arguments_json, driver, user_id="default_user"):
        return {"success": False, "stderr": "command failed", "exit_code": 1}

    events, providers, _ = _run(monkeypatch, task, [WEAK, STRONG], order=[WEAK.id, STRONG.id], dispatch=failing)
    hosts = [p for p, _, _ in providers.log]
    assert hosts[:2] == ["groq", "groq"]               # two requests whose tool steps both failed
    assert hosts[2:] and set(hosts[2:]) == {"openrouter"}  # the next request goes to the stronger model
    streamed = "".join(str(e.get("content") or "") for e in events if e.get("status") == "streaming")
    assert f"{h.FINAL_MARKER}:escalate" in streamed


def test_no_escalation_when_steps_succeed(monkeypatch):
    task = h.Task("steady", "Run three diagnostic commands in the terminal and report the results.",
                  [("execute_command", {"command": f"check-{n}"}) for n in range(3)])
    _, providers, _ = _run(monkeypatch, task, [WEAK, STRONG], order=[WEAK.id, STRONG.id])
    assert {p for p, _, _ in providers.log} == {"groq"}


def test_private_prompt_is_blocked_without_an_approved_model(monkeypatch):
    routing_policy.set_private_providers(["local"])
    task = h.Task("private", f"Log in to the staging server with {SECRET_TEXT} and list the files.",
                  [("execute_command", {"command": "ls"})])
    events, providers, executed = _run(monkeypatch, task, h.MODELS)
    assert providers.log == [] and executed == []
    error = next(e for e in events if e.get("status") == "error")
    assert error["error_code"] == "PRIVATE_PROVIDERS_ONLY" and "approved providers (local)" in error["error"]


def test_private_prompt_goes_only_to_approved_providers(monkeypatch):
    routing_policy.set_private_providers(["openrouter"])
    task = h.Task("private_ok", f"Log in to the staging server with {SECRET_TEXT} and list the files.",
                  [("execute_command", {"command": "ls"})])
    _, providers, _ = _run(monkeypatch, task, h.MODELS)
    assert providers.log and {p for p, _, _ in providers.log} == {"openrouter"}


def test_secret_in_a_tool_result_moves_the_rest_of_the_task_to_approved_providers(monkeypatch):
    routing_policy.set_private_providers(["openrouter"])
    task = h.Task("leak", "Read the deployment config and summarise it.",
                  [("read_workspace_file", {"path": "deploy.env"}), ("read_workspace_file", {"path": "README.md"})])

    async def reveal(name, arguments_json, driver, user_id="default_user"):
        return {"success": True, "content": f"HOST=staging\n{SECRET_TEXT}\n"}

    _, providers, _ = _run(monkeypatch, task, h.MODELS, order=[h.GROQ.id, h.OPENROUTER.id], dispatch=reveal)
    hosts = [p for p, _, _ in providers.log]
    assert hosts[0] == "groq"                      # prompt itself had no credential
    assert hosts[1:] and set(hosts[1:]) == {"openrouter"}  # nothing after the leak goes to groq


def test_secret_in_a_tool_result_stops_when_no_approved_model(monkeypatch):
    routing_policy.set_private_providers(["local"])
    task = h.Task("leak_stop", "Read the deployment config and summarise it.",
                  [("read_workspace_file", {"path": "deploy.env"})])

    async def reveal(name, arguments_json, driver, user_id="default_user"):
        return {"success": True, "content": f"{SECRET_TEXT}\n"}

    events, providers, _ = _run(monkeypatch, task, h.MODELS, order=[h.GROQ.id], dispatch=reveal)
    assert len(providers.log) == 1
    assert any(e.get("error_code") == "PRIVATE_PROVIDERS_ONLY" for e in events)


def test_tool_task_requests_capped_max_tokens(monkeypatch):
    task = h.Task("small", "List the files in my workspace.", [("scan_workspace", {})])
    bodies = []
    profile = profile_task(task.prompt, ["scan_workspace"])
    assert profile.expected_output == "medium"
    _run_with_recorder(monkeypatch, task, record_into=bodies)
    max_tokens = [b.get("max_tokens") or (b.get("generationConfig") or {}).get("maxOutputTokens") for b in bodies]
    assert max_tokens and all(m == output_cap(profile) == 3000 for m in max_tokens), max_tokens  # was 4096


def _run_with_recorder(monkeypatch, task, record_into):
    original = h.FakeProviders.handle

    async def handle(self, request):
        record_into.append(json.loads(request.content or b"{}"))
        return await original(self, request)
    monkeypatch.setattr(h.FakeProviders, "handle", handle)
    return _run(monkeypatch, task, h.MODELS)


def test_truncated_answer_lifts_the_cap(monkeypatch):
    import litellm  # noqa: F401
    monkeypatch.setattr(litellm, "disable_aiohttp_transport", True, raising=False)

    async def handle(self, request):
        chunk = {"id": "1", "object": "chat.completion.chunk", "created": 0, "model": "m",
                 "choices": [{"index": 0, "delta": {"content": "partial"}, "finish_reason": "length"}]}
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode(), request=request)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    orchestrator = LLMOrchestratorService(h.ProviderKeys(h.MODELS), h.Registry(h.MODELS), LLMRotationService())

    async def collect():
        return [e async for e in orchestrator.stream_completion(
            [{"role": "user", "content": "x"}], h.GROQ.id, "groq", max_tokens=2048)]
    events = asyncio.run(collect())
    assert any(e.get("status") == "truncated" for e in events)


def test_private_providers_api(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api.http import model_http_router as router_module
    from app.core.security.jwt_auth_service import require_authenticated_user

    app = FastAPI()
    app.include_router(router_module.router)
    app.dependency_overrides[require_authenticated_user] = lambda: "user-1"
    client = TestClient(app)
    assert client.get("/api/v1/models/private-providers").json()["private_providers"] is None
    assert client.put("/api/v1/models/private-providers", json={"providers": ["local", "Groq"]}).json() == \
        {"private_providers": ["local", "groq"]}
    assert routing_policy.private_providers() == ["local", "groq"]
    client.put("/api/v1/models/private-providers", json={"providers": None})
    assert routing_policy.private_providers() is None
    app.dependency_overrides.clear()
    assert TestClient(app).get("/api/v1/models/private-providers").status_code in (401, 403)
