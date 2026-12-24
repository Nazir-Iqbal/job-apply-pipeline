"""Open each approved application's form in a real browser, fill it, and either wait for Nazir to
submit (review mode), submit it (auto mode), or only fill and screenshot (dry run).

Never solves a CAPTCHA and never guesses an answer: anything it cannot fill from the answer
bank, a rule, or a draft written from the profile is left for Nazir.
"""

import logging
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings
from django.utils import timezone
from playwright.sync_api import BrowserContext, Page, sync_playwright
from playwright.sync_api import Error as PlaywrightError

from core import inbox
from core.models import Application
from llm import LLMError
from llm.base import JobInput
from matching.models import CandidateProfile, LearnedAnswer, ResumeVariant
from matching.places import works_from_india

from . import email_codes, forms
from .answers import JOB_SPECIFIC, AnswerBook, looks_like_open_question, normalize, question_key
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
    watch: dict = field(default_factory=dict)  # key -> Watched: every question on the form
    unanswered: list = field(default_factory=list)  # required fields with no known answer


@dataclass
class Watched:
    label: str
    kind: str
    value: str  # what the pipeline left in the field
    source: str  # "" when it left the field empty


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
    in_india = works_from_india(job.location)
    sources = {}
    for f in forms.read_fields(page):
        if f.kind == "file":
            if f.is_resume and resume and forms.fill(page, f, str(resume)):
                filled_keys.add(f.key)
                result.answers[f.label or "Resume"] = {"value": resume.name, "source": "resume"}
            continue
        if not f.empty:
            continue
        resolved = _resolve(book, f, job.company.name, in_india)
        value, source = (resolved.value, resolved.source) if resolved else ("", "")
        if (
            not value
            and resolved is None
            and drafter is not None
            and (f.required or f.kind == "textarea")  # optional free-text questions too
            and f.kind in ("textarea", "text")
            and looks_like_open_question(f.label)
        ):
            earlier = book.earlier_answer(
                f.label, job.company.name
            )  # his answer at another company, if any
            context = (
                {**profile, "earlier_answer_to_this_question": earlier} if earlier else profile
            )
            value, source = _draft(drafter, f.label, job, context)
        filled = bool(value) and forms.fill(page, f, value)
        if filled:
            filled_keys.add(f.key)
            result.answers[f.label or f.key] = {"value": value, "source": source}
            typed[f.key] = value
            sources[f.key] = source
        elif not value and f.required:
            result.unanswered.append(f)
    for f in forms.read_fields(page):  # a later field (e.g. resume autofill) can clear earlier ones
        if f.key in typed and f.empty:
            forms.fill(page, f, typed[f.key])
    result.watch = {
        f.key: Watched(f.label, f.kind, f.value, sources.get(f.key, ""))
        for f in forms.read_fields(page)
        if f.label and f.kind != "file"
    }
    result.missing = forms.unfilled_required(page, filled_keys)
    return result


def _resolve(book: AnswerBook, f: forms.Field, company: str, in_india: bool):
    """The answer for one field. Tick boxes are declarations, so they are only ticked for a
    privacy acknowledgement or when Nazir ticked the same ones on an earlier form."""
    alone = len(f.options) == 1  # one box or button to agree with the text above it
    if f.kind not in ("checkbox", "checkboxes") and not alone:
        return book.resolve(f.label, company, in_india)
    labels = [f.label] + ([f.options[0]["label"]] if alone else [])
    privacy = re.search(r"privacy|personal (data|information)", " ".join(labels), re.I)
    for label in labels:
        found = book.resolve(label, company, in_india)
        if found and (
            found.source in ("learned", "bank:demographics")
            or (found.source == "bank:privacy_ack" and privacy)
        ):
            return found
    return None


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
APPLY_PAGE = "http://localhost:8000/admin/apply/"  # where Nazir clicks; the helper only reads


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


