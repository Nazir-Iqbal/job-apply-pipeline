# job-apply-pipeline

Personal pipeline that collects Python AI engineer and backend jobs, scores them against my resume,
prepares applications for one-click review, submits them and tracks replies. Runs on my WSL laptop.

Built in phases (no fixed dates): 0 Setup · 1 Collect · 2 Score and review · 3 Compare models ·
4 Apply · 5 Track and digest. Done: **phases 0 and 1**.

## Run it

Needs Docker (Docker Desktop with WSL integration on, or Docker Engine inside WSL).

```bash
cp .env.example .env            # then set DJANGO_SECRET_KEY
docker compose up -d --build
docker compose exec web python manage.py createsuperuser
docker compose exec web python manage.py load_companies     # target companies from data/
```

Admin / review console: http://localhost:8000/admin

Postgres is published on host port **5433** (WSL's own Postgres uses 5432).

## Collecting jobs

Celery Beat runs `collectors.tasks.collect_all` every morning at 06:00 IST. Each run shows up
under **Pipeline runs** in the admin with its counts and any per-company errors.

```bash
docker compose exec web python manage.py collect                    # all companies, now
docker compose exec web python manage.py collect --company Postman  # one company
docker compose exec web python manage.py find_board razorpay groww  # which platform a company uses
docker compose exec web python manage.py find_board razorpay --csv  # rows for data/companies_seed.csv
```

Add companies by appending rows to `data/companies_seed.csv` and running `load_companies` again.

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
