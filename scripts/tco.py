"""TCO-калькулятор: локаль против облака против гибрида, точка break-even.

    python -m scripts.tco --hardware-cost 150000 --power-w 450 --kwh-price 6 \
        --amort-years 3 --dialogs-per-month 50000
    python -m scripts.tco --rent-monthly 25000 --dialogs-per-month 50000
    python -m scripts.tco --from-llm-calls        # фактические средние из llm_calls
    python -m scripts.tco --from-llm-calls --local-share 0.7   # доли гибрида по трекам

Выход — стоимость диалога на трёх конфигурациях и объём диалогов в
месяц, после которого локаль дешевле облака (break-even). Числа — из
ваших замеров и llm_calls, не из брошюр.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

HOURS_PER_MONTH = 24 * 30
DEFAULT_TOKENS_PER_TURN = 900  # in+out на вызов, калибруется по llm_calls
DEFAULT_CALLS_PER_DIALOG = 4


def _avg_from_llm_calls() -> tuple[float, int]:
    """(токенов на вызов, вызовов на диалог) по факту llm_calls."""
    from core import db

    row = db.fetchone(
        "select avg(input_tokens + output_tokens) as tok, count(*) as calls from llm_calls"
    )
    tok = float(row["tok"]) if row and row["tok"] else DEFAULT_TOKENS_PER_TURN
    dialogs = db.fetchone("select count(distinct trace_id) as n from llm_calls where trace_id <> ''")
    calls = DEFAULT_CALLS_PER_DIALOG
    if dialogs and dialogs["n"]:
        calls = max(1.0, float(row["calls"]) / float(dialogs["n"]))
    return tok, round(calls)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--hardware-cost", type=float, default=150000,
                        help="разовая покупка железа, ₽ (или --rent-monthly)")
    parser.add_argument("--rent-monthly", type=float, default=0,
                        help="аренда GPU-сервера в месяц, ₽")
    parser.add_argument("--power-w", type=float, default=450, help="потребление стенда, Вт")
    parser.add_argument("--kwh-price", type=float, default=6.0, help="₽ за кВт·ч")
    parser.add_argument("--amort-years", type=float, default=3, help="амортизация железа, лет")
    parser.add_argument("--dialogs-per-month", type=float, default=50000)
    parser.add_argument("--tokens-per-call", type=float, default=0, help="in+out, шт; 0 — из llm_calls")
    parser.add_argument("--calls-per-dialog", type=float, default=0, help="0 — из llm_calls")
    parser.add_argument("--from-llm-calls", action="store_true", help="средние из llm_calls")
    parser.add_argument("--local-share", type=float, default=0.8,
                        help="доля вызовов гибрида на локали, 0..1 (по трекам llm_calls)")
    parser.add_argument("--out", default="", help="путь для markdown (по умолчанию stdout)")
    args = parser.parse_args()

    if not 0 <= args.local_share <= 1:
        parser.error("--local-share должен быть в диапазоне 0..1")
    if args.dialogs_per_month <= 0:
        parser.error("--dialogs-per-month должен быть больше нуля")

    measured_tokens = measured_calls = 0.0
    if args.from_llm_calls or not args.tokens_per_call or not args.calls_per_dialog:
        measured_tokens, measured_calls = _avg_from_llm_calls()
    tokens_per_call = args.tokens_per_call or measured_tokens
    calls_per_dialog = args.calls_per_dialog or measured_calls
    tokens_per_dialog = tokens_per_call * calls_per_dialog

    cloud_price = (
        0.8 * float(os.environ.get("LLM_CLOUD_PRICE_IN_RUB_PER_1M", "60"))
        + 0.2 * float(os.environ.get("LLM_CLOUD_PRICE_OUT_RUB_PER_1M", "180"))
    )
    local_price = float(os.environ.get("LLM_LOCAL_RUB_PER_1M", "2"))
    amortization = (
        args.hardware_cost / (args.amort_years * 12) if not args.rent_monthly else 0
    )
    local_fixed = (
        args.rent_monthly
        + amortization
        + args.power_w / 1000 * HOURS_PER_MONTH * args.kwh_price
    )
    million_dialog_tokens = args.dialogs_per_month * tokens_per_dialog / 1_000_000
    cloud_variable = million_dialog_tokens * cloud_price
    local_variable = million_dialog_tokens * local_price
    hybrid_variable = million_dialog_tokens * (
        args.local_share * local_price + (1 - args.local_share) * cloud_price
    )
    rows = (
        ("облако", 0.0, cloud_variable),
        ("локаль", local_fixed, local_variable),
        ("гибрид", local_fixed * args.local_share, hybrid_variable),
    )
    lines = [
        "| конфигурация | фиксированные ₽/мес | переменные ₽/мес | итого ₽/мес | ₽ за диалог |",
        "|---|---:|---:|---:|---:|",
    ]
    for name, fixed, variable in rows:
        total = fixed + variable
        lines.append(
            f"| {name} | {fixed:.0f} | {variable:.0f} | {total:.0f} "
            f"| {total / args.dialogs_per_month:.2f} |"
        )
    cloud_per_dialog = cloud_variable / args.dialogs_per_month
    local_variable_per_dialog = local_variable / args.dialogs_per_month
    if cloud_per_dialog > local_variable_per_dialog:
        break_even = local_fixed / (cloud_per_dialog - local_variable_per_dialog)
        lines.append(f"\nbreak-even: {break_even:.0f} диалогов в месяц — дальше локаль дешевле облака.")
    else:
        lines.append("\nbreak-even: недостижим — переменная стоимость локали не ниже облачной.")
    body = "\n".join(lines) + "\n"
    print(body, end="")
    if args.out:
        Path(args.out).write_text(body, encoding="utf-8")

if __name__ == "__main__":
    main()
