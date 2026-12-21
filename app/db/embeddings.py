"""Vector embedding helpers and Reciprocal Rank Fusion (RRF) for pgvector hybrid search.

Layer rule: may only import stdlib, httpx, and app.core.config.
Offline/no-key mode degrades gracefully to lexical search (or deterministic `local_hash`
when explicitly selected for offline semantic/RRF testing).
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import threading
import time
from typing import Dict, List, Optional, Sequence, Tuple

import httpx

from app.core.config import settings

log = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_CIRCUIT_LOCK = threading.Lock()
_CIRCUIT_OPEN_UNTIL = 0.0
_CIRCUIT_COOLDOWN_SECONDS = 60.0


def reset_embedding_circuit() -> None:
    """Reset the embedding provider failure cooldown (for tests/recovery)."""
    global _CIRCUIT_OPEN_UNTIL
    with _CIRCUIT_LOCK:
        _CIRCUIT_OPEN_UNTIL = 0.0


def l2_normalize(vec: Sequence[float]) -> List[float]:
    norm = math.sqrt(sum(float(v) * float(v) for v in vec))
    if norm <= 1e-12 or not math.isfinite(norm):
        return [0.0 for _ in vec]
    return [float(v) / norm for v in vec]


def format_pgvector(vec: Sequence[float], expected_dim: Optional[int] = None) -> str:
    """Format a float vector as a validated pgvector literal `[v0,v1,...]`."""
    dim = expected_dim if expected_dim is not None else int(settings.EMBEDDING_DIM)
    if len(vec) != dim:
        raise ValueError(f"Expected embedding dimension {dim}, got {len(vec)}")
    parts: List[str] = []
    for v in vec:
        fv = float(v)
        if not math.isfinite(fv):
            raise ValueError("Embedding vector contains non-finite value")
        parts.append(f"{fv:.6f}")
    return "[" + ",".join(parts) + "]"


def local_hash_embedding(text: str, dim: Optional[int] = None) -> List[float]:
    """Deterministic L2-normalized signed feature-hashing vector over word unigrams & bigrams."""
    target_dim = int(dim if dim is not None else settings.EMBEDDING_DIM)
    tokens = _TOKEN_RE.findall((text or "").lower())
    if not tokens:
        return [0.0] * target_dim
    vec = [0.0] * target_dim
    features: List[Tuple[str, float]] = [(tok, 1.0) for tok in tokens]
    for i in range(len(tokens) - 1):
        features.append((f"{tokens[i]}_{tokens[i + 1]}", 0.7))
    for feat, weight in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        bucket = int.from_bytes(digest[:4], "little") % target_dim
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[bucket] += sign * weight
    return l2_normalize(vec)


def embed_text(
    text: str,
    *,
    task_type: str = "RETRIEVAL_DOCUMENT",
    timeout: float = 5.0,
) -> Optional[List[float]]:
    """Compute an embedding vector or return None cleanly when offline/unavailable."""
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    provider = (settings.EMBEDDING_PROVIDER or "gemini").strip().lower()
    dim = int(settings.EMBEDDING_DIM)
    if provider == "none":
        return None
    if provider == "local_hash":
        return local_hash_embedding(cleaned, dim=dim)
    if provider != "gemini":
        log.warning("Unknown EMBEDDING_PROVIDER=%r; skipping vector embedding", provider)
        return None

    api_key = (settings.GEMINI_API_KEY or "").strip()
    if not api_key:
        return None

    global _CIRCUIT_OPEN_UNTIL
    now = time.monotonic()
    with _CIRCUIT_LOCK:
        if now < _CIRCUIT_OPEN_UNTIL:
            return None

    model = (settings.EMBEDDING_MODEL or "gemini-embedding-001").strip()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:embedContent"
    payload = {
        "model": f"models/{model}",
        "content": {"parts": [{"text": cleaned[:4000]}]},
        "taskType": task_type,
        "outputDimensionality": dim,
    }
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(
                url,
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
            values = (data.get("embedding") or {}).get("values")
            if not isinstance(values, list) or len(values) != dim:
                log.warning("Embedding response dimension mismatch (expected %d)", dim)
                return None
            return l2_normalize(values)
    except Exception as exc:
        with _CIRCUIT_LOCK:
            _CIRCUIT_OPEN_UNTIL = time.monotonic() + _CIRCUIT_COOLDOWN_SECONDS
        log.warning(
            "Embedding request failed (%s); opening %ds circuit-breaker and falling back to lexical search",
            type(exc).__name__,
            int(_CIRCUIT_COOLDOWN_SECONDS),
        )
        return None


def reciprocal_rank_fusion(
    lexical_ids: Sequence[str],
    vector_ids: Sequence[str],
    *,
    k: int = 60,
    lexical_weight: float = 1.0,
    vector_weight: float = 1.0,
) -> List[str]:
    """Fuse lexical and vector ranked ID lists via deterministic Reciprocal Rank Fusion (RRF)."""
    scores: Dict[str, float] = {}
    first_seen: Dict[str, int] = {}
    order_counter = 0

    for rank, item_id in enumerate(lexical_ids, start=1):
        if item_id not in first_seen:
            first_seen[item_id] = order_counter
            order_counter += 1
        scores[item_id] = scores.get(item_id, 0.0) + lexical_weight / (k + rank)

    for rank, item_id in enumerate(vector_ids, start=1):
        if item_id not in first_seen:
            first_seen[item_id] = order_counter
            order_counter += 1
        scores[item_id] = scores.get(item_id, 0.0) + vector_weight / (k + rank)

    return sorted(scores.keys(), key=lambda iid: (-scores[iid], first_seen[iid]))
