import argparse
import os
import sys
from pathlib import Path

from . import backends, names, obs, project
from .db import connect


def _root() -> Path:
    r = project.find_root()
    if not r:
        sys.exit("litsynth: no project here (run `litsynth init`).")
    return r


def main() -> None:
    """Runs the command; any unexpected failure produces a self-contained diagnostic package (redacted of secrets)."""
    obs.init(project.find_root(), " ".join(sys.argv[1:]), verbose=any(a in ("-v", "--verbose") for a in sys.argv[1:3]))
    t0 = __import__("time").time()
    obs.event("command_start", argv=sys.argv[1:], cwd=os.getcwd())
    try:
        _main()
        obs.event("command_done", secs=round(__import__("time").time() - t0, 1), ok=True)
    except (SystemExit, KeyboardInterrupt, EOFError) as e:
        obs.event("command_done", secs=round(__import__("time").time() - t0, 1), ok=False, exit=repr(getattr(e, "code", type(e).__name__)))
        raise
    except BaseException as e:  # noqa: BLE001
        obs.error("cli", e)
        root = project.find_root()
        cfg = None
        try:
            cfg = project.load(root) if root else None
        except Exception:  # noqa: BLE001
            pass
        try:
            from . import debugbundle
            path = debugbundle.build(root, cfg, exc=e)
            print(f"litsynth: unexpected error: {type(e).__name__}: {str(e)[:300]}\n"
                  f"Diagnostic package (self-contained, without secrets): {path}", file=sys.stderr)
        except Exception as e2:  # noqa: BLE001
            print(f"litsynth: unexpected error: {type(e).__name__}: {e} (and the diagnostic package failed: {e2})", file=sys.stderr)
        sys.exit(1)


def _chat(root: Path, cfg: dict, message: str | None, plain: bool) -> None:
    screen = not plain and sys.stdin.isatty() and sys.stdout.isatty()
    if screen:
        try:
            from .tui import run as tui
        except ImportError as e:  # old installation, without the dependency
            obs.error("cli.tui_import", e)
            print(f"litsynth: full screen unavailable ({e}); using the simple mode. Run: litsynth update", file=sys.stderr)
            screen = False
    if screen:
        again = tui(root, cfg, message)
    else:
        from .chat import repl
        again = repl(root, cfg, message)
    if again:
        reopen(root, plain)


def reopen(root: Path, plain: bool) -> None:
    """Starts the chat again in a new process, with the updated code. -P: never import from the project folder."""
    sys.stdout.flush()
    os.chdir(root)
    os.execv(sys.executable, [sys.executable, "-P", "-c", "from litsynth.cli import main; main()", "chat",
                              *(["--plain"] if plain else [])])


