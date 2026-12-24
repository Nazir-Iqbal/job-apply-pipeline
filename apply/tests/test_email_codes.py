from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime

from apply import email_codes
from core import inbox

GREENHOUSE_BODY = (
    "Copy and paste this code into the security code field on your application: 46650814 "
    "After you enter the code, resubmit your application."
)


def test_find_code_greenhouse_and_general():
    subject = "Security code for your application to Rubrik Job Board"
    assert email_codes.find_code(subject, GREENHOUSE_BODY, "Rubrik") == "46650814"
    assert email_codes.find_code(subject, GREENHOUSE_BODY, "Stripe") is None  # other company
    assert email_codes.find_code("Acme: your verification code", "Code: 4821 ok", "Acme") == "4821"
    assert email_codes.find_code("Acme newsletter", "Read our new blog post", "Acme") is None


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
        pass

    def select(self, box, readonly):
        pass

    def search(self, charset, *criteria):
        return "OK", [" ".join(str(i + 1) for i in range(len(self.messages))).encode()]

    def fetch(self, num, parts):
        return "OK", [(b"", self.messages[int(num) - 1].as_bytes())]


def mail(subject, body, sent):
    msg = EmailMessage()
    msg["Subject"], msg["Date"] = subject, format_datetime(sent)
    msg.set_content(body)
    return msg


def test_fetch_code_takes_the_newest_code_sent_after_submit(monkeypatch, settings):
    settings.GMAIL_ADDRESS, settings.GMAIL_APP_PASSWORD = "me@example.com", "app-password"
    now = datetime.now(UTC)
    subject = "Security code for your application to Stripe"
    messages = [
        mail(subject, GREENHOUSE_BODY.replace("46650814", "11111111"), now - timedelta(hours=2)),
        mail("Security code for your application to Coinbase", GREENHOUSE_BODY, now),
        mail(subject, GREENHOUSE_BODY.replace("46650814", "22222222"), now),
    ]
    monkeypatch.setattr(inbox.imaplib, "IMAP4_SSL", FakeImap(messages))
    since = now - timedelta(minutes=1)
    assert email_codes.fetch_code("Stripe", since, wait_seconds=0) == "22222222"
    assert email_codes.fetch_code("Datadog", since, wait_seconds=0) is None


def test_fetch_code_needs_the_inbox_settings(settings):
    settings.GMAIL_ADDRESS, settings.GMAIL_APP_PASSWORD = "", ""
    assert email_codes.fetch_code("Stripe", datetime.now(UTC), wait_seconds=0) is None
