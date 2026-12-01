import argparse
import os
import sys
from pathlib import Path

from . import backends, names, obs, project
from .db import connect


def _root() -> Path:
    r = project.find_root()
    if not r:
        sys.exit("litsynth: nenhum projeto aqui (rode `litsynth init`).")
    return r


def main() -> None:
    """Executa o comando; qualquer falha inesperada gera um pacote de diagnóstico autossuficiente (redigido de segredos)."""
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
            print(f"litsynth: erro inesperado: {type(e).__name__}: {str(e)[:300]}\n"
                  f"Pacote de diagnóstico (autossuficiente, sem segredos): {path}", file=sys.stderr)
        except Exception as e2:  # noqa: BLE001
            print(f"litsynth: erro inesperado: {type(e).__name__}: {e} (e o pacote de diagnóstico falhou: {e2})", file=sys.stderr)
        sys.exit(1)


def _chat(root: Path, cfg: dict, message: str | None, plain: bool) -> None:
    screen = not plain and sys.stdin.isatty() and sys.stdout.isatty()
    if screen:
        try:
            from .tui import run as tui
        except ImportError as e:  # instalação antiga, sem a dependência
            obs.error("cli.tui_import", e)
            print(f"litsynth: tela cheia indisponível ({e}); usando o modo simples. Rode: litsynth update", file=sys.stderr)
            screen = False
    if screen:
        tui(root, cfg, message)
    else:
        from .chat import repl
        repl(root, cfg, message)


