from datetime import timedelta

import pytest
from django.utils import timezone

from apply.answers import AnswerBook, looks_like_open_question
from apply.limits import blocked_reason
from apply.platforms import application_url
from core.models import Application, Company, Job
from matching.models import Answer


def book():
    rows = [
        Answer(key="first_name", label="First name", answer="Test", patterns=["^first name"]),
        Answer(key="notice", label="Notice", answer="30 days", patterns=["notice period"]),
        Answer(key="ref", label="Referee", answer="", patterns=["referee"]),
        Answer(key="years_experience", label="Years", answer="2", patterns=["how many years"]),
        Answer(key="past_employers", label="Past", answer="Acme Corp; Globex", patterns=[]),
    ]
    return AnswerBook(rows, home="pune, india")


def test_bank_match_in_order_and_empty_means_unknown():
    b = book()
    assert b.resolve("First Name*", "X", True).value == "Test"
    assert b.resolve("What is your notice period?", "X", True).source == "bank:notice"
    ref = b.resolve("Name of a referee", "X", True)
    assert ref.value == "" and ref.source == "bank:ref"
    assert b.resolve("Favourite colour", "X", True) is None


def test_based_in_rule():
    b = book()
    assert b.resolve("Are you currently based in Bangalore?*", "X", True).value == "No"
    assert b.resolve("Are you located in Pune or Mumbai?", "X", True).value == "Yes"


def test_worked_here_rule():
    b = book()
    assert b.resolve("Have you previously worked at Acme?", "Acme Corp", True).value == "Yes"
    assert b.resolve("Have you previously worked at GitLab?", "GitLab", True).value == "No"


def test_sponsorship_and_authorization_depend_on_job_country():
    b = book()
    visa = "Will you require visa sponsorship?"
    assert b.resolve(visa, "X", True).value == "No"
    assert b.resolve(visa, "X", False).value == "Yes"
    remain = "Will you require sponsorship for a visa to remain in your current location?"
    assert b.resolve(remain, "X", False).value == "No"
    auth = "Are you legally authorized to work in the country in which you are applying?"
    assert b.resolve(auth, "X", True).value == "Yes"
    assert b.resolve(auth, "X", False).value == "No"


def test_min_years_rule():
    b = book()
    assert b.resolve("Do you have more than 3+ years of experience?", "X", True).value == "No"
    assert b.resolve("Do you have at least 2 years of experience?", "X", True).value == "Yes"
    assert b.resolve("Do you have more than 2 years of experience?", "X", True).value == "No"


def test_open_question():
    assert looks_like_open_question("Why do you want to join us?")
    assert not looks_like_open_question("LinkedIn")


@pytest.fixture
def app(db):
    company = Company.objects.create(name="Acme", platform="greenhouse", board_token="acme")
    job = Job.objects.create(company=company, external_id="123", title="AI Engineer", url="u")
    return Application.objects.create(job=job, status=Application.Status.APPROVED)


def test_application_url(app):
    assert application_url(app.job) == (
        "https://job-boards.greenhouse.io/embed/job_app?for=acme&token=123"
    )
    app.job.company.platform = "smartrecruiters"
    assert application_url(app.job) is None


def test_limits(app, settings):
    assert blocked_reason(app) is None
    settings.PIPELINE = {**settings.PIPELINE, "APPLY_KILL_SWITCH": True}
    assert "kill switch" in blocked_reason(app)
    settings.PIPELINE = {**settings.PIPELINE, "APPLY_KILL_SWITCH": False, "HOURLY_APPLY_CAP": 1}
    other = Job.objects.create(company=app.job.company, external_id="9", title="T", url="u")
    Application.objects.create(job=other, submitted_at=timezone.now() - timedelta(minutes=5))
    assert "hourly cap" in blocked_reason(app)
    settings.PIPELINE = {**settings.PIPELINE, "HOURLY_APPLY_CAP": 10}
    settings.APPLY = {**settings.APPLY, "MAX_PER_COMPANY_30D": 1}
    assert "in 30 days" in blocked_reason(app)


def test_best_option():
    from apply.forms import _best_option

    assert _best_option(["Yes", "No"], "No") == "No"
    rubrik = ["I am currently an employee", "I have never been employed by Rubrik"]
    assert _best_option(rubrik, "No") == "I have never been employed by Rubrik"
    assert _best_option(["I do know", "Maybe"], "No") is None
    cities = ["Punewadi, Maharashtra, India", "Pune, Maharashtra, India"]
    assert _best_option(cities, "Pune, India") == "Pune, Maharashtra, India"
    eeo = ["Male", "Female", "Decline to self-identify"]
    assert _best_option(eeo, "Prefer not to say") == "Decline to self-identify"
