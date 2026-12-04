"""Overview of everything one part of the survey returned (databases or snowballing), computed by the code from the
metadata, for the person to decide where to go: years, venues, authors, institutions, countries, keywords, terms, topic
map, most cited and what the selection did with each group.

Uses the database and the Scopus responses already recorded (keywords, affiliations, citations); queries no databases and no
language models. The topics come from the local embeddings of the abstracts. Describes what the search returned, not the whole field.
"""
import csv
import gzip
import json
import math
import re
from collections import Counter
from itertools import combinations
from pathlib import Path

import httpx
import numpy as np

from .. import obs, report_html
from . import charts, refs, screen, search, select
from .ask import _cached
from .protocol import Protocol, folder

# leftovers from PDFs that the databases sometimes return as if they were a reference
_NOT_A_TITLE = re.compile(r"license agreement|restrictions apply|authorized licensed|this paper is included|downloaded on|"
                          r"all rights reserved", re.I)
SCOPES = {"base": "database search", "snowball": "snowballing"}
TOP = 15
GROUPS = 8  # at most: it is what the palette distinguishes, always with the topic number alongside
STOP = set("""a about above across after again against all also am among an and any approach approaches are as at based be
because been before being below between both but by can could data demonstrate demonstrates design designs did different do
does doing down due during each effective efficient efficiency enable enables et evaluation existing experimental few first
for from further furthermore had has have having he her here high higher his how however i if improve improved improvement
improves in including into is it its itself large leading low lower may method methods model models more moreover most much
must new no nor not novel number of off often on once one only or other our out over overall own paper performance present
presents propose proposed proposes provide provides recent reduce reduced reduces reducing reduction related remains require
required requires respectively result results same several shows show shown significant significantly since so some state study
such than that the their them then there therefore these they this those through thus time to too two under up up-to upon
use used uses using various very via was we well were what when where whereas whether which while who whom why will with
within without work works would yet you your achieve achieved achieves achieving compared compare comparison addition
additionally introduce introduces art challenge challenges challenging key main major need needs problem solution solutions
task tasks technique techniques system systems framework present offers offer rights reserved ieee acm elsevier copyright
contain contains topic topics""".split())


# ---------------------------------------------------------------- metadados

def scopus_metadata(root: Path) -> dict[str, dict]:
    """{eid or doi: keywords, countries, institutions, citations, type}, from the Scopus responses already recorded."""
    out: dict[str, dict] = {}
    bad = 0
    for path in sorted((root / "record" / "http").glob("*/*.gz")):
        try:
            raw = gzip.decompress(path.read_bytes())
            if b'"search-results"' not in raw[:200]:
                continue
            entries = json.loads(raw)["search-results"].get("entry", [])
        except (OSError, EOFError, ValueError, KeyError, AttributeError) as e:
            bad += 1
            obs.error("study.landscape.response", e, path=str(path))
            continue
        for e in entries:
            places = e.get("affiliation") or []
            where = {a.get("afid"): a.get("affilname") for a in places if isinstance(a, dict)}
            people = []
            for a in e.get("author") or []:
                if a.get("authid") and a.get("authname"):
                    ids = [x.get("$") for x in a.get("afid") or [] if isinstance(x, dict)]
                    people.append([str(a["authid"]), a["authname"], next((where[i] for i in ids if where.get(i)), "")])
            item = {"people": people, "keywords": [k.strip() for k in str(e.get("authkeywords") or "").split("|") if k.strip()],
                    "countries": sorted({a["affiliation-country"] for a in places if a.get("affiliation-country")}),
                    "institutions": sorted({a["affilname"] for a in places
                                            if a.get("affilname") and len(a["affilname"]) > 5}),
                    "citations": int(e["citedby-count"]) if str(e.get("citedby-count") or "").isdigit() else None,
                    "type": str(e.get("subtypeDescription") or "")}
            for key in (e.get("eid"), str(e.get("prism:doi") or "").lower()):
                if key:
                    old = out.get(key, {})
                    out[key] = {k: v or old.get(k, v) for k, v in item.items()}
    if bad:
        obs.event("study_landscape_unreadable", n=bad)
    return out


