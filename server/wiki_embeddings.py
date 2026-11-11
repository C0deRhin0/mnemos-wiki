#!/usr/bin/env python3
from __future__ import annotations

import hashlib
from pathlib import Path
import math
import struct
from typing import Protocol

MAX_EMBED_CHARS = 6000


class EmbeddingProvider(Protocol):
    model_name: str
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class FastEmbedProvider:
    def __init__(self, model_name: str = "BAAI/bge-small-en-v1.5") -> None:
        from fastembed import TextEmbedding

        self.model_name = model_name
        directory = Path(__file__).resolve().parents[1] / "runtime/models/bge-small-en-v1.5"
        options = {}
        if model_name == "BAAI/bge-small-en-v1.5" and directory.is_dir():
            options = {"specific_model_path": str(directory), "local_files_only": True}
        self._model = TextEmbedding(model_name=model_name, **options)
        probe = list(self._model.embed(["probe"]))[0]
        self.dim = int(len(probe))

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [list(map(float, vec)) for vec in self._model.embed(texts)]


class FakeEmbeddingProvider:
    """Deterministic local provider for tests and offline fallback demos."""

    model_name = "fake-deterministic-v1"
    dim = 32

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            buckets = [0.0] * self.dim
            for token in text.lower().split():
                digest = hashlib.sha256(token.encode()).digest()
                buckets[digest[0] % self.dim] += 1.0 + digest[1] / 255.0
            norm = math.sqrt(sum(v * v for v in buckets)) or 1.0
            vectors.append([v / norm for v in buckets])
        return vectors


def get_default_provider() -> EmbeddingProvider:
    return FastEmbedProvider()


def vector_to_blob(vector: list[float]) -> bytes:
    return struct.pack(f"<{len(vector)}f", *[float(v) for v in vector])


def blob_to_vector(blob: bytes) -> list[float]:
    if len(blob) % 4:
        raise ValueError("embedding vector blob length is not divisible by 4")
    return list(struct.unpack(f"<{len(blob) // 4}f", blob))


def cosine_similarity(a, b) -> float:
    av = [float(x) for x in a]
    bv = [float(x) for x in b]
    if len(av) != len(bv):
        raise ValueError(f"vector dimensions differ: {len(av)} != {len(bv)}")
    denom = math.sqrt(sum(x * x for x in av)) * math.sqrt(sum(x * x for x in bv))
    if denom == 0.0:
        return 0.0
    return sum(x * y for x, y in zip(av, bv)) / denom


def embedding_text(note: dict) -> str:
    parts = [
        note.get("title", ""),
        f"{note.get('type', '')} {' '.join(note.get('tags', []))}",
        note.get("summary", ""),
    ]
    parts.extend(note.get("key_facts", []))
    parts.append(note.get("body", ""))
    return "\n".join(str(p) for p in parts if p)[:MAX_EMBED_CHARS]
