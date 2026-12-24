"""Cheap rule filter run on every new job before any embedding or LLM call."""

import re

from django.conf import settings

from core.models import Job

from .places import works_from_india

_ROLE = re.compile(
    r"\b(ai|ml|llm|llms|genai|gen ai|machine learning|applied ai|backend|back-end|back end|"
    r"python|software engineer|software developer|software development engineer|sde|"
    r"platform engineer|data engineer|mlops|member of technical staff|full[- ]?stack)\b",
    re.I,
)
# DevOps roles also count, but only where no visa is needed.
_DEVOPS = re.compile(
    r"\b(devops|site reliability|sre|cloud engineer|infrastructure engineer)\b", re.I
)
_TOO_SENIOR = re.compile(
    r"\b(senior|sr|staff|principal|distinguished|director|head|vp|vice president|manager|"
    r"architect|lead|fellow)\b",
    re.I,
)
# A title that names another language is not a Python role, unless it also says Python.
_OTHER_LANGUAGE = re.compile(
    r"(?<![\w-])(go|golang|java|ruby|rails|\.net|c\+\+|c#|rust|scala|kotlin|php|elixir|"
    r"node\.?js|typescript)(?![\w-])",
    re.I,
)
_PYTHON = re.compile(r"\bpython\b", re.I)
_OTHER_FIELD = re.compile(
    r"\b(intern|internship|sales|account|solutions? engineer|support|customer|recruit\w*|"
    r"designer|frontend|front-end|front end|ios|android|mobile|qa|quality|test|security|"
    r"hardware|firmware|embedded|mechanical|electrical|analyst|scientist|researcher|"
    r"forward deployed|deployment strategist|go-to-market|gtm|marketing|counsel|legal)\b",
    re.I,
)


def evaluate(job: Job) -> tuple[bool, list[str]]:
    """Return (passed, reasons). Locations are not filtered: India, remote and relocation are all
    acceptable, and the LLM flags visa issues instead."""
    cfg = settings.SCORING
    reasons = []
    devops_in_india = _DEVOPS.search(job.title) and works_from_india(job.location)
    if not _ROLE.search(job.title) and not devops_in_india:
        reasons.append("title is not a Python AI or backend role")
    if m := _TOO_SENIOR.search(job.title):
        reasons.append(f"seniority in title: {m.group(0)}")
    if m := _OTHER_FIELD.search(job.title):
        reasons.append(f"different role type: {m.group(0)}")
    if (m := _OTHER_LANGUAGE.search(job.title)) and not _PYTHON.search(job.title):
        reasons.append(f"title names another language: {m.group(0)}")
    if job.exp_min is not None and job.exp_min > cfg["MAX_EXP_MIN"]:
        reasons.append(f"asks for {job.exp_min}+ years")
    if job.exp_max is not None and job.exp_max < cfg["MIN_EXP_MAX"]:
        reasons.append(f"capped at {job.exp_max} years")
    if job.salary_max_lpa is not None and job.salary_max_lpa < cfg["MIN_SALARY_LPA"]:
        reasons.append(f"pay up to {job.salary_max_lpa} LPA")
    return not reasons, reasons
