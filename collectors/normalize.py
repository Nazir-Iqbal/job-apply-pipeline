"""Pull structured fields out of free-text job posts: experience, remote, pay, title relevance."""

import re
from decimal import Decimal

from django.conf import settings

_YEARS = r"(?:years?|yrs?)"
_EXP_RANGE = re.compile(rf"(\d{{1,2}})\s*\+?\s*(?:-|–|—|to)\s*(\d{{1,2}})\s*\+?\s*{_YEARS}", re.I)
_EXP_PLUS = re.compile(rf"(\d{{1,2}})\s*\+\s*{_YEARS}", re.I)
_EXP_MIN = re.compile(rf"(?:at least|minimum(?: of)?|min\.?)\s*(\d{{1,2}})\s*{_YEARS}", re.I)
_EXP_PLAIN = re.compile(
    rf"(\d{{1,2}})\s*{_YEARS}(?:['’]s?)?\s+(?:of\s+)?(?:\S+\s+){{0,4}}?experience", re.I
)


def parse_experience(text: str) -> tuple[int | None, int | None]:
    """Years of experience asked for, as (min, max). Uses the first mention in the text."""
    candidates = []
    for pattern, has_max in (
        (_EXP_RANGE, True),
        (_EXP_PLUS, False),
        (_EXP_MIN, False),
        (_EXP_PLAIN, False),
    ):
        m = pattern.search(text)
        if m:
            low = int(m.group(1))
            high = int(m.group(2)) if has_max else None
            if low <= 30 and (high is None or low <= high <= 40):
                candidates.append((m.start(), low, high))
    if not candidates:
        return None, None
    _, low, high = min(candidates)
    return low, high


_REMOTE_WORDS = re.compile(r"\b(remote|anywhere|work from home|wfh)\b", re.I)


def detect_remote(location: str, hint: bool | None) -> bool | None:
    if hint is not None:
        return hint
    if _REMOTE_WORDS.search(location):
        return True
    return None


_LPA = re.compile(
    r"(\d{1,3}(?:\.\d+)?)\s*(?:-|–|—|to)\s*(\d{1,3}(?:\.\d+)?)\s*(?:lpa|lakhs?(?: per annum)?)",
    re.I,
)


def parse_salary_lpa(text: str) -> tuple[Decimal | None, Decimal | None]:
    """Salary range in lakhs per annum, when the post states it that way."""
    m = _LPA.search(text)
    if not m:
        return None, None
    low, high = Decimal(m.group(1)), Decimal(m.group(2))
    return (low, high) if low <= high else (high, low)


def _title_pattern() -> re.Pattern:
    words = "|".join(re.escape(w) for w in settings.COLLECT_TITLE_KEYWORDS)
    return re.compile(rf"\b({words})\b", re.I)


def is_relevant_title(title: str) -> bool:
    """Cheap pre-filter: keep engineering-type roles so the database stays small.

    The real role matching happens in phase 2's rule filter and scorer.
    """
    return bool(_title_pattern().search(title))
