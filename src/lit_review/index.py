"""HTML do arXiv (quando há) ou PDF por página -> trechos -> embeddings (endpoint configurado) -> SQLite; busca por cosseno."""
import os

import numpy as np
import pymupdf

from . import fulltext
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


def chunk_text(text: str) -> list[str]:
    """Trechos que respeitam as linhas (uma linha de tabela não é cortada), com sobreposição."""
    out, cur, size = [], [], 0
    for line in text.split("\n"):
        for piece in ([line] if len(line) <= CHUNK else chunk_page(line)):
            if cur and size + len(piece) > CHUNK:
                out.append("\n".join(cur))
                keep, size = [], 0
                for prev in reversed(cur):
                    if size + len(prev) > OVERLAP:
                        break
                    keep.insert(0, prev)
                    size += len(prev) + 1
                cur = keep
            cur.append(piece)
            size += len(piece) + 1
    out.append("\n".join(cur))
    return [c.strip() for c in out if len(c.strip()) > 80]


def document_chunks(path: str) -> list[tuple[int, str]]:
    """(página, trecho). Página 0 = texto do HTML, que não tem páginas."""
    html = fulltext.text(path)
    if html:
        return [(0, c) for c in chunk_text(html)]
    return [(pg + 1, c) for pg, t in enumerate(pdf_pages(path)) for c in chunk_page(t)]


def is_indexed(con, cid: int, path: str) -> bool:
    """False se não há trechos ou se eles vieram de outra fonte (ex.: o HTML foi baixado depois)."""
    row = con.execute("SELECT min(page) FROM chunks WHERE candidate_id=?", (cid,)).fetchone()
    return row[0] is not None and (row[0] == 0) == (fulltext.text(path) is not None)


def index_candidate(con, cid: int, path: str) -> int:
    con.execute("DELETE FROM chunks WHERE candidate_id=?", (cid,))
    rows = document_chunks(path)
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
