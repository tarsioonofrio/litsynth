"""`litsynth setup`: prepara a máquina (credenciais, navegador, modelos, diagnóstico). Pode ser repetido.

Chaves são digitadas sem aparecer na tela, gravadas só no arquivo de credenciais (600) e nunca exibidas.
"""
import getpass
import os
import subprocess
import sys
from pathlib import Path

from dotenv import dotenv_values

from . import accounts, doctor, names, obs, project

# (variável, apelidos aceitos, pergunta, é segredo)
KEYS = (
    ("ELSEVIER_API_KEY", ("SCOPUS",), "Chave da API da Elsevier/Scopus (https://dev.elsevier.com)", True),
    ("SEMANTIC_SCHOLAR_API_KEY", ("SEMANTIC_SCHOLAR",), "Chave do Semantic Scholar (opcional)", True),
    ("OPENALEX_API_KEY", (), "Chave do OpenAlex (opcional)", True),
    ("ARXIV_CONTACT", (), "E-mail de contato para o arXiv (vai no User-Agent; opcional, reduz bloqueios)", False),
)
PROXY = (
    ("PROXY_HOST", (), "Host do proxy, no formato host:porta", False),
    ("PROXY_USER", ("PUCRS_USER",), "Usuário do proxy", False),
    ("PROXY_PASS", ("PUCRS_PASS",), "Senha do proxy", True),
)


def env_file() -> Path:
    return names.global_env()


def _quote(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def write_values(path: Path, values: dict[str, str]) -> None:
    """Grava só as variáveis dadas, preservando o resto; cria com permissão 600 (segue link simbólico)."""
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
    got = ask(f"{prompt} [{'S/n' if default else 's/N'}] ").strip().lower()
    return default if not got else got.startswith(("s", "y"))


def credentials(ask, ask_secret, say) -> None:
    path = env_file()
    have = {k: v for k, v in dotenv_values(path).items() if v} if path.exists() else {}
    say(f"\n1. Credenciais ({path})")
    if not path.exists():
        write_values(path, {})
    new: dict[str, str] = {}

    def collect(items):
        for name, aliases, question, secret in items:
            if any(have.get(n) for n in (name, *aliases)):
                say(f"  {name}: já definida (mantida)")
                continue
            value = (ask_secret if secret else ask)(f"  {question}\n  {name} (Enter para pular){' [não aparece]' if secret else ''}: ")
            if value.strip():
                new[name] = value.strip()

    collect(KEYS)
    if any(have.get(n) for item in PROXY for n in (item[0], *item[1])) or \
            _yes(ask, "  Você precisa do proxy da instituição (está fora da rede dela)?", False):
        collect(PROXY)
    if new:
        write_values(path, new)
        obs.register_secrets(new)
        os.environ.update(new)
        say(f"  gravadas: {', '.join(new)}")
    path.chmod(0o600)


def models(ask, say) -> dict[str, str]:
    say("\n2. Modelos")
    states = accounts.detect()
    for provider, state in states.items():
        say(f"  {accounts.NAMES[provider]}: " + ("pronto" if state == "ok" else accounts.how_to_fix(provider, state)
                                                 if state != "unknown" else "não consegui conferir o login"))
    chosen, notes = accounts.choose_models(states)
    if chosen:
        say("  distribuição sugerida: " + ", ".join(f"{r} = {m}" for r, m in chosen.items()))
        for note in notes:
            if not any(note.startswith(n) for n in accounts.NAMES.values()):
                say(f"  aviso: {note}")
    else:
        say("  nenhum programa pronto: instale e entre em ao menos um, depois rode litsynth setup de novo")
    return chosen


def adjust_project(root: Path, chosen: dict[str, str], ask, say) -> None:
    """Oferece trocar, no projeto atual, só os papéis cujo programa não está pronto."""
    from . import backends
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
        say(f"  neste projeto, {role} = {old} não está disponível; sugestão: {new}")
    if _yes(ask, "  Atualizar o litsynth.toml deste projeto?", True):
        path = names.config(root)
        path.write_text(project.set_models(path.read_text(), {role: new for role, (_, new) in broken.items()}))
        say("  atualizado")


def browser(ask, say, run=subprocess.run) -> None:
    from .tools.chrome import _find_chrome
    say("\n3. Navegador (para baixar PDFs de editoras)")
    try:
        say(f"  encontrado: {_find_chrome()}")
        return
    except RuntimeError:
        pass
    if not _yes(ask, "  Instalar o Chromium agora (~300 MB)?", True):
        say("  pulado: só os PDFs do arXiv e os que você puser em inbox/ estarão disponíveis")
        return
    r = run([sys.executable, "-m", "playwright", "install", "chromium"], check=False)
    if r.returncode:
        obs.event("setup_browser_failed", code=r.returncode)
        say(f"  a instalação falhou (código {r.returncode}); veja a mensagem acima e a seção Instalação do README")
    else:
        say("  instalado")


def embeddings(ask, say) -> None:
    from . import embed_builtin
    say("\n4. Embeddings")
    if embed_builtin.downloaded("builtin"):
        say(f"  modelo já baixado em {embed_builtin.folder()}")
    elif _yes(ask, f"  Baixar agora o modelo (~570 MB) para {embed_builtin.folder()}? Senão, vem no primeiro uso.", False):
        try:
            embed_builtin.embed(["teste"], "builtin")
            say("  pronto")
        except RuntimeError as e:
            say(f"  falhou: {e}")


def run(root: Path | None, ask=input, ask_secret=getpass.getpass, say=print) -> int:
    """Devolve 0 se não houver falha no diagnóstico (ou fora de um projeto, se houver ao menos um modelo pronto)."""
    path = env_file()
    if path.exists():  # LITSYNTH_MODELS, PLAYWRIGHT_BROWSERS_PATH e afins valem já nesta execução
        for k, v in dotenv_values(path).items():
            if v and not os.environ.get(k):
                os.environ[k] = v
    say("Preparação do litsynth. Pode repetir quando quiser; o que já existe é mantido. Ctrl+C interrompe.")
    credentials(ask, ask_secret, say)
    chosen = models(ask, say)
    if root and chosen:
        adjust_project(root, chosen, ask, say)
    browser(ask, say)
    embeddings(ask, say)
    say("\n5. Diagnóstico")
    if not root:
        say("  Fora de um projeto. Crie um e confira:\n    mkdir -p ~/revisoes/piloto && cd ~/revisoes/piloto\n"
            "    litsynth init\n    litsynth doctor --deep")
        return 0 if chosen else 1
    results = doctor.run(root, project.load(root))
    say(doctor.render(results))
    return int(any(r["status"] == "fail" for r in results))
