"""R3: tool calls and history survive every provider adapter and provider switches.

Each fake endpoint speaks the provider's real wire format (OpenAI-style SSE,
Anthropic Messages SSE, Gemini SSE, Ollama NDJSON) and enforces the request
rules that real providers enforce:

* OpenAI-compatible APIs: every assistant tool_call is answered by a tool
  message with the same id, every tool message answers an earlier call, and
  ids are at most 40 characters of [A-Za-z0-9_-] (OpenAI rejects longer ids).
* Anthropic: tool_use ids match ^[a-zA-Z0-9_-]+$ and each tool_result refers
  to a tool_use in the preceding assistant turn.
* Gemini: functionCall parts carry a thoughtSignature.
* Ollama /api/chat: tool_calls[].function.arguments is a JSON object.

Flow per adapter: model -> function call -> tool result -> next turn, first
with the adapter's own history, then continuing a conversation whose tool
call came from Gemini (signature embedded in the call id), then handing the
adapter's history to Gemini.
"""
import asyncio
import json
import re

import httpx
import pytest

from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator
from app.services.llm.llm_orchestrator_service import LLMOrchestratorService
from tests.reliability_harness import ProviderKeys, Registry, _model

TOOLS = [{"type": "function", "function": {
    "name": "read_workspace_file", "description": "Read a file",
    "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
}}]
GEMINI_SIGNATURE = "Q2lFYkF4bWpMcWhxYWJ1YzNzZWNyZXQvc2lnbmF0dXJlK2Jsb2I9PQ=="
SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
ANTHROPIC_ID = re.compile(r"^[a-zA-Z0-9_-]+$")

ADAPTERS = {
    # provider: (model id, host, wire format)
    "openai": ("openai/gpt-4o-mini", "api.openai.com", "openai"),
    "groq": ("groq/llama-3.3-70b-versatile", "api.groq.com", "openai"),
    "openrouter": ("openrouter/meta-llama/llama-3.3-70b-instruct:free", "openrouter.ai", "openai"),
    "cerebras": ("cerebras/llama3.1-8b", "api.cerebras.ai", "openai"),
    "sambanova": ("sambanova/Meta-Llama-3.1-8B-Instruct", "api.sambanova.ai", "openai"),
    "deepseek": ("deepseek/deepseek-chat", "api.deepseek.com", "openai"),
    "xai": ("xai/grok-3-mini", "api.x.ai", "openai"),
    "anthropic": ("anthropic/claude-3-5-haiku-20241022", "api.anthropic.com", "anthropic"),
    "gemini": ("gemini/gemini-2.0-flash", "generativelanguage.googleapis.com", "gemini"),
    "ollama": ("ollama/qwen2.5:7b", "localhost", "ollama"),
    "bitnet": ("bitnet/bitnet-b1.58-2B-4T", "127.0.0.1", "openai"),
}


class Rejected(Exception):
    pass


# ----------------------------------------------------------------- request rules

def _check_openai(body):
    pending = set()
    for index, message in enumerate(body.get("messages", [])):
        if message.get("role") == "assistant":
            if pending:
                raise Rejected(f"messages[{index}]: tool_calls {sorted(pending)} were not answered")
            for call in message.get("tool_calls") or []:
                if not SAFE_ID.match(str(call.get("id"))):
                    raise Rejected(f"Invalid 'messages[{index}].tool_calls[].id': string too long or invalid characters")
                if not isinstance(call["function"]["arguments"], str):
                    raise Rejected("tool_calls[].function.arguments must be a string")
                pending.add(call["id"])
        elif message.get("role") == "tool":
            if message.get("tool_call_id") not in pending:
                raise Rejected(f"messages[{index}]: tool message does not answer a preceding tool_call")
            pending.discard(message["tool_call_id"])
    if pending:
        raise Rejected(f"tool_calls {sorted(pending)} were not answered")


def _check_anthropic(body):
    previous_tool_use = set()
    for index, message in enumerate(body.get("messages", [])):
        blocks = message.get("content") if isinstance(message.get("content"), list) else []
        uses = {b["id"] for b in blocks if b.get("type") == "tool_use"}
        for tool_id in uses:
            if not ANTHROPIC_ID.match(tool_id):
                raise Rejected(f"messages.{index}.content.tool_use.id: String should match pattern '^[a-zA-Z0-9_-]+$'")
        for block in blocks:
            if block.get("type") == "tool_result" and block.get("tool_use_id") not in previous_tool_use:
                raise Rejected(f"messages.{index}: unexpected tool_use_id found in tool_result blocks")
        if message.get("role") == "assistant":
            previous_tool_use = uses


