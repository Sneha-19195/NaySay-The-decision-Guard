"""Serializers / Read Projections for all 19 NaySay Prototype screens."""
from __future__ import annotations
from decimal import Decimal
from typing import Any
from apps.core.auth import ActorContext
from apps.core.models import (
    AuditEvent,
    ContextSnapshot,
    DecisionCase,
    DialogueMessage,
    EvidenceCheck,
    FollowUp,
    GateEvaluation,
    HumanDecision,
    Recommendation,
    Scenario,
)


def serialize_actor(actor: ActorContext) -> dict[str, Any]:
    return {
        "user_id": str(actor.user.user_id),
        "identity_subject": actor.user.identity_subject,
        "display_name": actor.user.display_name,
        "email": actor.user.email,
        "initials": actor.user.initials,
        "role_code": actor.role.role_code,
        "role_name": actor.role.role_name,
        "approval_limit": str(actor.role.approval_limit) if actor.role.approval_limit is not None else None,
        "permissions": actor.role.permissions,
        "notification_prefs": actor.user.notification_prefs,
        "organization": {
            "organization_name": actor.organization.organization_name,
            "fiscal_year": actor.organization.fiscal_year,
            "base_currency": actor.organization.base_currency,
            "settings": actor.organization.settings,
        },
    }


def serialize_case_summary(c: DecisionCase) -> dict[str, Any]:
    return {
        "decision_id": str(c.decision_id),
        "decision_ref": c.decision_ref,
        "vendor_name": c.vendor_name,
        "invoice_ref": c.invoice_ref,
        "amount": str(c.amount),
        "currency": c.currency,
        "due_date": c.due_date.isoformat(),
        "case_bucket": c.case_bucket,
        "status": c.status,
        "risk_level": c.risk_level,
        "summary_reason": c.summary_reason,
        "assigned_to": c.assigned_to.display_name if c.assigned_to else None,
        "escalated_from": c.escalated_from.display_name if c.escalated_from else None,
        "escalated_note": c.escalated_note,
        "revision": c.revision_no,
        "decided_at": c.decided_at.isoformat() if c.decided_at else None,
    }


