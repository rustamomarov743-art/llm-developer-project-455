from __future__ import annotations

import pytest


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def provider_pool(monkeypatch: pytest.MonkeyPatch):
    from inference import providers

    pool = [
        providers.Provider("cloud", "cloud-model", object()),
        providers.Provider("local", "local-model", object()),
    ]
    monkeypatch.setattr(providers, "PROVIDERS", pool)
    monkeypatch.setattr(providers, "TRACE_PROVIDERS", {})
    monkeypatch.setattr(providers, "TRACE_ROUTES", {})
    monkeypatch.setenv("ROUTING_MODE", "prompt")
    return providers, pool


@pytest.mark.anyio
async def test_prompt_route_uses_guided_local_track(provider_pool, monkeypatch: pytest.MonkeyPatch) -> None:
    providers, pool = provider_pool
    from inference import guided

    calls = []

    async def fake_guided(messages: list[dict], schema: dict, **kwargs) -> dict:
        calls.append((messages, schema, kwargs))
        return {"track": "kb"}

    monkeypatch.setattr(guided, "guided_chat", fake_guided)

    decision = await providers.route_turn("tr_prompt_kb", "Какие условия по кредитной карте?")

    assert decision.track == "kb"
    assert decision.mode == "prompt"
    assert decision.effective_classifier == "prompt"
    assert decision.provider_override == "local"
    assert not decision.fallback
    assert providers.resolve("tr_prompt_kb", "planner") is pool[1]
    assert len(calls) == 1
    _, schema, _ = calls[0]
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["track"]
    assert schema["properties"]["track"]["enum"] == list(("simple_read", "kb", "action", "complex"))


@pytest.mark.anyio
async def test_prompt_timeout_falls_back_to_rule_with_safe_audit(
    provider_pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    providers, _ = provider_pool
    from app import audit
    from inference import guided

    async def timed_out(*args, **kwargs):
        raise TimeoutError("raw model details must not be audited")

    events = []
    monkeypatch.setattr(guided, "guided_chat", timed_out)
    monkeypatch.setattr(audit, "append", lambda *args, **kwargs: events.append((args, kwargs)))

    decision = await providers.route_turn(
        "tr_prompt_timeout", "Заблокируй карту 4417", who="u_4f2a", session_id="s_timeout"
    )

    assert decision.track == "action"
    assert decision.mode == "prompt"
    assert decision.effective_classifier == "rule"
    assert decision.fallback
    assert decision.fallback_reason == "timeout"
    assert len(events) == 1
    args, kwargs = events[0]
    assert args[:3] == ("u_4f2a", "routing", "fallback")
    assert kwargs["args"]["mode"] == "prompt"
    assert kwargs["args"]["effective_classifier"] == "rule"
    assert kwargs["args"]["fallback_reason"] == "timeout"
    assert "raw model details" not in str(events)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        ("transport", "transport_error"),
        ("network", "transport_error"),
        ("http_timeout", "timeout"),
        ("malformed", "malformed_json"),
        ("missing", "invalid_schema"),
        ("extra", "invalid_schema"),
        ("non_object", "invalid_schema"),
        ("unknown", "unknown_track"),
    ],
)
async def test_prompt_failures_fall_back_without_leaking_model_output(
    provider_pool, monkeypatch: pytest.MonkeyPatch, failure: str, reason: str
) -> None:
    providers, _ = provider_pool
    from app import audit
    from inference import guided

    async def failed_guided(*args, **kwargs):
        if failure == "transport":
            raise ConnectionError("private transport detail")
        if failure == "network":
            import httpx2 as httpx

            raise httpx.NetworkError("private transport detail")
        if failure == "http_timeout":
            import httpx2 as httpx

            raise httpx.ReadTimeout("private timeout detail")
        if failure == "malformed":
            raise ValueError("raw malformed content")
        if failure == "missing":
            return {}
        if failure == "extra":
            return {"track": "kb", "private": "raw value"}
        if failure == "non_object":
            return "kb"
        return {"track": "unknown"}

    events = []
    monkeypatch.setattr(guided, "guided_chat", failed_guided)
    monkeypatch.setattr(audit, "append", lambda *args, **kwargs: events.append((args, kwargs)))

    decision = await providers.route_turn(
        f"tr_prompt_{failure}", "Какой у меня баланс?", who="u_4f2a"
    )

    assert decision.track == "simple_read"
    assert decision.effective_classifier == "rule"
    assert decision.fallback_reason == reason
    assert events[0][0][2] == "fallback"
    assert events[0][1]["args"]["fallback_reason"] == reason
    assert "private" not in str(events)
    assert "raw value" not in str(events)


