"""How many studies the writing should discuss in detail: the Advisor recommends, the person decides.

The Advisor sees only numbers (never the articles) and does not choose which studies go in: that is a rule of the code (`slr.deep_set`).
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
`studies`: your recommended number. `reason`: 2 or 3 short sentences in English, including the main thing the author
loses with that number. Do not recommend which studies."""


class Advice(BaseModel):
    studies: int
    reason: str


CUT_SYSTEM = """You are the Advisor of a systematic literature review with more screened records than can be read in full.
Records are ranked by a fixed rule (fit to the research questions and priorities, plus metadata). Recommend how many of the
highest ranked ones to carry forward. You receive counts only. Weigh coverage of the research questions, what a reader can use
and the cost (two full-text readings per record, plus quality assessment and extraction).
`studies`: your recommended number. `reason`: 2 or 3 short sentences in English, including what the author loses.
Do not recommend which records."""


def recommend_cut(p: Protocol, ranked: list, model: str) -> Advice | None:
    fit = Counter(min(int(r["fit"] * 5), 4) for r in ranked)
    years = Counter(r["year"] for r in ranked)
    user = "\n".join([f"Question: {p.question}", *(f"RQ{i}: {x}" for i, x in enumerate(p.research_questions, 1)),
                      *(f"P{i} (author priority): {x}" for i, x in enumerate(p.priorities, 1)),
                      f"Records: {len(ranked)}",
                      "Fit to questions and priorities (0 to 1): " + ", ".join(
                          f"{k / 5:.1f}-{(k + 1) / 5:.1f}: {fit[k]}" for k in range(4, -1, -1)),
                      "Per publication year: " + ", ".join(f"{y or 'unknown'}: {n}" for y, n in sorted(years.items(), key=str)),
                      "Records scoring 2 on each item: " + ", ".join(
                          f"{i}: {sum(r['items'].get(i) == 2 for r in ranked)}" for i in sorted(ranked[0]["items"]))])
    return _ask(CUT_SYSTEM, user, model, len(ranked), "select")


def _ask(system: str, user: str, model: str, top: int, study: str) -> Advice | None:
    try:
        got = chat_model(model, system, user, Advice)
    except Exception as e:  # noqa: BLE001  (the recommendation is only advice)
        obs.error("study.advice", e, study=study, model=model)
        return None
    return got.model_copy(update={"studies": max(1, min(got.studies, top))})


def recommend(con, study: str, p: Protocol, rows: list, model: str) -> Advice | None:
    """None if the Advisor does not answer (e.g. no quota): the question is asked anyway."""
    from .slr import scores
    years = Counter(r["year"] for r in rows)
    ids = {r["id"] for r in rows}
    graded = Counter(v for c, v in scores(con, study, p).items() if c in ids) if p.quality else Counter()
    user = "\n".join([f"Question: {p.question}", *(f"RQ{i}: {x}" for i, x in enumerate(p.research_questions, 1)),
                      f"Included studies: {len(rows)}",
                      "Per publication year: " + ", ".join(f"{y or 'unknown'}: {n}" for y, n in sorted(years.items(), key=str)),
                      *([f"Quality scores (maximum {len(p.quality)}): " + ", ".join(
                          f"{s:g}: {n} studies" for s, n in sorted(graded.items(), reverse=True))] if graded else [])])
    return _ask(SYSTEM, user, model, len(rows), study)
