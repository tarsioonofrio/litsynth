"""`study set`: changes any field of a study's protocol.json and facets.json, with validation, version and reason.

It is the only editing door through the chat: the person types, or confirms an Advisor proposal after seeing before and after.
`litsynth.toml` and `.env` (credentials, addresses, models) are left out.
"""
import json
import re
from pathlib import Path
from typing import NamedTuple

from pydantic import ValidationError

from . import mapping, protocol, querystring

ALIASES = {"metodos": "methods", "métodos": "methods", "volume": "checkpoint", "detalhe": "deep_limit", "selecao": "selection_limit",
           "seleção": "selection_limit", "pergunta": "question", "perguntas": "research_questions", "inclusao": "inclusion",
           "inclusão": "inclusion", "exclusao": "exclusion", "exclusão": "exclusion", "consultas": "queries",
           "conhecidos": "known_papers", "qualidade": "quality", "extracao": "extraction", "extração": "extraction",
           "prioridades": "priorities", "facetas": "facets", "cruzamentos": "crosses", "alcance": "mapping_scope",
           "leitura": "mapping_reading", "scope": "mapping_scope", "reading": "mapping_reading"}
FACET_FILE = ("facets", "crosses")  # fields of facets.json; the others are from protocol.json
HIDDEN = ("summary", "summary_of")  # written by the program
INTS, DICTS = ("force_in", "force_out"), ("queries", "facets")  # item type of these lists (the others are text)
YEARS = ("year_from", "year_to")
STUDY = re.compile(r"[\w-]+")
USAGE = ("use study set FIELD VALUE (e.g. set years 2024; set methods review,mapping; set inclusion.2 text; set exclusion.+ text; "
         "set exclusion.3 -). study set shows the fields.")


class Change(NamedTuple):
    path: Path
    new: object  # Protocol or Scheme already validated
    approved: bool  # there is an approved version: the change becomes another version
    field: str
    before: str
    after: str
    what: str  # goes into the version reason
    warnings: list[str]


def _unquote(s: str) -> str:
    if len(s) >= 2 and s[0] == s[-1] and (s[0] == "'" or s[0] == '"' and '"' not in s[1:-1]):
        return s[1:-1]
    return s


def words(line: str) -> list[str]:
    """Arguments of `/study set ...` in the chat, with the literal value (the quotes of queries are not lost)."""
    rest = re.sub(r"^/study\s+set\b", "", line).strip()
    option = r"--(study|reason)(?:\s+|=)(\"[^\"]*\"|'[^']*'|[^\s\"']+)"
    options: list[str] = []
    while m := re.match(option + r"(?:\s+|$)", rest) or re.search(r"(?:^|\s)" + option + r"\s*$", rest):
        options += [f"--{m[1]}", _unquote(m[2])]
        rest = (rest[:m.start()] + rest[m.end():]).strip()
    parts = rest.split(None, 1)
    return ["set", *parts[:1], *([_unquote(parts[1])] if len(parts) > 1 else []), *options]


def _where(field: str) -> list[str]:
    parts = field.split(".")
    head = ALIASES.get(parts[0].lower(), parts[0].lower())
    known = [k for k in protocol.Protocol.model_fields if k not in HIDDEN]
    if head not in (*known, *FACET_FILE):
        raise SystemExit(f"litsynth: unknown field: {parts[0]}. Fields: years, {', '.join([*known, *FACET_FILE])}.")
    return [head, *parts[1:]]


def _index(node, seg: str, where: str):
    if isinstance(node, dict):
        if seg in node:
            return seg
    elif isinstance(node, list):
        if seg.isdigit() and 1 <= int(seg) <= len(node):
            return int(seg) - 1
        named = [i for i, x in enumerate(node) if isinstance(x, dict) and str(x.get("name", "")).lower() == seg.lower()]
        if named:
            return named[0]
    raise SystemExit(f"litsynth: {where}.{seg} does not exist" + (f" (items 1 to {len(node)})" if isinstance(node, list) else "") + ".")


def _json(value: str, where: str):
    try:
        return json.loads(value)
    except json.JSONDecodeError as e:
        raise SystemExit(f"litsynth: {where} needs valid JSON ({e.msg}, position {e.pos}).") from e


def _item(name: str, value: str):
    if name == "methods":
        got = protocol.parse_methods(value)
        if len(got) != 1:
            raise SystemExit("litsynth: add one method at a time (review, mapping or snowballing).")
        return got[0]
    if name in DICTS:
        return _json(value, name)
    if name in INTS:
        if not value.isdigit():
            raise SystemExit(f"litsynth: {name} takes article numbers.")
        return int(value)
    return value


