from pathlib import Path

import environ
from celery.schedules import crontab

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(
    DJANGO_DEBUG=(bool, False),
    DAILY_APPLY_CAP=(int, 25),
    HOURLY_APPLY_CAP=(int, 5),
    APPLY_KILL_SWITCH=(bool, False),
)
environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("DJANGO_SECRET_KEY", default="dev-only-insecure-key")
DEBUG = env("DJANGO_DEBUG")
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core",
    "collectors",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# Postgres via DATABASE_URL; falls back to SQLite so tests run without Docker.
DATABASES = {"default": env.db("DATABASE_URL", default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}")}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

# Celery
CELERY_BROKER_URL = env("CELERY_BROKER_URL", default="redis://localhost:6379/0")
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_ROUTES = {"apply.*": {"queue": "apply"}}
CELERY_BEAT_SCHEDULE = {
    "collect-jobs-every-morning": {
        "task": "collectors.tasks.collect_all",
        "schedule": crontab(hour=6, minute=0),
    },
}

# Collectors
COLLECT_DELAY_SECONDS = 1  # pause between companies, to be polite to the job-board APIs
# Titles must contain one of these words to be stored (phase 2 does the real matching).
COLLECT_TITLE_KEYWORDS = [
    "engineer",
    "engineering",
    "developer",
    "sde",
    "software",
    "backend",
    "back-end",
    "python",
    "ai",
    "ml",
    "llm",
    "genai",
    "machine learning",
    "applied scientist",
    "mlops",
    "platform",
]

# Guardrails from the HLD
PIPELINE = {
    "DAILY_APPLY_CAP": env("DAILY_APPLY_CAP"),
    "HOURLY_APPLY_CAP": env("HOURLY_APPLY_CAP"),
    "APPLY_KILL_SWITCH": env("APPLY_KILL_SWITCH"),
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}
