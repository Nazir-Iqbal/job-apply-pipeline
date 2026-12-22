import pytest


@pytest.fixture(autouse=True)
def _no_chained_tasks(settings):
    """Tests run collection and scoring directly; never queue follow-up Celery tasks."""
    settings.SCORE_AFTER_COLLECT = False
