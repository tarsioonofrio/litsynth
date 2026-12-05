"""`litsynth doctor`: diagnoses environment, database, model broker, embeddings, Chrome/CDP and proxy."""
import importlib.metadata as md
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

import httpx

from . import __version__, names, obs

ENV_NAMES = ["ELSEVIER_API_KEY", "SEMANTIC_SCHOLAR_API_KEY", "OPENALEX_API_KEY", "IEEE_API_KEY", "PROXY_USER", "PROXY_PASS", "PROXY_HOST", "OPENALEX_EMAIL"]
ENV_HELP = {
    "ELSEVIER_API_KEY": "optional: without it there is no Scopus; key at https://dev.elsevier.com, in the file ~/.config/litsynth/env",
    "SEMANTIC_SCHOLAR_API_KEY": "optional: fewer rate-limit refusals (verification and snowballing)",
    "OPENALEX_API_KEY": "recommended: without it OpenAlex refuses queries with more than 200 results (litsynth setup asks for it)",
    "PROXY_USER": "only outside the institution's network", "PROXY_PASS": "only outside the institution's network",
    "PROXY_HOST": "only outside the institution's network (format host:port)",
    "IEEE_API_KEY": "optional: IEEE Xplore searches through its Metadata API; key at https://developer.ieee.org",
    "OPENALEX_EMAIL": "optional",
}
EMBED_HELP = 'check base_url/model/key in [embedding], or use model = "builtin:bge-m3-int8"'


