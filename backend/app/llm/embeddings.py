"""Text embeddings for agent matching.

Anthropic has no embeddings endpoint, so matching uses a local model (fastembed / ONNX, no API key).
`HashEmbedder` is a deterministic fallback used in tests and when fastembed isn't installed.
"""

import asyncio
import hashlib
import logging
import math
import re
from typing import Protocol

from app.config import config

log = logging.getLogger(__name__)


class Embedder(Protocol):
    name: str
    dim: int

    async def embed(self, texts: list[str]) -> list[list[float]]: ...


_WORD = re.compile(r"[a-z0-9]+")
_STOP = set(
    "a an the and or of to in on for with by from is are be as at it this that these those into your you we our "
    "their them then than can will should must about over under via using use".split()
)


def _stem(w: str) -> str:
    for suf in ("ization", "ations", "ation", "ings", "ing", "ers", "er", "ies", "es", "ed", "ly", "s"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[: -len(suf)]
    return w


class HashEmbedder:
    """Hashed bag of stemmed unigrams + bigrams, L2-normalised. Cheap, deterministic, keyword-level similarity."""

    name = "hash"
    dim = 512

    def _vec(self, text: str) -> list[float]:
        toks = [_stem(w) for w in _WORD.findall(text.lower()) if w not in _STOP]
        feats = toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:])]
        v = [0.0] * self.dim
        for f in feats:
            h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "big")
            v[h % self.dim] += 1.0 if (h >> 32) & 1 else -1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]


class FastEmbedEmbedder:
    def __init__(self, model_name: str):
        from fastembed import TextEmbedding  # noqa: F401  (fail fast if missing)

        self.name = f"fastembed:{model_name}"
        self._model_name = model_name
        self._model = None
        self._lock = asyncio.Lock()
        self.dim = 384 if "small" in model_name else 768

    def _load(self):
        from fastembed import TextEmbedding

        if self._model is None:
            cache = config.embedding_cache_dir or config.data_dir / "models"
            cache.mkdir(parents=True, exist_ok=True)
            self._model = TextEmbedding(model_name=self._model_name, cache_dir=str(cache))
        return self._model

    async def embed(self, texts: list[str]) -> list[list[float]]:
        async with self._lock:
            model = await asyncio.to_thread(self._load)
            vecs = await asyncio.to_thread(lambda: [v.tolist() for v in model.embed(texts)])
        self.dim = len(vecs[0]) if vecs else self.dim
        return vecs


_embedder: Embedder | None = None


def get_embedder() -> Embedder:
    global _embedder
    if _embedder is None:
        if config.embeddings == "fastembed":
            try:
                _embedder = FastEmbedEmbedder(config.embedding_model)
            except ImportError:
                log.warning("fastembed not installed; falling back to hash embeddings")
                _embedder = HashEmbedder()
        else:
            _embedder = HashEmbedder()
    return _embedder


def set_embedder(e: Embedder) -> None:
    global _embedder
    _embedder = e


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0
