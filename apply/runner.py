"""Open each approved application's form in a real browser, fill it, and either wait for Nazir to
submit (review mode), submit it (auto mode), or only fill and screenshot (dry run).

Never solves a CAPTCHA and never guesses an answer: anything it cannot fill from the answer
bank, a rule, or a draft written from the profile is left for Nazir.
"""

import logging
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings
from django.utils import timezone
from playwright.sync_api import BrowserContext, Page, sync_playwright
from playwright.sync_api import Error as PlaywrightError

from core.models import Application
from llm import LLMError
from llm.base import JobInput
from matching.models import CandidateProfile, LearnedAnswer, ResumeVariant
from matching.scoring import _INDIA

from . import forms
from .answers import AnswerBook, looks_like_open_question, normalize
from .limits import blocked_reason
from .platforms import application_url

log = logging.getLogger(__name__)
S = Application.Status

# Playwright's sync API keeps an event loop marked as running in this thread, which Django
# mistakes for async code. Every database call here is synchronous, so the guard can go.
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")


@dataclass
class Filled:
    answers: dict = field(default_factory=dict)  # label -> {"value", "source"}
    missing: list = field(default_factory=list)  # required labels left for Nazir
    screenshot: str = ""
    watch: dict = field(default_factory=dict)  # key -> label: fields Nazir answers or may edit


def resume_path(app: Application) -> Path | None:
    variant = (
        ResumeVariant.objects.filter(key=app.resume_variant, active=True).first()
        or ResumeVariant.objects.filter(is_default=True).first()
    )
    if variant is None:
        return None
    path = Path(settings.BASE_DIR) / variant.pdf_path
    return path if path.exists() else None


def fill_form(page: Page, app: Application, book: AnswerBook, drafter, profile: dict) -> Filled:
    job = app.job
    result, filled_keys, typed = Filled(), set(), {}
    resume = resume_path(app)
    in_india = bool(_INDIA.search(job.location))
    for f in forms.read_fields(page):
        if f.kind == "file":
            if f.is_resume and resume and forms.fill(page, f, str(resume)):
                filled_keys.add(f.key)
                result.answers[f.label or "Resume"] = {"value": resume.name, "source": "resume"}
            continue
        if f.kind == "radio" or (f.kind != "checkbox" and not f.empty):
            continue
        resolved = book.resolve(f.label, job.company.name, in_india)
        value, source = (resolved.value, resolved.source) if resolved else ("", "")
        if (
            not value
            and resolved is None
            and drafter is not None
            and (f.required or f.kind == "textarea")  # optional free-text questions too
            and f.kind in ("textarea", "text")
            and looks_like_open_question(f.label)
        ):
            earlier = book.earlier_answer(f.label)  # his answer at another company, if any
            context = (
                {**profile, "earlier_answer_to_this_question": earlier} if earlier else profile
            )
            value, source = _draft(drafter, f.label, job, context)
        filled = bool(value) and forms.fill(page, f, value)
        if filled:
            filled_keys.add(f.key)
            result.answers[f.label or f.key] = {"value": value, "source": source}
            typed[f.key] = value
        if f.label and f.kind != "checkbox" and (not filled or source == "draft"):
            result.watch[f.key] = f.label
    for f in forms.read_fields(page):  # a later field (e.g. resume autofill) can clear earlier ones
        if f.key in typed and f.kind in forms.TEXT_KINDS and f.empty:
            forms.fill(page, f, typed[f.key])
    result.missing = forms.unfilled_required(page, filled_keys)
    return result


def _draft(drafter, question, job, profile) -> tuple[str, str]:
    try:
        draft = drafter.draft_answer(
            question,
            JobInput(
                job.title,
                job.company.name,
                job.location,
                job.remote,
                job.exp_min,
                job.exp_max,
                job.jd_text,
            ),
            profile,
        )
    except LLMError as exc:
        log.warning("draft failed for %r: %s", question, exc)
        return "", ""
    return (draft.answer, "draft") if draft.answerable else ("", "")


def screenshot(page: Page, app: Application, tag: str) -> str:
    folder = Path(settings.APPLY["SCREENSHOT_DIR"])
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{app.pk}_{tag}_{timezone.now():%Y%m%d_%H%M%S}.png"
    page.screenshot(path=str(path), full_page=True)
    return str(path)


