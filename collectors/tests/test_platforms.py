"""Parsers against trimmed copies of real API responses (shapes checked on 19 Dec 2026)."""

import httpx
import pytest
import respx

from collectors.platforms import fetch_ashby, fetch_greenhouse, fetch_lever, make_client

GREENHOUSE = {
    "jobs": [
        {
            "id": 8138044,
            "title": " AI Engineer ",
            "absolute_url": "https://acme.com/jobs?gh_jid=8138044",
            "location": {"name": "Bengaluru, India"},
            "content": "&lt;p&gt;Need 2-4 years of Python&lt;/p&gt;",
        }
    ]
}

LEVER = [
    {
        "id": "6ed76ce8",
        "text": "Backend Engineer",
        "hostedUrl": "https://jobs.lever.co/acme/6ed76ce8",
        "categories": {"location": "Pune, India", "team": "Platform"},
        "workplaceType": "hybrid",
        "descriptionPlain": "We build APIs.",
        "lists": [{"text": "Requirements", "content": "<li>3+ years Django</li>"}],
        "additionalPlain": "Benefits apply.",
    }
]

ASHBY = {
    "jobs": [
        {
            "id": "939da8ac",
            "title": "ML Engineer",
            "jobUrl": "https://jobs.ashbyhq.com/acme/939da8ac",
            "location": "Remote - India",
            "isRemote": True,
            "workplaceType": "Remote",
            "isListed": True,
            "descriptionPlain": "LLM work.",
            "compensation": {"compensationTierSummary": "₹20 – 30 LPA"},
        },
        {"id": "hidden", "title": "Hidden", "jobUrl": "x", "isListed": False},
    ]
}


@pytest.fixture
def client():
    with make_client() as c:
        yield c


@respx.mock
def test_greenhouse(client):
    respx.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs").respond(json=GREENHOUSE)
    [job] = fetch_greenhouse("acme", client)
    assert job.external_id == "8138044"
    assert job.title == "AI Engineer"
    assert job.location == "Bengaluru, India"
    assert job.jd_text == "Need 2-4 years of Python"


@respx.mock
def test_lever(client):
    respx.get("https://api.lever.co/v0/postings/acme").respond(json=LEVER)
    [job] = fetch_lever("acme", client)
    assert job.remote is False
    assert job.location == "Pune, India"
    assert "Requirements" in job.jd_text and "3+ years Django" in job.jd_text
    assert job.jd_text.endswith("Benefits apply.")


@respx.mock
def test_ashby_skips_unlisted_and_keeps_pay(client):
    respx.get("https://api.ashbyhq.com/posting-api/job-board/acme").respond(json=ASHBY)
    [job] = fetch_ashby("acme", client)
    assert job.remote is True
    assert "Compensation: ₹20 – 30 LPA" in job.jd_text


@respx.mock
def test_http_errors_raise(client):
    respx.get("https://api.lever.co/v0/postings/gone").respond(404)
    with pytest.raises(httpx.HTTPStatusError):
        fetch_lever("gone", client)
