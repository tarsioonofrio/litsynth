"""`litsynth setup`: guided preparation of the machine (model programs, keys, browser, embeddings, diagnostics).

It also runs by itself the first time `litsynth` is opened. It can be repeated: what already exists is kept.
Keys are typed without appearing on screen, saved only in the credentials file (600) and never displayed.
"""
import getpass
import os
import re
import subprocess
import sys
from pathlib import Path

from dotenv import dotenv_values

from . import accounts, backends, doctor, names, obs, project
from .tools import proxy_find

# (variable, accepted aliases, question, is it a secret)
KEYS = (
    ("ELSEVIER_API_KEY", ("SCOPUS",), "Elsevier/Scopus: needed to search Scopus. Free key at https://dev.elsevier.com "
     "(\"I want an API Key\"); access to the content comes from your institution", True),
    ("OPENALEX_API_KEY", (), "OpenAlex: recommended, large searches fail without it. Free account at https://openalex.org/signup, "
     "key at https://openalex.org/settings/api-key", True),
    ("SEMANTIC_SCHOLAR_API_KEY", ("SEMANTIC_SCHOLAR",), "Semantic Scholar: optional, fewer refusals. Request at "
     "https://www.semanticscholar.org/product/api (arrives by email)", True),
    ("IEEE_API_KEY", ("IEEE",), "IEEE Xplore: optional, searches through its Metadata API (read its terms); get the key at "
     "https://developer.ieee.org", True),
    ("ARXIV_CONTACT", (), "arXiv: optional contact e-mail, sent to arXiv with each request; reduces blocks", False),
)
PROXY = (
    ("PROXY_HOST", (), "Proxy of your institution: host:port. If you do not know it, give the link to the instructions or to the "
     "automatic configuration (.pac) file, the path of a document with them, or paste their text", False),
    ("PROXY_USER", ("PUCRS_USER",), "Proxy user", False),
    ("PROXY_PASS", ("PUCRS_PASS",), "Proxy password", True),
)
# what each model program needs from the person
NEEDS = {"claude": "needs a paid Claude plan", "codex": "uses a ChatGPT account",
         "opencode": "needs the OpenCode Go subscription"}
LOGIN_ARGS = {"claude": ["auth", "login"], "codex": ["login"], "opencode": []}
LOGIN_HINT = {"opencode": "OpenCode opens: type /connect, choose OpenCode Go, paste your key (from https://opencode.ai/console) "
                          "and quit it to come back here."}
STEPS = 5


def env_file() -> Path:
    return names.global_env()


def pending_file() -> Path:
    """Exists while a preparation is unfinished, so that it is offered again on the next start."""
    return env_file().with_name("setup.pending")