def fates(con, study: str, p: Protocol, rows: list[dict]) -> dict[int, str]:
    """What the selection did with each record, so far."""
    crit = p.criteria_hash()
    title, full = screen.decisions(con, study, "title", crit), screen.decisions(con, study, "fulltext", crit)
    skip = select.deferred(con, study, p)
    kept = {r["id"] for r in screen.included(con, study, p)[0]}
    out = {}
    for r in rows:
        i = r["id"]
        t, f = title.get(i, {}).get("final", {}).get("decision"), full.get(i, {}).get("final", {}).get("decision")
        out[i] = ("outside years" if not screen.in_years(p, r["year"]) else "excluded (abstract)" if t == "exclude"
                  else "excluded (full text)" if f == "exclude" else "not prioritised" if i in skip
                  else "included" if i in kept else "awaiting full text" if t == "include" else "not screened")
    return out


def collect(con, root: Path, study: str, p: Protocol, scope: str) -> list[dict]:
    rows = search.records(con, study, p)
    if scope == "base":
        rows = [r for r in rows if r["batch"] == 0] if p.queries else []
    elif p.queries:
        rows = [r for r in rows if r["batch"] != 0]
    meta = scopus_metadata(root)
    known = dict(con.execute("SELECT candidate_id, citations FROM metrics WHERE citations IS NOT NULL").fetchall())
    fate = fates(con, study, p, rows)
    out = []
    for r in rows:
        m = meta.get(r.get("eid") or "") or meta.get((r.get("doi") or "").lower()) or {}
        cites = m.get("citations")
        out.append(dict(r) | {"people": m.get("people", []), "keywords": m.get("keywords", []), "countries": m.get("countries", []),
                              "institutions": m.get("institutions", []), "type": m.get("type", ""),
                              "citations": cites if cites is not None else known.get(r["id"]), "fate": fate[r["id"]]})
    return out


# ---------------------------------------------------------------- termos e temas

def _singular(word: str) -> str:
    """"llms" and "llm" count together; "analysis", "bias" and "class" stay as they are."""
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "is", "us", "as")):
        return word[:-1]
    return word


def terms(text: str) -> set[str]:
    """Words and pairs of neighboring words, without the generic ones."""
    words = re.findall(r"[a-z][a-z0-9+\-]*[a-z0-9+]|[a-z]", text.lower())
    keep = [_singular(w) if w not in STOP and _singular(w) not in STOP and len(w) > 2 else None for w in words]
    pairs = {f"{a} {b}" for a, b in zip(keep, keep[1:]) if a and b}
    return {w for w in keep if w} | pairs


def clusters(vectors: np.ndarray, k: int, seed: int = 0) -> np.ndarray:
    """k-means over normalized vectors (cosine similarity), deterministic; groups from the largest to the smallest."""
    rng = np.random.default_rng(seed)
    centres = [vectors[int(rng.integers(len(vectors)))]]
    for _ in range(1, k):
        far = np.clip(1 - np.max(vectors @ np.array(centres).T, axis=1), 0, None) ** 2
        centres.append(vectors[int(rng.choice(len(vectors), p=far / far.sum()))] if far.sum() > 0 else vectors[0])
    C = np.array(centres)
    labels = np.zeros(len(vectors), int)
    for step in range(60):
        new = np.argmax(vectors @ C.T, axis=1)
        if step and (new == labels).all():
            break
        labels = new
        for j in range(k):
            members = vectors[labels == j]
            if len(members):
                c = members.sum(axis=0)
                C[j] = c / (np.linalg.norm(c) + 1e-9)
    order = {old: new for new, (old, _) in enumerate(Counter(labels.tolist()).most_common())}
    return np.array([order[x] for x in labels.tolist()])


