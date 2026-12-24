"""Where each hiring platform's application form lives."""

from core.models import Job


def application_url(job: Job) -> str | None:
    token, job_id = job.company.board_token, job.external_id
    if not token or not job_id or ":" in job_id:  # "naukri:123" came from an alert email
        return None
    return {
        # The embed form, because many companies redirect the board page to their own careers
        # site and load the form there in a frame.
        "greenhouse": f"https://job-boards.greenhouse.io/embed/job_app?for={token}&token={job_id}",
        "ashby": f"https://jobs.ashbyhq.com/{token}/{job_id}/application",
        "lever": f"https://jobs.lever.co/{token}/{job_id}/apply",
    }.get(job.company.platform)
