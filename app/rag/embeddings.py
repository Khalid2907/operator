import hashlib
import math
import re
from typing import Protocol

from app.llm.ollama_client import OllamaClient

_TOKEN_RE = re.compile(r"[a-z0-9_]+")


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity between two equal-length float vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


class LocalHashEmbedder:
    """Deterministic lightweight hashed-token embedder for offline/fallback RAG."""

    def __init__(self, dims: int = 256) -> None:
        self.dims = dims

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dims
        tokens = _TOKEN_RE.findall(text.lower())
        if not tokens:
            return vec

        # Include unigrams and bigrams for better phrase matching
        features = list(tokens)
        features.extend(f"{tokens[i]}_{tokens[i + 1]}" for i in range(len(tokens) - 1))

        for feat in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % self.dims
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign

        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0.0:
            vec = [v / norm for v in vec]
        return vec

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(t) for t in texts]


class OllamaEmbedder:
    """Uses Ollama /api/embed with automatic fallback to LocalHashEmbedder."""

    def __init__(
        self,
        client: OllamaClient,
        *,
        model: str | None = None,
        fallback: Embedder | None = None,
    ) -> None:
        self.client = client
        self.model = model
        self.fallback = fallback or LocalHashEmbedder()

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        try:
            return self.client.embed(texts, model=self.model)
        except Exception:
            return self.fallback.embed(texts)
