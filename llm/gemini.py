import json
import time
from pathlib import Path
from string import Template

import httpx

from .base import AlertJob, DraftResult, JobInput, LLMError, RateLimited, ScoreResult

PROMPTS = Path(__file__).parent / "prompts"
SCORE_PROMPT_VERSION = "score_job_v1"
DRAFT_PROMPT_VERSION = "draft_answer_v1"
DRAFT_MAX_WORDS = 120
DRAFT_SCHEMA = {
    "type": "OBJECT",
    "properties": {"answer": {"type": "STRING"}, "answerable": {"type": "BOOLEAN"}},
    "required": ["answer", "answerable"],
}
EXTRACT_PROMPT_VERSION = "extract_jobs_v1"
EXTRACT_LIMIT = 24000  # characters of an alert email
_JOB_FIELDS = ["title", "company", "location", "experience", "salary", "summary"]
EXTRACT_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {"link": {"type": "INTEGER"}} | {k: {"type": "STRING"} for k in _JOB_FIELDS},
        "required": ["link", *_JOB_FIELDS],
    },
}
JD_LIMIT = 8000  # characters of the job description sent to the model

SCORE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "score": {"type": "INTEGER"},
        "verdict": {"type": "STRING", "enum": ["apply", "maybe", "skip"]},
        "role_type": {
            "type": "STRING",
            "enum": ["ai_engineer", "backend", "data_platform", "other"],
        },
        "resume_variant": {"type": "STRING"},
        "reasons": {"type": "ARRAY", "items": {"type": "STRING"}},
        "red_flags": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": ["score", "verdict", "role_type", "resume_variant", "reasons", "red_flags"],
}


class GeminiClient:
    """Gemini API over plain HTTPS with structured JSON output."""

    URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        min_interval: float = 4.0,
        retries: int = 2,
        http: httpx.Client | None = None,
    ):
        if not api_key:
            raise LLMError("GEMINI_API_KEY is not set")
        self.api_key = api_key
        self.model = model
        self.name = f"gemini:{model}"
        self.min_interval = min_interval
        self.retries = retries
        self.http = http or httpx.Client(timeout=90)
        self._last_call = 0.0

    def _wait_turn(self):
        gap = self.min_interval - (time.monotonic() - self._last_call)
        if gap > 0:
            time.sleep(gap)
        self._last_call = time.monotonic()

    def _generate(self, prompt: str, schema: dict) -> tuple[dict, dict]:
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": schema,
                "temperature": 0.2,
            },
        }
        for attempt in range(self.retries + 1):
            self._wait_turn()
            try:
                resp = self.http.post(
                    self.URL.format(model=self.model),
                    headers={"x-goog-api-key": self.api_key},
                    json=body,
                )
            except httpx.HTTPError as exc:
                if attempt < self.retries:
                    time.sleep(2 * (attempt + 1))
                    continue
                raise LLMError(f"network error: {exc}") from exc
            if resp.status_code == 429:
                raise RateLimited(_error_text(resp))
            if resp.status_code >= 500 and attempt < self.retries:
                time.sleep(3 * (attempt + 1))  # 503 "high demand" is usually brief
                continue
            if resp.status_code != 200:
                raise LLMError(f"{resp.status_code}: {_error_text(resp)}")
            data = resp.json()
            try:
                text = data["candidates"][0]["content"]["parts"][-1]["text"]
                return json.loads(text), data.get("usageMetadata", {})
            except (KeyError, IndexError, ValueError) as exc:
                raise LLMError(f"unusable response: {str(data)[:300]}") from exc
        raise LLMError("retries exhausted")

    def draft_answer(self, question: str, job: JobInput, profile: dict) -> DraftResult:
        prompt = Template((PROMPTS / f"{DRAFT_PROMPT_VERSION}.md").read_text()).substitute(
            profile=json.dumps(profile, indent=1),
            title=job.title,
            company=job.company,
            jd=job.jd_text[:JD_LIMIT],
            question=question,
            max_words=DRAFT_MAX_WORDS,
        )
        out, _ = self._generate(prompt, DRAFT_SCHEMA)
        answer = str(out.get("answer", "")).strip()
        answerable = bool(out.get("answerable")) and bool(answer)
        return DraftResult(
            answer=answer if answerable else "", answerable=answerable, model=self.name
        )

    def extract_jobs(self, text: str, site: str) -> list[AlertJob]:
        prompt = Template((PROMPTS / f"{EXTRACT_PROMPT_VERSION}.md").read_text()).substitute(
            site=site, text=text[:EXTRACT_LIMIT]
        )
        out, _ = self._generate(prompt, EXTRACT_SCHEMA)
        return [
            AlertJob(int(j["link"]), **{k: str(j.get(k, "")).strip() for k in _JOB_FIELDS})
            for j in out
        ]

    def score_job(
        self, job: JobInput, profile: dict, variants: dict[str, str], default_variant: str
    ) -> ScoreResult:
        experience = (
            "not stated"
            if job.exp_min is None
            else f"{job.exp_min}+ years"
            if job.exp_max is None
            else f"{job.exp_min}-{job.exp_max} years"
        )
        prompt = Template((PROMPTS / f"{SCORE_PROMPT_VERSION}.md").read_text()).substitute(
            profile=json.dumps(profile, indent=1),
            variants="\n".join(f"- {key}: {focus}" for key, focus in variants.items()),
            title=job.title,
            company=job.company,
            location=job.location or "not stated",
            remote={True: "yes", False: "no"}.get(job.remote, "not stated"),
            experience=experience,
            jd=job.jd_text[:JD_LIMIT],
        )
        out, usage = self._generate(prompt, SCORE_SCHEMA)
        variant = out.get("resume_variant")
        return ScoreResult(
            score=max(0, min(100, int(out["score"]))),
            verdict=out["verdict"],
            role_type=out["role_type"],
            resume_variant=variant if variant in variants else default_variant,
            reasons=[str(r) for r in out.get("reasons", [])][:3],
            red_flags=[str(r) for r in out.get("red_flags", [])],
            model=self.name,
            tokens_in=usage.get("promptTokenCount"),
            tokens_out=usage.get("candidatesTokenCount"),
        )


def _error_text(resp: httpx.Response) -> str:
    try:
        return resp.json()["error"]["message"][:300]
    except (ValueError, KeyError, TypeError):
        return resp.text[:300]