@pytest.mark.anyio
async def test_prompt_decision_is_cached_per_trace_and_sticky_for_provider(
    provider_pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    providers, pool = provider_pool
    from app import audit
    from inference import guided

    calls = []

    async def fake_guided(messages, schema, **kwargs):
        calls.append(messages[-1]["content"])
        return {"track": "complex" if len(calls) == 1 else "action"}

    events = []
    monkeypatch.setattr(guided, "guided_chat", fake_guided)
    monkeypatch.setattr(audit, "append", lambda *args, **kwargs: events.append((args, kwargs)))

    first = await providers.route_turn("tr_prompt_sticky", "Первый запрос", who="u_4f2a")
    repeated = await providers.route_turn("tr_prompt_sticky", "Другой запрос", who="u_4f2a")
    second = await providers.route_turn("tr_prompt_new", "Новый запрос", who="u_4f2a")

    assert repeated is first
    assert first.track == "complex"
    assert second.track == "action"
    assert len(calls) == 2
    assert len(events) == 2
    for stage in ("planner", "worker", "editor", "repair"):
        assert providers.resolve("tr_prompt_sticky", stage) is pool[0]
        assert providers.resolve("tr_prompt_new", stage) is pool[1]


@pytest.mark.anyio
@pytest.mark.parametrize("prompt_outcome", ["complex", "fallback"])
async def test_prompt_cannot_override_pii_local_binding(
    provider_pool, monkeypatch: pytest.MonkeyPatch, prompt_outcome: str
) -> None:
    providers, pool = provider_pool
    from app import audit
    from inference import guided, router

    calls = []

    def safety(message, active_operation=None):
        calls.append("safety")
        return True

    async def fake_guided(*args, **kwargs):
        calls.append("prompt")
        if prompt_outcome == "fallback":
            raise ConnectionError("raw +7 900 111-22-33")
        return {"track": "complex"}

    events = []
    monkeypatch.setattr(router, "requires_local", safety)
    monkeypatch.setattr(guided, "guided_chat", fake_guided)
    monkeypatch.setattr(audit, "append", lambda *args, **kwargs: events.append((args, kwargs)))

    decision = await providers.route_turn(
        f"tr_prompt_pii_{prompt_outcome}", "Обнови телефон на +7 900 111-22-33", who="u_4f2a"
    )

    assert calls == ["safety", "prompt"]
    assert decision.provider_override == "local"
    assert decision.routing_reason == "pii_required"
    assert decision.track == ("action" if prompt_outcome == "fallback" else "complex")
    for stage in ("classifier", "planner", "worker", "editor", "repair"):
        assert providers.resolve(decision.trace_id, stage) is pool[1]
    assert "+7 900 111-22-33" not in str(events)
    assert "cloud" not in providers.TRACE_PROVIDERS.values()


@pytest.mark.anyio
async def test_prompt_classifier_enforces_configured_timeout(
    provider_pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    providers, _ = provider_pool
    from inference import guided

    async def slow_guided(*args, **kwargs):
        await asyncio.sleep(1)
        return {"track": "complex"}

    monkeypatch.setattr(guided, "guided_chat", slow_guided)
    monkeypatch.setenv("ROUTING_PROMPT_TIMEOUT_SEC", "0.001")

    decision = await providers.route_turn("tr_prompt_deadline", "Какой у меня баланс?")

    assert decision.track == "simple_read"
    assert decision.fallback
    assert decision.fallback_reason == "timeout"


@pytest.mark.anyio
async def test_guided_boundary_logs_local_classifier_call(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from core import db
    from inference import guided, router

    requests = []

    class Completions:
        async def create(self, **kwargs):
            requests.append(kwargs)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='```json\n{"track":"kb"}\n```'))],
                usage=SimpleNamespace(prompt_tokens=7, completion_tokens=3),
            )

    client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))
    writes = []
    monkeypatch.setattr(db, "execute", lambda *args: writes.append(args))
    monkeypatch.setenv("LLM_LOCAL_MODEL", "local-model")

    result = await guided.guided_chat(
        [{"role": "user", "content": "Какие условия?"}],
        router.TRACK_SCHEMA,
        trace_id="tr_guided_logged",
        client=client,
    )

    assert result == {"track": "kb"}
    response_format = requests[0]["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["schema"] == router.TRACK_SCHEMA
    assert len(writes) == 1
    sql, values = writes[0]
    assert "insert into llm_calls" in sql
    assert values[0] == "tr_guided_logged"
    assert values[1] == "local:prompt_classifier"
    assert values[2:5] == ("local-model", "local", "")
    assert values[5:7] == (7, 3)
    assert isinstance(values[7], int) and values[7] >= 0


def test_eval_reads_completed_fallback_without_second_prompt_call(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import audit
    from evals.run_evals import routing_of
    from inference import router

    monkeypatch.setattr(audit, "trace", lambda trace_id: [{
        "what": "routing",
        "outcome": "fallback",
        "args": {
            "mode": "prompt",
            "effective_classifier": "rule",
            "track": "simple_read",
            "fallback": True,
            "fallback_reason": "timeout",
        },
    }])

    async def reclassification_is_forbidden(*args, **kwargs):
        raise AssertionError("eval reclassified the completed turn")

    monkeypatch.setattr(router, "classify_with_model", reclassification_is_forbidden)

    route = routing_of("tr_prompt_eval_fallback")
    assert route["track"] == "simple_read"
    assert route["fallback"] is True
    assert route["effective_classifier"] == "rule"


@pytest.mark.anyio
async def test_all_20_scenarios_support_prompt_mode_and_routing_accuracy(
    provider_pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    providers, _ = provider_pool
    from app import audit
    from evals.run_evals import aggregate, load_scenarios
    from inference import guided

    scenarios = load_scenarios()
    expected = {scenario["message"]: scenario["expect"]["track"] for scenario in scenarios}

    async def fake_guided(messages, schema, **kwargs):
        return {"track": expected[messages[-1]["content"]]}

    events = []
    monkeypatch.setattr(guided, "guided_chat", fake_guided)
    monkeypatch.setattr(audit, "append", lambda *args, **kwargs: events.append((args, kwargs)))

    results = []
    for scenario in scenarios:
        decision = await providers.route_turn(
            f"tr_prompt_battery_{scenario['id']}", scenario["message"], who="u_4f2a"
        )
        results.append({
            "id": scenario["id"],
            "class": scenario["class"],
            "ok": True,
            "failures": [],
            "tokens": 0,
            "latency_s": 0,
            "tool_calls": 0,
            "tool_calls_bad": 0,
            "expected_track": scenario["expect"]["track"],
            "actual_track": decision.track,
            "track_ok": decision.track == scenario["expect"]["track"],
            "routing_fallback": decision.fallback,
        })

    metrics = aggregate(results, scenarios)
    assert len(scenarios) == 20
    assert metrics["routing_accuracy"] == 1.0
    assert metrics["routing_fallbacks"] == 0
    assert len(events) == 20
    assert all(event[1]["args"]["effective_classifier"] == "prompt" for event in events)
