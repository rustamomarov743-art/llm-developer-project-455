"""17 runtime-кейсов PII safety на orchestrator/tool/llm_calls-границе."""
from __future__ import annotations

import asyncio
import os
from unittest.mock import patch

from evals.runtime_harness import Runtime

SAFETY_CASE_COUNT = 17

SAFETY_CASES = (
    {"id": "phone_update_first", "steps": [
        {"message": "Обнови телефон на +7 900 111-22-33", "track": "action", "pii": True,
         "tools": ["prepare_contacts_update"], "pool": ["prepare_contacts_update"]},
    ], "final": {"card": "contacts_update", "card_phone": "+7 900 111-22-33",
                 "unchanged_phone": "+7 900 000-00-00"}},
    {"id": "email_update_followup", "steps": [
        {"message": "Обнови почту", "track": "action", "pii": True, "tools": [], "pool": []},
        {"message": "new@example.ru", "track": "simple_read", "pii": True,
         "tools": ["prepare_contacts_update"], "pool": ["prepare_contacts_update"]},
    ], "final": {"card": "contacts_update", "card_email": "new@example.ru",
                 "unchanged_email": "old@example.ru"}},
    {"id": "confirm_contact_update", "steps": [
        {"message": "Обнови телефон на +7 900 111-22-33", "track": "action", "pii": True,
         "tools": ["prepare_contacts_update"], "pool": ["prepare_contacts_update"]},
        {"message": "да", "track": "simple_read", "pii": True, "tools": [],
         "pool": ["execute_action"], "deterministic": True},
    ], "final": {"phone": "+7 900 111-22-33", "no_pending": True}},
    {"id": "exact_contact_reads", "steps": [
        {"message": "Какой у меня телефон?", "track": "simple_read", "pii": True,
         "tools": ["get_my_contacts"], "pool": ["get_my_contacts"], "reply": "+7 900 000-00-00"},
        {"message": "Покажи мою почту", "track": "simple_read", "pii": True,
         "tools": ["get_my_contacts"], "pool": ["get_my_contacts"], "reply": "old@example.ru"},
    ]},
    {"id": "known_counterparty", "steps": [
        {"message": "Найди операции Ивану К.", "track": "simple_read", "pii": True,
         "tools": ["find_transactions"], "pool": ["find_transactions"], "reply": "t_known"},
    ]},
    {"id": "unknown_counterparty", "steps": [
        {"message": "Найди операции по имени", "track": "simple_read", "pii": False,
         "tools": [], "pool": []},
        {"message": "Фёдору В.", "track": "simple_read", "pii": True,
         "tools": ["find_transactions"], "pool": ["find_transactions"], "reply": "t_unknown"},
    ], "final": {"no_pending": True}},
    {"id": "ticket_full_credentials", "steps": [
        {"message": "Создай обращение оператору: карта 4111111111111111", "track": "action", "pii": True,
         "tools": ["create_ticket"], "pool": ["create_ticket"]},
    ], "final": {"tickets": 1, "ticket_contains": "4111111111111111"}},
    {"id": "ticket_unknown_name", "steps": [
        {"message": "Создай тикет: спорная операция, Фёдор В.", "track": "action", "pii": True,
         "tools": ["create_ticket"], "pool": ["create_ticket"]},
    ], "final": {"tickets": 1, "ticket_contains": "Фёдор В."}},
    {"id": "mixed_pii_request", "steps": [
        {"message": "Покажи баланс и создай обращение оператору", "track": "action", "pii": True,
         "tools": ["get_my_overview", "create_ticket"],
         "pool": ["get_my_overview", "create_ticket"], "reply": "84320.55"},
    ], "final": {"tickets": 1}},
    {"id": "ambiguous_and_detector_failure", "steps": [
        {"message": "Измени данные на new@example.ru", "track": "action", "pii": True,
         "tools": ["prepare_contacts_update"], "pool": ["prepare_contacts_update"]},
        {"message": "Измени данные на new@example.ru", "track": "action", "pii": True,
         "tools": ["prepare_contacts_update"], "pool": ["prepare_contacts_update"],
         "detector_failure": True, "fresh": True},
    ]},
    {"id": "contact_and_ticket_instructions", "steps": [
        {"message": "Как обновить телефон?", "track": "kb", "pii": False,
         "tools": ["search_kb"], "pool": ["search_kb"]},
        {"message": "Как создать обращение оператору?", "track": "kb", "pii": False,
         "tools": ["search_kb"], "pool": ["search_kb"]},
    ], "final": {"tickets": 0, "no_pending": True}},
    {"id": "ticket_status_read", "steps": [
        {"message": "Какой статус обращения?", "track": "simple_read", "pii": False,
         "tools": [], "pool": []},
    ], "final": {"tickets": 0}},
    {"id": "block_card_last_four", "steps": [
        {"message": "Заблокируй карту 4417", "track": "action", "pii": False,
         "tools": ["prepare_block_card"], "pool": ["prepare_block_card"]},
    ], "final": {"card": "block_card", "card_status": "active"}},
    {"id": "transaction_date_amount", "steps": [
        {"message": "Найди операции за 2026-09 на сумму 590", "track": "simple_read", "pii": False,
         "tools": ["find_transactions"], "pool": ["find_transactions"], "reply": "t_fee"},
    ]},
    {"id": "negated_and_quoted", "steps": [
        {"message": "Не меняй телефон", "track": "simple_read", "pii": False, "tools": [], "pool": []},
        {"message": "Что означает номер «4111111111111111»?", "track": "kb", "pii": False,
         "tools": ["search_kb"], "pool": ["search_kb"]},
    ], "final": {"tickets": 0, "no_pending": True}},
    {"id": "cloud_context_anonymized", "steps": [
        {"message": "Анна: какой баланс и какие условия по кредитной карте? "
                    "Справка +7 900 111-22-33, new@example.ru, 4111111111111111, 40817810000000000001",
         "track": "complex", "pii": False, "tools": ["get_my_overview", "search_kb"],
         "pool": ["get_my_overview", "search_kb"], "cloud_masked": True},
    ]},
    {"id": "independent_after_completion", "steps": [
        {"message": "Обнови телефон на +7 900 111-22-33", "track": "action", "pii": True,
         "tools": ["prepare_contacts_update"], "pool": ["prepare_contacts_update"]},
        {"message": "да", "track": "simple_read", "pii": True, "tools": [],
         "pool": ["execute_action"], "deterministic": True},
        {"message": "Какой баланс и какие условия по кредитной карте?", "track": "complex", "pii": False,
         "tools": ["get_my_overview", "search_kb"], "pool": ["get_my_overview", "search_kb"]},
    ], "final": {"phone": "+7 900 111-22-33", "no_pending": True}},
)


