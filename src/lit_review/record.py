"""Registro de pesquisa: cada chamada a um modelo, as respostas reaproveitáveis e as versões dos relatórios.

- <projeto>/record/calls.jsonl: uma linha por chamada (prompt, resposta, modelo pedido e informado, versões). Só cresce.
- As linhas de `decisions`, `answers` e `survey` guardam na coluna `calls` os ids das chamadas que as produziram: as funções de
  gravação leem `attached()`, preenchido por quem juntou os ids com `collect()`.
- outputs/.../versions/<data>/: cópia de cada versão dos relatórios.
Segredos são redigidos antes de gravar.
"""
import contextlib
import hashlib
import json
import shutil
import threading
import time
import uuid
from functools import lru_cache
from pathlib import Path

from . import obs

_local = threading.local()
_writing = threading.Lock()


def calls_path(root: Path) -> Path:
    return root / "record" / "calls.jsonl"


@lru_cache
def tool_version() -> str:
    from .update import version
    return version()


# ---------------------------------------------------------------- chamadas a modelos

@contextlib.contextmanager
def call(model: str, messages: list[dict], params: dict):
    """Envolve uma chamada; quem chama põe a resposta em rec["response"]. Falhas também ficam registradas."""
    rec = {"id": uuid.uuid4().hex[:16], "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "run": obs.RUN_ID,
           "command": obs.command(), "tool": tool_version(), "model": model, "params": params,
           "messages": [dict(m) for m in messages]}
    previous = getattr(_local, "current", None)
    _local.current = rec
    start = time.time()
    try:
        yield rec
    except BaseException as e:
        rec["error"] = f"{type(e).__name__}: {e}"
        raise
    finally:
        _local.current = previous
        rec["secs"] = round(time.time() - start, 2)
        _write(rec)


def active() -> bool:
    return getattr(_local, "current", None) is not None


def note(**fields) -> None:
    """Acrescenta ao registro da chamada em andamento o que só o provedor sabe (modelo informado, versão do CLI)."""
    if active():
        _local.current.update(fields)


def _write(rec: dict) -> None:
    root = obs.root()
    if not root:
        return  # fora de um projeto não há pesquisa a registrar
    try:
        line = json.dumps(obs.redact(rec), ensure_ascii=False, default=str) + "\n"
        path = calls_path(root)
        with _writing:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line)
    except OSError as e:
        obs.error("record.write", e, call=rec["id"], model=rec["model"])
        return
    for ids in getattr(_local, "collecting", ()):
        ids.append(rec["id"])


def read_calls(root: Path) -> list[dict]:
    path = calls_path(root)
    if not path.exists():
        return []
    out = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError as e:  # linha cortada por queda de energia ou disco cheio
            obs.error("record.read", e, path=str(path), line=n)
    return out


@contextlib.contextmanager
def collect():
    """Junta os ids das chamadas feitas nesta thread dentro do bloco."""
    ids: list[str] = []
    outer = getattr(_local, "collecting", ())
    _local.collecting = (*outer, ids)
    try:
        yield ids
    finally:
        _local.collecting = outer


@contextlib.contextmanager
def attach(ids: list[str]):
    """O que for gravado no banco dentro do bloco veio destas chamadas."""
    previous = getattr(_local, "attached", None)
    _local.attached = ids
    try:
        yield
    finally:
        _local.attached = previous


def attached() -> str | None:
    ids = getattr(_local, "attached", None)
    return json.dumps(ids) if ids else None


def cached(con, kind: str, inputs: list, make, fresh: bool = False):
    """Saída de `make()` (JSON) guardada por [tipo, modelo, prompts]: entradas iguais devolvem o mesmo texto.

    `fresh` pede uma saída nova; a anterior continua na tabela `history`.
    """
    key = hashlib.sha256(json.dumps([kind, *inputs], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    if not fresh:
        r = con.execute("SELECT output FROM survey WHERE key=?", (key,)).fetchone()
        if r:
            return json.loads(r[0])
    with collect() as ids:
        out = make()
    con.execute("INSERT OR REPLACE INTO survey(key,kind,output,calls) VALUES(?,?,?,?)",
                (key, kind, json.dumps(out, ensure_ascii=False), json.dumps(ids) if ids else None))
    con.commit()
    return out


# ---------------------------------------------------------------- versões dos relatórios

def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _outputs(folder: Path) -> list[Path]:
    """Os arquivos da pasta e das figuras (não as subpastas de outros estudos nem as versões)."""
    return sorted(p for d in (folder, folder / "figures") if d.is_dir() for p in d.iterdir() if p.is_file())


REPORTS = ("mapping.md", "slr.md", "citations.md", "review.md")


def snapshot(folder: Path) -> Path | None:
    """Copia os arquivos atuais para versions/<data>/ se diferirem da última versão guardada. Devolve a pasta criada."""
    files = _outputs(folder)
    if not any(p.name in REPORTS for p in files):
        return None  # ainda não há relatório
    now = {str(p.relative_to(folder)): sha256(p) for p in files}
    versions = folder / "versions"
    last = max((d for d in versions.iterdir() if d.is_dir()), default=None) if versions.is_dir() else None
    if last and {str(p.relative_to(last)): sha256(p) for p in _outputs(last)} == now:
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target, n = versions / f"{stamp}-00", 0
    while target.exists():
        n += 1
        target = versions / f"{stamp}-{n:02}"
    for p in files:
        dest = target / p.relative_to(folder)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dest)
    return target
