import pytest

from apply.answers import AnswerBook, looks_like_open_question, question_key
from apply.limits import blocked_reason
from apply.platforms import application_url
from core.models import Application, Company, Job
from matching.models import Answer, LearnedAnswer


def book_rows():
    return [
        Answer(key="first_name", label="First name", answer="Test", patterns=["^first name"]),
        Answer(key="notice", label="Notice", answer="30 days", patterns=["notice period"]),
        Answer(key="ref", label="Referee", answer="", patterns=["referee"]),
        Answer(key="years_experience", label="Years", answer="2", patterns=["how many years"]),
        Answer(key="past_employers", label="Past", answer="Acme Corp; Globex", patterns=[]),
    ]


def book():
    return AnswerBook(book_rows(), home="pune, india")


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
    assert not looks_like_open_question("If other, please specify below")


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
    assert blocked_reason(app) == ("kill switch is on", False)
    settings.PIPELINE = {**settings.PIPELINE, "APPLY_KILL_SWITCH": False, "HOURLY_APPLY_CAP": 1}

    other = Job.objects.create(company=app.job.company, external_id="9", title="T", url="u")
    by_hand = Application.objects.create(job=other, status=Application.Status.APPROVED)
    by_hand.move_to(Application.Status.SUBMITTED, note="Marked as applied on the Apply page")
    assert blocked_reason(app) is None  # applications marked by hand don't use the hourly cap

    third = Job.objects.create(company=app.job.company, external_id="8", title="T", url="u")
    sent = Application.objects.create(job=third, status=Application.Status.APPROVED)
    sent.move_to(Application.Status.SUBMITTED, note="Submitted automatically")
    blocked = blocked_reason(app)
    assert "hourly cap of 1 reached, resumes at" in blocked.reason and not blocked.hand_over

    settings.PIPELINE = {**settings.PIPELINE, "HOURLY_APPLY_CAP": 0}
    settings.APPLY = {**settings.APPLY, "MAX_PER_COMPANY_30D": 10}
    assert blocked_reason(app) is None  # 0 = no hourly limit
    settings.APPLY = {**settings.APPLY, "MAX_PER_COMPANY_30D": 2}
    blocked = blocked_reason(app)
    assert "already 2 applications to Acme" in blocked.reason and blocked.hand_over

    settings.APPLY = {**settings.APPLY, "MAX_PER_COMPANY_30D": 3}
    assert blocked_reason(app) is None
    open_form = Job.objects.create(company=app.job.company, external_id="7", title="T", url="u")
    Application.objects.create(
        job=open_form, status=Application.Status.APPROVED, agent_state="open"
    )
    assert blocked_reason(app).hand_over  # a form already open for the company counts too


def test_where_i_live_and_visa_questions():
    b = book()
    ask = lambda q, india=False: b.resolve(q, "Acme", india)  # noqa: E731
    here = "Are you authorized to work in the country you currently reside in?"
    assert ask(here).value == "Yes"
    typo = "Do you, now or in the future, require sponorship to work in the country you currently"
    assert ask(typo + " reside in?").value == "No"
    permit = (
        "Do you require a work permit, visa, or additional right to work support for the country"
    )
    assert ask(permit).value == "Yes"
    assert ask("Are you authorized to work in the US without sponsorship?").value == "No"
    assert ask("Are you authorized to work in the United States?", True).value == "No"
    assert ask("Do you currently live in Poland?").value == "No"
    assert ask("If located in the US, in what city and state do you reside?*").value == "N/A"


def test_rules_do_not_guess():
    b = book()
    ask = lambda q: b.resolve(q, "Acme", True)  # noqa: E731
    assert ask("Are you at least 18 years of age?") is None  # not about experience
    assert ask("Do you have at least 2 years of experience?").value == "Yes"
    assert ask("Do you have at least 2 years of Go experience?") is None
    assert ask("Do you have at least 5 years of Go experience?").value == "No"
    assert ask("Have you ever worked with Kubernetes?") is None
    assert b.resolve("Have you ever worked at Initech?", "Initech", True).value == "No"


def test_yes_is_not_an_answer_to_a_what_question():
    rows = [Answer(key="relocation", label="R", answer="Yes", patterns=["relocat"])]
    b = AnswerBook(rows)
    q = "What is the address you plan to work from? If you would need to relocate, say so."
    assert b.resolve(q, "Acme", False) is None
    assert b.resolve("Are you open to relocation?", "Acme", False).value == "Yes"


def test_learned_answer_beats_the_bank_and_hear_about_is_shared():
    learned = [
        LearnedAnswer(question=question_key("Notice period", "Acme"), answer="45 days"),
        LearnedAnswer(
            question=question_key("How did you hear about Acme?", "Acme"), answer="Event"
        ),
        LearnedAnswer(question=question_key("Do you use Acme?", "Acme"), answer="No"),
    ]
    b = AnswerBook(book_rows(), learned=learned)
    assert b.resolve("Notice period", "Globex", True).value == "45 days"
    assert b.resolve("How did you hear about Globex?", "Globex", True).value == "Event"
    assert b.resolve("Do you use Globex?", "Globex", True) is None


def test_yes_does_not_claim_to_live_there():
    from apply.forms import _best_option

    options = [
        "Yes, I am based in one of our office locations.",
        "While I am not currently based there, I am open to relocation.",
        "No, I am not able to work from an office.",
    ]
    assert _best_option(options, "Yes") is None  # left for Nazir
    assert _best_option(options, options[0]) == options[0]  # unless he chose it before
    assert _best_option(["Yes, I'm able to meet the hybrid schedule.", "No"], "Yes")


def test_survey_consent_is_shared_between_companies():
    ask = "I consent to {} storing my responses to the demographic data surveys."
    row = LearnedAnswer(question=question_key(ask.format("Acme"), "Acme"), answer="Yes")
    b = AnswerBook(book_rows(), learned=[row])
    assert b.resolve(ask.format("Globex"), "Globex", True).value == "Yes"


def test_years_pick_the_right_dropdown_choice():
    from apply.forms import _best_option

    plus = ["Fresher", "0-1 Years", "1+ Years", "2+ Years", "3+ Years", "12+ Years"]
    assert _best_option(plus, "2") == "2+ Years"
    assert _best_option(["0-1 years", "1-3 years", "3-5 years", "5+ years"], "2") == "1-3 years"
    assert _best_option(["Less than 2 years", "1+ years", "5+ years"], "2") == "1+ years"
    assert _best_option(["5-7 years", "8+ years"], "2") is None


def test_college_page_is_not_the_company_careers_page():
    from apply.forms import _best_option

    options = ["College Careers Page / Event", "Acme Careers Page"]
    assert _best_option(options, "Company careers page") == "Acme Careers Page"


def test_only_the_number_when_the_question_gives_the_unit():
    b = AnswerBook([Answer(key="notice", answer="30 days", patterns=["notice period"], position=0)])
    assert b.resolve("Notice Period (In Days)*", "Acme", True).value == "30"
    assert b.resolve("Notice period", "Acme", True).value == "30 days"
