"""Leitura por trechos: título, resumo e só os trechos do texto mais parecidos com cada pergunta (embeddings).

O modelo continua lendo; a busca só escolhe o que ele lê. Em teste (30 artigos, 01/12/2026), com ~20 mil caracteres no lugar de
~49 mil, a classificação reencontrou 78% das categorias que a leitura do texto completo achava (89% na repetição do texto completo).
Por isso o relatório declara este modo e as respostas ficam à parte (`mapping.answer_version`).
"""
from pathlib import Path
from typing import Callable

import numpy as np

from ..embed import embed
from ..index import _MODEL_COL, _model, is_indexed
from . import answers, ask

BUDGET = 20_000  # caracteres de trechos por artigo (além do título e do resumo)


def _unit(texts: list[str]) -> np.ndarray:
    v = np.array(embed(texts), dtype=np.float32)
    return v / (np.linalg.norm(v, axis=1, keepdims=True) + 1e-9)


def queries(scheme) -> np.ndarray:
    """Uma pergunta por faceta: o nome, o significado e as categorias."""
    return _unit([f"{f.name}: {f.description}. {', '.join(f.categories)}" for f in scheme.facets])


def pick(con, cid: int, queries: np.ndarray, budget: int = BUDGET) -> str | None:
    """O começo do artigo e, alternando entre as perguntas, os trechos mais próximos de cada uma até o limite, na ordem do texto.
    None se o artigo não tem trechos indexados."""
    rows = con.execute(f"SELECT text, embedding FROM chunks WHERE candidate_id=? AND {_MODEL_COL}=? ORDER BY id",
                       (cid, _model())).fetchall()
    if not rows:
        return None
    scores = np.stack([np.frombuffer(r["embedding"], dtype=np.float32) for r in rows]) @ queries.T
    ranked = [list(np.argsort(-scores[:, j])) for j in range(scores.shape[1])]
    chosen, size, at = {0}, len(rows[0]["text"]), [0] * len(ranked)
    while size < budget and len(chosen) < len(rows):
        moved = False
        for j, order in enumerate(ranked):
            while at[j] < len(order) and int(order[at[j]]) in chosen:
                at[j] += 1
            if at[j] < len(order) and size < budget:
                i = int(order[at[j]])
                chosen.add(i)
                size += len(rows[i]["text"])
                moved = True
        if not moved:
            break
    parts, last = [], None
    for i in sorted(chosen):
        if last is not None and i != last + 1:
            parts.append("[...]")
        parts.append(rows[i]["text"])
        last = i
    return "\n".join(parts)


def _readable(con, papers: list[dict]) -> list[dict]:
    """Os artigos com PDF no disco, com o caminho (o mesmo que `answers.source` lê)."""
    out = []
    for p in papers:
        path = answers.pdf_path(con, p["id"])
        if path and Path(path).is_file():
            out.append(p | {"path": path})
    return out


def selector(con, papers: list[dict], scheme, say=print) -> Callable[[int], str | None]:
    """Indexa o que falta (o mesmo índice da revisão e do /ask) e devolve a função que escolhe os trechos de um artigo."""
    ask.prepare(con, _readable(con, papers), say)
    q = queries(scheme)
    return lambda cid: pick(con, cid, q)


def to_index(con, papers: list[dict]) -> int:
    """Quantos artigos com PDF ainda não têm trechos no índice."""
    return sum(not is_indexed(con, p["id"], p["path"]) for p in _readable(con, papers))
