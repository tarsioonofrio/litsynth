"""PDF -> trechos por página -> embeddings (endpoint configurado) -> SQLite; busca por cosseno."""
import os

import numpy as np
import pymupdf

from .embed import embed

CHUNK, OVERLAP = 1200, 200


def pdf_pages(path: str) -> list[str]:
    with pymupdf.open(path) as d:
        return [pg.get_text() for pg in d]


def chunk_page(text: str) -> list[str]:
    text = " ".join(text.split())
    out, i = [], 0
    while i < len(text):
        out.append(text[i:i + CHUNK])
        i += CHUNK - OVERLAP
    return [c for c in out if len(c) > 80]


def index_candidate(con, cid: int, path: str) -> int:
    con.execute("DELETE FROM chunks WHERE candidate_id=?", (cid,))
    rows = [(pg + 1, c) for pg, t in enumerate(pdf_pages(path)) for c in chunk_page(t)]
    if not rows:
        return 0
    vecs = np.array(embed([c for _, c in rows]), dtype=np.float32)
    vecs /= np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-9
    con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('embed_model',?)", (_model(),))
    con.executemany("INSERT INTO chunks(candidate_id,page,text,embedding) VALUES(?,?,?,?)",
                    [(cid, pg, c, v.tobytes()) for (pg, c), v in zip(rows, vecs)])
    con.commit()
    return len(rows)


def _model() -> str:
    return os.environ.get("EMBED_MODEL", "bge-m3")


def _check_model(con) -> None:
    r = con.execute("SELECT value FROM meta WHERE key='embed_model'").fetchone()
    if r and r[0] != _model():
        raise RuntimeError(f"índice criado com o embedding '{r[0]}', mas o atual é '{_model()}': rode `lit-review run index --force`")


def search_chunks(con, cid: int, query: str, k: int = 5) -> list[dict]:
    rows = con.execute("SELECT page,text,embedding FROM chunks WHERE candidate_id=?", (cid,)).fetchall()
    if not rows:
        return []
    _check_model(con)
    q = np.array(embed([query])[0], dtype=np.float32)
    q /= np.linalg.norm(q) + 1e-9
    M = np.stack([np.frombuffer(r["embedding"], dtype=np.float32) for r in rows])
    top = np.argsort(-(M @ q))[:k]
    return [{"page": rows[i]["page"], "text": rows[i]["text"]} for i in top]


def search_all(con, query: str, k: int = 10) -> list[dict]:
    """Busca por cosseno em todos os trechos indexados (todos os artigos)."""
    rows = con.execute("SELECT c.candidate_id, c.page, c.text, c.embedding, k.title, k.doi, k.arxiv_id, k.year "
                       "FROM chunks c JOIN candidates k ON k.id=c.candidate_id").fetchall()
    if not rows:
        return []
    _check_model(con)
    q = np.array(embed([query])[0], dtype=np.float32)
    q /= np.linalg.norm(q) + 1e-9
    M = np.stack([np.frombuffer(r["embedding"], dtype=np.float32) for r in rows])
    return [dict(rows[i]) | {"embedding": None} for i in np.argsort(-(M @ q))[:k]]
