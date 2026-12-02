"""Independent Authorization & Escalation Service."""
from __future__ import annotations
from datetime import timedelta
from decimal import Decimal
from typing import Any
from django.utils import timezone
from apps.ai_gateway.gateway import generate_reassessment
from apps.core.auth import ActorContext
from apps.core.models import (
    AppUser,
    ContextSnapshot,
    DecisionCase,
    FollowUp,
    GateEvaluation,
    HumanDecision,
    Recommendation,
)
from apps.gates.engine import evaluate_five_gates
from apps.ledger.services import append_audit_event
from apps.policies.services import get_active_rules, get_reserve_threshold
from domains.finance.rules import to_decimal


class AuthorizationDeniedError(Exception):
    def __init__(self, status_code: int, code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}


def execute_human_action(
    case: DecisionCase,
    actor: ActorContext,
    action: str,
    rationale: str,
    idempotency_key: str,
    acknowledged_risks: list[str] | None = None,
    modified_amount: str | None = None,
) -> tuple[HumanDecision | None, int]:
    clean_rationale = (rationale or "").strip()
    if not clean_rationale:
        raise AuthorizationDeniedError(422, "VALIDATION_ERROR", "Decision rationale is required.")

    perms = actor.role.permissions or {}
    if not perms.get("decide", False):
        raise AuthorizationDeniedError(403, "ACTION_FORBIDDEN", f"Role {actor.role.role_name} is read-only.")

    norm_map = {
        "ACCEPT": "Clear to Pay",
        "CLEAR TO PAY": "Clear to Pay",
        "CLEAR": "Clear to Pay",
        "MODIFY": "Modify",
        "REJECT": "Reject",
        "DEFER": "Defer",
        "ESCALATE": "Escalate",
    }
    canonical_action = norm_map.get(action.strip().upper())
    if not canonical_action:
        raise AuthorizationDeniedError(422, "VALIDATION_ERROR", f"Unsupported action: {action}")

    snapshot = ContextSnapshot.objects.get(snapshot_id=case.current_snapshot_id)
    rec = Recommendation.objects.get(recommendation_id=case.current_recommendation_id)
    ctx = snapshot.context_payload or {}
    now = timezone.now()

    if canonical_action == "Modify":
        if modified_amount is None:
            raise AuthorizationDeniedError(422, "VALIDATION_ERROR", "modified_amount is required for Modify.")
        amt = to_decimal(modified_amount)
        if amt < 0 or amt > case.amount:
            raise AuthorizationDeniedError(422, "INVALID_ACTION_PAYLOAD", "Modified amount is outside invoice bounds.")
        new_rec = generate_reassessment(case, snapshot, rec, requested_amount=str(amt))
        case.current_recommendation_id = new_rec.recommendation_id
        case.revision_no += 1
        case.save(update_fields=["current_recommendation_id", "revision_no"])
        append_audit_event(
            case=case,
            organization=actor.organization,
            event_category="Human",
            event_type="AMOUNT_MODIFIED",
            actor_type="Human",
            actor_name=actor.user.display_name,
            payload={"modified_amount": str(amt), "rationale": clean_rationale},
        )
        return None, 202

    if canonical_action == "Clear to Pay":
        rules = get_active_rules(actor.organization)
        reserve = get_reserve_threshold(rules)
        risk_ack = bool(ctx.get("risk_acknowledged")) or ("ZERO_HEADROOM" in (acknowledged_risks or []))
        _, readiness, _ = evaluate_five_gates(ctx, rec.recommended_amount, reserve_override=reserve, risk_acknowledged=risk_ack)
        if not readiness["eligible_for_human_review"]:
            append_audit_event(
                case=case,
                organization=actor.organization,
                event_category="Governance",
                event_type="ACTION_DENIED",
                actor_type="Human",
                actor_name=actor.user.display_name,
                payload={"blocking_codes": readiness["blocking_finding_codes"]},
            )
            raise AuthorizationDeniedError(
                409,
                "GATE_BLOCKED",
                "Cannot Clear to Pay while blocking checks remain unresolved.",
                {"blocking_finding_codes": readiness["blocking_finding_codes"]},
            )

        limit = actor.role.approval_limit
        if limit is not None and rec.recommended_amount > limit:
            raise AuthorizationDeniedError(
                403,
                "ESCALATION_REQUIRED",
                f"Amount INR {rec.recommended_amount} exceeds {actor.role.role_name} limit of INR {limit}. Escalate to Manager/CFO.",
                {"approval_limit": str(limit), "requested_amount": str(rec.recommended_amount)},
            )

        GateEvaluation.objects.filter(
            decision=case, snapshot=snapshot, recommendation=rec, gate_code="G5"
        ).update(
            evaluation_status="Pass",
            is_blocking=False,
            summary=f"Authorized by {actor.user.display_name} ({actor.role.role_name}).",
        )

        deferred_amt = max(Decimal("0"), case.amount - rec.recommended_amount)
        hd = HumanDecision.objects.create(
            decision=case,
            snapshot=snapshot,
            recommendation=rec,
            decision_maker=actor.user,
            action="Clear to Pay",
            approved_amount=rec.recommended_amount,
            currency=case.currency,
            rationale=clean_rationale,
            acknowledged_risks=acknowledged_risks or [],
            execution_status="NOT_EXECUTED",
            idempotency_key=idempotency_key,
            decided_at=now,
        )
        case.status = "Modified" if deferred_amt > 0 else "Approved"
        case.case_bucket = "DECIDED"
        case.risk_level = "MEDIUM" if deferred_amt > 0 else "LOW"
        case.decided_at = now
        case.revision_no += 1
        case.save(update_fields=["status", "case_bucket", "risk_level", "decided_at", "revision_no"])

        if deferred_amt > 0:
            FollowUp.objects.create(
                decision=case,
                human_decision=hd,
                vendor_name=case.vendor_name,
                invoice_ref=case.invoice_ref,
                amount_due=deferred_amt,
                currency=case.currency,
                due_date=timezone.localdate() + timedelta(days=21),
                created_from_note=f"Partial payment ₹{rec.recommended_amount} ({timezone.localdate().strftime('%b %d')})",
                status="Outstanding",
                assigned_to=actor.user,
            )

        append_audit_event(
            case=case,
            organization=actor.organization,
            event_category="Human",
            event_type="DECISION_CLEARED",
            actor_type="Human",
            actor_name=actor.user.display_name,
            payload={
                "action": "Clear to Pay",
                "approved_amount": str(rec.recommended_amount),
                "deferred_amount": str(deferred_amt),
                "execution_status": "NOT_EXECUTED",
                "rationale": clean_rationale,
            },
        )
        return hd, 201

    # Non-approval actions: Reject, Defer, Escalate (allowed even when blocked)
    hd = HumanDecision.objects.create(
        decision=case,
        snapshot=snapshot,
        recommendation=rec,
        decision_maker=actor.user,
        action=canonical_action,
        approved_amount=None,
        currency=case.currency,
        rationale=clean_rationale,
        acknowledged_risks=[],
        execution_status="NOT_EXECUTED",
        idempotency_key=idempotency_key,
        decided_at=now,
    )

    if canonical_action == "Escalate":
        target_role = "CFO_COMPLIANCE" if actor.role.role_code == "AP_MANAGER" else "AP_MANAGER"
        target_user = AppUser.objects.filter(organization=actor.organization, role__role_code=target_role, status="Active").first()
        case.status = "Escalated"
        case.case_bucket = "ESCALATED"
        case.escalated_from = actor.user
        case.escalated_note = clean_rationale
        if target_user:
            case.assigned_to = target_user
    elif canonical_action == "Defer":
        case.status = "Deferred"
        case.case_bucket = "DECIDED"
        case.decided_at = now
        FollowUp.objects.create(
            decision=case,
            human_decision=hd,
            vendor_name=case.vendor_name,
            invoice_ref=case.invoice_ref,
            amount_due=case.amount,
            currency=case.currency,
            due_date=timezone.localdate() + timedelta(days=14),
            created_from_note=f"Deferred ({timezone.localdate().strftime('%b %d')})",
            status="Outstanding",
            assigned_to=actor.user,
        )
    else:  # Reject
        case.status = "Rejected"
        case.case_bucket = "DECIDED"
        case.decided_at = now

    case.revision_no += 1
    case.save(update_fields=["status", "case_bucket", "escalated_from", "escalated_note", "assigned_to", "decided_at", "revision_no"])

    append_audit_event(
        case=case,
        organization=actor.organization,
        event_category="Human",
        event_type=f"DECISION_{canonical_action.upper()}",
        actor_type="Human",
        actor_name=actor.user.display_name,
        payload={"action": canonical_action, "execution_status": "NOT_EXECUTED", "rationale": clean_rationale},
    )
    return hd, 201
