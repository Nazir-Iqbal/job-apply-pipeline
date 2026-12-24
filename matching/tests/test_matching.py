import json
from decimal import Decimal

import pytest
from django.core.management import call_command

from core.models import Application, Company, Job
from llm.base import LLMError, RateLimited, ScoreResult
from matching import review
from matching.models import Answer, CandidateProfile, JobScore, ResumeVariant
from matching.rules import evaluate
from matching.scoring import review_queryset, run_scoring


def make_job(company, title, **kw):
    return Job.objects.create(company=company, title=title, url=f"https://x/{title}", **kw)


@pytest.fixture
def company(db):
    return Company.objects.create(name="Acme", platform="lever", board_token="acme")


@pytest.mark.parametrize(
    ("title", "fields", "passed"),
    [
        ("AI Engineer", {}, True),
        ("Backend Engineer, Python", {"exp_min": 2, "exp_max": 4}, True),
        ("Software Engineer", {"exp_min": 3}, True),
        ("Senior Software Engineer", {"exp_min": 5}, False),
        ("Staff ML Engineer", {}, False),
        ("Engineering Manager, Platform", {}, False),
        ("Solutions Engineer, AI", {}, False),
        ("iOS Engineer", {}, False),
        ("Account Executive, AI Sales", {}, False),
        ("Backend Engineer", {"salary_max_lpa": Decimal("8")}, False),
        ("Backend Engineer", {"exp_min": 0, "exp_max": 1}, False),
        ("Senior Backend Engineer (Python)", {}, False),
        ("Backend Engineer (Go), Workflow Engine", {}, False),
        ("Backend Engineer (Python/Go)", {}, True),
        ("Ruby on Rails Developer", {}, False),
        ("Go-to-market Engineer", {}, False),
    ],
)
def test_rules(company, title, fields, passed):
    ok, reasons = evaluate(make_job(company, title, **fields))
    assert ok is passed, reasons


@pytest.fixture
def profile(db):
    CandidateProfile.objects.create(data={"_note": "private", "headline": "Python AI engineer"})
    for key, default in [("ai_engineer", True), ("backend_engineer", False)]:
        ResumeVariant.objects.create(
            key=key, title=key, focus=key, pdf_path=f"resumes/{key}.pdf", is_default=default
        )


class FakeLLM:
    name = "fake"

    def __init__(self, scores, fail_on=()):
        self.scores, self.fail_on, self.seen = scores, fail_on, []

    def score_job(self, job, profile, variants, default):
        assert "_note" not in profile  # private notes never reach the LLM
        self.seen.append(job.title)
        if job.title in self.fail_on:
            raise self.fail_on[job.title]
        return ScoreResult(
            score=self.scores[job.title],
            verdict="apply",
            role_type="ai_engineer",
            resume_variant="backend_engineer",
            reasons=["fits"],
            red_flags=[],
            model="fake",
        )


def fake_similarity(query, docs):
    # Titles carry their own similarity so tests control the ranking.
    return [float(d.split("|")[1].split()[0]) if "|" in d else 0.9 for d in docs]


def test_full_scoring_run(company, profile, settings):
    settings.SCORING = {**settings.SCORING, "MIN_SIMILARITY": 0.5, "REVIEW_MIN_SCORE": 60}
    make_job(company, "AI Engineer |0.9")
    make_job(company, "Backend Engineer |0.7")
    make_job(company, "Python Developer |0.3")  # below the similarity floor
    make_job(company, "Staff Engineer |0.99")  # dropped by rules
    llm = FakeLLM({"AI Engineer |0.9": 85, "Backend Engineer |0.7": 40})

    counts = run_scoring(llm=llm, similarity_fn=fake_similarity, cap=10)

    assert counts["rule_pass"] == 3 and counts["rule_drop"] == 1
    assert counts["embedded"] == 3
    assert llm.seen == ["AI Engineer |0.9", "Backend Engineer |0.7"]  # best similarity first
    assert counts["llm_scored"] == 2 and counts["llm_backlog"] == 0
    assert counts["review_queue"] == 1
    top = review_queryset().get()
    assert top.job.title == "AI Engineer |0.9" and top.resume_variant.key == "backend_engineer"

    # A second run scores nothing again.
    again = run_scoring(llm=FakeLLM({}), similarity_fn=fake_similarity, cap=10)
    assert again.get("llm_scored", 0) == 0 and again.get("rule_pass", 0) == 0


def test_cap_and_rate_limit_leave_a_backlog(company, profile):
    for sim in ("0.9", "0.8", "0.7"):
        make_job(company, f"AI Engineer |{sim}")
    llm = FakeLLM({"AI Engineer |0.9": 70}, fail_on={"AI Engineer |0.8": RateLimited("quota")})
    counts = run_scoring(llm=llm, similarity_fn=fake_similarity, cap=10)
    assert counts["llm_scored"] == 1 and counts["rate_limited"] == 1
    assert counts["llm_backlog"] == 2  # picked up by the next run


