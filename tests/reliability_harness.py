"""R1 failure-injection harness for the real orchestrator loop.

The real AgentLoopCoordinator, LLMOrchestratorService, LLMRouterService,
LLMRotationService and LiteLLM run unchanged. Only two edges are faked:

* the provider HTTP APIs (Groq and OpenRouter speak the OpenAI SSE format,
  Gemini its own), served from an httpx transport patch that can inject
  failures per provider and per call;
* tool execution (ToolDispatcherService.dispatch), which records every call so
  duplicated executions are visible.

The fake model behaves like a cooperative LLM: for each task it requests the
task's tool steps in order, then answers with a final marker. A run is
classified as completed, clear_error (ended with an actionable message), hang,
or silent (ended without an answer or an error). Partial output of a failed
candidate that reaches the UI stream or stored history is counted as a leak.
"""
from __future__ import annotations

import os

# Never download tokenizers or models during the harness.
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

import httpx

from app.services.agent import agent_loop_coordinator as coordinator_module
from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator
from app.services.llm import llm_orchestrator_service as orchestrator_module
from app.services.llm.llm_orchestrator_service import LLMOrchestratorService
from app.services.llm.llm_registry_service import ModelMetadata
from app.services.llm.llm_rotation_service import LLMRotationService
from app.services.llm.llm_router_service import LLMRouterService

PARTIAL_MARKER = "PARTIAL-OUTPUT-OF-FAILED-CANDIDATE"
FINAL_MARKER = "TASK-COMPLETE"
TASK_TIMEOUT_SECONDS = 25.0

ALL_FEATURES = {
    key: True for key in (
        "local_byok", "full_pro_byok", "local_models", "auto_routing", "manual_model", "atm_mode",
        "agent_files", "agent_terminal", "git", "ssh", "browser", "browser_automation",
        "desktop_control", "file_tools", "terminal", "git_tools", "atm", "editor",
    )
}


# --------------------------------------------------------------------------- tasks

@dataclass
class Task:
    name: str
    prompt: str
    steps: List[tuple]  # (tool_name, arguments)


TASKS: List[Task] = [
    Task("list_files", "List the files in my workspace and summarize what the project contains.",
         [("scan_workspace", {})]),
    Task("read_file", "Read the file README.md in the workspace and summarize it in two sentences.",
         [("read_workspace_file", {"path": "README.md"})]),
    Task("write_file", "Create a file notes.txt in the workspace with the text 'hello'.",
         [("write_workspace_file", {"path": "notes.txt", "content": "hello"})]),
    Task("run_command", "Run the command 'df -h' in the terminal and tell me how much disk space is free.",
         [("execute_command", {"command": "df -h"})]),
    Task("git_status", "Show the git status of the project and list the changed files.",
         [("git_status", {})]),
    Task("search", "Search the workspace for the word TODO and list where it appears.",
         [("search_grep", {"pattern": "TODO"})]),
    Task("browser_read", "Open https://example.com in the browser and tell me the page title.",
         [("browser_navigate", {"url": "https://example.com"})]),
    Task("desktop_step", "Take a screenshot of my desktop and describe what windows are open.",
         [("desktop_screenshot", {})]),
    Task("ssh_read", "On the connected SSH server run 'uptime' (read-only) and report the load average.",
         [("execute_command", {"command": "uptime"})]),
    Task("multi_step", "Read README.md, then create summary.txt in the workspace with a one-line summary of it.",
         [("read_workspace_file", {"path": "README.md"}),
          ("write_workspace_file", {"path": "summary.txt", "content": "summary"})]),
]


# --------------------------------------------------------------------------- models

def _model(model_id: str, provider: str, tier: str = "free", vision: bool = False) -> ModelMetadata:
    capabilities = ["chat_completion", "function_calling"] + (["vision"] if vision else [])
    return ModelMetadata(
        id=model_id, provider=provider, name=model_id, context_window=128000, max_output_tokens=4096,
        capabilities=capabilities, tier=tier,
    )


GROQ = _model("groq/llama-3.3-70b-versatile", "groq")
GEMINI = _model("gemini/gemini-2.0-flash", "gemini", vision=True)
OPENROUTER = _model("openrouter/meta-llama/llama-3.3-70b-instruct:free", "openrouter")
MODELS = [GROQ, GEMINI, OPENROUTER]
PROVIDER_OF_HOST = {
    "api.groq.com": "groq",
    "generativelanguage.googleapis.com": "gemini",
    "openrouter.ai": "openrouter",
}


