"""Authentication & Role-aware ActorContext resolution for NaySay."""
from __future__ import annotations
from dataclasses import dataclass
import hashlib
import json
from typing import Any
from django.conf import settings
from rest_framework import exceptions
from apps.core.models import AppUser, Organization, Role


@dataclass(frozen=True)
class ActorContext:
    user: AppUser
    role: Role
    organization: Organization
    correlation_id: str


def canonical_hash(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def resolve_actor(request) -> ActorContext:
    """Validate Bearer token and resolve active user + role server-side."""
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise exceptions.AuthenticationFailed({"code": "UNAUTHENTICATED", "message": "Missing Bearer token"})
    token = auth_header[7:].strip()
    if not token or token != settings.DG_API_TOKEN:
        raise exceptions.AuthenticationFailed({"code": "UNAUTHENTICATED", "message": "Invalid Bearer token"})

    allow_header = getattr(settings, "DG_ALLOW_DEMO_SUBJECT_HEADER", False)
    subject = (
        (request.headers.get("X-Demo-Subject") or request.headers.get("X-DG-Subject") or "").strip()
        if allow_header
        else ""
    )
    qs = AppUser.objects.select_related("organization", "role").filter(status="Active")
    user = qs.filter(identity_subject=subject).first() if subject else qs.order_by("created_at").first()
    if user is None:
        raise exceptions.AuthenticationFailed({"code": "UNAUTHENTICATED", "message": "No active user configured"})

    correlation_id = request.headers.get("X-Request-ID", "").strip() or "ns-req"
    return ActorContext(
        user=user,
        role=user.role,
        organization=user.organization,
        correlation_id=correlation_id,
    )
