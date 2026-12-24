"""End-to-end form filling against a fake application page served by Playwright routing,
so nothing leaves the machine."""

import pytest
from django.db import connections
from playwright.sync_api import sync_playwright

from apply.answers import AnswerBook
from apply.runner import process, serve_once
from core.models import Application, Company, Job
from llm.base import DraftResult
from matching.models import Answer, LearnedAnswer, ResumeVariant

FORM = """
<html><body>
<form id="f" onsubmit="event.preventDefault();
  document.body.innerHTML = '<h1>Thank you for applying!</h1>';">
  <label for="first_name">First Name*</label><input id="first_name" required>
  <label for="email">Email*</label><input id="email" type="email" required>
  <label for="q1">Are you currently based in Bangalore?*</label>
  <select id="q1" required>
    <option value=""></option><option>Yes</option><option>No</option>
  </select>
  <label for="q2">Why do you want to work at Acme?*</label><textarea id="q2" required></textarea>
  <label for="q3">Name of a referee*</label><input id="q3" required>
  <label for="q4">Tell us about a hard problem you solved</label><textarea id="q4"></textarea>
  <label for="resume">Resume/CV*</label><input id="resume" type="file">
  <button type="submit">Submit application</button>
</form></body></html>
"""


class FakeDrafter:
    def __init__(self):
        self.questions = []

    def draft_answer(self, question, job, profile):
        self.questions.append(question)
        return DraftResult(answer="I build RAG systems in Python.", answerable=True, model="fake")


@pytest.fixture
def setup(transactional_db, tmp_path, settings):
    # The code under Playwright gets its own database connection, so data must be committed.
    settings.APPLY = {**settings.APPLY, "SCREENSHOT_DIR": tmp_path, "SUCCESS_WAIT_SECONDS": 5}
    pdf = tmp_path / "resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    ResumeVariant.objects.create(
        key="ai_engineer", title="AI", focus="ai", pdf_path=str(pdf), is_default=True
    )
    Answer.objects.create(key="first_name", label="F", answer="Test", patterns=["^first name"])
    Answer.objects.create(key="email", label="E", answer="t@example.com", patterns=["^email"])
    Answer.objects.create(key="ref", label="R", answer="", patterns=["referee"])
    company = Company.objects.create(name="Acme", platform="greenhouse", board_token="acme")
    job = Job.objects.create(company=company, external_id="1", title="AI Engineer", url="u")
    return Application.objects.create(
        job=job, status=Application.Status.APPROVED, resume_variant="ai_engineer"
    )


def run_one(app, mode):
    drafter = FakeDrafter()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context()
        ctx.route(
            "https://job-boards.greenhouse.io/**",
            lambda r: r.fulfill(body=FORM, content_type="text/html"),
        )
        outcome = process(ctx, app, mode, AnswerBook(), drafter, {"name": "x"})
        browser.close()
        connections.close_all()
    app.refresh_from_db()
    return outcome, drafter


def test_dry_run_fills_and_leaves_status(setup):
    outcome, drafter = run_one(setup, "dry-run")
    assert outcome.startswith("dry run")
    assert "referee" in outcome.lower()  # empty bank answer is left for Nazir
    assert setup.status == Application.Status.APPROVED
    answers = setup.answers
    assert answers["First Name*"]["value"] == "Test"
    assert answers["Are you currently based in Bangalore?*"]["value"] == "No"
    assert answers["Resume/CV*"]["value"] == "resume.pdf"
    assert answers["Why do you want to work at Acme?*"]["source"] == "draft"
    assert drafter.questions == [  # optional free-text questions are drafted too
        "Why do you want to work at Acme?*",
        "Tell us about a hard problem you solved",
    ]
    assert setup.screenshot_path


def test_auto_hands_over_when_answer_missing(setup):
    outcome, _ = run_one(setup, "auto")
    assert outcome == "needs you: unanswered required questions"
    assert setup.status == Application.Status.NEEDS_HUMAN


