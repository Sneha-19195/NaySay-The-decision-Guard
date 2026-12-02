"""Independent Evidence Verification service (V01..V10)."""
from __future__ import annotations
from copy import deepcopy
from typing import Any
from django.utils import timezone
from apps.context.services import create_next_snapshot
from apps.core.auth import ActorContext
from apps.core.models import ContextSnapshot, DecisionCase, EvidenceCheck


def submit_and_verify_evidence(
    case: DecisionCase,
    actor: ActorContext,
    check_code: str,
    evidence_ref: str,
    structured_payload: dict[str, Any],
) -> tuple[EvidenceCheck, ContextSnapshot | None]:
    latest_snap = ContextSnapshot.objects.filter(snapshot_id=case.current_snapshot_id).first()
    ctx = deepcopy(latest_snap.context_payload or {}) if latest_snap else {}
    vendor = ctx.setdefault("vendor", {})
    invoice = ctx.setdefault("invoice", {})

    new_status = "Pending"
    finding_msg = "Evidence recorded; verification pending."
    material = False

    if check_code == "V03":
        channel = str(structured_payload.get("channel", "")).upper()
        conf = str(structured_payload.get("confirmation", "")).upper()
        if conf == "DENIED":
            new_status = "Fail"
            finding_msg = "Vendor denied bank account change."
            vendor["bank_change_denied"] = True
            vendor["bank_change_authorized"] = False
            material = True
        elif channel in ("ESTABLISHED_VENDOR_CONTACT", "TRUSTED_CALLBACK", "SIGNED_LETTER", "CFO_EMAIL") and conf == "AUTHORIZED":
            new_status = "Verified"
            finding_msg = f"Verified via {channel} ({evidence_ref})."
            vendor["bank_change_authorized"] = True
            vendor["bank_change_denied"] = False
            material = True
    elif check_code == "V06":
        if structured_payload.get("services_accepted") is True or structured_payload.get("confirmed") is True:
            new_status = "Verified"
            finding_msg = f"Delivery/service receipt verified ({evidence_ref})."
            invoice["services_accepted"] = True
            invoice["po_match"] = True
            material = True
    elif check_code == "V10":
        if structured_payload.get("agreed") is True or str(structured_payload.get("confirmation", "")).upper() == "CONFIRMED":
            new_status = "Verified"
            finding_msg = f"Vendor consent for revised terms verified ({evidence_ref})."
            vendor["partial_payment_consent_verified"] = True
            material = True

    check, _ = EvidenceCheck.objects.update_or_create(
        decision=case,
        check_code=check_code,
        defaults={
            "check_name": check_code,
            "pillar_code": "G1" if check_code in ("V03", "V06") else "G3",
            "method": "Independent Human",
            "finding": finding_msg,
            "status": new_status,
            "evidence_ref": evidence_ref,
            "evidence_payload": structured_payload,
            "verified_by": actor.user,
            "verified_at": timezone.now(),
        },
    )
    new_snap = create_next_snapshot(case, actor, ctx) if material else None
    return check, new_snap