def _convert(name: str, current, value: str):
    if isinstance(current, list):
        if value == "-":
            return []
        if value.startswith("["):
            return _json(value, name)
        if name == "methods":
            return protocol.parse_methods(value)
        if name in INTS:
            return [_item(name, x) for x in value.replace(" ", "").split(",") if x]
        raise SystemExit(f"litsynth: {name} is a list: use {name}.+ TEXT, {name}.2 TEXT, {name}.2 - or a JSON list.")
    if isinstance(current, dict):
        return _json(value, name)
    if isinstance(current, bool):
        got = {"yes": True, "y": True, "sim": True, "s": True, "true": True,
               "no": False, "n": False, "nao": False, "não": False, "false": False}.get(value.lower())
        if got is None:
            raise SystemExit(f"litsynth: {name} takes yes or no.")
        return got
    if isinstance(current, str):
        return value
    if name in YEARS and value.lower() in ("all", "todos", "-"):
        return None
    try:
        return int(value) if current is None or isinstance(current, int) else float(value)
    except ValueError as e:
        raise SystemExit(f"litsynth: {name} takes a number.") from e


def _years(value: str) -> tuple[int | None, int | None]:
    value = value.lower()
    m = re.fullmatch(r"(\d{4})(?:-(\d{4})?)?", value)
    first, last = (int(x) if x else None for x in m.groups()) if m else (None, None)
    if (value not in ("all", "todos") and not m) or (first and first < 1900) or (first and last and last < first):
        raise SystemExit("litsynth: use a year (2024 = from 2024 on), a range (2024-2026) or all")
    return first, last


def _show(v) -> str:
    if isinstance(v, list):
        if all(isinstance(x, str) and len(x) < 20 for x in v) and v:
            return ", ".join(v)
        return "".join(f"\n  {i}. {_show(x)}" for i, x in enumerate(v, 1)) or "(empty)"
    if isinstance(v, dict):
        return json.dumps(v, ensure_ascii=False)
    return "(empty)" if v in (None, "") else str(v)


def _short(v) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return s if len(s) <= 200 else s[:200] + " …"


def _edit(data: dict, parts: list[str], value: str) -> tuple[str, str, str, str]:
    """Changes `data` in place. Returns (field, before, after, what changed)."""
    shown = ".".join(parts)
    node = data
    for n, seg in enumerate(parts[:-1]):
        node = node[_index(node, seg, ".".join(parts[:n]) or "file")]
    last = parts[-1]
    if last == "+":
        if not isinstance(node, list):
            raise SystemExit(f"litsynth: {'.'.join(parts[:-1])} is not a list.")
        item = _item(parts[-2], value)
        before = _show(node)
        node.append(item)
        field = ".".join(parts[:-1])
        return field, before, _show(node), f"added to {field}: {_short(item)}"
    key = _index(node, last, ".".join(parts[:-1]) or "file")
    old = node[key]
    if isinstance(node, list):
        if value == "-":
            del node[key]
            return shown, _show(old), "(removed)", f"removed from {'.'.join(parts[:-1])}: {_short(old)}"
        new = _item(parts[-2], value)
    else:
        new = _convert(key, old, value)
    node[key] = new
    return shown, _show(old), _show(new), f"{shown} set to {_short(new)}"


def lost_decisions(con, study: str, base, new) -> int:
    """How many screening decisions stop being valid: changing the question, research questions, inclusion or exclusion redoes screening."""
    if new.criteria_hash() == base.criteria_hash():
        return 0
    return _has(con, "SELECT count(*) FROM decisions WHERE study=? AND phase IN ('title','fulltext')", study) or \
        _has(con, "SELECT count(*) FROM decisions WHERE study=?", study)


def changed_fields(base, new) -> list[str]:
    old, now = base.model_dump(), new.model_dump()
    return [k for k in now if old.get(k) != now[k]]


def criteria_changes(base, new) -> list[str]:
    """Which criteria fields changed, so the person sees what redoes the screening."""
    return [f for f in ("question", "research_questions", "inclusion", "exclusion") if getattr(base, f) != getattr(new, f)]