def test_auto_submits_when_complete(setup):
    Answer.objects.filter(key="ref").update(answer="Not listed")
    outcome, _ = run_one(setup, "auto")
    assert outcome == "submitted (auto)"
    assert setup.status == Application.Status.SUBMITTED
    assert setup.submitted_at is not None


def test_review_tab_closed_is_handed_over(setup, monkeypatch):
    def close_tab(page):  # Nazir closes the tab instead of pressing Submit
        page.close()
        return False

    monkeypatch.setattr("apply.forms.submitted", close_tab)
    outcome, _ = run_one(setup, "review")
    assert outcome == "needs you: tab closed in review"
    assert setup.status == Application.Status.NEEDS_HUMAN


def test_serve_fills_requested_form_and_sees_submit(setup):
    setup.set_agent(Application.Agent.REQUESTED)
    Answer.objects.filter(key="ref").update(answer="Not listed")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context()
        ctx.route(
            "https://job-boards.greenhouse.io/**",
            lambda r: r.fulfill(body=FORM, content_type="text/html"),
        )
        tabs = {}
        lines = serve_once(ctx, tabs, AnswerBook(), FakeDrafter(), {"name": "x"})
        setup.refresh_from_db()
        assert setup.agent_state == "open" and setup.pk in tabs
        assert "filled" in lines[0]

        tabs[setup.pk].page.get_by_role(
            "button", name="Submit application"
        ).click()  # Nazir submits
        lines = serve_once(ctx, tabs, AnswerBook(), FakeDrafter(), {"name": "x"})
        browser.close()
        connections.close_all()
    setup.refresh_from_db()
    assert setup.status == Application.Status.SUBMITTED and setup.agent_state == ""
    assert tabs == {} and "submitted" in lines[0]


def run_serve(app, auto=True):
    app.set_agent(Application.Agent.AUTO if auto else Application.Agent.REQUESTED)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context()
        ctx.route(
            "https://job-boards.greenhouse.io/**",
            lambda r: r.fulfill(body=FORM, content_type="text/html"),
        )
        tabs = {}
        lines = serve_once(ctx, tabs, AnswerBook(), FakeDrafter(), {"name": "x"})
        browser.close()
        connections.close_all()
    app.refresh_from_db()
    return lines, tabs


def test_serve_auto_submits_complete_form(setup):
    Answer.objects.filter(key="ref").update(answer="Not listed")
    lines, tabs = run_serve(setup)
    assert setup.status == Application.Status.SUBMITTED and setup.agent_state == ""
    assert tabs == {} and "submitted automatically" in lines[0]


def test_serve_auto_hands_over_unanswered_form(setup):
    lines, tabs = run_serve(setup)  # the referee question has no answer
    assert setup.status == Application.Status.NEEDS_HUMAN
    assert setup.agent_state == "open" and "referee" in setup.agent_note.lower()
    assert setup.pk in tabs  # left open for Nazir to finish


def test_serve_learns_answers_nazir_gives(setup):
    setup.set_agent(Application.Agent.REQUESTED)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context()
        ctx.route(
            "https://job-boards.greenhouse.io/**",
            lambda r: r.fulfill(body=FORM, content_type="text/html"),
        )
        tabs, book = {}, AnswerBook()
        serve_once(ctx, tabs, book, FakeDrafter(), {"name": "x"})
        page = tabs[setup.pk].page
        page.fill("#q3", "Jane Doe")  # the question the pipeline couldn't answer
        page.fill("#q4", "Scaled our auth platform.")  # Nazir rewrites a draft
        serve_once(ctx, tabs, book, FakeDrafter(), {"name": "x"})  # notes what he typed
        page.get_by_role("button", name="Submit application").click()
        lines = serve_once(ctx, tabs, book, FakeDrafter(), {"name": "x"})
        browser.close()
        connections.close_all()

    assert "learned 3 answer(s)" in lines[0]  # his two answers and the draft he kept
    referee = LearnedAnswer.objects.get(question="name of a referee")
    assert (referee.answer, referee.open_question, referee.company) == ("Jane Doe", False, "Acme")
    setup.refresh_from_db()
    assert setup.answers["Name of a referee*"] == {"value": "Jane Doe", "source": "you"}

    book = AnswerBook()  # next time: short answers reused anywhere, free text only at Acme
    assert book.resolve("Name of a referee *", "Globex", True).value == "Jane Doe"
    hard = "Tell us about a hard problem you solved"
    assert book.resolve(hard, "Acme", True).value == "Scaled our auth platform."
    assert book.resolve(hard, "Globex", True) is None
    assert book.earlier_answer(hard) == "Scaled our auth platform."  # given to the drafter


