"""The scoring run: rule filter -> embedding similarity -> LLM score for the best matches."""

import logging
import re
from collections import Counter

from django.conf import settings
from django.utils import timezone

from core.models import Job
from llm import LLMClient, LLMError, RateLimited, get_client
from llm.base import JobInput
from llm.gemini import SCORE_PROMPT_VERSION

from . import embed
from .models import CandidateProfile, JobScore, ResumeVariant
from .rules import evaluate

log = logging.getLogger(__name__)


_INDIA = re.compile(
    r"\b(india|ind|bengaluru|bangalore|pune|mumbai|hyderabad|chennai|gurgaon|gurugram|noida|"
    r"delhi|kolkata|ahmedabad)\b",
    re.I,
)


def apply_rules() -> Counter:
    """Filter new jobs, and re-check jobs still waiting for an LLM score so rule changes apply."""
    counts = Counter()
    new_jobs = Job.objects.filter(closed_at__isnull=True, score__isnull=True)
    batch = []
    for job in new_jobs.iterator(chunk_size=500):
        passed, reasons = evaluate(job)
        batch.append(JobScore(job=job, rule_pass=passed, rule_reasons=reasons))
        counts["rule_pass" if passed else "rule_drop"] += 1
    JobScore.objects.bulk_create(batch, batch_size=500)

    waiting = JobScore.objects.filter(rule_pass=True, llm_score__isnull=True).select_related("job")
    dropped = []
    for score in waiting:
        passed, reasons = evaluate(score.job)
        if not passed:
            score.rule_pass, score.rule_reasons = False, reasons
            dropped.append(score)
    JobScore.objects.bulk_update(dropped, ["rule_pass", "rule_reasons"], batch_size=500)
    if dropped:
        counts["rule_recheck_drop"] = len(dropped)
    return counts


def apply_similarity(profile: dict, similarity_fn=embed.similarities) -> int:
    pending = list(
        JobScore.objects.filter(
            rule_pass=True, similarity__isnull=True, job__closed_at__isnull=True
        ).select_related("job")
    )
    if not pending:
        return 0
    texts = [embed.job_text(s.job.title, s.job.location, s.job.jd_text) for s in pending]
    sims = similarity_fn(embed.profile_text(profile), texts)
    for score, sim in zip(pending, sims, strict=True):
        score.similarity = sim
    JobScore.objects.bulk_update(pending, ["similarity"], batch_size=500)
    return len(pending)


def llm_queue(cap: int) -> list[JobScore]:
    """Which waiting jobs get an LLM call this run.

    Similarity alone ranks near-identical postings together (one company posting the same role
    in many countries), so India jobs get a boost and each company gets a few slots per run.
    """
    cfg = settings.SCORING
    waiting = JobScore.objects.filter(
        rule_pass=True,
        llm_score__isnull=True,
        similarity__gte=cfg["MIN_SIMILARITY"],
        job__closed_at__isnull=True,
    ).select_related("job__company")

    def priority(s: JobScore) -> float:
        return s.similarity + (cfg["INDIA_BOOST"] if _INDIA.search(s.job.location) else 0)

    picked, per_company = [], Counter()
    for score in sorted(waiting, key=priority, reverse=True):
        if per_company[score.job.company_id] >= cfg["PER_COMPANY_PER_RUN"]:
            continue
        per_company[score.job.company_id] += 1
        picked.append(score)
        if len(picked) == cap:
            break
    return picked


def apply_llm(profile: dict, llm: LLMClient, cap: int) -> Counter:
    counts = Counter()
    variants = {v.key: v for v in ResumeVariant.objects.filter(active=True)}
    default = next((k for k, v in variants.items() if v.is_default), next(iter(variants), ""))
    focus = {k: f"{v.title} ({v.focus})" for k, v in variants.items()}
    for score in llm_queue(cap):
        job = score.job
        try:
            result = llm.score_job(
                JobInput(
                    title=job.title,
                    company=job.company.name,
                    location=job.location,
                    remote=job.remote,
                    exp_min=job.exp_min,
                    exp_max=job.exp_max,
                    jd_text=job.jd_text,
                ),
                profile,
                focus,
                default,
            )
        except RateLimited as exc:
            log.warning("LLM rate limited, stopping this run: %s", exc)
            counts["rate_limited"] += 1
            break
        except LLMError as exc:
            score.llm_error = str(exc)[:1000]
            score.save(update_fields=["llm_error"])
            counts["llm_errors"] += 1
            continue
        score.llm_score = result.score
        score.verdict = result.verdict
        score.role_type = result.role_type
        score.reasons = result.reasons
        score.red_flags = result.red_flags
        score.resume_variant = variants.get(result.resume_variant)
        score.model = result.model
        score.prompt_version = SCORE_PROMPT_VERSION
        score.tokens_in = result.tokens_in
        score.tokens_out = result.tokens_out
        score.llm_error = ""
        score.scored_at = timezone.now()
        score.save()
        counts["llm_scored"] += 1
    return counts


def run_scoring(llm: LLMClient | None = None, similarity_fn=None, cap: int | None = None) -> dict:
    profile = CandidateProfile.load()
    counts = apply_rules()
    counts["embedded"] = apply_similarity(profile, similarity_fn or embed.similarities)
    counts.update(
        apply_llm(profile, llm or get_client("score"), cap or settings.SCORING["DAILY_LLM_CAP"])
    )
    counts["llm_backlog"] = JobScore.objects.filter(
        rule_pass=True,
        llm_score__isnull=True,
        similarity__gte=settings.SCORING["MIN_SIMILARITY"],
        job__closed_at__isnull=True,
    ).count()
    counts["review_queue"] = review_queryset().count()
    return dict(counts)


def review_queryset():
    return JobScore.objects.filter(
        llm_score__gte=settings.SCORING["REVIEW_MIN_SCORE"],
        job__closed_at__isnull=True,
        job__company__blocked=False,
        job__application__isnull=True,
    )