def _check_gemini(body):
    for content in body.get("contents", []):
        for part in content.get("parts", []):
            if ("functionCall" in part or "function_call" in part) and not (part.get("thoughtSignature") or part.get("thought_signature")):
                raise Rejected("Function call is missing a thought_signature in functionCall parts.")


def _check_ollama(body):
    for message in body.get("messages", []):
        for call in message.get("tool_calls") or []:
            if not isinstance((call.get("function") or {}).get("arguments"), dict):
                raise Rejected("json: cannot unmarshal string into Go struct field ToolCallFunction.arguments of type map[string]interface {}")


# ----------------------------------------------------------------- responses

def _sse(payloads, anthropic=False):
    out = b""
    for payload in payloads:
        if anthropic:
            out += f"event: {payload['type']}\ndata: {json.dumps(payload)}\n\n".encode()
        else:
            out += f"data: {json.dumps(payload)}\n\n".encode()
    return out


def _respond_openai(tool_turn, provider):
    def chunk(delta, finish=None):
        return {"id": "c1", "object": "chat.completion.chunk", "created": 0, "model": "m",
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    if tool_turn:
        payloads = [
            chunk({"role": "assistant", "tool_calls": [{"index": 0, "id": f"call_{provider}_1", "type": "function",
                                                         "function": {"name": "read_workspace_file", "arguments": ""}}]}),
            chunk({"tool_calls": [{"index": 0, "function": {"arguments": '{"path": "README.md"}'}}]}, "tool_calls"),
        ]
    else:
        payloads = [chunk({"role": "assistant", "content": "The README says hello."}), chunk({}, "stop")]
    return _sse(payloads) + b"data: [DONE]\n\n"


def _respond_anthropic(tool_turn):
    start = {"type": "message_start", "message": {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude",
                                                   "content": [], "stop_reason": None, "usage": {"input_tokens": 10, "output_tokens": 1}}}
    if tool_turn:
        blocks = [
            {"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "toolu_01A", "name": "read_workspace_file", "input": {}}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "input_json_delta", "partial_json": '{"path": "README.md"}'}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 5}},
        ]
    else:
        blocks = [
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "The README says hello."}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 5}},
        ]
    return _sse([start, *blocks, {"type": "message_stop"}], anthropic=True)


def _respond_gemini(tool_turn):
    if tool_turn:
        parts = [{"functionCall": {"name": "read_workspace_file", "args": {"path": "README.md"}}, "thoughtSignature": GEMINI_SIGNATURE}]
    else:
        parts = [{"text": "The README says hello."}]
    return _sse([{"candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": "STOP", "index": 0}]}])


def _respond_ollama(tool_turn):
    if tool_turn:
        lines = [{"message": {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "read_workspace_file", "arguments": {"path": "README.md"}}}]}, "done": False},
            {"message": {"role": "assistant", "content": ""}, "done": True}]
    else:
        lines = [{"message": {"role": "assistant", "content": "The README says hello."}, "done": False},
                 {"message": {"role": "assistant", "content": ""}, "done": True}]
    return ("\n".join(json.dumps(line) for line in lines) + "\n").encode()


class FakeProvider:
    def __init__(self, provider, wire, tool_turn):
        self.provider, self.wire, self.tool_turn = provider, wire, tool_turn
        self.bodies = []

    async def handle(self, request):
        body = json.loads(request.content or b"{}")
        self.bodies.append(body)
        try:
            {"openai": _check_openai, "anthropic": _check_anthropic, "gemini": _check_gemini, "ollama": _check_ollama}[self.wire](body)
        except Rejected as exc:
            return httpx.Response(400, json={"error": {"message": str(exc), "type": "invalid_request_error"}}, request=request)
        content = {
            "openai": lambda: _respond_openai(self.tool_turn, self.provider),
            "anthropic": lambda: _respond_anthropic(self.tool_turn),
            "gemini": lambda: _respond_gemini(self.tool_turn),
            "ollama": lambda: _respond_ollama(self.tool_turn),
        }[self.wire]()
        media = "application/x-ndjson" if self.wire == "ollama" else "text/event-stream"
        return httpx.Response(200, headers={"content-type": media}, content=content, request=request)