def exclusion_not_in_search(base, new) -> list[str]:
    """New exclusion criteria while the queries stayed the same (issue #3): the databases keep returning what the person
    excluded, and only the screening removes it. The person should know, instead of finding it in the results."""
    if base.queries != new.queries:
        return []
    return [t for t in new.exclusion if t not in base.exclusion]


def _has(con, sql: str, *args) -> int:
    return con.execute(sql, args).fetchone()[0]


def _plan_facets(con, root: Path, study: str, parts: list[str], value: str) -> Change:
    path = root / "outputs" / study / "facets.json"
    if not path.exists():
        raise SystemExit(f"litsynth: {path} does not exist; run study facets.")
    try:
        draft = mapping.Scheme.model_validate_json(path.read_text())
    except ValidationError as e:
        raise SystemExit(f"litsynth: invalid {path}: {str(e)[:400]}") from e
    row = con.execute("SELECT json FROM schemes WHERE study=? ORDER BY version DESC LIMIT 1", (study,)).fetchone()
    if row and mapping.Scheme.model_validate_json(row[0]) != draft:
        raise SystemExit(f"litsynth: {path} has unapproved edits; approve them (study facets approve --reason) or undo them first")
    data = draft.model_dump()
    field, before, after, what = _edit(data, parts, value)
    try:
        new = mapping.Scheme.model_validate(data)
    except ValidationError as e:
        raise SystemExit(f"litsynth: invalid value for {field}: {str(e)[:400]}") from e
    if new.problems():
        raise SystemExit("litsynth: the change would leave the scheme with problems:\n  - " + "\n  - ".join(new.problems()))
    warnings = []
    if row and new.version() != draft.version() and _has(con, "SELECT count(*) FROM answers WHERE study=? AND kind='classification'", study):
        warnings.append("with other categories, the classification of the articles would have to be redone.")
    return Change(path, new, bool(row), field, before, after, what, warnings if new != draft else [])


def _queries(base, value: str) -> list[dict]:
    """`queries.+ ieee` (the same search in another database) or `queries.+ ieee: STRING`."""
    m = re.fullmatch(r"(scopus|openalex|arxiv|semanticscholar|dblp|ieee|acm|google_scholar|crossref|mdpi)(?:\s*:\s*(.+))?", value, re.S)
    if not m:
        raise SystemExit("litsynth: use queries.+ DATABASE (dblp, google_scholar, ieee...) or queries.+ DATABASE: SEARCH STRING")
    source, text = m[1], (m[2] or "").strip()
    if text:
        return [{"source": source, "query": text, "origin": "string"}]
    mine = [querystring.convert(q, source) for q in base.user_queries]
    if not mine or not all(mine):  # the plain boolean queries of OpenAlex serve as they are
        mine = [querystring.convert(q.query, source) for q in base.queries if q.source == "openalex"]
    if not mine or not all(mine):
        raise SystemExit(f"litsynth: I cannot derive the {source} search by rule; write it: queries.+ {source}: SEARCH STRING")
    new = [{"source": source, "query": q, "origin": "adapted"} for q in mine
           if (source, q) not in {(x.source, x.query) for x in base.queries}]
    if not new:
        raise SystemExit(f"litsynth: the plan already has these {source} searches.")
    return new


