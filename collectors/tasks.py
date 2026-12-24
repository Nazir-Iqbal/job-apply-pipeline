import logging
import time
from collections import Counter

import httpx
from celery import shared_task
from django.conf import settings

from core import inbox
from core.models import Company
from core.runs import track_run

from . import alerts
from .ingest import upsert_jobs
from .platforms import PLATFORMS, make_client

log = logging.getLogger(__name__)


def collect_company(company: Company, client: httpx.Client) -> dict:
    raw_jobs = PLATFORMS[company.platform](company.board_token, client)
    return upsert_jobs(company, raw_jobs, source=company.platform)


def collectable_companies():
    return (
        Company.objects.filter(blocked=False, platform__in=PLATFORMS)
        .exclude(board_token="")
        .order_by("priority", "name")
    )


@shared_task
def collect_all() -> dict:
    """Morning run: fetch every target company's board and store the jobs.

    One company failing (board moved, API down) is logged and skipped; the run only
    fails if every company fails.
    """
    with track_run("collect") as counts:
        totals: Counter = Counter()
        errors: list[str] = []
        companies = list(collectable_companies())
        with make_client() as client:
            for company in companies:
                try:
                    totals.update(collect_company(company, client))
                    totals["companies_ok"] += 1
                except Exception as exc:
                    log.warning("collect failed for %s: %s", company.name, exc)
                    errors.append(f"{company.name}: {exc}"[:300])
                time.sleep(settings.COLLECT_DELAY_SECONDS)
        counts.update(totals)
        counts["companies"] = len(companies)
        counts["companies_failed"] = len(errors)
        if errors:
            counts["errors"] = errors
        if companies and len(errors) == len(companies):
            raise RuntimeError(f"all {len(companies)} companies failed")
    try:  # a problem with the inbox shows as its own failed run and must not stop scoring
        read_job_alerts(score=False)
    except Exception as exc:
        log.warning("job alerts not read: %s", exc)
    if settings.SCORE_AFTER_COLLECT:
        from matching.tasks import score_jobs

        score_jobs.delay()
    return dict(counts)


@shared_task
def read_job_alerts(score: bool = True, days: int = 3) -> dict:
    """Add the jobs from new job-alert emails, and score them if there are any."""
    if not inbox.configured():
        return {}
    with track_run("alerts") as counts:
        counts.update(alerts.read_alerts(days=days))
    if score and counts.get("new") and settings.SCORE_AFTER_COLLECT:
        from matching.tasks import score_jobs

        score_jobs.delay()
    return dict(counts)
