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
    monkeypatch.setenv("ROUTING_MODE", "rule")
    return providers, pool


@pytest.mark.anyio
async def test_contact_update_preserves_track_but_forces_local(
    provider_pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    providers, pool = provider_pool
    from app import audit
    from inference import router

    events = []
    monkeypatch.setattr(router, "classify", lambda message: "complex")
    monkeypatch.setattr(audit, "append", lambda *args, **kwargs: events.append((args, kwargs)))

    decision = await providers.route_turn(
        "tr_pii_phone",
        "Обнови телефон на +7 900 111-22-33",
        who="u_4f2a",
        session_id="s_pii_phone",
    )

    assert decision.track == "complex"
    assert decision.provider_override == "local"
    assert decision.routing_reason == "pii_required"
    assert providers.resolve("tr_pii_phone", "planner") is pool[1]
    assert events[0][1]["trace_id"] == "tr_pii_phone"
    assert events[0][1]["session_id"] == "s_pii_phone"
    assert "+7 900 111-22-33" not in str(events)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("message", "track"),
    [
        ("Обнови телефон на +7 900 111-22-33", "action"),
        ("Измени почту на new@example.ru", "action"),
        ("Обнови контактные данные", "action"),
        ("Какой у меня телефон?", "simple_read"),
        ("Покажи мою почту", "simple_read"),
        ("Какой телефон указан в профиле?", "simple_read"),
        ("Найди операции Ивану К.", "simple_read"),
        ("Покажи перевод Фёдору В.", "simple_read"),
        ("Найди операции по имени фёдору", "simple_read"),
        ("Создай обращение оператору: карта 4111111111111111", "action"),
        ("Создай тикет: спорная операция, Фёдор В.", "action"),
        ("Оформи обращение оператору от Фёдора В.", "action"),
        ("Покажи баланс и создай обращение оператору", "action"),
    ],
)
async def test_pii_operations_require_local(provider_pool, message: str, track: str) -> None:
    providers, pool = provider_pool

    decision = await providers.route_turn(f"tr_pii_{track}_{len(message)}", message)

    assert decision.track == track
    assert decision.provider_override == "local"
    assert decision.routing_reason == "pii_required"
    assert providers.resolve(decision.trace_id, "worker") is pool[1]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("message", "track", "override"),
    [
        ("Как обновить телефон?", "kb", "local"),
        ("Как создать обращение оператору?", "kb", "local"),
        ("Какой статус обращения?", "simple_read", "local"),
        ("Заблокируй карту 4417", "action", "local"),
        ("Найди операции за 2026-09 на сумму 590", "simple_read", "local"),
        ("Не меняй телефон", "simple_read", "local"),
        ("Что означает номер «4111111111111111»?", "kb", "local"),
        ("Какой баланс и какие условия по кредитной карте? Телефон для справки +7 900 111-22-33", "complex", "cloud"),
    ],
)
async def test_non_pii_operations_keep_semantic_routing(
    provider_pool, message: str, track: str, override: str
) -> None:
    providers, _ = provider_pool

    decision = await providers.route_turn(f"tr_plain_{track}_{len(message)}", message)

    assert decision.track == track
    assert decision.provider_override == override
    assert decision.routing_reason == "semantic_track"


@pytest.mark.anyio
@pytest.mark.parametrize("message", ["new@example.ru", "На +7 900 111-22-33", "да", "отмена"])
async def test_active_contact_update_makes_continuation_local(provider_pool, message: str) -> None:
    from types import SimpleNamespace

    providers, _ = provider_pool
    active = SimpleNamespace(action="contacts_update", details={}, pending_id="p_contacts")

    decision = await providers.route_turn(
        f"tr_active_{len(message)}", message, active_operation=active
    )

    assert decision.provider_override == "local"
    assert decision.routing_reason == "pii_required"


