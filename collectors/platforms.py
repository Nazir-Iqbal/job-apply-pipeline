"""Fetch open jobs from the public job-board APIs of Greenhouse, Lever and Ashby.

Each fetcher takes a company's board token and returns RawJob records in one shape,
so the rest of the pipeline does not care where a job came from.
"""

import html
import re
from collections.abc import Callable
from dataclasses import dataclass

import httpx

USER_AGENT = "job-apply-pipeline/0.1 (personal job search)"


@dataclass
class RawJob:
    external_id: str
    title: str
    url: str
    location: str = ""
    jd_text: str = ""
    remote: bool | None = None


def make_client() -> httpx.Client:
    return httpx.Client(timeout=30, follow_redirects=True, headers={"User-Agent": USER_AGENT})


_BLOCK_END = re.compile(r"</(p|div|li|h[1-6]|tr)>|<br\s*/?>", re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")


def html_to_text(markup: str) -> str:
    """Turn job-description HTML into readable plain text."""
    text = _BLOCK_END.sub("\n", markup)
    text = html.unescape(_TAG.sub(" ", text)).replace("\xa0", " ")
    lines = (re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def fetch_greenhouse(token: str, client: httpx.Client) -> list[RawJob]:
    resp = client.get(
        f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs", params={"content": "true"}
    )
    resp.raise_for_status()
    return [
        RawJob(
            external_id=str(j["id"]),
            title=j["title"].strip(),
            url=j["absolute_url"],
            location=(j.get("location") or {}).get("name", ""),
            # Greenhouse returns the description HTML escaped once more
            jd_text=html_to_text(html.unescape(j.get("content") or "")),
        )
        for j in resp.json().get("jobs", [])
    ]


_LEVER_REMOTE = {"remote": True, "hybrid": False, "on-site": False, "onsite": False}


def fetch_lever(token: str, client: httpx.Client) -> list[RawJob]:
    resp = client.get(f"https://api.lever.co/v0/postings/{token}", params={"mode": "json"})
    resp.raise_for_status()
    jobs = []
    for j in resp.json():
        parts = [j.get("descriptionPlain") or ""]
        for section in j.get("lists") or []:
            parts.append(section.get("text", ""))
            parts.append(html_to_text(section.get("content", "")))
        parts.append(j.get("additionalPlain") or "")
        jobs.append(
            RawJob(
                external_id=j["id"],
                title=j["text"].strip(),
                url=j["hostedUrl"],
                location=(j.get("categories") or {}).get("location") or "",
                jd_text="\n\n".join(p.strip() for p in parts if p and p.strip()),
                remote=_LEVER_REMOTE.get((j.get("workplaceType") or "").lower()),
            )
        )
    return jobs


_ASHBY_REMOTE = {"remote": True, "hybrid": False, "onsite": False}


def fetch_ashby(token: str, client: httpx.Client) -> list[RawJob]:
    resp = client.get(
        f"https://api.ashbyhq.com/posting-api/job-board/{token}",
        params={"includeCompensation": "true"},
    )
    resp.raise_for_status()
    jobs = []
    for j in resp.json().get("jobs", []):
        if j.get("isListed") is False:
            continue
        workplace = (j.get("workplaceType") or "").lower()
        remote = _ASHBY_REMOTE.get(workplace, j.get("isRemote"))
        jd = j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml") or "")
        pay = (j.get("compensation") or {}).get("compensationTierSummary")
        if pay:
            jd = f"{jd}\n\nCompensation: {pay}"
        jobs.append(
            RawJob(
                external_id=j["id"],
                title=j["title"].strip(),
                url=j["jobUrl"],
                location=j.get("location") or "",
                jd_text=jd.strip(),
                remote=remote,
            )
        )
    return jobs


_COUNTRIES = {"in": "India", "us": "United States", "gb": "United Kingdom", "sg": "Singapore"}


def fetch_smartrecruiters(token: str, client: httpx.Client) -> list[RawJob]:
    """SmartRecruiters lists postings without descriptions, so each engineering posting needs a
    second request; other titles are skipped before that request."""
    from .normalize import is_relevant_title

    base = f"https://api.smartrecruiters.com/v1/companies/{token}/postings"
    postings, offset = [], 0
    while True:
        resp = client.get(base, params={"limit": 100, "offset": offset})
        resp.raise_for_status()
        page = resp.json()
        postings += page.get("content", [])
        offset += 100
        if offset >= page.get("totalFound", 0) or not page.get("content"):
            break

    jobs = []
    for p in postings:
        if not is_relevant_title(p.get("name", "")):
            continue
        detail = client.get(f"{base}/{p['id']}")
        detail.raise_for_status()
        d = detail.json()
        sections = (d.get("jobAd") or {}).get("sections") or {}
        jd = "\n\n".join(
            f"{s.get('title', '')}\n{html_to_text(s.get('text', ''))}"
            for key in ("jobDescription", "qualifications", "additionalInformation")
            if (s := sections.get(key)) and s.get("text")
        )
        loc = d.get("location") or p.get("location") or {}
        country = _COUNTRIES.get((loc.get("country") or "").lower(), loc.get("country") or "")
        remote = True if loc.get("remote") else False if loc.get("hybrid") is not None else None
        jobs.append(
            RawJob(
                external_id=str(p["id"]),
                title=p["name"].strip(),
                url=d.get("postingUrl") or f"https://jobs.smartrecruiters.com/{token}/{p['id']}",
                location=", ".join(x for x in (loc.get("city"), country) if x),
                jd_text=jd.strip(),
                remote=remote,
            )
        )
    return jobs


PLATFORMS: dict[str, Callable[[str, httpx.Client], list[RawJob]]] = {
    "greenhouse": fetch_greenhouse,
    "lever": fetch_lever,
    "ashby": fetch_ashby,
    "smartrecruiters": fetch_smartrecruiters,
}
