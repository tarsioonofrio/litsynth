import argparse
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
    elif a.cmd == "fetch":
        from .tools.fetch import fetch
        from .tools.fetch.browser import BrowserAgent
        ref = {"arxiv_id": a.ref} if a.ref.replace(".", "").replace("v", "").isdigit() else (
            {"doi": a.ref} if a.ref.startswith("10.") else {"url": a.ref})
        b = cfg["browser"]
        print(fetch(ref, root / "pdfs", BrowserAgent(b["max_steps"], b["min_interval_s"])))
