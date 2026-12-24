"""The Apply page's buttons, clicked in Chromium driven by Playwright like the browser helper.
Playwright cancels confirm() popups, so the page must confirm on its own."""

import pytest
from django.db import connections
from playwright.sync_api import sync_playwright

import apply.runner  # noqa: F401  (allows Django calls alongside Playwright's event loop)
from core.models import Application, Company, Job


@pytest.fixture
def app_row(transactional_db):
    company = Company.objects.create(name="Acme", platform="greenhouse", board_token="acme")
    job = Job.objects.create(company=company, external_id="1", title="AI Engineer", url="u")
    return Application.objects.create(job=job, status=Application.Status.APPROVED)


def test_skip_needs_two_clicks_and_works(app_row, live_server, admin_client):
    session = admin_client.cookies["sessionid"].value
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context()
        ctx.add_cookies([{"name": "sessionid", "value": session, "url": live_server.url}])
        page = ctx.new_page()
        page.goto(f"{live_server.url}/admin/apply/")
        skip = page.locator("button[value=skip]")

        skip.click()
        assert skip.inner_text() == "Click again to skip"
        app_row.refresh_from_db()
        assert app_row.status == Application.Status.APPROVED  # one click does nothing yet

        with page.expect_navigation():
            skip.click()
        browser.close()
        connections.close_all()
    app_row.refresh_from_db()
    assert app_row.status == Application.Status.SKIPPED
