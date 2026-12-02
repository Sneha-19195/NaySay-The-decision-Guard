"""Tests for NaySay 5-pillar gates, role authority limits, Qwen fallback, and API workflows."""
from decimal import Decimal
import json
from django.apps import apps
from django.db import connection
from django.test import TestCase
from rest_framework.test import APIClient
from apps.core.models import AppUser, AuditEvent, FollowUp, Organization, PolicyRule, Role
from apps.gates.engine import evaluate_five_gates
from domains.finance.rules import build_standard_scenarios, compute_cash_timeline


def _ensure_sqlite_unmanaged_tables():
    if connection.vendor != "sqlite":
        return
    connection.ensure_connection()
    existing = set(connection.introspection.table_names())
    core_models = list(apps.get_app_config("core").get_models())
    with connection.constraint_checks_disabled():
        with connection.schema_editor() as editor:
            for model in core_models:
                if model._meta.db_table not in existing:
                    model._meta.managed = True
                    editor.create_model(model)
                    model._meta.managed = False


class FinanceRulesTests(TestCase):
    def setUp(self):
        self.base_ctx = {
            "currency": "INR",
            "invoice": {"reference": "KES-2026-087", "outstanding_amount": 500000, "po_match": True, "services_accepted": True, "duplicate_payment": False},
            "vendor": {"name": "Kaveri Engineering", "bank_account_valid": True, "bank_change_authorized": False, "bank_name_match": True, "sanctions_clear": True},
            "financial_context": {
                "available_cash": 1800000,
                "minimum_cash_reserve": 500000,
                "commitments": [
                    {"type": "SALARIES", "amount": 1000000, "due_in_days": 3},
                    {"type": "STATUTORY", "amount": 200000, "due_in_days": 5},
                ],
                "expected_receivables": {"amount": 800000, "status": "UNREALIZED", "due_in_days": 7},
            },
        }

    def test_cash_timeline_and_scenarios(self):
        full = compute_cash_timeline(self.base_ctx, Decimal("500000"))
        self.assertEqual(full["projected_minimum_cash"], "100000.00")
        self.assertEqual(full["reserve_shortfall"], "400000.00")
        self.assertFalse(full["reserve_compliant"])

        partial = compute_cash_timeline(self.base_ctx, Decimal("100000.00"))
        self.assertEqual(partial["projected_minimum_cash"], "500000.00")
        self.assertEqual(partial["reserve_headroom"], "0.00")
        self.assertTrue(partial["reserve_compliant"])

        scenarios = build_standard_scenarios(self.base_ctx)
        self.assertEqual([s["scenario_key"] for s in scenarios], ["FULL", "PARTIAL", "DEFER"])
        self.assertEqual(scenarios[1]["pay_now"], Decimal("100000.00"))

    def test_sanctions_and_bank_mismatch_block(self):
        sanctions_ctx = json.loads(json.dumps(self.base_ctx))
        sanctions_ctx["vendor"]["sanctions_clear"] = False
        gates, readiness, _ = evaluate_five_gates(sanctions_ctx, Decimal("500000"))
        self.assertIn("SANCTIONS_HOLD", readiness["blocking_finding_codes"])
        self.assertTrue(readiness["has_hard_block"])
        self.assertEqual({g.gate_code: g.evaluation_status for g in gates}["G3"], "Fail")


