from celery import shared_task

from .runs import track_run


@shared_task
def ping() -> str:
    """Health check: proves the worker can reach Redis and Postgres."""
    with track_run("ping") as counts:
        counts["ok"] = 1
    return "pong"
