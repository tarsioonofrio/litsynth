"""Embeddings open-weight via endpoint OpenAI-compatível (/v1/embeddings)."""
import os

import httpx


def embed(texts: list[str], batch: int = 32) -> list[list[float]]:
    base = os.environ.get("EMBED_BASE_URL", "http://localhost:11436/v1")
    model = os.environ.get("EMBED_MODEL", "bge-m3")
    out: list[list[float]] = []
    for i in range(0, len(texts), batch):
        r = httpx.post(f"{base}/embeddings", json={"model": model, "input": texts[i : i + batch]}, timeout=300)
        r.raise_for_status()
        out += [d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"])]
    return out