class Keys(ProviderKeys):
    def get_all_provider_keys(self, user_id):
        keys = super().get_all_provider_keys(user_id)
        keys.update({"ollama": "http://localhost:11434", "bitnet": "http://127.0.0.1:8099"})
        return keys


# ----------------------------------------------------------------- flow helpers

def _turn(monkeypatch, provider, messages, tool_turn):
    import litellm

    model_id, _host, wire = ADAPTERS[provider]
    fake = FakeProvider(provider, wire, tool_turn)

    async def handle(self, request):
        return await fake.handle(request)

    monkeypatch.setattr(litellm, "disable_aiohttp_transport", True, raising=False)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    model = _model(model_id, provider)
    orchestrator = LLMOrchestratorService(Keys([model]), Registry([model]))
    coordinator = AgentLoopCoordinator(orchestrator)
    prepared, *_ = coordinator._prepare_messages_for_model(messages, model_id, provider, TOOLS)

    async def collect():
        return [e async for e in orchestrator.stream_completion(prepared, model_id, provider, tools=TOOLS)]

    events = asyncio.run(collect())
    errors = [e.get("error") for e in events if e.get("status") == "error"]
    assert not errors, f"{provider} rejected the request: {errors}"
    return events, fake


def _tool_round(monkeypatch, provider, history):
    """Ask for a tool call, then append the call and its result as the coordinator does."""
    events, _ = _turn(monkeypatch, provider, history, tool_turn=True)
    calls = next(e["calls"] for e in events if e.get("status") == "tool_calls")
    assert calls[0]["name"] == "read_workspace_file"
    args = calls[0]["arguments"]
    assert (json.loads(args) if isinstance(args, str) else args) == {"path": "README.md"}
    formatted = [AgentLoopCoordinator._format_tool_call_for_history(c, f"tool-{i}") for i, c in enumerate(calls)]
    return history + [
        {"role": "assistant", "content": "", "tool_calls": formatted},
        *[{"role": "tool", "tool_call_id": call["id"], "name": call["function"]["name"],
           "content": '{"success": true, "content": "hello"}'} for call in formatted],
    ]


def _final_round(monkeypatch, provider, history):
    events, fake = _turn(monkeypatch, provider, history + [{"role": "user", "content": "Summarize it."}], tool_turn=False)
    text = "".join(e.get("content", "") for e in events if e.get("status") == "streaming")
    assert text == "The README says hello."
    return fake.bodies[-1]


START = [{"role": "system", "content": "You are RuntimeForce."}, {"role": "user", "content": "Read README.md"}]


@pytest.mark.parametrize("provider", sorted(ADAPTERS))
def test_own_tool_call_round_trip(provider, monkeypatch):
    history = _tool_round(monkeypatch, provider, list(START))
    _final_round(monkeypatch, provider, history)


@pytest.mark.parametrize("provider", sorted(p for p in ADAPTERS if p != "gemini"))
def test_continues_a_task_whose_tool_call_came_from_gemini(provider, monkeypatch):
    history = _tool_round(monkeypatch, "gemini", list(START))
    assert "__thought__" in history[-2]["tool_calls"][0]["id"]  # LiteLLM embeds the signature in the id
    _final_round(monkeypatch, provider, history)


@pytest.mark.parametrize("provider", sorted(p for p in ADAPTERS if p != "gemini"))
def test_gemini_continues_a_task_started_by_another_provider(provider, monkeypatch):
    history = _tool_round(monkeypatch, provider, list(START))
    _final_round(monkeypatch, "gemini", history)


def test_stored_history_is_not_mutated_by_normalization(monkeypatch):
    history = _tool_round(monkeypatch, "gemini", list(START))
    snapshot = json.dumps(history, sort_keys=True)
    _final_round(monkeypatch, "openai", history)
    assert json.dumps(history, sort_keys=True) == snapshot


@pytest.mark.parametrize("provider", ["openai", "anthropic", "ollama"])
def test_pruned_history_with_orphan_tool_messages_is_still_accepted(provider, monkeypatch):
    """Context pruning can drop an assistant tool call but keep its result, or the reverse."""
    orphan_result = [{"role": "tool", "tool_call_id": "call_gone", "name": "read_workspace_file", "content": "old result"}]
    unanswered_call = [{"role": "assistant", "content": "checking", "tool_calls": [
        {"id": "call_unanswered", "type": "function", "function": {"name": "read_workspace_file", "arguments": "{}"}}]}]
    _final_round(monkeypatch, provider, list(START) + orphan_result + unanswered_call)
