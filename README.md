# job-apply-pipeline

Personal pipeline that collects Python AI engineer and backend jobs, scores them against my resume,
prepares applications for one-click review, submits them and tracks replies. Runs on my WSL laptop.

Built in phases (no fixed dates): 0 Setup · 1 Collect · 2 Score and review · 3 Compare models ·
4 Apply · 5 Track and digest. Done: **phases 0, 1, 2 and 4**.

## Run it

Needs Docker (Docker Desktop with WSL integration on, or Docker Engine inside WSL).

```bash
cp .env.example .env            # then set DJANGO_SECRET_KEY
docker compose up -d --build
docker compose exec web python manage.py createsuperuser
docker compose exec web python manage.py load_companies     # target companies from data/
```

Dashboard: http://localhost:8000 (applications sent today against the daily cap of 50, where each
application stands, review queue size, last pipeline runs). Admin / review console:
http://localhost:8000/admin

Postgres is published on host port **5433** (WSL's own Postgres uses 5432).

## Collecting jobs

Celery Beat runs `collectors.tasks.collect_all` every morning at 06:00 IST. Collectors cover
Greenhouse, Lever, Ashby and SmartRecruiters. Each run shows up
under **Pipeline runs** in the admin with its counts and any per-company errors.

```bash
docker compose exec web python manage.py collect                    # all companies, now
docker compose exec web python manage.py collect --company Postman  # one company
docker compose exec web python manage.py find_board razorpay groww  # which platform a company uses
docker compose exec web python manage.py find_board razorpay --csv  # rows for data/companies_seed.csv
```

Add companies by appending rows to `data/companies_seed.csv` and running `load_companies` again.

## Job alerts from Naukri, LinkedIn and others

Turn on email job alerts on the job sites, sent to `GMAIL_ADDRESS`. The pipeline reads them with
the morning run and at 10:15, 14:15 and 19:15 (`collectors.tasks.read_job_alerts`): it finds the
job links, has the LLM pick out title, company, place, experience and pay, and adds the jobs to
the same scoring and review as the rest. Supported: Naukri, LinkedIn, Instahyre, Indeed, Hirist,
Foundit, Cutshort. The inbox is only read, and the sites themselves are never fetched, so these
jobs have the alert's summary instead of the full description, and you apply on the site.

```bash
docker compose exec web python manage.py read_alerts --days 14   # now, looking back 14 days
```

**Alert emails** in admin lists each email read, the jobs found and any problem. Needs a Gmail app
password (`GMAIL_APP_PASSWORD`, 16 letters), not the account password.

## Scoring and the review console

After each successful collection, `matching.tasks.score_jobs` runs three steps:

1. **Rules** drop titles that are not Python AI or backend roles, senior or staff titles, titles
   naming another language, and jobs asking for more than 3 years or paying under 10 LPA.
2. **Embeddings** (bge-small via fastembed, on the laptop) measure similarity to the profile.
3. **Gemini** scores the best matches 0–100 with reasons, red flags and a resume version. India
   jobs all go first, jobs abroad share the rest (at most 5 calls per company a run), and the free tier is paced to
   60 calls a day (`SCORE_DAILY_LLM_CAP`). Jobs not reached wait for the next run.

Open **Review queue** in the admin each morning: India first, then abroad: jobs in India scoring
60+, and jobs abroad scoring 75+ (`ABROAD_MIN_SCORE`), which usually need a visa sponsor. Approve, skip or
block the company. Approved jobs appear under **Applications**; after applying by hand, use
"Mark as applied".

Private inputs live in the gitignored `resumes/` folder and are loaded with
`docker compose exec web python manage.py load_profile`:

- `profile.json`: skills and experience sent to the LLM (no contact details)
- `answers.json`: standard form answers (empty answer = hand the form to me)
- `Nazir_Iqbal_Resume_<Role>.pdf`: one PDF per resume version

```bash
docker compose exec web python manage.py score --cap 30   # score now, at most 30 LLM calls
```

The LLM model is set by `LLM_SCORE_MODEL` (default `gemini-3.5-flash-lite`) and the key by
`GEMINI_API_KEY` in `.env`.

## Applying

Approving a job in the review console creates an application. `bin/apply` opens each approved
application's form in Chromium (on the laptop, outside Docker), fills it, and records every
answer and a screenshot on the application:

- resume: the PDF version chosen when the job was scored
- answers: two rules (am I based in that city, have I worked there before), then the answer bank
  from `answers.json` in its order; a bank entry with an empty answer is left for you
- open questions ("Why do you want to join us?"), required or optional: drafted by the LLM from
  the profile only (`LLM_DRAFT_MODEL`); if the profile doesn't answer it, it is left for you
- answers you gave before (admin: **Learned answers**): in the browser helper, whatever you type,
  pick or tick (text, dropdowns, radio buttons, Yes/No buttons, checkboxes) is saved when the
  application goes through, or when you close the tab. Correcting an answer the pipeline filled is
  saved too and is used instead of the answer bank next time. Free text is reused as written only at
  the same company. Visa, work-authorization and location rules depend on the job's country, so
  changing one of those counts for that job only
- checkboxes are declarations: only privacy notices are ticked, or boxes you ticked before on the
  same question

**Apply page** (http://localhost:8000/admin/apply/): every approved job, best score first.
Start the browser helper once and leave it running:

```bash
bin/apply --mode serve
```

It waits in the background. Use the Apply page in your normal browser: the helper's browser opens
when there's work and closes once everything is done. Click **Open & autofill** on a job: its form opens filled in a new tab. Complete
the CAPTCHA and press Submit; when the confirmation page shows, the job is marked applied and
leaves the list. **Mark applied** and **Skip** handle the rest by hand. Closing the window stops
the helper.

**Apply to all automatically** fills and submits every job in the list (a tab that needs you, for
a CAPTCHA or an unanswered question, comes to the front; once a platform flags a submission as
spam, its remaining jobs are left for your everyday Chrome), within the daily, hourly
and per-company limits (jobs over a limit wait, with a note). A job it can't finish, because a
required question has no answer or a CAPTCHA puzzle blocks the submit, moves to **Needs you**
with the reason and its tab left open; finish it there and it is marked applied the same way.
CAPTCHAs are never solved by the pipeline.

**Emailed security codes.** Greenhouse (and some other sites) email a code after Submit and ask
for it on the form. With `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD` (a Gmail app password) in `.env`,
the helper reads the newest code for that company from the inbox (read-only, IMAP), types it in
and submits again, in automatic runs and on forms you submit yourself. Without them, or if no
email arrives within 90 seconds, the tab comes to the front for you to enter it.

Every admin page has links to the Dashboard, Apply page, Review queue, Applications and the
applications that still need you. The Applications list shows each one's browser state and
latest note.

To use your Windows Chrome instead of the Chromium inside WSL, set `APPLY_BROWSER=windows-chrome`
in `.env`. The helper starts Chrome with a profile of its own (Chrome only allows remote control on
a separate profile) and drives it over its debugging port, which needs WSL's mirrored networking
(`networkingMode=mirrored`, see `docs/wslconfig.example`).

Batch modes from the terminal:

```bash
bin/apply --mode dry-run --limit 15  # fill and screenshot only; nothing is submitted
bin/apply --mode review              # one form after another; you press Submit
bin/apply --mode auto                # submits forms with every required answer filled
```

Auto mode needs `APPLY_AUTO_SUBMIT=true` in `.env`. It hands an application to you (status
"needs human") when a required question has no answer, when no confirmation page appears after
Submit (for example a CAPTCHA), or when the page fails. It never solves CAPTCHAs. Limits: 50 a day,
2 per company in 30 days (an hourly cap can be set with `HOURLY_APPLY_CAP`; 0 = none), and `APPLY_KILL_SWITCH=true` stops everything.

Greenhouse, Ashby and Lever forms are automated; SmartRecruiters jobs go straight to "needs
human". Applications you send yourself can be marked with "Mark as applied (by hand)" in admin.

## Develop and test

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
DATABASE_URL=postgres://pipeline:pipeline@localhost:5433/pipeline .venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

Without `DATABASE_URL` (and no `.env`), tests use SQLite.

## Laptop

`docs/wslconfig.example` gives WSL 14 GB RAM and 12 CPU threads. Compose memory limits keep the
stack at about 3.5 GB.