def serve_once(
    ctx: BrowserContext, tabs: dict, book, drafter, profile, flagged: set | None = None
) -> list[str]:
    """One pass of the browser helper. Opens the forms requested on the Apply page: "Open &
    autofill" fills and leaves Submit to Nazir; "Apply to all automatically" also presses Submit.
    Forms it can't finish stay open with the reason, move to "needs human" and come to the front.
    Once a platform flags a submission as spam (in `flagged`, kept for the helper's session), the
    batch stops pressing Submit on that platform's forms. A tab showing the
    confirmation page marks its application submitted. Returns lines to print."""
    lines = []
    requested = Application.objects.filter(
        agent_state__in=(A.REQUESTED, A.AUTO), status__in=(S.APPROVED, S.NEEDS_HUMAN)
    ).select_related("job__company")
    for app in requested:
        lines += _check_tabs(tabs, book)  # forms Nazir finished while others were being filled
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
        tab = Tab(page, filled.watch, auto=auto, unanswered=filled.unanswered)
        forms.watch(page, tab.note, tab.confirmed)
        missing = "; ".join(filled.missing)
        platform = app.job.company.get_platform_display()
        flagged = flagged if flagged is not None else set()
        if auto and not missing and platform in flagged:
            note = (
                f"Not submitted: {platform} flagged an earlier submission as spam. Apply from "
                "your everyday Chrome (job link), then Mark applied"
            )
        elif auto and not missing:
            clicked_at = timezone.now()
            forms.submit_button(page).click()
            done = wait_for(
                page,
                lambda pg: forms.submitted(pg) or forms.flagged(pg) or bool(forms.code_boxes(pg)),
                settings.APPLY["SUCCESS_WAIT_SECONDS"],
            )
            if done and not forms.submitted(page) and forms.code_boxes(page):
                if _enter_emailed_code(app, page, clicked_at):
                    lines.append(f"- {name}: entered the security code from the email")
                    done = wait_for(
                        page,
                        lambda pg: forms.submitted(pg) or forms.flagged(pg),
                        settings.APPLY["SUCCESS_WAIT_SECONDS"],
                    )
            if done and forms.submitted(page):
                _learn(app, tab, book)
                app.screenshot_path = screenshot(page, app, "submitted")
                app.save(update_fields=["screenshot_path", "updated_at"])
                app.move_to(S.SUBMITTED, note="Submitted automatically from the Apply page")
                app.set_agent(A.IDLE)
                _close_tab(page)
                lines.append(f"- {name}: submitted automatically")
                continue
            if forms.flagged(page):
                flagged.add(platform)
                note = (
                    f"{platform} flagged this as possible spam. Apply from your everyday Chrome "
                    f"(job link), then Mark applied. Other {platform} jobs won't be submitted "
                    "automatically this session"
                )
            elif forms.code_boxes(page):
                note = (
                    "Needs you: enter the security code from your email (the pipeline couldn't "
                    "read it) and press Submit"
                )
            else:
                note = "Needs you: solve the CAPTCHA (or fix the form) in its tab and press Submit"
        else:
            note = f"Still to answer: {missing}" if missing else ""
        if auto and platform in flagged:  # to be sent from the everyday Chrome: nothing to do here
            _hand_over(app, A.FAILED, note)
            _close_tab(page)
            lines.append(f"- {name}: {note}")
            continue
        if auto:
            _hand_over(app, A.OPEN, note)
        else:
            app.set_agent(A.OPEN, note)
        if not auto or "Needs you" in note or "Still to answer" in note:
            page.bring_to_front()  # call Nazir to the form that needs him
            print("\a", end="", flush=True)  # terminal bell
        tabs[app.pk] = tab
        lines.append(f"- {name}: {note or 'filled, finish it in the browser'}")

    return lines + _check_tabs(tabs, book)


def _close_tab(page: Page):
    """Close a tab that is done. Chrome quits with its last tab, so leave an empty one."""
    if page.is_closed():
        return
    if len(page.context.pages) == 1:
        page.context.new_page()
    page.close()


