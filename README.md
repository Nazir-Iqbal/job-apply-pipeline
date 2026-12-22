# job-apply-pipeline

Personal pipeline that collects Python AI engineer and backend jobs, scores them against my resume,
prepares applications for one-click review, submits them and tracks replies. Runs on my WSL laptop.

Built in phases (no fixed dates): 0 Setup · 1 Collect · 2 Score and review · 3 Compare models ·
4 Apply · 5 Track and digest. Done: **phases 0, 1 and 2**.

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

## Scoring and the review console

After each successful collection, `matching.tasks.score_jobs` runs three steps:

1. **Rules** drop titles that are not Python AI or backend roles, senior or staff titles, titles
   naming another language, and jobs asking for more than 3 years or paying under 10 LPA.
2. **Embeddings** (bge-small via fastembed, on the laptop) measure similarity to the profile.
3. **Gemini** scores the best matches 0–100 with reasons, red flags and a resume version. India
   jobs go first, each company gets at most 5 calls a run, and the free tier is paced to
   60 calls a day (`SCORE_DAILY_LLM_CAP`). Jobs not reached wait for the next run.

Open **Review queue** in the admin each morning: jobs scoring 60+, best first. Approve, skip or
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
