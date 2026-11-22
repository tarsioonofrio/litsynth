import argparse
import os
import sys
from pathlib import Path

from . import project
from .db import connect


def _root() -> Path:
    r = project.find_root()
    if not r:
        sys.exit("lit-review: nenhum projeto aqui (rode `lit-review init`).")
    return r


def main() -> None:
    ap = argparse.ArgumentParser(prog="lit-review", description="Pesquisa de estado da arte com modelos locais")
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init", help="inicia um projeto na pasta atual (ou em PATH)")
    i.add_argument("path", nargs="?", default=".")
    i.add_argument("--name")
    sub.add_parser("status", help="resumo do projeto")
    f = sub.add_parser("fetch", help="baixa o PDF de um DOI/arXiv/URL")
    f.add_argument("ref", nargs="?", help="DOI, arXiv ID ou URL")
    f.add_argument("--all", action="store_true", help="baixa os PDFs de todos os include/maybe sem PDF")
    f.add_argument("--status", default="include,maybe")
    sub.add_parser("inbox", help="importa PDFs soltos em inbox/ (identifica o artigo pelo conteúdo)")
    vf = sub.add_parser("verify", help="verifica as referências no Scopus e no Semantic Scholar")
    vf.add_argument("--status", default="include,maybe", help="status dos candidatos a verificar")
    sub.add_parser("export", help="gera outputs/: candidates.csv, evidence.csv, search_log.csv, references.bib, report.md")
    ch = sub.add_parser("chat", help="conversa com o Advisor para montar o plano; aprova e roda")
    ch.add_argument("message", nargs="?", help="primeira mensagem (opcional)")
    rn = sub.add_parser("run", help="executa o pipeline aprovado (retomável)")
    rn.add_argument("--only", help="etapas separadas por vírgula")
    rn.add_argument("--force", action="store_true")
    sub.add_parser("index", help="indexa os PDFs baixados (embeddings)")
    sub.add_parser("extract", help="extrai os campos do plano com citação literal verificada")
    sub.add_parser("review", help="Reviewer confere as evidências extraídas")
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
    b.add_argument("--profile", help="pasta do perfil do Chromium (padrão: ~/.local/share/lit-review/chrome-profile)")
    a = ap.parse_args()

    if a.cmd == "init":
        try:
            p = project.init(Path(a.path), a.name)
        except FileExistsError as e:
            sys.exit(f"lit-review: {e}")
        print(f"Projeto criado em {p}\n  lit-review.toml  .env  plan.md  lit-review.db  pdfs/ inbox/ cache/ outputs/")
        return

    root = _root()
    cfg = project.load(root)
    if a.cmd == "status":
        print(project.status_text(connect(root / "lit-review.db"), cfg, root))
    elif a.cmd == "inbox":
        from .inbox import import_inbox
        print(import_inbox(connect(root / "lit-review.db"), root))
    elif a.cmd == "verify":
        from .verify import verify_candidates
        print(verify_candidates(connect(root / "lit-review.db"), root / "cache", tuple(a.status.split(","))))
    elif a.cmd == "export":
        from .export import export
        for p in export(connect(root / "lit-review.db"), root):
            print(p)
    elif a.cmd == "chat":
        from .chat import repl
        repl(root, cfg, a.message)
    elif a.cmd == "run":
        from .orchestrator import run
        run(root, cfg, a.only.split(",") if a.only else None, a.force)
    elif a.cmd in ("plan", "approve", "screen"):
        from .agents import advisor
        con = connect(root / "lit-review.db")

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
            print("\nRevise plan.md; para aprovar: lit-review approve")
        elif a.cmd == "approve":
            cur = advisor.latest(con)
            if not cur:
                sys.exit("lit-review: nenhum plano (rode `lit-review plan`).")
            con.execute("UPDATE tasks SET approved=1 WHERE id=?", (cur[0],))
            con.commit()
            print(f"Plano #{cur[0]} aprovado.")
        else:
            from .agents.screen import screen_candidates
            cur = advisor.latest(con)
            if not cur or not cur[2]:
                sys.exit("lit-review: aprove um plano antes (lit-review approve).")
            print(screen_candidates(con, cur[1], a.limit, log))
    elif a.cmd == "search":
        from .tools.search import run_search
        con = connect(root / "lit-review.db")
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
        b = cfg["browser"]
        agent = BrowserAgent(b["max_steps"], b["min_interval_s"])
        if not a.all:
            if not a.ref:
                sys.exit("lit-review: informe DOI/arXiv/URL ou use --all")
            ref = {"arxiv_id": a.ref} if a.ref.replace(".", "").replace("v", "").isdigit() else (
                {"doi": a.ref} if a.ref.startswith("10.") else {"url": a.ref})
            print(fetch(ref, root / "pdfs", agent))
            return
        con = connect(root / "lit-review.db")
        sts = a.status.split(",")
        rows = con.execute(f"SELECT c.id,c.doi,c.arxiv_id,c.title FROM candidates c LEFT JOIN pdfs p ON p.candidate_id=c.id "
                           f"WHERE c.status IN ({','.join('?'*len(sts))}) AND (p.status IS NULL OR p.status!='ok') ORDER BY c.id", sts).fetchall()
        pend = root / "pending.txt"
        for r in rows:
            res = fetch({"arxiv_id": r["arxiv_id"], "doi": r["doi"]}, root / "pdfs", agent) if (r["arxiv_id"] or r["doi"]) else \
                {"status": "pending", "source": "none", "error": "sem DOI/arXiv"}
            con.execute("INSERT OR REPLACE INTO pdfs(candidate_id,path,source,sha256,status,error) VALUES(?,?,?,?,?,?)",
                        (r["id"], res.get("path"), res.get("source"), res.get("sha256"), res["status"], res.get("error")))
            con.commit()
            print(f"#{r['id']} {res['status']:8} {res.get('source','')}  {r['title'][:60]}")
            if res["status"] != "ok":
                with pend.open("a") as f:
                    f.write(f"{r['id']}\t{r['doi'] or r['arxiv_id'] or ''}\t{r['title']}\t{res.get('error','')}\n")
    elif a.cmd in ("index", "extract", "review"):
        from .agents import advisor
        con = connect(root / "lit-review.db")
        cur = advisor.latest(con)
        os.environ.setdefault("CANDIDATE_MODEL", cfg["models"]["candidate"])
        os.environ.setdefault("REVIEWER_MODEL", cfg["models"]["reviewer"])

        def log(model, prompt, resp, secs, _s=a.cmd):
            con.execute("INSERT INTO runs(stage,role,model,prompt,response,seconds) VALUES(?,?,?,?,?,?)",
                        (_s, "llm", model, prompt, resp, secs))
            con.commit()
        if a.cmd == "index":
            from .index import index_candidate
            for r in con.execute("SELECT candidate_id,path FROM pdfs WHERE status='ok'").fetchall():
                print(r["candidate_id"], index_candidate(con, r["candidate_id"], r["path"]), "trechos")
        elif a.cmd == "extract":
            from .agents.extract import extract_candidate
            if not cur:
                sys.exit("lit-review: sem plano aprovado.")
            for r in con.execute("SELECT candidate_id,path FROM pdfs WHERE status='ok'").fetchall():
                print(r["candidate_id"], extract_candidate(con, r["candidate_id"], r["path"], cur[1], log))
        else:
            from .agents.review import review_evidence
            print(review_evidence(con, cur[1].question if cur else "", log))
