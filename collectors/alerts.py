"""Jobs from the alert emails of Naukri, LinkedIn and other job sites.

Only the email is read. The sites themselves are never fetched, so a job has the details the alert
shows (title, company, place, often experience and pay) and a link to open. Applying happens on
the site.
"""

import html
import logging
import re
from collections import Counter
from dataclasses import dataclass
from datetime import timedelta
from email.utils import parseaddr, parsedate_to_datetime
from urllib.parse import unquote

from django.db import transaction
from django.utils import timezone

from core import inbox
from core.models import AlertEmail, Company, Job, normalize_title
from llm import LLMClient, LLMError, RateLimited, get_client
from llm.base import AlertJob
from matching.places import works_from_india

from .normalize import detect_remote, is_relevant_title, parse_experience, parse_salary_lpa
from .platforms import html_to_text

log = logging.getLogger(__name__)

CLOSE_AFTER_DAYS = 21  # an alert never says that a job was filled
NOTE = "From a {site} job alert. Only the alert's summary is available, not the full description."


@dataclass(frozen=True)
class Site:
    key: str
    name: str
    domain: str  # of the sender and of the links
    link: re.Pattern  # group 1 is the page without tracking, group 2 the job's ID
    indian: bool  # lists jobs in India, so alerts often leave the country out


def _site(key: str, name: str, domain: str, link: str, indian: bool = True) -> Site:
    pattern = re.compile(rf"((?:[\w-]+\.)*{re.escape(domain)}/{link})", re.I)
    return Site(key, name, domain, pattern, indian)


_INDEED = r"(?:viewjob|rc/clk|pagead/clk)[^\s\"]*?\bjk=(\w{16})"
_LINKEDIN = r"(?:comm/)?jobs/view/(?:[\w%-]*?-)?(\d{8,})"
SITES = [
    _site("naukri", "Naukri", "naukri.com", r"(?:mnj/)?job-listings-[\w-]*?-(\d{8,})"),
    _site(
        "linkedin", "LinkedIn", "linkedin.com", r"(?:comm/)?jobs/view/(?:[\w%-]*?-)?(\d{8,})", False
    ),
    _site("instahyre", "Instahyre", "instahyre.com", r"job-(\d+)[\w-]*"),
    _site(
        "indeed",
        "Indeed",
        "indeed.com",
        r"(?:viewjob|rc/clk|pagead/clk)[^\s\"]*?\bjk=(\w{16})",
        False,
    ),
    _site("hirist", "Hirist", "hirist.tech", r"j/[\w-]*?-(\d{5,})"),
    _site("foundit", "Foundit", "foundit.in", r"(?:job|seeker/job-details)[\w/?=-]*?(\d{6,})"),
    _site("cutshort", "Cutshort", "cutshort.io", r"job/[\w-]*?-(\w{6,})(?=[/?&#]|$)"),
]


def site_of(sender: str) -> Site | None:
    domain = parseaddr(sender)[1].rpartition("@")[2].lower()
    return next((s for s in SITES if domain == s.domain or domain.endswith("." + s.domain)), None)


def job_link(site: Site, url: str) -> tuple[str, str] | None:
    """(clean URL, job ID) for a link to a job. Tracking links carry the real one inside."""
    text = html.unescape(url)
    for _ in range(3):
        if m := site.link.search(text):
            page = m.group(1).replace("/comm/jobs/", "/jobs/")
            return f"https://{page}", m.group(2)
        text = unquote(text)
    return None


_LINK = re.compile(r"<a\b[^>]*?href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", re.I | re.S)
_HIDDEN = re.compile(r"<(style|script|head|title)\b.*?</\1>|<!--.*?-->", re.I | re.S)


def mark_links(site: Site, markup: str) -> tuple[str, dict[int, tuple[str, str]]]:
    """The email as text, with [[n]] where it links to a job, and what each number stands for."""
    links: dict[int, tuple[str, str]] = {}
    numbers: dict[str, int] = {}

    def mark(m: re.Match) -> str:
        found = job_link(site, m.group(1))
        if found is None:
            return m.group(2)
        n = numbers.setdefault(found[1], len(numbers) + 1)
        links.setdefault(n, found)
        return f"{m.group(2)} [[{n}]] "

    return html_to_text(_LINK.sub(mark, _HIDDEN.sub(" ", markup))), links


def _markup(msg) -> str:
    for wanted in ("text/html", "text/plain"):
        for part in msg.walk():
            if part.get_content_type() == wanted and not part.get_filename():
                raw = part.get_payload(decode=True) or b""
                text = raw.decode(part.get_content_charset() or "utf-8", errors="replace")
                if wanted == "text/plain":  # make bare URLs look like links
                    text = re.sub(r"(https?://[^\s<>\"]+)", r'<a href="\1">link</a>', text)
                return text
    return ""


_SUFFIX = re.compile(
    r"\b(pvt|private|ltd|limited|llp|inc|india|technologies|technology|solutions)\b|[^a-z0-9 ]",
    re.I,
)


