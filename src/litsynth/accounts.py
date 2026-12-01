"""Quais programas de modelos estão instalados e logados, e como distribuir os papéis entre eles.

Só pergunta o estado aos próprios CLIs; nenhuma credencial é lida ou exibida.
"""
import os
import subprocess

from . import backends, obs

NAMES = {"claude": "Claude Code", "codex": "Codex CLI", "opencode": "OpenCode 2 (assinatura Go)"}
INSTALL = {"claude": "curl -fsSL https://claude.ai/install.sh | bash",
           "codex": "curl -fsSL https://chatgpt.com/codex/install.sh | sh",
           "opencode": "curl -fsSL https://opencode.ai/v2/install | bash"}
LOGIN = {"claude": "claude auth login", "codex": "codex login  (sem navegador: codex login --device-auth)",
         "opencode": "rode opencode, digite /connect e escolha OpenCode Go"}
STATUS_ARGS = {"claude": ["auth", "status"], "codex": ["login", "status"], "opencode": ["auth", "list", "--standalone"]}

DEEPSEEK = "opencode:opencode-go/deepseek-v4.1-flash"
LUNA = "codex:gpt-6-luna@high"
TERRA = "codex:gpt-6.1-terra@high"  # Advisor de quem só tem o Codex
# Claude e Codex sem OpenCode (decisão do usuário): o Luna escreve e o Haiku revisa
CLAUDE_CODEX = {"advisor": "claude:sonnet", "candidate": LUNA, "reviewer": "claude:haiku"}
# preferência de cada papel entre os provedores disponíveis
PREFERENCE = {
    "advisor": ("claude:sonnet", LUNA, DEEPSEEK),
    "candidate": (DEEPSEEK, "claude:haiku", LUNA),
    "reviewer": (LUNA, "claude:haiku", DEEPSEEK),
}


def _run(args: list[str]) -> tuple[int, str]:
    env = {k: v for k, v in os.environ.items() if k not in backends.STRIP_ENV}  # chave de API não conta como assinatura
    r = subprocess.run(args, capture_output=True, text=True, timeout=60, env=env, stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout + r.stderr


def status(provider: str) -> str:
    """"ok", "no-cli", "no-login" ou "unknown" (o CLI não respondeu à pergunta)."""
    exe = backends.find_cli(provider)
    if not exe:
        return "no-cli"
    try:
        code, out = _run([exe, *STATUS_ARGS[provider]])
    except (OSError, subprocess.TimeoutExpired) as e:
        obs.error("accounts.status", e, provider=provider)
        return "unknown"
    if provider == "opencode":
        if code == 0 and any(line.startswith("OpenCode Go") for line in out.splitlines()):
            return "ok"
        known = code == 0
    else:
        if code == 0:
            return "ok"
        known = ("loggedin" in out.lower().replace('"', "") or "not logged in" in out.lower())
    if known:
        return "no-login"
    obs.event("accounts_status_unknown", provider=provider, code=code, output=out[-600:] if provider != "claude" else "")
    return "unknown"


def how_to_fix(provider: str, state: str) -> str:
    if state == "no-cli":
        return f"instale: {INSTALL[provider]}  e depois entre: {LOGIN[provider]}"
    return f"entre na sua conta: {LOGIN[provider]}"


def choose_models(states: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """({papel: modelo}, avisos) usando só os provedores prontos. Sem nenhum, devolve vazio."""
    ready = [p for p, s in states.items() if s == "ok"]
    notes = [f"{NAMES[p]}: {'não instalado' if s == 'no-cli' else 'sem login' if s == 'no-login' else 'estado não confirmado'} "
             f"-> {how_to_fix(p, s)}" for p, s in states.items() if s != "ok"]
    if not ready:
        return {}, ["nenhum programa de modelos está pronto; mantive o padrão (precisa dos três). Entre em ao menos um e ajuste "
                    "[models] no litsynth.toml", *notes]
    models = {role: next(m for m in options if m.split(":")[0] in ready) for role, options in PREFERENCE.items()}
    if set(ready) == {"claude", "codex"}:
        models = dict(CLAUDE_CODEX)
    if ready == ["codex"]:
        models["advisor"] = TERRA
        notes.insert(0, "só o Codex está pronto: o mesmo modelo escreve e revisa, o que enfraquece a revisão independente")
    elif models["candidate"] == models["reviewer"]:
        notes.insert(0, "o mesmo modelo escreve e revisa, o que enfraquece a revisão independente")
    return models, notes


def offer_solo(states: dict[str, str], models: dict, ask) -> dict:
    """Com um só programa pronto, a pessoa pode dispensar o revisor ao criar o projeto."""
    if models and sum(s == "ok" for s in states.values()) == 1:
        got = ask("Só um programa de modelos está pronto. Criar o projeto sem revisor? Gasta bem menos cota, mas cada artigo é "
                  "avaliado por um modelo só, e os relatórios declaram isso [s/N] ").strip().lower()
        if got in ("s", "sim", "y", "yes"):
            return models | {"reviewer": backends.NO_REVIEWER}
    return models


def detect() -> dict[str, str]:
    return {p: status(p) for p in backends.PROVIDERS}
