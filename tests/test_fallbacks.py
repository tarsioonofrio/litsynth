import asyncio
import socket

from lit_review import verify
from lit_review.agents import synth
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


def test_synth_usa_candidate_quando_modelo_ausente(tmp_path, monkeypatch):
    monkeypatch.setenv("CANDIDATE_MODEL", "cand")
    monkeypatch.setattr(synth, "_served", lambda n: False)
    monkeypatch.setattr(synth, "search_all", lambda *a: [{"title": "t", "year": 2024, "page": 1, "text": "x", "doi": "d", "arxiv_id": None}])
    monkeypatch.setattr(synth, "chat", lambda model, *a, **k: f"{model} [1]")
    res = synth.synthesize(None, "q", model="openscholar-8b")
    assert res["ok"] and res["model"] == "cand" and "openscholar-8b" in res["note"]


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