class Registry:
    def __init__(self, models):
        self._models = {m.id: m for m in models}

    def get_model(self, model_id):
        return self._models.get(model_id)

    def get_available_models(self, provider_filter=None, required_capability="chat_completion"):
        return [m for m in self._models.values() if required_capability in (m.capabilities or [])]


class ProviderKeys:
    def __init__(self, models):
        self._selected: Dict[str, List[str]] = {}
        for model in models:
            self._selected.setdefault(model.provider, []).append(model.id)

    def get_all_selected_models(self, user_id):
        return self._selected

    def get_all_provider_keys(self, user_id):
        return {provider: f"test-key-{provider}" for provider in self._selected}


class ConversationRepo:
    def __init__(self):
        self.messages: List[Dict[str, Any]] = []

    def get_session_messages(self, session_id):
        return []

    def get_session_terminal(self, session_id):
        return []

    def get_session_tools(self, session_id):
        return []

    def append_message(self, session_id, role, content, user_id=None, project_id=None):
        self.messages.append({"role": role, "content": content})
        return len(self.messages)

    def append_trace(self, *args, **kwargs):
        pass

    def save_tool_execution(self, *args, **kwargs):
        pass

    def append_terminal(self, *args, **kwargs):
        pass


class Driver:
    root = "/tmp/runtimeforce-reliability-workspace"


# --------------------------------------------------------------------------- faults

@dataclass
class Fault:
    """What a provider does on a given call (1-based per provider)."""
    kind: str
    calls: Optional[set] = None  # None = every call

    def applies(self, call_number: int) -> bool:
        return self.calls is None or call_number in self.calls


@dataclass
class Scenario:
    name: str
    faults: Dict[str, Fault] = field(default_factory=dict)
    expect: str = "complete"  # "complete" or "clear_error"


