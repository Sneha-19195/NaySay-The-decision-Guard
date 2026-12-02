"""Unmanaged Django ORM models mapped cleanly to the 17 PostgreSQL tables."""
from __future__ import annotations
import uuid
from django.db import models
from django.utils import timezone as dj_timezone


class Organization(models.Model):
    organization_id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    organization_code = models.CharField(max_length=50, unique=True)
    organization_name = models.CharField(max_length=200)
    fiscal_year = models.CharField(max_length=30, default="FY 2026-27")
    base_currency = models.CharField(max_length=3, default="INR")
    timezone = models.CharField(max_length=50, default="Asia/Kolkata")
    settings = models.JSONField(default=dict)
    created_at = models.DateTimeField(default=dj_timezone.now)

    class Meta:
        managed = False
        db_table = "organizations"


class Role(models.Model):
    role_id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    organization = models.ForeignKey(Organization, on_delete=models.DO_NOTHING, db_column="organization_id")
    role_code = models.CharField(max_length=50)
    role_name = models.CharField(max_length=100)
    approval_limit = models.DecimalField(max_digits=19, decimal_places=4, null=True, blank=True)
    permissions = models.JSONField(default=dict)

    class Meta:
        managed = False
        db_table = "roles"


class AppUser(models.Model):
    user_id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    organization = models.ForeignKey(Organization, on_delete=models.DO_NOTHING, db_column="organization_id")
    role = models.ForeignKey(Role, on_delete=models.DO_NOTHING, db_column="role_id")
    identity_subject = models.CharField(max_length=150)
    display_name = models.CharField(max_length=150)
    email = models.CharField(max_length=255)
    initials = models.CharField(max_length=8)
    department = models.CharField(max_length=100, default="Finance")
    notification_prefs = models.JSONField(default=dict)
    status = models.CharField(max_length=20, default="Active")
    created_at = models.DateTimeField(default=dj_timezone.now)

    class Meta:
        managed = False
        db_table = "app_users"


class PolicyRule(models.Model):
    rule_id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    organization = models.ForeignKey(Organization, on_delete=models.DO_NOTHING, db_column="organization_id")
    category = models.CharField(max_length=80)
    rule_key = models.CharField(max_length=80)
    rule_name = models.CharField(max_length=150)
    description = models.TextField()
    rule_value = models.JSONField(default=dict)
    enforcement = models.CharField(max_length=30)
    is_locked = models.BooleanField(default=False)
    version_no = models.IntegerField(default=1)
    effective_date = models.DateField(default=dj_timezone.localdate)
    justification = models.TextField(default="")
    updated_by = models.ForeignKey(AppUser, on_delete=models.DO_NOTHING, db_column="updated_by_id", null=True, blank=True)
    status = models.CharField(max_length=20, default="Active")
    updated_at = models.DateTimeField(default=dj_timezone.now)

    class Meta:
        managed = False
        db_table = "policy_rules"


class DecisionCase(models.Model):
    decision_id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    decision_ref = models.CharField(max_length=50)
    organization = models.ForeignKey(Organization, on_delete=models.DO_NOTHING, db_column="organization_id")
    vendor_name = models.CharField(max_length=200)
    vendor_code = models.CharField(max_length=80, default="")
    invoice_ref = models.CharField(max_length=100)
    amount = models.DecimalField(max_digits=19, decimal_places=4)
    currency = models.CharField(max_length=3, default="INR")
    due_date = models.DateField()
    case_bucket = models.CharField(max_length=20, default="INBOX")
    status = models.CharField(max_length=40, default="Needs Review")
    risk_level = models.CharField(max_length=20, default="MEDIUM")
    summary_reason = models.TextField(default="")
    assigned_to = models.ForeignKey(AppUser, on_delete=models.DO_NOTHING, db_column="assigned_to_id", null=True, blank=True, related_name="assigned_cases")
    escalated_from = models.ForeignKey(AppUser, on_delete=models.DO_NOTHING, db_column="escalated_from_id", null=True, blank=True, related_name="escalated_cases")
    escalated_note = models.TextField(default="")
    revision_no = models.IntegerField(default=1)
    current_snapshot_id = models.UUIDField(null=True, blank=True)
    current_recommendation_id = models.UUIDField(null=True, blank=True)
    idempotency_key = models.CharField(max_length=150)
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=dj_timezone.now)

    class Meta:
        managed = False
        db_table = "decision_cases"


class ContextSnapshot(models.Model):
    snapshot_id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    decision = models.ForeignKey(DecisionCase, on_delete=models.DO_NOTHING, db_column="decision_id")
    version_no = models.IntegerField(default=1)
    context_payload = models.JSONField(default=dict)
    snapshot_hash = models.CharField(max_length=128)
    created_by = models.ForeignKey(AppUser, on_delete=models.DO_NOTHING, db_column="created_by_id", null=True, blank=True)
    created_at = models.DateTimeField(default=dj_timezone.now)

    class Meta:
        managed = False
        db_table = "context_snapshots"