def _main() -> None:
    ap = argparse.ArgumentParser(prog="litsynth", description="Traceable and replicable literature reviews: run `litsynth` in a folder and follow the steps")
    ap.add_argument("-v", "--verbose", action="store_true", help="prints the diagnostic events to stderr")
    ap.add_argument("--version", action="store_true", help="shows the installed version and commit")
    sub = ap.add_subparsers(dest="cmd")  # no subcommand: prepares the folder and opens the chat
    sub.add_parser("setup", help="prepares the machine step by step: models, keys, browser and diagnostics")
    up = sub.add_parser("update", help="updates litsynth through git and reinstalls if the dependencies changed")
    up.add_argument("--check", action="store_true", help="only shows what is new")
    sub.add_parser("doctor", help="diagnoses environment, database, models, embeddings, Chrome and proxy").add_argument(
        "--deep", action="store_true", help="includes real queries to Scopus and Semantic Scholar (spends 1 request of each)")
    db_ = sub.add_parser("debug", help="generates a self-contained diagnostic package (without secrets) to fix problems")
    db_.add_argument("--out", help="output file (default: debug/bundle-<date>.md)")
    db_.add_argument("--events", type=int, default=150)
    db_.add_argument("--deep", action="store_true")
    i = sub.add_parser("init", help="starts a project in the current folder (or in PATH)")
    i.add_argument("path", nargs="?", default=".")
    i.add_argument("--name")
    i.add_argument("--default-models", action="store_true", help="does not detect the installed programs: uses the three default roles")
    sub.add_parser("status", help="project summary")
    f = sub.add_parser("fetch", help="downloads the PDF of a DOI/arXiv/URL")
    f.add_argument("--publishers", default="", help="publisher websites you ask to open: ieee, acm (closed by default)")
    f.add_argument("ref", nargs="?", help="DOI, arXiv ID or URL")
    f.add_argument("--all", action="store_true", help="downloads the PDFs of all include/maybe without a PDF")
    f.add_argument("--status", default="include,maybe")
    sub.add_parser("inbox", help="imports loose PDFs in inbox/ (identifies the article by its content)")
    vf = sub.add_parser("verify", help="verifies the references in Scopus and Semantic Scholar")
    vf.add_argument("--status", default="include,maybe", help="status of the candidates to verify")
    sub.add_parser("export", help="generates outputs/: candidates.csv, evidence.csv, search_log.csv, references.bib, report.md")
    ch = sub.add_parser("chat", help="chats with the Advisor to build the plan; approves and runs")
    ch.add_argument("message", nargs="?", help="first message (optional)")
    ch.add_argument("--plain", action="store_true", help="plain-text chat, without the full screen")
    rn = sub.add_parser("run", help="runs the approved pipeline (resumable)")
    rn.add_argument("--only", help="steps separated by commas")
    rn.add_argument("--force", action="store_true")
    sub.add_parser("index", help="indexes the downloaded PDFs (embeddings)")
    sub.add_parser("extract", help="extracts the plan's fields with a verified literal quote")
    sub.add_parser("review", help="the Reviewer checks the extracted evidence")
    pl = sub.add_parser("plan", help="Advisor: question -> structured plan (waits for approval)")
    pl.add_argument("question")
    pl.add_argument("--notes", default="")
    sub.add_parser("approve", help="approves the latest plan")
    sc = sub.add_parser("screen", help="screening of the new candidates with the Candidate")
    sc.add_argument("--limit", type=int)
    q = sub.add_parser("search", help="searches one source and records candidates")
    q.add_argument("source", choices=["scopus", "openalex", "arxiv"])
    q.add_argument("query")
    q.add_argument("--max", type=int, default=50)
    b = sub.add_parser("browser", help="dedicated Chromium with CDP (institutional login is manual)")
    b.add_argument("action", choices=["start"])
    b.add_argument("--port", type=int, default=9222)
    b.add_argument("--proxy", help="host:port of the institution proxy (credentials in PROXY_USER/PROXY_PASS)")
    b.add_argument("--url", default="about:blank")
    b.add_argument("--profile", help="Chromium profile folder (default: ~/.local/share/litsynth/chrome-profile)")
    sub.add_parser("study", help="studies with a method (review, mapping, snowballing): litsynth study", add_help=False)
    co = sub.add_parser("auto", help="conducts the study (review, mapping, snowballing) and stops only when it needs you")
    co.add_argument("study", nargs="?")
    op = sub.add_parser("open", help="opens a report in the browser (HTML redone if outdated)")
    op.add_argument("report", nargs="?", help="report, review, mapping, citations, selection, flow, prisma, evidence...")
    op.add_argument("--study", default="main")
    qa = sub.add_parser("ask", help="question about the study's articles, with checked quotes")
    qa.add_argument("question", nargs="+")
    qa.add_argument("--study", default="main")
    qa.add_argument("--check", action="store_true", help="the Reviewer checks whether the quotes support each statement")
    qa.add_argument("--new", action="store_true", help="does not consider the previous questions")
    argv = sys.argv[1:]
    if "--version" in argv[:2]:
        from .update import version
        print(f"litsynth {version()}")
        return
    at = next((i for i, x in enumerate(argv) if not x.startswith("-")), None)
    if at is not None and argv[at] == "study":  # the options of `study` have their own parser
        a, rest = ap.parse_args(argv[:at + 1]), argv[at + 1:]
    else:
        a, rest = ap.parse_args(argv), []

    if a.cmd is None:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            ap.print_help()
            sys.exit(2)
        from .quickstart import prepare
        try:
            got = prepare(Path.cwd())
        except (KeyboardInterrupt, EOFError):
            sys.exit("\nInterrupted. Run litsynth to continue.")
        if not got:
            return
        root, first = got
        obs.init(root, "chat")
        _chat(root, project.load(root), first, plain=False)
        return

    if a.cmd == "setup":
        from . import setup_cmd
        if not sys.stdin.isatty():
            sys.exit("litsynth: setup asks questions (including keys); run it yourself, in a terminal.")
        try:
            sys.exit(setup_cmd.run(project.find_root()))
        except (KeyboardInterrupt, EOFError):
            sys.exit("\nPreparation interrupted; what was already saved stays. Run litsynth setup to continue.")

    if a.cmd == "open":
        from . import viewer
        viewer.show(_root(), a.study, a.report)
        return

    if a.cmd == "ask":
        from .study.ask import ask
        root = _root()
        cfg = project.load(root)
        ask(connect(names.database(root)), root, cfg, " ".join(a.question), a.study, a.check, a.new)
        return

    if a.cmd == "update":
        from .update import update
        sys.exit(update(a.check))

    if a.cmd == "init":
        models, notes = {}, []
        if not a.default_models and not names.config(Path(a.path)).exists():
            from . import accounts
            print("Checking the model programs...")
            states = accounts.detect()
            models, notes = accounts.choose_models(states)
            if sys.stdin.isatty():
                models = accounts.offer_third(states, models, input)
        try:
            p = project.init(Path(a.path), a.name, models)
        except FileExistsError as e:
            sys.exit(f"litsynth: {e}")
        if models:
            print("Models: " + ", ".join(f"{r} = {m}" for r, m in models.items()))
        for note in notes:
            if not (note.startswith("only one model program") and models.get("reviewer") != "none"):
                print(f"  warning: {note}")
        print(f"Project created in {p}\n  litsynth.toml  .env  plan.md  litsynth.db  pdfs/ inbox/ cache/ outputs/")
        print("Check with: litsynth doctor --deep")
        return

    if a.cmd in ("doctor", "debug"):
        root = project.find_root()
        cfg = project.load(root) if root else None
        if a.cmd == "doctor":
            from . import doctor
            res = doctor.run(root, cfg, a.deep)
            print(doctor.render(res))
            sys.exit(1 if any(r["status"] == "fail" for r in res) else 0)
        from . import debugbundle
        print(debugbundle.build(root, cfg, n_events=a.events, out_path=Path(a.out) if a.out else None, deep=a.deep))
        return

    root = _root()
    cfg = project.load(root)
    if a.cmd == "status":
        print(project.status_text(connect(names.database(root)), cfg, root))
    elif a.cmd == "auto":
        from .study.guide import run as guide
        try:
            guide(connect(names.database(root)), root, cfg, a.study)
        except KeyboardInterrupt:
            print("\nPaused. Run litsynth auto to resume.")
    elif a.cmd == "study":
        from .study.commands import run as study
        study(connect(names.database(root)), root, cfg, rest)
    elif a.cmd == "inbox":
        from .inbox import import_inbox
        print(import_inbox(connect(names.database(root)), root))
    elif a.cmd == "verify":
        from .verify import verify_candidates
        print(verify_candidates(connect(names.database(root)), root / "cache", tuple(a.status.split(","))))
    elif a.cmd == "export":
        from .export import export
        for p in export(connect(names.database(root)), root):
            print(p)
    elif a.cmd == "chat":
        _chat(root, cfg, a.message, a.plain)
    elif a.cmd == "run":
        from .orchestrator import run
        run(root, cfg, a.only.split(",") if a.only else None, a.force)
    elif a.cmd in ("plan", "approve", "screen"):
        from .agents import advisor
        con = connect(names.database(root))

        def log(model, prompt, resp, secs, _stage=a.cmd):
            con.execute("INSERT INTO runs(stage,role,model,prompt,response,seconds) VALUES(?,?,?,?,?,?)",
                        (_stage, "llm", model, prompt, resp, secs))
            con.commit()
        os.environ.setdefault("ADVISOR_MODEL", cfg["models"]["advisor"])
        os.environ.setdefault("CANDIDATE_MODEL", cfg["models"]["candidate"])
        if a.cmd == "plan":
            task = advisor.make_plan(con, a.question, a.notes, log)
            (root / "plan.md").write_text(advisor.render_plan(task))
            print(advisor.render_plan(task))
            print("\nReview plan.md; to approve: litsynth approve")
        elif a.cmd == "approve":
            cur = advisor.latest(con)
            if not cur:
                sys.exit("litsynth: no plan (run `litsynth plan`).")
            con.execute("UPDATE tasks SET approved=1 WHERE id=?", (cur[0],))
            con.commit()
            print(f"Plan #{cur[0]} approved.")
        else:
            from .agents.screen import screen_candidates
            cur = advisor.latest(con)
            if not cur or not cur[2]:
                sys.exit("litsynth: approve a plan first (litsynth approve).")
            print(screen_candidates(con, cur[1], a.limit, log))
    elif a.cmd == "search":
        from .tools.search import run_search
        con = connect(names.database(root))
        print(run_search(con, root / "cache", a.source, a.query, a.max))
    elif a.cmd == "browser":
        from .tools.chrome import start
        proc = start(a.port, Path(a.profile) if a.profile else None, proxy=a.proxy, start_url=a.url)
        print(f"Chromium (pid {proc.pid}) with CDP at http://localhost:{a.port}. Ctrl+C to end.")
        try:
            print(f"Chromium (pid {proc.pid}) ended with code {proc.wait()}.", flush=True)
        except KeyboardInterrupt:
            proc.terminate()
    elif a.cmd == "fetch":
        from .tools.fetch import fetch
        from .tools.fetch.browser import BrowserAgent
        b = cfg["browser"]
        agent = BrowserAgent(b["max_steps"], b["min_interval_s"])
        publishers = tuple(x.strip().lower() for x in a.publishers.split(",") if x.strip())
        if not a.all:
            if not a.ref:
                sys.exit("litsynth: give a DOI/arXiv/URL or use --all")
            ref = {"arxiv_id": a.ref} if a.ref.replace(".", "").replace("v", "").isdigit() else (
                {"doi": a.ref} if a.ref.startswith("10.") else {"url": a.ref})
            print(fetch(ref, root / "pdfs", agent, publishers))
            return
        con = connect(names.database(root))
        sts = a.status.split(",")
        rows = con.execute(f"SELECT c.id,c.doi,c.arxiv_id,c.title FROM candidates c LEFT JOIN pdfs p ON p.candidate_id=c.id "
                           f"WHERE c.status IN ({','.join('?'*len(sts))}) AND (p.status IS NULL OR p.status!='ok') ORDER BY c.id", sts).fetchall()
        pend = root / "pending.txt"
        for r in rows:
            res = fetch({"arxiv_id": r["arxiv_id"], "doi": r["doi"], "title": r["title"]}, root / "pdfs", agent, publishers)
            con.execute("INSERT OR REPLACE INTO pdfs(candidate_id,path,source,sha256,status,error) VALUES(?,?,?,?,?,?)",
                        (r["id"], res.get("path"), res.get("source"), res.get("sha256"), res["status"], res.get("error")))
            con.commit()
            print(f"#{r['id']} {res['status']:8} {res.get('source','')}  {r['title'][:60]}")
            if res["status"] != "ok":
                with pend.open("a") as f:
                    f.write(f"{r['id']}\t{r['doi'] or r['arxiv_id'] or ''}\t{r['title']}\t{res.get('error','')}\n")
    elif a.cmd in ("index", "extract", "review"):
        from .agents import advisor
        con = connect(names.database(root))
        cur = advisor.latest(con)
        os.environ.setdefault("CANDIDATE_MODEL", cfg["models"]["candidate"])
        os.environ.setdefault("REVIEWER_MODEL", backends.checker(cfg["models"]))

        def log(model, prompt, resp, secs, _s=a.cmd):
            con.execute("INSERT INTO runs(stage,role,model,prompt,response,seconds) VALUES(?,?,?,?,?,?)",
                        (_s, "llm", model, prompt, resp, secs))
            con.commit()
        if a.cmd == "index":
            from .index import index_candidate
            for r in con.execute("SELECT candidate_id,path FROM pdfs WHERE status='ok'").fetchall():
                print(r["candidate_id"], index_candidate(con, r["candidate_id"], r["path"]), "excerpts")
        elif a.cmd == "extract":
            from .agents.extract import extract_candidate
            if not cur:
                sys.exit("litsynth: no approved plan.")
            for r in con.execute("SELECT candidate_id,path FROM pdfs WHERE status='ok'").fetchall():
                print(r["candidate_id"], extract_candidate(con, r["candidate_id"], r["path"], cur[1], log))
        else:
            from .agents.review import review_evidence
            print(review_evidence(con, cur[1].question if cur else "", log))