def git_rev() -> str:
    if names.getenv("CONTAINER") and (build := names.getenv("BUILD")):  # the image has no git clone
        return build
    try:
        d = Path(__file__).resolve().parent
        out = subprocess.run(["git", "-C", str(d), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=5)
        dirty = subprocess.run(["git", "-C", str(d), "status", "--porcelain"], capture_output=True, text=True, timeout=5).stdout.strip()
        return (out.stdout.strip() or "?") + (" (local changes)" if dirty else "")
    except Exception:  # noqa: BLE001
        return "?"


def _ver(pkg: str) -> str:
    try:
        return md.version(pkg)
    except md.PackageNotFoundError:
        return "not installed"


def run(root: Path | None, cfg: dict | None, deep: bool = False) -> list[dict]:
    res: list[dict] = []

    def add(name: str, status: str, detail: str = "", fix: str = "") -> None:
        res.append({"name": name, "status": status, "detail": detail, "fix": "" if status == "ok" else fix})

    add("versions", "ok", f"litsynth {__version__} git {git_rev()}; python {os.sys.version.split()[0]}; browser-use {_ver('browser-use')}; "
        f"playwright {_ver('playwright')}; httpx {_ver('httpx')}; pymupdf {_ver('pymupdf')}")
    if not root or not cfg:
        add("project", "fail", "no litsynth.toml found from the current directory",
            "go into a project folder or create one with: litsynth init")
        return res
    add("project", "ok", f"{cfg.get('name')} in {root}")
    for n in ENV_NAMES:
        v = os.environ.get(n)
        add(f"env {n}", "ok" if v else "warn", f"set ({len(v)} characters)" if v else "not set", ENV_HELP.get(n, ""))

    # database
    try:
        from .db import connect
        con = connect(names.database(root))
        ic = con.execute("PRAGMA integrity_check").fetchone()[0]
        tabs = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        counts = {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in tabs}
        add("database", "ok" if ic == "ok" else "fail", f"integrity_check={ic}; {counts}")
    except Exception as e:  # noqa: BLE001
        add("database", "fail", f"{type(e).__name__}: {e}", "run litsynth debug and send the generated file")

    # CLIs of the hosted models
    from . import accounts, backends
    states: dict[str, str] = {}
    for role in ("advisor", "candidate", "reviewer"):
        spec = cfg["models"].get(role) or ""
        provider, name, effort = backends.parse(spec)
        if spec == backends.NO_REVIEWER:
            add(f"model {role}", "ok", "no reviewer: each article is assessed by one model; the Advisor checks the quotes")
            continue
        if provider == "local":
            continue
        if api := backends.api_providers().get(provider):
            ready = accounts.status(provider) == "ok"
            limits = f"{api['rpm']:g}/min, {api['rpd']}/day (0 = not set); full text {'allowed' if api['fulltext'] else 'NOT sent'}"
            add(f"model {role}", "ok" if ready else "fail", f"{spec} -> {api['base_url']}; {limits}",
                "" if ready else f"set {api['key_env']} (litsynth setup, or the .env of the project)")
            if ready and deep:  # uses one request of the provider
                try:
                    with backends.no_pause(), backends.metadata_only():
                        r = backends.run(spec, [{"role": "user", "content": "Answer only: ok"}])
                    add(f"model {role} (real call)", "ok", repr(r[:40]))
                except Exception as e:  # noqa: BLE001
                    add(f"model {role} (real call)", "fail", f"{type(e).__name__}: {str(e)[:300]}", "check the key and the model id")
            continue
        if provider not in states:
            states[provider] = accounts.status(provider)
        state, exe = states[provider], backends.find_cli(provider)
        other = f"or change the role '{role}' in litsynth.toml"
        if state == "no-cli":
            add(f"model {role}", "fail", f"{spec} -> CLI not found", f"{accounts.how_to_fix(provider, state)}; {other}")
        elif state == "no-login":
            add(f"model {role}", "fail", f"{spec} -> installed, but not logged in", f"{accounts.how_to_fix(provider, state)}; {other}")
        else:
            note = "login checked" if state == "ok" else "could not check the login (use --deep)"
            add(f"model {role}", "ok" if state == "ok" else "warn", f"{spec} -> {exe}; {note}", "litsynth doctor --deep")
        if exe and deep:  # uses one subscription call
            try:
                t = time.time()
                with backends.no_pause():
                    r = backends.run(spec, [{"role": "user", "content": "Answer only: ok"}])
                add(f"model {role} (real call)", "ok", f"{r[:40]!r} in {time.time() - t:.1f}s")
            except Exception as e:  # noqa: BLE001
                add(f"model {role} (real call)", "fail", f"{type(e).__name__}: {str(e)[:300]}",
                    f"check that the subscription includes the model and log in again: {accounts.LOGIN[provider]}")

    # model broker (only essential if some role uses a local model)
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
        add("model broker", "ok" if r.status_code == 200 else "fail",
            f"{base} -> HTTP {r.status_code} in {time.time() - t:.1f}s; {len(data)} models; resident: {[m['id'] for m in data if m.get('resident')]}")
        for role in ("advisor", "candidate", "reviewer", "browser"):
            provider, name, _ = backends.parse(cfg["models"].get(role) or "")
            if name and provider == "local" and name != backends.NO_REVIEWER:
                add(f"model {role}", "ok" if name in ids else "warn", f"{name} {'available' if name in ids else 'NOT listed in the broker'}",
                    "without a local model direct download keeps working; download by hand what is missing" if role == "browser"
                    else f"load the model in the server or change '{role}' in litsynth.toml")
    except Exception as e:  # noqa: BLE001
        add("model broker", "fail" if local else "warn", f"{base}: {type(e).__name__}: {e} "
            + ("(SSH tunnel/service down?)" if local else
               "(optional: only the browser agent uses it; without it, direct download keeps working)"),
            "start the model server at base_url or use hosted models in the three roles" if local else "nothing to do")

    # embeddings
    from .embed import embed, headers
    emodel = os.environ.get("EMBED_MODEL") or cfg["embedding"]["model"]
    if emodel.startswith("builtin"):
        from . import embed_builtin
        try:
            where = embed_builtin.folder()
            if deep:  # downloads if needed and loads the model (slow and uses memory)
                t = time.time()
                dim = len(embed(["test"])[0])
                add("embeddings", "ok", f"{emodel} (built in), dimension {dim}, {time.time() - t:.1f}s, in {where}")
            elif embed_builtin.downloaded(emodel):
                add("embeddings", "ok", f"{emodel} (built in), model present in {where}")
            else:
                add("embeddings", "warn", f"{emodel}: model not downloaded yet; it comes on the first indexing (or doctor --deep) "
                                          f"to {where}", "nothing to do now; to download right away: litsynth doctor --deep")
        except Exception as e:  # noqa: BLE001
            obs.error("doctor.embeddings", e, model=emodel)
            add("embeddings", "fail", f"{type(e).__name__}: {e}",
                "check the network and disk space; the model folder is changed with LITSYNTH_MODELS")
    else:
        ebase = os.environ.get("EMBED_BASE_URL") or cfg["embedding"]["base_url"]
        try:
            t = time.time()
            r = httpx.post(f"{ebase}/embeddings", json={"model": emodel, "input": ["test"]}, headers=headers(), timeout=60)
            dim = len(r.json()["data"][0]["embedding"]) if r.status_code == 200 else None
            add("embeddings", "ok" if dim else "fail", f"{emodel} -> HTTP {r.status_code}, dimension {dim}, {time.time() - t:.1f}s"
                + ("" if dim else f"; body: {r.text[:200]}"), EMBED_HELP)
        except Exception as e:  # noqa: BLE001
            add("embeddings", "fail", f"{ebase}: {type(e).__name__}: {e}", EMBED_HELP)

    # Chrome / CDP
    cdp = os.environ.get("CHROME_CDP_URL") or cfg["browser"]["cdp_url"]
    try:
        v = httpx.get(f"{cdp}/json/version", timeout=3).json()
        pages = [t for t in httpx.get(f"{cdp}/json", timeout=3).json() if t.get("type") == "page"]
        add("Chrome (CDP)", "ok", f"{cdp}: {v.get('Browser')}; {len(pages)} tab(s)")
    except Exception as e:  # noqa: BLE001
        add("Chrome (CDP)", "warn", f"{cdp}: no browser open ({type(e).__name__})",
            "nothing to do: the PDF download opens the browser by itself")
    try:
        from .tools.chrome import _find_chrome
        add("browser installed", "ok", _find_chrome())
    except RuntimeError as e:
        add("browser installed", "fail", str(e), '"$(uv tool dir)/litsynth/bin/playwright" install chromium')

    # institution proxy (through a local forwarder; spends no API quota)
    host, u, p = os.environ.get("PROXY_HOST"), os.environ.get("PROXY_USER"), os.environ.get("PROXY_PASS")
    from .tools import proxy_find
    if host and not proxy_find.address(host):
        add("institution proxy", "fail", "PROXY_HOST is not in the form host:port",
            "run litsynth setup: it finds the address from the instructions or the .pac file of your institution")
    elif host and u and p:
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
        add("institution proxy", "warn", "PROXY_HOST/PROXY_USER/PROXY_PASS incomplete (needed for IEEE/ACM and Scopus outside the institution's network)",
            "only outside the institution's network: fill in the three in ~/.config/litsynth/env")

    # disk
    du = shutil.disk_usage(root)
    pdfs = list((root / "pdfs").glob("*.pdf")) if (root / "pdfs").exists() else []
    add("disk", "ok" if du.free > 2e9 else "warn", f"{du.free / 1e9:.1f} GB free; {len(pdfs)} PDFs ({sum(f.stat().st_size for f in pdfs) / 1e6:.0f} MB)",
        "free some space before downloading PDFs and models")

    if deep:  # uses 1 request of each API
        from .tools.search import scopus, semanticscholar
        probe = {"doi": "10.1109/CVPR.2016.90", "arxiv_id": None, "title": "Deep Residual Learning for Image Recognition"}
        for name, fn in (("Scopus", scopus.lookup), ("Semantic Scholar", semanticscholar.lookup)):
            try:
                r = fn(probe, root / "cache")
                add(f"{name} (real query)", "ok" if r.get("found") else "warn", str({k: r.get(k) for k in ("found", "title", "year", "citations")}))
            except Exception as e:  # noqa: BLE001
                add(f"{name} (real query)", "fail", f"{type(e).__name__}: {str(e)[:200]}")

    # recent failures
    errs = [e for e in obs.read_events(500) if e.get("kind") == "error"]
    add("recent errors", "ok" if not errs else "warn", fix="if something failed, run litsynth debug", detail=f"{len(errs)} error event(s) in the latest records"
        + (f"; most recent: {errs[-1].get('where')} {errs[-1].get('type')}: {str(errs[-1].get('message'))[:120]}" if errs else ""))
    return res


def render(res: list[dict]) -> str:
    icon = {"ok": "OK  ", "warn": "WARN", "fail": "FAIL"}
    lines = [f"[{icon[r['status']]}] {r['name']}: {r['detail']}" + (f"\n        -> {r['fix']}" if r.get("fix") else "") for r in res]
    bad = sum(r["status"] == "fail" for r in res)
    lines.append(f"\n{bad} item(s) with FAIL: follow the instructions after '->' and run it again." if bad else "\nNo failures.")
    return "\n".join(lines)
