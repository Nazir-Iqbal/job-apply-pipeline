from datetime import timedelta

from django.conf import settings
from django.contrib import admin, messages
from django.contrib.admin.views.decorators import staff_member_required
from django.db.models import Count, F, OuterRef, Subquery
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from apply.platforms import application_url
from collectors.links import add_link
from collectors.platforms import make_client
from matching.places import works_from_india
from matching.scoring import review_queryset

from .models import Application, ApplicationEvent, Job, PipelineRun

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
    last_runs = [
        PipelineRun.objects.filter(stage=stage).first() for stage in ("collect", "alerts", "score")
    ]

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
        "to_apply": Application.objects.filter(status__in=TO_APPLY).count(),
        "open_jobs": open_jobs.count(),
        "open_india": sum(
            works_from_india(place) for place in open_jobs.values_list("location", flat=True)
        ),
        "new_today": open_jobs.filter(first_seen__gte=today).count(),
        "last_runs": [r for r in last_runs if r],
        "recent": Application.objects.select_related("job__company").order_by("-updated_at")[:15],
    }
    return render(request, "core/dashboard.html", context)


TO_APPLY = (S.APPROVED, S.NEEDS_HUMAN)


@staff_member_required
def apply_queue(request):
    """Jobs to apply to. "Open & autofill" asks the browser helper (`bin/apply --mode serve`) to
    open and fill one form; "Apply to all automatically" also has it press Submit. The helper
    marks an application applied once its confirmation page shows."""
    Agent = Application.Agent
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "auto_all":
            idle = Application.objects.filter(
                status__in=TO_APPLY, agent_state__in=(Agent.IDLE, Agent.FAILED)
            ).select_related("job__company")
            for app in idle:
                if application_url(app.job) is not None:
                    app.set_agent(Agent.AUTO)
            return redirect("apply_queue")
        if action == "add_links":
            boards = {}
            with make_client() as client:
                for line in filter(None, map(str.strip, request.POST.get("links", "").split("\n"))):
                    added, text = add_link(line, client, boards)
                    if added:
                        messages.success(request, f"Added: {text}")
                    else:
                        messages.warning(request, text)
            return redirect("apply_queue")
        app = get_object_or_404(Application, pk=request.POST.get("id"), status__in=TO_APPLY)
        if action == "open":
            app.set_agent(Agent.REQUESTED)
        elif action == "applied":
            app.move_to(S.SUBMITTED, note="Marked as applied on the Apply page")
            app.set_agent(Agent.IDLE)
        elif action == "skip":
            app.move_to(S.SKIPPED, note="Skipped on the Apply page")
            app.set_agent(Agent.IDLE)
        return redirect("apply_queue")

    last_note = ApplicationEvent.objects.filter(application=OuterRef("pk")).order_by("-at")
    apps = (
        Application.objects.filter(status__in=TO_APPLY)
        .select_related("job__company", "job__score")
        .annotate(last_note=Subquery(last_note.values("note")[:1]))
        .order_by(F("job__score__llm_score").desc(nulls_last=True), "created_at")
    )
    if request.GET.get("format") == "json":  # polled by the page to refresh the states
        return JsonResponse(
            {str(a.pk): [a.status, a.agent_label, a.agent_state, a.agent_note] for a in apps}
        )
    today = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    apps = sorted(apps, key=lambda a: not works_from_india(a.job.location))  # India first
    rows = [(a, application_url(a.job) is not None) for a in apps]
    context = {
        **admin.site.each_context(request),
        "title": "Apply",
        "sections": [
            (
                "Needs you",
                "Not applied: the reason is next to each job.",
                [r for r in rows if r[0].status == S.NEEDS_HUMAN],
            ),
            ("Ready to apply", "", [r for r in rows if r[0].status == S.APPROVED]),
        ],
        "automatable": sum(
            1 for a, ok in rows if ok and a.agent_state in (Agent.IDLE, Agent.FAILED)
        ),
        "sent_today": Application.objects.filter(submitted_at__gte=today).count(),
        "cap": settings.PIPELINE["DAILY_APPLY_CAP"],
    }
    return render(request, "core/apply_queue.html", context)
