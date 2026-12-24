from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import format_datetime
from urllib.parse import quote

import pytest

from apply.platforms import application_url
from collectors import alerts
from core import inbox
from core.models import AlertEmail, Company, Job
from llm.base import AlertJob

NAUKRI = "https://www.naukri.com/job-listings-python-developer-acme-pune-2-to-5-years-241226501234"
LINKEDIN = "https://www.linkedin.com/comm/jobs/view/4123456789/?trackingId=abc&refId=x"


def site(key):
    return next(s for s in alerts.SITES if s.key == key)


def test_job_links_lose_their_tracking():
    assert alerts.job_link(site("naukri"), NAUKRI + "?src=jobalert") == (NAUKRI, "241226501234")
    wrapped = f"https://click.naukri.com/r?u={quote(quote(NAUKRI, safe=''), safe='')}&id=9"
    assert alerts.job_link(site("naukri"), wrapped) == (NAUKRI, "241226501234")
    assert alerts.job_link(site("linkedin"), LINKEDIN) == (
        "https://www.linkedin.com/jobs/view/4123456789",
        "4123456789",
    )
    assert alerts.job_link(site("linkedin"), "https://www.linkedin.com/comm/feed/") is None
    # A link to somewhere else is never taken for a job.
    assert alerts.job_link(site("linkedin"), "https://evil.example/jobs/view/4123456789") is None


def test_only_the_senders_real_domain_counts():
    assert alerts.site_of("Naukri <jobalert@mailer.naukri.com>").key == "naukri"
    assert alerts.site_of("naukri.com <x@evil.example>") is None
    assert alerts.site_of("x@notnaukri.com") is None


def test_company_key():
    assert alerts.company_key("Acme Technologies Pvt. Ltd.") == alerts.company_key("ACME")
    assert alerts.company_key("Technologies") == "technologies"


def mail(sender, body, message_id):
    msg = EmailMessage()
    msg["From"], msg["Subject"], msg["Message-ID"] = sender, "New jobs", message_id
    msg["Date"] = format_datetime(datetime.now(UTC))
    msg.set_content("plain")
    msg.add_alternative(body, subtype="html")
    return msg


class FakeImap:
    def __init__(self, messages):
        self.messages = messages

    def __call__(self, host):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def login(self, user, password):
        if password == "wrong":
            raise inbox.imaplib.IMAP4.error("AUTHENTICATIONFAILED")

    def select(self, box, readonly):
        assert readonly

    def search(self, charset, *criteria):
        domain = criteria[-1].strip('"')
        hits = [str(i + 1) for i, m in enumerate(self.messages) if domain in m["From"]]
        return "OK", [" ".join(hits).encode()]

    def fetch(self, num, parts):
        assert "PEEK" in parts  # never marks the email as read
        return "OK", [(b"", self.messages[int(num) - 1].as_bytes())]


class FakeLLM:
    def __init__(self, jobs):
        self.jobs, self.texts = jobs, []

    def extract_jobs(self, text, site):
        self.texts.append(text)
        return self.jobs


@pytest.fixture
def gmail(monkeypatch, settings):
    settings.GMAIL_ADDRESS, settings.GMAIL_APP_PASSWORD = "me@example.com", "app"

    def use(*messages):
        monkeypatch.setattr(inbox.imaplib, "IMAP4_SSL", FakeImap(list(messages)))

    return use


def test_alert_email_becomes_jobs_once(db, gmail):
    second = NAUKRI.replace("241226501234", "241226509999")
    body = f"""<style>.x{{}}</style><a href="{NAUKRI}">Python Developer</a><br>Acme Pvt Ltd
      <a href="{NAUKRI}">Apply</a> <a href="{second}">AI Engineer</a> Sarvam
      <a href="https://www.naukri.com/unsubscribe">Unsubscribe</a>"""
    gmail(mail("Naukri <a@mailer.naukri.com>", body, "<1@n>"))
    sarvam = Company.objects.create(name="Sarvam AI", platform="ashby", board_token="sarvam")
    own = Job.objects.create(company=sarvam, external_id="u1", title="AI Engineer", url="u")
    llm = FakeLLM(
        [
            AlertJob(1, "Python Developer", "Acme Pvt Ltd", "Pune", "2-5 Yrs", "12-18 Lacs PA"),
            AlertJob(2, "AI Engineer", "Sarvam AI", "Bengaluru"),
            AlertJob(7, "Invented Engineer", "Nowhere"),  # no such link in the email
        ]
    )

    counts = alerts.read_alerts(llm=llm)

    assert (counts["new"], counts["known"], counts["emails"]) == (1, 1, 1)
    assert "[[1]]" in llm.texts[0] and "[[3]]" not in llm.texts[0]
    job = Job.objects.get(external_id="naukri:241226501234")
    assert (job.url, job.location, job.exp_min, job.exp_max) == (NAUKRI, "Pune", 2, 5)
    assert (job.salary_min_lpa, job.salary_max_lpa) == (12, 18)
    assert job.company.platform == "other" and application_url(job) is None
    own.refresh_from_db()
    assert own.sources == ["naukri"] and Job.objects.count() == 2  # already on its own board

    assert "emails" not in alerts.read_alerts(llm=llm)  # each email is read once
    assert len(llm.texts) == 1


def test_unknown_layout_is_reported_not_guessed(db, gmail):
    gmail(mail("Naukri <a@naukri.com>", '<a href="https://nkri.io/x">Job</a>', "<2@n>"))
    alerts.read_alerts(llm=FakeLLM([]))
    assert AlertEmail.objects.get().problem == "no job links recognised"


def test_blocked_company_and_missing_country(db, gmail):
    gmail(mail("a@naukri.com", f'<a href="{NAUKRI}">x</a>', "<3@n>"))
    Company.objects.create(name="Acme", platform="other", blocked=True)
    counts = alerts.read_alerts(llm=FakeLLM([AlertJob(1, "Python Developer", "Acme Ltd")]))
    assert counts["blocked"] == 1 and not Job.objects.exists()

    gmail(mail("a@naukri.com", f'<a href="{NAUKRI}">x</a>', "<4@n>"))
    alerts.read_alerts(llm=FakeLLM([AlertJob(1, "Python Developer", "Beta", "Coimbatore")]))
    assert Job.objects.get().location == "Coimbatore, India"


def test_wrong_password_says_what_to_do(settings, gmail):
    gmail()
    settings.GMAIL_APP_PASSWORD = "wrong"
    with pytest.raises(inbox.InboxError, match="16-letter app password"):
        with inbox.open_inbox():
            pass
