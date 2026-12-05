"""Selection flow numbers, all computed by the code from the database (outputs/<study>/flow.md)."""
from collections import Counter
from pathlib import Path

from .. import report_html
from .protocol import NO_HUMAN, Protocol, amendments, folder
from .screen import included, SINGLE, decisions, eligible, in_years, kappa, sample_result
from .search import known_found, records, runs
from .snowball import ACCEPTED, NO_ACCESS, UNAVAILABLE, served, table


def _db_duplicates(con, done: list) -> int:
    ids = [r["id"] for r in done]
    if not ids:
        return 0
    marks = ",".join("?" * len(ids))
    unique = con.execute(f"SELECT count(DISTINCT candidate_id) FROM hits WHERE run_id IN ({marks})", ids).fetchone()[0]
    return sum(r["retrieved"] for r in done) - unique


def numbers(con, study: str, p: Protocol) -> dict:
    done = runs(con, study, p)
    rows = records(con, study, p)
    in_range = [r for r in rows if in_years(p, r["year"])]
    from_db = sum(r["batch"] == 0 for r in rows) if done else 0
    out = {"queries": len(p.queries), "queries_complete": len(done),
           "identified": dict(sum((Counter({r["source"]: r["retrieved"]}) for r in done), Counter())),
           "unique": len(rows), "duplicates": _db_duplicates(con, done), "from_databases": from_db,
           "outside_years": len(rows) - len(in_range),
           "without_abstract": sum(not (r["abstract"] or "").strip() for r in in_range), "phases": {}}
    crit = p.criteria_hash()
    for phase in ("title", "fulltext"):
        ids = [r["id"] for r in eligible(con, study, phase, p)]
        d = decisions(con, study, phase, crit)
        final = {c: d[c]["final"] for c in ids if "final" in d.get(c, {})}
        pairs = [(d[c]["A"]["decision"], d[c]["B"]["decision"]) for c in ids if {"A", "B"} <= d.get(c, {}).keys()]
        out["phases"][phase] = {
            "eligible": len(ids), "decided": len(final),
            "included": sum(v["decision"] == "include" for v in final.values()),
            "excluded": sum(v["decision"] == "exclude" for v in final.values()),
            "excluded_by_criterion": dict(sorted(Counter(v["criterion"] or "not stated" for v in final.values()
                                                         if v["decision"] == "exclude").items())),
            "disagreements": sum(v["model"] not in ("acordo", SINGLE) for v in final.values()),
            "single": sum(v["model"] == SINGLE for v in final.values()),
            "kappa": kappa(pairs), "unverified_quotes": sum(x.get("quote_ok") == 0 for c in ids for x in d.get(c, {}).values()),
            "models": sorted({x["model"] for c in ids for r, x in d.get(c, {}).items() if r != "final"}),
            "sample": sample_result(con, study, phase, p)}
    t = out["phases"]
    from .select import deferred
    skip = deferred(con, study, p)
    full = decisions(con, study, "fulltext", crit)
    unread = {c for c in skip if "final" not in full.get(c, {})}
    after = sum(full[c]["final"]["decision"] == "include" for c in skip - unread)
    t["fulltext"]["not_prioritised"] = len(unread)
    t["fulltext"]["not_prioritised_after_reading"] = after
    t["fulltext"]["included"] -= after
    t["fulltext"]["sought"] = t["title"]["included"] - len(unread)
    t["fulltext"]["not_retrieved"] = t["fulltext"]["sought"] - t["fulltext"]["eligible"]
    from .mapping import abstract_only
    out["abstract_only"] = abstract_only(con, study, p)  # a mapping by abstract: no full text was sought
    if out["abstract_only"]:
        t["title"]["not_prioritised"] = len(skip)
        t["fulltext"].update(not_prioritised=0, sought=0, not_retrieved=0)
    return out


def _abstract_rows(con, study: str, p: Protocol, t: dict, link) -> list[str]:
    return [*([f"| Not prioritised (see [selection.md](selection.md)) | {link(t['not_prioritised'], 'not-prioritised')} |"]
              if p.selection_limit else []),
            "| Full texts | not sought: the mapping reads title and abstract |",
            f"| **Included by title and abstract** | {link(len(included(con, study, p)[0]), 'included')} |"]