def _check_tabs(tabs: dict, book) -> list[str]:
    """Look at the open forms: learn from, record and close the ones Nazir finished."""
    lines, learned_any = [], 0
    for pk, tab in list(tabs.items()):
        app = Application.objects.select_related("job__company").get(pk=pk)
        name = f"{app.job.company.name} | {app.job.title}"
        if app.status not in (S.APPROVED, S.NEEDS_HUMAN):  # marked applied or skipped on the page
            del tabs[pk]
            if app.status == S.SUBMITTED:
                learned_any += _learn(app, tab, book)
            app.set_agent(A.IDLE)
            _close_tab(tab.page)
        elif tab.page.is_closed() and not tab.sent:
            del tabs[pk]
            learned = _learn(app, tab, book, drafts=False)  # keep what he filled in anyway
            learned_any += learned
            app.set_agent(A.IDLE, "Tab closed before a confirmation was seen")
            if learned:
                lines.append(f"- {name}: tab closed, learned {learned} answer(s)")
        elif tab.sent or forms.submitted(tab.page):
            del tabs[pk]
            learned = _learn(app, tab, book)
            learned_any += learned
            _close_tab(tab.page)
            app.move_to(S.SUBMITTED, note="Submitted by Nazir from the Apply page")
            app.set_agent(A.IDLE)
            lines.append(
                f"- {name}: submitted" + (f", learned {learned} answer(s)" if learned else "")
            )
        else:
            if not tab.code_tried and forms.code_boxes(tab.page):  # Nazir pressed Submit
                tab.code_tried = True
                if _enter_emailed_code(app, tab.page, tab.opened):
                    lines.append(f"- {name}: entered the security code from the email")
                else:
                    app.set_agent(A.OPEN, "Needs you: enter the security code from your email")
                    tab.page.bring_to_front()
                    print("\a", end="", flush=True)
            _note_values(tab)
    if learned_any:
        _retry_answered(tabs, book)
    return lines


def _retry_answered(tabs: dict, book):
    """Forms of the automatic batch that waited for an answer Nazir has now given on another form
    go back in the queue, to be filled and submitted. Forms he has started on are left to him."""
    for pk, tab in list(tabs.items()):
        if not tab.auto or not tab.unanswered or tab.touched():
            continue
        app = Application.objects.select_related("job__company").get(pk=pk)
        company, in_india = app.job.company.name, works_from_india(app.job.location)
        found = [_resolve(book, f, company, in_india) for f in tab.unanswered]
        if all(r and r.value for r in found):
            del tabs[pk]
            app.set_agent(A.AUTO, "Answered on another form: trying again")
            _close_tab(tab.page)


def _enter_emailed_code(app: Application, page: Page, since) -> bool:
    """Read the code the site just emailed and type it in. The first time a code box shows up
    its markup is logged and screenshotted, to check the detection on real forms."""
    log.info("code boxes on %s: %s", app.job.company.name, forms.code_boxes(page))
    screenshot(page, app, "code")
    code = email_codes.fetch_code(app.job.company.name, since, settings.APPLY["CODE_WAIT_SECONDS"])
    return bool(code) and forms.enter_code(page, code)


@dataclass
class Tab:
    """A form open in the helper, and what Nazir has put in the fields the pipeline left to him
    (or drafted), so those answers can be learned once the application goes through."""

    page: Page
    watch: dict  # key -> Watched
    seen: dict = field(default_factory=dict)  # key -> latest value in that field
    opened: object = field(default_factory=timezone.now)  # codes emailed after this are his
    code_tried: bool = False
    auto: bool = False  # opened by "Apply to all automatically"
    unanswered: list = field(default_factory=list)  # required fields with no known answer
    sent: bool = False  # the confirmation was shown

    def confirmed(self):
        self.sent = True

    def touched(self) -> bool:
        """Nazir has put something in this form himself."""
        return any(not _same(v, self.watch[k].value) for k, v in self.seen.items())

    def note(self, fields: list):
        for f in fields:
            if f.key not in self.watch:
                continue
            if f.value:
                self.seen[f.key] = f.value
            elif f.kind in ("checkbox", "checkboxes"):  # unticked again
                self.seen.pop(f.key, None)


def _note_values(tab: Tab):
    try:
        tab.note(forms.read_fields(tab.page))
    except PlaywrightError:  # the tab is navigating or closing
        pass


def _same(a: str, b: str) -> bool:
    """Equal apart from formatting (a phone box adds spaces to the number)."""
    return re.sub(r"\W", "", a).lower() == re.sub(r"\W", "", b).lower()


