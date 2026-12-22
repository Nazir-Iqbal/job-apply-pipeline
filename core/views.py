from datetime import timedelta

from django.conf import settings
from django.contrib import admin
from django.contrib.admin.views.decorators import staff_member_required
from django.db.models import Count, Q
from django.shortcuts import render
from django.utils import timezone

from matching.scoring import review_queryset

from .models import Application, Job, PipelineRun

INDIA = Q(
    location__iregex=r"india|bengaluru|bangalore|pune|mumbai|hyderabad|chennai|gurgaon|"
    r"gurugram|noida|delhi|kolkata|ahmedabad"
)
S = Application.Status


@staff_member_required
def dashboard(request):
    """One page answering: how many applications went out, where each one stands, and is the
    pipeline healthy."""
    now = timezone.localtime()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week = today - timedelta(days=today.weekday())

    by_status = dict(Application.objects.values_list("status").annotate(n=Count("id")))
    submitted = Application.objects.exclude(submitted_at=None)
    sent_today = submitted.filter(submitted_at__gte=today).count()
    cap = settings.PIPELINE["DAILY_APPLY_CAP"]

    funnel = [
        (S.APPROVED, "Approved, not applied yet"),
        (S.NEEDS_HUMAN, "Needs you (CAPTCHA or unknown question)"),
        (S.SUBMITTED, "Applied, no reply yet"),
        (S.ACKNOWLEDGED, "Company confirmed receipt"),
        (S.INTERVIEW, "Interview"),
        (S.OFFER, "Offer"),
        (S.REJECTED, "Rejected"),
        (S.NO_RESPONSE, "No reply after follow-up window"),
        (S.SKIPPED, "Skipped in review"),
    ]
    open_jobs = Job.objects.filter(closed_at__isnull=True)
    last_runs = [PipelineRun.objects.filter(stage=stage).first() for stage in ("collect", "score")]

    context = {
        **admin.site.each_context(request),
        "title": "Pipeline dashboard",
        "sent_today": sent_today,
        "cap": cap,
        "cap_pct": min(100, round(100 * sent_today / cap)) if cap else 0,
        "sent_week": submitted.filter(submitted_at__gte=week).count(),
        "sent_total": submitted.count(),
        "replies": Application.objects.exclude(last_reply_at=None).count(),
        "interviews": by_status.get(S.INTERVIEW, 0) + by_status.get(S.OFFER, 0),
        "funnel": [(key, label, by_status.get(key, 0)) for key, label in funnel],
        "review_waiting": review_queryset().count(),
        "open_jobs": open_jobs.count(),
        "open_india": open_jobs.filter(INDIA).count(),
        "new_today": open_jobs.filter(first_seen__gte=today).count(),
        "last_runs": [r for r in last_runs if r],
        "recent": Application.objects.select_related("job__company").order_by("-updated_at")[:15],
    }
    return render(request, "core/dashboard.html", context)
