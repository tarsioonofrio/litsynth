"""Quantos estudos a redação deve discutir em detalhe: o Advisor recomenda, a pessoa decide.

O Advisor vê só números (nunca os artigos) e não escolhe quais estudos entram: isso é regra do código (`slr.deep_set`).
"""
from collections import Counter

from pydantic import BaseModel

from .. import obs
from ..llm import chat_model
from .protocol import Protocol

SYSTEM = """You are the Advisor of a systematic literature review. Recommend how many included studies the narrative synthesis
should discuss in detail (each gets a full reading note and one or more paragraphs, 150 to 500 words; all the others appear only
in tables). You receive counts only. Weigh the length a reader can use, the number of research questions, the diversity needed to
answer them, and the cost (one full-paper reading per discussed study, plus drafting, editing and review).
`studies`: your recommended number. `reason`: 2 or 3 short sentences in Brazilian Portuguese, including the main thing the author
loses with that number. Do not recommend which studies."""


class Advice(BaseModel):
    studies: int
    reason: str


def recommend(con, study: str, p: Protocol, rows: list, model: str) -> Advice | None:
    """None se o Advisor não responder (ex.: sem cota): a pergunta é feita mesmo assim."""
    from .slr import scores
    years = Counter(r["year"] for r in rows)
    ids = {r["id"] for r in rows}
    graded = Counter(v for c, v in scores(con, study, p).items() if c in ids) if p.quality else Counter()
    user = "\n".join([f"Question: {p.question}", *(f"RQ{i}: {x}" for i, x in enumerate(p.research_questions, 1)),
                      f"Included studies: {len(rows)}",
                      "Per publication year: " + ", ".join(f"{y or 'unknown'}: {n}" for y, n in sorted(years.items(), key=str)),
                      *([f"Quality scores (maximum {len(p.quality)}): " + ", ".join(
                          f"{s:g}: {n} studies" for s, n in sorted(graded.items(), reverse=True))] if graded else [])])
    try:
        got = chat_model(model, SYSTEM, user, Advice)
    except Exception as e:  # noqa: BLE001  (a recomendação é só um conselho)
        obs.error("study.advice", e, study=study, model=model)
        return None
    return got.model_copy(update={"studies": max(1, min(got.studies, len(rows)))})