def _main() -> None:
    ap = argparse.ArgumentParser(prog="litsynth", description="Pesquisa de estado da arte com modelos locais")
    ap.add_argument("-v", "--verbose", action="store_true", help="imprime os eventos de diagnóstico no stderr")
    ap.add_argument("--version", action="store_true", help="mostra a versão e o commit instalados")
    sub = ap.add_subparsers(dest="cmd")  # sem subcomando: prepara a pasta e abre o chat
    sub.add_parser("setup", help="prepara a máquina: credenciais, navegador, modelos e diagnóstico")
    up = sub.add_parser("update", help="atualiza o litsynth pelo git e reinstala se as dependências mudaram")
    up.add_argument("--check", action="store_true", help="só mostra o que há de novo")
    sub.add_parser("doctor", help="diagnostica ambiente, banco, modelos, embeddings, Chrome e proxy").add_argument(
        "--deep", action="store_true", help="inclui consultas reais ao Scopus e Semantic Scholar (gasta 1 requisição de cada)")
    db_ = sub.add_parser("debug", help="gera um pacote de diagnóstico autossuficiente (sem segredos) para corrigir problemas")
    db_.add_argument("--out", help="arquivo de saída (padrão: debug/bundle-<data>.md)")
    db_.add_argument("--events", type=int, default=150)
    db_.add_argument("--deep", action="store_true")
    i = sub.add_parser("init", help="inicia um projeto na pasta atual (ou em PATH)")
    i.add_argument("path", nargs="?", default=".")
    i.add_argument("--name")
    i.add_argument("--default-models", action="store_true", help="não detecta os programas instalados: usa os três papéis padrão")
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
    ch.add_argument("--plain", action="store_true", help="chat em texto simples, sem a tela cheia")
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
    b.add_argument("--profile", help="pasta do perfil do Chromium (padrão: ~/.local/share/litsynth/chrome-profile)")
    sub.add_parser("study", help="estudos com método (revisão, mapeamento, snowballing): litsynth study", add_help=False)
    co = sub.add_parser("auto", help="conduz o estudo (revisão, mapeamento, snowballing) e só para quando precisa de você")
    co.add_argument("study", nargs="?")
    op = sub.add_parser("open", help="abre um relatório no navegador (HTML refeito se estiver desatualizado)")
    op.add_argument("report", nargs="?", help="relatorio, revisao, mapeamento, grafo, selecao, fluxo, prisma, evidencias...")
    op.add_argument("--study", default="main")
    qa = sub.add_parser("ask", help="pergunta sobre os artigos do estudo, com citações conferidas")
    qa.add_argument("question", nargs="+")
    qa.add_argument("--study", default="main")
    qa.add_argument("--check", action="store_true", help="o Reviewer confere se as citações sustentam cada afirmação")
    qa.add_argument("--new", action="store_true", help="não considera as perguntas anteriores")
    argv = sys.argv[1:]
    if "--version" in argv[:2]:
        from .update import version
        print(f"litsynth {version()}")
        return
    at = next((i for i, x in enumerate(argv) if not x.startswith("-")), None)
    if at is not None and argv[at] == "study":  # as opções de `study` têm o próprio parser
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
            sys.exit("\nInterrompido. Rode litsynth para continuar.")
        if not got:
            return
        root, first = got
        obs.init(root, "chat")
        _chat(root, project.load(root), first, plain=False)
        return

    if a.cmd == "setup":
        from . import setup_cmd
        if not sys.stdin.isatty():
            sys.exit("litsynth: o setup faz perguntas (inclusive chaves); rode-o você mesmo, num terminal.")
        try:
            sys.exit(setup_cmd.run(project.find_root()))
        except (KeyboardInterrupt, EOFError):
            sys.exit("\nPreparação interrompida; o que já foi gravado fica. Rode litsynth setup para continuar.")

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
            print("Verificando os programas de modelos...")
            states = accounts.detect()
            models, notes = accounts.choose_models(states)
            if sys.stdin.isatty():
                models = accounts.offer_solo(states, models, input)
        try:
            p = project.init(Path(a.path), a.name, models)
        except FileExistsError as e:
            sys.exit(f"litsynth: {e}")
        if models:
            print("Modelos: " + ", ".join(f"{r} = {m}" for r, m in models.items()))
        for note in notes:
            print(f"  aviso: {note}")
        print(f"Projeto criado em {p}\n  litsynth.toml  .env  plan.md  litsynth.db  pdfs/ inbox/ cache/ outputs/")
        print("Confira com: litsynth doctor --deep")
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
            print("\nPausado. Rode litsynth auto para retomar.")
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
            print("\nRevise plan.md; para aprovar: litsynth approve")
        elif a.cmd == "approve":
            cur = advisor.latest(con)
            if not cur:
                sys.exit("litsynth: nenhum plano (rode `litsynth plan`).")
            con.execute("UPDATE tasks SET approved=1 WHERE id=?", (cur[0],))
            con.commit()
            print(f"Plano #{cur[0]} aprovado.")
        else:
            from .agents.screen import screen_candidates
            cur = advisor.latest(con)
            if not cur or not cur[2]:
                sys.exit("litsynth: aprove um plano antes (litsynth approve).")
            print(screen_candidates(con, cur[1], a.limit, log))
    elif a.cmd == "search":
        from .tools.search import run_search
        con = connect(names.database(root))
        print(run_search(con, root / "cache", a.source, a.query, a.max))
    elif a.cmd == "browser":
        from .tools.chrome import start
        proc = start(a.port, Path(a.profile) if a.profile else None, proxy=a.proxy, start_url=a.url)
        print(f"Chromium (pid {proc.pid}) com CDP em http://localhost:{a.port}. Ctrl+C para encerrar.")
        try:
            print(f"Chromium (pid {proc.pid}) encerrou com código {proc.wait()}.", flush=True)
        except KeyboardInterrupt:
            proc.terminate()
    elif a.cmd == "fetch":
        from .tools.fetch import fetch
        from .tools.fetch.browser import BrowserAgent
        b = cfg["browser"]
        agent = BrowserAgent(b["max_steps"], b["min_interval_s"])
        if not a.all:
            if not a.ref:
                sys.exit("litsynth: informe DOI/arXiv/URL ou use --all")
            ref = {"arxiv_id": a.ref} if a.ref.replace(".", "").replace("v", "").isdigit() else (
                {"doi": a.ref} if a.ref.startswith("10.") else {"url": a.ref})
            print(fetch(ref, root / "pdfs", agent))
            return
        con = connect(names.database(root))
        sts = a.status.split(",")
        rows = con.execute(f"SELECT c.id,c.doi,c.arxiv_id,c.title FROM candidates c LEFT JOIN pdfs p ON p.candidate_id=c.id "
                           f"WHERE c.status IN ({','.join('?'*len(sts))}) AND (p.status IS NULL OR p.status!='ok') ORDER BY c.id", sts).fetchall()
        pend = root / "pending.txt"
        for r in rows:
            res = fetch({"arxiv_id": r["arxiv_id"], "doi": r["doi"], "title": r["title"]}, root / "pdfs", agent)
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
                print(r["candidate_id"], index_candidate(con, r["candidate_id"], r["path"]), "trechos")
        elif a.cmd == "extract":
            from .agents.extract import extract_candidate
            if not cur:
                sys.exit("litsynth: sem plano aprovado.")
            for r in con.execute("SELECT candidate_id,path FROM pdfs WHERE status='ok'").fetchall():
                print(r["candidate_id"], extract_candidate(con, r["candidate_id"], r["path"], cur[1], log))
        else:
            from .agents.review import review_evidence
            print(review_evidence(con, cur[1].question if cur else "", log))
