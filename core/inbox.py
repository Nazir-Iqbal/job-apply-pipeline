"""Read-only access to the applications inbox (Gmail over IMAP with an app password)."""

import email
import imaplib
from contextlib import contextmanager
from email.header import decode_header, make_header

from django.conf import settings


class InboxError(Exception):
    """The inbox can't be read; the message says what to do."""


def configured() -> bool:
    return bool(settings.GMAIL_ADDRESS and settings.GMAIL_APP_PASSWORD)


@contextmanager
def open_inbox():
    """A logged-in IMAP connection with the inbox selected read-only."""
    if not configured():
        raise InboxError("GMAIL_ADDRESS and GMAIL_APP_PASSWORD are not set in .env")
    try:
        with imaplib.IMAP4_SSL("imap.gmail.com") as box:
            try:
                box.login(settings.GMAIL_ADDRESS, settings.GMAIL_APP_PASSWORD)
            except imaplib.IMAP4.error as exc:
                raise InboxError(
                    "Gmail refused the login. GMAIL_APP_PASSWORD must be a 16-letter app password "
                    "(https://myaccount.google.com/apppasswords), not the account password"
                ) from exc
            box.select("INBOX", readonly=True)
            yield box
    except (imaplib.IMAP4.error, OSError) as exc:
        raise InboxError(f"could not read the inbox: {exc}") from exc


def fetch(box, num: bytes, part: str = ""):
    """One message (or only its headers, with part="HEADER") without marking it as read."""
    _, data = box.fetch(num, f"(BODY.PEEK[{part}])")
    return email.message_from_bytes(data[0][1])


def header(msg, name: str) -> str:
    return str(make_header(decode_header(msg.get(name) or "")))
