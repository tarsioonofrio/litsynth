"""Um projeto é uma pasta com litsynth.toml. `litsynth init` cria a estrutura."""
import os
import re
import shutil
import tomllib
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

from . import embed_builtin, names, obs

from .db import connect

CONFIG = """# litsynth — configuração do projeto
name = "{name}"

[models]            # "claude:", "codex:" ou "opencode:" = hosted pelo CLI oficial ("@high" = esforço); sem prefixo = local
base_url = "http://localhost:11435/v1"   # endpoint OpenAI-compatível dos modelos locais
advisor = "claude:sonnet"
candidate = "opencode:opencode-go/deepseek-v4.1-flash"
reviewer = "codex:gpt-6-luna@high"
browser = "qwen3.8-27b"   # agente de navegador (browser-use): só modelo local
browser_vision = false   # true só se o modelo aceitar imagens

[embedding]
model = "builtin:bge-m3-int8"   # no próprio programa (CPU; baixa ~570 MB na 1ª vez); completo: "builtin:bge-m3"
# OpenAI: "openai:text-embedding-3-large" (usa OPENAI_API_KEY). Servidor próprio: model = "bge-m3" e base_url abaixo.
base_url = ""      # endpoint /v1 compatível com a OpenAI, ex.: "http://localhost:11435/v1"
api_key_env = ""   # endpoint hosted: nome da variável (no .env) com a chave
reranker = "OpenScholar_Reranker"

[env]
files = []        # outros .env a carregar sem copiar segredos, ex.: ["~/phd/research/.env"]

[network]
proxy = ""        # ex.: "proxy.exemplo.edu:3128" (Scopus e navegador; credenciais em PROXY_USER/PROXY_PASS no .env)

[browser]
cdp_url = "http://localhost:9222"
max_steps = 10
min_interval_s = 3.0

[quota]
five_hour = 80   # Claude e Codex: pausa neste % da janela de 5 h e continua sozinho na renovação (100 = só quando acabar)
"""

PLAN = "# Plano de pesquisa\n\n(O Advisor preenche e você aprova antes de qualquer busca.)\n"


def find_root(start: Path | None = None) -> Path | None:
    p = (start or Path.cwd()).resolve()
    for d in [p, *p.parents]:
        if names.config(d).exists():
            return d
    return None


def set_models(toml: str, models: dict) -> str:
    """Troca os papéis na seção [models], preservando comentários e o resto do arquivo."""
    for role, spec in models.items():
        toml = re.sub(rf'(?m)^{role} = "[^"]*"', f'{role} = "{spec}"', toml, count=1)
    return toml


def init(path: Path, name: str | None = None, models: dict | None = None) -> Path:
    path = path.resolve()
    path.mkdir(parents=True, exist_ok=True)
    cfg = names.config(path)
    if cfg.exists():
        raise FileExistsError(f"{cfg} já existe")
    cfg.write_text(set_models(CONFIG.format(name=name or path.name), models or {}))
    for d in ("pdfs", "inbox", "cache", "outputs"):
        (path / d).mkdir(exist_ok=True)
    env = path / ".env"
    if not env.exists():
        env.write_text("# só para este projeto; o arquivo global é ~/.config/litsynth/env (README, passo 4)\n"
                       "ELSEVIER_API_KEY=\nSEMANTIC_SCHOLAR_API_KEY=\nOPENALEX_API_KEY=\nARXIV_CONTACT=\nPROXY_USER=\nPROXY_PASS=\n")
        env.chmod(0o600)
    (path / "plan.md").write_text(PLAN)
    (path / ".gitignore").write_text(".env\npdfs/\ninbox/\ncache/\n*.db\nrecord/\noutputs/packages/\n")
    connect(names.database(path)).close()
    return path


def embedding_settings(e: dict) -> tuple[str, str, str]:
    """(base_url, modelo, variável da chave). "builtin..." não usa endpoint; "openai:" dispensa configurar endpoint e chave."""
    model, key = e["model"], e.get("api_key_env") or ""
    if model.startswith("builtin"):
        return "", embed_builtin.canonical(model), ""
    if model.startswith("openai:"):
        return "https://api.openai.com/v1", model.removeprefix("openai:"), key or "OPENAI_API_KEY"
    if not e.get("base_url"):
        raise SystemExit(f"litsynth: [embedding] model = \"{model}\" precisa de base_url (ou use \"builtin:bge-m3\")")
    return e["base_url"], model, key


