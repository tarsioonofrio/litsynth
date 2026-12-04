"""Plain `litsynth`: prepares whatever is missing on this machine and in this folder and opens the chat."""
from pathlib import Path

from . import accounts, names, project, setup_cmd
from .db import connect


def prepare(here: Path, ask=input, say=print) -> tuple[Path, str | None] | None:
    """(project root, first chat message) or None if the person gave up."""
    root = project.find_root(here)
    fresh_machine = not setup_cmd.env_file().exists()
    if fresh_machine:
        say("First time on this machine: I will prepare what is missing (takes a few minutes; Ctrl+C interrupts).")
        setup_cmd.run(None, ask=ask, say=lambda s: say(s) if not str(s).startswith("\n5.") and "Outside a project" not in str(s) else None)
    if not root:
        if not ask(f"\nCreate a review project in this folder ({here})? [Y/n] ").strip().lower() in ("", "y", "yes", "s", "sim"):
            say("Go into the folder you want to use and run litsynth again.")
            return None
        say("Checking the model programs...")
        states = accounts.detect()
        models, notes = accounts.choose_models(states)
        if not models:
            say("No model program is ready. Run litsynth setup to see how to install and log in:")
            for note in notes[1:]:
                say(f"  {note}")
            return None
        root = project.init(here, models=accounts.offer_solo(states, models, ask))
        say(f"Project created in {root}.")
    return root, first_message(root)


def first_message(root: Path) -> str | None:
    """In an empty project, starts the research by itself (it only asks questions; nothing runs without the person)."""
    con = connect(names.database(root))
    try:
        started = any(con.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone() for t in ("chat", "tasks", "protocols"))
    finally:
        con.close()
    return None if started or list(root.glob("outputs/*/protocol.json")) else "/auto"
