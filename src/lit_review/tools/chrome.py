"""Lança um Chromium dedicado (perfil próprio) com porta CDP e, opcionalmente, proxy institucional.

Credenciais do proxy vêm do ambiente (PROXY_USER/PROXY_PASS) e ficam só na memória de um encaminhador
local (tools/proxy.py); nada de extensão no navegador (o Cloudflare estranha). Nunca são impressas.
"""
import os
import shutil
import subprocess
from pathlib import Path

from .proxy import AuthProxy

BYPASS = "localhost;127.0.0.1;challenges.cloudflare.com;*.amazonaws.com;*.cloudfront.net;*.akamaized.net;*.awswaf.com"


def _find_chrome() -> str:
    """LIT_REVIEW_CHROME, depois chromium/chrome no PATH, depois o Chromium do Playwright."""
    env = os.environ.get("LIT_REVIEW_CHROME")
    if env and Path(env).exists():
        return env
    for c in ("chromium", "chromium-browser", "google-chrome-stable"):
        if p := shutil.which(c):
            return p
    roots = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH"), str(Path.home() / ".cache/ms-playwright")]
    for r in filter(None, roots):
        hits = sorted(Path(r).glob("chromium-*/chrome-linux*/chrome"))
        if hits:
            return str(hits[-1])
    raise RuntimeError("Chromium/Chrome não encontrado (instale com o playwright, ver Instalação no README, ou defina LIT_REVIEW_CHROME)")


def start(port: int = 9222, profile: Path | None = None, proxy: str | None = None,
          start_url: str = "about:blank") -> subprocess.Popen:
    exe = _find_chrome()
    profile = profile or Path.home() / ".local/share/lit-review/chrome-profile"
    profile.mkdir(parents=True, exist_ok=True)
    args = [exe, f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
            "--no-first-run", "--no-default-browser-check"]
    user, pw = os.environ.get("PROXY_USER"), os.environ.get("PROXY_PASS")
    if proxy and user and pw:
        port_local = AuthProxy(proxy, user, pw).start()
        args += [f"--proxy-server=http://127.0.0.1:{port_local}", f"--proxy-bypass-list={BYPASS}"]
    disp = os.environ.get("DISPLAY", "")
    local = disp.startswith(":")  # ":0" = tela local; "localhost:10.0" = X por ssh (abriria janela no notebook)
    if os.environ.get("LIT_REVIEW_HEADLESS"):
        args.insert(1, "--headless=new")
    elif not local:
        if xvfb := shutil.which("xvfb-run"):
            args = [xvfb, "-a"] + args
        else:
            args.insert(1, "--headless=new")
    log = Path.home() / ".local/share/lit-review/chrome-stderr.log"  # guarda o motivo de uma queda
    log.parent.mkdir(parents=True, exist_ok=True)
    if log.exists():
        log.replace(log.with_suffix(".log.1"))
    with log.open("wb") as err:
        return subprocess.Popen(args + [start_url], stdout=subprocess.DEVNULL, stderr=err)


def ensure(cdp_url: str = "http://localhost:9222", proxy: str | None = None, wait_s: float = 20) -> bool:
    """Garante um Chromium com CDP em cdp_url (só local); sobe um se não houver. True se ficou disponível."""
    import time
    from urllib.parse import urlparse

    import httpx

    def up() -> bool:
        try:
            return httpx.get(cdp_url.rstrip("/") + "/json/version", timeout=2).status_code == 200
        except Exception:
            return False

    u = urlparse(cdp_url)
    if up():
        return True
    if u.hostname not in ("localhost", "127.0.0.1"):
        return False
    # processo separado e desacoplado: o encaminhador do proxy mora nele e precisa sobreviver ao comando atual
    import sys
    cmd = [sys.executable, "-c", "import sys; from lit_review.cli import main; sys.argv=['lit-review']+sys.argv[1:]; main()",
           "browser", "start", "--port", str(u.port or 9222)]
    if proxy:
        cmd += ["--proxy", proxy]
    log = Path.home() / ".local/share/lit-review/chrome.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    subprocess.Popen(cmd, stdout=open(log, "ab"), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    t0 = time.time()
    while time.time() - t0 < wait_s:
        if up():
            return True
        time.sleep(0.5)
    return False