def load(root: Path) -> dict:
    blank = {k for k, v in dotenv_values(root / ".env").items() if not v and k not in os.environ}
    load_dotenv(root / ".env")
    for k in blank:  # linha vazia do modelo de .env não pode esconder o valor do arquivo global
        os.environ.pop(k, None)
    obs.register_secrets({k: v for k, v in dotenv_values(root / ".env").items() if v})
    cfg = tomllib.loads(names.config(root).read_text())
    if str(cfg.get("models", {}).get("reviewer", "x")).strip().lower() in ("", "none", "nenhum"):
        cfg["models"]["reviewer"] = "none"
    for f in cfg.get("env", {}).get("files", []):
        load_dotenv(Path(f).expanduser())  # não sobrescreve o que o projeto já definiu
        obs.register_secrets({k: v for k, v in dotenv_values(Path(f).expanduser()).items() if v})  # mascara em logs, qualquer nome
    g = names.global_env()  # credenciais da máquina, valem p/ todo projeto
    if g.exists():
        load_dotenv(g)
        obs.register_secrets({k: v for k, v in dotenv_values(g).items() if v})
    for new, old in (("PROXY_USER", "PUCRS_USER"), ("PROXY_PASS", "PUCRS_PASS"), ("ELSEVIER_API_KEY", "SCOPUS"), ("SEMANTIC_SCHOLAR_API_KEY", "SEMANTIC_SCHOLAR")):  # nomes do projeto antigo
        if not os.environ.get(new) and os.environ.get(old):
            os.environ[new] = os.environ[old]
    m, e = cfg["models"], cfg["embedding"]
    os.environ.setdefault("LLM_BASE_URL", m["base_url"])
    base, model, key = embedding_settings(e)
    os.environ.setdefault("EMBED_BASE_URL", base)
    os.environ.setdefault("EMBED_MODEL", model)
    if key:
        os.environ.setdefault("EMBED_API_KEY_ENV", key)
    from .backends import QUOTA_DEFAULT, parse, set_quota
    set_quota(cfg.get("quota", {}).get("five_hour", QUOTA_DEFAULT))
    provider, browser, _ = parse(m.get("browser") or m["candidate"])
    os.environ.setdefault("BROWSER_MODEL", browser if provider == "local" else "qwen3.8-27b")
    os.environ.setdefault("BROWSER_VISION", "1" if m.get("browser_vision") else "0")
    if cfg.get("network", {}).get("proxy"):
        os.environ.setdefault("PROXY_HOST", cfg["network"]["proxy"])
    os.environ.setdefault("CHROME_CDP_URL", cfg["browser"]["cdp_url"])
    return cfg


def status_text(con, cfg: dict, root: Path) -> str:
    def n(q: str) -> int:
        return con.execute(q).fetchone()[0]

    by = {r[0]: r[1] for r in con.execute("SELECT status, count(*) FROM candidates GROUP BY status")}
    plan = con.execute("SELECT id, approved FROM tasks ORDER BY id DESC LIMIT 1").fetchone()
    done = [r[0].split(":")[1] for r in con.execute("SELECT key FROM meta WHERE key LIKE 'done:%' AND value='1'")]
    plan_txt = "nenhum" if not plan else (f"#{plan[0]} aprovado" if plan[1] else f"#{plan[0]} rascunho (não aprovado)")
    pdfs = n("SELECT count(*) FROM pdfs WHERE status='ok'")
    from .study.guide import summary
    studies = summary(con, root)
    old = plan or done or not studies  # sem fluxo antigo, "nenhum plano" e candidatos "new" só confundiriam
    if not old:
        return "\n".join([f"{cfg['name']} ({root})", *studies, f"  pdfs ok: {pdfs}"])
    return "\n".join([
        f"{cfg['name']} ({root})",
        *studies,
        f"  plano: {plan_txt}",
        f"  etapas concluídas: {', '.join(done) or 'nenhuma'}",
        f"  candidatos: {n('SELECT count(*) FROM candidates')} {by or ''}",
        f"  pdfs ok: {pdfs}",
        f"  evidências: {n('SELECT count(*) FROM evidence')} (verificadas: {n('SELECT count(*) FROM evidence WHERE verified=1')})",
    ])
