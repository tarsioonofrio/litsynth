"""`litsynth doctor`: diagnostica ambiente, banco, broker de modelos, embeddings, Chrome/CDP e proxy."""
import importlib.metadata as md
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

import httpx

from . import __version__, names, obs

ENV_NAMES = ["ELSEVIER_API_KEY", "SEMANTIC_SCHOLAR_API_KEY", "OPENALEX_API_KEY", "PROXY_USER", "PROXY_PASS", "PROXY_HOST", "OPENALEX_EMAIL"]
ENV_HELP = {
    "ELSEVIER_API_KEY": "opcional: sem ela não há Scopus; chave em https://dev.elsevier.com, no arquivo ~/.config/litsynth/env",
    "SEMANTIC_SCHOLAR_API_KEY": "opcional: reduz recusas por limite de requisições (verificação e snowballing)",
    "OPENALEX_API_KEY": "recomendada: sem ela o OpenAlex recusa consultas com mais de 200 resultados (README, passo 4)",
    "PROXY_USER": "só fora da rede da instituição", "PROXY_PASS": "só fora da rede da instituição",
    "PROXY_HOST": "só fora da rede da instituição (formato host:porta)",
    "OPENALEX_EMAIL": "opcional",
}
EMBED_HELP = 'confira base_url/model/chave em [embedding], ou use model = "builtin:bge-m3-int8"'


