"""Lança um Chromium dedicado (perfil próprio) com porta CDP e, opcionalmente, proxy institucional.

Credenciais do proxy vêm do ambiente (PROXY_USER/PROXY_PASS) e só são escritas numa extensão
temporária (0700), removida ao sair. Nunca são impressas.
"""
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

PAC = ("function FindProxyForURL(url, host) {"
       "if (host.includes('awswaf.com')||host.includes('amazonaws.com')||host.includes('cloudfront.net')"
       "||host.includes('akamai')) return 'DIRECT'; return 'PROXY %s';}")


def _ext(proxy: str, user: str, password: str) -> Path:
    d = Path(tempfile.mkdtemp(prefix="lr_ext_"))
    d.chmod(0o700)
    (d / "manifest.json").write_text(json.dumps({
        "version": "1.0.0", "manifest_version": 3, "name": "ProxyAuth",
        "permissions": ["proxy", "webRequest", "webRequestAuthProvider"],
        "host_permissions": ["<all_urls>"], "background": {"service_worker": "background.js"}}))
    js = ("chrome.proxy.settings.set({value:{mode:'pac_script',pacScript:{data:%s}},scope:'regular'});"
          "chrome.webRequest.onAuthRequired.addListener((d,cb)=>{if(d.isProxy){cb({authCredentials:{username:%s,password:%s}});}"
          "else{cb({});}},{urls:['<all_urls>']},['asyncBlocking']);") % (
        json.dumps(PAC % proxy), json.dumps(user), json.dumps(password))
    (d / "background.js").write_text(js)
    return d


def start(port: int = 9222, profile: Path | None = None, proxy: str | None = None,
          start_url: str = "about:blank") -> subprocess.Popen:
    exe = next((p for c in ("chromium", "chromium-browser", "google-chrome-stable") if (p := shutil.which(c))), None)
    if not exe:
        raise RuntimeError("Chromium/Chrome não encontrado")
    profile = profile or Path.home() / ".local/share/litreview/chrome-profile"
    profile.mkdir(parents=True, exist_ok=True)
    args = [exe, f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
            "--no-first-run", "--no-default-browser-check"]
    ext = None
    user, pw = os.environ.get("PROXY_USER"), os.environ.get("PROXY_PASS")
    if proxy and user and pw:
        ext = _ext(proxy, user, pw)
        args.append(f"--load-extension={ext}")
    proc = subprocess.Popen(args + [start_url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    proc._lr_ext = ext  # type: ignore[attr-defined]
    return proc