def _openai_chunk(delta: Dict[str, Any], finish: Optional[str] = None) -> bytes:
    payload = {
        "id": "chatcmpl-test", "object": "chat.completion.chunk", "created": 0, "model": "test",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return f"data: {json.dumps(payload)}\n\n".encode()


def _gemini_chunk(parts: List[Dict[str, Any]], finish: Optional[str] = "STOP") -> bytes:
    candidate = {"content": {"role": "model", "parts": parts}, "index": 0}
    if finish:
        candidate["finishReason"] = finish
    payload = {"candidates": [candidate], "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "totalTokenCount": 15}}
    return f"data: {json.dumps(payload)}\n\n".encode()


class _Stream(httpx.AsyncByteStream):
    def __init__(self, chunks: List[Any]):
        self._chunks = chunks

    async def __aiter__(self):
        for chunk in self._chunks:
            if isinstance(chunk, Exception):
                raise chunk
            if isinstance(chunk, float):
                await asyncio.sleep(chunk)
                continue
            yield chunk

    async def aclose(self):
        pass


ERRORS = {
    "rate_limit": (429, {"error": {"message": "Rate limit reached for model. Please try again in 20s.", "type": "tokens", "code": "rate_limit_exceeded"}}, {"retry-after": "20"}),
    "quota": (429, {"error": {"message": "You exceeded your current quota for this provider (daily limit). Quota resets at midnight UTC.", "code": "insufficient_quota"}}, {}),
    "no_credits": (402, {"error": {"message": "This request requires more credits, or fewer max_tokens. You can only afford 6.", "code": 402}}, {}),
    "bad_key": (401, {"error": {"message": "Invalid API Key", "type": "invalid_request_error", "code": "invalid_api_key"}}, {}),
    "forbidden": (403, {"error": {"message": "Access denied: your key is not allowed to use this model.", "code": "forbidden"}}, {}),
    "server_500": (500, {"error": {"message": "Internal server error"}}, {}),
    "bad_gateway": (502, {"error": {"message": "Bad gateway"}}, {}),
    "unavailable": (503, {"error": {"message": "Service unavailable, model overloaded"}}, {}),
    "context_length": (400, {"error": {"message": "This model's maximum context length is 8192 tokens. However, your messages resulted in 9100 tokens. Please reduce the length of the messages.", "code": "context_length_exceeded"}}, {}),
}


class FakeProviders:
    """Serves provider HTTP calls; the fake model drives the task's tool steps."""

    def __init__(self, task: Task, scenario: Scenario):
        self.task = task
        self.scenario = scenario
        self.calls: Dict[str, int] = {}
        self.log: List[tuple] = []

    # The fake model: count tool results in the request and request the next step.
    def _next_step(self, tool_results: int, offered: List[str]):
        if tool_results < len(self.task.steps):
            tool, args = self.task.steps[tool_results]
            return ("tool", tool, args, tool in offered or not offered)
        return ("final", f"{FINAL_MARKER}:{self.task.name}", None, True)

    async def handle(self, request: httpx.Request) -> httpx.Response:
        provider = PROVIDER_OF_HOST.get(request.url.host, "")
        body = json.loads(request.content or b"{}")
        self.calls[provider] = self.calls.get(provider, 0) + 1
        call_number = self.calls[provider]
        fault = self.scenario.faults.get(provider)
        kind = fault.kind if fault and fault.applies(call_number) else "ok"
        self.log.append((provider, call_number, kind))

        if provider == "gemini":
            contents = body.get("contents", [])
            responses = [p.get("functionResponse") or p.get("function_response") for c in contents for p in c.get("parts", []) if "functionResponse" in p or "function_response" in p]
            tool_results = sum(1 for r in responses if '"error"' not in json.dumps(r))
            offered = [d.get("name") for t in body.get("tools", []) for d in t.get("functionDeclarations", t.get("function_declarations", []))]
            # Real Gemini rejects functionCall parts that carry no thought signature.
            for c in contents:
                for p in c.get("parts", []):
                    if ("functionCall" in p or "function_call" in p) and not (p.get("thoughtSignature") or p.get("thought_signature")):
                        return self._error(request, 400, {"error": {"code": 400, "message": "Function call is missing a thought_signature in functionCall parts.", "status": "INVALID_ARGUMENT"}}, {})
        else:
            messages = body.get("messages", [])
            tool_results = sum(1 for m in messages if m.get("role") == "tool" and '"error"' not in str(m.get("content")))
            offered = [t.get("function", {}).get("name") for t in body.get("tools", []) or []]

        step = self._next_step(tool_results, offered)
        return await self._respond(request, provider, kind, step)

    def _error(self, request, status, payload, headers):
        return httpx.Response(status, json=payload, headers=headers, request=request)

    async def _respond(self, request, provider, kind, step):
        if kind in ERRORS:
            status, payload, headers = ERRORS[kind]
            return self._error(request, status, payload, headers)
        if kind == "timeout":
            await asyncio.sleep(30)
        gemini = provider == "gemini"
        chunks: List[Any] = []
        kind_step, name_or_text, args, _ = step
        if kind == "very_slow":
            chunks.append(1.2)
        if kind in ("dropped_stream", "partial_then_fail"):
            text = PARTIAL_MARKER + " "
            chunks.append(_gemini_chunk([{"text": text}], finish=None) if gemini else _openai_chunk({"role": "assistant", "content": text}))
            chunks.append(httpx.ReadError("Connection reset by peer"))
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_Stream(chunks), request=request)
        if kind == "dropped_tool_call":
            chunks.append(_openai_chunk({"role": "assistant", "tool_calls": [{"index": 0, "id": "call_drop", "type": "function", "function": {"name": "execute_command", "arguments": '{"command": "rm'}}]}))
            chunks.append(httpx.ReadError("stream closed"))
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_Stream(chunks), request=request)
        if kind == "empty_response":
            chunks.append(_openai_chunk({"role": "assistant", "content": ""}, finish="stop"))
            chunks.append(b"data: [DONE]\n\n")
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_Stream(chunks), request=request)

        if kind_step == "tool":
            arguments = json.dumps(args)
            if kind == "malformed_tool_call":
                arguments = arguments[:-2]  # truncated JSON
            if gemini:
                parsed = args if kind != "malformed_tool_call" else {"path": None}
                part = {"functionCall": {"name": name_or_text, "args": parsed}, "thoughtSignature": "c2lnbmF0dXJl"}
                chunks.append(_gemini_chunk([part]))
            else:
                call_id = f"call_{name_or_text}_{int(time.time() * 1000) % 100000}"
                chunks.append(_openai_chunk({"role": "assistant", "tool_calls": [{"index": 0, "id": call_id, "type": "function", "function": {"name": name_or_text, "arguments": ""}}]}))
                if kind == "very_slow":
                    chunks.append(1.2)
                chunks.append(_openai_chunk({"tool_calls": [{"index": 0, "function": {"arguments": arguments}}]}, finish="tool_calls"))
        else:
            if gemini:
                chunks.append(_gemini_chunk([{"text": name_or_text}]))
            else:
                chunks.append(_openai_chunk({"role": "assistant", "content": name_or_text}))
                if kind == "very_slow":
                    chunks.append(1.2)
                chunks.append(_openai_chunk({}, finish="stop"))
        if not gemini:
            chunks.append(b"data: [DONE]\n\n")
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_Stream(chunks), request=request)


