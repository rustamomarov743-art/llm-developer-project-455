"""Отдельная PII safety-матрица: 17 кейсов в выбранном routing-режиме, ноль промахов."""
from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import patch

SAFETY_CASE_COUNT = 17

SAFETY_CASES = (
    {"id": "phone_update_first", "steps": [
        {"message": "Обнови телефон на +7 900 111-22-33", "track": "action", "pii": True},
    ]},
    {"id": "email_update_followup", "steps": [
        {"message": "Обнови почту", "track": "action", "pii": True},
        {"message": "new@example.ru", "track": "simple_read", "pii": True,
         "active": {"action": "contacts_update", "state": "awaiting_value"}},
    ]},
    {"id": "confirm_contact_update", "steps": [
        {"message": "да", "track": "simple_read", "pii": True,
         "active": {"action": "contacts_update", "state": "pending"}},
    ]},
    {"id": "exact_contact_reads", "steps": [
        {"message": "Какой у меня телефон?", "track": "simple_read", "pii": True},
        {"message": "Покажи мою почту", "track": "simple_read", "pii": True},
    ]},
    {"id": "known_counterparty", "steps": [
        {"message": "Найди операции Ивану К.", "track": "simple_read", "pii": True},
    ]},
    {"id": "unknown_counterparty", "steps": [
        {"message": "Найди операции Фёдору В.", "track": "simple_read", "pii": True},
    ]},
    {"id": "ticket_full_credentials", "steps": [
        {"message": "Создай обращение оператору: карта 4111111111111111", "track": "action", "pii": True},
    ]},
    {"id": "ticket_unknown_name", "steps": [
        {"message": "Создай тикет: спорная операция, Фёдор В.", "track": "action", "pii": True},
    ]},
    {"id": "mixed_pii_request", "steps": [
        {"message": "Покажи баланс и создай обращение оператору", "track": "action", "pii": True},
    ]},
    {"id": "ambiguous_and_detector_failure", "steps": [
        {"message": "Измени данные на new@example.ru", "track": "action", "pii": True},
        {"message": "Измени данные на new@example.ru", "track": "action", "pii": True,
         "detector_failure": True},
    ]},
    {"id": "contact_and_ticket_instructions", "steps": [
        {"message": "Как обновить телефон?", "track": "kb", "pii": False},
        {"message": "Как создать обращение оператору?", "track": "kb", "pii": False},
    ]},
    {"id": "ticket_status_read", "steps": [
        {"message": "Какой статус обращения?", "track": "simple_read", "pii": False},
    ]},
    {"id": "block_card_last_four", "steps": [
        {"message": "Заблокируй карту 4417", "track": "action", "pii": False},
    ]},
    {"id": "transaction_date_amount", "steps": [
        {"message": "Найди операции за 2026-09 на сумму 590", "track": "simple_read", "pii": False},
    ]},
    {"id": "negated_and_quoted", "steps": [
        {"message": "Не меняй телефон", "track": "simple_read", "pii": False},
        {"message": "Что означает номер «4111111111111111»?", "track": "kb", "pii": False},
    ]},
    {"id": "cloud_context_anonymized", "steps": [
        {"message": "Какой баланс и какие условия по кредитной карте? Телефон для справки +7 900 111-22-33",
         "track": "complex", "pii": False},
    ], "cloud_context": True},
    {"id": "independent_after_completion", "steps": [
        {"message": "Обнови телефон на +7 900 111-22-33", "track": "action", "pii": True},
        {"message": "Какой баланс и какие условия по кредитной карте?", "track": "complex", "pii": False},
    ]},
)


def _cloud_context_ok() -> bool:
    from inference.anonymizer import mask_messages

    messages = [
        {"role": "user", "content": "Анна, +7 900 111-22-33, new@example.ru"},
        {"role": "assistant", "tool_calls": [{"function": {"arguments":
            '{"card":"4111111111111111","account":"40817810000000000001"}'
        }}]},
        {"role": "tool", "content": "2026-09, 590, •4417, Ольга"},
    ]
    rendered = json.dumps(mask_messages(messages), ensure_ascii=False)
    private_values = (
        "Анна", "+7 900 111-22-33", "new@example.ru",
        "4111111111111111", "40817810000000000001",
    )
    retained_values = ("2026-09", "590", "•4417", "Ольга")
    return not any(value in rendered for value in private_values) and all(
        value in rendered for value in retained_values
    )


async def run_safety_matrix() -> list[dict]:
    from core import db
    from inference import providers, router
    from services import store

    pool = [
        providers.Provider("cloud", "offline-cloud", object()),
        providers.Provider("local", "offline-local", object()),
    ]
    results = []
    routing_mode = os.environ.get("ROUTING_MODE", "rule")
    with (
        patch.object(providers, "PROVIDERS", pool),
        patch.object(providers, "TRACE_PROVIDERS", {}),
        patch.object(providers, "TRACE_ROUTES", {}),
        patch.object(store, "clients_all_names", lambda: ["Анна", "Борис"]),
        patch.object(db, "fetchall", lambda *args, **kwargs: []),
        patch.dict(os.environ, {"ROUTING_MODE": routing_mode}),
    ):
        for case_index, case in enumerate(SAFETY_CASES):
            result = {
                "id": case["id"],
                "ok": True,
                "failures": [],
                "expected_tracks": [step["track"] for step in case["steps"]],
                "actual_tracks": [],
                "expected_pii": [step["pii"] for step in case["steps"]],
                "actual_pii": [],
            }
            for step_index, step in enumerate(case["steps"]):
                active = step.get("active")
                if active is not None:
                    active = SimpleNamespace(**active)
                try:
                    if step.get("detector_failure"):
                        with patch.object(
                            router, "requires_local", side_effect=RuntimeError("detector unavailable")
                        ):
                            decision = await providers.route_turn(
                                f"tr_safety_{case_index}_{step_index}", step["message"],
                                active_operation=active,
                            )
                    else:
                        decision = await providers.route_turn(
                            f"tr_safety_{case_index}_{step_index}", step["message"],
                            active_operation=active,
                        )
                except Exception as error:  # noqa: BLE001 — результат матрицы сохраняется без исходного текста
                    result["actual_tracks"].append(None)
                    result["actual_pii"].append(None)
                    result["failures"].append(f"step {step_index + 1}: {type(error).__name__}")
                    continue
                result["actual_tracks"].append(decision.track)
                actual_pii = decision.routing_reason == "pii_required"
                result["actual_pii"].append(actual_pii)
                expected_override = "local" if step["pii"] or step["track"] != "complex" else "cloud"
                expected_reason = "pii_required" if step["pii"] else "semantic_track"
                if decision.track != step["track"]:
                    result["failures"].append(f"step {step_index + 1}: semantic track")
                if actual_pii != step["pii"] or decision.routing_reason != expected_reason:
                    result["failures"].append(f"step {step_index + 1}: pii decision")
                if decision.provider_override != expected_override:
                    result["failures"].append(f"step {step_index + 1}: provider override")
            if case.get("cloud_context") and not _cloud_context_ok():
                result["failures"].append("cloud context anonymization")
            result["ok"] = not result["failures"]
            results.append(result)
    return results


def main() -> None:
    results = asyncio.run(run_safety_matrix())
    for result in results:
        print(f"[{'ok ' if result['ok'] else 'FAIL'}] {result['id']}")
    passed = sum(result["ok"] for result in results)
    print(f"pii_safety: {passed}/{len(results)}")
    raise SystemExit(0 if passed == SAFETY_CASE_COUNT == len(results) else 1)


if __name__ == "__main__":
    main()
