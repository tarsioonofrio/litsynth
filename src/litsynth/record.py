"""Research record: each call to a model, the reusable answers and the versions of the reports.

- <project>/record/calls.jsonl: one line per call (prompt, answer, requested and reported model, versions). Only grows.
- The rows of `decisions`, `answers` and `survey` keep in the `calls` column the ids of the calls that produced them: the write
  functions read `attached()`, filled by whoever gathered the ids with `collect()`.
- outputs/.../versions/<date>/: copy of each version of the reports.
- record/responses.jsonl + record/http/: each database response (one line per request; compressed body, addressed by
  SHA-256). `query_runs`, `snow_runs` and `cite_runs` keep in the `responses` column the ids of those that produced the row.
- record/embeddings.jsonl and record/texts.jsonl: requested vectors and hash of the text extracted from each article.
Secrets are redacted before writing.

`replaying()` swaps the network and the models for what is recorded (used by `study replay`): a request without a recording is an error.
"""
import base64
import contextlib
import gzip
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


SECRET_PARAMS = {"api_key", "apikey", "mailto", "insttoken", "key", "access_token", "token"}


class ReplayMiss(RuntimeError):
    """In replay: there is no recording for the request (nothing is fetched outside)."""


def calls_path(root: Path) -> Path:
    return root / "record" / "calls.jsonl"


def responses_path(root: Path) -> Path:
    return root / "record" / "responses.jsonl"


def body_path(root: Path, sha: str) -> Path:
    return root / "record" / "http" / sha[:2] / f"{sha}.gz"


def embeddings_path(root: Path) -> Path:
    return root / "record" / "embeddings.jsonl"


def texts_path(root: Path) -> Path:
    return root / "record" / "texts.jsonl"


@lru_cache
def tool_version() -> str:
    from .update import version
    return version()


# ---------------------------------------------------------------- chamadas a modelos

@contextlib.contextmanager
def call(model: str, messages: list[dict], params: dict):
    """Wraps a call; the caller puts the answer in rec["response"]. Failures are recorded too."""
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
    """Adds to the record of the ongoing call what only the provider knows (reported model, CLI version)."""
    if active():
        _local.current.update(fields)


def _append(path: Path, rec: dict) -> None:
    line = json.dumps(rec, ensure_ascii=False, default=str) + "\n"
    with _writing:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line)


def _write(rec: dict) -> None:
    root = obs.root()
    if not root or _replay:
        return  # outside a project there is no research to record; replay is not new research
    try:
        _append(calls_path(root), obs.redact(rec))
    except OSError as e:
        obs.error("record.write", e, call=rec["id"], model=rec["model"])
        return
    for ids in getattr(_local, "collecting", ()):
        ids.append(rec["id"])


