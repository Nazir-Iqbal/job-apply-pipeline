"""Guardrails checked before every application (HLD: Guardrails)."""

from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from core.models import Application


def submitted_since(when, **filters) -> int:
    return Application.objects.filter(submitted_at__gte=when, **filters).count()


def blocked_reason(app: Application) -> str | None:
    """Why this application must wait, or None if it may go now."""
    cfg = settings.PIPELINE
    now = timezone.now()
    if cfg["APPLY_KILL_SWITCH"]:
        return "kill switch is on"
    today = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    if submitted_since(today) >= cfg["DAILY_APPLY_CAP"]:
        return f"daily cap of {cfg['DAILY_APPLY_CAP']} reached"
    if submitted_since(now - timedelta(hours=1)) >= cfg["HOURLY_APPLY_CAP"]:
        return f"hourly cap of {cfg['HOURLY_APPLY_CAP']} reached"
    per_company = settings.APPLY["MAX_PER_COMPANY_30D"]
    if submitted_since(now - timedelta(days=30), job__company=app.job.company) >= per_company:
        return f"already {per_company} applications to {app.job.company.name} in 30 days"
    return None
