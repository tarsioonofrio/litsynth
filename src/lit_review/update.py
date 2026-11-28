"""`lit-review update`: atualiza a instalação editável por git (somente avanço direto) e reinstala se as dependências mudaram."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

from dotenv import dotenv_values

from . import __version__, obs

DEPENDENCY_FILES = ("pyproject.toml", "uv.lock")


def repo() -> Path | None:
    d = Path(__file__).resolve().parents[2]
    return d if (d / ".git").exists() else None


def _git(root: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=180)
    if r.returncode:
        obs.event("update_git_failed", args=list(args), code=r.returncode, stderr=r.stderr[-1500:])
        raise SystemExit(f"lit-review: git {' '.join(args)} falhou: {r.stderr.strip()[-600:]}")
    return r.stdout.strip()


def version() -> str:
    """Versão e commit, para saber quem está rodando o quê."""
    root = repo()
    if not root:
        return __version__
    try:
        r = subprocess.run(["git", "-C", str(root), "describe", "--tags", "--always", "--dirty"], capture_output=True, text=True,
                           timeout=10)
        return f"{__version__} ({r.stdout.strip()})" if r.returncode == 0 else __version__
    except (OSError, subprocess.TimeoutExpired) as e:
        obs.error("update.version", e)
        return __version__


def reinstall(root: Path, say=print, run=subprocess.run) -> bool:
    env = dict(os.environ)
    glob = Path(env.get("LIT_REVIEW_ENV") or "~/.config/lit-review/env").expanduser()
    if glob.exists():  # UV_CACHE_DIR / UV_LINK_MODE para home em disco de rede
        env.update({k: v for k, v in dotenv_values(glob).items() if v and k.startswith("UV_")})
    prefix = Path(sys.prefix)
    if (prefix / "uv-receipt.toml").exists():  # reinstala no mesmo lugar, mesmo fora da pasta padrão do uv
        env["UV_TOOL_DIR"] = str(prefix.parent)
    uv = shutil.which("uv") or str(Path("~/.local/bin/uv").expanduser())
    command = [uv, "tool", "install", "--editable", "--reinstall", str(root)]
    try:
        ok = run(command, env=env, check=False).returncode == 0
    except OSError as e:
        obs.error("update.reinstall", e)
        ok = False
    if not ok:
        say(f"A reinstalação falhou. Rode à mão: {' '.join(command[:-1])} {root}")
    return ok


def update(check_only: bool = False, say=print, run=subprocess.run) -> int:
    root = repo()
    if not root:
        say("Esta instalação não veio de um clone git; atualize pelo mesmo meio usado para instalar.")
        return 1
    say(f"Instalado: {version()} em {root}")
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    _git(root, "fetch", "--tags", "--quiet")
    upstream = f"origin/{branch}"
    news = _git(root, "log", "--oneline", f"HEAD..{upstream}")
    if not news:
        say("Já está atualizado.")
        return 0
    say(f"Novidades em {upstream}:\n  " + news.replace("\n", "\n  "))
    if check_only:
        return 0
    if _git(root, "status", "--porcelain", "--untracked-files=no"):
        say("Há mudanças locais não salvas no código; não atualizei. Veja com: git status")
        return 1
    before = _git(root, "rev-parse", "HEAD")
    _git(root, "merge", "--ff-only", "--quiet", upstream)
    changed = _git(root, "diff", "--name-only", before, "HEAD").splitlines()
    if set(changed) & set(DEPENDENCY_FILES):
        say("As dependências mudaram; reinstalando...")
        if not reinstall(root, say, run):
            return 1
    say(f"Atualizado para {version()}. Feche e reabra qualquer `lit-review chat` ou `lit-review auto` em andamento.")
    return 0
