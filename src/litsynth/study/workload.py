"""Rough estimate of what the user will have to check, shown before approving the protocol."""
import math

from . import answers
from .protocol import Protocol

INCLUDED = (0.10, 0.30)  # assumed included fraction (no way to know before screening)
MINUTES = {"title": 0.5, "fulltext": 5.0, "answer": 1.5}  # per checked item, assumption


def _sample(total: float, p: Protocol) -> int:
    return min(math.ceil(total), max(p.sample_min, math.ceil(p.sample_fraction * total)))


def estimate(p: Protocol, records: int) -> list[str]:
    """records: sum of the query results (with duplicates: it is a ceiling)."""
    if p.pilot:
        records = min(records, p.pilot * len(p.queries))
    if not records:
        return ["Size of the work: cannot be estimated without the query totals."]
    low, high = (records * f for f in INCLUDED)
    rows = [("title and abstract screening", _sample(records, p), _sample(records, p), MINUTES["title"])]
    if set(p.methods) & {"review", "snowballing"} or "mapping" in p.methods:
        rows.append(("full-text screening", _sample(low, p), _sample(high, p), MINUTES["fulltext"]))
    if "mapping" in p.methods:  # facets do not exist yet: assumes 3 to 6 answers per article
        rows.append(("mapping classifications", _sample(low * 3, p), _sample(high * 6, p), MINUTES["answer"]))
    if "review" in p.methods:
        rows.append(("quality scores", _sample(low * len(p.quality), p), _sample(high * len(p.quality), p), MINUTES["answer"]))
        rows.append(("extracted values", _sample(low * len(p.extraction), p), _sample(high * len(p.extraction), p), MINUTES["answer"]))
    hours = [sum(row[i] * row[3] for row in rows) / 60 for i in (1, 2)]
    out = [f"Size of the work (rough estimate): up to {records} records before removing duplicates.",
           "Items YOU will check:"]
    out += [f"  - {name}: {a if a == b else f'{a} to {b}'}" for name, a, b, _ in rows]
    out.append(f"  your time: about {hours[0]:.1f} to {hours[1]:.1f} h (assuming {INCLUDED[0]:.0%} to {INCLUDED[1]:.0%} included, "
               f"{MINUTES['title']} min per abstract, {MINUTES['fulltext']:.0f} min per full text and {MINUTES['answer']} min per answer)")
    if "snowballing" in p.methods:
        out.append("  snowballing adds rounds and new samples; it is not counted")
    out.append("  machine time is separate: reading the articles and writing may take hours")
    return out


def remaining(con, study: str, p: Protocol, rows: list, phase: str, solo: bool = False) -> list[str]:
    """Model calls still missing for these articles (maxima: not every item generates a check or a tie-break)."""
    from .slr import versions
    n = len(rows)
    each = 1 if solo else 2  # assessors per article
    ids = {r["id"] for r in rows}
    out = []
    if phase == "title":
        out.append(f"  full text: download {n} PDFs and {each * n} readings" + ("" if solo else ", plus the tie-breaks"))
    if "mapping" in p.methods:
        out.append(f"  mapping: reading and classification of {n} articles")
    if "review" in p.methods:
        v = versions(p)
        graded = [ids & set(answers.load(con, study, "quality", v["quality"], role)) for role in ("A", "B")[:each]]
        extracted = ids & set(answers.load(con, study, "extraction", v["extraction"]))
        if left := each * n - sum(map(len, graded)):
            out.append(f"  quality: {left} readings")
        if left := n - len(extracted):
            out.append(f"  extraction: {left} readings and up to {left * len(p.extraction)} Reviewer checks")
        deep = min(n, p.deep_limit or n)
        out.append(f"  writing: {deep} studies read in detail, if the current limit is kept (you decide before writing)")
    return ["What is missing, in model calls:", *out] if out else []
