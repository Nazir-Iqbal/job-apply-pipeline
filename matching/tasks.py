from celery import shared_task

from core.runs import track_run

from .scoring import run_scoring


@shared_task
def score_jobs(cap: int | None = None) -> dict:
    """Runs after each collection: rules, embeddings, then LLM scores for the best matches."""
    with track_run("score") as counts:
        counts.update(run_scoring(cap=cap))
    return dict(counts)
