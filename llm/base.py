"""Provider-independent interface for every LLM task in the pipeline.

Phase 2 uses score_job. draft_answer (phase 4) and classify_email (phase 5) join this
interface when those phases are built, so providers stay swappable per task.
"""

from dataclasses import dataclass, field
from typing import Protocol


class LLMError(Exception):
    """The provider failed or returned something unusable."""


class RateLimited(LLMError):
    """Quota or rate limit hit; stop calling until the next run."""


@dataclass
class JobInput:
    title: str
    company: str
    location: str
    remote: bool | None
    exp_min: int | None
    exp_max: int | None
    jd_text: str


@dataclass
class ScoreResult:
    score: int
    verdict: str
    role_type: str
    resume_variant: str
    reasons: list[str] = field(default_factory=list)
    red_flags: list[str] = field(default_factory=list)
    model: str = ""
    tokens_in: int | None = None
    tokens_out: int | None = None


@dataclass
class DraftResult:
    answer: str
    answerable: bool
    model: str = ""


@dataclass
class AlertJob:
    """One job listed in a job-alert email. `link` is the number of its link in the email."""

    link: int
    title: str
    company: str
    location: str = ""
    experience: str = ""
    salary: str = ""
    summary: str = ""


class LLMClient(Protocol):
    name: str

    def score_job(
        self, job: JobInput, profile: dict, variants: dict[str, str], default_variant: str
    ) -> ScoreResult: ...

    def draft_answer(self, question: str, job: JobInput, profile: dict) -> DraftResult: ...

    def extract_jobs(self, text: str, site: str) -> list[AlertJob]: ...