def wait_for(page: Page, check, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if page.is_closed():
            return False
        if check(page):
            return True
        try:
            page.wait_for_timeout(1500)
        except PlaywrightError:  # the tab or the browser was closed
            return False
    return False


def _record(app: Application, filled: Filled):
    app.answers = filled.answers
    app.screenshot_path = filled.screenshot
    app.save(update_fields=["answers", "screenshot_path", "updated_at"])


def open_and_fill(ctx: BrowserContext, app: Application, url: str, book, drafter, profile):
    """Open the form in a new tab, fill it and record the answers. Returns (page, Filled)."""
    page = ctx.new_page()
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        # The real file input is usually hidden behind a styled button, so wait for it to exist.
        page.locator("input[type=file], button:has-text('Submit')").first.wait_for(
            state="attached", timeout=45000
        )
        filled = fill_form(page, app, book, drafter, profile)
        filled.screenshot = screenshot(page, app, "filled")
        _record(app, filled)
    except Exception:
        page.close()
        raise
    return page, filled


def process(ctx: BrowserContext, app: Application, mode: str, book, drafter, profile) -> str:
    """Handle one application. Returns a one-line outcome for the console."""
    job = app.job
    url = application_url(job)
    if url is None:
        app.move_to(S.NEEDS_HUMAN, note=f"{job.company.platform} forms are not automated yet")
        return "needs you: platform not automated"
    if mode != "dry-run" and (blocked := blocked_reason(app)):
        return f"waiting: {blocked.reason}"

    page = None
    try:
        page, filled = open_and_fill(ctx, app, url, book, drafter, profile)
        missing = "; ".join(filled.missing)

        if mode == "dry-run":
            return f"dry run: filled {len(filled.answers)} fields, missing [{missing}]"

        if mode == "review":
            print(f"  Review the form in the browser and press Submit. Missing: [{missing}]")
            if wait_for(page, forms.submitted, settings.APPLY["REVIEW_TIMEOUT_SECONDS"]):
                app.move_to(S.SUBMITTED, note="Submitted by Nazir from the pipeline's form")
                return "submitted (by you)"
            if page.is_closed():
                app.move_to(
                    S.NEEDS_HUMAN,
                    note="Tab closed in review before a confirmation was seen (skipped, or "
                    "submitted and closed too fast: use 'Mark as applied' if you sent it)",
                )
                return "needs you: tab closed in review"
            app.move_to(S.NEEDS_HUMAN, note=f"Not submitted in review. Missing: [{missing}]")
            return "needs you: not submitted in review"

        # auto
        if filled.missing:
            app.move_to(S.NEEDS_HUMAN, note=f"Required questions without an answer: [{missing}]")
            return "needs you: unanswered required questions"
        forms.submit_button(page).click()
        if wait_for(page, forms.submitted, settings.APPLY["SUCCESS_WAIT_SECONDS"]):
            app.screenshot_path = screenshot(page, app, "submitted")
            app.save(update_fields=["screenshot_path", "updated_at"])
            app.move_to(S.SUBMITTED, note="Auto-submitted")
            return "submitted (auto)"
        app.move_to(S.NEEDS_HUMAN, note="Clicked submit, no confirmation seen (CAPTCHA or error)")
        return "needs you: no confirmation after submit"
    except Exception as exc:  # one broken form must not stop the run
        log.exception("apply failed for application %s", app.pk)
        if mode != "dry-run" and app.can_move_to(S.NEEDS_HUMAN):
            app.move_to(S.NEEDS_HUMAN, note=f"Form error: {str(exc)[:300]}")
        return f"error: {str(exc)[:120]}"
    finally:
        if mode != "review" and page is not None and not page.is_closed():
            page.close()


def run(applications, mode: str, headless: bool, drafter=None) -> list[tuple[Application, str]]:
    if mode == "auto" and not settings.APPLY["AUTO_SUBMIT"]:
        raise RuntimeError("Auto mode is off. Set APPLY_AUTO_SUBMIT=true in .env to allow it.")
    book = AnswerBook()
    profile = CandidateProfile.load()
    if drafter is None:
        from llm import get_client

        try:
            drafter = get_client("draft")
        except LLMError:
            drafter = None
    results = []
    with sync_playwright() as p:
        ctx, browser = open_browser(p, headless)
        closed = []
        (browser or ctx).on("disconnected" if browser else "close", lambda _: closed.append(True))
        try:
            for app in applications:
                if closed:
                    print("Browser window closed; stopping. The rest stay approved for next run.")
                    break
                outcome = process(ctx, app, mode, book, drafter, profile)
                results.append((app, outcome))
                print(f"- {app.job.company.name} | {app.job.title}: {outcome}")
                if mode == "auto" and outcome.startswith("submitted"):
                    time.sleep(settings.APPLY["AUTO_GAP_SECONDS"])
        finally:
            _close(browser or ctx, closed)
    return results


A = Application.Agent
APPLY_PAGE = "http://localhost:8000/admin/apply/"


def open_browser(p, headless: bool):
    """The browser forms are filled in. Returns (context, browser); browser is set when the
    Windows Chrome is used, and closing it only disconnects (Chrome stays open)."""
    cfg = settings.APPLY
    if headless or cfg["BROWSER"] != "windows-chrome":
        ctx = p.chromium.launch_persistent_context(
            str(cfg["BROWSER_PROFILE_DIR"]),
            headless=headless,
            viewport=None,
            args=["--start-maximized"],
        )
        return ctx, None
    url = f"http://localhost:{cfg['CDP_PORT']}"
    try:
        browser = p.chromium.connect_over_cdp(url)  # already open from an earlier run
    except PlaywrightError:
        local = subprocess.run(
            ["cmd.exe", "/c", "echo %LOCALAPPDATA%"], capture_output=True, text=True
        ).stdout.strip()
        subprocess.Popen(
            [
                cfg["WINDOWS_CHROME"],
                f"--remote-debugging-port={cfg['CDP_PORT']}",
                f"--user-data-dir={local}\\job-pipeline-chrome",  # Chrome refuses the default
                "--start-maximized",
                "--no-first-run",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(30):
            time.sleep(1)
            try:
                browser = p.chromium.connect_over_cdp(url)
                break
            except PlaywrightError:
                pass
        else:
            raise RuntimeError(
                f"Couldn't reach the Windows Chrome on {url}. WSL needs mirrored networking: "
                "see docs/wslconfig.example."
            ) from None
    return (browser.contexts[0] if browser.contexts else browser.new_context()), browser


def _close(ctx, closed: list):
    """Close Playwright's Chromium, or disconnect from the Windows Chrome (which stays open)."""
    if closed:
        return
    try:
        ctx.close()
    except PlaywrightError:  # the window was closed first
        pass


def serve_once(ctx: BrowserContext, tabs: dict, book, drafter, profile) -> list[str]:
    """One pass of the browser helper. Opens the forms requested on the Apply page: "Open &
    autofill" fills and leaves Submit to Nazir; "Apply to all automatically" also presses Submit.
    Forms it can't finish stay open with the reason and move to "needs human". A tab showing the
    confirmation page marks its application submitted. Returns lines to print."""
    lines = []
    requested = Application.objects.filter(
        agent_state__in=(A.REQUESTED, A.AUTO), status__in=(S.APPROVED, S.NEEDS_HUMAN)
    ).select_related("job__company")
    for app in requested:
        name = f"{app.job.company.name} | {app.job.title}"
        auto = app.agent_state == A.AUTO
        url = application_url(app.job)
        if url is None:
            _hand_over(app, A.FAILED, "This platform's forms are not automated: apply on the site")
            lines.append(f"- {name}: not automated, apply on the site")
            continue
        if blocked := blocked_reason(app):
            if blocked.hand_over:
                _hand_over(app, A.FAILED, f"Not sent: {blocked.reason}")
                lines.append(f"- {name}: not sent, {blocked.reason}")
            elif app.agent_note != f"Waiting: {blocked.reason}":  # stays queued until then
                app.set_agent(app.agent_state, f"Waiting: {blocked.reason}")
            continue
        app.set_agent(A.FILLING)
        try:
            page, filled = open_and_fill(ctx, app, url, book, drafter, profile)
        except Exception as exc:
            log.exception("could not fill application %s", app.pk)
            _hand_over(app, A.FAILED, f"Could not fill the form: {exc}")
            lines.append(f"- {name}: could not fill ({str(exc)[:80]})")
            continue
        missing = "; ".join(filled.missing)
        if auto and not missing:
            forms.submit_button(page).click()
            if wait_for(page, forms.submitted, settings.APPLY["SUCCESS_WAIT_SECONDS"]):
                app.screenshot_path = screenshot(page, app, "submitted")
                app.save(update_fields=["screenshot_path", "updated_at"])
                app.move_to(S.SUBMITTED, note="Submitted automatically from the Apply page")
                app.set_agent(A.IDLE)
                page.close()
                lines.append(f"- {name}: submitted automatically")
                continue
            note = "Submit didn't go through (probably a CAPTCHA puzzle): finish it in its tab"
        else:
            note = f"Still to answer: {missing}" if missing else ""
        if auto:
            _hand_over(app, A.OPEN, note)
        else:
            app.set_agent(A.OPEN, note)
            page.bring_to_front()
        tabs[app.pk] = Tab(page, filled.watch)
        lines.append(f"- {name}: {note or 'filled, finish it in the browser'}")

    for pk, tab in list(tabs.items()):
        app = Application.objects.select_related("job__company").get(pk=pk)
        name = f"{app.job.company.name} | {app.job.title}"
        if app.status not in (S.APPROVED, S.NEEDS_HUMAN):  # marked applied or skipped on the page
            del tabs[pk]
            if app.status == S.SUBMITTED:
                _learn(app, tab, book)
            app.set_agent(A.IDLE)
        elif tab.page.is_closed():
            del tabs[pk]
            app.set_agent(A.IDLE, "Tab closed before a confirmation was seen")
        elif forms.submitted(tab.page):
            del tabs[pk]
            learned = _learn(app, tab, book)
            app.move_to(S.SUBMITTED, note="Submitted by Nazir from the Apply page")
            app.set_agent(A.IDLE)
            lines.append(
                f"- {name}: submitted" + (f", learned {learned} answer(s)" if learned else "")
            )
        else:
            _note_values(tab)
    return lines


@dataclass
class Tab:
    """A form open in the helper, and what Nazir has put in the fields the pipeline left to him
    (or drafted), so those answers can be learned once the application goes through."""

    page: Page
    watch: dict  # key -> label
    seen: dict = field(default_factory=dict)  # key -> latest value in that field


def _note_values(tab: Tab):
    try:
        for f in forms.read_fields(tab.page):
            if f.key in tab.watch and f.value:
                tab.seen[f.key] = f.value
    except PlaywrightError:  # the tab is navigating or closing
        pass


def _learn(app: Application, tab: Tab, book: AnswerBook) -> int:
    """Save Nazir's answers from a submitted form so the same questions are answered next time."""
    company = app.job.company.name
    answers = dict(app.answers)
    for key, value in tab.seen.items():
        label = tab.watch[key]
        known, _ = LearnedAnswer.objects.update_or_create(
            question=normalize(label)[:300],
            defaults={
                "label": label[:300],
                "answer": value,
                "company": company,
                "open_question": looks_like_open_question(label),
            },
        )
        book.learned[known.question] = known
        answers[label] = {"value": value, "source": "you"}
    app.answers = answers
    app.save(update_fields=["answers", "updated_at"])
    return len(tab.seen)


def _hand_over(app: Application, state: str, note: str):
    """Leave this one for Nazir: it shows under "Needs you" with the reason."""
    if app.status == S.APPROVED:
        app.move_to(S.NEEDS_HUMAN, note=note)
    app.set_agent(state, note)


def serve(drafter=None):
    """Keep one browser open with the Apply page in its first tab, and fill forms on request."""
    # States left behind by a helper that was stopped mid-way (queued requests are kept).
    Application.objects.filter(agent_state__in=(A.FILLING, A.OPEN)).update(
        agent_state=A.IDLE, agent_note=""
    )
    book, profile = AnswerBook(), CandidateProfile.load()
    if drafter is None:
        from llm import get_client

        try:
            drafter = get_client("draft")
        except LLMError:
            drafter = None
    tabs: dict[int, Tab] = {}
    with sync_playwright() as p:
        ctx, browser = open_browser(p, headless=False)
        closed = []
        (browser or ctx).on("disconnected" if browser else "close", lambda _: closed.append(True))
        home = ctx.pages[0] if ctx.pages else ctx.new_page()
        for attempt in range(45):  # the website container takes a few seconds after `up -d`
            try:
                home.goto(APPLY_PAGE)
                break
            except PlaywrightError:
                if attempt == 0:
                    print("Waiting for the website on localhost:8000 to start...")
                time.sleep(2)
        else:
            print(f"The website didn't answer; open {APPLY_PAGE} once it's up.")
        print(f"Browser helper running. Apply page: {APPLY_PAGE}  (Ctrl+C to stop)")
        try:
            while not closed:
                for line in serve_once(ctx, tabs, book, drafter, profile):
                    print(line)
                # Waiting through Playwright keeps it noticing closed tabs and windows.
                tab = next(iter(tabs.values()), None)
                pump = home if not home.is_closed() else (tab.page if tab else None)
                try:
                    pump.wait_for_timeout(1500) if pump else time.sleep(1.5)
                except PlaywrightError:
                    time.sleep(1.5)
        except KeyboardInterrupt:
            pass
        finally:
            Application.objects.filter(pk__in=list(tabs)).update(agent_state=A.IDLE)
            _close(browser or ctx, closed)
    print("Browser helper stopped.")
