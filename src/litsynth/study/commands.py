"""`litsynth study ...` and `/study ...` in the chat: same actions."""
import argparse
from pathlib import Path

from .. import backends, obs, record, report_html
from . import (answers, bench, citations, edit, estimate, flow, landscape, manual, mapping, overview, package, preprints, protocol, ranked, replay, screen, search, slr,
               snowball, stability)

ACTIONS = ("new", "show", "approve", "count", "search", "import", "abstracts", "screen", "select", "set", "quota", "sample", "check", "fetch", "snowball", "facets",
           "classify", "mapcheck", "map", "quality", "extract", "review", "flow", "explore", "resolve", "revert", "html", "graph", "package", "replay", "stability", "bench", "next", "find", "sources", "themes")
KINDS = ("classification", "quality", "extraction")
PHASES = screen.PHASES + KINDS

HELP = """Normal use: litsynth auto (or /auto in the chat). Step by step:
study new --methods review,mapping,snowballing "question"   the Advisor proposes outputs/<study>/protocol.json
study approve [--reason "..."]     freezes the protocol (changes require a reason)
study show                         approved protocol and history
study set [FIELD [VALUE]]          shows or changes any field of protocol.json and facets.json, writing the new version:
                                   set years 2024-2026 | set methods review,mapping | set checkpoint 100 | set inclusion.2 TEXT |
                                   set exclusion.+ TEXT | set exclusion.3 - | set facets.1.categories.+ NAME (items from 1)
study quota [N ...]                estimates the Claude quota still needed, for N studies (default: 30, 100, 200 and all)
study count                        total results of each query (pilot, nothing is downloaded into the database)
study search                       downloads all results of the approved queries
study import ieee|acm|google_scholar FILES --total N
                                   imports your BibTeX/RIS/CSV exports from these sources (files or a
                                   folder); N = results the website showed (--force: imports even if the numbers differ)
study abstracts                    fills in missing abstracts (Scopus, Semantic Scholar, OpenAlex)
study screen title|fulltext        two models + tie-break (--force ignores the pending sample)
study select                       keep only the most important articles (the next /auto opens the choice)
study sample PHASE                 draws the sample for you to check (CSV)
study check PHASE [csv]            checks the filled-in sample
                                   PHASE: title, fulltext, classification, quality, extraction
study revert                       undoes the unapproved edits of the protocol (back to the last approved version)
study fetch [--force]              downloads the PDFs of those included by title/abstract (--force repeats the ones that failed)
study flow                         numbers of the selection flow
study resolve [--force] [--merge]  replaces venue, year and DOI of arXiv preprints with those of the published version (OpenAlex; no models)
study explore                      overview of everything the databases and snowballing returned (no language models)
study html                         redoes the HTML of the reports from the .md files (no models; /open does it by itself)
study graph                        citation graph of the included ones: citations.html, .graphml and .csv
study package [--pdfs]             archivable zip: database, database responses, model calls, outputs, manifest and SHA-256
study replay [package.zip]         redoes the study only from what is recorded (no databases or models) and compares: replay.html
study stability PHASE [--runs 2] [--sample 20]
                                   repeats a sample with the models (it has a cost) and measures how much changes: stability.html
                                   PHASE: title, fulltext, classification, quality, extraction
study bench MODEL [--sample 200]   tries another model on the title screening already done and measures what it would lose;
                                   changes nothing in the study (it spends that model's quota): bench-MODEL.md
study next                         says what the next step is
study find TITLE|DOI|ARXIV         is it in the collection? where it came from and what became of it (no models)
study sources                      how many records each source returned and how many came from more than one
study themes                       the topics of the overview (names and sizes)
Snowballing:
study snowball [--from-title]      one iteration (references and citations of the included ones); then screen and repeat
                                   (--force: goes on even if a source fails, recording the gap)
Mapping:
study facets                       keywording and facet proposal (outputs/<study>/facets.json)
study facets approve [--reason]    freezes the facets
study classify                     classifies each article of the mapping, with a quote
study mapcheck [N]                 compares the classification by abstract with the one by full text (N articles; default: all
                                   already classified by the text); spends Candidate quota
                                   scope and reading: study set scope all|selected; study set reading abstract|fulltext
study map                          mapping.html (and .md), SVG charts, mapping.csv
                                   (same data = same answers; --force asks for new answers)
Systematic review (requires the full-text screening):
study quality                      quality assessment (two models; disagreements stay in the report)
study extract                      extraction form, checked by the Reviewer
study review                       review: long synthesis in review.html (and .md)
Common option: --study NAME (default: main)."""


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # in the chat, a wrong argument cannot end the program
        raise SystemExit(f"litsynth study: {message}\n{HELP}")


