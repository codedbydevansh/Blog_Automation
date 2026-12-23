"""Text vectors through the providers the agent already uses (OpenRouter or Ollama).

The model is set in config/seo.json. A vector is always stored and compared together with the name
of the model that made it: vectors of different models are never compared.

OpenRouter: POST /api/v1/embeddings. Ollama: POST /api/embed.
"""

from __future__ import annotations

import logging
import math
import os
from array import array

import requests

import llm_spend
import seo_config
from reliability import redact, retry_call

logger = logging.getLogger("embeddings")

OPENROUTER_EMBEDDINGS_URL = "https://openrouter.ai/api/v1/embeddings"


class EmbeddingsUnavailable(RuntimeError):
    """No vectors could be made. The caller must not treat this as "no similar page"."""

    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


def model_name() -> str:
    """"provider:model", stored with every vector."""
    cfg = seo_config.section("embeddings")
    return f"{cfg['provider']}:{cfg['model']}"


def _post(url: str, headers: dict, body: dict, timeout: float) -> dict:
    try:
        resp = requests.post(url, headers=headers, json=body, timeout=timeout)
    except requests.RequestException as exc:
        raise EmbeddingsUnavailable(f"embeddings request failed: {type(exc).__name__}", retryable=True) from exc
    if resp.status_code != 200:
        raise EmbeddingsUnavailable(f"embeddings HTTP {resp.status_code}: {redact(resp.text[:200])}",
                                    retryable=resp.status_code in (408, 429) or resp.status_code >= 500)
    try:
        data = resp.json()
    except ValueError as exc:
        raise EmbeddingsUnavailable("embeddings reply is not JSON", retryable=True) from exc
    if not isinstance(data, dict):
        raise EmbeddingsUnavailable("embeddings reply is not an object")
    return data


def _openrouter(texts: list[str], model: str, timeout: float) -> list[list[float]]:
    from llm_client import _headers, record_usage

    if not os.environ.get("OPENROUTER_API_KEY", "").strip():
        raise EmbeddingsUnavailable("OPENROUTER_API_KEY is not set")
    try:
        llm_spend.check()
    except llm_spend.BudgetExceeded as exc:
        raise EmbeddingsUnavailable(str(exc)) from exc
    data = _post(OPENROUTER_EMBEDDINGS_URL, _headers(), {"model": model, "input": texts}, timeout)
    items = data.get("data")
    if not isinstance(items, list):
        raise EmbeddingsUnavailable(f"embeddings reply has no data: {redact(str(data.get('error') or ''))[:200]}")
    usage = data.get("usage") or {}
    record_usage("openrouter", model, usage.get("prompt_tokens", 0), 0, usage.get("cost") or 0.0)
    return [i["embedding"] for i in sorted(items, key=lambda i: i.get("index", 0))]


def _ollama(texts: list[str], model: str, timeout: float) -> list[list[float]]:
    from content_evaluator import _ollama_host

    base = _ollama_host()
    return _post(f"{base}/api/embed", {}, {"model": model, "input": texts}, timeout).get("embeddings") or []


def embed(texts: list[str]) -> list[array]:
    """One unit-length vector per text, in order. Raises EmbeddingsUnavailable, never returns fewer."""
    cfg = seo_config.section("embeddings")
    call = {"openrouter": _openrouter, "ollama": _ollama}.get(cfg["provider"])
    if call is None:
        raise EmbeddingsUnavailable(f"unknown embeddings provider {cfg['provider']!r} in config/seo.json")
    out: list[array] = []
    size = max(1, int(cfg["batch_size"]))
    for start in range(0, len(texts), size):
        batch = texts[start:start + size]
        try:
            vectors = retry_call(lambda b=batch: call(b, cfg["model"], cfg["timeout_seconds"]), attempts=3,
                                 label="Embeddings", is_retryable=lambda e: getattr(e, "retryable", False))
            unit = [_unit(v) for v in vectors]
        except EmbeddingsUnavailable:
            raise
        except Exception as exc:
            raise EmbeddingsUnavailable(f"embeddings reply not usable: {type(exc).__name__}") from exc
        if len(unit) != len(batch):
            raise EmbeddingsUnavailable(f"asked for {len(batch)} vectors, got {len(unit)}")
        out += unit
    return out


def _unit(vector: list[float]) -> array:
    norm = math.sqrt(math.fsum(x * x for x in vector))
    if not norm or not math.isfinite(norm):
        raise ValueError("empty vector")
    return array("f", (x / norm for x in vector))


def similarity(a: array, b: array) -> float:
    """Cosine similarity of two unit vectors of the same model."""
    if len(a) != len(b):
        raise ValueError("vectors of different models cannot be compared")
    return math.sumprod(a, b)
