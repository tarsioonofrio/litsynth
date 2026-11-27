import asyncio
import socket

from lit_review import verify
from lit_review.agents import survey
from lit_review.db import connect
from lit_review.tools.proxy import AuthProxy


async def _serve(handler):
    srv = await asyncio.start_server(handler, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1]


def _tunnel(status: bytes) -> bytes:
    """Abre um CONNECT para um destino de eco através do encaminhador, com um upstream que responde `status`."""
    async def run():
        async def upstream(r, w):
            await r.readuntil(b"\r\n\r\n")
            w.write(b"HTTP/1.1 " + status + b"\r\n\r\n")
            await w.drain()
            w.close()

        async def echo(r, w):
            w.write(await r.read(100))
            await w.drain()
            w.close()

        up, up_port = await _serve(upstream)
        dst, dst_port = await _serve(echo)
        port = await asyncio.to_thread(AuthProxy(f"127.0.0.1:{up_port}", "u", "p").start)
        r, w = await asyncio.open_connection("127.0.0.1", port)
        w.write(f"CONNECT 127.0.0.1:{dst_port} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
        if b" 200 " in head:
            w.write(b"ola")
            head += await asyncio.wait_for(r.read(100), 5)
        w.close()
        up.close()
        dst.close()
        return head
    return asyncio.run(run())


def test_proxy_403_conecta_direto():
    out = _tunnel(b"403 Forbidden")
    assert b" 200 " in out and out.endswith(b"ola")


def test_proxy_407_nao_contorna():
    assert b" 407 " in _tunnel(b"407 Proxy Authentication Required")


def test_redacao_usa_candidate_quando_modelo_ausente(monkeypatch):
    monkeypatch.setattr(survey, "_served", lambda n: False)
    monkeypatch.delenv("SYNTH_MODEL", raising=False)
    monkeypatch.setenv("CANDIDATE_MODEL", "cand")
    said = []
    m = survey.pick_models({"synth": "openscholar-8b", "candidate": "cand", "reviewer": "rev"}, said.append)
    assert m["writer"] == "cand" and "openscholar-8b" in said[0]


def test_verify_desliga_fonte_que_falha(tmp_path, monkeypatch):
    con = connect(tmp_path / "x.db")
    for i in range(6):
        con.execute("INSERT INTO candidates(title,status,source) VALUES(?,?,?)", (f"t{i}", "include", "x"))
    calls = []

    def boom(c, d):
        calls.append(1)
        raise RuntimeError("429")

    monkeypatch.setitem(verify.SOURCES, "semanticscholar", boom)
    verify.verify_candidates(con, tmp_path, sources=["semanticscholar"], say=lambda *a: None)
    assert len(calls) == verify.MAX_FAILURES


def test_autocomplete_dos_comandos():
    from lit_review.chat import suggestions
    names = lambda t: [s[0] for s in suggestions(t)]
    assert "run" in names("/") and names("/ap") == ["approve"]
    assert "synthesize" in names("/run ") and "--force" in names("/run ")
    assert names("/run se") == ["search"]
    assert names("/run index,ex") == ["extract"] and "index" not in names("/run index,")
    assert names("/run synthesize --f") == ["--force"] and "search" not in names("/run synthesize ")
    assert names("/doctor --") == ["--deep"]
    assert names("texto /ru") == [] and names("/a\nb") == []


def test_s2_lote_alimenta_o_cache_do_lookup(tmp_path, monkeypatch):
    from lit_review.tools.search import semanticscholar as s2
    calls = []

    class R:
        status_code = 200

        def __init__(self, ids):
            self.ids = ids

        def raise_for_status(self):
            pass

        def json(self):
            return [None if "missing" in i else {"title": "T " + i, "year": 2024, "externalIds": {}} for i in self.ids]

    def fake(method, path, **kw):
        calls.append((method, path, kw["json"]["ids"]))
        return R(kw["json"]["ids"])

    monkeypatch.setattr(s2, "_request", fake)
    monkeypatch.setattr(s2, "BATCH", 2)
    cands = [{"doi": "10.1/a(b)", "arxiv_id": None, "title": "a"}, {"doi": None, "arxiv_id": "1706.03762", "title": "b"},
             {"doi": "10.1/missing", "arxiv_id": None, "title": "c"}]
    assert s2.prefetch(cands, tmp_path) == 2
    assert [len(c[2]) for c in calls] == [2, 1] and calls[0][:2] == ("POST", "/paper/batch")
    monkeypatch.setattr(s2, "_request", lambda *a, **k: (_ for _ in ()).throw(AssertionError("não devia ir à rede")))
    assert s2.lookup(cands[0], tmp_path)["title"] == "T DOI:10.1/a(b)"
    assert s2.lookup(cands[1], tmp_path)["found"]
    assert s2.cached(cands[0], tmp_path) and not s2.cached(cands[2], tmp_path)
    assert s2.prefetch(cands, tmp_path) == 0  # tudo em cache


def test_s2_espera_de_verdade_depois_de_429(monkeypatch):
    from lit_review.tools.search import semanticscholar as s2
    slept, answers = [], [429, 429, 200]
    monkeypatch.setattr(s2, "throttle", lambda *a: None)
    monkeypatch.setattr(s2.time, "sleep", slept.append)
    monkeypatch.setattr(s2, "http", lambda *a, **k: type("R", (), {"status_code": answers.pop(0)})())
    assert s2._request("GET", "/x").status_code == 200 and slept == list(s2.BACKOFF[:2])
    slept.clear()
    answers[:] = [429] * 20
    assert s2._request("GET", "/x").status_code == 429 and slept == list(s2.BACKOFF)


def test_fetch_doi_do_arxiv_e_preprint_por_titulo(tmp_path, monkeypatch):
    from lit_review.tools import fetch as f
    got = []
    monkeypatch.setattr(f, "fetch_arxiv", lambda aid, d: got.append(aid) or {"status": "ok", "source": "arxiv"})
    assert f.fetch({"doi": "10.48550/arxiv.2504.17768", "title": "x"}, tmp_path)["source"] == "arxiv" and got == ["2504.17768"]

    class Agent:
        def fetch(self, ref, d):
            return {"status": "pending", "source": "browser", "error": "paywall"}

    monkeypatch.setattr(f, "find_by_title", lambda t: "2401.00001")
    res = f.fetch({"doi": "10.1016/x", "title": "t"}, tmp_path, Agent())
    assert res["source"] == "arxiv-title" and got[-1] == "2401.00001"
    monkeypatch.setattr(f, "find_by_title", lambda t: None)
    res = f.fetch({"doi": "10.1016/x", "title": "t"}, tmp_path, Agent())
    assert res["status"] == "pending" and "paywall" in res["error"]


def test_fetch_reabre_o_navegador_que_caiu(tmp_path, monkeypatch):
    from lit_review.tools.fetch.browser import BrowserAgent
    monkeypatch.setenv("LIT_REVIEW_NO_AUTOSTART", "1")
    agent = BrowserAgent()
    agent.model = ""
    ensured, calls = [], []
    monkeypatch.setattr(agent, "_ensure", lambda: ensured.append(1))
    monkeypatch.setattr(agent, "_resolve", lambda ref: "https://x/y")

    def direct(url):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("Target page, context or browser has been closed")
        return None, {"trace": []}

    monkeypatch.setattr(agent, "_direct", direct)
    agent.fetch({"doi": "10.1/z"}, tmp_path)
    assert len(calls) == 2 and len(ensured) == 2
