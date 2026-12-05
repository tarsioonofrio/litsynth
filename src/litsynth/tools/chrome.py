"""Launches a dedicated Chromium (own profile) with a CDP port and, optionally, an institutional proxy.

Proxy credentials come from the environment (PROXY_USER/PROXY_PASS) and stay only in the memory of a local
forwarder (tools/proxy.py); no browser extension (Cloudflare distrusts it). They are never printed.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .. import names
from .proxy import AuthProxy

# executable inside Playwright's browser folder (Linux; macOS on Apple Silicon and Intel, current and older layout)
PLAYWRIGHT_CHROME = ("chromium-*/chrome-linux*/chrome",
                     "chromium-*/chrome-mac*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
                     "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium")
MAC_APPS = ("Google Chrome.app/Contents/MacOS/Google Chrome", "Chromium.app/Contents/MacOS/Chromium")
BYPASS = "localhost;127.0.0.1;challenges.cloudflare.com;*.amazonaws.com;*.cloudfront.net;*.akamaized.net;*.awswaf.com"


def _find_chrome() -> str:
    """LITSYNTH_CHROME, then chromium/chrome in the PATH, then Playwright's Chromium."""
    env = names.getenv("CHROME")
    if env and Path(env).exists():
        return env
    for c in ("chromium", "chromium-browser", "google-chrome-stable"):
        if p := shutil.which(c):
            return p
    roots = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH"), str(Path.home() / ".cache/ms-playwright"),
             str(Path.home() / "Library/Caches/ms-playwright")]
    for r in filter(None, roots):
        hits = sorted(hit for pattern in PLAYWRIGHT_CHROME for hit in Path(r).glob(pattern))
        if hits:
            return str(hits[-1])
    if sys.platform == "darwin":  # browsers installed as applications are not in the PATH
        for folder in (Path("/Applications"), Path.home() / "Applications"):
            for app in MAC_APPS:
                if (folder / app).is_file():
                    return str(folder / app)
    raise RuntimeError("Chromium/Chrome not found (install it with playwright, see Installation in the README, or set LITSYNTH_CHROME)")


def start(port: int = 9222, profile: Path | None = None, proxy: str | None = None,
          start_url: str = "about:blank") -> subprocess.Popen:
    exe = _find_chrome()
    profile = profile or names.data_dir() / "chrome-profile"
    profile.mkdir(parents=True, exist_ok=True)
    args = [exe, f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
            "--no-first-run", "--no-default-browser-check"]
    if names.getenv("NO_SANDBOX"):  # set by the container image, where Chromium cannot create its sandbox
        args.append("--no-sandbox")
    user, pw = os.environ.get("PROXY_USER"), os.environ.get("PROXY_PASS")
    if proxy and user and pw:
        port_local = AuthProxy(proxy, user, pw).start()
        args += [f"--proxy-server=http://127.0.0.1:{port_local}", f"--proxy-bypass-list={BYPASS}"]
    disp = os.environ.get("DISPLAY", "")
    local = disp.startswith(":")  # ":0" = local screen; "localhost:10.0" = X over ssh (would open a window on the laptop)
    if sys.platform == "darwin":  # macOS has no DISPLAY: there is a screen unless the session came through ssh
        local = not os.environ.get("SSH_CONNECTION")
    if names.getenv("HEADLESS"):
        args.insert(1, "--headless=new")
    elif not local:
        if xvfb := shutil.which("xvfb-run"):
            args = [xvfb, "-a"] + args
        else:
            args.insert(1, "--headless=new")
    log = names.data_dir() / "chrome-stderr.log"  # keeps the reason of a crash
    log.parent.mkdir(parents=True, exist_ok=True)
    if log.exists():
        log.replace(log.with_suffix(".log.1"))
    with log.open("wb") as err:
        return subprocess.Popen(args + [start_url], stdout=subprocess.DEVNULL, stderr=err)


def ensure(cdp_url: str = "http://localhost:9222", proxy: str | None = None, wait_s: float = 20) -> bool:
    """Ensures a Chromium with CDP at cdp_url (local only); starts one if there is none. True if it became available."""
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
    # separate, detached process: the proxy forwarder lives in it and must survive the current command
    import sys
    cmd = [sys.executable, "-c", "import sys; from litsynth.cli import main; sys.argv=['litsynth']+sys.argv[1:]; main()",
           "browser", "start", "--port", str(u.port or 9222)]
    if proxy:
        cmd += ["--proxy", proxy]
    log = names.data_dir() / "chrome.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    subprocess.Popen(cmd, stdout=open(log, "ab"), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    t0 = time.time()
    while time.time() - t0 < wait_s:
        if up():
            return True
        time.sleep(0.5)
    return False
