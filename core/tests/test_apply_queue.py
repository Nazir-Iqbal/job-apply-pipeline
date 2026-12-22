import pytest

from core.models import Application, Company, Job


@pytest.fixture
def staff_client(client, django_user_model):
    client.force_login(django_user_model.objects.create_superuser("nazir", "x@example.com", "pw"))
    return client


@pytest.fixture
def apps(db):
    gh = Company.objects.create(name="Acme", platform="greenhouse", board_token="acme")
    sr = Company.objects.create(name="Beta", platform="smartrecruiters", board_token="beta")
    out = []
    for i, company in enumerate((gh, sr)):
        job = Job.objects.create(company=company, external_id=str(i), title=f"AI Eng {i}", url="u")
        out.append(Application.objects.create(job=job, status=Application.Status.APPROVED))
    Application.objects.create(
        job=Job.objects.create(company=gh, external_id="9", title="Done", url="u"),
        status=Application.Status.SUBMITTED,
    )
    return out


def test_lists_jobs_to_apply(staff_client, apps):
    apps[1].move_to("needs_human", note="CAPTCHA puzzle")
    resp = staff_client.get("/admin/apply/")
    assert resp.status_code == 200
    sections = {heading: rows for heading, _, rows in resp.context["sections"]}
    assert [(a.pk, auto) for a, auto in sections["Ready to apply"]] == [(apps[0].pk, True)]
    # SmartRecruiters forms are not automated; the reason shows from the latest event
    assert [(a.pk, auto) for a, auto in sections["Needs you"]] == [(apps[1].pk, False)]
    assert b"CAPTCHA puzzle" in resp.content and b"Apply on site" in resp.content
    assert resp.context["automatable"] == 1
    assert b'id="pipeline-nav"' in resp.content  # nav bar on every admin page


def test_apply_to_all_queues_automatable_jobs(staff_client, apps):
    staff_client.post("/admin/apply/", {"action": "auto_all"})
    states = [Application.objects.get(pk=a.pk).agent_state for a in apps]
    assert states == ["auto", ""]  # the SmartRecruiters job is left for the site


def test_admin_list_shows_state_and_reason(staff_client, apps):
    apps[0].move_to("needs_human", note="Still to answer: Visa")
    resp = staff_client.get("/admin/core/application/?status__exact=needs_human")
    assert resp.status_code == 200 and b"Still to answer: Visa" in resp.content


def test_open_requests_the_helper_and_json_shows_it(staff_client, apps):
    staff_client.post("/admin/apply/", {"id": apps[0].pk, "action": "open"})
    apps[0].refresh_from_db()
    assert apps[0].agent_state == "requested"
    data = staff_client.get("/admin/apply/?format=json").json()
    assert data[str(apps[0].pk)][:3] == ["approved", "Waiting for the browser helper", "requested"]
    assert set(data) == {str(a.pk) for a in apps}


def test_mark_applied_and_skip(staff_client, apps):
    staff_client.post("/admin/apply/", {"id": apps[0].pk, "action": "applied"})
    staff_client.post("/admin/apply/", {"id": apps[1].pk, "action": "skip"})
    statuses = [Application.objects.get(pk=a.pk).status for a in apps]
    assert statuses == ["submitted", "skipped"]
    assert Application.objects.get(pk=apps[0].pk).submitted_at is not None
