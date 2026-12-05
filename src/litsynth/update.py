"""`litsynth update`: updates the editable installation through git (fast-forward only) and reinstalls if dependencies changed."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

from dotenv import dotenv_values

from . import __version__, names, obs

DEPENDENCY_FILES = ("pyproject.toml", "uv.lock")


def repo() -> Path | None:
    d = Path(__file__).resolve().parents[2]
    return d if (d / ".git").exists() else None


def _git(root: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=180)
    if r.returncode:
        obs.event("update_git_failed", args=list(args), code=r.returncode, stderr=r.stderr[-1500:])
        raise SystemExit(f"litsynth: git {' '.join(args)} failed: {r.stderr.strip()[-600:]}")
    return r.stdout.strip()


def version() -> str:
    """Version and commit, to know who is running what."""
    root = repo()
    if not root:
        build = names.getenv("BUILD")
        return f"{__version__} (container, {build})" if names.getenv("CONTAINER") and build else __version__
    try:
        r = subprocess.run(["git", "-C", str(root), "describe", "--tags", "--always", "--dirty"], capture_output=True, text=True,
                           timeout=10)
        return f"{__version__} ({r.stdout.strip()})" if r.returncode == 0 else __version__
    except (OSError, subprocess.TimeoutExpired) as e:
        obs.error("update.version", e)
        return __version__


def reinstall(root: Path, say=print, run=subprocess.run) -> bool:
    env = dict(os.environ)
    glob = names.global_env(env)
    if glob.exists():  # UV_CACHE_DIR / UV_LINK_MODE for a home on a network disk
        env.update({k: v for k, v in dotenv_values(glob).items() if v and k.startswith("UV_")})
    prefix = Path(sys.prefix)
    if (prefix / "uv-receipt.toml").exists():  # reinstalls in the same place, even outside uv's default folder
        env["UV_TOOL_DIR"] = str(prefix.parent)
    uv = shutil.which("uv") or str(Path("~/.local/bin/uv").expanduser())
    command = [uv, "tool", "install", "--editable", "--reinstall", str(root)]
    try:
        ok = run(command, env=env, check=False).returncode == 0
    except OSError as e:
        obs.error("update.reinstall", e)
        ok = False
    if not ok:
        say(f"Reinstall failed. Run it by hand: {' '.join(command[:-1])} {root}")
    return ok


def update(check_only: bool = False, say=print, run=subprocess.run) -> int:
    root = repo()
    if names.getenv("CONTAINER"):
        say("This is the container image. Update on your machine, in the folder of the code: git pull && container/litsynth.sh build")
        return 1
    if not root:
        say("This installation did not come from a git clone; update it the same way you installed it.")
        return 1
    say(f"Installed: {version()} at {root}")
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    _git(root, "fetch", "--tags", "--quiet")
    upstream = f"origin/{branch}"
    news = _git(root, "log", "--oneline", f"HEAD..{upstream}")
    if not news:
        say("Already up to date.")
        return 0
    say(f"News in {upstream}:\n  " + news.replace("\n", "\n  "))
    if check_only:
        return 0
    if _git(root, "status", "--porcelain", "--untracked-files=no"):
        say("There are uncommitted local changes in the code; I did not update. See them with: git status")
        return 1
    before = _git(root, "rev-parse", "HEAD")
    _git(root, "merge", "--ff-only", "--quiet", upstream)
    changed = _git(root, "diff", "--name-only", before, "HEAD").splitlines()
    if set(changed) & set(DEPENDENCY_FILES):
        say("Dependencies changed; reinstalling...")
        if not reinstall(root, say, run):
            return 1
    say(f"Updated to {version()}. Close and reopen any running `litsynth chat` or `litsynth auto`.")
    return 0
