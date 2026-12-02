"""Context Snapshot versioning service."""
from __future__ import annotations
from typing import Any
from apps.core.auth import ActorContext, canonical_hash
from apps.core.models import ContextSnapshot, DecisionCase


def create_next_snapshot(
    case: DecisionCase,
    actor: ActorContext,
    updated_payload: dict[str, Any],
) -> ContextSnapshot:
    latest = ContextSnapshot.objects.filter(decision=case).order_by("-version_no").first()
    next_ver = (latest.version_no + 1) if latest else 1
    snap = ContextSnapshot.objects.create(
        decision=case,
        version_no=next_ver,
        context_payload=updated_payload,
        snapshot_hash=canonical_hash(updated_payload),
        created_by=actor.user,
    )
    case.current_snapshot_id = snap.snapshot_id
    return snap
