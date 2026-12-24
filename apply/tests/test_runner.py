"""End-to-end form filling against a fake application page served by Playwright routing,
so nothing leaves the machine."""

import pytest
from django.db import connections
from playwright.sync_api import sync_playwright

from apply.answers import AnswerBook, question_key
from apply.runner import fill_form, process, serve_once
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
    assert (
        book.earlier_answer(hard, "Globex") == "Scaled our auth platform."
    )  # given to the drafter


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


CHOICES = """
<html><body><form onsubmit="event.preventDefault();
  document.body.innerHTML = '<h1>Thank you for applying!</h1>';">
  <fieldset><label class="_required_x" for="r">Are you authorized to work where you currently
    reside? Think of the country you currently reside in.</label>
    <div><input type="radio" name="r" id="r-0"><label for="r-0">Yes </label></div>
    <div><input type="radio" name="r" id="r-1"><label for="r-1">No</label></div></fieldset>
  <fieldset><label class="_required_x" for="o">Can you work from our office?</label>
    <div><input type="radio" name="o" id="o-0" hidden><label for="o-0">Yes, daily</label></div>
    <div><input type="radio" name="o" id="o-1" hidden><label for="o-1">Not now</label></div>
  </fieldset>
  <fieldset aria-required="true"><legend>Do any of these apply? *</legend>
    <div><input type="checkbox" name="c[]" id="c[]_1"><label for="c[]_1">Resident of Russia and not
      willing to relocate</label></div>
    <div><input type="checkbox" name="c[]" id="c[]_2"><label for="c[]_2">None of the above</label>
    </div></fieldset>
  <fieldset><label class="_required_x" for="p">We process data under our Privacy Notice.</label>
    <div><input type="checkbox" name="I Acknowledge" id="p-0"><label for="p-0">I Acknowledge</label>
    </div></fieldset>
  <fieldset><label class="_x" for="k">Confidential Information</label>
    <div><input type="checkbox" name="k" id="k-0"><label for="k-0">I acknowledge and agree</label>
    </div></fieldset>
  <label for="n">Notice period</label><input id="n">
  <button type="submit">Submit application</button></form></body></html>
"""


def test_radio_and_checkbox_answers_are_filled_and_learned(setup):
    Answer.objects.create(key="relocation", label="R", answer="Yes", patterns=["relocat"])
    Answer.objects.create(
        key="privacy_ack", label="P", answer="Yes", patterns=["privacy notice", "i ack"]
    )
    Answer.objects.create(key="notice", label="N", answer="30 days", patterns=["notice period"])
    other = Company.objects.create(name="Globex", platform="greenhouse", board_token="globex")
    second = Application.objects.create(
        job=Job.objects.create(company=other, external_id="2", title="T", url="u"),
        status=Application.Status.APPROVED,
    )
    office, applies = "Can you work from our office?", "Do any of these apply? *"
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context()
        ctx.route(
            "https://job-boards.greenhouse.io/**",
            lambda r: r.fulfill(body=CHOICES, content_type="text/html"),
        )
        tabs, book = {}, AnswerBook()
        setup.set_agent(Application.Agent.REQUESTED)
        serve_once(ctx, tabs, book, FakeDrafter(), {})
        page = tabs[setup.pk].page
        assert page.is_checked("#r-0") and page.is_checked("#p-0")
        assert not page.is_checked("#k-0")  # only privacy notices are accepted for him
        assert not page.is_checked("[id='c[]_1']")  # never ticked because it says "relocate"
        setup.refresh_from_db()
        assert office in setup.agent_note and applies in setup.agent_note

        page.click("label[for='o-0']")
        page.click("[id='c[]_2']")
        page.fill("#n", "45 days")  # corrects an answer from the bank
        # Submitted before the helper looks at the tab again: nothing may be lost.
        page.get_by_role("button", name="Submit application").click()
        lines = serve_once(ctx, tabs, book, FakeDrafter(), {})
        assert "learned 3 answer(s)" in lines[0]

        second.set_agent(Application.Agent.REQUESTED)
        serve_once(ctx, tabs, AnswerBook(), FakeDrafter(), {})
        page = tabs[second.pk].page
        assert page.is_checked("#o-0") and page.is_checked("[id='c[]_2']")
        assert not page.is_checked("[id='c[]_1']")
        assert page.input_value("#n") == "45 days"
        second.refresh_from_db()
        assert second.agent_note == ""  # nothing left to answer
        browser.close()
        connections.close_all()


STUBBORN = """
<html><body><form>
  <label for="c">I consent to the demographic data surveys *</label>
  <input type="checkbox" id="c" required>
  <label for="n">Notice period</label><input id="n">
  <button type="submit">Submit application</button></form>
<script>
  // Like a form that redraws itself: the first tick is undone, and typing clears the box again.
  const c = document.getElementById("c"); let first = true;
  c.addEventListener("change", () => { if (first) { first = false; c.checked = false; } });
  document.getElementById("n").addEventListener("input", () => { c.checked = false; });
</script></body></html>
"""


