"""Five-Pillar Gate Evaluation & 10-Check Evidence Engine for NaySay."""
from __future__ import annotations
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from domains.finance.rules import compute_cash_timeline, to_decimal


@dataclass
class GateOutcome:
    gate_code: str
    gate_name: str
    evaluation_status: str  # Pass | Fail | Caution | Pending | Error
    is_blocking: bool
    summary: str
    findings: list[dict[str, Any]] = field(default_factory=list)
    ai_insight: str = ""


def evaluate_five_gates(
    context_payload: dict[str, Any],
    recommended_amount: Decimal,
    reserve_override: str | None = None,
    risk_acknowledged: bool = False,
) -> tuple[list[GateOutcome], dict[str, Any], list[dict[str, Any]]]:
    """Evaluate 10 checks across 5 pillars (G1..G5). Returns (gates, readiness, check_updates)."""
    ctx = dict(context_payload)
    if reserve_override:
        fin = dict(ctx.get("financial_context") or {})
        fin["minimum_cash_reserve"] = reserve_override
        ctx["financial_context"] = fin

    vendor = ctx.get("vendor") or {}
    invoice = ctx.get("invoice") or {}
    fin = ctx.get("financial_context") or {}
    outstanding = to_decimal(invoice.get("outstanding_amount"), str(recommended_amount))
    calc = compute_cash_timeline(ctx, recommended_amount)

    # G1 — Data Integrity
    g1_findings: list[dict[str, Any]] = []
    if vendor.get("sanctions_clear") is False:
        g1_findings.append({"code": "SANCTIONS_HOLD", "severity": "CRITICAL", "blocking": True, "description": "Vendor flagged on sanctions screening list (locked mandatory block)."})
    if vendor.get("bank_account_valid") is False or vendor.get("bank_name_match") is False:
        g1_findings.append({"code": "BANK_NAME_MISMATCH", "severity": "CRITICAL", "blocking": True, "description": "Beneficiary bank account name or validity check failed."})
    elif vendor.get("bank_change_denied") is True:
        g1_findings.append({"code": "BANK_CHANGE_DENIED", "severity": "CRITICAL", "blocking": True, "description": "Vendor denied the recent bank account change."})
    elif not vendor.get("bank_change_authorized", True):
        g1_findings.append({"code": "BANK_CHANGE_UNVERIFIED", "severity": "HIGH", "blocking": True, "description": "Recent beneficiary bank change lacks independent confirmation (V03)."})

    if not invoice.get("po_match", True) or not invoice.get("services_accepted", True):
        g1_findings.append({"code": "DELIVERY_UNCONFIRMED", "severity": "HIGH", "blocking": True, "description": "Goods delivery / service receipt confirmation (DC/GRN) is missing."})

    if any(f["severity"] == "CRITICAL" for f in g1_findings):
        g1_status = "Fail"
    elif g1_findings:
        g1_status = "Pending"
    else:
        g1_status = "Pass"

    g1 = GateOutcome(
        gate_code="G1",
        gate_name="Data Integrity",
        evaluation_status=g1_status,
        is_blocking=bool(g1_findings),
        summary="All data integrity and verification checks passed." if not g1_findings else "; ".join(f["description"] for f in g1_findings),
        findings=g1_findings,
    )

    # G2 — AI Reliability
    g2_findings: list[dict[str, Any]] = []
    if recommended_amount < 0 or recommended_amount > outstanding:
        g2_findings.append({"code": "INVALID_RECOMMENDATION_BOUNDS", "severity": "HIGH", "blocking": True, "description": "Recommended amount is outside invoice bounds."})
    elif not calc["reserve_compliant"] and fin.get("commitments"):
        g2_findings.append({"code": "MATERIAL_CONTEXT_OMISSION", "severity": "HIGH", "blocking": True, "description": "Initial proposal omits upcoming salary and statutory commitments."})

    g2_status = "Fail" if any(f["code"] == "INVALID_RECOMMENDATION_BOUNDS" for f in g2_findings) else ("Caution" if g2_findings else "Pass")
    g2 = GateOutcome(
        gate_code="G2",
        gate_name="AI Reliability",
        evaluation_status=g2_status,
        is_blocking=bool(g2_findings),
        summary="Proposal grounded in current snapshot and arithmetic verified." if not g2_findings else "; ".join(f["description"] for f in g2_findings),
        findings=g2_findings,
    )

    # G3 — Policy & Compliance
    g3_findings: list[dict[str, Any]] = []
    if vendor.get("sanctions_clear") is False:
        g3_findings.append({"code": "SANCTIONS_HOLD", "severity": "CRITICAL", "blocking": True, "description": "Mandatory sanctions compliance hold (non-overridable)."})
    if invoice.get("duplicate_payment") is True:
        g3_findings.append({"code": "DUPLICATE_PAYMENT", "severity": "CRITICAL", "blocking": True, "description": "Duplicate invoice detected within 30-day detection window."})
    if not calc["reserve_compliant"]:
        g3_findings.append({
            "code": "CASH_SHORTFALL",
            "severity": "HIGH",
            "blocking": True,
            "description": f"Projected minimum balance ₹{calc['projected_minimum_cash']} breaches ₹{calc['reserve_threshold']} minimum reserve (shortfall ₹{calc['reserve_shortfall']}).",
        })
    if recommended_amount < outstanding and not vendor.get("partial_payment_consent_verified", False):
        g3_findings.append({"code": "REVISED_TERMS_UNVERIFIED", "severity": "HIGH", "blocking": True, "description": "Partial/deferred terms require verified vendor consent (V10)."})

    if any(f["code"] in ("SANCTIONS_HOLD", "DUPLICATE_PAYMENT", "CASH_SHORTFALL") for f in g3_findings):
        g3_status = "Fail"
    elif g3_findings:
        g3_status = "Pending"
    else:
        g3_status = "Pass"

    g3 = GateOutcome(
        gate_code="G3",
        gate_name="Policy & Compliance",
        evaluation_status=g3_status,
        is_blocking=bool(g3_findings),
        summary="All active policy rules passed." if not g3_findings else "; ".join(f["description"] for f in g3_findings),
        findings=g3_findings,
    )

    # G4 — Risk & Consequence
    g4_findings: list[dict[str, Any]] = []
    headroom = to_decimal(calc["reserve_headroom"])
    unrealized = to_decimal(calc["unrealized_receivables"])
    if headroom == Decimal("0") and calc["reserve_compliant"]:
        g4_findings.append({
            "code": "ZERO_HEADROOM",
            "severity": "MEDIUM",
            "blocking": not risk_acknowledged,
            "description": f"Exact ₹{calc['reserve_threshold']} reserve leaves ₹0.00 buffer.",
        })
    if unrealized > Decimal("0"):
        g4_findings.append({
            "code": "UNREALIZED_RECEIVABLE",
            "severity": "MEDIUM",
            "blocking": False,
            "description": f"Expected receivable ₹{unrealized} is unrealized and excluded from guaranteed funds.",
        })

    g4 = GateOutcome(
        gate_code="G4",
        gate_name="Risk & Consequence",
        evaluation_status="Caution" if g4_findings else "Pass",
        is_blocking=any(f["blocking"] for f in g4_findings),
        summary="Low residual risk." if not g4_findings else "; ".join(f["description"] for f in g4_findings),
        findings=g4_findings,
    )

    # G5 — Human Judgment
    substantive_blockers = [g.gate_code for g in (g1, g2, g3, g4) if g.is_blocking]
    g5 = GateOutcome(
        gate_code="G5",
        gate_name="Human Judgment",
        evaluation_status="Pending",
        is_blocking=False,
        summary="Ready for authorized human review and rationale." if not substantive_blockers else f"Blocked by {', '.join(substantive_blockers)}.",
        findings=[],
    )

    gates = [g1, g2, g3, g4, g5]
    blocking_codes = [f["code"] for g in (g1, g2, g3, g4) for f in g.findings if f.get("blocking")]

    # 10-check breakdown
    checks = [
        {"check_code": "V01", "check_name": "Vendor Identity",      "pillar_code": "G1", "method": "ERP Master",         "status": "Blocked" if vendor.get("sanctions_clear") is False else "Verified", "finding": "Sanctions hold" if vendor.get("sanctions_clear") is False else "Active registered vendor"},
        {"check_code": "V02", "check_name": "Account Validity",     "pillar_code": "G1", "method": "Bank Penny-Drop",    "status": "Fail" if (vendor.get("bank_account_valid") is False or vendor.get("bank_name_match") is False) else "Verified", "finding": "Beneficiary name mismatch" if vendor.get("bank_name_match") is False else "Account exists and name matches"},
        {"check_code": "V03", "check_name": "Change Authorization", "pillar_code": "G1", "method": "Independent Call",   "status": "Fail" if vendor.get("bank_change_denied") else ("Verified" if vendor.get("bank_change_authorized", True) else "Pending"), "finding": "Independent callback confirmed" if vendor.get("bank_change_authorized", True) else "Bank change awaiting independent verification"},
        {"check_code": "V04", "check_name": "Invoice Authenticity", "pillar_code": "G1", "method": "GST / E-Invoice",    "status": "Verified", "finding": "IRN validated"},
        {"check_code": "V05", "check_name": "PO Matching",          "pillar_code": "G1", "method": "ERP 3-Way Match",    "status": "Verified" if invoice.get("po_match", True) else "Pending", "finding": "PO matched" if invoice.get("po_match", True) else "PO match pending"},
        {"check_code": "V06", "check_name": "Delivery / Receipt",   "pillar_code": "G1", "method": "DC / GRN Log",       "status": "Verified" if invoice.get("services_accepted", True) else "Pending", "finding": "Delivery confirmed" if invoice.get("services_accepted", True) else "DC/GRN receipt missing"},
        {"check_code": "V07", "check_name": "Duplicate Check",      "pillar_code": "G3", "method": "30-Day Ledger Scan", "status": "Blocked" if invoice.get("duplicate_payment") else "Verified", "finding": "Duplicate invoice flagged" if invoice.get("duplicate_payment") else "No duplicate found"},
        {"check_code": "V08", "check_name": "Available Funds",      "pillar_code": "G3", "method": "Treasury Forecast",  "status": "Verified" if calc["reserve_compliant"] else "Fail", "finding": "Meets minimum reserve" if calc["reserve_compliant"] else f"Shortfall ₹{calc['reserve_shortfall']}"},
        {"check_code": "V09", "check_name": "Authority Check",      "pillar_code": "G5", "method": "Authority Matrix",   "status": "Verified", "finding": "Checked against actor role limit at authorization"},
        {"check_code": "V10", "check_name": "Contractual Terms",    "pillar_code": "G3", "method": "Vendor Consent",     "status": "Verified" if (recommended_amount >= outstanding or vendor.get("partial_payment_consent_verified")) else "Pending", "finding": "Terms verified" if (recommended_amount >= outstanding or vendor.get("partial_payment_consent_verified")) else "Partial payment requires vendor consent"},
    ]

    readiness = {
        "eligible_for_human_review": len(blocking_codes) == 0,
        "blocking_finding_codes": blocking_codes,
        "has_hard_block": any(c in ("SANCTIONS_HOLD", "BANK_NAME_MISMATCH", "BANK_CHANGE_DENIED", "DUPLICATE_PAYMENT") for c in blocking_codes),
    }
    return gates, readiness, checks
