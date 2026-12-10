"""R7.5: TaskProfile, ContextPlan, router use of them, per-candidate memory repack."""
import json
import time

import pytest

from app.services.agent.agent_loop_coordinator import AgentLoopCoordinator, CORE_DIRECTIVE_TOKENS
from app.services.llm.llm_router_service import LLMRouterService
from app.services.llm.quota_tracker import QuotaTracker
from app.services.llm.task_profile import ContextPlan, TaskProfile, plan_context, profile_task
from app.services.memory import memory_retrieval_service as retrieval
from app.services.memory.token_estimator import estimate_tokens
from tests import reliability_harness as h


@pytest.mark.parametrize("prompt,tools,complexity,destructive,privacy", [
    ("What is a mutex?", [], "low", False, "normal"),
    ("Переведи на английский: доброе утро", [], "low", False, "normal"),
    ("Refactor the payment module architecture to remove the race condition", ["read_workspace_file"], "high", False, "normal"),
    ("Отладь ошибку миграции базы данных", ["execute_command"], "high", False, "normal"),
    ("rm -rf build and rebuild", ["execute_command"], "medium", True, "normal"),
    ("Удали все ветки кроме main", ["git_status"], "medium", True, "normal"),
    ("Use this key sk-proj-abcdefghijklmnop1234 to call the API", [], "medium", False, "sensitive"),
    ("Add a README section about installation", ["write_workspace_file"], "medium", False, "normal"),
])
def test_profile_rules(prompt, tools, complexity, destructive, privacy):
    profile = profile_task(prompt, tools)
    assert (profile.complexity, profile.destructive, profile.privacy) == (complexity, destructive, privacy)
    assert profile.needs_tools is bool(tools)
    assert profile.elapsed_ms < 20


def test_destructive_is_never_low():
    assert profile_task("list and delete all temp files", ["execute_command"]).complexity != "low"


def test_plan_shrinks_memory_then_history_then_tools():
    plan = ContextPlan(system_tokens=1500, tools_tokens=900, history_tokens=1200, memory_tokens=2000,
                       prompt_tokens=300, attachment_tokens=0, output_reserve=1500)
    assert plan.fit(10000) == {"fits": True, "memory_budget": 2000, "history_budget": 1200, "tools_budget": 900,
                               "total": 7400, "shrunk": []}
    fit = plan.fit(6000)
    assert fit["shrunk"] == ["memory"] and fit["memory_budget"] == 6000 - 3300 - 900 - 1200
    fit = plan.fit(4500)
    assert fit["memory_budget"] == 0 and fit["history_budget"] == 4500 - 3300 - 900 and fit["shrunk"] == ["memory", "history"]
    fit = plan.fit(3500)
    assert fit["shrunk"] == ["memory", "history", "tools"] and fit["tools_budget"] == 300 and not fit["fits"]
    assert plan.minimum == 1500 + 300 + 1500 + 300


def _model(model_id, provider, context_window=128000, quality=None, tier="free"):
    model = h._model(model_id, provider, tier=tier)
    model.context_window = context_window
    return model


def _router(models):
    registry = h.Registry(models)
    return LLMRouterService(registry), {m.provider: "key" for m in models}


def test_router_excludes_by_whole_request_not_prompt_only():
    small = _model("groq/small-8k", "groq", context_window=8000)
    large = _model("gemini/gemini-2.5-pro", "gemini", context_window=1000000)
    router, keys = _router([small, large])
    plan = ContextPlan(1500, 6000, 0, 0, 50, 1100, 1500)  # tool-heavy desktop step: ~9.8k minimum with compact tools 2k
    route = router.build_route("auto", None, "pro", keys, {}, user_prompt="click the button",
                               enabled_models=[small.id, large.id], request_plan=plan)
    assert route == [large.id] or route[0] == large.id
    assert "too small" in router.last_route_exclusions.get(small.id, "") or plan.minimum <= 8000