def _quote(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def write_values(path: Path, values: dict[str, str]) -> None:
    """Writes only the given variables, preserving the rest; creates with permission 600 (follows a symbolic link)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    lines = path.read_text().splitlines()
    for name, value in values.items():
        new = f"{name}={_quote(value)}"
        at = next((i for i, line in enumerate(lines) if line.split("=", 1)[0].strip() == name), None)
        if at is None:
            lines.append(new)
        else:
            lines[at] = new
    path.write_text("\n".join(lines) + "\n")
    path.chmod(0o600)


def _yes(ask, prompt: str, default: bool) -> bool:
    got = ask(f"{prompt} [{'Y/n' if default else 'y/N'}] ").strip().lower()
    return default if not got else got.startswith(("y", "s"))


def _title(say, number: int, text: str) -> None:
    say(f"\n--- Step {number} of {STEPS}: {text} ---")


def _interactive(args: list[str], say, run) -> None:
    """Runs a program in this terminal (installer or login); a failure is reported and the guide goes on."""
    env = {k: v for k, v in os.environ.items() if k not in backends.STRIP_ENV}
    try:
        code = run(args, env=env, check=False).returncode
    except OSError as e:
        obs.error("setup.interactive", e, program=args[0])
        say(f"  could not run it: {e}")
        return
    if code:
        obs.event("setup_command_failed", program=args[0], code=code)
        say(f"  the command ended with code {code}; see the message above")


def guide_provider(provider: str, state: str, ask, say, run=subprocess.run) -> str:
    """Walks the person through installing and logging in to one model program; returns its state at the end."""
    name = accounts.NAMES[provider]
    if state == "no-cli":
        say(f"\n  Install {name}. The official command is:\n      {accounts.INSTALL[provider]}")
        if _yes(ask, "  Run it here now?", False):
            _interactive(["bash", "-c", accounts.INSTALL[provider]], say, run)
        else:
            ask("  Run it in another terminal if you want, then press Enter to continue. ")
        state = accounts.status(provider)
        if state == "no-cli":
            say(f"  {name} was not found; skipping. Run litsynth setup again after installing it.")
            return state
    if state != "ok":
        say(f"\n  Log in to {name}: {accounts.LOGIN[provider]}")
        if hint := LOGIN_HINT.get(provider):
            say(f"  {hint}")
        exe = backends.find_cli(provider)
        if exe and _yes(ask, "  Open the login here now?", True):
            # in a container the browser that would receive Codex's answer cannot reach it: use the code shown on screen
            device = ["--device-auth"] if provider == "codex" and names.getenv("CONTAINER") else []
            _interactive([exe, *LOGIN_ARGS[provider], *device], say, run)
        else:
            ask("  Log in in another terminal if you want, then press Enter to continue. ")
        state = accounts.status(provider)
    say(f"  {name}: " + ("ready" if state == "ok" else "login not confirmed; you can run litsynth setup again"))
    return state


def models(ask, say, run=subprocess.run) -> dict[str, str]:
    _title(say, 1, "AI models")
    say("  litsynth does the reading and writing with the subscription programs you already pay for. It works with one, two or\n"
        "  three of them. With only one, a project has two agents (a third is offered when you create it); with more, it has an\n  independent reviewer. No API key and no GPU are needed for this.")
    states = accounts.detect()
    for provider, state in states.items():
        say(f"  {accounts.NAMES[provider]}: " + ("ready" if state == "ok" else "not installed" if state == "no-cli"
                                                 else "installed, not logged in" if state == "no-login"
                                                 else "installed, could not check the login"))
    for provider, state in list(states.items()):
        if state in ("no-cli", "no-login") and \
                _yes(ask, f"\n  Set up {accounts.NAMES[provider]} now ({NEEDS[provider]})?", False):
            states[provider] = guide_provider(provider, state, ask, say, run)
    chosen, notes = accounts.choose_models(states)
    if chosen:
        say("\n  Roles: " + ", ".join(f"{r} = {m}" for r, m in chosen.items()))
        for note in notes:
            if not any(note.startswith(n) for n in accounts.NAMES.values()):
                say(f"  warning: {note}")
    else:
        say("\n  No model program is ready yet. litsynth needs at least one: run litsynth setup again when you have it.")
    return chosen


def ask_proxy(question: str, ask, say) -> str:
    """The proxy address, typed or found in the institution's instructions and confirmed by the person; empty to skip."""
    while True:
        first = ask(f"\n  {question}\n  PROXY_HOST (Enter to skip): ").strip()
        if not first:
            return ""
        if host := proxy_find.address(first):
            return host
        lines = [first]
        if not re.match(r"https?://", first) and not Path(first.strip("'\"")).expanduser().is_file():
            say("  (pasting text: finish with an empty line)")
            while line := ask("  > "):
                lines.append(line)
        found, notes = proxy_find.discover("\n".join(lines))
        for note in notes:
            say(f"  note: {note}")
        if not found:
            say("  I found no proxy address (host and port) there. Try the .pac file, another page or the address itself; or ask "
                "the institution's IT support for the \"HTTP proxy host and port\".")
            continue
        say("  Found:")
        for n, (host, where) in enumerate(found, 1):
            say(f"    {n}) {host}   (in {where})")
        say("  Your proxy password will be sent to the address you choose: check that it belongs to your institution.")
        got = ask(f"  Number of the proxy to use (1-{len(found)}), or Enter for none of them: ").strip()
        if got.isdigit() and 0 < int(got) <= len(found):
            return found[int(got) - 1][0]


def credentials(ask, ask_secret, say) -> None:
    path = env_file()
    have = {k: v for k, v in dotenv_values(path).items() if v} if path.exists() else {}
    _title(say, 2, "keys of the article databases")
    say(f"  All optional: press Enter to skip any. Without keys the search uses OpenAlex, arXiv and Semantic Scholar, with limits.\n"
        f"  They are saved only on this machine, in {path}. What you type for a key does not appear on screen.")
    if not path.exists():
        write_values(path, {})
    new: dict[str, str] = {}

    def collect(items):
        for name, aliases, question, secret in items:
            if any(have.get(n) for n in (name, *aliases)):
                say(f"  {name}: already set (kept)")
                continue
            value = (ask_secret if secret else ask)(f"\n  {question}\n  {name} (Enter to skip){' [hidden]' if secret else ''}: ")
            if value.strip():
                new[name] = value.strip()

    def proxy_items():
        if have.get("PROXY_HOST") and not proxy_find.address(have["PROXY_HOST"]):  # a link saved where the address goes
            say("  PROXY_HOST is not in the form host:port; let us find the address.")
            have.pop("PROXY_HOST")
        for item in PROXY:
            if item[0] != "PROXY_HOST" or have.get("PROXY_HOST"):
                collect((item,))
            elif host := ask_proxy(item[2], ask, say):
                new["PROXY_HOST"] = host

    collect(KEYS)
    collect([(name, (), "Key of an API provider declared in this project's litsynth.toml", True)
             for name in sorted(backends.api_keys())])
    if any(have.get(n) for item in PROXY for n in (item[0], *item[1])) or \
            _yes(ask, "\n  Do you need your institution's proxy (you are outside its network)?", False):
        proxy_items()
    if new:
        write_values(path, new)
        obs.register_secrets(new)
        os.environ.update(new)
        say(f"  saved: {', '.join(new)}")
    path.chmod(0o600)


def adjust_project(root: Path, chosen: dict[str, str], ask, say) -> None:
    """Offers to change, in the current project, only the roles whose program is not ready."""
    cfg = project.load(root)
    broken = {}
    for role, spec in chosen.items():
        current = cfg["models"].get(role) or ""
        provider = backends.parse(current)[0]
        if current != spec and provider != "local" and accounts.status(provider) != "ok":
            broken[role] = (current, spec)
    if not broken:
        return
    for role, (old, new) in broken.items():
        say(f"  in this project, {role} = {old} is not available; suggestion: {new}")
    if "reviewer" in broken and broken["reviewer"][1] == backends.NO_REVIEWER:  # one program: two agents, or three if wanted
        third = accounts.offer_third({backends.parse(chosen["advisor"])[0]: "ok"}, chosen, ask, say)
        broken["reviewer"] = (broken["reviewer"][0], third["reviewer"])
    if _yes(ask, "  Update the litsynth.toml of this project?", True):
        path = names.config(root)
        path.write_text(project.set_models(path.read_text(), {role: new for role, (_, new) in broken.items()}))
        say("  updated")


def browser(ask, say, run=subprocess.run) -> None:
    from .tools.chrome import _find_chrome
    _title(say, 3, "browser, to download publisher PDFs")
    try:
        say(f"  found: {_find_chrome()}")
        return
    except RuntimeError:
        pass
    if not _yes(ask, "  Install Chromium now (~300 MB)?", True):
        say("  skipped: only arXiv PDFs and the ones you put in inbox/ will be available")
        return
    r = run([sys.executable, "-m", "playwright", "install", "chromium"], check=False)
    if r.returncode:
        obs.event("setup_browser_failed", code=r.returncode)
        say(f"  the installation failed (code {r.returncode}); see the message above and the Installation section of the README")
    else:
        say("  installed")


def embeddings(ask, say) -> None:
    from . import embed_builtin
    _title(say, 4, "search model that runs on this computer")
    if embed_builtin.downloaded("builtin"):
        say(f"  already downloaded in {embed_builtin.folder()}")
    elif _yes(ask, f"  Download it now (~570 MB) to {embed_builtin.folder()}? Otherwise it comes on first use.", False):
        try:
            embed_builtin.embed(["test"], "builtin")
            say("  ready")
        except RuntimeError as e:
            obs.error("setup.embeddings", e)
            say(f"  failed: {e}")


def run(root: Path | None, ask=input, ask_secret=getpass.getpass, say=print, first_run: bool = False) -> int:
    """Returns 0 if the diagnostics have no failure (or, outside a project, if there is at least one model ready).

    `first_run`: called by plain `litsynth`, which goes on to create the project, so there is no final diagnostics here.
    """
    path = env_file()
    if path.exists():  # LITSYNTH_MODELS, PLAYWRIGHT_BROWSERS_PATH and the like already apply in this run
        for k, v in dotenv_values(path).items():
            if v and not os.environ.get(k):
                os.environ[k] = v
    pending_file().parent.mkdir(parents=True, exist_ok=True)
    pending_file().touch()
    say(f"litsynth setup: {STEPS} steps. Enter accepts the suggestion; Ctrl+C stops (what was done is kept).")
    chosen = models(ask, say)
    credentials(ask, ask_secret, say)
    if root and chosen:
        adjust_project(root, chosen, ask, say)
    browser(ask, say)
    embeddings(ask, say)
    pending_file().unlink(missing_ok=True)
    _title(say, 5, "check")
    if first_run:
        say("  Preparation done. Run litsynth setup to repeat it, or litsynth doctor to check a project.")
        return 0 if chosen else 1
    if not root:
        say("  Done. Now go to the folder for your review and run:  litsynth")
        return 0 if chosen else 1
    results = doctor.run(root, project.load(root))
    say(doctor.render(results))
    return int(any(r["status"] == "fail" for r in results))
