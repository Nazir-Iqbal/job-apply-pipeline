"""Core tables from the HLD: companies, jobs, applications, application events, pipeline runs.

Tables for later phases (job_scores, resume_variants, answer_bank, email_messages,
llm_calls, llm_eval_runs, platform_adapters) are added in the phase that needs them.
"""

import hashlib
import re

from django.db import models, transaction
from django.utils import timezone


class TimeStamped(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Company(TimeStamped):
    class Platform(models.TextChoices):
        GREENHOUSE = "greenhouse", "Greenhouse"
        LEVER = "lever", "Lever"
        ASHBY = "ashby", "Ashby"
        SMARTRECRUITERS = "smartrecruiters", "SmartRecruiters"
        WORKDAY = "workday", "Workday"
        OTHER = "other", "Other"

    name = models.CharField(max_length=200)
    platform = models.CharField(max_length=20, choices=Platform.choices)
    board_token = models.CharField(
        max_length=200, blank=True, help_text="Company's ID on its hiring platform, e.g. 'stripe'."
    )
    careers_url = models.URLField(blank=True)
    priority = models.PositiveSmallIntegerField(default=2, help_text="1 = highest.")
    blocked = models.BooleanField(default=False, help_text="Never collect or apply here.")
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["priority", "name"]
        verbose_name_plural = "companies"
        constraints = [
            models.UniqueConstraint(
                fields=["platform", "board_token"],
                condition=~models.Q(board_token=""),
                name="uniq_company_platform_board",
            )
        ]

    def __str__(self):
        return self.name


def normalize_title(title: str) -> str:
    """Lowercase and strip punctuation so the same role matches across sources."""
    t = title.lower()
    t = re.sub(r"\(.*?\)", " ", t)
    t = re.sub(r"[^a-z0-9+ ]", " ", t)
    t = re.sub(r"\bsr\b", "senior", t)
    t = re.sub(r"\bjr\b", "junior", t)
    return re.sub(r"\s+", " ", t).strip()


def jd_hash(text: str) -> str:
    """Hash of the job description, ignoring case and whitespace."""
    cleaned = re.sub(r"\s+", " ", text).strip().lower()
    return hashlib.sha256(cleaned.encode()).hexdigest()


class Job(TimeStamped):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="jobs")
    external_id = models.CharField(max_length=200, blank=True, help_text="ID on the source.")
    title = models.CharField(max_length=300)
    title_normalized = models.CharField(max_length=300, db_index=True, editable=False)
    location = models.CharField(max_length=300, blank=True)
    remote = models.BooleanField(null=True, blank=True)
    exp_min = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Years.")
    exp_max = models.PositiveSmallIntegerField(null=True, blank=True, help_text="Years.")
    salary_min_lpa = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    salary_max_lpa = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    jd_text = models.TextField(blank=True)
    jd_hash = models.CharField(max_length=64, db_index=True, editable=False)
    url = models.URLField(max_length=1000)
    sources = models.JSONField(default=list, blank=True, help_text="Every source it was seen on.")
    first_seen = models.DateTimeField(default=timezone.now)
    last_seen = models.DateTimeField(default=timezone.now)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-first_seen"]
        indexes = [models.Index(fields=["company", "title_normalized", "jd_hash"])]

    def __str__(self):
        return f"{self.title} @ {self.company}"

    def save(self, *args, **kwargs):
        self.title_normalized = normalize_title(self.title)
        self.jd_hash = jd_hash(self.jd_text)
        super().save(*args, **kwargs)

    @property
    def is_open(self) -> bool:
        return self.closed_at is None

    def add_source(self, source: str) -> None:
        if source not in self.sources:
            self.sources = [*self.sources, source]


class InvalidTransition(Exception):
    pass