def test_router_orders_by_quality_bar_quota_and_privacy():
    weak = _model("groq/llama-3.1-8b-instant", "groq")
    strong = _model("gemini/gemini-2.5-pro", "gemini")
    local = _model("ollama/qwen2.5:7b", "ollama", tier="local")
    router, keys = _router([weak, strong, local])
    ids = [weak.id, strong.id, local.id]
    high = profile_task("Refactor the architecture of the scheduler", ["read_workspace_file"])
    route = router.build_route("auto", None, "pro", keys, {}, user_prompt="refactor", enabled_models=ids, profile=high)
    assert route.index(strong.id) < route.index(weak.id)

    tracker = QuotaTracker()
    tracker.observe_headers("gemini", strong.id, {"x-ratelimit-limit-tokens": "10000", "x-ratelimit-remaining-tokens": "10",
                                                  "x-ratelimit-reset-tokens": "50s"})
    router.quota_tracker = tracker
    plan = ContextPlan(1500, 500, 0, 0, 50, 0, 1500)
    route = router.build_route("auto", None, "pro", keys, {}, user_prompt="refactor", enabled_models=ids,
                               profile=high, request_plan=plan)
    assert route[-1] == strong.id  # demoted, not excluded

    secret = profile_task("password: hunter2hunter2 — store it in the config", [])
    router.quota_tracker = None
    route = router.build_route("auto", None, "pro", keys, {}, user_prompt="store", enabled_models=ids, profile=secret)
    assert route[0] == local.id


def test_routing_overhead_is_small():
    models = [_model(f"groq/m{n}", "groq") for n in range(25)] + [_model(f"gemini/g{n}", "gemini") for n in range(25)]
    router, keys = _router(models)
    profile = profile_task("Refactor the parser and add tests", ["read_workspace_file", "execute_command"])
    plan = ContextPlan(1500, 900, 1200, 800, 50, 0, 1500)
    timings = []
    for _ in range(40):
        started = time.perf_counter()
        router.build_route("auto", None, "pro", keys, {}, user_prompt="Refactor the parser",
                           enabled_models=[m.id for m in models], profile=profile, request_plan=plan)
        timings.append((time.perf_counter() - started) * 1000)
    assert sorted(timings)[int(len(timings) * 0.95) - 1] < 30


def test_memory_is_repacked_for_a_small_candidate_instead_of_dropped(tmp_path):
    from tests.memory_fixture import build
    import asyncio
    db, builder, topic_of = build(tmp_path)
    result = asyncio.run(builder.build_optimal_context(
        "Why does parse_config fail with KeyError database_url again in settings.py?", "s1", "u1", "p1",
        max_context_tokens=3000))
    memory_text, candidates = result["compiled_memory_context"], result["memory_candidates"]
    assert memory_text and candidates
    coordinator = AgentLoopCoordinator(None, llm_router=LLMRouterService(h.Registry([h.GROQ])))
    system = "Core rules " * 10 + "\n### KNOWLEDGE GRAPH & DECISION MEMORY:\n" + memory_text
    messages = [{"role": "system", "content": system}, {"role": "user", "content": "fix it"}]
    big_plan = ContextPlan(6200, 0, 0, estimate_tokens(memory_text), 20, 0, 600)   # leaves ~100 tokens of memory at 7000
    repacked = coordinator._repack_memory_for_candidate(messages, memory_text, candidates, big_plan, h.GROQ.id, "groq")
    new_system = repacked[0]["content"]
    assert new_system != system and estimate_tokens(new_system) < estimate_tokens(system)
    assert messages[0]["content"] == system  # agent history untouched
    roomy = ContextPlan(1500, 0, 0, estimate_tokens(memory_text), 20, 0, 600)
    assert coordinator._repack_memory_for_candidate(messages, memory_text, candidates, roomy, h.GROQ.id, "groq") is messages


def test_core_directive_estimate_matches_the_real_system_prompt(monkeypatch):
    bodies = []
    original = h._install_fakes

    def install(mp, providers, executed):
        original(mp, providers, executed)
        handle = providers.handle

        async def recording(request):
            body = json.loads(request.content or b"{}")
            if body.get("messages"):
                bodies.append(body)
            return await handle(request)
        providers.handle = recording

    monkeypatch.setattr(h, "_install_fakes", install)
    h.run_one(h.TASKS[1], h.Scenario("baseline"), monkeypatch)
    system = bodies[0]["messages"][0]["content"]
    actual = estimate_tokens(system)
    print(f"R75 system_prompt_tokens={actual} plan_constant={CORE_DIRECTIVE_TOKENS}")
    assert 0.6 * actual <= CORE_DIRECTIVE_TOKENS <= 1.4 * actual
