"""Embeddings: no próprio processo ("builtin:...", ver embed_builtin.py) ou via endpoint OpenAI-compatível (/v1/embeddings).

Hosted: EMBED_API_KEY_ENV nomeia a variável de ambiente que guarda a chave.
"""
import os
import time

import httpx

from . import embed_builtin, obs, record


def headers() -> dict:
    h = {"User-Agent": "lit-review/0.1"}
    name = os.environ.get("EMBED_API_KEY_ENV")
    if name:
        key = os.environ.get(name)
        if not key:
            raise RuntimeError(f"embeddings: a variável {name} (api_key_env) não está definida no .env")
        h["Authorization"] = f"Bearer {key}"
    return h


BACKOFF = (2, 5, 15, 30, 60)  # limite de taxa (429) e falhas passageiras de provedores hosted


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
            # sem crédito também é 429, mas esperar não resolve
            if wait is None or r.status_code not in (429, 500, 502, 503) or "insufficient_quota" in r.text:
                break
            time.sleep(wait)
        r.raise_for_status()
        out += [d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"])]
    record.embeddings(model, texts, out)
    return out
