"""Local embedding similarity between the candidate profile and job posts.

Runs bge-small (ONNX, CPU) through fastembed: free, private, and no PyTorch in the image.
"""

from functools import lru_cache

import numpy as np
from django.conf import settings

MODEL_NAME = "BAAI/bge-small-en-v1.5"


@lru_cache(maxsize=1)
def _model():
    from fastembed import TextEmbedding

    return TextEmbedding(MODEL_NAME, cache_dir=str(settings.FASTEMBED_CACHE_DIR))


def profile_text(profile: dict) -> str:
    skills = "; ".join(", ".join(v) for v in profile.get("skills", {}).values())
    return "\n".join(
        [
            profile.get("headline", ""),
            "Target roles: " + ", ".join(profile.get("target_roles", [])),
            *profile.get("experience", []),
            "Skills: " + skills,
        ]
    )


def job_text(title: str, location: str, jd_text: str) -> str:
    return f"{title}\n{location}\n{jd_text[:3000]}"


def similarities(query: str, documents: list[str]) -> list[float]:
    """Cosine similarity of each document to the query (both normalized by bge)."""
    if not documents:
        return []
    model = _model()
    q = np.array(next(iter(model.query_embed([query]))), dtype=np.float32)
    docs = np.array(list(model.embed(documents, batch_size=32)), dtype=np.float32)
    q /= np.linalg.norm(q)
    docs /= np.linalg.norm(docs, axis=1, keepdims=True)
    return (docs @ q).round(4).tolist()
