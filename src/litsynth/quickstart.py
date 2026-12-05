"""Plain `litsynth`: guides the preparation of whatever is missing on this machine and in this folder and opens the chat."""
from pathlib import Path

from . import accounts, names, project, setup_cmd
from .db import connect


def prepare(here: Path, ask=input, say=print) -> tuple[Path, str | None] | None:
    """(project root, first chat message) or None if the person gave up."""
    root = project.find_root(here)
    if not setup_cmd.env_file().exists() or setup_cmd.pending_file().exists():
        say("Welcome to litsynth: traceable and replicable literature reviews.\n"
            "First time on this machine, so I will guide you through the preparation (a few minutes).")
        setup_cmd.run(None, ask=ask, say=say, first_run=True)
    if not root:
        target = here / "reviews" / "first-review" if here == Path.home() else here
        say("\n--- Your review project: a folder that keeps everything about one review ---")
        answer = ask(f"Create it in {target}? [Y/n, or type another folder] ").strip()
        if answer.lower() in ("n", "no", "nao", "não"):
            say("Go into the folder you want to use and run litsynth again.")
            return None
        if answer.lower() not in ("", "y", "yes", "s", "sim"):
            target = Path(answer).expanduser()
            target = target if target.is_absolute() else here / target
        root = project.find_root(target)
        if not root:
            say("Checking the model programs...")
            states = accounts.detect()
            models, notes = accounts.choose_models(states)
            if not models:
                say("No model program is ready. Run litsynth setup: it guides you through installing and logging in.")
                for note in notes[1:]:
                    say(f"  {note}")
                return None
            root = project.init(target, models=accounts.offer_third(states, models, ask, say))
            say(f"Project created in {root}. Next time, go into this folder and run litsynth.")
    first = first_message(root)
    if first:
        say("\nOpening the chat. It starts by asking what you want to review: write it in one text, in your own words.\n"
            "Nothing is searched or read before you approve the plan.")
    return root, first


def first_message(root: Path) -> str | None:
    """In an empty project, starts the research by itself (it only asks questions; nothing runs without the person)."""
    con = connect(names.database(root))
    try:
        started = any(con.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone() for t in ("chat", "tasks", "protocols"))
    finally:
        con.close()
    return None if started or list(root.glob("outputs/*/protocol.json")) else "/auto"
