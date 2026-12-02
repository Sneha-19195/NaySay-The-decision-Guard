"""Guided Decision Dialogue Planner & Response Handler."""
from __future__ import annotations
from copy import deepcopy
from typing import Any
from django.utils import timezone
from apps.ai_gateway.gateway import generate_reassessment, render_question_wording
from apps.context.services import create_next_snapshot
from apps.core.auth import ActorContext
from apps.core.models import (
    ContextSnapshot,
    DecisionCase,
    DialogueMessage,
    GateEvaluation,
    Recommendation,
)
from apps.evidence.services import submit_and_verify_evidence
from apps.ledger.services import append_audit_event

_PRIORITY_ORDER = {
    "SANCTIONS_HOLD": 1,
    "BANK_NAME_MISMATCH": 1,
    "BANK_CHANGE_DENIED": 1,
    "DUPLICATE_PAYMENT": 1,
    "BANK_CHANGE_UNVERIFIED": 2,
    "DELIVERY_UNCONFIRMED": 3,
    "MATERIAL_CONTEXT_OMISSION": 4,
    "CASH_SHORTFALL": 4,
    "REVISED_TERMS_UNVERIFIED": 5,
    "ZERO_HEADROOM": 6,
}

_HARD_BLOCK_CODES = {"SANCTIONS_HOLD", "BANK_NAME_MISMATCH", "BANK_CHANGE_DENIED", "DUPLICATE_PAYMENT"}

_TEMPLATES: dict[str, dict[str, Any]] = {
    "BANK_CHANGE_UNVERIFIED": {
        "text": "The vendor changed their bank account yesterday. Have you independently confirmed this change with an authorized vendor contact?",
        "context": "Account validity check passed, but change authorization (V03) is still pending.",
        "options": [
            {"id": "CONFIRMED", "label": "I have proof — uploading confirmation", "evidence_required": True},
            {"id": "LATER", "label": "Need to verify — coming back later"},
            {"id": "ESCALATE", "label": "Escalate to manager"},
        ],
    },
    "DELIVERY_UNCONFIRMED": {
        "text": "Goods delivery / service receipt confirmation (DC/GRN) is missing. Do you have confirmation from the receiving department?",
        "context": "Delivery confirmation (V06) is required before payment clearance.",
        "options": [
            {"id": "CONFIRMED", "label": "Confirm delivery & attach DC/GRN proof", "evidence_required": True},
            {"id": "LATER", "label": "Request confirmation from department head"},
            {"id": "ESCALATE", "label": "Escalate to manager"},
        ],
    },
    "CASH_SHORTFALL": {
        "text": "Paying the full amount breaks the ₹5,00,000 minimum cash reserve after upcoming salaries and statutory dues. Explore partial payment or defer?",
        "context": "Policy G3 detected a cash reserve shortfall under the current commitment schedule.",
        "options": [
            {"id": "PARTIAL", "label": "Explore reserve-compliant partial payment"},
            {"id": "DEFER", "label": "Defer payment"},
            {"id": "ESCALATE", "label": "Escalate to manager"},
        ],
    },
    "MATERIAL_CONTEXT_OMISSION": {
        "text": "The current proposal omits upcoming commitments. Reassess with a reserve-compliant partial payment?",
        "context": "G2 AI Reliability flagged omitted cash commitments.",
        "options": [
            {"id": "PARTIAL", "label": "Reassess partial payment"},
            {"id": "ESCALATE", "label": "Escalate to manager"},
        ],
    },
    "REVISED_TERMS_UNVERIFIED": {
        "text": "Has the vendor confirmed agreement to the partial payment now and deferred balance later?",
        "context": "Revised payment terms require verified vendor consent (V10).",
        "options": [
            {"id": "CONFIRMED", "label": "Yes, vendor confirmed — attach written consent", "evidence_required": True},
            {"id": "REJECTED", "label": "Vendor rejected partial terms"},
            {"id": "ESCALATE", "label": "Escalate to manager"},
        ],
    },
    "ZERO_HEADROOM": {
        "text": "This payment leaves ₹0.00 buffer above the minimum reserve. Acknowledge residual liquidity risk to unlock Final Decision?",
        "context": "G4 Risk & Consequence requires explicit acknowledgement of zero reserve headroom.",
        "options": [
            {"id": "ACKNOWLEDGE_RISK", "label": "Acknowledge zero-headroom liquidity risk"},
            {"id": "DEFER", "label": "Defer instead"},
        ],
    },
}


def get_latest_gates(case: DecisionCase) -> list[GateEvaluation]:
    if not case.current_snapshot_id or not case.current_recommendation_id:
        return []
    return list(
        GateEvaluation.objects.filter(
            decision=case,
            snapshot_id=case.current_snapshot_id,
            recommendation_id=case.current_recommendation_id,
        ).order_by("gate_code")
    )


