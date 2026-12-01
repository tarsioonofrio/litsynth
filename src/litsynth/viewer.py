"""`/open` e `litsynth open`: abre um relatório no navegador, com o HTML em dia (refazer é só código, sem modelos)."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import obs, report_html

ALIASES = {"relatorio": "report", "relatório": "report", "revisao": "review", "revisão": "review", "slr": "review",
           "mapeamento": "mapping", "grafo": "citations", "citacoes": "citations", "citações": "citations", "selecao": "selection",
           "seleção": "selection", "fluxo": "flow", "evidencias": "evidence", "evidências": "evidence",
           "conferencias": "review_checks", "conferências": "review_checks", "panorama": "landscape-base",
           "panorama-snowball": "landscape-snowball", "comparacao": "mapping-reading",
           "comparação": "mapping-reading"}
SHORT = ("relatorio", "panorama", "panorama-snowball", "revisao", "mapeamento", "comparacao", "grafo", "selecao", "fluxo", "prisma", "evidencias", "conferencias")


def _sources(folder: Path) -> dict[str, Path]:
    """{nome: .md} dos relatórios que existem; a revisão antiga (slr.md) só vale se não houver a atual."""
    found = {n: folder / f"{n}.md" for n in report_html.TITLES if (folder / f"{n}.md").is_file()}
    if old := found.pop("slr", None):
        found.setdefault("review", old)
    return found


def _stale(source: Path) -> bool:
    """O HTML falta ou é mais antigo que o texto ou que a formatação instalada."""
    page = source.with_suffix(".html")
    if not page.is_file():
        return True
    code = Path(report_html.__file__).parent
    newest = max(f.stat().st_mtime for f in (source, code / "report_html.py", code / "report_charts.py",
                                             code / "assets" / "report.js", code / "assets" / "report.css"))
    return page.stat().st_mtime < newest


def _command() -> list[str] | None:
    """O programa que abre o navegador na tela desta sessão; None se não houver tela local."""
    if sys.platform == "darwin":
        return None if os.environ.get("SSH_CONNECTION") else ["open"]
    display = os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY", "")
    remote = os.environ.get("SSH_CONNECTION") and not display.startswith(":")  # X encaminhado por SSH é lento demais
    return ["xdg-open"] if display and not remote and shutil.which("xdg-open") else None


def show(root: Path, study: str, name: str | None = None, say=print) -> Path:
    folder = root / "outputs" / study
    found = _sources(folder)
    if not found:
        raise SystemExit(f"litsynth: ainda não há relatórios em {folder}. Rode /auto (ou litsynth auto).")
    wanted = ALIASES.get((name or "").lower(), (name or "").lower().removesuffix(".html").removesuffix(".md"))
    if not wanted:
        wanted = next(n for n in ("report", *found) if n in found)
    if wanted not in found:
        have = [s for s in SHORT if ALIASES.get(s, s) in found]
        raise SystemExit(f"litsynth: o relatório '{name}' não existe neste estudo. Há: {', '.join(have)}.")
    if any(_stale(s) for s in found.values()):
        report_html.rebuild(folder)
    path = found[wanted].with_suffix(".html")
    opener = _command()
    if opener:
        try:
            subprocess.Popen([*opener, str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            obs.error("viewer.open", e, path=str(path))
            opener = None
    obs.event("report_open", path=str(path), opened=bool(opener))
    if opener:
        say(f"Abrindo no navegador: {path}")
    else:
        say(f"Sem navegador nesta sessão. Abra o arquivo:\n  {path.resolve().as_uri()}\n"
            f"De outro computador, copie a pasta inteira {folder} (assim os links entre os relatórios continuam funcionando).")
    others = [s for s in SHORT if ALIASES.get(s, s) in found and ALIASES.get(s, s) != wanted]
    if others:
        say(f"Outros relatórios: /open {' | '.join(others)}")
    return path
