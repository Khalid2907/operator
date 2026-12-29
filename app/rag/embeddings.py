import hashlib
import math
import re
from typing import Protocol

from app.llm.ollama_client import OllamaClient

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_ARABIC_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")
_ARABIC_NORM_TABLE = str.maketrans(
    {
        "أ": "ا",
        "إ": "ا",
        "آ": "ا",
        "ة": "ه",
        "ى": "ي",
        "ؤ": "و",
        "ئ": "ي",
    }
)


_ARABIC_LETTER_RE = re.compile(r"[\u0621-\u064A]")
_ARABIC_PREFIXES = ("وال", "بال", "كال", "فال", "ال", "لل", "و", "ب", "ف", "ل")


def normalize_multilingual_text(text: str) -> str:
    """Normalize English and Arabic text (diacritics + Alef/Taa/Yaa) for retrieval."""
    cleaned = _ARABIC_DIACRITICS_RE.sub("", text.lower())
    return cleaned.translate(_ARABIC_NORM_TABLE)


def tokenize_multilingual(text: str) -> list[str]:
    """Extract normalized Unicode tokens, including prefix-stripped Arabic stems."""
    raw = _TOKEN_RE.findall(normalize_multilingual_text(text))
    tokens: list[str] = []
    for tok in raw:
        tokens.append(tok)
        if _ARABIC_LETTER_RE.search(tok):
            for prefix in _ARABIC_PREFIXES:
                if tok.startswith(prefix) and len(tok) - len(prefix) >= 3:
                    stem = tok[len(prefix) :]
                    if stem != tok:
                        tokens.append(stem)
                    break
    return tokens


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
    """Deterministic lightweight Unicode hashed-token embedder for offline/fallback RAG."""

    def __init__(self, dims: int = 256) -> None:
        self.dims = dims

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dims
        tokens = tokenize_multilingual(text)
        if not tokens:
            return vec

        # Unigrams, bigrams, and char 3-grams for Arabic morphology & fast-typing typos
        features: list[tuple[str, float]] = [(t, 1.0) for t in tokens]
        features.extend(
            (f"{tokens[i]}_{tokens[i + 1]}", 1.2) for i in range(len(tokens) - 1)
        )
        for tok in tokens:
            if len(tok) >= 4:
                for i in range(len(tok) - 2):
                    features.append((f"c3:{tok[i : i + 3]}", 0.35))

        for feat, weight in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % self.dims
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign * weight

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
