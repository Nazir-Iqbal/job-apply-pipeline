"""Jobs added by link on the Apply page, for example found on LinkedIn with an outside form.

Greenhouse, Ashby and Lever links get the full posting from the company's public board, so the form
can be filled. Any other link is only kept, with the company and title given beside it, to apply on
the site.
"""

import hashlib
import re
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urlsplit, urlunsplit

import httpx
from django.utils import timezone

from core.models import Application, Company, Job, normalize_title
from matching.models import ResumeVariant

from .alerts import company_key
from .ingest import _fields
from .platforms import PLATFORMS, RawJob

S = Application.Status
_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_BOARDS = [
    ("greenhouse", re.compile(r"^(?:job-)?boards\.greenhouse\.io/([\w-]+)/jobs/(\d+)", re.I)),
    ("ashby", re.compile(rf"^jobs\.ashbyhq\.com/([^/]+)/({_UUID})", re.I)),
    ("lever", re.compile(rf"^jobs\.lever\.co/([\w.-]+)/({_UUID})", re.I)),
]
_EMBEDDED = {"gh_jid": "greenhouse", "ashby_jid": "ashby"}  # the form inside a company's own site
_TRACKING = re.compile(r"^(utm_|gh_src$|source$|src$|ref|trk|lever-|li_|gclid$|fbclid$)", re.I)


def clean_link(link: str) -> str:
    """Without tracking, and without LinkedIn's redirect around it. "" if it is not a web link."""
    parts = urlsplit(link.strip())
    if "linkedin.com" in parts.netloc and (inner := parse_qs(parts.query).get("url")):
        parts = urlsplit(inner[0])
    if parts.scheme not in ("http", "https") or "." not in parts.netloc:
        return ""
    query = [(k, v) for k, v in parse_qsl(parts.query) if not _TRACKING.match(k)]
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path, urlencode(query), ""))


def _candidates(url: str, company: str) -> list[tuple[str, str, str]]:
    """(platform, board token, job ID) this link may stand for, surest first."""
    parts, query = urlsplit(url), parse_qs(urlsplit(url).query)
    for platform, pattern in _BOARDS:
        if m := pattern.match(f"{parts.netloc}{parts.path}"):
            return [(platform, unquote(m.group(1)), m.group(2).lower())]
    if parts.netloc.endswith("greenhouse.io") and {"for", "token"} <= query.keys():
        return [("greenhouse", query["for"][0], query["token"][0])]
    for param, platform in _EMBEDDED.items():
        if param in query:  # the link does not say which board, so try the likely names
            job_id = query[param][0]
            known = Company.objects.filter(platform=platform, jobs__external_id=job_id)
            names = [*known.values_list("board_token", flat=True)]
            names += [re.sub(r"[^a-z0-9]", "", company.lower()), parts.netloc.split(".")[-2]]
            return [(platform, n, job_id) for n in dict.fromkeys(names) if n]
    return []


def _posting(url: str, company: str, client: httpx.Client, boards: dict):
    """(platform, token, posting) from the company's public board; the posting is None when the
    board exists but no longer lists the job."""
    closed = None
    for platform, token, job_id in _candidates(url, company):
        if not re.fullmatch(r"[\w .-]+", token):
            continue
        if (platform, token) not in boards:
            try:
                boards[platform, token] = PLATFORMS[platform](token, client)
            except (httpx.HTTPError, ValueError, KeyError):
                boards[platform, token] = None
        if boards[platform, token] is None:
            continue
        for raw in boards[platform, token]:
            if raw.external_id == job_id:
                return platform, token, raw
        closed = closed or (platform, token, None)
    return closed


def _company_name(platform: str, token: str, client: httpx.Client) -> str:
    if platform == "greenhouse":  # its emailed security codes name the company this way
        try:
            resp = client.get(f"https://boards-api.greenhouse.io/v1/boards/{token}")
            return resp.raise_for_status().json()["name"].strip()
        except (httpx.HTTPError, ValueError, KeyError):
            pass
    return re.sub(r"[-_.]+", " ", token).title()


def resume_for(title: str) -> str:
    """These jobs skip scoring, which normally picks the resume, so the title decides."""
    if re.search(r"\b(ai|ml|mlops|llm|gen ?ai|nlp|machine learning)\b", title, re.I):
        key = "ai_engineer"
    elif re.search(r"\b(data|etl)\b", title, re.I):
        key = "data_platform_engineer"
    else:
        key = "backend_engineer"
    return key if ResumeVariant.objects.filter(key=key, active=True).exists() else ""


def add_link(line: str, client: httpx.Client, boards: dict) -> tuple[bool, str]:
    """Add one "link | company | title | location" line (only the link is needed when the company's
    board can be read) to "Ready to apply". Returns whether it was added, and what to tell Nazir.
    `boards` keeps fetched boards for the other lines."""
    link, name, title, location = ([p.strip() for p in line.split("|")] + [""] * 4)[:4]
    url = clean_link(link)
    if not url:
        return False, f"Not a link: {link[:80]}"
    found = _posting(url, name, client, boards)
    if found and found[2] is None:
        return False, f"No longer open: {url}"

    if found:
        platform, token, raw = found
        company = Company.objects.filter(platform=platform, board_token__iexact=token).first()
        name = company.name if company else name or _company_name(platform, token, client)
    elif not name or not title:
        return False, f"Needs the company and title (link | company | title): {url}"
    else:
        platform, token, company = Company.Platform.OTHER, "", None
        raw = RawJob(f"link:{hashlib.sha256(url.encode()).hexdigest()[:20]}", title, url, location)
    same = [c for c in Company.objects.all() if company_key(c.name) == company_key(name)]
    if any(c.blocked for c in same):
        return False, f"{name} is blocked"

    # The same role from an alert email or another link. (On a board, one title can be several
    # jobs in different cities.)
    twins = Job.objects.filter(
        company__in=same, title_normalized=normalize_title(raw.title)
    ).exclude(external_id=raw.external_id)
    if found:
        twins = twins.filter(external_id__contains=":")
    if twin := Application.objects.filter(job__in=twins).first():
        return False, _already(twin)
    if company is None and not found and same:
        company = same[0]
    if company is None:
        company = Company.objects.create(
            name=name[:200], platform=platform, board_token=token, notes="From an added link"
        )

    job = Job.objects.filter(company=company, external_id=raw.external_id).first()
    if job is None:
        fields = {**_fields(raw), "title": raw.title[:300], "url": raw.url[:1000]}
        job = Job.objects.create(
            company=company, external_id=raw.external_id, sources=["added link"], **fields
        )
    app, _ = Application.objects.get_or_create(
        job=job, defaults={"resume_variant": resume_for(job.title)}
    )
    if app.status != S.QUEUED:
        return False, _already(app)
    app.move_to(S.APPROVED, note="Added by link on the Apply page")
    twins.filter(external_id__contains=":").update(closed_at=timezone.now())  # leaves the review
    return True, f"{job}" + ("" if found else " (apply on the site)")


def _already(app: Application) -> str:
    return f"Already in the pipeline ({app.get_status_display().lower()}): {app.job}"
