"""Reading by excerpts: title, abstract and only the passages of the text most similar to each question (embeddings).

The model still reads; the search only chooses what it reads. In a test (30 articles, 01/12/2026), with ~20 thousand characters instead of
~49 thousand, the classification found again 78% of the categories that reading the full text found (89% on the repeated full text).
That is why the report declares this mode and the answers are kept apart (`mapping.answer_version`).
"""
from pathlib import Path
from typing import Callable

import numpy as np

from ..embed import embed
from ..index import _MODEL_COL, _model, is_indexed
from . import answers, ask

BUDGET = 20_000  # characters of excerpts per article (besides the title and the abstract)


def _unit(texts: list[str]) -> np.ndarray:
    v = np.array(embed(texts), dtype=np.float32)
    return v / (np.linalg.norm(v, axis=1, keepdims=True) + 1e-9)


def queries(scheme) -> np.ndarray:
    """One question per facet: the name, the meaning and the categories."""
    return _unit([f"{f.name}: {f.description}. {', '.join(f.categories)}" for f in scheme.facets])


def pick(con, cid: int, queries: np.ndarray, budget: int = BUDGET) -> str | None:
    """The beginning of the article and, alternating between the questions, the closest passages to each up to the limit, in text order.
    None if the article has no indexed chunks."""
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
    """The articles with a PDF on disk, with the path (the same one `answers.source` reads)."""
    out = []
    for p in papers:
        path = answers.pdf_path(con, p["id"])
        if path and Path(path).is_file():
            out.append(p | {"path": path})
    return out


def selector(con, papers: list[dict], scheme, say=print) -> Callable[[int], str | None]:
    """Indexes what is missing (the same index as the review and /ask) and returns the function that picks an article's excerpts."""
    ask.prepare(con, _readable(con, papers), say)
    q = queries(scheme)
    return lambda cid: pick(con, cid, q)


def to_index(con, papers: list[dict]) -> int:
    """How many articles with a PDF have no chunks in the index yet."""
    return sum(not is_indexed(con, p["id"], p["path"]) for p in _readable(con, papers))
