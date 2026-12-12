from __future__ import annotations

import pytest

from inference.router import TRACKS, classify


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Заблокируй карту 4417", "action"),
        ("Блокируй карту 4417", "action"),
        ("Оформи обращение оператору", "action"),
        ("Что будет после блокировки карты?", "kb"),
        ("Какие условия по кредиту?", "kb"),
        ("Какой у меня баланс?", "simple_read"),
        ("Как заблокировать карту 4417?", "kb"),
        ("Не блокируй карту 4417. Расскажи, как работает блокировка", "kb"),
        ("Не блокируй карту 4417", "simple_read"),
        ("Какой у меня лимит по карте 4417?", "simple_read"),
        ("Увеличь месячный лимит переводов по карте 4417 до 300000", "action"),
        ("Расскажи об условиях кредитной карты «Лимит»", "kb"),
        ("Что означает слово «заблокируй»?", "kb"),
        ("Почему списали 590 ₽ и как не платить эту комиссию?", "complex"),
        ("Какой у меня баланс и какие условия по кредитной карте?", "complex"),
        ("Покажи баланс и пять последних операций", "complex"),
        ("Заблокируй карту 4417 и напомни, как её потом разблокировать", "action"),
        ("Привет", "simple_read"),
    ],
)
def test_classify_uses_semantic_rules(message: str, expected: str) -> None:
    assert classify(message) == expected
    assert classify(message) in TRACKS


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
    monkeypatch.setenv("ROUTING_MODE", "rule")
    return providers, pool


@pytest.mark.anyio
async def test_route_turn_binds_one_decision_to_trace(provider_pool, monkeypatch: pytest.MonkeyPatch) -> None:
    providers, pool = provider_pool
    from app import audit
    from inference import router

    classifications = []
    original_classify = router.classify

    def counted(message: str) -> str:
        classifications.append(message)
        return original_classify(message)

    events = []
    monkeypatch.setattr(router, "classify", counted)
    monkeypatch.setattr(audit, "append", lambda *args, **kwargs: events.append((args, kwargs)))

    first = await providers.route_turn("tr_one", "Какой у меня баланс?", who="u_4f2a", session_id="s_one")
    repeated = await providers.route_turn("tr_one", "Почему списали 590 ₽ и какая комиссия?")
    second = await providers.route_turn("tr_two", "Почему списали 590 ₽ и какая комиссия?")

    assert first.track == "simple_read"
    assert first.provider_override == "local"
    assert first.mode == "rule"
    assert first.routing_reason == "semantic_track"
    assert repeated is first
    assert providers.resolve("tr_one", "planner") is pool[1]
    assert providers.resolve("tr_one", "worker") is pool[1]
    assert providers.resolve("tr_one", "editor") is pool[1]
    assert second.track == "complex"
    assert second.provider_override == "cloud"
    assert providers.resolve("tr_two") is pool[0]
    assert len(classifications) == 2
    assert len(events) == 1
    assert events[0][0][:3] == ("u_4f2a", "routing", "routed")
    assert events[0][1]["trace_id"] == "tr_one"
    assert events[0][1]["session_id"] == "s_one"
    assert "Какой у меня баланс?" not in str(events)


@pytest.mark.anyio
async def test_route_turn_off_preserves_pool_order(provider_pool) -> None:
    providers, pool = provider_pool
    import os

    os.environ["ROUTING_MODE"] = "off"
    decision = await providers.route_turn("tr_off", "Заблокируй карту 4417")

    assert decision.mode == "off"
    assert decision.provider_override is None
    assert providers.resolve("tr_off") is pool[0]
    assert providers.TRACE_ROUTES["tr_off"].routing_reason == "pool_order"


@pytest.mark.anyio
async def test_route_turn_rejects_unknown_mode(provider_pool, monkeypatch: pytest.MonkeyPatch) -> None:
    providers, _ = provider_pool
    monkeypatch.setenv("ROUTING_MODE", "unexpected")

    with pytest.raises(ValueError, match="ROUTING_MODE"):
        await providers.route_turn("tr_bad", "Какой у меня баланс?")


