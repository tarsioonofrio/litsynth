"""Troca do modelo de embeddings: atalho openai:, reindexação e limite de taxa."""
import httpx
import pytest

from lit_review import embed, index, project
from lit_review.db import connect


def test_atalho_openai():
    local = {"base_url": "http://localhost:11435/v1", "model": "bge-m3", "api_key_env": ""}
    assert project.embedding_settings(local) == ("http://localhost:11435/v1", "bge-m3", "")
    assert project.embedding_settings(local | {"model": "openai:text-embedding-3-large"}) == (
        "https://api.openai.com/v1", "text-embedding-3-large", "OPENAI_API_KEY")


def test_troca_de_modelo_reindexa(tmp_path, monkeypatch):
    monkeypatch.setattr(index, "document_chunks", lambda p: [(1, "x" * 100)])
    monkeypatch.setattr(index, "embed", lambda xs: [[1.0] * (2 if index._model() == "bge-m3" else 3) for _ in xs])
    monkeypatch.setenv("EMBED_MODEL", "bge-m3")
    con = connect(tmp_path / "x.db")
    for cid in (1, 2):
        con.execute("INSERT INTO candidates(id,title) VALUES(?,?)", (cid, f"t{cid}"))
        index.index_candidate(con, cid, "a.pdf")
    con.execute("UPDATE chunks SET model=NULL")  # banco de versão anterior
    assert index.is_indexed(con, 1, "a.pdf")
    monkeypatch.setenv("EMBED_MODEL", "text-embedding-3-large")
    assert not index.is_indexed(con, 1, "a.pdf")
    with pytest.raises(RuntimeError, match="bge-m3"):
        index.search_all(con, "q")
    index.index_candidate(con, 1, "a.pdf")  # reindexar um só não pode misturar os modelos
    assert index.is_indexed(con, 1, "a.pdf") and not index.is_indexed(con, 2, "a.pdf")
    assert [h["candidate_id"] for h in index.search_all(con, "q")] == [1]
    assert index.search_chunks(con, 1, "q")
    with pytest.raises(RuntimeError, match="index --force"):
        index.search_chunks(con, 2, "q")


def test_limite_de_taxa(monkeypatch):
    replies = [(429, {"error": "rate"}), (200, {"data": [{"index": 0, "embedding": [1.0]}]})]
    sleeps = []

    def post(url, **kw):
        status, body = replies.pop(0)
        return httpx.Response(status, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(embed.httpx, "post", post)
    monkeypatch.setattr(embed.time, "sleep", sleeps.append)
    assert embed.embed(["a"]) == [[1.0]] and sleeps == [2]
    replies.append((429, {"error": {"code": "insufficient_quota"}}))
    with pytest.raises(httpx.HTTPStatusError):
        embed.embed(["a"])
    assert sleeps == [2]
