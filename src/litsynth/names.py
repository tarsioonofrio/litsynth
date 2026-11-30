"""Nomes de arquivos, pastas e variáveis. A ferramenta se chamava lit-review: projetos e máquinas de antes continuam valendo.

Regra única: usa o nome novo; se ele não existe e o antigo existe, usa o antigo, sem renomear nada de ninguém.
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
    """LITSYNTH_<sufixo>, ou a variável do nome antigo."""
    env = os.environ if env is None else env
    return env.get(f"LITSYNTH_{suffix}") or env.get(f"LIT_REVIEW_{suffix}")


def global_env(env=None) -> Path:
    """O arquivo de credenciais da máquina."""
    if given := getenv("ENV", env):
        return Path(given).expanduser()
    return _either(Path("~/.config/litsynth/env").expanduser(), Path(f"~/.config/{OLD}/env").expanduser())


def data_dir() -> Path:
    """Modelos baixados e perfil do navegador (com os logins): reaproveita a pasta antiga."""
    return _either(Path("~/.local/share/litsynth").expanduser(), Path(f"~/.local/share/{OLD}").expanduser())