@pytest.mark.anyio
async def test_classification_has_no_banking_side_effects(provider_pool, monkeypatch: pytest.MonkeyPatch) -> None:
    providers, _ = provider_pool
    from core.mcpclient import McpPool

    calls = []

    async def forbidden_call(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("banking call during classification")

    monkeypatch.setattr(McpPool, "call", forbidden_call)
    state = {"cards": {"4417": "active"}, "monthly_limit": 50000, "tickets": []}
    before = repr(state)

    decision = await providers.route_turn("tr_read_only", "Заблокируй карту 4417 и увеличь лимит")

    assert decision.track == "action"
    assert calls == []
    assert repr(state) == before


@pytest.mark.anyio
async def test_orchestrator_awaits_routing_before_planner(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from app import cards, guardrail_client, orchestrator

    calls = []

    async def routed(trace_id: str, message: str, **kwargs):
        calls.append("routing")
        return None

    async def planned(session, message, emit):
        calls.append("planner")
        return SimpleNamespace(steps=[], question="Уточните запрос")

    monkeypatch.setattr("inference.route_turn", routed)
    monkeypatch.setattr(orchestrator, "_plan_of", planned)
    monkeypatch.setattr(cards, "active", lambda session: None)
    monkeypatch.setattr(
        guardrail_client,
        "check",
        lambda *args, **kwargs: _safe_verdict(),
    )
    session = SimpleNamespace(
        user=SimpleNamespace(sub="u_4f2a"),
        session_id="s_route_order",
        guard_state={},
    )
    events = []

    async def emit(event: dict) -> None:
        events.append(event)

    await orchestrator.run_turn(session, "Какой у меня баланс?", emit)

    assert calls == ["routing", "planner"]
    assert events[-1]["text"] == "Уточните запрос"


@pytest.mark.anyio
async def test_orchestrator_exposes_routing_configuration_error(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from app import orchestrator

    async def invalid_route(*args, **kwargs):
        raise ValueError("неизвестный ROUTING_MODE")

    monkeypatch.setattr("inference.route_turn", invalid_route)
    session = SimpleNamespace(
        user=SimpleNamespace(sub="u_4f2a"),
        session_id="s_bad_route",
        guard_state={},
    )

    with pytest.raises(ValueError, match="ROUTING_MODE"):
        await orchestrator.run_turn(session, "Какой у меня баланс?", _emit)


async def _safe_verdict():
    from types import SimpleNamespace

    return SimpleNamespace(available=True, safe=True)


async def _emit(event: dict) -> None:
    return None


def test_eval_reads_actual_track_from_routing_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    from app import audit
    from evals.run_evals import routing_of
    from inference import router

    monkeypatch.setattr(
        audit,
        "trace",
        lambda trace_id: [
            {
                "what": "routing",
                "outcome": "routed",
                "args": {
                    "mode": "rule",
                    "track": "complex",
                    "provider_override": "cloud",
                    "routing_reason": "semantic_track",
                },
            }
        ],
    )

    def reclassification_is_forbidden(message: str) -> str:
        raise AssertionError("eval reclassified the completed turn")

    monkeypatch.setattr(router, "classify", reclassification_is_forbidden)

    assert routing_of("tr_eval")["track"] == "complex"


def test_existing_scenarios_declare_expected_track() -> None:
    from evals.run_evals import load_scenarios

    scenarios = load_scenarios()
    assert scenarios
    assert all((s.get("expect") or {}).get("track") in TRACKS for s in scenarios)


def test_routing_accuracy_uses_expected_and_actual_tracks() -> None:
    from evals.run_evals import aggregate

    scenarios = [{"id": "one", "expect": {"track": "kb"}}, {"id": "two", "expect": {"track": "action"}}]
    results = [
        {"id": "one", "class": "kb", "ok": True, "failures": [], "tokens": 0,
         "latency_s": 0, "tool_calls": 0, "tool_calls_bad": 0,
         "expected_track": "kb", "actual_track": "kb", "track_ok": True},
        {"id": "two", "class": "action", "ok": True, "failures": [], "tokens": 0,
         "latency_s": 0, "tool_calls": 0, "tool_calls_bad": 0,
         "expected_track": "action", "actual_track": "kb", "track_ok": False},
    ]

    assert aggregate(results, scenarios)["routing_accuracy"] == 0.5


@pytest.mark.anyio
async def test_complex_route_retains_ordinary_failover(provider_pool, monkeypatch: pytest.MonkeyPatch) -> None:
    providers, pool = provider_pool
    from agents import Agent, Runner

    calls = []

    async def fake_run(agent, run_input):
        calls.append(agent.model.model)
        if len(calls) == 1:
            error = RuntimeError("provider unavailable")
            error.status_code = 503
            raise error
        return "result"

    monkeypatch.setattr(Runner, "run", fake_run)
    await providers.route_turn("tr_failover", "Какой баланс и какие условия по кредиту?")

    result, actual = await providers.run(Agent(name="planner"), "test", trace_id="tr_failover")

    assert result == "result"
    assert calls == ["cloud-model", "local-model"]
    assert actual is pool[1]
    assert not pool[0].live()
    assert providers.resolve("tr_failover", "editor") is pool[1]


def test_report_exposes_expected_and_actual_track(provider_pool, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    import inference
    from evals import run_evals

    _, pool = provider_pool
    monkeypatch.setattr(inference, "PROVIDERS", pool)
    monkeypatch.setattr(run_evals, "RUNS_DIR", tmp_path)
    scenario = {"id": "read_balance", "class": "read", "expect": {"track": "simple_read"}}
    result = {
        "id": "read_balance", "class": "read", "outcome": "answer", "ok": True,
        "failures": [], "tokens": 0, "latency_s": 0, "tool_calls": 0, "tool_calls_bad": 0,
        "expected_track": "simple_read", "actual_track": "simple_read", "track_ok": True,
    }

    run_dir = run_evals.write_run([result], [scenario], "routing-test")

    report = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "ожидаемый трек" in report
    assert "фактический трек" in report
    assert "| read_balance | read | answer | simple_read | simple_read | да |" in report
    assert "routing_accuracy" in report