def test_a_box_that_gets_unticked_is_ticked_again(setup):
    label = "I consent to the demographic data surveys *"
    LearnedAnswer.objects.create(
        question=question_key(label, "Acme"), label=label, answer="Yes", company="Acme"
    )
    Answer.objects.create(key="notice", label="N", answer="30 days", patterns=["notice period"])
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content(STUBBORN)
        result = fill_form(page, setup, AnswerBook(), None, {})
        assert page.is_checked("#c") and result.missing == []
        browser.close()
        connections.close_all()


def _serve(browser, body):
    ctx = browser.new_context()
    ctx.route(
        "https://job-boards.greenhouse.io/**",
        lambda r: r.fulfill(body=body, content_type="text/html"),
    )
    return ctx


def _another(app, external_id="2"):
    company = Company.objects.create(name="Globex", platform="greenhouse", board_token="globex")
    job = Job.objects.create(company=company, external_id=external_id, title="Backend", url="u")
    return Application.objects.create(
        job=job, status=Application.Status.APPROVED, resume_variant="ai_engineer"
    )


ASHBY_FORM = FORM.replace(
    "document.body.innerHTML = '<h1>Thank you for applying!</h1>';",
    "document.getElementById('done').innerHTML = '<div class=ashby-application-form-success-'"
    " + 'container>Your application was successfully submitted.</div>';",
).replace("<body>", "<body><p>Thanks for your interest in us!</p><div id=done></div>")


def test_a_form_that_thanks_for_the_interest_is_not_a_confirmation(setup):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx, tabs = _serve(browser, ASHBY_FORM), {}
        setup.set_agent(Application.Agent.AUTO)
        serve_once(ctx, tabs, AnswerBook(), FakeDrafter(), {})
        setup.refresh_from_db()
        assert setup.status == Application.Status.NEEDS_HUMAN and setup.pk in tabs

        page = tabs[setup.pk].page
        page.fill("#q3", "Not listed")
        page.get_by_role("button", name="Submit application").click()
        serve_once(ctx, tabs, AnswerBook(), FakeDrafter(), {})
        setup.refresh_from_db()
        assert setup.status == Application.Status.SUBMITTED
        assert page.is_closed() and len(ctx.pages) == 1  # Chrome would quit with its last tab
        browser.close()
        connections.close_all()


def test_submitted_then_closed_at_once_still_counts(setup):
    Answer.objects.filter(key="ref").delete()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx, tabs = _serve(browser, FORM), {}
        setup.set_agent(Application.Agent.REQUESTED)
        serve_once(ctx, tabs, AnswerBook(), FakeDrafter(), {})
        page = tabs[setup.pk].page
        page.fill("#q3", "Jane Doe")
        page.get_by_role("button", name="Submit application").click()
        page.wait_for_timeout(400)
        page.close()  # before the helper looks at the tab again
        serve_once(ctx, tabs, AnswerBook(), FakeDrafter(), {})
        setup.refresh_from_db()
        assert setup.status == Application.Status.SUBMITTED
        assert LearnedAnswer.objects.get(question="name of a referee").answer == "Jane Doe"
        browser.close()
        connections.close_all()


def test_confirmation_page_is_known_by_its_address(setup):
    from apply import forms

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = _serve(browser, "<p>See you soon</p>").new_page()
        page.goto("https://job-boards.greenhouse.io/embed/job_app?for=acme&token=1")
        assert not forms.submitted(page)
        page.goto("https://job-boards.greenhouse.io/embed/job_app/confirmation?for=acme&token=1")
        assert forms.submitted(page)
        browser.close()


def test_answer_on_one_form_lets_the_waiting_one_go_through(setup):
    Answer.objects.filter(key="ref").delete()
    other, drafter = _another(setup), None  # no drafts: the open questions are answered below
    for key, pattern in (("why", "why do you want"), ("hard", "hard problem")):
        Answer.objects.create(key=key, label=key, answer="Because", patterns=[pattern])
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx, tabs, book = _serve(browser, FORM), {}, AnswerBook()
        for app in (setup, other):
            app.set_agent(Application.Agent.AUTO)
        serve_once(ctx, tabs, book, drafter, {})
        assert set(tabs) == {setup.pk, other.pk}

        page = tabs[setup.pk].page
        page.fill("#q3", "Jane Doe")
        page.get_by_role("button", name="Submit application").click()
        serve_once(ctx, tabs, book, drafter, {})  # learns, and queues the other one again
        other.refresh_from_db()
        assert other.agent_state == Application.Agent.AUTO and not tabs
        serve_once(ctx, tabs, book, drafter, {})
        for app in (setup, other):
            app.refresh_from_db()
            assert app.status == Application.Status.SUBMITTED
        browser.close()
        connections.close_all()