def plan(con, root: Path, study: str, field: str, value: str) -> Change:
    """Validates the change without writing anything."""
    if not STUDY.fullmatch(study):
        raise SystemExit(f"litsynth: invalid study name: {study!r}")
    value = value.strip()
    years = field.lower() in ("years", "anos")
    parts = ["years"] if years else _where(field)
    if parts[0] in FACET_FILE:
        return _plan_facets(con, root, study, parts, value)
    path = root / "outputs" / study / "protocol.json"
    cur = protocol.latest(con, study)
    try:
        draft = protocol.stored(path.read_text()) if path.exists() else None
    except ValidationError as e:
        if not cur:
            raise SystemExit(f"litsynth: invalid {path}: {str(e)[:400]}") from e
        draft = False
    if not cur and not draft:
        protocol.require(con, study)
    base = cur[1] if cur else draft
    data = base.model_dump()
    if parts == ["queries", "+"] and not value.startswith("{"):
        field = "queries"
        parts, value = ["queries"], json.dumps(data["queries"] + _queries(base, value))
    if years:
        first, last = _years(value)
        before = f"{base.year_from or 'any'} to {base.year_to or 'any'}"
        data |= {"year_from": first, "year_to": last}
        field, after = "years", f"{first or 'any'} to {last or 'any'}"
        what = f"publication years set to {first or 'any'} to {last or 'any'}"
    else:
        field, before, after, what = _edit(data, parts, value)
    try:
        new = protocol.Protocol.model_validate(data)
    except ValidationError as e:
        raise SystemExit(f"litsynth: invalid value for {field}: {str(e)[:400]}") from e
    if cur and draft is not None and draft not in (base, new):
        raise SystemExit(f"litsynth: {path} has unapproved edits; approve them (study approve --reason) or undo them first")
    if cur and new.problems():
        raise SystemExit("litsynth: the change would leave the protocol incomplete:\n  - " + "\n  - ".join(new.problems()))
    if new.queries != base.queries and protocol.missing_key(new):
        raise SystemExit(f"litsynth: {protocol.NO_SCOPUS}.")
    warnings = []
    if cur and new != base:
        if decided := lost_decisions(con, study, base, new):
            warnings.append(f"the {decided} recorded screening decisions stop being valid for the new criteria: screening would be "
                            "redone (going back to the previous value recovers them).")
        if (new.quality, new.extraction) != (base.quality, base.extraction) and _has(
                con, "SELECT count(*) FROM answers WHERE study=? AND kind IN ('quality','extraction')", study):
            warnings.append("the changed quality assessment or extraction would have to be redone.")
        if _has(con, "SELECT count(*) FROM meta WHERE key IN (?,?)", f"report:{study}:slr", f"report:{study}:mapping"):
            warnings.append("the reports already written now count as outdated: /auto will want to redo them.")
    return Change(path, new, bool(cur), field, before, after, what, warnings)


def preview(change: Change) -> str:
    return "\n".join([f"  {change.field}", f"    before: {change.before}".replace("\n  ", "\n      "),
                      f"    after:  {change.after}".replace("\n  ", "\n      "), *(f"  Warning: {w}" for w in change.warnings)])


def apply(con, root: Path, study: str, field: str, value: str, reason: str = "") -> str:
    """Writes the change; with an already approved version, creates the next one with the reason in the history."""
    c = plan(con, root, study, field, value)
    facets = isinstance(c.new, mapping.Scheme)
    if c.approved:
        old = mapping.scheme(con, study) if facets else protocol.require(con, study)
        if c.new == old:
            return "It is already like this; nothing changed."
    c.path.write_text(c.new.model_dump_json(indent=2))
    warned = "".join(f"\n  Warning: {w}" for w in c.warnings)
    if not c.approved:
        return f"Draft changed ({c.what}). " + ("Review it and run study facets approve." if facets else
                                                    "It is not approved yet: /auto asks for approval.") + warned
    screened = not facets and _has(con, "SELECT count(*) FROM decisions WHERE study=?", study)
    why = f"{protocol.POST_HOC + ' (after screening)' if screened else 'Changed'} by the author: {c.what}"
    why += f" ({reason.strip()})" if reason.strip() else ""
    if facets:
        number, _ = mapping.approve(con, root, study, why)
        return f"Facets v{number}: {c.what}.{warned}"
    number, _ = protocol.approve(con, root, study, why)
    return f"Protocol v{number}: {c.what}.{warned}"


def show(con, root: Path, study: str, field: str | None = None) -> str:
    """The current fields and values (lists numbered from 1)."""
    if not STUDY.fullmatch(study):
        raise SystemExit(f"litsynth: invalid study name: {study!r}")
    data: dict = {}
    cur = protocol.latest(con, study)
    path = root / "outputs" / study / "protocol.json"
    try:
        if cur or path.exists():
            data |= (cur[1] if cur else protocol.stored(path.read_text())).model_dump(exclude=set(HIDDEN))
        facets = root / "outputs" / study / "facets.json"
        if facets.exists():
            data |= mapping.Scheme.model_validate_json(facets.read_text()).model_dump()
    except ValidationError as e:
        raise SystemExit(f"litsynth: invalid study file: {str(e)[:400]}") from e
    if not data:
        protocol.require(con, study)
    if field:
        parts = ["year_from"] if field.lower() in ("years", "anos") else _where(field)
        node = data
        for n, seg in enumerate(parts):
            node = node[_index(node, seg, ".".join(parts[:n]) or "file")]
        return f"{'.'.join(parts)}: {_show(node)}"
    return "\n".join([f"Fields of the study '{study}' (change with study set FIELD VALUE):",
                      *(f"{k}: {_show(v)}" for k, v in data.items()), "", USAGE])
