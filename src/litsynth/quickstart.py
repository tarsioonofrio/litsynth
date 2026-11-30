"""`litsynth` sem nada: prepara o que faltar nesta máquina e nesta pasta e abre o chat."""
from pathlib import Path

from . import accounts, names, project, setup_cmd
from .db import connect


def prepare(here: Path, ask=input, say=print) -> tuple[Path, str | None] | None:
    """(raiz do projeto, primeira mensagem do chat) ou None se a pessoa desistiu."""
    root = project.find_root(here)
    fresh_machine = not setup_cmd.env_file().exists()
    if fresh_machine:
        say("Primeira vez nesta máquina: vou preparar o que falta (leva alguns minutos; Ctrl+C interrompe).")
        setup_cmd.run(None, ask=ask, say=lambda s: say(s) if not str(s).startswith("\n5.") and "Fora de um projeto" not in str(s) else None)
    if not root:
        if not ask(f"\nCriar um projeto de revisão nesta pasta ({here})? [S/n] ").strip().lower() in ("", "s", "sim", "y"):
            say("Entre na pasta que quer usar e rode litsynth de novo.")
            return None
        say("Verificando os programas de modelos...")
        states = accounts.detect()
        models, notes = accounts.choose_models(states)
        if not models:
            say("Nenhum programa de modelos está pronto. Rode litsynth setup para ver como instalar e entrar:")
            for note in notes[1:]:
                say(f"  {note}")
            return None
        root = project.init(here, models=accounts.offer_solo(states, models, ask))
        say(f"Projeto criado em {root}.")
    return root, first_message(root)


def first_message(root: Path) -> str | None:
    """Num projeto sem nada, começa a pesquisa sozinho (só faz perguntas; nada roda sem a pessoa)."""
    con = connect(names.database(root))
    try:
        started = any(con.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone() for t in ("chat", "tasks", "protocols"))
    finally:
        con.close()
    return None if started or list(root.glob("outputs/*/protocol.json")) else "/auto"
