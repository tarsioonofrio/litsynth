"""Embeddings: in the process itself ("builtin:...", see embed_builtin.py) or through an OpenAI-compatible endpoint (/v1/embeddings).

Hosted: EMBED_API_KEY_ENV names the environment variable that holds the key.
"""
import os
import time

import httpx

from . import embed_builtin, obs, record


def headers() -> dict:
    h = {"User-Agent": "litsynth/0.1"}
    name = os.environ.get("EMBED_API_KEY_ENV")
    if name:
        key = os.environ.get(name)
        if not key:
            raise RuntimeError(f"embeddings: the variable {name} (api_key_env) is not set in .env")
        h["Authorization"] = f"Bearer {key}"
    return h


BACKOFF = (2, 5, 15, 30, 60)  # rate limit (429) and transient failures of hosted providers


def embed(texts: list[str], batch: int = 32) -> list[list[float]]:
    base = os.environ.get("EMBED_BASE_URL", "http://localhost:11436/v1")
    model = os.environ.get("EMBED_MODEL", "bge-m3")
    if record.replay_now():
        return record.replay_vectors(model, texts)
    if model.startswith("builtin"):
        out = embed_builtin.embed(texts, model)
        record.embeddings(model, texts, out, embed_builtin.revision(model))
        return out
    out: list[list[float]] = []
    for i in range(0, len(texts), batch):
        for wait in (*BACKOFF, None):
            r = httpx.post(f"{base}/embeddings", json={"model": model, "input": texts[i : i + batch]}, headers=headers(),
                           timeout=300)
            if r.status_code >= 400:
                obs.event("embed_http_error", base=base, model=model, status=r.status_code, body=r.text[:1500])
            # no credit is also 429, but waiting does not solve it
            if wait is None or r.status_code not in (429, 500, 502, 503) or "insufficient_quota" in r.text:
                break
            time.sleep(wait)
        r.raise_for_status()
        out += [d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"])]
    record.embeddings(model, texts, out)
    return out
