"""Deterministic financial calculations (Decimal-only) for NaySay."""
from __future__ import annotations
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

Q2 = Decimal("0.01")


def to_decimal(value: Any, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise ValueError("Boolean is not a valid monetary amount")
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid decimal amount: {value!r}") from exc


def quantize_inr(value: Decimal) -> Decimal:
    return value.quantize(Q2, rounding=ROUND_HALF_UP)


def compute_cash_timeline(context_payload: dict[str, Any], immediate_payment: Decimal) -> dict[str, Any]:
    """Compute minimum projected cash over horizon, excluding unrealized receivables."""
    fin = context_payload.get("financial_context") or {}
    available_cash = to_decimal(fin.get("available_cash"), "1800000")
    reserve_threshold = to_decimal(fin.get("minimum_cash_reserve"), "500000")

    commitments = fin.get("commitments") or []
    ordered = sorted(commitments, key=lambda item: int(item.get("due_in_days", 0)))

    balance = available_cash - immediate_payment
    minimum_cash = balance
    total_commitments = Decimal("0")

    for item in ordered:
        amt = to_decimal(item.get("amount"))
        if amt < 0:
            raise ValueError("Commitment amount cannot be negative")
        total_commitments += amt
        balance -= amt
        if balance < minimum_cash:
            minimum_cash = balance

    receivables = fin.get("expected_receivables") or {}
    receivable_amount = to_decimal(receivables.get("amount"))
    receivable_status = str(receivables.get("status", "UNREALIZED")).upper()

    shortfall = max(Decimal("0"), reserve_threshold - minimum_cash)
    headroom = minimum_cash - reserve_threshold
    max_immediate = max(Decimal("0"), available_cash - total_commitments - reserve_threshold)

    return {
        "available_cash": str(quantize_inr(available_cash)),
        "immediate_payment": str(quantize_inr(immediate_payment)),
        "total_commitments": str(quantize_inr(total_commitments)),
        "reserve_threshold": str(quantize_inr(reserve_threshold)),
        "projected_minimum_cash": str(quantize_inr(minimum_cash)),
        "reserve_shortfall": str(quantize_inr(shortfall)),
        "reserve_headroom": str(quantize_inr(headroom)),
        "max_immediate_payment": str(quantize_inr(max_immediate)),
        "unrealized_receivables": str(quantize_inr(receivable_amount)) if receivable_status != "REALIZED" else "0.00",
        "reserve_compliant": shortfall == Decimal("0"),
    }


def build_standard_scenarios(context_payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Build Full, Partial, and Defer scenarios with Expected vs Delayed Receipt outcomes."""
    invoice = context_payload.get("invoice") or {}
    outstanding = to_decimal(invoice.get("outstanding_amount"), "500000")
    baseline = compute_cash_timeline(context_payload, Decimal("0"))
    max_immediate = min(outstanding, to_decimal(baseline["max_immediate_payment"]))
    partial_amt = max_immediate if max_immediate > 0 else min(outstanding, Decimal("100000"))

    candidates: list[tuple[str, str, Decimal, bool]] = [
        ("FULL", "Pay Full Amount", outstanding, False),
        ("PARTIAL", f"Pay Partial ₹{int(partial_amt // 100000)}L" if partial_amt >= 100000 else "Pay Partial", partial_amt, True),
        ("DEFER", "Defer Payment", Decimal("0"), False),
    ]

    out: list[dict[str, Any]] = []
    for key, name, pay_now, recommended in candidates:
        calc = compute_cash_timeline(context_payload, pay_now)
        deferred = max(Decimal("0"), outstanding - pay_now)
        # Conservative delayed receipt penalty (simulates utilities/outflows before delayed receivable lands)
        delayed_min = to_decimal(calc["projected_minimum_cash"]) - Decimal("83500")
        reserve_thresh = to_decimal(calc["reserve_threshold"])
        delayed_shortfall = max(Decimal("0"), reserve_thresh - delayed_min)

        if calc["reserve_compliant"] and deferred == 0:
            status = "Pass"
        elif calc["reserve_compliant"]:
            status = "Caution" if to_decimal(calc["reserve_headroom"]) == 0 else "Pass"
        else:
            status = "Fail"

        out.append(
            {
                "scenario_key": key,
                "scenario_name": name,
                "is_recommended": recommended,
                "pay_now": quantize_inr(pay_now),
                "deferred_amount": quantize_inr(deferred),
                "expected_outcomes": {
                    "min_balance": calc["projected_minimum_cash"],
                    "shortfall": calc["reserve_shortfall"],
                    "headroom": calc["reserve_headroom"],
                    "reserve": "Pass" if calc["reserve_compliant"] else "Fail",
                },
                "delayed_outcomes": {
                    "min_balance": str(quantize_inr(delayed_min)),
                    "shortfall": str(quantize_inr(delayed_shortfall)),
                    "reserve": "Pass" if delayed_shortfall == 0 else ("Caution" if delayed_shortfall <= Decimal("150000") else "Fail"),
                },
                "risk_notes": [
                    "Expected receivables excluded from guaranteed baseline cash."
                    if to_decimal(calc["unrealized_receivables"]) > 0
                    else "Liquidity evaluated over 30-day commitment window."
                ],
                "policy_status": status,
            }
        )
    return out