SPAM_FORM = FORM.replace(
    "Thank you for applying!",
    "We could not submit your application. It was flagged as possible spam.",
)


def test_serve_auto_stops_on_a_platform_after_a_spam_flag(setup):
    Answer.objects.filter(key="ref").update(answer="Not listed")
    second = Application.objects.create(
        job=Job.objects.create(company=setup.job.company, external_id="2", title="T", url="u"),
        status=Application.Status.APPROVED,
        resume_variant="ai_engineer",
    )
    for app in (setup, second):
        app.set_agent(Application.Agent.AUTO)
    flagged = set()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context()
        ctx.route(
            "https://job-boards.greenhouse.io/**",
            lambda r: r.fulfill(body=SPAM_FORM, content_type="text/html"),
        )
        tabs = {}
        serve_once(ctx, tabs, AnswerBook(), FakeDrafter(), {"name": "x"}, flagged)
        browser.close()
        connections.close_all()
    setup.refresh_from_db()
    second.refresh_from_db()
    assert flagged == {"Greenhouse"}
    assert tabs == {}  # nothing left open: those are sent from the everyday Chrome
    assert setup.status == second.status == Application.Status.NEEDS_HUMAN  # nothing sent
    notes = sorted(a.agent_note for a in (setup, second))  # either may go first
    assert notes[0].startswith("Greenhouse flagged this as possible spam")
    assert notes[1].startswith("Not submitted: Greenhouse flagged an earlier")


CODE_FORM = (
    FORM.replace(
        """<form id="f" onsubmit="event.preventDefault();
  document.body.innerHTML = '<h1>Thank you for applying!</h1>';">""",
        """<form id="f" onsubmit="event.preventDefault(); step(this);">""",
    )
    + """
<script>
  function step(form) {  // like Greenhouse: the first Submit asks for the emailed code
    const box = document.getElementById("security-code");
    if (!box) {
      form.insertAdjacentHTML("afterbegin",
        '<label for="security-code">Security code</label><input id="security-code">');
    } else if (box.value === "46650814") {
      document.body.innerHTML = "<h1>Thank you for applying!</h1>";
    }
  }
</script>
"""
)


def test_serve_auto_enters_the_emailed_code(setup, monkeypatch):
    Answer.objects.filter(key="ref").update(answer="Not listed")
    asked = []
    monkeypatch.setattr(
        "apply.email_codes.fetch_code",
        lambda company, since, wait_seconds: asked.append(company) or "46650814",
    )
    setup.set_agent(Application.Agent.AUTO)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context()
        ctx.route(
            "https://job-boards.greenhouse.io/**",
            lambda r: r.fulfill(body=CODE_FORM, content_type="text/html"),
        )
        lines = serve_once(ctx, {}, AnswerBook(), FakeDrafter(), {"name": "x"})
        browser.close()
        connections.close_all()
    setup.refresh_from_db()
    assert asked == ["Acme"]
    assert setup.status == Application.Status.SUBMITTED
    assert any("entered the security code" in line for line in lines)
