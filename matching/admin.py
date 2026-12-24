from django.contrib import admin, messages
from django.utils.html import format_html, format_html_join

from . import review
from .models import Answer, CandidateProfile, JobScore, LearnedAnswer, ResumeVariant, ReviewItem
from .scoring import review_queryset


def _bullets(items):
    if not items:
        return "-"
    return format_html(
        "<ul style='margin:0;padding-left:14px'>{}</ul>",
        format_html_join("", "<li>{}</li>", ((i,) for i in items)),
    )


@admin.register(ReviewItem)
class ReviewAdmin(admin.ModelAdmin):
    """The morning review console: approve, skip or block, best matches first."""

    list_display = [
        "llm_score",
        "posting",
        "company",
        "where",
        "experience",
        "resume",
        "why",
        "flags",
    ]
    list_filter = ["role_type", "verdict", "job__remote", "resume_variant"]
    search_fields = ["job__title", "job__company__name", "job__location"]
    actions = ["approve", "skip", "block_company"]
    list_per_page = 50

    def get_ordering(self, request):
        return ["-in_india", "-llm_score"]

    def get_queryset(self, request):
        return review_queryset().select_related("job__company", "resume_variant")

    def has_add_permission(self, request):
        return False

    @admin.display(description="Job", ordering="job__title")
    def posting(self, obj):
        return format_html('<a href="{}" target="_blank">{}</a>', obj.job.url, obj.job.title)

    @admin.display(ordering="job__company__name")
    def company(self, obj):
        return obj.job.company.name

    @admin.display(description="Location")
    def where(self, obj):
        remote = " (remote)" if obj.job.remote else ""
        return f"{obj.job.location}{remote}"

    @admin.display(description="Years")
    def experience(self, obj):
        j = obj.job
        if j.exp_min is None:
            return "-"
        return f"{j.exp_min}-{j.exp_max}" if j.exp_max is not None else f"{j.exp_min}+"

    @admin.display(description="Resume")
    def resume(self, obj):
        return obj.resume_variant.title if obj.resume_variant else "-"

    @admin.display(description="Why it fits")
    def why(self, obj):
        return _bullets(obj.reasons)

    @admin.display(description="Red flags")
    def flags(self, obj):
        return _bullets(obj.red_flags)

    @admin.action(description="Approve (I will apply)")
    def approve(self, request, queryset):
        n = review.approve(queryset)
        self.message_user(request, f"Approved {n} job(s). Find them under Applications.")

    @admin.action(description="Skip")
    def skip(self, request, queryset):
        n = review.skip(queryset)
        self.message_user(request, f"Skipped {n} job(s).")

    @admin.action(description="Block these companies")
    def block_company(self, request, queryset):
        n = review.block_companies(queryset)
        self.message_user(request, f"Blocked {n} company(ies).", messages.WARNING)


@admin.register(JobScore)
class JobScoreAdmin(admin.ModelAdmin):
    """Every scored job, including those the rules or similarity dropped."""

    list_display = ["job", "rule_pass", "similarity", "llm_score", "verdict", "model", "scored_at"]
    list_filter = ["rule_pass", "verdict", "role_type", "model"]
    search_fields = ["job__title", "job__company__name"]
    readonly_fields = [f.name for f in JobScore._meta.fields]


@admin.register(ResumeVariant)
class ResumeVariantAdmin(admin.ModelAdmin):
    list_display = ["title", "key", "focus", "is_default", "active", "pdf_path"]
    list_editable = ["is_default", "active"]


@admin.register(Answer)
class AnswerAdmin(admin.ModelAdmin):
    list_display = ["label", "answer", "key"]
    search_fields = ["label", "answer"]


@admin.register(LearnedAnswer)
class LearnedAnswerAdmin(admin.ModelAdmin):
    list_display = ["label", "answer", "company", "open_question", "updated_at"]
    list_filter = ["open_question"]
    search_fields = ["label", "answer", "company"]


@admin.register(CandidateProfile)
class CandidateProfileAdmin(admin.ModelAdmin):
    list_display = ["__str__", "updated_at"]
