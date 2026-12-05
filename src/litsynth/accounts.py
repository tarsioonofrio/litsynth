"""Which model programs are installed and logged in, and how to distribute the roles among them.

It only asks the CLIs themselves for their state; no credential is read or displayed.
"""
import os
import subprocess

from . import backends, obs

NAMES = {"claude": "Claude Code", "codex": "Codex CLI", "opencode": "OpenCode 2 (Go subscription)"}
INSTALL = {"claude": "curl -fsSL https://claude.ai/install.sh | bash",
           "codex": "curl -fsSL https://chatgpt.com/codex/install.sh | sh",
           "opencode": "curl -fsSL https://opencode.ai/v2/install | bash"}
LOGIN = {"claude": "claude auth login", "codex": "codex login  (no browser: codex login --device-auth)",
         "opencode": "run opencode, type /connect and choose OpenCode Go"}
STATUS_ARGS = {"claude": ["auth", "status"], "codex": ["login", "status"], "opencode": ["auth", "list", "--standalone"]}

DEEPSEEK = "opencode:opencode-go/deepseek-v4.1-flash"
LUNA = "codex:gpt-6-luna@high"
TERRA = "codex:gpt-6.1-terra@high"  # Advisor of those who only have Codex
# Claude and Codex without OpenCode (user decision): Luna writes and Haiku reviews
CLAUDE_CODEX = {"advisor": "claude:sonnet", "candidate": LUNA, "reviewer": "claude:haiku"}
# preference of each role among the available providers
PREFERENCE = {
    "advisor": ("claude:sonnet", LUNA, DEEPSEEK),
    "candidate": (DEEPSEEK, "claude:haiku", LUNA),
    "reviewer": (LUNA, "claude:haiku", DEEPSEEK),
}


def _run(args: list[str]) -> tuple[int, str]:
    env = {k: v for k, v in os.environ.items() if k not in backends.STRIP_ENV}  # an API key does not count as a subscription
    r = subprocess.run(args, capture_output=True, text=True, timeout=60, env=env, stdin=subprocess.DEVNULL)
    return r.returncode, r.stdout + r.stderr


def status(provider: str) -> str:
    """"ok", "no-cli", "no-login" or "unknown" (the CLI did not answer the question). An API provider is ok with its key."""
    if cfg := backends.api_providers().get(provider):
        return "ok" if not cfg["key_env"] or os.environ.get(cfg["key_env"]) else "no-login"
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
        return f"install: {INSTALL[provider]}  and then log in: {LOGIN[provider]}"
    return f"log in to your account: {LOGIN[provider]}"


def choose_models(states: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """({role: model}, warnings) using only the ready providers. With none, returns empty."""
    ready = [p for p, s in states.items() if s == "ok"]
    notes = [f"{NAMES[p]}: {'not installed' if s == 'no-cli' else 'not logged in' if s == 'no-login' else 'state not confirmed'} "
             f"-> {how_to_fix(p, s)}" for p, s in states.items() if s != "ok"]
    if not ready:
        return {}, ["no model program is ready; I kept the default (needs all three). Log in to at least one and adjust "
                    "[models] in litsynth.toml", *notes]
    models = {role: next(m for m in options if m.split(":")[0] in ready) for role, options in PREFERENCE.items()}
    if set(ready) == {"claude", "codex"}:
        models = dict(CLAUDE_CODEX)
    if ready == ["codex"]:
        models["advisor"] = TERRA
    if len(ready) == 1:  # two agents by default (user decision, 04/12/2026); a third is offered when creating the project
        models["reviewer"] = backends.NO_REVIEWER
        notes.insert(0, "only one model program is ready: two agents (Advisor and Candidate), without a reviewer; each article is "
                        "assessed by a single model, and the reports declare it")
    elif models["candidate"] == models["reviewer"]:
        notes.insert(0, "the same model writes and reviews, which weakens the independent review")
    return models, notes


def offer_third(states: dict[str, str], models: dict, ask, say=print) -> dict:
    """With a single program ready the project has two agents; the person is asked whether they want the third."""
    ready = [p for p, s in states.items() if s == "ok"]
    if not models or len(ready) != 1:
        return models
    third = next(m for m in PREFERENCE["reviewer"] if m.split(":")[0] == ready[0])
    same = " It is the same model that writes, so its review is less independent." if third == models["candidate"] else ""
    got = ask("The project will have two agents (Advisor and Candidate). Do you want a third one, a Reviewer? It spends much more "
              f"quota.{same} [y/N] ").strip().lower()
    if got not in ("y", "yes", "s", "sim"):
        return models
    say(f"Reviewer: {third}")
    return models | {"reviewer": third}


def detect() -> dict[str, str]:
    return {p: status(p) for p in backends.PROVIDERS}
