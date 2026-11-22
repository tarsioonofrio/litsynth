import argparse
import os
import sys
from pathlib import Path

from . import project
from .db import connect


def _root() -> Path:
    r = project.find_root()
    if not r:
        sys.exit("litreview: nenhum projeto aqui (rode `litreview init`).")
    return r


def main() -> None:
    ap = argparse.ArgumentParser(prog="litreview", description="Pesquisa de estado da arte com modelos locais")
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init", help="inicia um projeto na pasta atual (ou em PATH)")
    i.add_argument("path", nargs="?", default=".")
    i.add_argument("--name")
    sub.add_parser("status", help="resumo do projeto")
    f = sub.add_parser("fetch", help="baixa o PDF de um DOI/arXiv/URL")
    f.add_argument("ref", help="DOI, arXiv ID ou URL")
    pl = sub.add_parser("plan", help="Advisor: pergunta -> plano estruturado (aguarda aprovação)")
    pl.add_argument("question")
    pl.add_argument("--notes", default="")
    sub.add_parser("approve", help="aprova o último plano")
    sc = sub.add_parser("screen", help="triagem dos candidatos novos com o Candidate")
    sc.add_argument("--limit", type=int)
    q = sub.add_parser("search", help="busca numa fonte e registra candidatos")
    q.add_argument("source", choices=["scopus", "openalex", "arxiv"])
    q.add_argument("query")
    q.add_argument("--max", type=int, default=50)
    b = sub.add_parser("browser", help="Chromium dedicado com CDP (login institucional é manual)")
    b.add_argument("action", choices=["start"])
    b.add_argument("--port", type=int, default=9222)
    b.add_argument("--proxy", help="host:porta do proxy institucional (credenciais em PROXY_USER/PROXY_PASS)")
    b.add_argument("--url", default="about:blank")
    b.add_argument("--profile", help="pasta do perfil do Chromium (padrão: ~/.local/share/litreview/chrome-profile)")
    a = ap.parse_args()

    if a.cmd == "init":
        try:
            p = project.init(Path(a.path), a.name)
        except FileExistsError as e:
            sys.exit(f"litreview: {e}")
        print(f"Projeto criado em {p}\n  litreview.toml  .env  plan.md  litreview.db  pdfs/ inbox/ cache/ outputs/")
        return

    root = _root()
    cfg = project.load(root)
    if a.cmd == "status":
        con = connect(root / "litreview.db")
        def n(q: str) -> int:
            return con.execute(q).fetchone()[0]

        ok = n("select count(*) from pdfs where status='ok'")
        print(f"{cfg['name']} ({root})")
        print(f"  candidatos: {n('select count(*) from candidates')}")
        print(f"  pdfs ok: {ok}")
        print(f"  evidências: {n('select count(*) from evidence')}")
    elif a.cmd in ("plan", "approve", "screen"):
        from .agents import advisor
        con = connect(root / "litreview.db")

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
            print("\nRevise plan.md; para aprovar: litreview approve")
        elif a.cmd == "approve":
            cur = advisor.latest(con)
            if not cur:
                sys.exit("litreview: nenhum plano (rode `litreview plan`).")
            con.execute("UPDATE tasks SET approved=1 WHERE id=?", (cur[0],))
            con.commit()
            print(f"Plano #{cur[0]} aprovado.")
        else:
            from .agents.screen import screen_candidates
            cur = advisor.latest(con)
            if not cur or not cur[2]:
                sys.exit("litreview: aprove um plano antes (litreview approve).")
            print(screen_candidates(con, cur[1], a.limit, log))
    elif a.cmd == "search":
        from .tools.search import run_search
        con = connect(root / "litreview.db")
        print(run_search(con, root / "cache", a.source, a.query, a.max))
    elif a.cmd == "browser":
        from .tools.chrome import start
        proc = start(a.port, Path(a.profile) if a.profile else None, proxy=a.proxy, start_url=a.url)
        print(f"Chromium (pid {proc.pid}) com CDP em http://localhost:{a.port}. Ctrl+C para encerrar.")
        try:
            proc.wait()
        except KeyboardInterrupt:
            proc.terminate()
    elif a.cmd == "fetch":
        from .tools.fetch import fetch
        from .tools.fetch.browser import BrowserAgent
        ref = {"arxiv_id": a.ref} if a.ref.replace(".", "").replace("v", "").isdigit() else (
            {"doi": a.ref} if a.ref.startswith("10.") else {"url": a.ref})
        b = cfg["browser"]
        print(fetch(ref, root / "pdfs", BrowserAgent(b["max_steps"], b["min_interval_s"])))