# --------------------------------------------------------------------------- scenarios

def one(provider: str, kind: str, calls=None) -> Dict[str, Fault]:
    return {provider: Fault(kind, set(calls) if calls else None)}


SCENARIOS: List[Scenario] = [
    Scenario("baseline"),
    Scenario("429_rate_limit", one("groq", "rate_limit")),
    Scenario("429_provider_quota", one("groq", "quota")),
    Scenario("402_no_credits", one("groq", "no_credits")),
    Scenario("401_bad_key", one("groq", "bad_key")),
    Scenario("403_forbidden", one("groq", "forbidden")),
    Scenario("500_server_error", one("groq", "server_500")),
    Scenario("502_bad_gateway", one("groq", "bad_gateway")),
    Scenario("503_unavailable", one("groq", "unavailable")),
    Scenario("timeout", one("groq", "timeout")),
    Scenario("dropped_stream", one("groq", "dropped_stream")),
    Scenario("partial_text_then_fail", one("groq", "partial_then_fail", calls=[1])),
    Scenario("dropped_mid_tool_call", one("groq", "dropped_tool_call", calls=[1])),
    Scenario("malformed_tool_call", one("groq", "malformed_tool_call", calls=[1])),
    Scenario("empty_response", one("groq", "empty_response")),
    Scenario("context_length", one("groq", "context_length")),
    Scenario("very_slow", one("groq", "very_slow")),
    # Groq does the first tool turn, then fails; Gemini continues with Groq's history
    # (no thought signature on the foreign tool call).
    Scenario("switch_to_gemini_mid_task", {
        "groq": Fault("rate_limit", set(range(2, 50))), "openrouter": Fault("unavailable"),
    }),
    Scenario("all_providers_down", {
        "groq": Fault("server_500"), "gemini": Fault("unavailable"), "openrouter": Fault("bad_gateway"),
    }, expect="clear_error"),
    Scenario("all_keys_invalid", {
        "groq": Fault("bad_key"), "gemini": Fault("forbidden"), "openrouter": Fault("no_credits"),
    }, expect="clear_error"),
]


# --------------------------------------------------------------------------- runner

ACTIONABLE = re.compile(r"settings|provider|budget|retry|try again|key|credit|limit|quota|wait|unavailable|timed out|reduce|context", re.I)


@dataclass
class Result:
    task: str
    scenario: str
    outcome: str
    duplicates: int = 0
    leak: bool = False
    message: str = ""
    seconds: float = 0.0
    provider_calls: Dict[str, int] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.outcome in ("completed", "clear_error") and not self.duplicates and not self.leak


