"""Cliente mínimo para endpoint OpenAI-compatível."""
import os

import httpx


def chat(model: str, messages: list[dict], **kw) -> str:
    base = os.environ.get("LLM_BASE_URL", "http://localhost:11435/v1")
    r = httpx.post(f"{base}/chat/completions", json={"model": model, "messages": messages, **kw}, timeout=600)
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"]
