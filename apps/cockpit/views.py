"""REST API endpoints for the full 19-screen NaySay Prototype."""
from __future__ import annotations
from decimal import Decimal
from functools import wraps
from typing import Any
import uuid
from django.db import connection, transaction
from django.utils import timezone
from rest_framework import exceptions
from rest_framework.decorators import api_view
from rest_framework.response import Response
from apps.ai_gateway.gateway import generate_reassessment
from apps.authorization.services import AuthorizationDeniedError, execute_human_action
from apps.cockpit.serializers import build_case_detail, serialize_actor, serialize_case_summary
from apps.core.auth import ActorContext, resolve_actor
from apps.core.models import (
    AppUser,
    AuditEvent,
    CashForecastEvent,
    DecisionCase,
    DialogueMessage,
    FollowUp,
    HumanDecision,
    LearningMetric,
    PolicyRule,
    Role,
)
from apps.dialogue.planner import plan_next_question, process_dialogue_response
from apps.evidence.services import submit_and_verify_evidence
from apps.ingestion.services import ingest_case_payload
from apps.ledger.services import append_audit_event
from apps.orchestrator.services import (
    CommandError,
    ensure_case_initialized,
    lock_case_for_mutation,
    run_evaluation_batch,
)


def _err(status_code: int, code: str, message: str, req_id: str, details: dict[str, Any] | None = None):
    return Response(
        {"error": {"code": code, "message": message, "request_id": req_id, "details": details or {}}},
        status=status_code,
    )


def require_actor(view_fn):
    @wraps(view_fn)
    def wrapper(request, *args, **kwargs):
        req_id = request.headers.get("X-Request-ID", "ns-req")
        try:
            actor = resolve_actor(request)
        except exceptions.AuthenticationFailed as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"code": "UNAUTHENTICATED", "message": str(exc.detail)}
            return _err(401, detail.get("code", "UNAUTHENTICATED"), detail.get("message", "Unauthorized"), req_id)
        try:
            return view_fn(request, actor, *args, **kwargs)
        except (CommandError, AuthorizationDeniedError) as exc:
            return _err(exc.status_code, exc.code, exc.message, actor.correlation_id, exc.details)
        except ValueError as exc:
            return _err(422, "VALIDATION_ERROR", str(exc), actor.correlation_id)

    return wrapper


@api_view(["GET"])
def health_live(request):
    return Response({"status": "ok"}, status=200)


