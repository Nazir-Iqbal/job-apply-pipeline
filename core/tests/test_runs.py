import pytest

from core.models import PipelineRun
from core.runs import track_run
from core.tasks import ping


def test_successful_run_records_counts(db):
    with track_run("collect") as counts:
        counts["new_jobs"] = 3
    run = PipelineRun.objects.get()
    assert run.result == PipelineRun.Result.OK
    assert run.counts == {"new_jobs": 3}
    assert run.duration_seconds is not None


def test_failed_run_records_error_and_reraises(db):
    with pytest.raises(ValueError), track_run("collect") as counts:
        counts["fetched"] = 1
        raise ValueError("board down")
    run = PipelineRun.objects.get()
    assert run.result == PipelineRun.Result.FAILED
    assert "board down" in run.error
    assert run.counts == {"fetched": 1}


def test_ping_task_runs_inline(db):
    assert ping() == "pong"
    assert PipelineRun.objects.filter(stage="ping", result="ok").exists()
