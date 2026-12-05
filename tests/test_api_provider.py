"""A model from an OpenAI-compatible API: one pinned model, limits respected and no article text unless allowed."""
import httpx
import pytest

from litsynth import accounts, backends, project
from litsynth.study import bench, estimate, protocol, screen
from litsynth.tools import pace

from test_methods import make, screening, setup

CFG = {"openrouter": {"base_url": "https://api.example/v1", "key_env": "EXAMPLE_KEY"}}
MSG = [{"role": "user", "content": "titles"}]
SPEC = "openrouter:vendor/model:free"


@pytest.fixture(autouse=True)
def provider(monkeypatch):
    monkeypatch.setenv("EXAMPLE_KEY", "sk-example-secret-123")
    backends.set_providers(CFG)
    yield
    backends.set_providers(None)


def answers(monkeypatch, *replies):
    sent = []

    def post(url, json, headers, timeout):
        sent.append((url, json, headers))
        status, extra = replies[min(len(sent), len(replies)) - 1]
        return httpx.Response(status, json={"model": "vendor/model", "choices": [{"message": {"content": "<think>x</think>ok"}}]},
                              headers=extra, request=httpx.Request("POST", url))

    monkeypatch.setattr(backends.httpx, "post", post)
    return sent


def ask():
    with backends.metadata_only():
        return backends.run(SPEC, MSG)


def test_spec_and_call(monkeypatch):
    assert backends.parse(SPEC) == ("openrouter", "vendor/model:free", None)
    assert accounts.status("openrouter") == "ok" and "EXAMPLE_KEY" in backends.api_keys()
    sent = answers(monkeypatch, (200, {}))
    assert ask() == "ok"
    assert sent[0][0] == "https://api.example/v1/chat/completions" and sent[0][1]["model"] == "vendor/model:free"


def test_article_text_needs_permission(monkeypatch):
    sent = answers(monkeypatch, (200, {}))
    with pytest.raises(backends.TextNotAllowed, match="fulltext = false"):
        backends.run(SPEC, MSG)  # not marked as metadata only
    assert not sent
    backends.set_providers({"openrouter": CFG["openrouter"] | {"fulltext": True}})
    assert backends.run(SPEC, MSG) == "ok"


def test_routers_and_plain_http_are_refused(monkeypatch):
    answers(monkeypatch, (200, {}))
    for router in ("openrouter:openrouter/auto", "openrouter:openrouter/free"):
        with pytest.raises(backends.TextNotAllowed, match="exact model"):
            with backends.metadata_only():
                backends.run(router, MSG)
    with pytest.raises(SystemExit, match="https"):
        backends.set_providers({"x": {"base_url": "http://api.example/v1"}})
    with pytest.raises(SystemExit, match="another name"):
        backends.set_providers({"claude": {"base_url": "https://api.example/v1"}})


def test_daily_limit_and_long_refusal_stop_the_stage(monkeypatch):
    backends.set_providers({"openrouter": CFG["openrouter"] | {"rpd": 2}})
    sent = answers(monkeypatch, (200, {}))
    ask(), ask()
    with pytest.raises(backends.QuotaExhausted, match="tomorrow"):
        ask()
    assert len(sent) == 2
    backends.set_providers({"other": CFG["openrouter"]})
    sent = answers(monkeypatch, (429, {"retry-after": "3600"}))
    for _ in range(2):
        with pytest.raises(backends.QuotaExhausted):
            with backends.metadata_only():
                backends.run("other:m", MSG)
    assert len(sent) == 1 and pace.paused("api-other")


def test_short_refusal_waits_and_repeats(monkeypatch):
    sent = answers(monkeypatch, (429, {"retry-after": "0"}), (200, {}))
    assert ask() == "ok" and len(sent) == 2


def test_configuration_from_the_project(tmp_path):
    root = project.init(tmp_path / "p")
    toml = root / "litsynth.toml"
    toml.write_text(toml.read_text() + '\n[providers.groq]\nbase_url = "https://api.example/v1"\nkey_env = "GROQ_KEY"\n')
    project.load(root)
    assert backends.api_providers()["groq"]["fulltext"] is False
    assert estimate.single_program({"A": "groq:m", "B": "none", "C": "groq:m"})


def test_bench_measures_without_changing_the_study(tmp_path, monkeypatch):
    p = make(methods=["mapping"], human_check=False, known_papers=[], queries=[{"source": "openalex", "query": '"softmax"'}])
    con = setup(tmp_path, p)
    con.execute("INSERT INTO query_runs(study,source,query,complete,pilot,top,retrieved) VALUES('main','openalex','\"softmax\"',1,0,0,0)")
    run = con.execute("INSERT INTO snow_runs(study,iteration,direction,source,found,complete) VALUES('main',0,'start','protocol',2,1)").lastrowid
    for i, title in ((2, "Softmax unit"), (3, "Unrelated study")):
        con.execute("INSERT INTO candidates(id,title,year,venue,abstract,authors,source,doi) VALUES(?,?,2024,'V','a','A','x',?)",
                    (i, title, f"10.1/{i}"))
        con.execute("INSERT INTO snow_links VALUES(?,?)", (run, i))
    p = protocol.require(con, "main")
    screening(monkeypatch)
    screen.screen(con, "main", p, "title", {"A": "A", "B": "B", "C": "C"}, lambda s: None)
    monkeypatch.setattr(bench, "chat_model", screen.chat_model)
    before = con.execute("SELECT count(*) FROM decisions").fetchone()[0]
    text = bench.run(con, tmp_path, "main", p, SPEC, say=lambda s: None).read_text()
    assert "| Same decision | 100.0% |" in text and "| Included records it would exclude | 0 of" in text
    assert con.execute("SELECT count(*) FROM decisions").fetchone()[0] == before
