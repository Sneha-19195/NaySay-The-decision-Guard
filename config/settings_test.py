"""Test-only Django settings (in-memory SQLite; never touches live PostgreSQL tables)."""
from config.settings import *  # noqa: F401,F403

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

DG_AI_ENABLED = False
DG_API_TOKEN = "test-token"
DG_ALLOW_DEMO_SUBJECT_HEADER = True