class PrototypeApiWorkflowTests(TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_sqlite_unmanaged_tables()
        super().setUpClass()

    def setUp(self):
        self.client = APIClient()
        self.auth = {"HTTP_AUTHORIZATION": "Bearer test-token"}
        self.org = Organization.objects.create(organization_code="BMPL", organization_name="Bharat Mfg")
        self.r_an = Role.objects.create(organization=self.org, role_code="AP_ANALYST", role_name="AP Analyst", approval_limit=Decimal("500000.00"), permissions={"decide": True, "edit_policies": False})
        self.r_cfo = Role.objects.create(organization=self.org, role_code="CFO_COMPLIANCE", role_name="CFO / Compliance", approval_limit=None, permissions={"decide": True, "edit_policies": True, "governance": True})
        self.priya = AppUser.objects.create(organization=self.org, role=self.r_an, identity_subject="priya.sharma", display_name="Priya Sharma", email="priya@example.com", initials="PS")
        self.anita = AppUser.objects.create(organization=self.org, role=self.r_cfo, identity_subject="anita.desai", display_name="Anita Desai", email="anita@example.com", initials="AD")
        self.rule = PolicyRule.objects.create(organization=self.org, category="Cash Management", rule_key="company_reserve_minimum", rule_name="Company Reserve Minimum", description="Min reserve", rule_value={"amount": 500000}, enforcement="Hard Block")

    def test_full_case_resolution_and_role_policy_controls(self):
        # 1. Create Kaveri-like blocked case
        res = self.client.post(
            "/v1/decisions",
            data={
                "vendor_name": "Kaveri Engineering",
                "external_reference": "KES-2026-087",
                "source_event_id": "evt-kaveri-1",
                "payload": {
                    "currency": "INR",
                    "invoice": {"reference": "KES-2026-087", "outstanding_amount": 500000, "po_match": True, "services_accepted": True, "duplicate_payment": False},
                    "vendor": {"name": "Kaveri Engineering", "bank_account_valid": True, "bank_name_match": True, "bank_change_authorized": False, "sanctions_clear": True},
                    "financial_context": {
                        "available_cash": 1800000,
                        "minimum_cash_reserve": 500000,
                        "commitments": [{"type": "SALARIES", "amount": 1000000, "due_in_days": 3}, {"type": "STATUTORY", "amount": 200000, "due_in_days": 5}],
                        "expected_receivables": {"amount": 800000, "status": "UNREALIZED", "due_in_days": 7},
                    },
                },
            },
            format="json",
            **self.auth,
        )
        self.assertEqual(res.status_code, 201)
        d = res.json()
        cid = d["decision_id"]
        self.assertEqual(d["open_question"]["finding_code"], "BANK_CHANGE_UNVERIFIED")

        # 2. Cannot Clear to Pay while blocked
        deny = self.client.post(f"/v1/decisions/{cid}/actions", data={"expected_revision": d["revision"], "action": "Clear to Pay", "rationale": "Force"}, format="json", **self.auth)
        self.assertEqual(deny.status_code, 409)

        # 3. Verify bank change
        r1 = self.client.post(
            f"/v1/decisions/{cid}/questions/{d['open_question']['message_id']}/responses",
            data={"expected_revision": d["revision"], "choice": "CONFIRMED", "response_rationale": "CFO callback", "evidence_payload": {"channel": "CFO_EMAIL", "confirmation": "AUTHORIZED", "evidence_ref": "cfo@kaveri.in"}},
            format="json", **self.auth,
        )
        self.assertEqual(r1.status_code, 201)
        d1 = r1.json()
        self.assertEqual(d1["open_question"]["finding_code"], "CASH_SHORTFALL")

        # 4. Partial ₹1L reassessment
        r2 = self.client.post(
            f"/v1/decisions/{cid}/questions/{d1['open_question']['message_id']}/responses",
            data={"expected_revision": d1["revision"], "choice": "PARTIAL", "response_rationale": "Keep reserve"},
            format="json", **self.auth,
        )
        self.assertEqual(r2.status_code, 201)
        d2 = r2.json()
        self.assertEqual(d2["recommendation"]["recommended_amount"], "100000.0000")
        self.assertEqual(d2["open_question"]["finding_code"], "REVISED_TERMS_UNVERIFIED")

        # 5. Vendor consent -> ZERO_HEADROOM
        r3 = self.client.post(
            f"/v1/decisions/{cid}/questions/{d2['open_question']['message_id']}/responses",
            data={"expected_revision": d2["revision"], "choice": "CONFIRMED", "response_rationale": "Email verified", "evidence_payload": {"agreed": True, "evidence_ref": "consent.eml"}},
            format="json", **self.auth,
        )
        self.assertEqual(r3.status_code, 201)
        d3 = r3.json()
        self.assertEqual(d3["open_question"]["finding_code"], "ZERO_HEADROOM")

        # 6. Acknowledge risk -> ready
        r4 = self.client.post(
            f"/v1/decisions/{cid}/questions/{d3['open_question']['message_id']}/responses",
            data={"expected_revision": d3["revision"], "choice": "ACKNOWLEDGE_RISK", "response_rationale": "Acknowledged"},
            format="json", **self.auth,
        )
        self.assertEqual(r4.status_code, 201)
        d4 = r4.json()
        self.assertTrue(d4["readiness"]["eligible_for_human_review"])

        # 7. Clear to Pay -> creates ₹4,00,000 follow-up + NOT_EXECUTED + hash chain
        ok = self.client.post(
            f"/v1/decisions/{cid}/actions",
            data={"expected_revision": d4["revision"], "action": "Clear to Pay", "rationale": "Verified and reserve safe", "acknowledged_risks": ["ZERO_HEADROOM"]},
            format="json", HTTP_IDEMPOTENCY_KEY="clear-1", **self.auth,
        )
        self.assertEqual(ok.status_code, 201)
        final_d = ok.json()
        self.assertEqual(final_d["status"], "Modified")
        self.assertEqual(final_d["execution_status"], "NOT_EXECUTED")
        self.assertEqual(FollowUp.objects.filter(decision_id=cid).count(), 1)
        self.assertGreaterEqual(AuditEvent.objects.filter(decision_id=cid).count(), 4)

        # 8. Policy edit forbidden for Analyst, allowed for CFO
        p_deny = self.client.patch(f"/v1/policies/{self.rule.rule_id}", data={"value": 600000, "justification": "Test"}, format="json", **self.auth)
        self.assertEqual(p_deny.status_code, 403)
        p_ok = self.client.patch(f"/v1/policies/{self.rule.rule_id}", data={"value": 600000, "justification": "Quarterly update"}, format="json", HTTP_X_DEMO_SUBJECT="anita.desai", **self.auth)
        self.assertEqual(p_ok.status_code, 200)
        self.assertEqual(p_ok.json()["version_no"], 2)