def parser() -> argparse.ArgumentParser:
    ap = _Parser(prog="litsynth study", description=HELP, formatter_class=argparse.RawDescriptionHelpFormatter, add_help=False)
    ap.add_argument("action", nargs="?", choices=ACTIONS, type=lambda x: "review" if x == "slr" else x)  # nome antigo
    ap.add_argument("args", nargs="*")
    ap.add_argument("--study", default="main")
    ap.add_argument("--methods")
    ap.add_argument("--reason", default="")
    ap.add_argument("--total", type=int, default=0)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--merge", action="store_true")
    ap.add_argument("--from-title", action="store_true")
    ap.add_argument("--pdfs", action="store_true")
    ap.add_argument("--workers", type=int, default=screen.WORKERS)
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--sample", type=int, default=None)  # stability: 20; bench: 200
    return ap


def _phase(a, allowed=screen.PHASES) -> str:
    if not a.args or a.args[0] not in allowed:
        raise SystemExit(f"litsynth: give the phase: {', '.join(allowed)}")
    return a.args[0]


def next_step(con, root: Path, study: str) -> str:
    """The next subcommand, looking at what is already in the database."""
    from .guide import command_for, state
    return command_for(*state(con, root, study))


SKIP_AFTER = 5  # consecutive failures, without any PDF, of the same publisher (DOI prefix) until it is set aside in this round


def fetch_included(con, root: Path, cfg: dict, study: str, p, say=print, retry: bool = False) -> dict:
    """Downloads the missing PDFs. What already failed is not tried again (each failure costs minutes): only with `retry`."""
    from ..inbox import import_inbox
    from ..tools import pace, proxy
    from ..tools.fetch import NOT_ASKED, fetch, publisher_of
    from ..tools.fetch.browser import BrowserAgent
    say(f"  inbox: {import_inbox(con, root, say)}")
    d = screen.decisions(con, study, "title", p.criteria_hash())
    from .select import deferred
    skip = deferred(con, study, p)
    wanted = [r for r in screen.eligible(con, study, "title", p)
              if d.get(r["id"], {}).get("final", {}).get("decision") == "include" and r["id"] not in skip]
    have = {r[0] for r in con.execute("SELECT candidate_id FROM pdfs WHERE status='ok'")}
    before = len([r for r in wanted if r["id"] in have])
    # publisher websites that may be opened: those the person asked to download PDFs from, with an institutional proxy
    publishers = tuple(x for x in ("ieee", "acm") if f"{x}-pdf" in p.publisher_auto) if proxy.configured() else ()
    skipped = {r[0] for r in con.execute("SELECT candidate_id FROM pdfs WHERE status!='ok' AND error LIKE ?", (NOT_ASKED + "%",))}
    # what was left out only because its publisher was not a source is tried again once it becomes one
    again = {r["id"] for r in wanted if r["id"] in skipped and publisher_of({"doi": r["doi"]}) in publishers}
    # what was left out because a service was paused is tried again once the pause is over
    for r in con.execute("SELECT candidate_id,error FROM pdfs WHERE status!='ok' AND error LIKE ?", (f"%{pace.PAUSED} [%",)):
        if not pace.paused(r["error"].split(f"{pace.PAUSED} [", 1)[1].split("]", 1)[0]):
            again.add(r["candidate_id"])
    tried = {r[0] for r in con.execute("SELECT candidate_id FROM pdfs")} - again
    todo = [r for r in wanted if r["id"] not in have and (retry or r["id"] not in tried)]
    agent = BrowserAgent(cfg["browser"]["max_steps"], cfg["browser"]["min_interval_s"]) if todo else None
    got, streak, closed = 0, {}, set()
    for r in todo:
        house = (r["doi"] or "").split("/")[0]  # publisher, by the DOI prefix
        if house in closed:
            res = {"status": "pending", "source": "none", "error": f"skipped: {SKIP_AFTER} consecutive failures of publisher {house} in this round"}
        else:
            res = fetch({"arxiv_id": r["arxiv_id"], "doi": r["doi"], "title": r["title"]}, root / "pdfs", agent, publishers)
            if house and not (res.get("error") or "").startswith((NOT_ASKED, pace.PAUSED)):
                streak[house] = 0 if res["status"] == "ok" else streak.get(house, 0) + 1
                if streak[house] >= SKIP_AFTER and house not in closed:
                    closed.add(house)
                    say(f"  publisher {house}: {SKIP_AFTER} consecutive failures; leaving its others for later (study fetch --force)")
        con.execute("INSERT OR REPLACE INTO pdfs(candidate_id,path,source,sha256,status,error) VALUES(?,?,?,?,?,?)",
                    (r["id"], res.get("path"), res.get("source"), res.get("sha256"), res["status"], res.get("error")))
        con.commit()
        got += res["status"] == "ok"
        say(f"  #{r['id']} {res['status']} {res.get('source', '')}")
    have = {r[0] for r in con.execute("SELECT candidate_id FROM pdfs WHERE status='ok'")}
    missing = [r for r in wanted if r["id"] not in have]
    out = {"included_by_title": len(wanted), "already_had_pdf": before, "downloaded_now": got, "missing": len(missing)}
    if missing:
        out["list"] = str(missing_list(con, root, study, missing))
        closed_sites = [h for r in missing if (h := publisher_of({"doi": r["doi"]})) and h not in publishers]
        if closed_sites:
            out["publisher_missing"] = {h: closed_sites.count(h) for h in sorted(set(closed_sites))}
    return out


