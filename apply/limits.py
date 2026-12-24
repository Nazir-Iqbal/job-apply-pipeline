"""Guardrails checked before every application (HLD: Guardrails)."""

from datetime import timedelta
from typing import NamedTuple

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from core.models import Application, ApplicationEvent

# Notes on applications Nazir sent himself and only recorded here; they don't use the hourly
# limit, which exists to pace what the pipeline sends.
_MARKED_BY_HAND = Q(note__startswith="Marked as applied") | Q(note__startswith="Applied by hand")


class Blocked(NamedTuple):
    reason: str
    hand_over: bool  # False: wait until the limit allows it; True: leave it for Nazir


def submitted_since(when, **filters) -> int:
    return Application.objects.filter(submitted_at__gte=when, **filters).count()


def blocked_reason(app: Application) -> Blocked | None:
    """Why this application can't go now, or None if it may."""
    cfg = settings.PIPELINE
    now = timezone.now()
    if cfg["APPLY_KILL_SWITCH"]:
        return Blocked("kill switch is on", False)
    today = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    if submitted_since(today) >= cfg["DAILY_APPLY_CAP"]:
        return Blocked(f"daily cap of {cfg['DAILY_APPLY_CAP']} reached, resumes tomorrow", False)
    sent = ApplicationEvent.objects.filter(
        to_status=Application.Status.SUBMITTED, at__gte=now - timedelta(hours=1)
    ).exclude(_MARKED_BY_HAND)
    if cfg["HOURLY_APPLY_CAP"] and sent.count() >= cfg["HOURLY_APPLY_CAP"]:  # 0 = no limit
        resumes = timezone.localtime(sent.order_by("at").first().at + timedelta(hours=1))
        return Blocked(
            f"hourly cap of {cfg['HOURLY_APPLY_CAP']} reached, resumes at {resumes:%H:%M}", False
        )
    per_company = settings.APPLY["MAX_PER_COMPANY_30D"]
    in_flight = (  # forms of this company already open in the browser helper
        Application.objects.filter(
            job__company=app.job.company, agent_state__in=("filling", "open")
        )
        .exclude(pk=app.pk)
        .count()
    )
    sent = submitted_since(now - timedelta(days=30), job__company=app.job.company)
    if sent + in_flight >= per_company:
        name = app.job.company.name
        return Blocked(f"already {per_company} applications to {name} in 30 days", True)
    return None