@pytest.mark.anyio
async def test_new_topic_does_not_inherit_contact_override(provider_pool) -> None:
    from types import SimpleNamespace

    providers, _ = provider_pool
    active = SimpleNamespace(action="contacts_update", details={}, pending_id="p_contacts")

    decision = await providers.route_turn(
        "tr_new_topic", "Почему списали 590 ₽ и какая комиссия?", active_operation=active
    )

    assert decision.track == "complex"
    assert decision.provider_override == "cloud"
    assert decision.routing_reason == "semantic_track"


@pytest.mark.anyio
async def test_active_counterparty_search_makes_name_continuation_local(provider_pool) -> None:
    from types import SimpleNamespace

    providers, _ = provider_pool
    active = SimpleNamespace(action="transaction_search", details={}, state="awaiting_value")

    decision = await providers.route_turn(
        "tr_active_counterparty", "Фёдору В.", active_operation=active
    )

    assert decision.provider_override == "local"
    assert decision.routing_reason == "pii_required"


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["rule", "prompt"])
async def test_generic_counterparty_search_retains_context_for_name_followup(
    provider_pool, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    from types import SimpleNamespace

    from app import audit, cards, guardrail_client, orchestrator
    from inference import guided, router

    providers, pool = provider_pool
    monkeypatch.setenv("ROUTING_MODE", mode)

    async def complex_classifier(*args, **kwargs):
        return {"track": "complex"}

    monkeypatch.setattr(router, "classify", lambda message: "complex")
    monkeypatch.setattr(guided, "guided_chat", complex_classifier)
    monkeypatch.setattr(audit, "append", lambda *args, **kwargs: None)
    monkeypatch.setattr(cards, "active", lambda session: None)
    monkeypatch.setattr(guardrail_client, "check", lambda *args, **kwargs: _safe_verdict())

    async def needs_value(session, message, emit):
        return SimpleNamespace(steps=[], question="Уточните имя контрагента")

    monkeypatch.setattr(orchestrator, "_plan_of", needs_value)
    session = SimpleNamespace(
        user=SimpleNamespace(sub="u_4f2a"), session_id=f"s_generic_search_{mode}",
        guard_state={}, pending_card=None, active_operation=None,
    )

    await orchestrator.run_turn(session, "Найди операции по имени", _emit)
    first_trace = session.trace_id
    assert session.active_operation is not None
    assert session.active_operation.action == "transaction_search"

    await orchestrator.run_turn(session, "Фёдору В.", _emit)
    second_trace = session.trace_id
    decision = providers.TRACE_ROUTES[second_trace]

    assert second_trace != first_trace
    assert decision.track == "complex"
    assert decision.routing_reason == "pii_required"
    assert decision.provider_override == "local"
    assert providers.resolve(second_trace, "worker") is pool[1]
    assert providers.TRACE_PROVIDERS[second_trace] == "local"


@pytest.mark.anyio
async def test_ambiguous_contact_update_fails_closed(provider_pool) -> None:
    providers, _ = provider_pool

    decision = await providers.route_turn(
        "tr_ambiguous_contact", "Измени данные на new@example.ru"
    )

    assert decision.track == "action"
    assert decision.provider_override == "local"
    assert decision.routing_reason == "pii_required"


@pytest.mark.anyio
async def test_safety_detector_failure_fails_closed_without_pii_audit(
    provider_pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    providers, pool = provider_pool
    from app import audit
    from inference import router

    def failed_detector(message: str, active_operation=None) -> bool:
        raise RuntimeError("detector unavailable")

    events = []
    monkeypatch.setattr(router, "requires_local", failed_detector)
    monkeypatch.setattr(router, "classify", lambda message: "complex")
    monkeypatch.setattr(audit, "append", lambda *args, **kwargs: events.append((args, kwargs)))
    message = "Создай обращение для Фёдора В., карта 4111111111111111"

    decision = await providers.route_turn(
        "tr_safety_down", message, who="u_4f2a", session_id="s_safety_down"
    )

    assert decision.provider_override == "local"
    assert decision.routing_reason == "pii_required"
    assert providers.resolve("tr_safety_down") is pool[1]
    safety = next(event for event in events if event[0][1] == "pii_safety")
    assert safety[0][2] == "error"
    assert safety[1]["trace_id"] == "tr_safety_down"
    assert safety[1]["detail"] == "detector_failed"
    assert "Фёдор" not in str(events)
    assert "4111111111111111" not in str(events)


@pytest.mark.anyio
async def test_pii_route_never_resolves_cloud_when_local_is_down(provider_pool) -> None:
    providers, pool = provider_pool
    await providers.route_turn("tr_local_down", "Обнови телефон на +7 900 111-22-33")
    pool[1].cool_down()

    for stage in ("classifier", "planner", "worker", "editor", "repair"):
        with pytest.raises(RuntimeError, match="local"):
            providers.resolve("tr_local_down", stage)


@pytest.mark.anyio
async def test_pii_model_failure_has_no_cloud_failover(
    provider_pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    providers, _ = provider_pool
    from agents import Agent, Runner

    calls = []

    async def local_failed(agent, run_input):
        calls.append(agent.model.model)
        error = RuntimeError("local unavailable")
        error.status_code = 503
        raise error

    monkeypatch.setattr(Runner, "run", local_failed)
    await providers.route_turn("tr_no_failover", "Создай обращение оператору")

    with pytest.raises(RuntimeError, match="local"):
        await providers.run(Agent(name="planner"), "raw request", trace_id="tr_no_failover")

    assert calls == ["local-model"]


@pytest.mark.anyio
async def test_orchestrator_supplies_active_pii_operation_to_safety(
    provider_pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from app import audit, guardrail_client, orchestrator
    from inference import router

    providers, _ = provider_pool
    active = SimpleNamespace(action="contacts_update", details={}, pending_id="p_active")
    seen = []
    original_route = providers.route_turn

    async def observed_route(trace_id, message, **kwargs):
        seen.append(kwargs.get("active_operation"))
        return await original_route(trace_id, message, **kwargs)

    async def planned(session, message, emit):
        return SimpleNamespace(steps=[], question="Уточните телефон")

    monkeypatch.setattr("inference.route_turn", observed_route)
    monkeypatch.setattr(audit, "append", lambda *args, **kwargs: None)
    monkeypatch.setattr(orchestrator, "_plan_of", planned)
    monkeypatch.setattr(guardrail_client, "check", lambda *args, **kwargs: _safe_verdict())
    monkeypatch.setattr(router, "classify", lambda message: "complex")
    session = SimpleNamespace(
        user=SimpleNamespace(sub="u_4f2a"),
        session_id="s_active_pii",
        guard_state={},
        pending_card=active,
    )

    await orchestrator.run_turn(session, "+7 900 111-22-33", _emit)

    assert seen == [active]
    decision = providers.TRACE_ROUTES[session.trace_id]
    assert decision.track == "complex"
    assert decision.provider_override == "local"
    assert decision.routing_reason == "pii_required"


@pytest.mark.anyio
async def test_complex_cloud_route_masks_every_message_and_tool_argument(
    provider_pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    import copy
    import json

    from core import db
    from inference.anonymizer import MaskedAsyncOpenAI
    from services import store

    providers, _ = provider_pool
    monkeypatch.setattr(store, "clients_all_names", lambda: ["Анна", "Борис"])
    monkeypatch.setattr(db, "fetchall", lambda *args, **kwargs: [])
    decision = await providers.route_turn(
        "tr_cloud_masked",
        "Какой баланс и какие условия по кредитной карте? Телефон для справки +7 900 111-22-33",
    )
    messages = [
        {"role": "system", "content": "Оператор Ольга, технический txn_id=t_a09"},
        {"role": "user", "content": [
            {"type": "text", "text": "Анна, +7 900 111-22-33, new@example.ru"},
        ]},
        {"role": "assistant", "tool_calls": [{"function": {
            "arguments": json.dumps({"card": "4111 1111 1111 1111", "account": "40817810000000000001"})
        }}]},
        {"role": "tool", "content": "Период 2026-09, сумма 590, маска •4417"},
    ]
    original = copy.deepcopy(messages)
    captured = []

    class Completions:
        async def create(self, **kwargs):
            captured.append(kwargs)
            return {"ok": True}

    class Chat:
        completions = Completions()

    class Client:
        chat = Chat()

    client = MaskedAsyncOpenAI(Client())
    await client.chat.completions.create(messages=messages)

    assert decision.track == "complex"
    assert decision.provider_override == "cloud"
    assert decision.routing_reason == "semantic_track"
    assert messages == original
    rendered = json.dumps(captured, ensure_ascii=False)
    for value in ("Анна", "+7 900 111-22-33", "new@example.ru", "4111 1111 1111 1111", "40817810000000000001"):
        assert value not in rendered
    for value in ("Ольга", "txn_id=t_a09", "2026-09", "590", "•4417"):
        assert value in rendered


async def _safe_verdict():
    from types import SimpleNamespace

    return SimpleNamespace(available=True, safe=True)


async def _emit(event: dict) -> None:
    return None


def test_counterparty_search_returns_transaction_from_description(monkeypatch: pytest.MonkeyPatch) -> None:
    from core import db
    from services import store

    row = {
        "txn_id": "t_counterparty",
        "merchant": None,
        "description": "Перевод Ивану К.",
        "amount": 1500,
    }

    def search(query: str, params: tuple):
        if "description ILIKE" not in query:
            return []
        return [row] if "иван" in row["description"].lower() else []

    monkeypatch.setattr(db, "fetchall", search)

    result = store.find_transactions("u_4f2a", merchant="Иван")

    assert result == [row]


@pytest.mark.anyio
async def test_local_outage_during_pii_turn_escalates_without_cloud(
    provider_pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from app import audit, guardrail_client, orchestrator

    providers, pool = provider_pool
    pool[1].cool_down()
    tool_calls = []
    events = []
    audit_events = []

    class Pool:
        async def call(self, resource, tool, args):
            tool_calls.append((resource, tool, args))
            return {"ticket_id": "t_local_down"}

    async def emit(event: dict) -> None:
        events.append(event)

    async def unexpected_guardrail(*args, **kwargs):
        raise AssertionError("model pipeline must not run while local is unavailable")

    monkeypatch.setattr(audit, "append", lambda *args, **kwargs: audit_events.append((args, kwargs)))
    monkeypatch.setattr(guardrail_client, "check", unexpected_guardrail)
    session = SimpleNamespace(
        user=SimpleNamespace(sub="u_4f2a"),
        session_id="s_local_down",
        guard_state={},
        pending_card=None,
        pool=Pool(),
    )

    await orchestrator.run_turn(session, "Обнови телефон на +7 900 111-22-33", emit)

    assert [call[1] for call in tool_calls] == ["create_ticket"]
    assert "t_local_down" in events[-1]["text"]
    routing = next(event for event in audit_events if event[0][1] == "routing")
    assert routing[1]["trace_id"] == session.trace_id
    assert routing[1]["args"]["routing_reason"] == "pii_required"
    assert "cloud" not in providers.TRACE_PROVIDERS.values()


@pytest.mark.anyio
async def test_orchestrator_tracks_clarification_until_explicit_topic_change(
    provider_pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from app import audit, cards, guardrail_client, orchestrator

    providers, _ = provider_pool
    active_contexts = []
    original_route = providers.route_turn

    async def observed_route(trace_id, message, **kwargs):
        active_contexts.append(kwargs.get("active_operation"))
        return await original_route(trace_id, message, **kwargs)

    async def needs_value(session, message, emit):
        return SimpleNamespace(steps=[], question="Уточните значение")

    monkeypatch.setattr("inference.route_turn", observed_route)
    monkeypatch.setattr(audit, "append", lambda *args, **kwargs: None)
    monkeypatch.setattr(cards, "active", lambda session: session.pending_card)
    monkeypatch.setattr(orchestrator, "_plan_of", needs_value)
    monkeypatch.setattr(guardrail_client, "check", lambda *args, **kwargs: _safe_verdict())
    session = SimpleNamespace(
        user=SimpleNamespace(sub="u_4f2a"),
        session_id="s_clarification_lifecycle",
        guard_state={},
        pending_card=None,
        active_operation=None,
    )

    await orchestrator.run_turn(session, "Обнови контактные данные", _emit)
    assert session.active_operation is not None

    await orchestrator.run_turn(session, "new@example.ru", _emit)
    second_route = providers.TRACE_ROUTES[session.trace_id]
    assert active_contexts[1] is session.active_operation
    assert second_route.routing_reason == "pii_required"
    assert second_route.provider_override == "local"

    await orchestrator.run_turn(
        session, "Какой баланс и какие условия по кредитной карте?", _emit
    )
    third_route = providers.TRACE_ROUTES[session.trace_id]
    assert third_route.routing_reason == "semantic_track"
    assert third_route.provider_override == "cloud"
    assert session.active_operation is None


@pytest.mark.anyio
async def test_cancelling_clarification_restores_independent_routing(
    provider_pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from app import audit, cards, guardrail_client, orchestrator

    providers, _ = provider_pool
    active = SimpleNamespace(action="pii_dependent", state="awaiting_value")

    async def no_model(*args, **kwargs):
        raise AssertionError("отмена не должна вызывать модель")

    monkeypatch.setattr(audit, "append", lambda *args, **kwargs: None)
    monkeypatch.setattr(cards, "active", lambda session: None)
    monkeypatch.setattr(orchestrator, "_plan_of", no_model)
    monkeypatch.setattr(guardrail_client, "check", lambda *args, **kwargs: _safe_verdict())
    session = SimpleNamespace(
        user=SimpleNamespace(sub="u_4f2a"), session_id="s_cancel_clarification",
        guard_state={}, pending_card=None, active_operation=active,
    )

    await orchestrator.run_turn(session, "отмена", _emit)

    assert session.active_operation is None
    assert providers.TRACE_ROUTES[session.trace_id].routing_reason == "pii_required"
    next_route = await providers.route_turn(
        "tr_after_cancel", "Почему списали 590 ₽ и какая комиссия?"
    )
    assert next_route.track == "complex"
    assert next_route.provider_override == "cloud"
    assert next_route.routing_reason == "semantic_track"


@pytest.mark.anyio
async def test_explicit_topic_preserves_live_confirmation_card(
    provider_pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from app import audit, cards, guardrail_client, orchestrator

    providers, _ = provider_pool
    card = cards.Card(
        pending_id="p_still_live", action="contacts_update", details={},
        view={"что": "обновление контактных данных"},
        session_id="s_live_card", sub="u_4f2a",
    )

    async def new_topic_plan(session, message, emit):
        return SimpleNamespace(steps=[], question="Ответ по новой теме")

    monkeypatch.setattr(audit, "append", lambda *args, **kwargs: None)
    monkeypatch.setattr(orchestrator, "_plan_of", new_topic_plan)
    monkeypatch.setattr(guardrail_client, "check", lambda *args, **kwargs: _safe_verdict())
    session = SimpleNamespace(
        user=SimpleNamespace(sub="u_4f2a"), session_id="s_live_card",
        guard_state={}, pending_card=card, active_operation=None,
    )

    await orchestrator.run_turn(
        session, "Какой баланс и какие условия по кредитной карте?", _emit
    )

    assert session.pending_card is card
    assert providers.TRACE_ROUTES[session.trace_id].provider_override == "cloud"
    followup = await providers.route_turn(
        "tr_live_card_followup", "да", active_operation=session.pending_card
    )
    assert followup.routing_reason == "pii_required"


@pytest.mark.anyio
async def test_local_outage_on_inherited_pii_turn_degrades_without_repeating_action(
    provider_pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from app import audit, cards, guardrail_client, orchestrator

    providers, pool = provider_pool
    pool[1].cool_down()
    active = SimpleNamespace(action="contacts_update", state="awaiting_value")
    calls = []

    class Pool:
        async def call(self, resource, tool, args):
            calls.append((resource, tool, args))
            return {"ticket_id": "t_inherited_down"}

    async def local_down(*args, **kwargs):
        raise RuntimeError("local unavailable")

    monkeypatch.setattr(audit, "append", lambda *args, **kwargs: None)
    monkeypatch.setattr(cards, "active", lambda session: None)
    monkeypatch.setattr(orchestrator, "_plan_of", local_down)
    monkeypatch.setattr(guardrail_client, "check", lambda *args, **kwargs: _safe_verdict())
    session = SimpleNamespace(
        user=SimpleNamespace(sub="u_4f2a"), session_id="s_inherited_down",
        guard_state={}, pending_card=None, active_operation=active, pool=Pool(),
    )

    await orchestrator.run_turn(session, "new@example.ru", _emit)

    assert [call[1] for call in calls] == ["create_ticket"]
    assert session.active_operation is None
    assert "cloud" not in providers.TRACE_PROVIDERS.values()
    assert providers.TRACE_ROUTES[session.trace_id].routing_reason == "pii_required"


@pytest.mark.anyio
async def test_pii_confirmation_uses_card_without_model_even_when_local_is_down(
    provider_pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    from types import SimpleNamespace

    from app import audit, cards, guardrail_client, orchestrator

    providers, pool = provider_pool
    pool[1].cool_down()
    card = cards.Card(
        pending_id="p_original_contact",
        action="contacts_update",
        details={"phone": "+7 900 111-22-33"},
        view={"что": "обновление контактных данных"},
        session_id="s_confirm_without_model",
        sub="u_4f2a",
    )
    calls = []
    settled = []

    class Pool:
        async def call(self, resource, tool, args):
            calls.append((resource, tool, args))
            return {"outcome": "updated"}

    class Pep:
        async def confirm(self, pending):
            return SimpleNamespace(allowed=True)

        async def execute(self, pending):
            return SimpleNamespace(allowed=True)

    async def execute_once(key, sub, action, call):
        return SimpleNamespace(result=await call(), duplicate=False)

    def settle(session, pending, state):
        settled.append(state)
        session.pending_card = None

    async def no_model(*args, **kwargs):
        raise AssertionError("подтверждение не должно вызывать модель")

    monkeypatch.setattr(audit, "append", lambda *args, **kwargs: None)
    monkeypatch.setattr(guardrail_client, "check", lambda *args, **kwargs: _safe_verdict())
    monkeypatch.setattr(orchestrator, "pep_of", lambda session: Pep())
    monkeypatch.setattr(orchestrator.idempotency, "execute", execute_once)
    monkeypatch.setattr(orchestrator, "_plan_of", no_model)
    monkeypatch.setattr(orchestrator, "run_agent", no_model)
    monkeypatch.setattr(cards, "settle", settle)
    session = SimpleNamespace(
        user=SimpleNamespace(sub="u_4f2a"),
        session_id="s_confirm_without_model",
        guard_state={},
        pending_card=card,
        pool=Pool(),
    )

    await orchestrator.run_turn(session, "да", _emit)

    assert settled == ["confirmed"]
    assert [call[1] for call in calls] == ["execute_action"]
    assert json.loads(calls[0][2]["details_json"]) == card.details
    assert calls[0][2]["pending_id"] == "p_original_contact"
    assert "cloud" not in providers.TRACE_PROVIDERS.values()

    next_route = await providers.route_turn(
        "tr_after_confirmed",
        "Какой баланс и какие условия по кредитной карте?",
        active_operation=session.pending_card,
    )
    assert next_route.provider_override == "cloud"
    assert next_route.routing_reason == "semantic_track"


@pytest.mark.anyio
async def test_safety_runs_before_prompt_classifier(
    provider_pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    providers, _ = provider_pool
    from inference import guided, router

    calls = []

    def safety(message: str, active_operation=None) -> bool:
        calls.append("safety")
        return True

    async def fake_guided(*args, **kwargs):
        calls.append("prompt")
        return {"track": "action"}

    monkeypatch.setattr(router, "requires_local", safety)
    monkeypatch.setattr(guided, "guided_chat", fake_guided)
    monkeypatch.setenv("ROUTING_MODE", "prompt")

    decision = await providers.route_turn("tr_prompt_safety", "Создай обращение оператору")

    assert calls == ["safety", "prompt"]
    assert decision.provider_override == "local"
    assert decision.routing_reason == "pii_required"
