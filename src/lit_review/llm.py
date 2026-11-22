"""Cliente mínimo para endpoint OpenAI-compatível, com saída JSON validada."""
import json
import os
import re
import time
from typing import TypeVar

import httpx
from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


def chat(model: str, messages: list[dict], **kw) -> str:
    base = os.environ.get("LLM_BASE_URL", "http://localhost:11435/v1")
    r = httpx.post(f"{base}/chat/completions", json={"model": model, "messages": messages, **kw}, timeout=900)
    r.raise_for_status()
    txt = r.json()["choices"][0]["message"]["content"] or ""
    return re.sub(r"<think>.*?</think>", "", txt, flags=re.S).strip()


def _extract_json(txt: str) -> str:
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", txt, re.S) or re.search(r"(\{.*\})", txt, re.S)
    return m.group(1) if m else txt


def _skeleton(schema: dict, node: dict | None = None):
    """Esqueleto de exemplo (não o schema), p.ex. {"supported": "yes|no|partial", "issue": "texto"}."""
    node = node if node is not None else schema
    if "$ref" in node:
        return _skeleton(schema, schema["$defs"][node["$ref"].split("/")[-1]])
    if "enum" in node:
        return "|".join(map(str, node["enum"]))
    if "anyOf" in node:
        opts = [o for o in node["anyOf"] if o.get("type") != "null"]
        return _skeleton(schema, opts[0]) if opts else None
    t = node.get("type")
    if t == "object":
        return {k: _skeleton(schema, v) for k, v in node.get("properties", {}).items()}
    if t == "array":
        return [_skeleton(schema, node.get("items", {}))]
    return {"string": "texto", "integer": 0, "number": 0.0, "boolean": False}.get(t, None)


def chat_model(model: str, system: str, user: str, schema: type[T], retries: int = 2, log=None) -> T:
    """Pede JSON conforme `schema`; valida com Pydantic e reenvia o erro ao modelo se falhar."""
    msgs = [{"role": "system", "content": system + "\n\nResponda SOMENTE com um objeto JSON (os VALORES preenchidos, não o schema) "
             "neste formato:\n" + json.dumps(_skeleton(schema.model_json_schema()), ensure_ascii=False)},
            {"role": "user", "content": user}]
    last = ""
    for attempt in range(retries + 1):
        t = time.time()
        raw = chat(model, msgs, temperature=0)
        if log:
            log(model, msgs[-1]["content"], raw, time.time() - t)
        try:
            return schema.model_validate_json(_extract_json(raw))
        except (ValidationError, ValueError) as e:
            last = str(e)[:400]
            msgs += [{"role": "assistant", "content": raw},
                     {"role": "user", "content": f"JSON inválido ({last}). Corrija e responda só com o JSON."}]
    raise RuntimeError(f"{model}: JSON inválido após {retries + 1} tentativas: {last}")
