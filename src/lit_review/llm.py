"""Cliente de modelos (endpoint OpenAI-compatível local ou CLIs hosted de backends.py), com saída JSON validada."""
import json
import os
import re
import time
from typing import TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from . import backends, obs, record

T = TypeVar("T", bound=BaseModel)


def _http_ctx(e: Exception) -> dict:
    resp = getattr(e, "response", None)
    return {"status": getattr(resp, "status_code", None), "body": (resp.text[:1500] if resp is not None else None)}


def _chars(messages: list[dict]) -> int:
    return sum(len(m["content"]) if isinstance(m["content"], str) else 0 for m in messages)


def chat(model: str, messages: list[dict], **kw) -> str:
    if record.replay_now():
        return record.replay_call(model, messages)
    with record.call(model, messages, kw) as rec:
        rec["response"] = _chat(model, messages, **kw)
    return rec["response"]


def _chat(model: str, messages: list[dict], **kw) -> str:
    provider, name, _ = backends.parse(model)
    if provider != "local":
        return backends.run(model, messages)
    model = name
    base = os.environ.get("LLM_BASE_URL", "http://localhost:11435/v1")
    t = time.time()
    try:
        r = httpx.post(f"{base}/chat/completions", json={"model": model, "messages": messages, **kw}, timeout=900)
        r.raise_for_status()
    except httpx.HTTPError as e:
        obs.error("llm.chat", e, model=model, base=base, secs=round(time.time() - t, 2), prompt_chars=_chars(messages), **_http_ctx(e))
        raise
    data = r.json()
    if data.get("model"):
        record.note(model_reported=[data["model"]])
    choice = data["choices"][0]
    txt = choice["message"]["content"] or ""
    obs.event("llm", model=model, secs=round(time.time() - t, 2), prompt_chars=_chars(messages), resp_chars=len(txt),
              finish_reason=choice.get("finish_reason"), effort=kw.get("reasoning_effort"))
    return re.sub(r"<think>.*?</think>", "", txt, flags=re.S).strip()


def chat_stream(model: str, messages: list[dict], on_token=None, on_wait=None, meta: dict | None = None, **kw) -> str:
    """`on_wait(estado, segundos)` é chamado enquanto não há texto: "aguardando o modelo" (fila/carga) ou "pensando".
    Se `meta` for dado, recebe `finish_reason` ("length" = resposta cortada; os CLIs hosted não informam)."""
    meta = {} if meta is None else meta
    if record.replay_now():
        return record.replay_call(model, messages)
    with record.call(model, messages, kw) as rec:
        rec["response"] = _stream(model, messages, on_token, on_wait, meta, **kw)
        rec["finish_reason"] = meta.get("finish_reason")
    return rec["response"]


def _stream(model: str, messages: list[dict], on_token, on_wait, meta: dict, **kw) -> str:
    provider, name, _ = backends.parse(model)
    if provider != "local":
        return backends.run(model, messages, on_token=on_token, on_wait=on_wait)
    model = name
    try:
        return _chat_stream(model, messages, on_token, on_wait, meta, **kw)
    except httpx.TransportError as e:  # conexão recusada, timeout, queda no meio do stream
        obs.error("llm.stream", e, model=model, base=os.environ.get("LLM_BASE_URL"))
        raise


def _chat_stream(model: str, messages: list[dict], on_token=None, on_wait=None, meta=None, **kw) -> str:
    """Resposta em streaming (SSE); remove blocos <think> do que é exibido e retornado."""
    base = os.environ.get("LLM_BASE_URL", "http://localhost:11435/v1")
    out: list[str] = []
    buf, in_think = "", False

    first: dict = {}  # segundos até o primeiro raciocínio e o primeiro texto (vão para o log)

    def waiting(state: str) -> None:
        if on_wait and not out:
            on_wait(state, time.time() - t0)

    def emit(t: str) -> None:
        if t:
            first.setdefault("text", round(time.time() - t0, 1))
            out.append(t)
            if on_token:
                on_token(t)

    t0 = time.time()
    with httpx.stream("POST", f"{base}/chat/completions", timeout=900,
                      json={"model": model, "messages": messages, "stream": True, **kw}) as r:
        if r.status_code >= 400:
            r.read()
            exc = httpx.HTTPStatusError(f"HTTP {r.status_code}", request=r.request, response=r)
            obs.error("llm.stream", exc, model=model, base=base, status=r.status_code, body=r.text[:1500])
            raise exc
        waiting("aguardando o modelo")
        for line in r.iter_lines():
            if not line.startswith("data:") or line.strip() == "data: [DONE]":
                waiting("pensando" if "think" in first else "aguardando o modelo")  # keep-alive do broker
                continue
            try:
                data = json.loads(line[5:])
                if data.get("model"):
                    record.note(model_reported=[data["model"]])
                choice = data["choices"][0]
                if choice.get("finish_reason"):
                    first["finish"] = choice["finish_reason"]
                delta = choice["delta"]
                piece = delta.get("content") or ""
            except (json.JSONDecodeError, KeyError, IndexError):
                continue
            if delta.get("reasoning_content") or in_think:
                first.setdefault("think", round(time.time() - t0, 1))
                waiting("pensando")
            buf += piece
            while True:
                if in_think:
                    i = buf.find("</think>")
                    if i == -1:
                        buf = buf[-8:]
                        break
                    buf, in_think = buf[i + 8:], False
                else:
                    i = buf.find("<think>")
                    if i == -1:
                        safe = buf[:-7] if len(buf) > 7 else ""
                        emit(safe)
                        buf = buf[len(safe):]
                        break
                    emit(buf[:i])
                    buf, in_think = buf[i + 7:], True
    if not in_think:
        emit(buf)
    obs.event("llm_stream", model=model, secs=round(time.time() - t0, 2), prompt_chars=_chars(messages), resp_chars=sum(map(len, out)),
              first_think_s=first.get("think"), first_text_s=first.get("text"), finish_reason=first.get("finish"))
    if meta is not None:
        meta["finish_reason"] = first.get("finish")
    return "".join(out).strip()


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


def chat_model(model: str, system: str, user: str, schema: type[T], retries: int = 2, log=None, **kw) -> T:
    """Pede JSON conforme `schema`; valida com Pydantic e reenvia o erro ao modelo se falhar."""
    msgs = [{"role": "system", "content": system + "\n\nResponda SOMENTE com um objeto JSON (os VALORES preenchidos, não o schema) "
             "neste formato:\n" + json.dumps(_skeleton(schema.model_json_schema()), ensure_ascii=False)},
            {"role": "user", "content": user}]
    last, raws = "", []
    for attempt in range(retries + 1):
        t = time.time()
        raw = chat(model, msgs, temperature=0, **kw)
        if log:
            log(model, msgs[-1]["content"], raw, time.time() - t)
        try:
            return schema.model_validate_json(_extract_json(raw))
        except (ValidationError, ValueError) as e:
            last = str(e)[:400]
            raws.append(raw)
            obs.event("llm_json_invalid", model=model, schema=schema.__name__, attempt=attempt, error=last, raw=raw[:3000])
            msgs += [{"role": "assistant", "content": raw},
                     {"role": "user", "content": f"JSON inválido ({last}). Corrija e responda só com o JSON."}]
    art = obs.capture(f"llm-json-{schema.__name__}", {"system.txt": system, "user.txt": user, "raw_responses.json": raws,
                                                      "last_error.txt": last, "schema_skeleton.json": _skeleton(schema.model_json_schema())})
    raise RuntimeError(f"{model}: JSON inválido após {retries + 1} tentativas: {last} [artefatos: {art}]")