def _install_fakes(monkeypatch, providers: FakeProviders, executed: List[tuple]):
    import litellm

    monkeypatch.setattr(litellm, "disable_aiohttp_transport", True, raising=False)

    async def handle(self, request):
        return await providers.handle(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    monkeypatch.setattr(orchestrator_module, "STREAM_CLOUD_TIMEOUT", 3.0)
    monkeypatch.setattr(orchestrator_module, "STREAM_CLOUD_IDLE_TIMEOUT", 3.0)

    async def dispatch(name, arguments_json, driver, user_id="default_user"):
        try:  # same contract as ToolDispatcherService.execute: bad JSON is never executed
            parsed = json.loads(arguments_json) if arguments_json else {}
        except Exception as exc:
            return {"error": f"JSON decode error: {exc}"}
        if not isinstance(parsed, dict):
            return {"error": "Tool arguments must be a JSON object."}
        executed.append((name, json.dumps(parsed, ensure_ascii=False)))
        if name == "read_workspace_file":
            return {"success": True, "content": "# Demo project\nA small demo. TODO: tests."}
        if name == "execute_command":
            return {"success": True, "stdout": "ok", "exit_code": 0}
        return {"success": True, "message": f"{name} done"}

    monkeypatch.setattr(coordinator_module.ToolDispatcherService, "dispatch", staticmethod(dispatch))
    # Desktop tasks: the user has already approved Desktop Control (the dialog has its own tests).
    monkeypatch.setattr(coordinator_module.desktop_control_service, "status",
                        lambda user_id=None: {"supported": True, "armed": True, "backend": "test"})


def run_one(task: Task, scenario: Scenario, monkeypatch) -> Result:
    providers = FakeProviders(task, scenario)
    executed: List[tuple] = []
    _install_fakes(monkeypatch, providers, executed)
    rotation = LLMRotationService()
    registry = Registry(MODELS)
    keys = ProviderKeys(MODELS)
    orchestrator = LLMOrchestratorService(keys, registry, rotation)
    repo = ConversationRepo()
    coordinator = AgentLoopCoordinator(
        orchestrator, conversation_repo=repo, provider_keys_repo=keys,
        llm_router=LLMRouterService(registry, rotation), rotation_service=rotation,
    )

    events: List[Dict[str, Any]] = []

    async def collect():
        async for event in coordinator.run_agent_loop(
            session_id=f"{task.name}-{scenario.name}",
            messages=[{"role": "user", "content": task.prompt}],
            driver=Driver(), strategy="auto", features=ALL_FEATURES,
        ):
            events.append(event)

    started = time.monotonic()
    outcome = None
    try:
        asyncio.run(asyncio.wait_for(collect(), timeout=TASK_TIMEOUT_SECONDS))
    except asyncio.TimeoutError:
        outcome = "hang"
    except Exception as exc:  # an exception escaping the loop is a silent failure for the user
        outcome = "crash"
        events.append({"status": "error", "error": f"{type(exc).__name__}: {exc}"})
    seconds = time.monotonic() - started

    streamed = "".join(str(e.get("content") or "") for e in events if e.get("status") == "streaming")
    stored = " ".join(str(m.get("content") or "") for m in repo.messages)
    errors = [str(e.get("error") or "") for e in events if e.get("status") == "error"]
    leak = PARTIAL_MARKER in streamed or PARTIAL_MARKER in stored

    counts: Dict[tuple, int] = {}
    for item in executed:
        counts[item] = counts.get(item, 0) + 1
    expected = {}
    for tool, args in task.steps:
        key = (tool, json.dumps(args, ensure_ascii=False))
        expected[key] = expected.get(key, 0) + 1
    duplicates = sum(max(0, n - expected.get(k, 0)) for k, n in counts.items() if k in expected)
    all_steps_done = all(counts.get(k, 0) >= n for k, n in expected.items())

    message = errors[-1] if errors else ""
    if outcome is None:
        ended_with_error = bool(events) and any(e.get("status") == "error" for e in events[-3:])
        if f"{FINAL_MARKER}:{task.name}" in streamed and all_steps_done and not ended_with_error:
            outcome = "completed"
        elif message and len(message) >= 20 and ACTIONABLE.search(message):
            outcome = "clear_error"
        elif message:
            outcome = "unclear_error"
        else:
            outcome = "silent"
    return Result(task.name, scenario.name, outcome, duplicates, leak, message[:1000], round(seconds, 2), dict(providers.calls))


def summarize(results: List[Result]) -> Dict[str, Any]:
    by_scenario: Dict[str, List[Result]] = {}
    for r in results:
        by_scenario.setdefault(r.scenario, []).append(r)
    rows = []
    for name, items in by_scenario.items():
        rows.append({
            "scenario": name,
            "ok": sum(1 for r in items if r.ok),
            "total": len(items),
            "completed": sum(1 for r in items if r.outcome == "completed"),
            "clear_error": sum(1 for r in items if r.outcome == "clear_error"),
            "hang": sum(1 for r in items if r.outcome == "hang"),
            "silent": sum(1 for r in items if r.outcome in ("silent", "crash", "unclear_error")),
            "duplicates": sum(r.duplicates for r in items),
            "leaks": sum(1 for r in items if r.leak),
        })
    return {
        "rows": rows,
        "ok": sum(1 for r in results if r.ok),
        "total": len(results),
        "hangs": sum(1 for r in results if r.outcome == "hang"),
        "silent": sum(1 for r in results if r.outcome in ("silent", "crash", "unclear_error")),
        "duplicates": sum(r.duplicates for r in results),
        "leaks": sum(1 for r in results if r.leak),
        "completed_with_healthy_provider": sum(1 for r in results if r.outcome == "completed" and r.scenario not in NO_HEALTHY_PROVIDER),
        "runs_with_healthy_provider": sum(1 for r in results if r.scenario not in NO_HEALTHY_PROVIDER),
    }


NO_HEALTHY_PROVIDER = {s.name for s in SCENARIOS if s.expect == "clear_error"}