def _learn(app: Application, tab: Tab, book: AnswerBook, drafts: bool = True) -> int:
    """Save the answers Nazir gave or corrected, in any kind of field, plus drafts he sent
    (drafts=True), so the same questions are answered next time."""
    company = app.job.company.name
    answers, learned = dict(app.answers), 0
    for key, value in tab.seen.items():
        w = tab.watch[key]
        if _same(value, w.value):
            if w.source != "draft" or not drafts:
                continue
        else:
            answers[w.label] = {"value": value, "source": "you"}
        # Visa and location rules depend on the job's country: his change is for this job only.
        if w.source.startswith("rule:") or JOB_SPECIFIC.search(normalize(w.label)):
            continue
        written = w.kind in forms.TEXT_KINDS and looks_like_open_question(w.label)
        about_them = company.lower() in f"{w.label} {value}".lower()
        known, _ = LearnedAnswer.objects.update_or_create(
            question=question_key(w.label, company),
            defaults={
                "label": w.label[:300],
                "answer": value,
                "company": company,
                "open_question": written
                and (w.kind == "textarea" or len(value) > 80 or about_them),
            },
        )
        book.learned[known.question] = known
        learned += 1
    app.answers = answers
    app.save(update_fields=["answers", "updated_at"])
    return learned


def _hand_over(app: Application, state: str, note: str):
    """Leave this one for Nazir: it shows under "Needs you" with the reason."""
    if app.status == S.APPROVED:
        app.move_to(S.NEEDS_HUMAN, note=note)
    app.set_agent(state, note)


def _has_work() -> bool:
    """A form is waiting to be opened, and no limit is holding it back."""
    pending = Application.objects.filter(
        agent_state__in=(A.REQUESTED, A.AUTO), status__in=(S.APPROVED, S.NEEDS_HUMAN)
    ).select_related("job__company")
    for app in pending:
        blocked = blocked_reason(app) if application_url(app.job) else None
        if blocked is None or blocked.hand_over:
            return True
    return False


def _quit(ctx, browser):
    """Close the browser: Playwright's Chromium, or the Windows Chrome itself."""
    try:
        if browser is not None:
            browser.new_browser_cdp_session().send("Browser.close")
            browser.close()  # disconnect
        else:
            ctx.close()
    except PlaywrightError:  # already closed
        pass


def serve(drafter=None):
    """Wait for clicks on the Apply page. The browser opens when there is work (Open & autofill,
    or Apply to all automatically) and closes once nothing is left: every form submitted,
    skipped, or handed to Nazir and finished. Closing the window stops the batch. Runs until
    Ctrl+C."""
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
    try:
        with inbox.open_inbox():
            print("Inbox connected: emailed security codes are entered for you.")
    except inbox.InboxError as exc:
        print(f"Security codes won't be entered for you: {exc}")
    tabs: dict[int, Tab] = {}
    flagged: set[str] = set()  # platforms that flagged a submission as spam this session
    session = None  # (ctx, browser, closed) while the browser is open
    print(f"Browser helper running. Use the Apply page: {APPLY_PAGE}  (Ctrl+C to stop)")
    with sync_playwright() as p:
        try:
            while True:
                if session is None:
                    if not _has_work():
                        time.sleep(2)
                        continue
                    ctx, browser = open_browser(p, headless=False)
                    closed = []
                    owner = browser or ctx
                    event = "disconnected" if browser else "close"
                    owner.on(event, lambda _, flag=closed: flag.append(True))
                    session = (ctx, browser, closed)
                    print("Opening the browser.")
                ctx, browser, closed = session
                if closed:  # Nazir closed the window: stop this batch
                    Application.objects.filter(
                        agent_state__in=(A.REQUESTED, A.AUTO, A.FILLING, A.OPEN)
                    ).update(agent_state=A.IDLE, agent_note="Stopped: the browser was closed")
                    tabs.clear()
                    session = None
                    print("Browser closed: batch stopped. Waiting for the next click.")
                    continue
                for line in serve_once(ctx, tabs, book, drafter, profile, flagged):
                    print(line)
                if not tabs and not _has_work():
                    _quit(ctx, browser)
                    session = None
                    print("All done: browser closed. Waiting for the next click.")
                    continue
                # Waiting through Playwright keeps it noticing closed tabs and windows.
                tab = next(iter(tabs.values()), None)
                pump = tab.page if tab else (ctx.pages[0] if ctx.pages else None)
                try:
                    pump.wait_for_timeout(1500) if pump else time.sleep(1.5)
                except PlaywrightError:
                    time.sleep(1.5)
        except KeyboardInterrupt:
            pass
        finally:
            Application.objects.filter(pk__in=list(tabs)).update(agent_state=A.IDLE)
            if session:
                _quit(session[0], session[1])
    print("Browser helper stopped.")
