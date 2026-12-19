from decimal import Decimal

import pytest

from collectors.normalize import (
    detect_remote,
    is_relevant_title,
    parse_experience,
    parse_salary_lpa,
)
from collectors.platforms import html_to_text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("We need 2-4 years of Python experience", (2, 4)),
        ("Requires 3 to 5 yrs in backend", (3, 5)),
        ("3+ years building APIs", (3, None)),
        ("At least 2 years with Django", (2, None)),
        ("You have 5 years of professional software experience", (5, None)),
        ("1-3 years experience; 10+ years preferred for lead", (1, 3)),
        ("Founded 20 years ago, we hire freshers", (None, None)),
        ("No experience requirement here", (None, None)),
    ],
)
def test_parse_experience(text, expected):
    assert parse_experience(text) == expected


def test_detect_remote_prefers_platform_hint():
    assert detect_remote("Bengaluru", True) is True
    assert detect_remote("Remote - India", False) is False
    assert detect_remote("Remote, India", None) is True
    assert detect_remote("Pune", None) is None


def test_parse_salary_lpa():
    assert parse_salary_lpa("CTC: 12 - 18 LPA") == (Decimal("12"), Decimal("18"))
    assert parse_salary_lpa("20 to 15 lakhs per annum") == (Decimal("15"), Decimal("20"))
    assert parse_salary_lpa("$150k - $200k") == (None, None)


@pytest.mark.parametrize(
    ("title", "keep"),
    [
        ("Software Engineer, Backend", True),
        ("AI Engineer", True),
        ("Senior ML Platform Engineer", True),
        ("SDE II", True),
        ("Python Developer", True),
        ("Account Executive, AI Sales", True),  # pre-filter is loose; phase 2 drops it
        ("Account Executive", False),
        ("Email Marketing Manager", False),  # "ai" inside "email" must not match
        ("Recruiter", False),
    ],
)
def test_is_relevant_title(title, keep):
    assert is_relevant_title(title) is keep


def test_html_to_text_keeps_line_breaks():
    markup = "<h2>About</h2><p>Build&nbsp;RAG</p><ul><li>Python</li><li>Django</li></ul>"
    assert html_to_text(markup) == "About\nBuild RAG\nPython\nDjango"
