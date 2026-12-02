import os
from pathlib import Path
from corsheaders.defaults import default_headers

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


_load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "naysay-local-dev-only-secret-change-me")
DEBUG = os.environ.get("DJANGO_DEBUG", "true").lower() == "true"
ALLOWED_HOSTS = (
    ["*"]
    if DEBUG
    else [h.strip() for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost").split(",") if h.strip()]
)

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "corsheaders",
    "rest_framework",
    "apps.core",
    "apps.ingestion",
    "apps.evidence",
    "apps.context",
    "apps.ai_gateway",
    "apps.gates",
    "apps.policies",
    "apps.dialogue",
    "apps.simulation",
    "apps.orchestrator",
    "apps.cockpit",
    "apps.authorization",
    "apps.ledger",
    "apps.monitoring",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("DB_NAME", "naysay"),
        "USER": os.environ.get("DB_USER", "postgres"),
        "PASSWORD": os.environ.get("DB_PASSWORD", ""),
        "HOST": os.environ.get("DB_HOST", "127.0.0.1"),
        "PORT": os.environ.get("DB_PORT", "5432"),
    }
}

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

CORS_ALLOWED_ORIGINS = [
    o.strip()
    for o in os.environ.get("CORS_ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
    if o.strip()
]
if DEBUG:
    CORS_ALLOWED_ORIGIN_REGEXES = [
        r"^http://(localhost|127\.0\.0\.1|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+):5173$",
    ]
CORS_ALLOW_HEADERS = [
    *default_headers,
    "idempotency-key",
    "x-request-id",
    "x-demo-subject",
    "x-dg-subject",
]

REST_FRAMEWORK = {
    "UNAUTHENTICATED_USER": None,
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "DEFAULT_PARSER_CLASSES": [
        "rest_framework.parsers.JSONParser",
    ],
}

# NaySay AI & Governance settings
DG_API_TOKEN = os.environ.get("DG_API_TOKEN", "dg-local-dev-token")
DG_ALLOW_DEMO_SUBJECT_HEADER = os.environ.get(
    "DG_ALLOW_DEMO_SUBJECT_HEADER", "true" if DEBUG else "false"
).lower() == "true"
DG_AI_ENABLED = os.environ.get("DG_AI_ENABLED", "true").lower() == "true"
DG_AI_BASE_URL = os.environ.get("DG_AI_BASE_URL", "http://127.0.0.1:11434/v1")
DG_AI_API_KEY = os.environ.get("DG_AI_API_KEY", "ollama")
DG_QWEN_MODEL = os.environ.get("DG_QWEN_MODEL", "qwen2.5vl:7b")
DG_AI_TIMEOUT_SECONDS = int(os.environ.get("DG_AI_TIMEOUT_SECONDS", "30"))
