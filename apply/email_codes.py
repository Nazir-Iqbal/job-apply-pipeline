"""Read the security code a hiring platform emails after Submit, from the applications inbox.

Greenhouse sends "Security code for your application to {Company}" from
no-reply@us.greenhouse-mail.io with "... security code field on your application: 12345678".
Other senders work through the general pattern: a recent email naming the company with a
4-10 character code next to the word "code".

Uses IMAP with a Gmail app password (GMAIL_ADDRESS, GMAIL_APP_PASSWORD in .env), read-only.
"""

import logging
import re
import time
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime

from core import inbox

log = logging.getLogger(__name__)

_GREENHOUSE = re.compile(r"security code field on your application:\s*([A-Za-z0-9]{6,10})")
_GENERAL = re.compile(  # the first 4-10 character token containing a digit after "... code"
    r"(?:security|verification|one[- ]?time|confirmation)\s+code[\s\S]{0,80}?"
    r"\b(?=[A-Za-z0-9]*\d)([A-Za-z0-9]{4,10})\b",
    re.I,
)


def find_code(subject: str, body: str, company: str) -> str | None:
    """The code in one email, if the email is for this company."""
    if company.lower().split()[0] not in f"{subject} {body}".lower():
        return None
    if m := _GREENHOUSE.search(body):
        return m.group(1)
    if m := _GENERAL.search(f"{subject}\n{body}"):
        return m.group(1)
    return None


def _text(msg) -> str:
    parts = msg.walk() if msg.is_multipart() else [msg]
    plain = [p for p in parts if p.get_content_type() == "text/plain"]
    html = (p for p in msg.walk() if p.get_content_type() == "text/html")
    part = plain[0] if plain else next(html, msg)
    raw = part.get_payload(decode=True) or b""
    text = raw.decode(part.get_content_charset() or "utf-8", errors="replace")
    return re.sub(r"<[^>]+>", " ", text)


def fetch_code(company: str, since: datetime, wait_seconds: float) -> str | None:
    """The newest code emailed for `company` after `since`, waiting up to `wait_seconds` for it."""
    if not inbox.configured():
        return None
    deadline = time.monotonic() + wait_seconds
    earliest = since - timedelta(seconds=30)  # clock skew between the laptop and the mail server
    try:
        with inbox.open_inbox() as box:
            while True:
                box.select("INBOX", readonly=True)
                _, found = box.search(None, "SINCE", earliest.strftime("%d-%b-%Y"))
                for num in reversed(found[0].split()[-30:]):  # newest first
                    msg = inbox.fetch(box, num)
                    if parsedate_to_datetime(msg.get("Date")) < earliest:
                        break  # newest first, so the rest are older too
                    if code := find_code(inbox.header(msg, "Subject"), _text(msg), company):
                        return code
                if time.monotonic() >= deadline:
                    return None
                time.sleep(5)
    except inbox.InboxError as exc:
        log.warning("security code not read: %s", exc)
        return None
