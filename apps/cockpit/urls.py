from django.urls import path
from apps.cockpit import views

urlpatterns = [
    path("health/live", views.health_live),
    path("health/ready", views.health_ready),
    path("v1/auth/me", views.auth_me),
    path("v1/settings", views.update_settings),
    path("v1/dashboard", views.dashboard_summary),
    path("v1/decisions", views.decisions_collection),
    path("v1/decisions/<str:decision_id>", views.decision_detail),
    path("v1/decisions/<str:decision_id>/evaluations", views.decision_evaluate),
    path("v1/decisions/<str:decision_id>/dialogue/advance", views.decision_dialogue_advance),
    path("v1/decisions/<str:decision_id>/questions/<str:question_id>/responses", views.question_respond),
    path("v1/decisions/<str:decision_id>/evidence", views.decision_evidence_submit),
    path("v1/decisions/<str:decision_id>/actions", views.decision_actions),
    path("v1/forecast", views.cash_forecast),
    path("v1/follow-ups", views.follow_ups_list),
    path("v1/ledger", views.ledger_list),
    path("v1/team", views.team_overview),
    path("v1/governance", views.governance_console),
    path("v1/learning/<str:metric_id>/apply", views.learning_apply),
    path("v1/policies", views.policy_rules_collection),
    path("v1/policies/<str:rule_id>", views.policy_rule_update),
    path("v1/admin", views.roles_and_admin),
]
