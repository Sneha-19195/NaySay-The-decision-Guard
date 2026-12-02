"""Policy rule lookup & versioned updates."""
from __future__ import annotations
from typing import Any
from apps.core.models import Organization, PolicyRule


def get_active_rules(organization: Organization) -> list[PolicyRule]:
    return list(
        PolicyRule.objects.filter(organization=organization, status="Active")
        .order_by("category", "rule_name")
    )


def get_reserve_threshold(rules: list[PolicyRule]) -> str:
    for r in rules:
        if r.rule_key == "company_reserve_minimum":
            val: dict[str, Any] = r.rule_value or {}
            if val.get("amount") is not None:
                return str(val["amount"])
    return "500000"