class EvidenceCheck(models.Model):
    check_id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    decision = models.ForeignKey(DecisionCase, on_delete=models.DO_NOTHING, db_column="decision_id")
    check_code = models.CharField(max_length=20)
    check_name = models.CharField(max_length=150)
    pillar_code = models.CharField(max_length=10)
    method = models.CharField(max_length=80)
    finding = models.TextField(default="")
    status = models.CharField(max_length=20)
    evidence_ref = models.CharField(max_length=150, default="")
    evidence_payload = models.JSONField(default=dict)
    verified_by = models.ForeignKey(AppUser, on_delete=models.DO_NOTHING, db_column="verified_by_id", null=True, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        managed = False
        db_table = "evidence_checks"


class AiInvocation(models.Model):
    invocation_id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    decision = models.ForeignKey(DecisionCase, on_delete=models.DO_NOTHING, db_column="decision_id")
    provider = models.CharField(max_length=50, default="ollama-qwen")
    model_name = models.CharField(max_length=100)
    purpose = models.CharField(max_length=40)
    prompt_version = models.CharField(max_length=50, default="v1")
    input_tokens = models.IntegerField(default=0)
    output_tokens = models.IntegerField(default=0)
    latency_ms = models.IntegerField(default=0)
    status = models.CharField(max_length=20)
    output_payload = models.JSONField(default=dict)
    invoked_at = models.DateTimeField(default=dj_timezone.now)

    class Meta:
        managed = False
        db_table = "ai_invocations"


class Recommendation(models.Model):
    recommendation_id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    decision = models.ForeignKey(DecisionCase, on_delete=models.DO_NOTHING, db_column="decision_id")
    snapshot = models.ForeignKey(ContextSnapshot, on_delete=models.DO_NOTHING, db_column="snapshot_id")
    invocation = models.ForeignKey(AiInvocation, on_delete=models.DO_NOTHING, db_column="invocation_id", null=True, blank=True)
    version_no = models.IntegerField(default=1)
    recommended_action = models.CharField(max_length=80)
    recommended_amount = models.DecimalField(max_digits=19, decimal_places=4)
    deferred_amount = models.DecimalField(max_digits=19, decimal_places=4, default=0)
    currency = models.CharField(max_length=3, default="INR")
    rationale = models.TextField()
    assumptions = models.JSONField(default=list)
    limitations = models.JSONField(default=list)
    created_at = models.DateTimeField(default=dj_timezone.now)

    class Meta:
        managed = False
        db_table = "recommendations"


class GateEvaluation(models.Model):
    evaluation_id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    decision = models.ForeignKey(DecisionCase, on_delete=models.DO_NOTHING, db_column="decision_id")
    snapshot = models.ForeignKey(ContextSnapshot, on_delete=models.DO_NOTHING, db_column="snapshot_id")
    recommendation = models.ForeignKey(Recommendation, on_delete=models.DO_NOTHING, db_column="recommendation_id")
    gate_code = models.CharField(max_length=10)
    gate_name = models.CharField(max_length=80)
    evaluation_status = models.CharField(max_length=20)
    is_blocking = models.BooleanField(default=False)
    summary = models.TextField()
    findings = models.JSONField(default=list)
    ai_insight = models.TextField(default="")
    evaluated_at = models.DateTimeField(default=dj_timezone.now)

    class Meta:
        managed = False
        db_table = "gate_evaluations"


class Scenario(models.Model):
    scenario_id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    decision = models.ForeignKey(DecisionCase, on_delete=models.DO_NOTHING, db_column="decision_id")
    snapshot = models.ForeignKey(ContextSnapshot, on_delete=models.DO_NOTHING, db_column="snapshot_id")
    recommendation = models.ForeignKey(Recommendation, on_delete=models.DO_NOTHING, db_column="recommendation_id")
    scenario_key = models.CharField(max_length=20)
    scenario_name = models.CharField(max_length=120)
    is_recommended = models.BooleanField(default=False)
    pay_now = models.DecimalField(max_digits=19, decimal_places=4)
    deferred_amount = models.DecimalField(max_digits=19, decimal_places=4, default=0)
    expected_outcomes = models.JSONField(default=dict)
    delayed_outcomes = models.JSONField(default=dict)
    risk_notes = models.JSONField(default=list)
    policy_status = models.CharField(max_length=20)
    created_at = models.DateTimeField(default=dj_timezone.now)

    class Meta:
        managed = False
        db_table = "scenarios"


class DialogueMessage(models.Model):
    message_id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    decision = models.ForeignKey(DecisionCase, on_delete=models.DO_NOTHING, db_column="decision_id")
    snapshot = models.ForeignKey(ContextSnapshot, on_delete=models.DO_NOTHING, db_column="snapshot_id")
    sender_type = models.CharField(max_length=20)
    sender_name = models.CharField(max_length=100, default="NaySay")
    finding_code = models.CharField(max_length=80, default="")
    message_text = models.TextField()
    background_context = models.TextField(default="")
    options = models.JSONField(default=list)
    selected_choice = models.CharField(max_length=80, default="")
    attachment = models.JSONField(null=True, blank=True)
    status = models.CharField(max_length=20, default="Open")
    sequence_no = models.IntegerField()
    created_at = models.DateTimeField(default=dj_timezone.now)

    class Meta:
        managed = False
        db_table = "dialogue_messages"


class HumanDecision(models.Model):
    human_decision_id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    decision = models.ForeignKey(DecisionCase, on_delete=models.DO_NOTHING, db_column="decision_id")
    snapshot = models.ForeignKey(ContextSnapshot, on_delete=models.DO_NOTHING, db_column="snapshot_id")
    recommendation = models.ForeignKey(Recommendation, on_delete=models.DO_NOTHING, db_column="recommendation_id")
    decision_maker = models.ForeignKey(AppUser, on_delete=models.DO_NOTHING, db_column="decision_maker_id")
    action = models.CharField(max_length=30)
    approved_amount = models.DecimalField(max_digits=19, decimal_places=4, null=True, blank=True)
    currency = models.CharField(max_length=3, default="INR")
    rationale = models.TextField()
    acknowledged_risks = models.JSONField(default=list)
    execution_status = models.CharField(max_length=30, default="NOT_EXECUTED")
    idempotency_key = models.CharField(max_length=150)
    decided_at = models.DateTimeField(default=dj_timezone.now)

    class Meta:
        managed = False
        db_table = "human_decisions"


class FollowUp(models.Model):
    follow_up_id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    decision = models.ForeignKey(DecisionCase, on_delete=models.DO_NOTHING, db_column="decision_id")
    human_decision = models.ForeignKey(HumanDecision, on_delete=models.DO_NOTHING, db_column="human_decision_id", null=True, blank=True)
    vendor_name = models.CharField(max_length=200)
    invoice_ref = models.CharField(max_length=100)
    amount_due = models.DecimalField(max_digits=19, decimal_places=4)
    currency = models.CharField(max_length=3, default="INR")
    due_date = models.DateField()
    created_from_note = models.CharField(max_length=250)
    status = models.CharField(max_length=20, default="Outstanding")
    assigned_to = models.ForeignKey(AppUser, on_delete=models.DO_NOTHING, db_column="assigned_to_id", null=True, blank=True)

    class Meta:
        managed = False
        db_table = "follow_ups"


class AuditEvent(models.Model):
    event_id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    decision = models.ForeignKey(DecisionCase, on_delete=models.DO_NOTHING, db_column="decision_id")
    organization = models.ForeignKey(Organization, on_delete=models.DO_NOTHING, db_column="organization_id")
    sequence_no = models.IntegerField()
    event_category = models.CharField(max_length=30)
    event_type = models.CharField(max_length=80)
    actor_type = models.CharField(max_length=20)
    actor_name = models.CharField(max_length=150)
    event_payload = models.JSONField(default=dict)
    previous_event_hash = models.CharField(max_length=128, null=True, blank=True)
    event_hash = models.CharField(max_length=128)
    occurred_at = models.DateTimeField(default=dj_timezone.now)

    class Meta:
        managed = False
        db_table = "audit_events"


class CashForecastEvent(models.Model):
    forecast_event_id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    organization = models.ForeignKey(Organization, on_delete=models.DO_NOTHING, db_column="organization_id")
    event_date = models.DateField()
    event_name = models.CharField(max_length=200)
    event_type = models.CharField(max_length=20)
    amount = models.DecimalField(max_digits=19, decimal_places=4)
    is_unrealized_receipt = models.BooleanField(default=False)
    delayed_date = models.DateField(null=True, blank=True)

    class Meta:
        managed = False
        db_table = "cash_forecast_events"


class LearningMetric(models.Model):
    metric_id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    organization = models.ForeignKey(Organization, on_delete=models.DO_NOTHING, db_column="organization_id")
    category = models.CharField(max_length=100)
    total_count = models.IntegerField(default=0)
    true_positives = models.IntegerField(default=0)
    false_positives = models.IntegerField(default=0)
    accuracy_pct = models.IntegerField(default=100)
    trend = models.CharField(max_length=20, default="Stable")
    recommendation_title = models.CharField(max_length=200, default="")
    recommendation_detail = models.TextField(default="")
    action_label = models.CharField(max_length=40, default="")
    applied = models.BooleanField(default=False)

    class Meta:
        managed = False
        db_table = "learning_metrics"
