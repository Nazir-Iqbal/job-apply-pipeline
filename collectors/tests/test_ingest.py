from decimal import Decimal

import pytest
import respx
from django.core.management import call_command

from collectors.ingest import upsert_jobs
from collectors.platforms import RawJob
from collectors.tasks import collect_all
from core.models import Company, Job, PipelineRun


@pytest.fixture
def company(db):
    return Company.objects.create(name="Acme", platform="lever", board_token="acme")


def raw(eid, title="Backend Engineer", jd="2-4 years of Python. 12 - 18 LPA", location="Pune"):
    return RawJob(
        external_id=eid, title=title, url=f"https://x/{eid}", location=location, jd_text=jd
    )


def test_new_jobs_are_stored_with_parsed_fields(company):
    counts = upsert_jobs(company, [raw("a"), raw("b", title="Recruiter")], source="lever")
    assert counts == {"fetched": 2, "kept": 1, "new": 1, "updated": 0, "duplicates": 0, "closed": 0}
    job = Job.objects.get()
    assert (job.exp_min, job.exp_max) == (2, 4)
    assert job.salary_min_lpa == Decimal("12")
    assert job.sources == ["lever"]


def test_second_run_updates_instead_of_duplicating(company):
    upsert_jobs(company, [raw("a")], source="lever")
    counts = upsert_jobs(company, [raw("a", jd="3+ years of Python")], source="lever")
    assert counts["updated"] == 1 and counts["new"] == 0
    assert Job.objects.get().exp_min == 3


def test_same_jd_posted_per_city_stays_separate(company):
    jobs = [raw("blr", location="Bengaluru, India"), raw("sf", location="San Francisco")]
    counts = upsert_jobs(company, jobs, source="lever")
    assert counts["new"] == 2 and counts["duplicates"] == 0
    counts = upsert_jobs(company, list(reversed(jobs)), source="lever")
    assert counts["updated"] == 2 and counts["duplicates"] == 0
    assert Job.objects.get(external_id="blr").location == "Bengaluru, India"


def test_repost_with_new_id_is_treated_as_duplicate(company):
    upsert_jobs(company, [raw("a")], source="lever")
    counts = upsert_jobs(company, [raw("a2")], source="lever")
    assert counts["duplicates"] == 1 and counts["closed"] == 0
    assert Job.objects.get().external_id == "a2"
    counts = upsert_jobs(company, [raw("a2")], source="lever")
    assert counts["updated"] == 1 and counts["duplicates"] == 0
    assert Job.objects.count() == 1


def test_missing_jobs_are_closed_and_reopen_if_back(company):
    upsert_jobs(company, [raw("a"), raw("b", title="AI Engineer", jd="LLM")], source="lever")
    counts = upsert_jobs(company, [raw("a")], source="lever")
    assert counts["closed"] == 1
    assert not Job.objects.get(external_id="b").is_open
    upsert_jobs(company, [raw("a"), raw("b", title="AI Engineer", jd="LLM")], source="lever")
    assert Job.objects.get(external_id="b").is_open


def test_jobs_from_other_sources_are_not_closed(company):
    other = Job.objects.create(company=company, title="AI Engineer", url="https://x/o")
    other.sources = ["linkedin_alert"]
    other.save()
    upsert_jobs(company, [raw("a")], source="lever")
    other.refresh_from_db()
    assert other.is_open


@respx.mock
def test_collect_all_skips_failing_company(db, settings):
    settings.COLLECT_DELAY_SECONDS = 0
    Company.objects.create(name="Good", platform="lever", board_token="good")
    Company.objects.create(name="Gone", platform="lever", board_token="gone")
    Company.objects.create(name="Blocked", platform="lever", board_token="blk", blocked=True)
    respx.get("https://api.lever.co/v0/postings/good").respond(
        json=[
            {
                "id": "1",
                "text": "Python Developer",
                "hostedUrl": "https://jobs.lever.co/good/1",
                "categories": {"location": "Pune"},
                "descriptionPlain": "Django",
            }
        ]
    )
    respx.get("https://api.lever.co/v0/postings/gone").respond(404)

    counts = collect_all()

    assert counts["companies"] == 2
    assert counts["companies_ok"] == 1 and counts["companies_failed"] == 1
    assert counts["new"] == 1
    assert "Gone" in counts["errors"][0]
    assert PipelineRun.objects.get(stage="collect").result == PipelineRun.Result.OK


@respx.mock
def test_collect_all_fails_when_every_company_fails(db, settings):
    settings.COLLECT_DELAY_SECONDS = 0
    Company.objects.create(name="Gone", platform="lever", board_token="gone")
    respx.get("https://api.lever.co/v0/postings/gone").respond(500)
    with pytest.raises(RuntimeError):
        collect_all()
    assert PipelineRun.objects.get(stage="collect").result == PipelineRun.Result.FAILED


def test_load_companies_upserts(db, tmp_path):
    csv_file = tmp_path / "seed.csv"
    csv_file.write_text(
        "name,platform,board_token,priority,notes\nAcme,lever,acme,1,\nBeta,ashby,beta,,\n"
    )
    call_command("load_companies", str(csv_file))
    call_command("load_companies", str(csv_file))
    assert Company.objects.count() == 2
    assert Company.objects.get(board_token="beta").priority == 2
