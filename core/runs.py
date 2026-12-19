import traceback
from contextlib import contextmanager

from django.utils import timezone

from .models import PipelineRun


@contextmanager
def track_run(stage: str):
    """Record one pipeline stage run in pipeline_runs.

    Yields a dict the stage fills with counts, e.g. counts["new_jobs"] = 12.
    Exceptions are recorded as a failed run and re-raised.
    """
    run = PipelineRun.objects.create(stage=stage)
    counts: dict = {}
    try:
        yield counts
    except Exception:
        run.result = PipelineRun.Result.FAILED
        run.error = traceback.format_exc()
        raise
    else:
        run.result = PipelineRun.Result.OK
    finally:
        run.counts = counts
        run.finished_at = timezone.now()
        run.save()