def git_rev() -> str:
    try:
        d = Path(__file__).resolve().parent
        out = subprocess.run(["git", "-C", str(d), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=5)
        dirty = subprocess.run(["git", "-C", str(d), "status", "--porcelain"], capture_output=True, text=True, timeout=5).stdout.strip()
        return (out.stdout.strip() or "?") + (" (alterações locais)" if dirty else "")
    except Exception:  # noqa: BLE001
        return "?"


def _ver(pkg: str) -> str:
    try:
        return md.version(pkg)
    except md.PackageNotFoundError:
        return "não instalado"


def run(root: Path | None, cfg: dict | None, deep: bool = False) -> list[dict]:
    res: list[dict] = []

    def add(name: str, status: str, detail: str = "", fix: str = "") -> None:
        res.append({"name": name, "status": status, "detail": detail, "fix": "" if status == "ok" else fix})

    add("versões", "ok", f"litsynth {__version__} git {git_rev()}; python {os.sys.version.split()[0]}; browser-use {_ver('browser-use')}; "
        f"playwright {_ver('playwright')}; httpx {_ver('httpx')}; pymupdf {_ver('pymupdf')}")
    if not root or not cfg:
        add("projeto", "fail", "nenhum litsynth.toml encontrado a partir do diretório atual",
            "entre na pasta de um projeto ou crie um com: litsynth init")
        return res
    add("projeto", "ok", f"{cfg.get('name')} em {root}")
    for n in ENV_NAMES:
        v = os.environ.get(n)
        add(f"env {n}", "ok" if v else "warn", f"definida ({len(v)} caracteres)" if v else "não definida", ENV_HELP.get(n, ""))

    # banco
    try:
        from .db import connect
        con = connect(names.database(root))
        ic = con.execute("PRAGMA integrity_check").fetchone()[0]
        tabs = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        counts = {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tabs}
        add("banco", "ok" if ic == "ok" else "fail", f"integrity_check={ic}; {counts}")
    except Exception as e:  # noqa: BLE001
        add("banco", "fail", f"{type(e).__name__}: {e}", "rode litsynth debug e envie o arquivo gerado")

    # CLIs dos modelos hosted
    from . import accounts, backends
    states: dict[str, str] = {}
    for role in ("advisor", "candidate", "reviewer"):
        spec = cfg["models"].get(role) or ""
        provider, name, effort = backends.parse(spec)
        if spec == backends.NO_REVIEWER:
            add(f"modelo {role}", "ok", "sem revisor: cada artigo é avaliado por um modelo; o Advisor confere as citações")
            continue
        if provider == "local":
            continue
        if provider not in states:
            states[provider] = accounts.status(provider)
        state, exe = states[provider], backends.find_cli(provider)
        other = f"ou troque o papel '{role}' no litsynth.toml"
        if state == "no-cli":
            add(f"modelo {role}", "fail", f"{spec} -> CLI não encontrado", f"{accounts.how_to_fix(provider, state)}; {other}")
        elif state == "no-login":
            add(f"modelo {role}", "fail", f"{spec} -> instalado, mas sem login", f"{accounts.how_to_fix(provider, state)}; {other}")
        else:
            note = "login conferido" if state == "ok" else "não consegui conferir o login (use --deep)"
            add(f"modelo {role}", "ok" if state == "ok" else "warn", f"{spec} -> {exe}; {note}", "litsynth doctor --deep")
        if exe and deep:  # consome uma chamada da assinatura
            try:
                t = time.time()
                with backends.no_pause():
                    r = backends.run(spec, [{"role": "user", "content": "Responda apenas: ok"}])
                add(f"modelo {role} (chamada real)", "ok", f"{r[:40]!r} em {time.time() - t:.1f}s")
            except Exception as e:  # noqa: BLE001
                add(f"modelo {role} (chamada real)", "fail", f"{type(e).__name__}: {str(e)[:300]}",
                    f"confira se a assinatura inclui o modelo e refaça o login: {accounts.LOGIN[provider]}")

    # broker de modelos (só é indispensável se algum papel usa modelo local)
    local = any(backends.parse(cfg["models"].get(r) or "")[0] == "local" for r in ("advisor", "candidate", "reviewer")
                if cfg["models"].get(r) != backends.NO_REVIEWER)
    base = os.environ.get("LLM_BASE_URL") or cfg["models"]["base_url"]
    ids: set[str] = set()
    try:
        t = time.time()
        r = httpx.get(f"{base}/models", timeout=6)
        data = r.json().get("data", [])
        for m in data:
            ids.add(m["id"])
            ids.update(m.get("aliases", []))
        add("broker de modelos", "ok" if r.status_code == 200 else "fail",
            f"{base} -> HTTP {r.status_code} em {time.time() - t:.1f}s; {len(data)} modelos; residentes: {[m['id'] for m in data if m.get('resident')]}")
        for role in ("advisor", "candidate", "reviewer", "browser"):
            provider, name, _ = backends.parse(cfg["models"].get(role) or "")
            if name and provider == "local" and name != backends.NO_REVIEWER:
                add(f"modelo {role}", "ok" if name in ids else "warn", f"{name} {'disponível' if name in ids else 'NÃO listado no broker'}",
                    "sem modelo local o download direto continua; baixe à mão o que faltar" if role == "browser"
                    else f"carregue o modelo no servidor ou troque '{role}' no litsynth.toml")
    except Exception as e:  # noqa: BLE001
        add("broker de modelos", "fail" if local else "warn", f"{base}: {type(e).__name__}: {e} "
            + ("(túnel SSH/serviço fora do ar?)" if local else
               "(opcional: só o agente de navegador usa; sem ele, o download direto continua)"),
            "suba o servidor de modelos em base_url ou use modelos hosted nos três papéis" if local else "nada a fazer")

    # embeddings
    from .embed import embed, headers
    emodel = os.environ.get("EMBED_MODEL") or cfg["embedding"]["model"]
    if emodel.startswith("builtin"):
        from . import embed_builtin
        try:
            where = embed_builtin.folder()
            if deep:  # baixa se preciso e carrega o modelo (lento e usa memória)
                t = time.time()
                dim = len(embed(["teste"])[0])
                add("embeddings", "ok", f"{emodel} (no próprio programa), dimensão {dim}, {time.time() - t:.1f}s, em {where}")
            elif embed_builtin.downloaded(emodel):
                add("embeddings", "ok", f"{emodel} (no próprio programa), modelo presente em {where}")
            else:
                add("embeddings", "warn", f"{emodel}: modelo ainda não baixado; vem na primeira indexação (ou doctor --deep) "
                                          f"para {where}", "nada a fazer agora; para baixar já: litsynth doctor --deep")
        except Exception as e:  # noqa: BLE001
            obs.error("doctor.embeddings", e, model=emodel)
            add("embeddings", "fail", f"{type(e).__name__}: {e}",
                "confira rede e espaço em disco; a pasta do modelo muda com LITSYNTH_MODELS")
    else:
        ebase = os.environ.get("EMBED_BASE_URL") or cfg["embedding"]["base_url"]
        try:
            t = time.time()
            r = httpx.post(f"{ebase}/embeddings", json={"model": emodel, "input": ["teste"]}, headers=headers(), timeout=60)
            dim = len(r.json()["data"][0]["embedding"]) if r.status_code == 200 else None
            add("embeddings", "ok" if dim else "fail", f"{emodel} -> HTTP {r.status_code}, dimensão {dim}, {time.time() - t:.1f}s"
                + ("" if dim else f"; corpo: {r.text[:200]}"), EMBED_HELP)
        except Exception as e:  # noqa: BLE001
            add("embeddings", "fail", f"{ebase}: {type(e).__name__}: {e}", EMBED_HELP)

    # Chrome / CDP
    cdp = os.environ.get("CHROME_CDP_URL") or cfg["browser"]["cdp_url"]
    try:
        v = httpx.get(f"{cdp}/json/version", timeout=3).json()
        pages = [t for t in httpx.get(f"{cdp}/json", timeout=3).json() if t.get("type") == "page"]
        add("Chrome (CDP)", "ok", f"{cdp}: {v.get('Browser')}; {len(pages)} aba(s)")
    except Exception as e:  # noqa: BLE001
        add("Chrome (CDP)", "warn", f"{cdp}: nenhum navegador aberto ({type(e).__name__})",
            "nada a fazer: o download de PDFs abre o navegador sozinho")
    try:
        from .tools.chrome import _find_chrome
        add("navegador instalado", "ok", _find_chrome())
    except RuntimeError as e:
        add("navegador instalado", "fail", str(e), '"$(uv tool dir)/litsynth/bin/playwright" install chromium')

    # proxy institucional (via encaminhador local; não consome cota de API)
    host, u, p = os.environ.get("PROXY_HOST"), os.environ.get("PROXY_USER"), os.environ.get("PROXY_PASS")
    if host and u and p:
        from .tools.proxy import AuthProxy
        port = AuthProxy(host, u, p).start()
        for target in ("ieeexplore.ieee.org:443", "dl.acm.org:443", "api.elsevier.com:443"):
            try:
                s = socket.create_connection(("127.0.0.1", port), timeout=15)
                s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
                line = s.recv(200).split(b"\r\n")[0].decode(errors="replace")
                s.close()
                add(f"proxy -> {target}", "ok" if " 200" in line else "fail", line)
            except Exception as e:  # noqa: BLE001
                add(f"proxy -> {target}", "fail", f"{type(e).__name__}: {e}")
    else:
        add("proxy institucional", "warn", "PROXY_HOST/PROXY_USER/PROXY_PASS incompletos (necessário para IEEE/ACM e Scopus fora da rede da instituição)",
            "só fora da rede da instituição: preencha as três em ~/.config/litsynth/env")

    # disco
    du = shutil.disk_usage(root)
    pdfs = list((root / "pdfs").glob("*.pdf")) if (root / "pdfs").exists() else []
    add("disco", "ok" if du.free > 2e9 else "warn", f"{du.free / 1e9:.1f} GB livres; {len(pdfs)} PDFs ({sum(f.stat().st_size for f in pdfs) / 1e6:.0f} MB)",
        "libere espaço antes de baixar PDFs e modelos")

    if deep:  # consome 1 requisição de cada API
        from .tools.search import scopus, semanticscholar
        probe = {"doi": "10.1109/CVPR.2016.90", "arxiv_id": None, "title": "Deep Residual Learning for Image Recognition"}
        for name, fn in (("Scopus", scopus.lookup), ("Semantic Scholar", semanticscholar.lookup)):
            try:
                r = fn(probe, root / "cache")
                add(f"{name} (consulta real)", "ok" if r.get("found") else "warn", str({k: r.get(k) for k in ("found", "title", "year", "citations")}))
            except Exception as e:  # noqa: BLE001
                add(f"{name} (consulta real)", "fail", f"{type(e).__name__}: {str(e)[:200]}")

    # falhas recentes
    errs = [e for e in obs.read_events(500) if e.get("kind") == "error"]
    add("erros recentes", "ok" if not errs else "warn", fix="se algo falhou, rode litsynth debug", detail=f"{len(errs)} evento(s) de erro nos últimos registros"
        + (f"; mais recente: {errs[-1].get('where')} {errs[-1].get('type')}: {str(errs[-1].get('message'))[:120]}" if errs else ""))
    return res


def render(res: list[dict]) -> str:
    icon = {"ok": "OK  ", "warn": "AVISO", "fail": "FALHA"}
    lines = [f"[{icon[r['status']]}] {r['name']}: {r['detail']}" + (f"\n        -> {r['fix']}" if r.get("fix") else "") for r in res]
    bad = sum(r["status"] == "fail" for r in res)
    lines.append(f"\n{bad} item(ns) com FALHA: siga as indicações em '->' e rode de novo." if bad else "\nNenhuma falha.")
    return "\n".join(lines)