def write_flow(con, root: Path, study: str, p: Protocol) -> Path:
    from . import evidence, prisma
    from .select import limitation, write_list
    if p.selection_limit:
        write_list(con, root, study, p)
    n = numbers(con, study, p)
    t, f = n["phases"]["title"], n["phases"]["fulltext"]
    link = evidence.link
    L = [f"# Study selection: {study}", "", *([f"> **PILOT RUN:** only the first {p.pilot} results of each query were retrieved. Not a valid review.", ""] if p.pilot else []), "| Step | Records |", "|---|---|",
         *(f"| Retrieved from {s} (all queries) | {link(v, 'found-' + evidence.slug(s))} |" for s, v in sorted(n["identified"].items())),
         f"| Duplicates removed | {n['duplicates']} |", f"| Unique records | {link(n['unique'], 'records')} |",
         f"| Outside the year range | {link(n['outside_years'], 'outside-years')} |",
         f"| Screened by title and abstract | {t['decided']} of {t['eligible']} |",
         f"| Without abstract | {link(n['without_abstract'], 'no-abstract')} |",
         f"| Excluded by title and abstract | {link(t['excluded'], 'excluded-title')} |",
         *([f"| Not prioritised, not read (see [selection.md](selection.md)) | {link(f['not_prioritised'], 'not-prioritised')} |"]
           if p.selection_limit and not n["abstract_only"] else []),
         *(_abstract_rows(con, study, p, t, link) if n["abstract_only"] else [
         f"| Full texts sought | {link(f['sought'], 'included-title')} |",
         f"| Full texts not retrieved | {link(f['not_retrieved'], 'not-retrieved')} |",
         f"| Full texts assessed | {f['decided']} of {f['eligible']} |",
         f"| Excluded after full text | {link(f['excluded'], 'excluded-fulltext')} |",
         *([f"| Passed full text, not prioritised | {link(f['not_prioritised_after_reading'], 'not-prioritised')} |"]
           if p.selection_limit else []),
         f"| **Included** | {link(f['included'], 'included')} |"]), "",
         "Each linked number opens the records behind it. Reporting checklists: [prisma.md](prisma.md).", ""]
    if n["queries_complete"] < n["queries"]:
        L += [f"> **Incomplete search:** {n['queries'] - n['queries_complete']} of {n['queries']} queries have not been fully retrieved.", ""]
    for title, ph in (("Title and abstract", t), ("Full text", f)):
        if not ph["decided"]:
            continue
        L += [f"## {title}", f"- Screening models: {', '.join(ph['models'])}; disagreements resolved by a third model: {ph['disagreements']}.",
              *([f"- Decided by a single model, without a second assessor: {ph['single']}."] if ph["single"] else []),
              f"- Agreement between the two models (Cohen's kappa): "
              f"{'not defined' if ph['kappa'] is None else format(ph['kappa'], '.2f')}.",
              "- Exclusions by criterion: " + (", ".join(
              f"{k}: " + link(v, f"excluded-{'title' if ph is t else 'fulltext'}-{evidence.slug(k)}")
              for k, v in ph["excluded_by_criterion"].items()) or "none") + "."]
        if ph["unverified_quotes"]:
            L.append(f"- Votes whose supporting quotation was not found verbatim in the paper: {ph['unverified_quotes']}.")
        s = ph["sample"]
        if p.human_check:
            L.append("- Human verification sample: not completed." if not s else
                 f"- Human verification sample: {s['errors']} disagreements in {s['n']} records ({s['error']:.1%}; limit {p.max_error:.0%}, "
                 f"{'passed' if s['passed'] else 'FAILED'}); wrongly excluded: {len(s['false_exclusions'])}.")
        L.append("")
    found = known_found(con, study, p)
    if found:
        L += ["## Known papers found by the search", *(f"- {'found' if ok else '**NOT FOUND**'}: {k}" for k, ok in found), ""]
    L += ["## Limitations", "- Screening was performed by language models with human verification of a random sample only; this is not "
          "equivalent to independent screening by two human reviewers." if p.human_check else f"- {NO_HUMAN}",
          *limitation(con, study, p), *amendments(con, study), ""]
    if "snowballing" in p.methods:
        rows = table(con, study, p)
        expansions = served(con, study)
        used_scopus = any("scopus" in r["sources"] or r["scopus"] for r in expansions)
        source = ("Primary source: Scopus. Semantic Scholar and OpenAlex were queried only when the paper or its list was not available "
                  "in Scopus, access was denied, or a failure was accepted; references listed by Scopus with a title only were completed "
                  "through OpenAlex when possible." if used_scopus else "Sources: Semantic Scholar and OpenAlex.")
        L += ["## Snowballing", "", f"{source} Iteration 0 holds the database results and the start set.", "",
              "| Iteration | Papers expanded | References returned | Citations returned | New records | Included | Lists unavailable |",
              "|---|---|---|---|---|---|---|",
              *("| " + " | ".join(str(r[k]) for k in ("iteration", "expanded", "backward", "forward", "new", "included", "unanswered"))
                + " |" for r in rows), "",
              "Snowballing can miss communities that neither cite the start set nor are cited by it.", ""]
        if expansions:
            why = {UNAVAILABLE: "paper or list not available", NO_ACCESS: "access denied", ACCEPTED: "failure accepted"}
            titles = dict(con.execute("SELECT id, title FROM candidates").fetchall())
            names = {"scopus": "Scopus", "semanticscholar": "Semantic Scholar", "openalex": "OpenAlex"}
            L += ["### Source of each expansion", "", "| Iteration | Paper | Direction | Lists (records) | Scopus not used because |",
                  "|---|---|---|---|---|",
                  *(f"| {r['iteration']} | {' '.join((titles.get(r['parent']) or '').split())[:80].replace('|', '/')} | {r['direction']} | "
                    + ("; ".join(f"{names.get(s, s)} ({n})" for s, n in r["sources"].items()) or "none")
                    + f" | {why.get(r['scopus'], r['scopus'] or '—')} |" for r in expansions), ""]
    path = folder(root, study) / "flow.md"
    path.write_text("\n".join(L))
    report_html.write(path)
    evidence.build(con, root, study, p)
    prisma.build(con, root, study, p, n)
    return path