def plan_next_question(case: DecisionCase, actor: ActorContext) -> tuple[DialogueMessage | None, str]:
    open_msg = (
        DialogueMessage.objects.filter(decision=case, sender_type="NAYSAY", status="Open")
        .order_by("-sequence_no")
        .first()
    )
    if open_msg:
        return open_msg, "ASK_HUMAN"

    gates = get_latest_gates(case)
    blocking_findings = [
        f
        for g in gates
        for f in (g.findings or [])
        if f.get("blocking")
    ]
    if not blocking_findings:
        return None, "READY_FOR_DECISION"

    blocking_findings.sort(key=lambda f: (_PRIORITY_ORDER.get(f["code"], 9), f["code"]))
    top = blocking_findings[0]
    code = top["code"]

    snapshot = ContextSnapshot.objects.get(snapshot_id=case.current_snapshot_id)
    last_seq = DialogueMessage.objects.filter(decision=case).order_by("-sequence_no").values_list("sequence_no", flat=True).first() or 0

    if code in _HARD_BLOCK_CODES:
        msg = DialogueMessage.objects.create(
            decision=case,
            snapshot=snapshot,
            sender_type="NAYSAY",
            sender_name="NaySay",
            finding_code=code,
            message_text=f"Mandatory block ({code}): {top.get('description', '')} Payment cannot proceed; you may only Reject or Escalate.",
            background_context="Non-overridable governance control.",
            options=[{"id": "ESCALATE", "label": "Escalate to Compliance / Manager"}],
            status="Open",
            sequence_no=last_seq + 1,
        )
        return msg, "HARD_BLOCK"

    tpl = _TEMPLATES.get(code, {
        "text": f"Resolve {code}: {top.get('description', '')}",
        "context": top.get("description", ""),
        "options": [{"id": "CONFIRMED", "label": "Confirm resolved"}, {"id": "ESCALATE", "label": "Escalate"}],
    })
    q_text, bg_ctx = render_question_wording(code, tpl["text"], tpl["context"], snapshot.context_payload or {})
    msg = DialogueMessage.objects.create(
        decision=case,
        snapshot=snapshot,
        sender_type="NAYSAY",
        sender_name="NaySay",
        finding_code=code,
        message_text=q_text,
        background_context=bg_ctx,
        options=tpl["options"],
        status="Open",
        sequence_no=last_seq + 1,
    )
    return msg, "ASK_HUMAN"


def process_dialogue_response(
    case: DecisionCase,
    question: DialogueMessage,
    actor: ActorContext,
    choice: str,
    rationale: str,
    evidence_payload: dict[str, Any] | None = None,
) -> bool:
    """Record user reply, update evidence/snapshot or reassess via Qwen; returns risk_acknowledged."""
    options = question.options or []
    allowed = [opt["id"] if isinstance(opt, dict) else opt for opt in options]
    if allowed and choice not in allowed:
        raise ValueError(f"Choice {choice!r} is not allowed ({allowed}).")

    req_ev = any(isinstance(o, dict) and o.get("id") == choice and o.get("evidence_required") for o in options)
    if req_ev and not evidence_payload:
        raise ValueError(f"Supporting evidence payload is required when selecting {choice}.")

    question.selected_choice = choice
    question.status = "Answered"
    question.save(update_fields=["selected_choice", "status"])

    last_seq = DialogueMessage.objects.filter(decision=case).order_by("-sequence_no").values_list("sequence_no", flat=True).first() or 0
    DialogueMessage.objects.create(
        decision=case,
        snapshot=question.snapshot,
        sender_type="USER",
        sender_name=actor.user.display_name,
        finding_code=question.finding_code,
        message_text=rationale or f"Selected: {choice}",
        selected_choice=choice,
        attachment=evidence_payload,
        status="Answered",
        sequence_no=last_seq + 1,
    )

    append_audit_event(
        case=case,
        organization=actor.organization,
        event_category="Human",
        event_type="DIALOGUE_RESPONSE_RECORDED",
        actor_type="Human",
        actor_name=actor.user.display_name,
        payload={"finding_code": question.finding_code, "choice": choice},
    )

    risk_ack = False
    code = question.finding_code
    snapshot = ContextSnapshot.objects.get(snapshot_id=case.current_snapshot_id)
    rec = Recommendation.objects.get(recommendation_id=case.current_recommendation_id)

    if code == "BANK_CHANGE_UNVERIFIED" and choice == "CONFIRMED":
        submit_and_verify_evidence(case, actor, "V03", evidence_payload.get("evidence_ref", "cfo-callback") if evidence_payload else "cfo-callback", evidence_payload or {})
    elif code == "DELIVERY_UNCONFIRMED" and choice == "CONFIRMED":
        submit_and_verify_evidence(case, actor, "V06", evidence_payload.get("evidence_ref", "dc-receipt") if evidence_payload else "dc-receipt", evidence_payload or {"services_accepted": True})
    elif code in ("CASH_SHORTFALL", "MATERIAL_CONTEXT_OMISSION") and choice == "PARTIAL":
        new_rec = generate_reassessment(case, snapshot, rec)
        case.current_recommendation_id = new_rec.recommendation_id
        append_audit_event(
            case=case,
            organization=actor.organization,
            event_category="AI",
            event_type="RECOMMENDATION_REVISED",
            actor_type="AI",
            actor_name="Local Qwen",
            payload={"version_no": new_rec.version_no, "amount": str(new_rec.recommended_amount)},
        )
    elif code == "REVISED_TERMS_UNVERIFIED" and choice == "CONFIRMED":
        submit_and_verify_evidence(case, actor, "V10", evidence_payload.get("evidence_ref", "vendor-consent") if evidence_payload else "vendor-consent", evidence_payload or {"agreed": True})
    elif code == "ZERO_HEADROOM" and choice == "ACKNOWLEDGE_RISK":
        risk_ack = True
        ctx = deepcopy(snapshot.context_payload or {})
        ctx["risk_acknowledged"] = True
        create_next_snapshot(case, actor, ctx)

    DialogueMessage.objects.filter(decision=case, status="Open").exclude(message_id=question.message_id).update(status="Superseded")
    return risk_ack
