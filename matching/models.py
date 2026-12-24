"""Phase 2 tables: the candidate profile, resume versions, standard answers and job scores.

Profile, resumes and answers are loaded from the private, gitignored resumes/ folder with
`manage.py load_profile`; they only live in the local database.
"""

from django.db import models

from core.models import Job


class ProfileMissing(Exception):
    pass


class CandidateProfile(models.Model):
    """Single row: the profile sent to the LLM for scoring (no contact details)."""

    data = models.JSONField()
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return "Candidate profile"

    @classmethod
    def load(cls) -> dict:
        row = cls.objects.first()
        if row is None:
            raise ProfileMissing("No candidate profile; run `manage.py load_profile`")
        return {k: v for k, v in row.data.items() if not k.startswith("_")}


class ResumeVariant(models.Model):
    key = models.SlugField(unique=True)
    title = models.CharField(max_length=100)
    focus = models.CharField(max_length=300, help_text="What kind of role this version targets.")
    pdf_path = models.CharField(max_length=500)
    is_default = models.BooleanField(default=False)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["-is_default", "key"]

    def __str__(self):
        return self.title


class Answer(models.Model):
    """Answer bank: standard answers to application-form questions."""

    key = models.SlugField(unique=True)
    label = models.CharField(max_length=100)
    answer = models.TextField(blank=True, help_text="Empty = hand the form to Nazir.")
    patterns = models.JSONField(default=list, help_text="Question phrases this answer matches.")
    position = models.PositiveSmallIntegerField(
        default=0, help_text="Checked in this order, so specific patterns come first."
    )

    class Meta:
        ordering = ["position", "key"]

    def __str__(self):
        return self.label


class LearnedAnswer(models.Model):
    """Answers Nazir gave on forms himself (typed, or a draft he kept), saved when the application
    went through, so the same question is answered next time."""

    question = models.CharField(max_length=300, unique=True, help_text="Normalized label.")
    label = models.CharField(max_length=300)
    answer = models.TextField()
    company = models.CharField(max_length=200, blank=True, help_text="Where it was answered.")
    open_question = models.BooleanField(
        default=False,
        help_text="Free text: reused as written only for the same company; elsewhere the "
        "LLM drafts a new answer from it.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return self.label


class JobScore(models.Model):
    """Why a job was kept or dropped: rule filter, embedding similarity, then LLM score."""

    job = models.OneToOneField(Job, on_delete=models.CASCADE, related_name="score")
    rule_pass = models.BooleanField()
    rule_reasons = models.JSONField(default=list, blank=True)
    similarity = models.FloatField(null=True, blank=True)
    llm_score = models.PositiveSmallIntegerField(null=True, blank=True, db_index=True)
    verdict = models.CharField(max_length=10, blank=True)
    role_type = models.CharField(max_length=20, blank=True)
    reasons = models.JSONField(default=list, blank=True)
    red_flags = models.JSONField(default=list, blank=True)
    resume_variant = models.ForeignKey(
        ResumeVariant, null=True, blank=True, on_delete=models.SET_NULL
    )
    model = models.CharField(max_length=100, blank=True)
    prompt_version = models.CharField(max_length=50, blank=True)
    tokens_in = models.PositiveIntegerField(null=True, blank=True)
    tokens_out = models.PositiveIntegerField(null=True, blank=True)
    llm_error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    scored_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-llm_score", "-similarity"]

    def __str__(self):
        return f"{self.job} [{self.llm_score if self.llm_score is not None else '-'}]"


class ReviewItem(JobScore):
    """The review console: high-scoring open jobs with no decision yet."""

    class Meta:
        proxy = True
        verbose_name = "job to review"
        verbose_name_plural = "review queue"
