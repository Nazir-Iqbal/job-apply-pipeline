from django.contrib import admin
from django.db.models import OuterRef, Subquery

from .models import AlertEmail, Application, ApplicationEvent, Company, Job, PipelineRun


@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ["name", "platform", "board_token", "priority", "blocked"]
    list_filter = ["platform", "priority", "blocked"]
    search_fields = ["name", "board_token"]
    list_editable = ["priority", "blocked"]


@admin.register(Job)
class JobAdmin(admin.ModelAdmin):
    list_display = ["title", "company", "location", "remote", "exp_min", "exp_max", "first_seen"]
    list_filter = ["remote", "company__platform", "first_seen"]
    search_fields = ["title", "company__name", "location"]
    readonly_fields = ["title_normalized", "jd_hash", "first_seen", "last_seen"]
    date_hierarchy = "first_seen"


class ApplicationEventInline(admin.TabularInline):
    model = ApplicationEvent
    extra = 0
    can_delete = False
    readonly_fields = ["from_status", "to_status", "note", "at"]


@admin.register(Application)
class ApplicationAdmin(admin.ModelAdmin):
    list_display = [
        "job",
        "status",
        "agent_state",
        "reason",
        "resume_variant",
        "submitted_at",
        "updated_at",
    ]
    list_filter = ["status", "agent_state", "mode", "resume_variant"]
    search_fields = ["job__title", "job__company__name"]
    readonly_fields = ["submitted_at", "last_reply_at"]
    inlines = [ApplicationEventInline]
    actions = ["mark_applied"]

    def get_queryset(self, request):
        last = ApplicationEvent.objects.filter(application=OuterRef("pk")).order_by("-at")
        return (
            super()
            .get_queryset(request)
            .annotate(last_note=Subquery(last.values("note")[:1]))
            .select_related("job__company")
        )

    @admin.display(description="Latest note (why it's not applied)")
    def reason(self, obj):
        return obj.agent_note or obj.last_note or ""

    @admin.action(description="Mark as applied (by hand)")
    def mark_applied(self, request, queryset):
        done = 0
        for app in queryset.filter(status__in=[Application.Status.APPROVED, "needs_human"]):
            app.move_to(Application.Status.SUBMITTED, note="Applied by hand")
            done += 1
        self.message_user(request, f"Marked {done} application(s) as submitted.")


@admin.register(AlertEmail)
class AlertEmailAdmin(admin.ModelAdmin):
    list_display = ["received_at", "site", "subject", "counts", "problem"]
    list_filter = ["site"]
    search_fields = ["subject"]


@admin.register(PipelineRun)
class PipelineRunAdmin(admin.ModelAdmin):
    list_display = ["stage", "result", "started_at", "finished_at", "counts"]
    list_filter = ["stage", "result"]
    readonly_fields = ["stage", "result", "started_at", "finished_at", "counts", "error"]
