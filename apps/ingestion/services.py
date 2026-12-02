"""Shared Ingestion hook for creating a new DecisionCase + initial ContextSnapshot."""
from __future__ import annotations
from datetime import timedelta
from typing import Any
from django.utils import timezone
from apps.context.services import create_next_snapshot
from apps.core.auth import ActorContext
from apps.core.models import ContextSnapshot, DecisionCase
from domains.finance.rules import to_decimal


def ingest_case_payload(
    actor: ActorContext,
    vendor_name: str,
    invoice_ref: str,
    amount: str,
    payload: dict[str, Any],
    source_event_id: str,
) -> tuple[DecisionCase, ContextSnapshot]:
    count = DecisionCase.objects.filter(organization=actor.organization).count() + 1
    case = DecisionCase.objects.create(
        decision_ref=f"NS-{timezone.localdate().year}-{count:03d}",
        organization=actor.organization,
        vendor_name=vendor_name,
        vendor_code=str((payload.get("vendor") or {}).get("code") or f"V-{count:03d}"),
        invoice_ref=invoice_ref,
        amount=to_decimal(amount),
        currency=str(payload.get("currency") or "INR"),
        due_date=timezone.localdate() + timedelta(days=int(payload.get("due_in_days", 0))),
        case_bucket="INBOX",
        status="Needs Review",
        risk_level="HIGH",
        assigned_to=actor.user,
        revision_no=1,
        idempotency_key=f"ingest:{source_event_id}",
    )
    snap = create_next_snapshot(case, actor, payload)
    case.save(update_fields=["current_snapshot_id"])
    return case, snap
