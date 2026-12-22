"""Decisions taken in the review console."""

from django.db import transaction

from core.models import Application

from .models import JobScore


@transaction.atomic
def decide(scores, status: str, note: str) -> int:
    """Create an application for each scored job and move it to approved or skipped."""
    done = 0
    for score in scores:
        if Application.objects.filter(job=score.job).exists():
            continue
        app = Application.objects.create(
            job=score.job, resume_variant=score.resume_variant.key if score.resume_variant else ""
        )
        app.move_to(status, note=note)
        done += 1
    return done


def approve(scores) -> int:
    return decide(scores, Application.Status.APPROVED, "Approved in review console")


def skip(scores) -> int:
    return decide(scores, Application.Status.SKIPPED, "Skipped in review console")


@transaction.atomic
def block_companies(scores) -> int:
    """Block the companies of these jobs and skip every job of theirs still in the queue."""
    companies = {s.job.company for s in scores}
    for company in companies:
        company.blocked = True
        company.save(update_fields=["blocked", "updated_at"])
    queued = JobScore.objects.filter(
        job__company__in=companies, job__application__isnull=True
    ).select_related("job", "resume_variant")
    decide(queued, Application.Status.SKIPPED, "Company blocked in review console")
    return len(companies)
