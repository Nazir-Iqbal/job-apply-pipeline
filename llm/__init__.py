from django.conf import settings

from .base import LLMClient, LLMError, RateLimited


def get_client(task: str = "score") -> LLMClient:
    """The configured client for a task. Switching provider or model is a config change."""
    provider = settings.LLM_PROVIDER
    model = {"score": settings.LLM_SCORE_MODEL, "draft": settings.LLM_DRAFT_MODEL}[task]
    if provider == "gemini":
        from .gemini import GeminiClient

        return GeminiClient(
            settings.GEMINI_API_KEY, model, min_interval=settings.LLM_MIN_INTERVAL_SECONDS
        )
    raise LLMError(f"unknown LLM_PROVIDER {provider!r}")


__all__ = ["LLMClient", "LLMError", "RateLimited", "get_client"]
