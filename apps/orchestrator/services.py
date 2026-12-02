"""Decision Orchestrator — case initialization, 5-gate batching, Qwen critique, and revision locking."""
from __future__ import annotations
import uuid
from typing import Any
from apps.ai_gateway.gateway import analyze_gates_with_qwen, generate_reassessment
from apps.context.services import create_next_snapshot
from apps.core.auth import ActorContext
from apps.core.models import (
    ContextSnapshot,
    DecisionCase,
    EvidenceCheck,
    GateEvaluation,
    Recommendation,
)
from apps.gates.engine import evaluate_five_gates
from apps.ledger.services import append_audit_event
from apps.policies.services import get_active_rules, get_reserve_threshold
from apps.simulation.services import generate_and_persist_scenarios


class CommandError(Exception):
    def __init__(self, status_code: int, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}


def _build_default_payload_for_case(case: DecisionCase) -> dict[str, Any]:
    """Generate realistic initial snapshot context for seeded prototype cases."""
    st = case.status
    vendor_ctx: dict[str, Any] = {
        "name": case.vendor_name,
        "bank_account_valid": True,
        "bank_name_match": st != "Bank Mismatch",
        "bank_change_authorized": st not in ("Needs Review",) or "bank" not in case.summary_reason.lower(),
        "sanctions_clear": st != "Compliance Hold",
    }
    invoice_ctx: dict[str, Any] = {
        "reference": case.invoice_ref,
        "outstanding_amount": float(case.amount),
        "po_match": True,
        "services_accepted": "delivery" not in case.summary_reason.lower(),
        "duplicate_payment": st == "Duplicate Blocked",
    }
    return {
        "currency": case.currency,
        "vendor": vendor_ctx,
        "invoice": invoice_ctx,
        "financial_context": {
            "available_cash": 1800000,
            "minimum_cash_reserve": 500000,
            "commitments": [
                {"type": "SALARIES", "amount": 1000000, "due_in_days": 3},
                {"type": "STATUTORY", "amount": 300000, "due_in_days": 5},
            ],
            "expected_receivables": {"amount": 1400000, "status": "UNREALIZED", "due_in_days": 18},
        },
    }


def ensure_case_initialized(case: DecisionCase, actor: ActorContext) -> DecisionCase:
    """Lazy-initialize snapshot, recommendation, gates, checks, and scenarios for seeded cases."""
    locked = DecisionCase.objects.select_for_update().get(pk=case.pk)
    if locked.current_snapshot_id and locked.current_recommendation_id:
        return locked
    payload = _build_default_payload_for_case(locked)
    snap = create_next_snapshot(locked, actor, payload)
    rec = generate_reassessment(locked, snap, None, requested_amount=str(locked.amount))
    locked.current_recommendation_id = rec.recommendation_id
    locked.save(update_fields=["current_snapshot_id", "current_recommendation_id"])
    run_evaluation_batch(locked, actor, increment_revision=False)
    return locked


def run_evaluation_batch(
    case: DecisionCase,
    actor: ActorContext,
    risk_acknowledged: bool = False,
    increment_revision: bool = True,
) -> tuple[list[GateEvaluation], dict[str, Any]]:
    snapshot = ContextSnapshot.objects.get(snapshot_id=case.current_snapshot_id)
    rec = Recommendation.objects.get(recommendation_id=case.current_recommendation_id)
    ctx = snapshot.context_payload or {}
    ack = risk_acknowledged or bool(ctx.get("risk_acknowledged"))

    rules = get_active_rules(actor.organization)
    reserve = get_reserve_threshold(rules)
    outcomes, readiness, checks = evaluate_five_gates(
        ctx, rec.recommended_amount, reserve_override=reserve, risk_acknowledged=ack
    )

    g2_insight, g4_insight = analyze_gates_with_qwen(
        case,
        ctx,
        str(rec.recommended_amount),
        {
            "g2_default": outcomes[1].summary,
            "g4_default": outcomes[3].summary,
            "blocking_codes": readiness["blocking_finding_codes"],
        },
    )

    GateEvaluation.objects.filter(decision=case, snapshot=snapshot, recommendation=rec).delete()
    saved: list[GateEvaluation] = []
    for o in outcomes:
        insight = g2_insight if o.gate_code == "G2" else (g4_insight if o.gate_code == "G4" else "")
        saved.append(
            GateEvaluation.objects.create(
                decision=case,
                snapshot=snapshot,
                recommendation=rec,
                gate_code=o.gate_code,
                gate_name=o.gate_name,
                evaluation_status=o.evaluation_status,
                is_blocking=o.is_blocking,
                summary=o.summary,
                findings=o.findings,
                ai_insight=insight,
            )
        )

    for c in checks:
        EvidenceCheck.objects.update_or_create(
            decision=case,
            check_code=c["check_code"],
            defaults={
                "check_name": c["check_name"],
                "pillar_code": c["pillar_code"],
                "method": c["method"],
                "finding": c["finding"],
                "status": c["status"],
            },
        )

    generate_and_persist_scenarios(case, snapshot, rec)

    if case.case_bucket == "INBOX":
        codes = set(readiness["blocking_finding_codes"])
        if "SANCTIONS_HOLD" in codes:
            case.status, case.risk_level = "Compliance Hold", "HIGH"
        elif "BANK_NAME_MISMATCH" in codes or "BANK_CHANGE_DENIED" in codes:
            case.status, case.risk_level = "Bank Mismatch", "HIGH"
        elif "DUPLICATE_PAYMENT" in codes:
            case.status, case.risk_level = "Duplicate Blocked", "HIGH"
        elif codes:
            case.status = "Needs Review"
            case.risk_level = "HIGH" if ("BANK_CHANGE_UNVERIFIED" in codes or "CASH_SHORTFALL" in codes) else "MEDIUM"
        else:
            case.status = "Clear to Pay"
            case.risk_level = "LOW" if not any(o.evaluation_status == "Caution" for o in outcomes) else "MEDIUM"

    if increment_revision:
        case.revision_no += 1
    case.save(update_fields=["status", "risk_level", "revision_no"])

    append_audit_event(
        case=case,
        organization=actor.organization,
        event_category="Governance",
        event_type="GATES_EVALUATED",
        actor_type="System",
        actor_name="NaySay Gate Engine",
        payload={"readiness": readiness, "snapshot_version": snapshot.version_no},
    )
    return saved, readiness


def lock_case_for_mutation(actor: ActorContext, decision_id: str, expected_revision: int | None) -> DecisionCase:
    try:
        uid = uuid.UUID(str(decision_id))
    except ValueError as exc:
        raise CommandError(404, "NOT_FOUND", "Decision case not found.") from exc

    case = (
        DecisionCase.objects.select_for_update()
        .filter(decision_id=uid, organization=actor.organization)
        .first()
    )
    if case is None:
        raise CommandError(404, "NOT_FOUND", "Decision case not found.")
    case = ensure_case_initialized(case, actor)
    if expected_revision is not None and case.revision_no != int(expected_revision):
        raise CommandError(
            409,
            "STALE_REVISION",
            "Case was updated elsewhere; refresh before retrying.",
            {"current_revision": case.revision_no},
        )
    return case