def missing_list(con, root: Path, study: str, missing: list) -> Path:
    """CSV of the ones that did not come, to download by hand: save the PDF in inbox/ with the name <id>.pdf and call /auto."""
    import csv
    path = protocol.folder(root, study) / "missing_pdfs.csv"
    errors = {r[0]: r[1] for r in con.execute("SELECT candidate_id,error FROM pdfs")}
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "file in inbox/", "title", "doi", "link", "error"])
        for r in missing:
            doi = r["doi"] or ""
            w.writerow([r["id"], f"{r['id']}.pdf", r["title"], doi, f"https://doi.org/{doi}" if doi else "", (errors.get(r["id"]) or "")[:200]])
    return path


def import_export(con, study: str, p, args: list[str], total: int, force: bool, cache_dir: Path) -> str:
    """`study import`: the same as the guided step of /auto, for one pending query of the database."""
    if len(args) < 2 or args[0] not in manual.SOURCES:
        raise SystemExit("litsynth: use study import ieee|acm|google_scholar FILES... --total N")
    source, queries = args[0], [q for q in p.queries if q.source == args[0]]
    if not queries:
        raise SystemExit(f"litsynth: the approved protocol has no {source} query; add it to the plan first "
                         f"(write in /auto: also search {manual.NAMES[source]}).")
    done = {r["query"] for r in search.runs(con, study, p) if r["source"] == source}
    q = next((q for q in queries if q.query not in done), queries[-1])
    items, files, problems = manual.read([Path(x).expanduser() for x in args[1:]], source)
    if problems or not items:
        raise SystemExit("litsynth: nothing imported; fix these files:\n  - " + "\n  - ".join(problems or ["no file to read"]))
    if total <= 0 or (total != len(items) and not force and not p.pilot):
        raise SystemExit(f"litsynth: nothing imported: {len(items)} records read from {len(files)} files; give --total with the number "
                         "the website showed. If it differs, export what is missing, or repeat with --force (the report declares it).")
    new = search.import_manual(con, cache_dir, study, p, q, items, files, total)
    kept = len(manual.articles(items))
    volumes = f" ({len(items) - kept} proceedings volumes left out)" if kept < len(items) else ""
    return f"{manual.NAMES[source]}: {kept} records imported{volumes}, {new} new. Query: {q.query}"


def run(con, root: Path, cfg: dict, argv: list[str], request: str = "", say=print) -> None:
    try:
        _run(con, root, cfg, argv, request, say)
    except backends.QuotaExhausted as e:
        obs.error("study.quota", e, argv=argv)
        raise SystemExit(f"litsynth: {e}") from e


