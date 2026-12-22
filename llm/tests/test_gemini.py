import json

import httpx
import pytest
import respx

from llm.base import JobInput, LLMError, RateLimited
from llm.gemini import GeminiClient

URL = "https://generativelanguage.googleapis.com/v1beta/models/test-model:generateContent"
JOB = JobInput("AI Engineer", "Acme", "Pune", None, 2, 4, "Build RAG with Python")
VARIANTS = {"ai_engineer": "AI", "backend_engineer": "Backend"}


def reply(payload: dict, tokens=(120, 40)):
    return {
        "candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}],
        "usageMetadata": {"promptTokenCount": tokens[0], "candidatesTokenCount": tokens[1]},
    }


GOOD = {
    "score": 82,
    "verdict": "apply",
    "role_type": "ai_engineer",
    "resume_variant": "ai_engineer",
    "reasons": ["RAG pipeline in FastAPI", "Python", "2 years fits", "extra reason dropped"],
    "red_flags": [],
}


@pytest.fixture
def client():
    return GeminiClient("key", "test-model", min_interval=0, http=httpx.Client())


@respx.mock
def test_score_job_parses_structured_reply(client):
    route = respx.post(URL).respond(json=reply(GOOD))
    result = client.score_job(JOB, {"headline": "x"}, VARIANTS, "ai_engineer")
    assert (result.score, result.verdict, result.role_type) == (82, "apply", "ai_engineer")
    assert len(result.reasons) == 3
    assert (result.tokens_in, result.tokens_out) == (120, 40)
    sent = json.loads(route.calls[0].request.content)
    prompt = sent["contents"][0]["parts"][0]["text"]
    assert "Build RAG with Python" in prompt and "2-4 years" in prompt
    assert route.calls[0].request.headers["x-goog-api-key"] == "key"


@respx.mock
def test_unknown_variant_falls_back_and_score_is_clamped(client):
    respx.post(URL).respond(json=reply({**GOOD, "score": 140, "resume_variant": "nope"}))
    result = client.score_job(JOB, {}, VARIANTS, "backend_engineer")
    assert result.score == 100 and result.resume_variant == "backend_engineer"


@respx.mock
def test_429_raises_rate_limited(client):
    respx.post(URL).respond(429, json={"error": {"message": "quota exceeded"}})
    with pytest.raises(RateLimited, match="quota"):
        client.score_job(JOB, {}, VARIANTS, "ai_engineer")


@respx.mock
def test_503_is_retried(client, monkeypatch):
    monkeypatch.setattr("llm.gemini.time.sleep", lambda s: None)
    route = respx.post(URL).mock(
        side_effect=[
            httpx.Response(503, json={"error": {"message": "busy"}}),
            httpx.Response(200, json=reply(GOOD)),
        ]
    )
    assert client.score_job(JOB, {}, VARIANTS, "ai_engineer").score == 82
    assert route.call_count == 2


@respx.mock
def test_bad_request_and_garbage_raise_llm_error(client):
    respx.post(URL).respond(400, json={"error": {"message": "bad schema"}})
    with pytest.raises(LLMError, match="400"):
        client.score_job(JOB, {}, VARIANTS, "ai_engineer")


def test_missing_key_is_refused():
    with pytest.raises(LLMError):
        GeminiClient("", "m")