def build_case_detail(case: DecisionCase, actor: ActorContext) -> dict[str, Any]:
    snap = ContextSnapshot.objects.filter(snapshot_id=case.current_snapshot_id).first()
    rec = Recommendation.objects.filter(recommendation_id=case.current_recommendation_id).first()
    all_recs = Recommendation.objects.filter(decision=case).order_by("version_no")
    gates = list(
        GateEvaluation.objects.filter(
            decision=case, snapshot_id=case.current_snapshot_id, recommendation_id=case.current_recommendation_id
        ).order_by("gate_code")
    )
    checks = list(EvidenceCheck.objects.filter(decision=case).order_by("check_code"))
    scenarios = list(
        Scenario.objects.filter(
            decision=case, snapshot_id=case.current_snapshot_id, recommendation_id=case.current_recommendation_id
        ).order_by("created_at")
    )
    messages = list(DialogueMessage.objects.filter(decision=case).order_by("sequence_no"))
    open_q = next((m for m in reversed(messages) if m.sender_type == "NAYSAY" and m.status == "Open"), None)
    decisions = list(HumanDecision.objects.select_related("decision_maker").filter(decision=case).order_by("-decided_at"))
    follow_ups = list(FollowUp.objects.filter(decision=case).order_by("due_date"))
    audit = list(AuditEvent.objects.filter(decision=case).order_by("sequence_no"))

    blocking_codes = [f["code"] for g in gates for f in (g.findings or []) if f.get("blocking")]
    has_hard_block = any(c in ("SANCTIONS_HOLD", "BANK_NAME_MISMATCH", "BANK_CHANGE_DENIED", "DUPLICATE_PAYMENT") for c in blocking_codes)
    verified_count = sum(1 for c in checks if c.status == "Verified")
    limit = actor.role.approval_limit
    rec_amt = rec.recommended_amount if rec else case.amount
    within_limit = (limit is None) or (rec_amt <= limit)

    return {
        **serialize_case_summary(case),
        "snapshot_id": str(case.current_snapshot_id) if case.current_snapshot_id else None,
        "recommendation_id": str(case.current_recommendation_id) if case.current_recommendation_id else None,
        "context": snap.context_payload if snap else {},
        "recommendation": {
            "recommendation_id": str(rec.recommendation_id),
            "version_no": rec.version_no,
            "recommended_action": rec.recommended_action,
            "recommended_amount": str(rec.recommended_amount),
            "deferred_amount": str(rec.deferred_amount),
            "currency": rec.currency,
            "rationale": rec.rationale,
            "assumptions": rec.assumptions,
            "limitations": rec.limitations,
        } if rec else {},
        "recommendation_history": [
            {
                "version_no": r.version_no,
                "recommended_action": r.recommended_action,
                "recommended_amount": str(r.recommended_amount),
                "rationale": r.rationale,
            }
            for r in all_recs
        ],
        "gates": [
            {
                "evaluation_id": str(g.evaluation_id),
                "gate_code": g.gate_code,
                "gate_name": g.gate_name,
                "evaluation_status": g.evaluation_status,
                "is_blocking": g.is_blocking,
                "summary": g.summary,
                "findings": g.findings,
                "ai_insight": g.ai_insight,
            }
            for g in gates
        ],
        "checks": [
            {
                "check_id": str(c.check_id),
                "check_code": c.check_code,
                "check_name": c.check_name,
                "pillar_code": c.pillar_code,
                "method": c.method,
                "finding": c.finding,
                "status": c.status,
                "evidence_ref": c.evidence_ref,
            }
            for c in checks
        ],
        "checks_summary": {
            "verified": verified_count,
            "total": len(checks),
            "pct": int((verified_count * 100) / len(checks)) if checks else 0,
        },
        "scenarios": [
            {
                "scenario_id": str(s.scenario_id),
                "scenario_key": s.scenario_key,
                "scenario_name": s.scenario_name,
                "is_recommended": s.is_recommended,
                "pay_now": str(s.pay_now),
                "deferred_amount": str(s.deferred_amount),
                "expected_outcomes": s.expected_outcomes,
                "delayed_outcomes": s.delayed_outcomes,
                "risk_notes": s.risk_notes,
                "policy_status": s.policy_status,
            }
            for s in scenarios
        ],
        "dialogue_messages": [
            {
                "message_id": str(m.message_id),
                "sender_type": m.sender_type,
                "sender_name": m.sender_name,
                "finding_code": m.finding_code,
                "message_text": m.message_text,
                "background_context": m.background_context,
                "options": m.options,
                "selected_choice": m.selected_choice,
                "attachment": m.attachment,
                "status": m.status,
                "sequence_no": m.sequence_no,
                "created_at": m.created_at.isoformat(),
            }
            for m in messages
        ],
        "open_question": {
            "message_id": str(open_q.message_id),
            "finding_code": open_q.finding_code,
            "message_text": open_q.message_text,
            "background_context": open_q.background_context,
            "options": open_q.options,
        } if open_q else None,
        "readiness": {
            "eligible_for_human_review": len(blocking_codes) == 0,
            "blocking_finding_codes": blocking_codes,
            "has_hard_block": has_hard_block,
            "within_actor_limit": within_limit,
            "actor_limit": str(limit) if limit is not None else None,
        },
        "human_decision": {
            "action": decisions[0].action,
            "approved_amount": str(decisions[0].approved_amount) if decisions[0].approved_amount is not None else None,
            "rationale": decisions[0].rationale,
            "decision_maker": decisions[0].decision_maker.display_name,
            "execution_status": decisions[0].execution_status,
            "decided_at": decisions[0].decided_at.isoformat(),
        } if decisions else None,
        "follow_ups": [
            {
                "follow_up_id": str(f.follow_up_id),
                "vendor_name": f.vendor_name,
                "invoice_ref": f.invoice_ref,
                "amount_due": str(f.amount_due),
                "due_date": f.due_date.isoformat(),
                "created_from_note": f.created_from_note,
                "status": f.status,
            }
            for f in follow_ups
        ],
        "audit_events": [
            {
                "event_id": str(e.event_id),
                "sequence_no": e.sequence_no,
                "event_category": e.event_category,
                "event_type": e.event_type,
                "actor_type": e.actor_type,
                "actor_name": e.actor_name,
                "event_payload": e.event_payload,
                "previous_event_hash": e.previous_event_hash,
                "event_hash": e.event_hash,
                "occurred_at": e.occurred_at.isoformat(),
            }
            for e in audit
        ],
        "execution_status": decisions[0].execution_status if decisions else "NOT_EXECUTED",
    }