def test_llm_error_is_recorded_and_run_continues(company, profile):
    make_job(company, "AI Engineer A |0.9")
    make_job(company, "AI Engineer B |0.8")
    llm = FakeLLM({"AI Engineer B |0.8": 75}, fail_on={"AI Engineer A |0.9": LLMError("bad")})
    counts = run_scoring(llm=llm, similarity_fn=fake_similarity, cap=10)
    assert counts["llm_errors"] == 1 and counts["llm_scored"] == 1
    assert JobScore.objects.get(job__title="AI Engineer A |0.9").llm_error == "bad"


def test_review_actions(company, profile):
    other = Company.objects.create(name="Beta", platform="ashby", board_token="beta")
    jobs = [
        make_job(company, "AI Engineer 1"),
        make_job(company, "AI Engineer 2"),
        make_job(other, "AI Engineer 3"),
    ]
    variant = ResumeVariant.objects.get(key="ai_engineer")
    for j in jobs:
        JobScore.objects.create(
            job=j, rule_pass=True, similarity=0.9, llm_score=80, resume_variant=variant
        )
    assert review_queryset().count() == 3

    assert review.approve(JobScore.objects.filter(job=jobs[0])) == 1
    app = Application.objects.get(job=jobs[0])
    assert app.status == "approved" and app.resume_variant == "ai_engineer"
    assert review.approve(JobScore.objects.filter(job=jobs[0])) == 0  # no double decision

    assert review.block_companies(JobScore.objects.filter(job=jobs[2])) == 1
    assert Company.objects.get(name="Beta").blocked
    assert Application.objects.get(job=jobs[2]).status == "skipped"
    assert list(review_queryset().values_list("job__title", flat=True)) == ["AI Engineer 2"]


def test_load_profile(db, tmp_path, settings):
    settings.BASE_DIR = tmp_path
    (tmp_path / "profile.json").write_text(json.dumps({"headline": "h"}))
    (tmp_path / "answers.json").write_text(
        json.dumps(
            {
                "answers": [
                    {
                        "key": "notice_period",
                        "label": "Notice",
                        "answer": "30 days",
                        "patterns": ["notice"],
                    },
                    {
                        "key": "current_ctc",
                        "label": "Current salary",
                        "answer": "",
                        "patterns": ["ctc"],
                    },
                ]
            }
        )
    )
    for name in ["AI_Engineer", "Backend_Engineer"]:
        (tmp_path / f"Nazir_Iqbal_Resume_{name}.pdf").write_bytes(b"%PDF")

    call_command("load_profile", dir=str(tmp_path))
    call_command("load_profile", dir=str(tmp_path))  # idempotent

    assert CandidateProfile.load() == {"headline": "h"}
    assert Answer.objects.count() == 2
    assert list(ResumeVariant.objects.values_list("key", "is_default")) == [
        ("ai_engineer", True),
        ("backend_engineer", False),
    ]


def test_queue_puts_india_first_and_caps_each_company(company, profile, settings):
    settings.SCORING = {
        **settings.SCORING,
        "MIN_SIMILARITY": 0.5,
        "PER_COMPANY_PER_RUN": 2,
    }
    other = Company.objects.create(name="Beta", platform="ashby", board_token="beta")
    for i in range(4):  # four near-identical postings from one company
        make_job(company, f"Backend Engineer {i} |0.80", location="Remote, Poland")
    make_job(other, "AI Engineer |0.77", location="Bengaluru, India")
    make_job(other, "Python Developer |0.79", location="London")
    llm = FakeLLM(
        dict.fromkeys([f"Backend Engineer {i} |0.80" for i in range(4)], 50)
        | {"AI Engineer |0.77": 80, "Python Developer |0.79": 60}
    )

    run_scoring(llm=llm, similarity_fn=fake_similarity, cap=10)

    assert llm.seen[0] == "AI Engineer |0.77"  # India first despite lower similarity
    assert sum(t.startswith("Backend") for t in llm.seen) == 2  # per-company cap
    assert len(llm.seen) == 4


def test_rule_changes_apply_to_the_backlog(company, profile, settings):
    make_job(company, "Senior AI Engineer |0.9")
    JobScore.objects.create(job=Job.objects.get(), rule_pass=True, similarity=0.9)
    counts = run_scoring(llm=FakeLLM({}), similarity_fn=fake_similarity, cap=10)
    assert counts["rule_recheck_drop"] == 1
    assert not JobScore.objects.get().rule_pass


def test_review_puts_india_first_and_asks_more_of_jobs_abroad(company, settings):
    settings.SCORING = {**settings.SCORING, "REVIEW_MIN_SCORE": 60, "ABROAD_MIN_SCORE": 75}
    for title, location, score in (
        ("Indiana", "Indianapolis, Indiana", 70),
        ("London", "London", 90),
        ("Pune", "Pune, Maharashtra", 62),
        ("Apac", "Remote, APAC", 65),
        ("Delhi low", "Delhi, India", 50),
    ):
        job = make_job(company, title, location=location)
        JobScore.objects.create(job=job, rule_pass=True, llm_score=score)
    assert [s.job.title for s in review_queryset()] == ["Apac", "Pune", "London"]


def test_devops_counts_only_in_india(company):
    assert evaluate(make_job(company, "DevOps Engineer", location="Pune, India"))[0]
    assert not evaluate(make_job(company, "DevOps Engineer 2", location="Berlin"))[0]