def company_key(name: str) -> str:
    """ "Acme Technologies Pvt. Ltd." and "Acme" are the same company."""
    return " ".join(_SUFFIX.sub(" ", name).lower().split()) or name.lower().strip()


@transaction.atomic
def store(site: Site, found: AlertJob, url: str, job_id: str, companies: dict) -> str:
    """Save one job. Returns "new", "known", "blocked" or "irrelevant"."""
    if not found.title or not found.company or not is_relevant_title(found.title):
        return "irrelevant"
    key = company_key(found.company)
    company = companies.get(key)
    if company is None:
        company = Company.objects.create(
            name=found.company[:200], platform=Company.Platform.OTHER, notes=f"From {site.name}"
        )
        companies[key] = company
    if company.blocked:
        return "blocked"

    external_id = f"{site.key}:{job_id}"
    known = (
        Job.objects.filter(company=company, external_id=external_id).first()
        # The same job on the company's own board or another site, where it may have a full
        # description and a form the pipeline can fill.
        or Job.objects.filter(
            company=company, title_normalized=normalize_title(found.title), closed_at=None
        ).first()
    )
    if known:
        known.add_source(site.key)
        if known.external_id == external_id:
            known.last_seen, known.closed_at = timezone.now(), None
        known.save()
        return "known"

    location = found.location
    if site.indian and "," not in location and not works_from_india(location):
        location = f"{location}, India" if location else "India"

    details = [NOTE.format(site=site.name)]
    for label, value in (
        ("Experience", found.experience),
        ("Salary", found.salary),
        ("Summary", found.summary),
    ):
        if value:
            details.append(f"{label}: {value}")
    text = "\n".join(details)
    exp_min, exp_max = parse_experience(text)
    pay_min, pay_max = parse_salary_lpa(text)
    Job.objects.create(
        company=company,
        external_id=external_id,
        title=found.title[:300],
        url=url,
        location=location[:300],
        remote=detect_remote(location, None),
        jd_text=text,
        exp_min=exp_min,
        exp_max=exp_max,
        salary_min_lpa=pay_min,
        salary_max_lpa=pay_max,
        sources=[site.key],
    )
    return "new"


def read_email(site: Site, msg, llm: LLMClient, companies: dict) -> tuple[Counter, str]:
    """Jobs in one alert email: counts, and a problem to look at if there is one."""
    text, links = mark_links(site, _markup(msg))
    if not links:
        return Counter(), "no job links recognised"
    counts = Counter(links=len(links))
    done = set()
    for found in llm.extract_jobs(text, site.name):
        # The model only names a link by number: the address always comes from the email itself.
        if found.link in links and found.link not in done:
            done.add(found.link)
            url, job_id = links[found.link]
            counts[store(site, found, url, job_id, companies)] += 1
    problem = f"{len(links) - len(done)} link(s) not understood" if len(done) < len(links) else ""
    return counts, problem


def read_alerts(days: int = 3, llm: LLMClient | None = None) -> dict:
    """Read the job-alert emails of the last `days` days that were not read before."""
    totals: Counter = Counter()
    since = (timezone.localtime() - timedelta(days=days)).strftime("%d-%b-%Y")
    companies = {}
    for company in Company.objects.order_by("-platform"):  # a real board wins over "other"
        if companies.get(company_key(company.name)) is None or company.platform != "other":
            companies[company_key(company.name)] = company
    with inbox.open_inbox() as box:
        for site in SITES:
            _, found = box.search(None, "SINCE", since, "FROM", f'"{site.domain}"')
            for num in found[0].split():
                head = inbox.fetch(box, num, "HEADER")
                message_id = (head.get("Message-ID") or f"{head.get('Date')}")[:300]
                if site_of(head.get("From", "")) != site:
                    continue  # the domain was only in the display name
                if AlertEmail.objects.filter(message_id=message_id).exists():
                    continue
                llm = llm or get_client("score")
                try:
                    counts, problem = read_email(site, inbox.fetch(box, num), llm, companies)
                except RateLimited as exc:
                    log.warning("LLM rate limited, the other alerts wait: %s", exc)
                    totals["rate_limited"] += 1
                    return dict(totals)
                except LLMError as exc:  # not recorded, so the next run tries again
                    log.warning("alert from %s not read: %s", site.name, exc)
                    totals["llm_errors"] += 1
                    continue
                AlertEmail.objects.create(
                    message_id=message_id,
                    site=site.key,
                    subject=inbox.header(head, "Subject")[:300],
                    received_at=parsedate_to_datetime(head["Date"]),
                    counts=dict(counts),
                    problem=problem,
                )
                totals["emails"] += 1
                totals.update(counts)
    old = timezone.now() - timedelta(days=CLOSE_AFTER_DAYS)
    totals["closed"] = Job.objects.filter(
        external_id__contains=":", closed_at=None, last_seen__lt=old
    ).update(closed_at=timezone.now())
    return dict(totals)
