"""Names of files, folders and variables. The tool was called lit-review: earlier projects and machines keep working.

Single rule: use the new name; if it does not exist and the old one does, use the old one, without renaming anyone's anything.
"""
import os
from pathlib import Path

OLD = "lit-review"


def _either(new: Path, old: Path) -> Path:
    return old if not new.exists() and old.exists() else new


def config(root: Path) -> Path:
    return _either(root / "litsynth.toml", root / f"{OLD}.toml")


def database(root: Path) -> Path:
    new, old = root / "litsynth.db", root / f"{OLD}.db"
    if not new.exists() and (old.exists() or config(root).name == f"{OLD}.toml"):
        return old
    return new


def getenv(suffix: str, env=None) -> str | None:
    """LITSYNTH_<suffix>, or the variable with the old name."""
    env = os.environ if env is None else env
    return env.get(f"LITSYNTH_{suffix}") or env.get(f"LIT_REVIEW_{suffix}")


def global_env(env=None) -> Path:
    """The machine's credentials file."""
    if given := getenv("ENV", env):
        return Path(given).expanduser()
    return _either(Path("~/.config/litsynth/env").expanduser(), Path(f"~/.config/{OLD}/env").expanduser())


def data_dir() -> Path:
    """Downloaded models and browser profile (with the logins): reuses the old folder."""
    return _either(Path("~/.local/share/litsynth").expanduser(), Path(f"~/.local/share/{OLD}").expanduser())
