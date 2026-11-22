import json
from pathlib import Path

import pytest

from lit_review import debugbundle, obs, project

SECRET = "sk-test-SECRETVALUE-123456"


@pytest.fixture
def proj(tmp_path, monkeypatch):
    for k in ("LLM_BASE_URL", "EMBED_BASE_URL", "CHROME_CDP_URL"):
        monkeypatch.setenv(k, "http://127.0.0.1:1" + ("/v1" if k != "CHROME_CDP_URL" else ""))
    monkeypatch.setenv("ELSEVIER_API_KEY", SECRET)
    monkeypatch.setenv("PROXY_PASS", "p4ssw0rd-hunter2")
    root = project.init(tmp_path / "p")
    obs.init(root, "teste")
    return root


def test_redact_values_headers_urls():
    import os
    os.environ["SEMANTIC_SCHOLAR_API_KEY"] = "abcdef123456"
    t = obs.redact("k=abcdef123456 x-api-key: ZZZZZZ12345 https://u:pw@h/x?api_key=ABC&a=1")
    assert "abcdef123456" not in t and "ZZZZZZ12345" not in t and "u:pw" not in t and "api_key=<REDACTED>" in t
    assert "a=1" in t


def test_os_username_not_redacted_so_paths_stay_readable(monkeypatch):
    monkeypatch.setenv("USER", "tarsio")
    assert obs.redact("/home/tarsio/repos/x") == "/home/tarsio/repos/x"


def test_events_and_artifacts_are_redacted(proj):
    obs.event("probe", token=SECRET, nested={"a": [SECRET]})
    d = obs.capture("probe", {"a.txt": f"valor {SECRET}", "b.json": {"k": SECRET}})
    log = (proj / "logs" / "events.jsonl").read_text()
    assert SECRET not in log and "<REDACTED:ELSEVIER_API_KEY>" in log
    assert all(SECRET not in f.read_text() for f in Path(d).glob("*"))


def test_error_event_has_traceback_and_context(proj):
    try:
        raise ValueError("falha de teste")
    except ValueError as e:
        obs.error("onde", e, ctx_x=1)
    rec = json.loads((proj / "logs" / "events.jsonl").read_text().splitlines()[-1])
    assert rec["kind"] == "error" and rec["where"] == "onde" and "Traceback" in rec["traceback"] and rec["ctx_x"] == 1


def test_bundle_is_self_contained_and_leaks_nothing(proj):
    cfg = project.load(proj)
    obs.event("http", source="scopus", status=500, body=f"erro com {SECRET}")
    try:
        raise RuntimeError("boom " + SECRET)
    except RuntimeError as e:
        obs.error("fetch.direct", e)
        path = debugbundle.build(proj, cfg, exc=e)
    text = path.read_text()
    assert SECRET not in text and "p4ssw0rd-hunter2" not in text
    for marker in ("## 1. Contexto", "## 2. Exceção", "## 3. Doctor", "## 5. Banco de dados", "## 8. Eventos de erro", "Traceback", "fetch.direct"):
        assert marker in text
    assert oct(path.stat().st_mode)[-3:] == "600"


def test_llm_json_failure_captures_raw_responses(proj, monkeypatch):
    from lit_review import llm
    from lit_review.agents.review import Verdict
    monkeypatch.setattr(llm, "chat", lambda *a, **k: "isto não é json")
    with pytest.raises(RuntimeError) as ei:
        llm.chat_model("m", "sistema", "usuário", Verdict, retries=1)
    assert "artefatos:" in str(ei.value)
    art = Path(str(ei.value).split("artefatos: ")[1].rstrip("]"))
    assert json.loads((art / "raw_responses.json").read_text()) == ["isto não é json", "isto não é json"]
    assert (art / "system.txt").exists() and (art / "user.txt").exists()