def layout(vectors: np.ndarray, seed: int = 0, iterations: int = 500) -> np.ndarray:
    """t-SNE projection in two dimensions (similar neighbors stay close; large distances mean nothing)."""
    n = len(vectors)
    if n < 4:
        return np.array([[math.cos(i), math.sin(i)] for i in range(n)])
    centred = vectors - vectors.mean(axis=0)
    u, s, _ = np.linalg.svd(centred, full_matrices=False)
    X = (u[:, :50] * s[:50]).astype(np.float32)
    sq = (X ** 2).sum(axis=1)
    D = np.maximum(sq[:, None] + sq[None, :] - 2 * X @ X.T, 0)
    np.fill_diagonal(D, np.inf)
    target = math.log(min(30.0, (n - 1) / 3))
    low, high, beta = np.zeros(n), np.full(n, np.inf), np.ones(n) / np.maximum(np.median(D[np.isfinite(D)]), 1e-9)
    nearest = np.where(np.isfinite(D), D, 0) - np.min(D, axis=1)[:, None]
    np.fill_diagonal(nearest, np.inf)
    for _ in range(50):  # width of each point for the chosen perplexity
        P = np.exp(-np.where(np.isfinite(nearest), nearest, 1e30) * beta[:, None])
        np.fill_diagonal(P, 0)
        P /= P.sum(axis=1, keepdims=True) + 1e-12
        entropy = -(P * np.log(P + 1e-12)).sum(axis=1)
        wide = entropy > target
        low, high = np.where(wide, beta, low), np.where(wide, high, beta)
        beta = np.where(np.isinf(high), beta * 2, (low + high) / 2)
    P = ((P + P.T) / (2 * n)).astype(np.float32)
    P = np.maximum(P, 1e-12)
    Y = (u[:, :2] * s[:2]).astype(np.float32)
    Y = Y / (np.std(Y[:, 0]) + 1e-9) * 1e-4 + np.random.default_rng(seed).normal(0, 1e-5, Y.shape).astype(np.float32)
    step, gains = np.zeros_like(Y), np.ones_like(Y)
    rate = max(n / 12, 50)
    for it in range(iterations):
        sq = (Y ** 2).sum(axis=1)
        num = 1 / (1 + np.maximum(sq[:, None] + sq[None, :] - 2 * Y @ Y.T, 0))
        np.fill_diagonal(num, 0)
        Q = np.maximum(num / num.sum(), 1e-12)
        W = ((P * (12 if it < 100 else 1)) - Q) * num
        grad = 4 * (W.sum(axis=1)[:, None] * Y - W @ Y)
        gains = np.maximum(np.where(np.sign(grad) != np.sign(step), gains + 0.2, gains * 0.8), 0.01)
        step = (0.5 if it < 100 else 0.8) * step - rate * gains * grad
        Y = Y + step
        Y -= Y.mean(axis=0)
    return Y


