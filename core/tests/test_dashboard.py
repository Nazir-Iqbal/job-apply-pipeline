import pytest
from django.utils import timezone

from core.models import Application, Company, Job


@pytest.fixture
def staff_client(client, django_user_model):
    user = django_user_model.objects.create_superuser("nazir", "x@example.com", "pw")
    client.force_login(user)
    return client


def test_dashboard_counts_applications(staff_client, settings):
    settings.PIPELINE = {**settings.PIPELINE, "DAILY_APPLY_CAP": 50}
    company = Company.objects.create(name="Acme", platform="lever", board_token="acme")
    jobs = [
        Job.objects.create(
            company=company, title=f"AI Engineer {i}", url=f"https://x/{i}", location="Pune, India"
        )
        for i in range(3)
    ]
    sent = Application.objects.create(job=jobs[0])
    sent.move_to("approved")
    sent.move_to("submitted", note="Applied by hand")
    waiting = Application.objects.create(job=jobs[1])
    waiting.move_to("approved")
    Application.objects.create(job=jobs[2]).move_to("skipped")

    resp = staff_client.get("/admin/dashboard/")

    assert resp.status_code == 200
    ctx = resp.context
    assert (ctx["sent_today"], ctx["cap"], ctx["sent_total"]) == (1, 50, 1)
    funnel = {key: n for key, _, n in ctx["funnel"]}
    assert funnel["approved"] == 1 and funnel["submitted"] == 1 and funnel["skipped"] == 1
    assert ctx["open_india"] == 3
    assert b"1 / 50" in resp.content
    assert sent.submitted_at <= timezone.now()


def test_dashboard_needs_login(client):
    assert client.get("/admin/dashboard/").status_code == 302
    assert client.get("/").url == "/admin/dashboard/"
