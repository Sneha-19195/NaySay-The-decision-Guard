"""Scenario simulation service."""
from __future__ import annotations
from apps.core.models import ContextSnapshot, DecisionCase, Recommendation, Scenario
from domains.finance.rules import build_standard_scenarios


def generate_and_persist_scenarios(
    case: DecisionCase,
    snapshot: ContextSnapshot,
    recommendation: Recommendation,
) -> list[Scenario]:
    Scenario.objects.filter(decision=case, snapshot=snapshot, recommendation=recommendation).delete()
    created: list[Scenario] = []
    for item in build_standard_scenarios(snapshot.context_payload or {}):
        created.append(
            Scenario.objects.create(
                decision=case,
                snapshot=snapshot,
                recommendation=recommendation,
                scenario_key=item["scenario_key"],
                scenario_name=item["scenario_name"],
                is_recommended=item["is_recommended"],
                pay_now=item["pay_now"],
                deferred_amount=item["deferred_amount"],
                expected_outcomes=item["expected_outcomes"],
                delayed_outcomes=item["delayed_outcomes"],
                risk_notes=item["risk_notes"],
                policy_status=item["policy_status"],
            )
        )
    return created