def name_groups(rows: list[dict], labels: np.ndarray) -> list[str]:
    """The terms that most distinguish each group of the set."""
    docs = [terms(f"{r['title']}. {r['abstract'] or ''}") for r in rows]
    total = Counter(t for d in docs for t in d)
    names = []
    for g in range(int(labels.max()) + 1):
        inside = [d for d, x in zip(docs, labels) if x == g]
        got = Counter(t for d in inside for t in d)
        floor = max(2, len(inside) // 10) if len(inside) > 3 else 1
        score = {t: (c / len(inside)) * math.log((c / len(inside)) / (total[t] / len(docs))) for t, c in got.items() if c >= floor}
        picked: list[str] = []
        for t in sorted(score, key=lambda t: (-score[t], -len(t), t)):
            if not any(set(t.split()) & set(x.split()) for x in picked):
                picked.append(t)
            if len(picked) == 3:
                break
        names.append(", ".join(picked) or "mixed")
    return names


# ---------------------------------------------------------------- report

def _cell(s, limit: int = 120) -> str:
    s = " ".join(str(s if s is not None else "").split()).replace("|", "/")
    return s[:limit].rsplit(" ", 1)[0] + " …" if len(s) > limit else s


def _table(head: list, rows: list[list]) -> list[str]:
    return ["| " + " | ".join(map(_cell, head)) + " |", "|" + "---|" * len(head),
            *("| " + " | ".join(map(_cell, r)) + " |" for r in rows), ""]


class _Doc:
    def __init__(self, out: Path, name: str, title: str):
        self.out, self.name, self.lines = out, name, [f"# {title}", ""]
        (out / "figures").mkdir(parents=True, exist_ok=True)

    def figure(self, key: str, spec: dict) -> None:
        """Saves the figure (SVG) and its data (JSON), from which the HTML makes the interactive version."""
        stem = f"{self.name}-{key}"
        (self.out / "figures" / f"{stem}.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        (self.out / "figures" / f"{stem}.svg").write_text(charts.from_spec(spec), encoding="utf-8")
        self.lines += [f"![{spec['title']}](figures/{stem}.svg)", ""]

    def bars(self, key: str, title: str, groups: list[tuple[str, list[int]]]) -> None:
        if groups:
            self.figure(key, {"kind": "bars", "title": title, "rows": [[label, ids] for label, ids in groups]})

    def bubbles(self, key: str, title: str, rows: list[str], cols: list[str], cells: dict) -> None:
        if rows and cols:
            self.figure(key, {"kind": "bubbles", "title": title, "rows": rows, "cols": cols,
                              "cells": [[r, c, ids] for (r, c), ids in cells.items() if ids]})


def _by(rows: list[dict], key, top: int = TOP) -> list[tuple[str, list[int]]]:
    """[(value, ids)] of the most frequent values; `key` returns the values of a record."""
    got: dict[str, list[int]] = {}
    shown: dict[str, Counter] = {}
    for r in rows:
        values = {v.casefold(): v for v in key(r) if v}
        for k, v in values.items():
            got.setdefault(k, []).append(r["id"])
            shown.setdefault(k, Counter())[v] += 1
    best = sorted(got, key=lambda k: (-len(got[k]), k))[:top]
    return [(shown[k].most_common(1)[0][0], got[k]) for k in best]


def authorship(rows: list[dict]):
    """(record -> author keys, key -> name to show). Namesakes carry the most frequent institution."""
    names: dict[str, str] = {}
    places: dict[str, Counter] = {}
    for r in rows:
        for ident, name, place in r["people"]:
            names[ident] = name
            places.setdefault(ident, Counter())[place] += bool(place)

    def keys(r: dict) -> list[str]:
        if r["people"]:
            return [ident for ident, *_ in r["people"]]
        return [f"name:{a.strip()}" for a in str(r["authors"] or "").split(";") if a.strip()]

    for r in rows:
        for k in keys(r):
            names.setdefault(k, k.removeprefix("name:"))
    repeated = {n for n, c in Counter(names.values()).items() if c > 1}
    shown, used = {}, Counter()
    for k, name in names.items():
        if name in repeated:
            place = places.get(k, Counter()).most_common(1)
            name = f"{name} ({place[0][0]})" if place and place[0][1] else f"{name} (not identified)"
        used[name] += 1
        shown[k] = name if used[name] == 1 else f"{name} #{used[name]}"
    return keys, shown


def _ranked(rows: list[dict], key, top: int = TOP) -> list[tuple[str, list[int]]]:
    got: dict[str, list[int]] = {}
    for r in rows:
        for k in dict.fromkeys(key(r)):
            got.setdefault(k, []).append(r["id"])
    return [(k, got[k]) for k in sorted(got, key=lambda k: (-len(got[k]), k))[:top]]


def _cross(rows: list[dict], a: list[tuple[str, list[int]]], b: list[tuple[str, list[int]]]) -> dict:
    return {(x, y): sorted(set(i) & set(j)) for x, i in a for y, j in b}


def summary(out: Path, scope: str) -> list[str]:
    """The essentials of the overview to show in the terminal, read from the figure data."""
    def spec(key: str) -> dict:
        path = out / "figures" / f"landscape-{scope}-{key}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    lines = []
    if years := spec("years").get("rows"):
        lines.append("  By year: " + ", ".join(f"{y}: {len(ids)}" for y, ids in years[-5:]))
    if themes := spec("map"):
        sizes = Counter(g for *_, g in themes["points"])
        lines += ["  Topics (from the abstract):", *(f"    {name}  [{sizes[g]}]" for g, name in enumerate(themes["groups"]))]
    for key, label in (("keywords", "Keywords"), ("venues", "Venues")):
        if rows := spec(key).get("rows"):
            lines.append(f"  {label}: " + "; ".join(f"{name} ({len(ids)})" for name, ids in rows[:6]))
    return lines


def family(authors: str | None) -> str:
    """Surname of the first author: "Xiao G." (Scopus) and "Guangxuan Xiao" (arXiv) give "Xiao"."""
    words = str(authors or "").split(";")[0].split()
    if not words:
        return "?"
    if len(words) > 1 and re.fullmatch(r"(?:-?[^\W\d_]{1,2}\.)+", words[-1]):
        return " ".join(words[:-1])
    return words[-1]


def _citations(con, study: str, p: Protocol, d: "_Doc", rows: list[dict], groups, labels: list[str], say) -> None:
    """The citation network of the whole set: graph, citations between topics, most cited and what stayed out."""
    L = d.lines
    problems = refs.collect(con, rows, say)
    g = refs.network(con, study, rows)
    n = len(rows)
    L += ["## Citation network", ""]
    if not g["edges"]:
        L += ["No citation link between these records was found (reference lists obtained for "
              f"{len(g['listed'])} of {n}).", *(["", "Some databases failed; run `litsynth study explore` again."]
                                                if problems else []), ""]
        return
    theme = {} if groups is None else {r["id"]: int(x) for r, x in zip(rows, groups)}
    cited, citing = Counter(b for _, b in g["edges"]), Counter(a for a, _ in g["edges"])
    linked = set(cited) | set(citing)
    outcomes = [o for o, _ in Counter(r["fate"] for r in rows).most_common()]
    by = {r["id"]: r for r in rows}
    sources = ", ".join(refs.NAMES.get(s, s.capitalize()) for s in g["sources"])
    L += [f"{len(g['edges'])} citation links between {len(linked)} of the {n} records (data from {sources}). Reference lists "
          f"were obtained for {len(g['listed'])} records; recent preprints are often missing them, so an absent link proves "
          "nothing. Counts are internal to this set and are not a measure of quality.", "",
          *([f"> **Incomplete:** {'; '.join(_cell(x, 200) for x in problems)}. Run `litsynth study explore` again.", ""]
            if problems else [])]
    nodes = [{"id": r["id"], "key": f"{family(r['authors'])} {r['year'] or ''}".strip(), "title": r["title"], "year": r["year"], "doi": r["doi"], "cited": cited[r["id"]],
              "cites": citing[r["id"]], "listed": r["id"] in g["listed"], "theme": theme.get(r["id"]),
              "outcome": outcomes.index(r["fate"])} for r in rows if r["id"] in linked]
    d.figure("citations", {"kind": "graph", "title": "Citation network", "nodes": nodes, "edges": [list(e) for e in g["edges"]],
                           "themes": labels, "outcomes": outcomes, "least": charts.threshold(nodes)})
    L += ["The most cited records are at the center. Use the control above the graph to show records with fewer citations, and "
          "colour them by theme or by what the selection did with them.", ""]
    if theme:
        between = Counter((theme[a], theme[b]) for a, b in g["edges"])
        ids = {i: label for i, label in enumerate(labels)}
        d.bubbles("citations-between-themes", "Citing theme (rows) and cited theme (columns)", labels,
                  [f"T{i + 1}" for i in ids],
                  {(ids[a], f"T{b + 1}"): sorted({x for x, y in g["edges"] if theme[x] == a and theme[y] == b})
                   for a, b in between})
        L += ["Each bubble counts the records of the row theme that cite at least one record of the column theme.", ""]
    top = sorted((i for i in cited), key=lambda i: (-cited[i], i))
    left = [i for i in top if by[i]["fate"] not in ("included", "outside years")][:20]  # what can still be changed

    def table(chosen: list[int]) -> list[str]:
        return _table(["Cited by", "Year", "Title", "Theme", "Outcome"],
                      [[cited[i], by[i]["year"] or "—", by[i]["title"], f"T{theme[i] + 1}" if i in theme else "—", by[i]["fate"]]
                       for i in chosen])

    L += ["### Most cited within this set", "", *table(top[:20])]
    if left and any(r["fate"] == "included" for r in rows):
        L += ["### Cited within this set, in the year range, but not included", "",
              "Worth a look before closing the selection.", "", *table(left)]
    works = [(w, c) for w, c in g["outside"] if w["year"] and not _NOT_A_TITLE.search(w["title"])]
    inside = [(w, c) for w, c in works if screen.in_years(p, w["year"])]
    older = [(w, c) for w, c in works if not screen.in_years(p, w["year"])]
    for title, why, found in (
            ("### Not retrieved by this search, in the year range, cited by several records",
             "Candidates for known papers, snowballing seeds or a missing search term.", inside),
            ("### Outside the year range, cited by several records",
             "Earlier work this literature builds on; excluded by the year range.", older)):
        if found:
            L += [title, "", why, "", *_table(["Cited by", "Year", "Title"],
                                              [[c, w["year"] or "—", w["title"]] for w, c in found[:20]])]


def build(con, root: Path, study: str, p: Protocol, scope: str, say=print) -> Path | None:
    rows = collect(con, root, study, p, scope)
    if not rows:
        return None
    say(f"  panorama ({SCOPES[scope]}): {len(rows)} registros...")
    out = folder(root, study)
    for old in (out / "figures").glob(f"landscape-{scope}-*"):  # a figure that stopped existing does not stay valid
        old.unlink()
    d = _Doc(out, f"landscape-{scope}", f"Landscape of the {SCOPES[scope]}: {p.question}")
    L = d.lines
    n = len(rows)
    having = {name: sum(bool(r[field]) or (field == "citations" and r[field] == 0) for r in rows) for field, name in
              (("abstract", "abstract"), ("keywords", "author keywords"), ("countries", "affiliation country"),
               ("citations", "citation count"))}
    screened = any(r["fate"] not in ("not screened", "outside years") for r in rows)
    L += ["> Descriptive overview of everything this part of the search returned, computed by code from the metadata. It "
          "describes the records retrieved by these queries, not the whole field.", "",
          *_table(["Records", *[f"With {k}" for k in having]], [[n, *[f"{v} ({v / n:.0%})" for v in having.values()]]]),
          "Keywords, affiliations and most citation counts come from Scopus: records from other sources are missing from "
          "those figures.", ""]
    years = sorted(_by([r for r in rows if r["year"]], lambda r: [str(r["year"])], 100))
    fate = _by(rows, lambda r: [r["fate"]], 10)

    L += ["## Publication years", ""]
    d.bars("years", "Records per year", years)
    if screened:
        L += ["## Selection so far", ""]
        d.bars("selection", "Records by outcome", fate)
        d.bubbles("selection-by-year", "Outcome by year", [f for f, _ in fate], [y for y, _ in years[-6:]],
                  _cross(rows, fate, years[-6:]))

    vectors = None
    try:
        vectors = _cached(con, [f"{r['title']}. {(r['abstract'] or '')[:6000]}" for r in rows], say, "resumos")
    except (RuntimeError, httpx.HTTPError) as e:  # without the embedding model the rest of the overview remains valid
        obs.error("study.landscape.embeddings", e, study=study)
        say(f"  no topic map: {str(e)[:200]}")
    groups: np.ndarray | None = None
    L += ["## Themes", ""]
    if vectors is None or n < 8:
        L += ["Theme map not available (too few records, or the embedding model could not be used).", ""]
    else:
        say("  grouping by topic and drawing the map...")
        groups = clusters(vectors, max(3, min(GROUPS, round(math.sqrt(n / 20)))))
        names = name_groups(rows, groups)
        xy = layout(vectors)
        labels = [f"T{i + 1}: {name}" for i, name in enumerate(names)]
        L += ["Records grouped by the similarity of their titles and abstracts (k-means on local embeddings); each theme is "
              "named by the terms that distinguish it. Points close together are similar; long distances and sizes of the gaps "
              "carry no meaning. Groups are a reading aid, not a validated classification.", ""]
        d.figure("map", {"kind": "map", "title": "Theme map", "groups": labels,
                         "points": [[r["id"], round(float(x), 3), round(float(y), 3), int(g)]
                                    for r, (x, y), g in zip(rows, xy, groups)]})
        members = [(label, [r["id"] for r, g in zip(rows, groups) if g == i]) for i, label in enumerate(labels)]
        recent = max((r["year"] or 0 for r in rows), default=0)
        table = []
        for i, (label, ids) in enumerate(members):
            mine = [r for r, g in zip(rows, groups) if g == i]
            row = [label, len(ids), f"{sum((r['year'] or 0) >= recent - 1 for r in mine) / len(mine):.0%}"]
            if screened:
                row.append(sum(r["fate"] == "included" for r in mine))
            cited = [r["citations"] for r in mine if r["citations"] is not None]
            table.append([*row, f"{sum(cited) / len(cited):.1f}" if cited else "—"])
        L += _table(["Theme", "Records", f"Share from {recent - 1}–{recent}", *(["Included"] if screened else []),
                     "Mean citations"], table)
        d.bubbles("themes-by-year", "Themes by year", labels, [y for y, _ in years[-6:]], _cross(rows, members, years[-6:]))
        if screened:
            d.bubbles("themes-by-selection", "Themes by outcome", labels, [f for f, _ in fate], _cross(rows, members, fate))

    L += ["## Keywords and terms", ""]
    keywords = _by(rows, lambda r: r["keywords"], 20)
    d.bars("keywords", "Most frequent author keywords", keywords)
    if keywords:
        d.bubbles("keywords-by-year", "Author keywords by year", [k for k, _ in keywords[:12]], [y for y, _ in years[-6:]],
                  _cross(rows, keywords[:12], years[-6:]))
    pairs = _by(rows, lambda r: [t for t in terms(f"{r['title']}. {r['abstract'] or ''}") if " " in t], 20)
    span = [y for y, _ in years[-4:]]
    per_year = {y: len(ids) for y, ids in years}
    year_of = {r["id"]: str(r["year"]) for r in rows}
    L += ["Most frequent two-word terms in titles and abstracts, with the share of each year's records that use them:", "",
          *_table(["Term", "Records", *[f"{y} (n={per_year[y]})" for y in span]],
                  [[t, len(ids), *[f"{sum(year_of[i] == y for i in ids) / per_year[y]:.0%}" for y in span]] for t, ids in pairs])]

    L += ["## Where it is published", ""]
    d.bars("venues", "Most frequent venues", _by(rows, lambda r: [r["venue"]]))
    d.bars("types", "Document types (Scopus)", _by(rows, lambda r: [r["type"]]))

    L += ["## Who publishes", "", "Authors of Scopus records are told apart by their Scopus author identifier (namesakes appear "
          "with the affiliation); in other records they are matched by name as written, which merges namesakes.", ""]
    people, shown = authorship(rows)
    d.bars("authors", "Authors with most records", [(shown[k], ids) for k, ids in _ranked(rows, people)])
    d.bars("institutions", "Institutions with most records (Scopus)", _by(rows, lambda r: r["institutions"]))
    d.bars("countries", "Countries (Scopus affiliations)", _by(rows, lambda r: r["countries"]))
    together = Counter(pair for r in rows if len(people(r)) <= 30 for pair in combinations(sorted(set(people(r))), 2))
    frequent = [(shown[a], shown[b], c) for (a, b), c in together.most_common(TOP) if c > 1]
    if frequent:
        L += ["Pairs of authors who sign most records together:", "", *_table(["Authors", "Records"], [[f"{a} + {b}", c]
                                                                                          for a, b, c in frequent])]

    cited = sorted((r for r in rows if r["citations"]), key=lambda r: (-r["citations"], r["id"]))[:25]
    L += ["## Most cited records", "", "Citation counts as returned by the databases when the records were retrieved; recent "
          "work has had little time to be cited.", ""]
    link = lambda r: (f"[{_cell(r['title'])}](https://doi.org/{r['doi']})" if r.get("doi") and not re.search(r"[()\s]", r["doi"])  # noqa: E731
                      else _cell(r["title"]).replace("[", "(").replace("]", ")"))
    L += (["| Citations | Year | Title | Outcome |", "|---|---|---|---|",
           *(f"| {r['citations']} | {r['year'] or '—'} | {link(r)} | {r['fate']} |" for r in cited), ""]
          if cited else ["No citation counts available.", ""])

    _citations(con, study, p, d, rows, groups, labels if groups is not None else [], say)

    with (out / f"landscape-{scope}.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "title", "year", "venue", "doi", "authors", "keywords", "countries", "institutions", "type",
                    "citations", "outcome", "theme"])
        w.writerows([r["id"], r["title"], r["year"], r["venue"], r["doi"], r["authors"], ";".join(r["keywords"]),
                     ";".join(r["countries"]), ";".join(r["institutions"]), r["type"], r["citations"], r["fate"],
                     "" if groups is None else int(groups[i]) + 1] for i, r in enumerate(rows))
    L += [f"All records with these fields: [landscape-{scope}.csv](landscape-{scope}.csv).", ""]
    path = out / f"landscape-{scope}.md"
    path.write_text("\n".join(L), encoding="utf-8")
    report_html.write(path)
    return path
