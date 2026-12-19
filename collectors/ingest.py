"""Turn fetched RawJobs into Job rows: normalize, dedupe, update, close jobs that disappeared."""

from django.db import transaction
from django.utils import timezone

from core.models import Company, Job, jd_hash, normalize_title

from .normalize import detect_remote, is_relevant_title, parse_experience, parse_salary_lpa
from .platforms import RawJob


def _fields(raw: RawJob) -> dict:
    exp_min, exp_max = parse_experience(raw.jd_text)
    pay_min, pay_max = parse_salary_lpa(raw.jd_text)
    return {
        "title": raw.title,
        "url": raw.url,
        "location": raw.location[:300],
        "remote": detect_remote(raw.location, raw.remote),
        "jd_text": raw.jd_text,
        "exp_min": exp_min,
        "exp_max": exp_max,
        "salary_min_lpa": pay_min,
        "salary_max_lpa": pay_max,
    }


@transaction.atomic
def upsert_jobs(company: Company, raw_jobs: list[RawJob], source: str) -> dict:
    """Store one company's fetched jobs. Call only after a successful fetch.

    A job is matched first by its ID on the source. Failing that, an open job with the same
    company + normalized title + description hash is the same role reposted under a new ID or
    seen through another source, and takes over the new ID. Postings that are listed side by
    side (one job description posted per city) stay separate jobs. Open jobs from this source
    that are no longer listed are closed.
    """
    now = timezone.now()
    counts = {"fetched": len(raw_jobs), "kept": 0, "new": 0, "updated": 0, "duplicates": 0}
    listed_ids = {raw.external_id for raw in raw_jobs}
    seen_ids: set[str] = set()

    for raw in raw_jobs:
        if not is_relevant_title(raw.title):
            continue
        counts["kept"] += 1
        seen_ids.add(raw.external_id)

        job = Job.objects.filter(company=company, external_id=raw.external_id).first()
        if job is None:
            job = (
                Job.objects.filter(
                    company=company,
                    title_normalized=normalize_title(raw.title),
                    jd_hash=jd_hash(raw.jd_text),
                    closed_at__isnull=True,
                )
                .exclude(external_id__in=listed_ids)
                .first()
            )
            if job is not None:
                counts["duplicates"] += 1
                job.external_id = raw.external_id

        if job is None:
            job = Job(
                company=company, external_id=raw.external_id, sources=[source], **_fields(raw)
            )
            job.save()
            counts["new"] += 1
            continue

        for name, value in _fields(raw).items():
            setattr(job, name, value)
        job.add_source(source)
        job.last_seen = now
        job.closed_at = None
        job.save()
        counts["updated"] += 1

    open_jobs = Job.objects.filter(company=company, closed_at__isnull=True).only(
        "id", "external_id", "sources"
    )
    stale = [j.id for j in open_jobs if source in j.sources and j.external_id not in seen_ids]
    counts["closed"] = Job.objects.filter(id__in=stale).update(closed_at=now)
    return counts
