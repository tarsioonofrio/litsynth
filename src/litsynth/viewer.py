"""`/open` and `litsynth open`: opens a report in the browser, with up-to-date HTML (redoing it is code only, no models)."""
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
           "comparação": "mapping-reading", "landscape": "landscape-base", "landscape-snowball": "landscape-snowball",
           "comparison": "mapping-reading", "graph": "citations", "checks": "review_checks"}
SHORT = ("report", "landscape", "landscape-snowball", "review", "mapping", "comparison", "citations", "selection", "flow", "prisma", "evidence", "checks")


def _sources(folder: Path) -> dict[str, Path]:
    """{name: .md} of the existing reports; the old review (slr.md) only counts if there is no current one."""
    found = {n: folder / f"{n}.md" for n in report_html.TITLES if (folder / f"{n}.md").is_file()}
    if old := found.pop("slr", None):
        found.setdefault("review", old)
    return found


def _stale(source: Path) -> bool:
    """The HTML is missing or older than the text or than the installed formatting."""
    page = source.with_suffix(".html")
    if not page.is_file():
        return True
    code = Path(report_html.__file__).parent
    newest = max(f.stat().st_mtime for f in (source, code / "report_html.py", code / "report_charts.py",
                                             code / "assets" / "report.js", code / "assets" / "report.css"))
    return page.stat().st_mtime < newest


def _command() -> list[str] | None:
    """The program that opens the browser on this session's screen; None if there is no local display."""
    if sys.platform == "darwin":
        return None if os.environ.get("SSH_CONNECTION") else ["open"]
    display = os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY", "")
    remote = os.environ.get("SSH_CONNECTION") and not display.startswith(":")  # X forwarded over SSH is too slow
    return ["xdg-open"] if display and not remote and shutil.which("xdg-open") else None


def open_url(url: str) -> bool:
    """Opens a page in the person's own browser, if this session has one."""
    opener = _command()
    if not opener:
        return False
    try:
        subprocess.Popen([*opener, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError as e:
        obs.error("viewer.open_url", e, url=url)
        return False
    return True


def show(root: Path, study: str, name: str | None = None, say=print) -> Path:
    folder = root / "outputs" / study
    found = _sources(folder)
    if not found:
        raise SystemExit(f"litsynth: there are no reports yet in {folder}. Run /auto (or litsynth auto).")
    wanted = ALIASES.get((name or "").lower(), (name or "").lower().removesuffix(".html").removesuffix(".md"))
    if not wanted:
        wanted = next(n for n in ("report", *found) if n in found)
    if wanted not in found:
        have = [s for s in SHORT if ALIASES.get(s, s) in found]
        raise SystemExit(f"litsynth: the report '{name}' does not exist in this study. There are: {', '.join(have)}.")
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
        say(f"Opening in the browser: {path}")
    else:
        say(f"No browser in this session. Open the file:\n  {path.resolve().as_uri()}\n"
            f"From another computer, copy the whole folder {folder} (so the links between the reports keep working).")
    others = [s for s in SHORT if ALIASES.get(s, s) in found and ALIASES.get(s, s) != wanted]
    if others:
        say(f"Other reports: /open {' | '.join(others)}")
    return path
