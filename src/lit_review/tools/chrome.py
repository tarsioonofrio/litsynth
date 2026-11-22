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


def start(port: int = 9222, profile: Path | None = None, proxy: str | None = None,
          start_url: str = "about:blank") -> subprocess.Popen:
    exe = next((p for c in ("chromium", "chromium-browser", "google-chrome-stable") if (p := shutil.which(c))), None)
    if not exe:
        raise RuntimeError("Chromium/Chrome não encontrado")
    profile = profile or Path.home() / ".local/share/lit-review/chrome-profile"
    profile.mkdir(parents=True, exist_ok=True)
    args = [exe, f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
            "--no-first-run", "--no-default-browser-check"]
    user, pw = os.environ.get("PROXY_USER"), os.environ.get("PROXY_PASS")
    if proxy and user and pw:
        port_local = AuthProxy(proxy, user, pw).start()
        args += [f"--proxy-server=http://127.0.0.1:{port_local}", f"--proxy-bypass-list={BYPASS}"]
    return subprocess.Popen(args + [start_url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
