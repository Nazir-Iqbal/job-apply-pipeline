"""Adding jobs by link on the Apply page. The boards' APIs are faked."""

import pytest
import respx

from collectors.links import add_link, clean_link
from collectors.platforms import make_client
from core.models import Application, Company, Job

UUID = "6ed76ce8-1111-2222-3333-444455556666"
GREENHOUSE = {
    "jobs": [
        {
            "id": 8138044,
            "title": "AI Engineer",
            "absolute_url": "https://acme.com/jobs?gh_jid=8138044",
            "location": {"name": "Bengaluru, India"},
            "content": "2-4 years of Python",
        }
    ]
}
LEVER = [
    {"id": UUID, "text": "Backend Engineer", "hostedUrl": f"https://jobs.lever.co/acme/{UUID}"}
]


@pytest.fixture
def client(db):
    with make_client() as c, respx.mock(assert_all_called=False) as api:
        api.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs").respond(json=GREENHOUSE)
        api.get("https://boards-api.greenhouse.io/v1/boards/acme").respond(json={"name": "Acme AI"})
        api.get("https://api.lever.co/v0/postings/acme").respond(json=LEVER)
        api.route().respond(404)
        yield c


def test_clean_link():
    inner = "https%3A%2F%2Fjobs.lever.co%2Facme%2F1%3Futm_source%3Dlinkedin"
    redirect = f"https://www.linkedin.com/safety/go/?url={inner}"
    assert clean_link(redirect) == "https://jobs.lever.co/acme/1"
    assert clean_link("https://acme.com/jobs?gh_jid=1&gh_src=x") == "https://acme.com/jobs?gh_jid=1"
    assert clean_link("javascript:alert(1)") == "" and clean_link("acme") == ""


@pytest.mark.parametrize(
    "link",
    [
        "https://job-boards.greenhouse.io/acme/jobs/8138044?gh_src=abc",
        "https://boards.greenhouse.io/embed/job_app?for=acme&token=8138044",
        "https://www.acme.com/careers/ai?gh_jid=8138044",  # the board is guessed from the site
    ],
)
def test_greenhouse_link_is_ready_to_fill(client, link):
    assert add_link(link, client, {}) == (True, "AI Engineer @ Acme AI")
    app = Application.objects.get()
    assert app.status == Application.Status.APPROVED
    assert app.job.company.board_token == "acme" and app.job.location == "Bengaluru, India"
    added, text = add_link(link, client, {})
    assert not added and text.startswith("Already in the pipeline (approved)")


def test_lever_link_and_closed_job(client):
    assert add_link(f"https://jobs.lever.co/acme/{UUID}/apply", client, {})[0]
    other = UUID.replace("6", "7")
    assert add_link(f"https://jobs.lever.co/acme/{other}", client, {})[1].startswith("No longer")


def test_other_sites_need_company_and_title(client):
    url = "https://globex.wd1.myworkdayjobs.com/jobs/1"
    assert add_link(url, client, {})[1].startswith("Needs the company and title")
    added, text = add_link(f"{url} | Globex | Python Developer | Pune", client, {})
    assert added and text.endswith("(apply on the site)")
    # The same role through a different link
    again = "https://careers.globex.com/9 | Globex Pvt Ltd | Python Developer"
    assert add_link(again, client, {})[1].startswith("Already in the pipeline")


def test_blocked_company_and_job_from_an_alert(client):
    Company.objects.create(name="Initech", platform="other", blocked=True)
    assert add_link("https://x.com/1 | Initech | Dev", client, {}) == (False, "Initech is blocked")

    alert = Company.objects.create(name="Acme AI", platform="other")
    job = Job.objects.create(company=alert, external_id="linkedin:1", title="AI Engineer", url="u")
    assert add_link("https://job-boards.greenhouse.io/acme/jobs/8138044", client, {})[0]
    job.refresh_from_db()
    assert job.closed_at  # no longer waits in the review queue as well


def test_page_adds_links(client, admin_client):
    links = "https://job-boards.greenhouse.io/acme/jobs/8138044\r\n\r\nnot a link"
    data = {"action": "add_links", "links": links}
    page = admin_client.post("/admin/apply/", data, follow=True).content.decode()
    assert "Added: AI Engineer @ Acme AI" in page and "Not a link" in page
