"""Embedding model providers supporting offline deterministic hashing and OpenAI."""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any

from llama_index.core.embeddings import BaseEmbedding
from llama_index.embeddings.openai import OpenAIEmbedding
from pydantic import PrivateAttr

from graph_intake.core.config import Settings

_TOKEN_RE = re.compile(r"[a-z0-9]+")


class DeterministicHashEmbedding(BaseEmbedding):
    """Offline feature-hashing embedder producing normalized vectors with zero API cost."""

    _dim: int = PrivateAttr(default=384)

    def __init__(self, embed_dim: int = 384, **kwargs: Any) -> None:
        super().__init__(model_name="deterministic-hash-v1", embed_batch_size=32, **kwargs)
        self._dim = embed_dim

    def _embed(self, text: str) -> list[float]:
        """Project normalized unigrams and bigrams into an L2-unit vector."""
        vec = [0.0] * self._dim
        tokens = _TOKEN_RE.findall(text.lower())
        if not tokens:
            vec[0] = 1.0
            return vec

        features = list(tokens)
        features.extend(f"{tokens[i]}_{tokens[i + 1]}" for i in range(len(tokens) - 1))

        for feat in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % self._dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign

        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0.0:
            vec[0] = 1.0
            return vec
        return [v / norm for v in vec]

    def _get_query_embedding(self, query: str) -> list[float]:
        return self._embed(query)

    def _get_text_embedding(self, text: str) -> list[float]:
        return self._embed(text)

    async def _aget_query_embedding(self, query: str) -> list[float]:
        return self._embed(query)

    async def _aget_text_embedding(self, text: str) -> list[float]:
        return self._embed(text)


def build_embed_model(settings: Settings) -> BaseEmbedding:
    """Instantiate configured LlamaIndex embedding model."""
    if settings.embedding_provider == "openai":
        if not settings.openai_api_key:
            raise ValueError("OPENAI_API_KEY is required when EMBEDDING_PROVIDER=openai")
        return OpenAIEmbedding(api_key=settings.openai_api_key)
    return DeterministicHashEmbedding(embed_dim=settings.embedding_dim)
