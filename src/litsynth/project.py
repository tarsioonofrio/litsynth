"""A project is a folder with litsynth.toml. `litsynth init` creates the structure."""
import os
import re
import shutil
import tomllib
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

from . import embed_builtin, names, obs

from .db import connect

CONFIG = """# litsynth — project configuration
name = "{name}"

[models]            # "claude:", "codex:" or "opencode:" = hosted through the official CLI ("@high" = effort); no prefix = local
base_url = "http://localhost:11435/v1"   # OpenAI-compatible endpoint of the local models
advisor = "claude:sonnet"
candidate = "opencode:opencode-go/deepseek-v4.1-flash"
reviewer = "codex:gpt-6-luna@high"
browser = "qwen3.8-27b"   # browser agent (browser-use): local model only
browser_vision = false   # true only if the model accepts images

[embedding]
model = "builtin:bge-m3-int8"   # inside the program (CPU; downloads ~570 MB the 1st time); full: "builtin:bge-m3"
# OpenAI: "openai:text-embedding-3-large" (uses OPENAI_API_KEY). Own server: model = "bge-m3" and base_url below.
base_url = ""      # OpenAI-compatible /v1 endpoint, e.g. "http://localhost:11435/v1"
api_key_env = ""   # hosted endpoint: name of the variable (in .env) with the key
reranker = "OpenScholar_Reranker"

[env]
files = []        # other .env files to load without copying secrets, e.g. ["~/phd/research/.env"]

[network]
proxy = ""        # e.g. "proxy.example.edu:3128" (Scopus and browser; credentials in PROXY_USER/PROXY_PASS in .env)

[browser]
cdp_url = "http://localhost:9222"
max_steps = 10
min_interval_s = 3.0

# A model from an OpenAI-compatible API (free tiers included), mainly for the Candidate. Pin one exact model, put the key in
# the variable of key_env, and use it as candidate = "openrouter:<model id>". With fulltext = false only titles, abstracts and
# the protocol are sent. Try it first on a finished study: study bench MODEL.
# [providers.openrouter]
# base_url = "https://openrouter.ai/api/v1"
# key_env = "OPENROUTER_API_KEY"
# rpm = 20            # requests per minute (0 = no spacing)
# rpd = 50            # requests per day (0 = no count)
# fulltext = false

[quota]
five_hour = 80   # Claude and Codex: pauses at this % of the 5 h window and continues by itself at renewal (100 = only when exhausted)
"""

PLAN = "# Research plan\n\n(The Advisor fills it in and you approve it before any search.)\n"


def find_root(start: Path | None = None) -> Path | None:
    p = (start or Path.cwd()).resolve()
    for d in [p, *p.parents]:
        if names.config(d).exists():
            return d
    return None


def set_models(toml: str, models: dict) -> str:
    """Changes the roles in the [models] section, preserving comments and the rest of the file."""
    for role, spec in models.items():
        toml = re.sub(rf'(?m)^{role} = "[^"]*"', f'{role} = "{spec}"', toml, count=1)
    return toml


def init(path: Path, name: str | None = None, models: dict | None = None) -> Path:
    path = path.resolve()
    path.mkdir(parents=True, exist_ok=True)
    cfg = names.config(path)
    if cfg.exists():
        raise FileExistsError(f"{cfg} already exists")
    cfg.write_text(set_models(CONFIG.format(name=name or path.name), models or {}))
    for d in ("pdfs", "inbox", "cache", "outputs"):
        (path / d).mkdir(exist_ok=True)
    env = path / ".env"
    if not env.exists():
        env.write_text("# only for this project; the global file is ~/.config/litsynth/env (filled in by litsynth setup)\n"
                       "ELSEVIER_API_KEY=\nSEMANTIC_SCHOLAR_API_KEY=\nOPENALEX_API_KEY=\nIEEE_API_KEY=\nARXIV_CONTACT=\nPROXY_USER=\nPROXY_PASS=\n")
        env.chmod(0o600)
    (path / "plan.md").write_text(PLAN)
    (path / ".gitignore").write_text(".env\npdfs/\ninbox/\ncache/\n*.db\nrecord/\noutputs/packages/\n")
    connect(names.database(path)).close()
    return path


