import pytest

from core.models import (
    Application,
    Company,
    InvalidTransition,
    Job,
    jd_hash,
    normalize_title,
)

S = Application.Status


@pytest.fixture
def job(db):
    company = Company.objects.create(name="Acme", platform="greenhouse", board_token="acme")
    return Job.objects.create(
        company=company,
        title="Sr. AI Engineer (Python)",
        jd_text="Build  RAG pipelines\nwith Python.",
        url="https://example.com/jobs/1",
    )


def test_normalize_title_strips_noise():
    assert normalize_title("Sr. AI Engineer (Python)") == "senior ai engineer"
    assert normalize_title("Backend Engineer - Python") == "backend engineer python"


def test_jd_hash_ignores_case_and_whitespace():
    assert jd_hash("Build RAG\n pipelines") == jd_hash("build rag pipelines")
    assert jd_hash("a") != jd_hash("b")


def test_job_save_sets_dedupe_fields(job):
    assert job.title_normalized == "senior ai engineer"
    assert job.jd_hash == jd_hash("build rag pipelines with python.")
    assert job.is_open


def test_add_source_is_idempotent(job):
    job.add_source("greenhouse")
    job.add_source("greenhouse")
    job.add_source("linkedin_alert")
    assert job.sources == ["greenhouse", "linkedin_alert"]


def test_company_board_token_unique_per_platform(db):
    Company.objects.create(name="A", platform="lever", board_token="x")
    Company.objects.create(name="B", platform="greenhouse", board_token="x")
    Company.objects.create(name="C", platform="other")
    Company.objects.create(name="D", platform="other")  # blank tokens may repeat
    with pytest.raises(Exception):  # noqa: B017 - IntegrityError differs by backend wrapper
        Company.objects.create(name="E", platform="lever", board_token="x")


def test_happy_path_logs_every_move(job):
    app = Application.objects.create(job=job)
    for status in [S.DRAFTED, S.APPROVED, S.SUBMITTED, S.INTERVIEW, S.OFFER]:
        app.move_to(status)
    app.refresh_from_db()
    assert app.status == S.OFFER
    assert app.submitted_at is not None
    assert app.events.count() == 5
    assert app.events.first().to_status == S.OFFER


def test_invalid_move_is_refused(job):
    app = Application.objects.create(job=job)
    with pytest.raises(InvalidTransition):
        app.move_to(S.SUBMITTED)  # must be drafted and approved first
    assert app.events.count() == 0


def test_final_states_have_no_exits(job):
    app = Application.objects.create(job=job)
    app.move_to(S.SKIPPED)
    with pytest.raises(InvalidTransition):
        app.move_to(S.DRAFTED)


def test_needs_human_can_return_to_submitted(job):
    app = Application.objects.create(job=job)
    app.move_to(S.DRAFTED)
    app.move_to(S.APPROVED)
    app.move_to(S.NEEDS_HUMAN, note="CAPTCHA")
    app.move_to(S.SUBMITTED, note="Submitted by hand")
    assert app.status == S.SUBMITTED
