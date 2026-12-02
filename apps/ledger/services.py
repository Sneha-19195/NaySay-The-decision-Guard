"""Hash-chained append-only Audit Ledger."""
from __future__ import annotations
from typing import Any
from django.utils import timezone
from apps.core.auth import canonical_hash
from apps.core.models import AuditEvent, DecisionCase, Organization


def append_audit_event(
    case: DecisionCase,
    organization: Organization,
    event_category: str,
    event_type: str,
    actor_type: str,
    actor_name: str,
    payload: dict[str, Any],
) -> AuditEvent:
    prev = AuditEvent.objects.filter(decision=case).order_by("-sequence_no").first()
    seq = (prev.sequence_no + 1) if prev else 1
    prev_hash = prev.event_hash if prev else None
    event_hash = canonical_hash(
        {
            "decision_id": str(case.decision_id),
            "sequence_no": seq,
            "event_type": event_type,
            "previous_event_hash": prev_hash,
            "payload": payload,
        }
    )
    return AuditEvent.objects.create(
        decision=case,
        organization=organization,
        sequence_no=seq,
        event_category=event_category,
        event_type=event_type,
        actor_type=actor_type,
        actor_name=actor_name,
        event_payload=payload,
        previous_event_hash=prev_hash,
        event_hash=event_hash,
        occurred_at=timezone.now(),
    )