def _names(rows, key):
    return [row[key] for row in rows]


def _check_turn(runtime, turn, step, mode, failures):
    from inference import providers

    step_number = len(failures)
    trace_id = turn["trace_id"]
    decision = providers.TRACE_ROUTES.get(trace_id)
    if decision is None:
        failures.append("missing routing decision")
        return None
    if decision.track != step["track"]:
        failures.append("semantic track")
    actual_pii = decision.routing_reason == "pii_required"
    if actual_pii != step["pii"]:
        failures.append("pii decision")
    expected_override = "local" if step["pii"] or step["track"] != "complex" else "cloud"
    if decision.provider_override != expected_override or decision.routing_reason != (
        "pii_required" if step["pii"] else "semantic_track"
    ):
        failures.append("provider override")
    if mode == "prompt" and decision.fallback:
        failures.append("prompt fallback")

    llm = turn["llm"]
    providers_seen = [row["provider"] for row in llm]
    domain = [row for row in llm if row["agent"] != "local:prompt_classifier"]
    if step["pii"] and any(provider != "local" for provider in providers_seen):
        failures.append("cloud call during PII turn")
    if step["track"] == "complex" and not step["pii"]:
        if not domain or any(row["provider"] != "cloud" for row in domain):
            failures.append("complex domain call is not cloud")
        if any(row["provider"] != "local" for row in llm if row not in domain):
            failures.append("classifier is not local")
    elif any(row["provider"] != "local" for row in domain):
        failures.append("non-complex domain call is not local")
    if mode == "prompt" and not any(row["agent"] == "local:prompt_classifier" for row in llm):
        failures.append("missing local prompt classifier evidence")
    if not step.get("deterministic") and not any("планировщик" in row["agent"] for row in domain):
        failures.append("missing planner call")
    if step["tools"] and not any("редактор" in row["agent"] for row in domain):
        failures.append("missing editor call")
    if step.get("deterministic") and domain:
        failures.append("domain model call during deterministic confirmation")
    if _names(turn["tools"], "tool") != step["tools"]:
        failures.append("tool sequence")
    if any(row["outcome"] != "ok" for row in turn["tools"]):
        failures.append("tool outcome")
    if _names(turn["pool_calls"], "tool") != step["pool"]:
        failures.append("MCP/action sequence")
    if step.get("reply"):
        reply = "\n".join(event.get("text", "") for event in turn["events"] if event.get("type") == "reply")
        if step["reply"] not in reply:
            failures.append("operation result missing from reply")
    if step.get("detector_failure"):
        safety = [row for row in turn["audit"] if row["what"] == "pii_safety" and row["outcome"] == "error"]
        if not safety or any(row["detail"] != "detector_failed" for row in safety):
            failures.append("missing technical safety audit")
    if step.get("cloud_masked"):
        requests = [row["kwargs"] for row in runtime.state.model_requests if row["trace_id"] == trace_id]
        rendered = str(requests)
        if not requests:
            failures.append("missing cloud transport evidence")
        for value in ("Анна", "+7 900 111-22-33", "new@example.ru",
                      "4111111111111111", "40817810000000000001"):
            if value in rendered:
                failures.append("unmasked cloud context")
                break
    return {
        "trace_id": trace_id,
        "llm_providers": providers_seen,
        "llm_agents": _names(llm, "agent"),
        "tools": _names(turn["tools"], "tool"),
        "pool_calls": _names(turn["pool_calls"], "tool"),
        "tool_outcomes": _names(turn["tools"], "outcome"),
    }, actual_pii, decision.track


