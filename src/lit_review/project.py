"""Um projeto é uma pasta com lit-review.toml. `lit-review init` cria a estrutura."""
import os
import shutil
import tomllib
from pathlib import Path

from dotenv import load_dotenv

from .db import connect

CONFIG = """# lit-review — configuração do projeto
name = "{name}"

[models]            # todos open-weight, via endpoint OpenAI-compatível
base_url = "http://localhost:11435/v1"
advisor = "qwen3.8-27b"
candidate = "qwen3.8-27b"
reviewer = "gemma4-26b-a4b"
synth = "openscholar-8b"
browser = "qwen3.8-27b"   # modelo que conduz o agente de navegador (browser-use)
browser_vision = false   # true só se o modelo aceitar imagens

[embedding]
base_url = "http://localhost:11435/v1"
model = "bge-m3"
reranker = "OpenScholar_Reranker"

[env]
files = []        # outros .env a carregar sem copiar segredos, ex.: ["~/phd/research/.env"]

[network]
proxy = ""        # ex.: "proxy.exemplo.edu:3128" (Scopus e navegador; credenciais em PROXY_USER/PROXY_PASS no .env)

[browser]
cdp_url = "http://localhost:9222"
max_steps = 10
min_interval_s = 3.0
"""

PLAN = "# Plano de pesquisa\n\n(O Advisor preenche e você aprova antes de qualquer busca.)\n"


def find_root(start: Path | None = None) -> Path | None:
    p = (start or Path.cwd()).resolve()
    for d in [p, *p.parents]:
        if (d / "lit-review.toml").exists():
            return d
    return None


def init(path: Path, name: str | None = None) -> Path:
    path = path.resolve()
    path.mkdir(parents=True, exist_ok=True)
    cfg = path / "lit-review.toml"
    if cfg.exists():
        raise FileExistsError(f"{cfg} já existe")
    cfg.write_text(CONFIG.format(name=name or path.name))
    for d in ("pdfs", "inbox", "cache", "outputs"):
        (path / d).mkdir(exist_ok=True)
    env = path / ".env"
    if not env.exists():
        env.write_text("ELSEVIER_API_KEY=\nUNPAYWALL_EMAIL=\nPROXY_USER=\nPROXY_PASS=\n")
        env.chmod(0o600)
    (path / "plan.md").write_text(PLAN)
    (path / ".gitignore").write_text(".env\npdfs/\ninbox/\ncache/\n*.db\n")
    connect(path / "lit-review.db").close()
    return path


def load(root: Path) -> dict:
    load_dotenv(root / ".env")
    cfg = tomllib.loads((root / "lit-review.toml").read_text())
    for f in cfg.get("env", {}).get("files", []):
        load_dotenv(Path(f).expanduser())  # não sobrescreve o que o projeto já definiu
    for new, old in (("PROXY_USER", "PUCRS_USER"), ("PROXY_PASS", "PUCRS_PASS")):  # nomes do projeto antigo
        if not os.environ.get(new) and os.environ.get(old):
            os.environ[new] = os.environ[old]
    m, e = cfg["models"], cfg["embedding"]
    os.environ.setdefault("LLM_BASE_URL", m["base_url"])
    os.environ.setdefault("EMBED_BASE_URL", e["base_url"])
    os.environ.setdefault("EMBED_MODEL", e["model"])
    os.environ.setdefault("BROWSER_MODEL", m.get("browser", m["candidate"]))
    os.environ.setdefault("BROWSER_VISION", "1" if m.get("browser_vision") else "0")
    if cfg.get("network", {}).get("proxy"):
        os.environ.setdefault("PROXY_HOST", cfg["network"]["proxy"])
    os.environ.setdefault("CHROME_CDP_URL", cfg["browser"]["cdp_url"])
    return cfg
