"""Embeddings via endpoint OpenAI-compatível (/v1/embeddings), local ou hosted.

Hosted: EMBED_API_KEY_ENV nomeia a variável de ambiente que guarda a chave.
"""
import os

import httpx

from . import obs


def headers() -> dict:
    h = {"User-Agent": "lit-review/0.1"}
    name = os.environ.get("EMBED_API_KEY_ENV")
    if name:
        key = os.environ.get(name)
        if not key:
            raise RuntimeError(f"embeddings: a variável {name} (api_key_env) não está definida no .env")
        h["Authorization"] = f"Bearer {key}"
    return h


def embed(texts: list[str], batch: int = 32) -> list[list[float]]:
    base = os.environ.get("EMBED_BASE_URL", "http://localhost:11436/v1")
    model = os.environ.get("EMBED_MODEL", "bge-m3")
    out: list[list[float]] = []
    for i in range(0, len(texts), batch):
        r = httpx.post(f"{base}/embeddings", json={"model": model, "input": texts[i : i + batch]}, headers=headers(), timeout=300)
        if r.status_code >= 400:
            obs.event("embed_http_error", base=base, model=model, status=r.status_code, body=r.text[:1500])
        r.raise_for_status()
        out += [d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"])]
    return out