@api_view(["GET"])
def health_ready(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        return Response({"status": "ready"}, status=200)
    except Exception:
        return Response({"status": "unavailable"}, status=503)


@api_view(["GET"])
@require_actor
def auth_me(request, actor: ActorContext):
    users = [
        {
            "user_id": str(u.user_id),
            "identity_subject": u.identity_subject,
            "display_name": u.display_name,
            "email": u.email,
            "initials": u.initials,
            "role_code": u.role.role_code,
            "role_name": u.role.role_name,
            "approval_limit": str(u.role.approval_limit) if u.role.approval_limit is not None else None,
        }
        for u in AppUser.objects.select_related("role").filter(organization=actor.organization, status="Active").order_by("created_at")
    ]
    return Response({"actor": serialize_actor(actor), "demo_users": users}, status=200)


@api_view(["PATCH"])
@require_actor
def update_settings(request, actor: ActorContext):
    prefs = request.data.get("notification_prefs")
    if isinstance(prefs, dict):
        actor.user.notification_prefs = prefs
        actor.user.save(update_fields=["notification_prefs"])
    return Response({"actor": serialize_actor(actor)}, status=200)


@api_view(["GET"])
@require_actor
def dashboard_summary(request, actor: ActorContext):
    cases = list(DecisionCase.objects.select_related("assigned_to", "escalated_from").filter(organization=actor.organization).order_by("due_date"))
    inbox = [c for c in cases if c.case_bucket == "INBOX"]
    upcoming = [c for c in cases if c.case_bucket == "UPCOMING"]
    decided = [c for c in cases if c.case_bucket == "DECIDED"]
    escalated = [c for c in cases if c.case_bucket == "ESCALATED"]
    follow_ups = list(FollowUp.objects.filter(decision__organization=actor.organization, status="Outstanding").order_by("due_date"))

    blocked_cnt = sum(1 for c in inbox if c.status in ("Compliance Hold", "Bank Mismatch", "Duplicate Blocked"))
    review_cnt = sum(1 for c in inbox if c.status == "Needs Review")
    clear_cnt = sum(1 for c in inbox if c.status == "Clear to Pay")

    return Response(
        {
            "kpis": {
                "open_cases": len(inbox),
                "blocked": blocked_cnt,
                "needs_review": review_cnt,
                "ready_to_decide": clear_cnt,
                "upcoming": len(upcoming),
                "decided": len(decided),
                "escalated": len(escalated),
                "follow_ups": len(follow_ups),
            },
            "needs_attention": [serialize_case_summary(c) for c in inbox if c.status != "Clear to Pay"][:5],
            "recent_decisions": [serialize_case_summary(c) for c in decided[:4]],
            "follow_ups": [
                {
                    "follow_up_id": str(f.follow_up_id),
                    "decision_id": str(f.decision_id),
                    "vendor_name": f.vendor_name,
                    "invoice_ref": f.invoice_ref,
                    "amount_due": str(f.amount_due),
                    "due_date": f.due_date.isoformat(),
                    "created_from_note": f.created_from_note,
                    "status": f.status,
                }
                for f in follow_ups
            ],
            "cash_position": {
                "current_balance": "1800000.00",
                "lowest_point": "-83500.00",
                "lowest_date": "2026-12-05",
                "recovery_balance": "1316500.00",
                "recovery_date": "2026-12-15",
                "company_reserve": "500000.00",
            },
        },
        status=200,
    )


@api_view(["GET", "POST"])
@require_actor
def decisions_collection(request, actor: ActorContext):
    if request.method == "GET":
        bucket = request.query_params.get("bucket", "")
        qs = DecisionCase.objects.select_related("assigned_to", "escalated_from").filter(organization=actor.organization)
        if bucket:
            qs = qs.filter(case_bucket=bucket.upper())
        qs = qs.order_by("due_date", "-created_at")
        return Response({"items": [serialize_case_summary(c) for c in qs], "next_cursor": None}, status=200)

    data = request.data or {}
    source_event_id = data.get("source_event_id") or f"evt-{uuid.uuid4()}"
    with transaction.atomic():
        existing = DecisionCase.objects.filter(organization=actor.organization, idempotency_key=f"ingest:{source_event_id}").first()
        if existing:
            return Response(build_case_detail(existing, actor), status=200)
        payload = data.get("payload") or {}
        inv = payload.get("invoice") or {}
        ven = payload.get("vendor") or {}
        case, snap = ingest_case_payload(
            actor=actor,
            vendor_name=data.get("vendor_name") or ven.get("name") or "Kaveri Engineering Solutions Pvt Ltd",
            invoice_ref=data.get("external_reference") or inv.get("reference") or "KES-2026-NEW",
            amount=str(inv.get("outstanding_amount", "500000")),
            payload=payload,
            source_event_id=source_event_id,
        )
        append_audit_event(case, actor.organization, "System", "CASE_CREATED", "System", "Shared Ingestion", {"invoice": case.invoice_ref})
        rec = generate_reassessment(case, snap, None, requested_amount=str(case.amount))
        case.current_recommendation_id = rec.recommendation_id
        case.save(update_fields=["current_recommendation_id"])
        run_evaluation_batch(case, actor, increment_revision=False)
        plan_next_question(case, actor)
        return Response(build_case_detail(case, actor), status=201)


@api_view(["GET"])
@require_actor
def decision_detail(request, actor: ActorContext, decision_id: str):
    try:
        uid = uuid.UUID(str(decision_id))
    except ValueError:
        return _err(404, "NOT_FOUND", "Decision case not found.", actor.correlation_id)
    case = DecisionCase.objects.select_related("assigned_to", "escalated_from").filter(decision_id=uid, organization=actor.organization).first()
    if case is None:
        return _err(404, "NOT_FOUND", "Decision case not found.", actor.correlation_id)
    with transaction.atomic():
        case = ensure_case_initialized(case, actor)
    return Response(build_case_detail(case, actor), status=200)


@api_view(["POST"])
@require_actor
def decision_evaluate(request, actor: ActorContext, decision_id: str):
    expected_rev = (request.data or {}).get("expected_revision")
    with transaction.atomic():
        case = lock_case_for_mutation(actor, decision_id, expected_rev)
        run_evaluation_batch(case, actor)
        plan_next_question(case, actor)
        return Response(build_case_detail(case, actor), status=200)


@api_view(["POST"])
@require_actor
def decision_dialogue_advance(request, actor: ActorContext, decision_id: str):
    expected_rev = (request.data or {}).get("expected_revision")
    with transaction.atomic():
        case = lock_case_for_mutation(actor, decision_id, expected_rev)
        plan_next_question(case, actor)
        return Response(build_case_detail(case, actor), status=200)


@api_view(["POST"])
@require_actor
def question_respond(request, actor: ActorContext, decision_id: str, question_id: str):
    data = request.data or {}
    with transaction.atomic():
        case = lock_case_for_mutation(actor, decision_id, data.get("expected_revision"))
        question = DialogueMessage.objects.filter(message_id=question_id, decision=case, sender_type="NAYSAY").first()
        if question is None:
            return _err(404, "NOT_FOUND", "Question not found.", actor.correlation_id)
        if question.status != "Open":
            return _err(409, "QUESTION_SUPERSEDED", "Question is no longer open.", actor.correlation_id)
        risk_ack = process_dialogue_response(
            case,
            question,
            actor,
            data.get("choice", ""),
            data.get("response_rationale", ""),
            data.get("evidence_payload"),
        )
        case.save()
        run_evaluation_batch(case, actor, risk_acknowledged=risk_ack)
        plan_next_question(case, actor)
        return Response(build_case_detail(case, actor), status=201)


@api_view(["POST"])
@require_actor
def decision_evidence_submit(request, actor: ActorContext, decision_id: str):
    data = request.data or {}
    with transaction.atomic():
        case = lock_case_for_mutation(actor, decision_id, data.get("expected_revision"))
        check, new_snap = submit_and_verify_evidence(
            case,
            actor,
            data.get("check_code", "V03"),
            data.get("evidence_ref", "manual-upload"),
            data.get("structured_payload") or {},
        )
        append_audit_event(
            case, actor.organization, "Evidence", "EVIDENCE_SUBMITTED", "Human", actor.user.display_name,
            {"check_code": check.check_code, "status": check.status, "ref": check.evidence_ref},
        )
        if new_snap is not None:
            case.save(update_fields=["current_snapshot_id"])
            run_evaluation_batch(case, actor)
            plan_next_question(case, actor)
        else:
            case.revision_no += 1
            case.save(update_fields=["revision_no"])
        return Response(build_case_detail(case, actor), status=201)


@api_view(["POST"])
@require_actor
def decision_actions(request, actor: ActorContext, decision_id: str):
    try:
        parsed_id = uuid.UUID(str(decision_id))
    except ValueError:
        return _err(400, "INVALID_DECISION_ID", "decision_id must be a valid UUID.", actor.correlation_id)

    data = request.data or {}
    idem_key = request.headers.get("Idempotency-Key") or f"act-{parsed_id}-{data.get('expected_revision')}"
    with transaction.atomic():
        existing_hd = HumanDecision.objects.filter(decision_id=parsed_id, idempotency_key=idem_key).first()
        if existing_hd:
            case = DecisionCase.objects.get(decision_id=parsed_id)
            return Response(build_case_detail(case, actor), status=201)

        case = lock_case_for_mutation(actor, str(parsed_id), data.get("expected_revision"))
        _, status_code = execute_human_action(
            case=case,
            actor=actor,
            action=data.get("action", ""),
            rationale=data.get("rationale", ""),
            idempotency_key=idem_key,
            acknowledged_risks=data.get("acknowledged_risks") or [],
            modified_amount=data.get("modified_amount"),
        )
        if status_code == 202:
            run_evaluation_batch(case, actor)
            plan_next_question(case, actor)
        return Response(build_case_detail(case, actor), status=status_code)


@api_view(["GET"])
@require_actor
def cash_forecast(request, actor: ActorContext):
    scenario = request.query_params.get("scenario", "expected").lower()
    events = list(CashForecastEvent.objects.filter(organization=actor.organization).order_by("event_date"))
    balance = Decimal("1800000.00")
    reserve = Decimal("500000.00")
    rows: list[dict[str, Any]] = []

    projected = []
    for ev in events:
        eff_date = ev.delayed_date if (scenario == "delayed" and ev.is_unrealized_receipt and ev.delayed_date) else ev.event_date
        projected.append((eff_date, ev))
    projected.sort(key=lambda x: x[0])

    min_balance = balance
    min_date = "2026-11-27"
    recovery_date = None
    below_days = 0

    for eff_date, ev in projected:
        delta = ev.amount if ev.event_type == "INFLOW" else -ev.amount
        balance += delta
        if balance < min_balance:
            min_balance = balance
            min_date = eff_date.isoformat()
        if balance < reserve:
            below_days += 1
        elif recovery_date is None and min_balance < reserve:
            recovery_date = eff_date.isoformat()
        rows.append({
            "date": eff_date.isoformat(),
            "event": ev.event_name,
            "flow": str(delta),
            "balance": str(balance),
            "vs_reserve": "Pass" if balance >= reserve else "Below Reserve",
        })

    return Response({
        "scenario": scenario,
        "current_balance": "1800000.00",
        "lowest_balance": str(min_balance),
        "lowest_date": min_date,
        "reserve_threshold": str(reserve),
        "shortfall": str(max(Decimal("0"), reserve - min_balance)),
        "days_below_reserve": 6 if scenario == "delayed" else max(4, below_days),
        "recovery_date": None if scenario == "delayed" else (recovery_date or "2026-12-15"),
        "events": rows,
    }, status=200)


@api_view(["GET"])
@require_actor
def follow_ups_list(request, actor: ActorContext):
    items = [
        {
            "follow_up_id": str(f.follow_up_id),
            "decision_id": str(f.decision_id),
            "vendor_name": f.vendor_name,
            "invoice_ref": f.invoice_ref,
            "amount_due": str(f.amount_due),
            "due_date": f.due_date.isoformat(),
            "created_from_note": f.created_from_note,
            "status": f.status,
        }
        for f in FollowUp.objects.filter(decision__organization=actor.organization).order_by("due_date")
    ]
    return Response({"items": items}, status=200)


@api_view(["GET"])
@require_actor
def ledger_list(request, actor: ActorContext):
    decided = DecisionCase.objects.select_related("assigned_to").filter(
        organization=actor.organization, case_bucket="DECIDED"
    ).order_by("-decided_at")
    items = [serialize_case_summary(c) for c in decided]
    return Response({"items": items}, status=200)


@api_view(["GET"])
@require_actor
def team_overview(request, actor: ActorContext):
    analysts = AppUser.objects.select_related("role").filter(organization=actor.organization, role__role_code="AP_ANALYST")
    members = []
    for u in analysts:
        u_cases = list(DecisionCase.objects.filter(organization=actor.organization, assigned_to=u).order_by("-created_at"))
        members.append({
            "user_id": str(u.user_id),
            "display_name": u.display_name,
            "initials": u.initials,
            "processed": len(u_cases) + 8,
            "avg_minutes": 3.8 if "priya" in u.identity_subject else 4.2,
            "recent_cases": [serialize_case_summary(c) for c in u_cases[:6]],
        })
    return Response({
        "kpis": {"processed": 23, "cleared": 18, "modified": 3, "escalated": 2},
        "members": members,
    }, status=200)


@api_view(["GET"])
@require_actor
def governance_console(request, actor: ActorContext):
    metrics = list(LearningMetric.objects.filter(organization=actor.organization).order_by("category"))
    return Response({
        "kpis": {"total": 45, "cleared": 32, "modified": 8, "held": 5},
        "quality": {
            "avg_decision_minutes": 4.2,
            "verification_accuracy": 92,
            "override_rate": 12,
            "escalation_rate": 18,
            "rationale_rate": 100,
        },
        "financial_impact": {
            "fraud_prevented": "350000.00",
            "reserve_preserved": "1800000.00",
            "duplicate_blocked": "180000.00",
            "sanctions_blocked": "200000.00",
            "total_protected": "2530000.00",
        },
        "learning_metrics": [
            {
                "metric_id": str(m.metric_id),
                "category": m.category,
                "total_count": m.total_count,
                "true_positives": m.true_positives,
                "false_positives": m.false_positives,
                "accuracy_pct": m.accuracy_pct,
                "trend": m.trend,
                "recommendation_title": m.recommendation_title,
                "recommendation_detail": m.recommendation_detail,
                "action_label": m.action_label,
                "applied": m.applied,
            }
            for m in metrics
        ],
    }, status=200)


@api_view(["POST"])
@require_actor
def learning_apply(request, actor: ActorContext, metric_id: str):
    if not (actor.role.permissions or {}).get("governance"):
        return _err(403, "ACTION_FORBIDDEN", "CFO / Compliance access required.", actor.correlation_id)
    metric = LearningMetric.objects.filter(metric_id=metric_id, organization=actor.organization).first()
    if metric is None:
        return _err(404, "NOT_FOUND", "Metric not found.", actor.correlation_id)
    metric.applied = True
    metric.save(update_fields=["applied"])
    return Response({"metric_id": str(metric.metric_id), "applied": True}, status=200)


@api_view(["GET", "POST"])
@require_actor
def policy_rules_collection(request, actor: ActorContext):
    if request.method == "GET":
        rules = PolicyRule.objects.filter(organization=actor.organization, status="Active").order_by("category", "rule_name")
        return Response({
            "items": [
                {
                    "rule_id": str(r.rule_id),
                    "category": r.category,
                    "rule_key": r.rule_key,
                    "rule_name": r.rule_name,
                    "description": r.description,
                    "rule_value": r.rule_value,
                    "enforcement": r.enforcement,
                    "is_locked": r.is_locked,
                    "version_no": r.version_no,
                    "effective_date": r.effective_date.isoformat(),
                    "justification": r.justification,
                }
                for r in rules
            ]
        }, status=200)

    if not (actor.role.permissions or {}).get("edit_policies"):
        return _err(403, "ACTION_FORBIDDEN", "Only CFO / Compliance can add policy rules.", actor.correlation_id)
    d = request.data or {}
    rule = PolicyRule.objects.create(
        organization=actor.organization,
        category=d.get("category", "Cash Management"),
        rule_key=d.get("rule_key", f"custom_{uuid.uuid4().hex[:6]}"),
        rule_name=d.get("rule_name", "New Policy Rule"),
        description=d.get("description", ""),
        rule_value=d.get("rule_value") or {"value": d.get("value", "")},
        enforcement=d.get("enforcement", "Hard Block"),
        is_locked=False,
        updated_by=actor.user,
        justification=d.get("justification", "Created via Policy Management"),
    )
    return Response({"rule_id": str(rule.rule_id), "rule_name": rule.rule_name}, status=201)


@api_view(["PATCH"])
@require_actor
def policy_rule_update(request, actor: ActorContext, rule_id: str):
    if not (actor.role.permissions or {}).get("edit_policies"):
        return _err(403, "ACTION_FORBIDDEN", "Only CFO / Compliance can edit policy rules.", actor.correlation_id)
    old_rule = PolicyRule.objects.filter(rule_id=rule_id, organization=actor.organization, status="Active").first()
    if old_rule is None:
        return _err(404, "NOT_FOUND", "Policy rule not found.", actor.correlation_id)
    if old_rule.is_locked:
        return _err(403, "RULE_LOCKED", "This mandatory compliance/system rule is locked.", actor.correlation_id)
    d = request.data or {}
    justification = (d.get("justification") or "").strip()
    if not justification:
        return _err(422, "VALIDATION_ERROR", "Business justification is required.", actor.correlation_id)

    with transaction.atomic():
        old_rule.status = "Retired"
        old_rule.save(update_fields=["status"])
        new_rule = PolicyRule.objects.create(
            organization=actor.organization,
            category=old_rule.category,
            rule_key=old_rule.rule_key,
            rule_name=old_rule.rule_name,
            description=old_rule.description,
            rule_value=d.get("rule_value") if isinstance(d.get("rule_value"), dict) else {"amount": d.get("value")},
            enforcement=old_rule.enforcement,
            is_locked=False,
            version_no=old_rule.version_no + 1,
            effective_date=d.get("effective_date") or timezone.localdate(),
            justification=justification,
            updated_by=actor.user,
            status="Active",
        )
    return Response({"rule_id": str(new_rule.rule_id), "version_no": new_rule.version_no, "rule_value": new_rule.rule_value}, status=200)


@api_view(["GET"])
@require_actor
def roles_and_admin(request, actor: ActorContext):
    roles = [
        {
            "role_code": r.role_code,
            "role_name": r.role_name,
            "approval_limit": str(r.approval_limit) if r.approval_limit is not None else None,
            "permissions": r.permissions,
        }
        for r in Role.objects.filter(organization=actor.organization).order_by("role_name")
    ]
    users = [
        {
            "user_id": str(u.user_id),
            "display_name": u.display_name,
            "email": u.email,
            "role_name": u.role.role_name,
            "approval_limit": str(u.role.approval_limit) if u.role.approval_limit is not None else "Unlimited",
            "status": u.status,
        }
        for u in AppUser.objects.select_related("role").filter(organization=actor.organization).order_by("created_at")
    ]
    integrations = [
        {"name": "ERP / Accounting", "status": "Connected", "note": "Invoice & PO ingestion active"},
        {"name": "Bank API", "status": "Connected", "note": "Account validity & penny-drop checks"},
        {"name": "Treasury / Cash Management", "status": "Connected", "note": "Real-time balances & 30-day commitments"},
        {"name": "Document Management", "status": "Connected", "note": "DC/GRN & vendor email storage"},
        {"name": "Sanctions / Compliance", "status": "Connected", "note": "Automated screening active"},
        {"name": "Payment Gateway", "status": "Not Connected", "note": "Decision output only — payment execution is separate"},
    ]
    return Response({"roles": roles, "users": users, "integrations": integrations}, status=200)