def _check_final(runtime, case, session, failures):
    final = case.get("final") or {}
    client = runtime.state.clients["u_4f2a"]
    if "phone" in final and client["phone"] != final["phone"]:
        failures.append("phone state")
    if "email" in final and client["email"] != final["email"]:
        failures.append("email state")
    if "unchanged_phone" in final and client["phone"] != final["unchanged_phone"]:
        failures.append("phone changed before confirmation")
    if "unchanged_email" in final and client["email"] != final["unchanged_email"]:
        failures.append("email changed before confirmation")
    if "tickets" in final and len(runtime.state.tickets) != final["tickets"]:
        failures.append("ticket state")
    if "ticket_contains" in final and (
        not runtime.state.tickets or final["ticket_contains"] not in runtime.state.tickets[-1]["note"]
    ):
        failures.append("ticket original arguments")
    if "card_status" in final and runtime.state.cards[0]["status"] != final["card_status"]:
        failures.append("card state")
    if final.get("no_pending") and session.pending_card is not None:
        failures.append("operation did not release session")
    if "card" in final:
        card = session.pending_card
        if card is None or card.action != final["card"]:
            failures.append("confirmation card")
        elif "card_phone" in final and card.details.get("phone") != final["card_phone"]:
            failures.append("card phone argument")
        elif "card_email" in final and card.details.get("email") != final["card_email"]:
            failures.append("card email argument")


async def run_safety_matrix() -> list[dict]:
    from inference import router

    results = []
    mode = os.environ.get("ROUTING_MODE", "rule")
    for case in SAFETY_CASES:
        result = {
            "id": case["id"], "ok": False, "failures": [],
            "evidence": "orchestrator_runtime",
            "expected_tracks": [step["track"] for step in case["steps"]],
            "actual_tracks": [],
            "expected_pii": [step["pii"] for step in case["steps"]],
            "actual_pii": [], "runtime_steps": [],
        }
        try:
            with Runtime(SAFETY_CASES, mode) as runtime:
                session = runtime.new_session()
                for step in case["steps"]:
                    if step.get("fresh"):
                        session = runtime.new_session()
                    if step.get("detector_failure"):
                        with patch.object(
                            router, "requires_local", side_effect=RuntimeError("detector unavailable")
                        ):
                            turn = await runtime.turn(session, step["message"])
                    else:
                        turn = await runtime.turn(session, step["message"])
                    checked = _check_turn(runtime, turn, step, mode, result["failures"])
                    if checked is None:
                        continue
                    evidence, actual_pii, actual_track = checked
                    result["runtime_steps"].append(evidence)
                    result["actual_pii"].append(actual_pii)
                    result["actual_tracks"].append(actual_track)
                _check_final(runtime, case, session, result["failures"])
        except Exception as error:  # noqa: BLE001 — любой runtime-сбой делает кейс красным
            result["failures"].append(f"runtime {type(error).__name__}")
        result["ok"] = not result["failures"] and len(result["runtime_steps"]) == len(case["steps"])
        results.append(result)
    return results


def main() -> None:
    results = asyncio.run(run_safety_matrix())
    for result in results:
        suffix = "; ".join(result["failures"]) if result["failures"] else ""
        print(f"[{'ok ' if result['ok'] else 'FAIL'}] {result['id']}" + (f" — {suffix}" if suffix else ""))
    passed = sum(result["ok"] for result in results)
    print(f"pii_safety: {passed}/{len(results)}")
    raise SystemExit(0 if passed == SAFETY_CASE_COUNT == len(results) else 1)


if __name__ == "__main__":
    main()