class Application(TimeStamped):
    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        DRAFTED = "drafted", "Drafted"
        APPROVED = "approved", "Approved"
        SUBMITTED = "submitted", "Submitted"
        ACKNOWLEDGED = "acknowledged", "Acknowledged"
        INTERVIEW = "interview", "Interview"
        OFFER = "offer", "Offer"
        SKIPPED = "skipped", "Skipped"
        NEEDS_HUMAN = "needs_human", "Needs human"
        REJECTED = "rejected", "Rejected"
        NO_RESPONSE = "no_response", "No response"

    class Mode(models.TextChoices):
        REVIEW = "review", "Review"
        AUTO = "auto", "Auto"

    class Agent(models.TextChoices):
        """Where the form is in the browser helper (`bin/apply --mode serve`)."""

        IDLE = "", "-"
        REQUESTED = "requested", "Waiting for the browser helper"
        AUTO = "auto", "Queued to apply automatically"
        FILLING = "filling", "Filling the form"
        OPEN = "open", "Ready in the browser: finish and submit"
        FAILED = "failed", "Could not fill"

    job = models.OneToOneField(Job, on_delete=models.CASCADE, related_name="application")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.QUEUED)
    mode = models.CharField(max_length=10, choices=Mode.choices, default=Mode.REVIEW)
    resume_variant = models.CharField(max_length=50, blank=True)
    answers = models.JSONField(default=dict, blank=True)
    screenshot_path = models.CharField(max_length=500, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    last_reply_at = models.DateTimeField(null=True, blank=True)
    agent_state = models.CharField(max_length=10, choices=Agent.choices, blank=True, default="")
    agent_note = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.job} [{self.status}]"

    @property
    def agent_label(self) -> str:
        waiting = self.agent_state in ("requested", "auto") and self.agent_note.startswith("Wait")
        return "Paused by a limit" if waiting else self.get_agent_state_display()

    def set_agent(self, state: str, note: str = ""):
        self.agent_state, self.agent_note = state, note[:300]
        self.save(update_fields=["agent_state", "agent_note", "updated_at"])

    def can_move_to(self, to_status: str) -> bool:
        return to_status in ALLOWED_TRANSITIONS[self.status]

    @transaction.atomic
    def move_to(self, to_status: str, note: str = "") -> "ApplicationEvent":
        """Change status, enforcing the allowed transitions, and log the change."""
        if not self.can_move_to(to_status):
            raise InvalidTransition(f"{self.status} -> {to_status} is not allowed")
        from_status = self.status
        self.status = to_status
        if to_status == Application.Status.SUBMITTED and self.submitted_at is None:
            self.submitted_at = timezone.now()
        self.save(update_fields=["status", "submitted_at", "updated_at"])
        return ApplicationEvent.objects.create(
            application=self, from_status=from_status, to_status=to_status, note=note
        )


_S = Application.Status
# Status flow from the HLD. Skipped, rejected and offer are final.
# queued -> approved is allowed for jobs approved in review before drafting exists (phase 2).
ALLOWED_TRANSITIONS = {
    _S.QUEUED: {_S.DRAFTED, _S.APPROVED, _S.SKIPPED},
    _S.DRAFTED: {_S.DRAFTED, _S.APPROVED, _S.SKIPPED},
    _S.APPROVED: {_S.SUBMITTED, _S.NEEDS_HUMAN, _S.SKIPPED},
    _S.NEEDS_HUMAN: {_S.APPROVED, _S.SUBMITTED, _S.SKIPPED},
    _S.SUBMITTED: {_S.ACKNOWLEDGED, _S.INTERVIEW, _S.REJECTED, _S.NO_RESPONSE},
    _S.ACKNOWLEDGED: {_S.INTERVIEW, _S.REJECTED, _S.NO_RESPONSE},
    _S.NO_RESPONSE: {_S.ACKNOWLEDGED, _S.INTERVIEW, _S.REJECTED},
    _S.INTERVIEW: {_S.OFFER, _S.REJECTED},
    _S.OFFER: set(),
    _S.SKIPPED: set(),
    _S.REJECTED: set(),
}


class ApplicationEvent(models.Model):
    application = models.ForeignKey(Application, on_delete=models.CASCADE, related_name="events")
    from_status = models.CharField(max_length=20, choices=Application.Status.choices)
    to_status = models.CharField(max_length=20, choices=Application.Status.choices)
    note = models.TextField(blank=True)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-at"]

    def __str__(self):
        return f"{self.from_status} -> {self.to_status}"


class AlertEmail(models.Model):
    """A job-alert email that was read, so it is read only once."""

    message_id = models.CharField(max_length=300, unique=True)
    site = models.CharField(max_length=20, db_index=True)
    subject = models.CharField(max_length=300, blank=True)
    received_at = models.DateTimeField()
    counts = models.JSONField(default=dict, blank=True)
    problem = models.CharField(max_length=200, blank=True)
    read_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-received_at"]

    def __str__(self):
        return self.subject


class PipelineRun(models.Model):
    class Result(models.TextChoices):
        RUNNING = "running", "Running"
        OK = "ok", "OK"
        FAILED = "failed", "Failed"

    stage = models.CharField(max_length=50, db_index=True)
    result = models.CharField(max_length=10, choices=Result.choices, default=Result.RUNNING)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    counts = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"{self.stage} [{self.result}]"

    @property
    def duration_seconds(self) -> float | None:
        if self.finished_at is None:
            return None
        return (self.finished_at - self.started_at).total_seconds()