def read_lines(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError as e:  # line cut by a power failure or full disk
            obs.error("record.read", e, path=str(path), line=n)
    return out


def read_calls(root: Path) -> list[dict]:
    return read_lines(calls_path(root))


# ---------------------------------------------------------------- database responses

def clean_params(params, url: str = "") -> dict | None:
    """Request parameters without keys or e-mail: it is what is recorded and what identifies the request in replay."""
    if params is None:
        return None
    # in the Semantic Scholar bulk search, "token" is the page to continue from, not a credential: without it pages get confused
    secret = SECRET_PARAMS - {"token"} if url.endswith("/paper/search/bulk") else SECRET_PARAMS
    return obs.redact_data({k: v for k, v in dict(params).items() if k.lower() not in secret})


def request_key(method: str, url: str, params, body) -> str:
    data = [method.upper(), obs.redact_data(url), clean_params(params, url), obs.redact_data(body)]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def response(source: str, method: str, url: str, params, body, r=None, error: str = "") -> None:
    """Records the response of a request to a database. PDFs keep only the hash (the file is in pdfs/)."""
    root = obs.root()
    if not root or _replay:
        return
    rec = {"id": uuid.uuid4().hex[:16], "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "run": obs.RUN_ID, "command": obs.command(),
           "tool": tool_version(), "source": source, "method": method.upper(), "url": obs.redact_data(url),
           "params": clean_params(params, url), "body": obs.redact_data(body), "key": request_key(method, url, params, body)}
    try:
        if r is None:
            rec["error"] = obs.redact(error)  # error text, not data: broad masking
        else:
            content, kind = r.content, r.headers.get("content-type", "")
            rec |= {"status": r.status_code, "content_type": kind}
            textual = "pdf" not in kind and not content.startswith(b"%PDF")
            if textual:
                text = content.decode("utf-8", "surrogateescape")
                clean = obs.redact_data(text)
                rec["redacted"] = clean != text
                content = clean.encode("utf-8", "surrogateescape")
            rec |= {"sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content), "stored": textual}
            path = body_path(root, rec["sha256"])
            if textual and not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                partial = path.with_name(f"{path.name}.{rec['id']}.part")
                partial.write_bytes(gzip.compress(content, mtime=0))
                partial.replace(path)
        _append(responses_path(root), rec)
    except OSError as e:
        obs.error("record.response", e, source=source, url=url)
        return
    add_responses([rec["id"]])


def add_responses(ids: list[str]) -> None:
    for got in getattr(_local, "responses", ()):
        got.extend(ids)


@contextlib.contextmanager
def collect_responses():
    """Gathers the ids of the database responses obtained in this thread inside the block."""
    ids: list[str] = []
    outer = getattr(_local, "responses", ())
    _local.responses = (*outer, ids)
    try:
        yield ids
    finally:
        _local.responses = outer


def dumped(ids: list[str]) -> str | None:
    return json.dumps(list(dict.fromkeys(ids))) if ids else None


# ---------------------------------------------------------------- embeddings and extracted text

def embeddings(model: str, texts: list[str], vectors: list, revision: str = "") -> None:
    root = obs.root()
    if not root or _replay:
        return
    import numpy as np
    try:
        for text, v in zip(texts, vectors):
            _append(embeddings_path(root), {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "tool": tool_version(), "model": model,
                                            "revision": revision, "text_sha256": text_sha(text),
                                            "vector": base64.b64encode(np.asarray(v, dtype=np.float32).tobytes()).decode()})
    except OSError as e:
        obs.error("record.embeddings", e, model=model, n=len(texts))


def text_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()


_texts: dict[Path, set] = {}


def extracted(candidate_id: int, text: str, origin: str) -> None:
    """Records the hash of the text of an article that was (or will be) read by a model; if the extractor changed, another line appears."""
    root = obs.root()
    if not root or _replay:
        return
    import pymupdf
    path = texts_path(root)
    try:
        if path not in _texts:
            _texts[path] = {(x["candidate_id"], x["sha256"], x["extractor"]) for x in read_lines(path)}
        extractor = "arxiv-html" if origin == "html" else f"pymupdf {pymupdf.VersionBind}"
        sha = text_sha(text)
        if (candidate_id, sha, extractor) in _texts[path] and path.exists():
            return
        _append(path, {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "tool": tool_version(), "candidate_id": candidate_id,
                       "sha256": sha, "chars": len(text), "source": origin, "extractor": extractor})
        _texts[path].add((candidate_id, sha, extractor))
    except OSError as e:
        obs.error("record.text", e, candidate_id=candidate_id)


# ---------------------------------------------------------------- replay

_replay: "Replay | None" = None


class Replay:
    """What is recorded in `root`, looked up by the request. Among several equal ones the last counts (the earlier are attempts)."""

    def __init__(self, root: Path):
        self.root = root
        self.responses: dict[str, list[dict]] = {}
        for x in read_lines(responses_path(root)):
            if "status" in x:
                self.responses.setdefault(x["key"], []).append(x)
        self.calls: dict[str, list[dict]] = {}
        for c in read_calls(root):
            if "response" in c:
                self.calls.setdefault(self.call_key(c["model"], c["messages"]), []).append(c)
        self.vectors = {(x["model"], x["text_sha256"]): x["vector"] for x in read_lines(embeddings_path(root))}
        # ids linked to what is being checked: the same request may have been made again (study stability, new collection)
        self.prefer: set[str] = set()

    def pick(self, found: list[dict]) -> dict:
        """The recording linked to what is being checked; without a link, the last one."""
        return ([x for x in found if x["id"] in self.prefer] or found)[-1]

    @staticmethod
    def call_key(model: str, messages: list[dict]) -> str:
        return text_sha(json.dumps(obs.redact([model, messages]), ensure_ascii=False, sort_keys=True, default=str))

    def body(self, entry: dict) -> bytes:
        path = body_path(self.root, entry["sha256"])
        if not entry.get("stored") or not path.is_file():
            raise ReplayMiss(f"the response body of {entry['url']} is not recorded")
        data = gzip.decompress(path.read_bytes())
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise ReplayMiss(f"the recorded body of {entry['url']} does not match the SHA-256")
        return data


def replay_now() -> "Replay | None":
    return _replay


@contextlib.contextmanager
def replaying(source: Replay):
    global _replay
    previous, _replay = _replay, source
    try:
        yield source
    finally:
        _replay = previous


def replay_response(method: str, url: str, params, body) -> tuple[dict, bytes]:
    found = _replay.responses.get(request_key(method, url, params, body))
    if not found:
        raise ReplayMiss(f"no recorded response for {method} {obs.redact_data(url)} {clean_params(params)}")
    entry = _replay.pick(found)
    return entry, _replay.body(entry)


def replay_call(model: str, messages: list[dict]) -> str:
    found = _replay.calls.get(Replay.call_key(model, messages))
    if not found:
        raise ReplayMiss(f"no recorded call to {model} with this prompt")
    return _replay.pick(found)["response"]


def replay_vectors(model: str, texts: list[str]) -> list[list[float]]:
    import numpy as np
    out = []
    for text in texts:
        found = _replay.vectors.get((model, text_sha(text)))
        if found is None:
            raise ReplayMiss(f"no recorded embedding ({model}) for one of the texts")
        out.append(np.frombuffer(base64.b64decode(found), dtype=np.float32).tolist())
    return out


@contextlib.contextmanager
def collect():
    """Gathers the ids of the calls made in this thread inside the block."""
    ids: list[str] = []
    outer = getattr(_local, "collecting", ())
    _local.collecting = (*outer, ids)
    try:
        yield ids
    finally:
        _local.collecting = outer


@contextlib.contextmanager
def attach(ids: list[str]):
    """Whatever is saved to the database inside the block came from these calls."""
    previous = getattr(_local, "attached", None)
    _local.attached = ids
    try:
        yield
    finally:
        _local.attached = previous


def attached() -> str | None:
    ids = getattr(_local, "attached", None)
    return json.dumps(ids) if ids else None


def _cache_key(kind: str, inputs: list) -> str:
    return hashlib.sha256(json.dumps([kind, *inputs], ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def lookup(con, kind: str, inputs: list):
    """The output saved for these inputs, or None."""
    r = con.execute("SELECT output FROM survey WHERE key=?", (_cache_key(kind, inputs),)).fetchone()
    return json.loads(r[0]) if r else None


def keep(con, kind: str, inputs: list, out, calls: list[str]) -> None:
    con.execute("INSERT OR REPLACE INTO survey(key,kind,output,calls) VALUES(?,?,?,?)",
                (_cache_key(kind, inputs), kind, json.dumps(out, ensure_ascii=False), json.dumps(calls) if calls else None))
    con.commit()


def cached(con, kind: str, inputs: list, make, fresh: bool = False):
    """Output of `make()` (JSON) saved by [type, model, prompts]: equal inputs return the same text.

    `fresh` asks for a new output; the previous one stays in the `history` table.
    """
    if not fresh and (saved := lookup(con, kind, inputs)) is not None:
        return saved
    with collect() as ids:
        out = make()
    keep(con, kind, inputs, out, ids)
    return out


# ---------------------------------------------------------------- report versions

def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _outputs(folder: Path) -> list[Path]:
    """The files of the folder and of the figures (not the subfolders of other studies nor the versions)."""
    return sorted(p for d in (folder, folder / "figures") if d.is_dir() for p in d.iterdir() if p.is_file())


REPORTS = ("mapping.md", "slr.md", "citations.md", "review.md")  # there is a report to preserve


def snapshot(folder: Path) -> Path | None:
    """Copies the current files to versions/<date>/ if they differ from the last saved version. Returns the folder created."""
    files = _outputs(folder)
    if not any(p.name in REPORTS for p in files):
        return None  # there is no report yet
    def content(base: Path, found: list) -> dict:  # the HTML is only the formatting of the .md (menu, style): it does not make a new version
        return {str(p.relative_to(base)): sha256(p) for p in found if p.suffix != ".html"}

    versions = folder / "versions"
    last = max((d for d in versions.iterdir() if d.is_dir()), default=None) if versions.is_dir() else None
    if last and content(last, _outputs(last)) == content(folder, files):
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