def embedding_settings(e: dict) -> tuple[str, str, str]:
    """(base_url, model, key variable). "builtin..." uses no endpoint; "openai:" needs no endpoint or key configuration."""
    model, key = e["model"], e.get("api_key_env") or ""
    if model.startswith("builtin"):
        return "", embed_builtin.canonical(model), ""
    if model.startswith("openai:"):
        return "https://api.openai.com/v1", model.removeprefix("openai:"), key or "OPENAI_API_KEY"
    if not e.get("base_url"):
        raise SystemExit(f"litsynth: [embedding] model = \"{model}\" needs base_url (or use \"builtin:bge-m3\")")
    return e["base_url"], model, key


def load(root: Path) -> dict:
    blank = {k for k, v in dotenv_values(root / ".env").items() if not v and k not in os.environ}
    load_dotenv(root / ".env")
    for k in blank:  # an empty line of the .env template must not hide the value in the global file
        os.environ.pop(k, None)
    obs.register_secrets({k: v for k, v in dotenv_values(root / ".env").items() if v})
    cfg = tomllib.loads(names.config(root).read_text())
    if str(cfg.get("models", {}).get("reviewer", "x")).strip().lower() in ("", "none", "nenhum"):
        cfg["models"]["reviewer"] = "none"
    for f in cfg.get("env", {}).get("files", []):
        load_dotenv(Path(f).expanduser())  # does not overwrite what the project already set
        obs.register_secrets({k: v for k, v in dotenv_values(Path(f).expanduser()).items() if v})  # masked in logs, whatever the name
    g = names.global_env()  # machine credentials, apply to every project
    if g.exists():
        load_dotenv(g)
        obs.register_secrets({k: v for k, v in dotenv_values(g).items() if v})
    for new, old in (("PROXY_USER", "PUCRS_USER"), ("PROXY_PASS", "PUCRS_PASS"), ("ELSEVIER_API_KEY", "SCOPUS"), ("SEMANTIC_SCHOLAR_API_KEY", "SEMANTIC_SCHOLAR"),
                     ("IEEE_API_KEY", "IEEE")):  # names from the old project
        if not os.environ.get(new) and os.environ.get(old):
            os.environ[new] = os.environ[old]
    m, e = cfg["models"], cfg["embedding"]
    os.environ.setdefault("LLM_BASE_URL", m["base_url"])
    base, model, key = embedding_settings(e)
    os.environ.setdefault("EMBED_BASE_URL", base)
    os.environ.setdefault("EMBED_MODEL", model)
    if key:
        os.environ.setdefault("EMBED_API_KEY_ENV", key)
    from .backends import QUOTA_DEFAULT, parse, set_providers, set_quota
    set_quota(cfg.get("quota", {}).get("five_hour", QUOTA_DEFAULT))
    set_providers(cfg.get("providers"))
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
    plan_txt = "none" if not plan else (f"#{plan[0]} approved" if plan[1] else f"#{plan[0]} draft (not approved)")
    pdfs = n("SELECT count(*) FROM pdfs WHERE status='ok'")
    from .study.guide import summary
    studies = summary(con, root)
    old = plan or done or not studies  # without the old flow, "no plan" and "new" candidates would only confuse
    if not old:
        return "\n".join([f"{cfg['name']} ({root})", *studies, f"  pdfs ok: {pdfs}"])
    return "\n".join([
        f"{cfg['name']} ({root})",
        *studies,
        f"  plan: {plan_txt}",
        f"  completed steps: {', '.join(done) or 'none'}",
        f"  candidates: {n('SELECT count(*) FROM candidates')} {by or ''}",
        f"  pdfs ok: {pdfs}",
        f"  evidence: {n('SELECT count(*) FROM evidence')} (verified: {n('SELECT count(*) FROM evidence WHERE verified=1')})",
    ])
