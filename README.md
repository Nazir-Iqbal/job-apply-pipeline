# job-apply-pipeline

Personal pipeline that collects Python AI engineer and backend jobs, scores them against my resume,
prepares applications for one-click review, submits them and tracks replies. Runs on my WSL laptop.

Built in phases (no fixed dates): 0 Setup · 1 Collect · 2 Score and review · 3 Compare models ·
4 Apply · 5 Track and digest. Current: **phase 0**.

## Run it

Needs Docker (Docker Desktop with WSL integration on, or Docker Engine inside WSL).

```bash
cp .env.example .env            # then set DJANGO_SECRET_KEY
docker compose up -d --build
docker compose exec web python manage.py createsuperuser
```

Admin / review console: http://localhost:8000/admin

Check the worker: `docker compose exec web python -c "from core.tasks import ping; print(ping.delay().id)"`,
then look for a `ping` row under Pipeline runs.

## Develop without Docker

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest          # uses SQLite when DATABASE_URL is not set
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

## Laptop

`docs/wslconfig.example` gives WSL 14 GB RAM and 12 CPU threads. Compose memory limits keep the
stack at about 3.5 GB.
