from pathlib import Path

import environ
from celery.schedules import crontab

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(
    DJANGO_DEBUG=(bool, False),
    DAILY_APPLY_CAP=(int, 50),
    HOURLY_APPLY_CAP=(int, 0),  # 0 = no hourly limit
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
    "matching",
    "apply",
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
        "DIRS": [BASE_DIR / "templates"],  # admin/base_site.html adds the pipeline nav bar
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
    "read-job-alerts": {  # alerts arrive through the day; the morning run reads them too
        "task": "collectors.tasks.read_job_alerts",
        "schedule": crontab(hour="10,14,19", minute=15),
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

# Scoring (phase 2)
SCORE_AFTER_COLLECT = True  # queue matching.tasks.score_jobs when a collection succeeds
PRIVATE_DIR = BASE_DIR / "resumes"  # gitignored: resume PDFs, profile.json, answers.json
DEFAULT_RESUME_VARIANT = "ai_engineer"
FASTEMBED_CACHE_DIR = BASE_DIR / ".cache" / "fastembed"
SCORING = {
    "MAX_EXP_MIN": 3,  # drop jobs asking for more than this many years as a minimum
    "MIN_EXP_MAX": 2,  # drop jobs whose stated range tops out below 2 years
    "MIN_SALARY_LPA": 10,  # drop jobs whose stated pay tops out below this
    # bge-small similarities to the profile cluster between 0.67 and 0.79 (Dec 2026 data), so
    # the floor only trims the bottom tail; ranking and the LLM do the real selection.
    "MIN_SIMILARITY": 0.68,
    "PER_COMPANY_PER_RUN": 5,  # stops one company's near-identical postings using the quota
    "DAILY_LLM_CAP": env.int("SCORE_DAILY_LLM_CAP", default=60),
    "REVIEW_MIN_SCORE": 60,  # LLM score needed to appear in the review console
    "ABROAD_MIN_SCORE": env.int("ABROAD_MIN_SCORE", default=75),  # the same, for jobs abroad
}

# LLM
LLM_PROVIDER = env("LLM_PROVIDER", default="gemini")
GEMINI_API_KEY = env("GEMINI_API_KEY", default="")
LLM_SCORE_MODEL = env("LLM_SCORE_MODEL", default="gemini-3.5-flash-lite")
LLM_DRAFT_MODEL = env("LLM_DRAFT_MODEL", default="gemini-3.5-flash-lite")
LLM_MIN_INTERVAL_SECONDS = env.float("LLM_MIN_INTERVAL_SECONDS", default=4.0)  # free-tier pacing

# Guardrails from the HLD
PIPELINE = {
    "DAILY_APPLY_CAP": env("DAILY_APPLY_CAP"),
    "HOURLY_APPLY_CAP": env("HOURLY_APPLY_CAP"),
    "APPLY_KILL_SWITCH": env("APPLY_KILL_SWITCH"),
}

# The applications inbox, read (IMAP, app password) for the security codes sites email after Submit
GMAIL_ADDRESS = env("GMAIL_ADDRESS", default="")
GMAIL_APP_PASSWORD = env("GMAIL_APP_PASSWORD", default="")

# Phase 4: filling and submitting application forms (runs on the laptop, not in Docker)
APPLY = {
    "AUTO_SUBMIT": env.bool("APPLY_AUTO_SUBMIT", default=False),  # auto mode is opt-in
    "REVIEW_TIMEOUT_SECONDS": 900,  # how long review mode waits for you to press Submit
    "SUCCESS_WAIT_SECONDS": 45,
    "CODE_WAIT_SECONDS": 90,  # how long to wait for the security-code email
    "AUTO_GAP_SECONDS": 60,  # pause between auto submissions
    "MAX_PER_COMPANY_30D": 2,
    "BROWSER_PROFILE_DIR": BASE_DIR / "browser_profile",
    # "chromium": Playwright's Chromium inside WSL. "windows-chrome": the Windows Chrome, started
    # with a profile of its own and driven over its debugging port (needs WSL mirrored networking).
    "BROWSER": env("APPLY_BROWSER", default="chromium"),
    "WINDOWS_CHROME": "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe",
    "CDP_PORT": 9222,
    "SCREENSHOT_DIR": BASE_DIR / "screenshots",
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
    "loggers": {"httpx": {"level": "WARNING"}},
}