def _run(con, root: Path, cfg: dict, argv: list[str], request: str, say) -> None:
    a = parser().parse_args(argv)
    if not a.action:
        say(HELP)
        return
    if a.action == "new":
        if not a.methods:
            raise SystemExit("litsynth: choose the methods: --methods review,mapping,snowballing")
        methods = protocol.parse_methods(a.methods)
        asked = "\n".join(x for x in (" ".join(a.args), request) if x.strip())
        if not asked:
            raise SystemExit('litsynth: describe the question: study new --methods ... "question"')
        say("The Advisor is building the protocol...")
        path = protocol.propose(root, a.study, methods, asked, cfg["models"]["advisor"])
        p = protocol.stored(path.read_text())
        say(path.read_text())
        say(f"\nDraft in {path}. Edit the file if you want and run study approve.")
        if p.problems():
            say("Pending before approving:\n  - " + "\n  - ".join(p.problems()))
        return
    if a.action == "approve":
        draft = protocol.folder(root, a.study) / "protocol.json"
        if draft.exists() and '"scopus"' in draft.read_text() and "scopus" not in protocol.available():
            raise SystemExit(f"litsynth: {protocol.NO_SCOPUS}.")
        version, changed = protocol.approve(con, root, a.study, a.reason)
        say(f"Protocol v{version} approved" + (f" (changed: {', '.join(changed)})" if changed else "") + ".")
        return
    if a.action == "set":
        if len(a.args) < 2:
            say(edit.show(con, root, a.study, a.args[0] if a.args else None))
            return
        say(edit.apply(con, root, a.study, a.args[0], " ".join(a.args[1:]), a.reason))
        say(f"Next: {next_step(con, root, a.study)}")
        return
    if a.action == "select":
        from .guide import ask_selection
        protocol.require(con, a.study)
        ask_selection(con, a.study)
        say("Call /auto (or litsynth auto) to choose the most important articles.")
        return
    if a.action == "show":
        say(protocol.render(con, a.study))
        return
    if a.action in ("find", "sources", "themes"):
        from . import lookup
        if a.action == "find":
            say("\n".join(lookup.find(con, a.study, " ".join(a.args))))
        elif a.action == "sources":
            say("\n".join(lookup.sources(con, a.study, protocol.require(con, a.study))))
        else:
            say("\n".join(lookup.themes(root, a.study)))
        return
    cache = root / "cache"
    if a.action == "count":  # pilot: also valid before approving, reading the draft
        draft = protocol.folder(root, a.study) / "protocol.json"
        p = protocol.stored(draft.read_text()) if draft.exists() else protocol.require(con, a.study)
        for q in p.queries:
            if manual.by_hand(q.source, p.publisher_auto):
                say(f"   manual  {q.source}: {manual.search_url(q.source, q.query, p.year_from, p.year_to)}")
                continue
            try:
                total = search.count(q, ranked.top_of(q.source, p) or p.max_per_query,
                                     **({"auto": p.publisher_auto} if q.source in ("ieee", "acm") else {}))
                say(f"  {total:>7}{'  ACIMA DO LIMITE' if total > p.max_per_query else ''}  {q.source}: {q.query}")
            except Exception as e:  # noqa: BLE001
                obs.error("study.count", e, source=q.source, query=q.query)
                say(f"     ERROR {q.source}: {type(e).__name__}: {str(e)[:200]}")
        return
    if a.action == "html":
        out = protocol.folder(root, a.study)
        if cur := protocol.latest(con, a.study):
            overview.build(con, root, a.study, cur[1])  # the single report gathers what has already been written
        made = report_html.rebuild(out)
        if not made:
            raise SystemExit(f"litsynth: there are no reports in {out}.")
        start = out / "report.html" if out / "report.html" in made else made[0]
        say(f"HTML redone ({len(made)} reports in {out}).\nStart with: {start}\nIn the chat: /open")
        if (out / "review.md").exists() and (out / "slr.md").exists():
            say(f"The current review is {out / 'review.html'}. The slr.* files are from the previous version (old name) and were not "
                "redone; you can delete them.")
        return
    if a.action == "next":
        say(f"Next: {next_step(con, root, a.study)}")
        return
    if a.action == "package":
        say(f"Package saved in {package.build(con, root, a.study, a.pdfs, say)}")
        return
    if a.action == "replay":
        given = Path(a.args[0]).expanduser() if a.args else None
        say(f"Comparison saved in {replay.run(con, root, a.study, given, say)}")
        return
    p = protocol.require(con, a.study)
    m = cfg.get("models", {})
    if a.action != "quota":  # only estimating uses no model
        protocol.record_models(con, m)
    models = {"A": m.get("candidate"), "B": m.get("reviewer"), "C": m.get("advisor")}
    if a.action == "quota":
        if not all(x.isdigit() for x in a.args):
            raise SystemExit("litsynth: use study quota [N ...] (numbers of studies, e.g. study quota 50 100)")
        say("\n".join(estimate.report(con, root, a.study, p, models, [int(x) for x in a.args])))
        return
    if a.action == "stability":
        path = stability.run(con, root, a.study, p, models, _phase(a, stability.PHASES), a.runs, a.sample or 20, say, a.workers)
        say(f"Stability saved in {path}")
        return
    if a.action == "bench":
        if not a.args:
            raise SystemExit("litsynth: which model? e.g. study bench openrouter:<model id>")
        say(f"Comparison saved in {bench.run(con, root, a.study, p, a.args[0], a.sample or bench.SIZE, say)}")
        return
    stage = {"search": "base", "snowball": "snowball", "facets": "mapping", "quality": "review"}.get(a.action)
    if stage and not (a.action == "facets" and a.args):  # the command is already the decision to run: here the estimate only informs
        try:
            count = sum(search.count(q, ranked.top_of(q.source, p),
                                         **({"auto": p.publisher_auto} if q.source in ("ieee", "acm") else {})) for q in p.queries if not manual.by_hand(q.source, p.publisher_auto)) if stage == "base" and not screen.eligible(con, a.study, "title", p) \
                else None
            say("\n".join(estimate.stage(con, root, a.study, p, models, stage, count)))
        except (Exception, SystemExit) as e:  # noqa: BLE001
            obs.error("study.estimate.stage", e, study=a.study, stage=stage)
            say(f"Could not estimate the consumption ({type(e).__name__}).")
    if a.action == "import":
        say(import_export(con, a.study, p, a.args, a.total, a.force, root / 'cache'))
        return
    if a.action == "search":
        say(f"  {search.run_queries(con, cache, a.study, p, say)}")
        if p.known_papers:
            snowball.start_set(con, a.study, p, say)  # the cited articles enter screening in any method
        for k, ok in search.known_found(con, a.study, p):
            say(f"  known article {'found' if ok else 'NOT FOUND'}: {k}")
    elif a.action == "abstracts":
        say(f"  {search.fill_abstracts(con, search.records(con, a.study, p), say)}")
    elif a.action == "screen":
        say(f"  {screen.screen(con, a.study, p, _phase(a), models, say, a.workers, a.force)}")
    elif a.action == "sample":
        phase = _phase(a, PHASES)
        if phase in screen.PHASES:
            path = screen.draw_sample(con, root, a.study, phase, p)
            say(f"Fill in the 2nd column of {path} with include or exclude and run: study check {phase}")
        else:
            version = mapping.answer_version(con, a.study, p) if phase == "classification" else slr.versions(p)[phase]
            labels = ({f"Q{i}": t for i, t in enumerate(p.quality, 1)} if phase == "quality"
                      else {f"F{i}": t for i, t in enumerate(p.extraction, 1)} if phase == "extraction" else {})
            path = answers.draw(con, root, a.study, phase, version, p, labels)
            say(f"Fill in the 3rd column of {path} with yes or no and run: study check {phase}")
    elif a.action == "check":
        phase = _phase(a, PHASES)
        given = Path(a.args[1]).expanduser() if len(a.args) > 1 else None
        if phase in screen.PHASES:
            batch = screen.next_batch(con, a.study, phase, p)
            r = screen.check_sample(con, a.study, phase, p, given or screen.sample_file(root, a.study, phase, batch), batch)
            fix = "adjust the criteria in protocol.json, approve with --reason and redo the screening"
        else:
            version = mapping.answer_version(con, a.study, p) if phase == "classification" else slr.versions(p)[phase]
            r = answers.check(con, root, a.study, phase, version, p, given)
            fix = "adjust " + ("the facets (study facets approve --reason) and classify again" if phase == "classification"
                               else "the protocol (--reason) and redo the step")
        say(f"  {r['errors']} errors in {r['n']} ({r['error']:.1%}; limit {p.max_error:.0%}): "
            + ("PASSED" if r["passed"] else f"FAILED: {fix}"))
        for key, label in (("false_exclusions", "excluded by mistake"), ("false_inclusions", "included by mistake"),
                           ("wrong", "wrong answers (id, item)")):
            if r.get(key):
                say(f"  {label}: {r[key]}")
    elif a.action == "snowball":
        say(f"  {snowball.iterate(con, a.study, p, a.from_title, say, a.force)}")
        say("  new articles: study abstracts, then study screen title")
    elif a.action == "facets":
        if a.args[:1] == ["approve"]:
            n, version = mapping.approve(con, root, a.study, a.reason)
            say(f"Facets v{n} approved ({version}).")
        else:
            path = mapping.propose(con, root, a.study, p, models, say)
            say(path.read_text())
            say(f"Review {path} and run: study facets approve")
    elif a.action == "classify":
        say(f"  {mapping.classify(con, a.study, p, models, say, a.workers)}")
    elif a.action == "mapcheck":
        if a.args and not a.args[0].isdigit():
            raise SystemExit("litsynth: use study mapcheck [N] (number of articles)")
        path = mapping.compare(con, root, a.study, p, models, say, a.workers, int(a.args[0]) if a.args else 0)
        say(f"Comparison saved in {path.with_suffix('.html')} (in the chat: /open comparison)")
    elif a.action == "map":
        say(f"Mapping saved in {mapping.report(con, root, a.study, p, models, say, a.force).with_suffix('.html')}")
    elif a.action == "quality":
        say(f"  {slr.quality(con, a.study, p, models, say, a.workers, a.force)}")
    elif a.action == "extract":
        say(f"  {slr.extract(con, a.study, p, models, say, a.workers, a.force)}")
    elif a.action == "review":
        res = slr.report(con, root, a.study, p, cfg, say, a.force)
        say(f"Review saved in {res['html']}: {res['words']} words, {res['references']} references")
        if res["open_issues"] or res["skipped"] or res["editor_warning"]:
            say(f"  WARNING: {res['open_issues']} paragraphs with remarks (review_checks.html); {res['skipped']} studies without a card; "
                f"{res['editor_warning']}")
    elif a.action == "graph":
        record.snapshot(protocol.folder(root, a.study))
        citations.build(con, root, a.study, p, say)
        record.snapshot(protocol.folder(root, a.study))
        say(f"Graph saved in {protocol.folder(root, a.study) / 'citations.html'}")
    elif a.action == "fetch":
        say(f"  {fetch_included(con, root, cfg, a.study, p, say, retry=a.force)}")
    elif a.action == "revert":
        say(f"  protocol.json went back to the approved version v{protocol.revert(con, root, a.study)} (the draft was kept in protocol.json.bak).")
    elif a.action == "resolve":
        say("  " + preprints.describe(preprints.resolve(con, say, force=a.force)))
        if a.merge:
            preprints.merge(con, say)
        say("\n".join(preprints.effect(con, p)))
    elif a.action == "explore":
        made = [landscape.build(con, root, a.study, p, scope, say) for scope in landscape.SCOPES]
        if not any(made):
            raise SystemExit("litsynth: there are no records in this study yet (run study search).")
        overview.build(con, root, a.study, p)
        report_html.rebuild(protocol.folder(root, a.study))
        say("Overview saved in:\n" + "\n".join(f"  {x.with_suffix('.html')}" for x in made if x) + "\nNo chat: /open panorama")
    elif a.action == "flow":
        path = flow.write_flow(con, root, a.study, p)
        report = overview.build(con, root, a.study, p)
        say(path.read_text())
        say(f"Saved in {path.with_suffix('.html')}")
        say(f"Study report, with one section per step: {report.with_suffix('.html')}")
