"""`study set`: muda qualquer campo do protocol.json e do facets.json de um estudo, com validação, versão e motivo.

É a única porta de edição pelo chat: a pessoa digita, ou confirma uma proposta do Advisor depois de ver o antes e depois.
`litsynth.toml` e `.env` (credenciais, endereços, modelos) ficam de fora.
"""
import json
import re
from pathlib import Path
from typing import NamedTuple

from pydantic import ValidationError

from . import mapping, protocol

ALIASES = {"metodos": "methods", "métodos": "methods", "volume": "checkpoint", "detalhe": "deep_limit", "selecao": "selection_limit",
           "seleção": "selection_limit", "pergunta": "question", "perguntas": "research_questions", "inclusao": "inclusion",
           "inclusão": "inclusion", "exclusao": "exclusion", "exclusão": "exclusion", "consultas": "queries",
           "conhecidos": "known_papers", "qualidade": "quality", "extracao": "extraction", "extração": "extraction",
           "prioridades": "priorities", "facetas": "facets", "cruzamentos": "crosses", "alcance": "mapping_scope",
           "leitura": "mapping_reading"}
FACET_FILE = ("facets", "crosses")  # campos do facets.json; os demais são do protocol.json
HIDDEN = ("summary", "summary_of")  # escritos pelo programa
INTS, DICTS = ("force_in", "force_out"), ("queries", "facets")  # tipo dos itens destas listas (as outras são de texto)
YEARS = ("year_from", "year_to")
STUDY = re.compile(r"[\w-]+")
USAGE = ("use study set CAMPO VALOR (ex.: set anos 2024; set metodos review,mapping; set inclusao.2 texto; set exclusao.+ texto; "
         "set exclusao.3 -). study set mostra os campos.")


class Change(NamedTuple):
    path: Path
    new: object  # Protocol ou Scheme já validado
    approved: bool  # já há versão aprovada: a mudança vira outra versão
    field: str
    before: str
    after: str
    what: str  # entra no motivo da versão
    warnings: list[str]


def _unquote(s: str) -> str:
    if len(s) >= 2 and s[0] == s[-1] and (s[0] == "'" or s[0] == '"' and '"' not in s[1:-1]):
        return s[1:-1]
    return s


def words(line: str) -> list[str]:
    """Argumentos de `/study set ...` no chat, com o valor literal (as aspas das consultas não se perdem)."""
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
        raise SystemExit(f"litsynth: campo desconhecido: {parts[0]}. Campos: anos, {', '.join([*known, *FACET_FILE])}.")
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
    raise SystemExit(f"litsynth: {where}.{seg} não existe" + (f" (itens de 1 a {len(node)})" if isinstance(node, list) else "") + ".")


def _json(value: str, where: str):
    try:
        return json.loads(value)
    except json.JSONDecodeError as e:
        raise SystemExit(f"litsynth: {where} pede JSON válido ({e.msg}, posição {e.pos}).") from e


def _item(name: str, value: str):
    if name == "methods":
        got = protocol.parse_methods(value)
        if len(got) != 1:
            raise SystemExit("litsynth: acrescente um método por vez (review, mapping ou snowballing).")
        return got[0]
    if name in DICTS:
        return _json(value, name)
    if name in INTS:
        if not value.isdigit():
            raise SystemExit(f"litsynth: {name} recebe números de artigos.")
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
        raise SystemExit(f"litsynth: {name} é uma lista: use {name}.+ TEXTO, {name}.2 TEXTO, {name}.2 - ou uma lista JSON.")
    if isinstance(current, dict):
        return _json(value, name)
    if isinstance(current, bool):
        got = {"sim": True, "s": True, "true": True, "nao": False, "não": False, "n": False, "false": False}.get(value.lower())
        if got is None:
            raise SystemExit(f"litsynth: {name} recebe sim ou nao.")
        return got
    if isinstance(current, str):
        return value
    if name in YEARS and value.lower() in ("todos", "-"):
        return None
    try:
        return int(value) if current is None or isinstance(current, int) else float(value)
    except ValueError as e:
        raise SystemExit(f"litsynth: {name} recebe um número.") from e


def _years(value: str) -> tuple[int | None, int | None]:
    value = value.lower()
    m = re.fullmatch(r"(\d{4})(?:-(\d{4})?)?", value)
    first, last = (int(x) if x else None for x in m.groups()) if m else (None, None)
    if (value != "todos" and not m) or (first and first < 1900) or (first and last and last < first):
        raise SystemExit("litsynth: use um ano (2024 = de 2024 em diante), um intervalo (2024-2026) ou todos")
    return first, last


def _show(v) -> str:
    if isinstance(v, list):
        if all(isinstance(x, str) and len(x) < 20 for x in v) and v:
            return ", ".join(v)
        return "".join(f"\n  {i}. {_show(x)}" for i, x in enumerate(v, 1)) or "(vazio)"
    if isinstance(v, dict):
        return json.dumps(v, ensure_ascii=False)
    return "(vazio)" if v in (None, "") else str(v)


def _short(v) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return s if len(s) <= 200 else s[:200] + " …"


def _edit(data: dict, parts: list[str], value: str) -> tuple[str, str, str, str]:
    """Muda `data` no lugar. Devolve (campo, antes, depois, o que mudou)."""
    shown = ".".join(parts)
    node = data
    for n, seg in enumerate(parts[:-1]):
        node = node[_index(node, seg, ".".join(parts[:n]) or "arquivo")]
    last = parts[-1]
    if last == "+":
        if not isinstance(node, list):
            raise SystemExit(f"litsynth: {'.'.join(parts[:-1])} não é uma lista.")
        item = _item(parts[-2], value)
        before = _show(node)
        node.append(item)
        field = ".".join(parts[:-1])
        return field, before, _show(node), f"added to {field}: {_short(item)}"
    key = _index(node, last, ".".join(parts[:-1]) or "arquivo")
    old = node[key]
    if isinstance(node, list):
        if value == "-":
            del node[key]
            return shown, _show(old), "(removido)", f"removed from {'.'.join(parts[:-1])}: {_short(old)}"
        new = _item(parts[-2], value)
    else:
        new = _convert(key, old, value)
    node[key] = new
    return shown, _show(old), _show(new), f"{shown} set to {_short(new)}"


def lost_decisions(con, study: str, base, new) -> int:
    """Quantas decisões de triagem deixam de valer: mudar a pergunta, as perguntas de pesquisa, a inclusão ou a exclusão refaz a triagem."""
    if new.criteria_hash() == base.criteria_hash():
        return 0
    return _has(con, "SELECT count(*) FROM decisions WHERE study=? AND phase IN ('title','fulltext')", study) or \
        _has(con, "SELECT count(*) FROM decisions WHERE study=?", study)


def changed_fields(base, new) -> list[str]:
    old, now = base.model_dump(), new.model_dump()
    return [k for k in now if old.get(k) != now[k]]


def criteria_changes(base, new) -> list[str]:
    """Quais campos de critério mudaram, para a pessoa ver o que refaz a triagem."""
    return [f for f in ("question", "research_questions", "inclusion", "exclusion") if getattr(base, f) != getattr(new, f)]


def _has(con, sql: str, *args) -> int:
    return con.execute(sql, args).fetchone()[0]


def _plan_facets(con, root: Path, study: str, parts: list[str], value: str) -> Change:
    path = root / "outputs" / study / "facets.json"
    if not path.exists():
        raise SystemExit(f"litsynth: {path} não existe; rode study facets.")
    try:
        draft = mapping.Scheme.model_validate_json(path.read_text())
    except ValidationError as e:
        raise SystemExit(f"litsynth: {path} inválido: {str(e)[:400]}") from e
    row = con.execute("SELECT json FROM schemes WHERE study=? ORDER BY version DESC LIMIT 1", (study,)).fetchone()
    if row and mapping.Scheme.model_validate_json(row[0]) != draft:
        raise SystemExit(f"litsynth: {path} tem edições não aprovadas; aprove-as (study facets approve --reason) ou desfaça antes")
    data = draft.model_dump()
    field, before, after, what = _edit(data, parts, value)
    try:
        new = mapping.Scheme.model_validate(data)
    except ValidationError as e:
        raise SystemExit(f"litsynth: valor inválido para {field}: {str(e)[:400]}") from e
    if new.problems():
        raise SystemExit("litsynth: a mudança deixaria o esquema com problemas:\n  - " + "\n  - ".join(new.problems()))
    warnings = []
    if row and new.version() != draft.version() and _has(con, "SELECT count(*) FROM answers WHERE study=? AND kind='classification'", study):
        warnings.append("com outras categorias, a classificação dos artigos teria de ser refeita.")
    return Change(path, new, bool(row), field, before, after, what, warnings if new != draft else [])


def plan(con, root: Path, study: str, field: str, value: str) -> Change:
    """Valida a mudança sem gravar nada."""
    if not STUDY.fullmatch(study):
        raise SystemExit(f"litsynth: nome de estudo inválido: {study!r}")
    value = value.strip()
    years = field.lower() == "anos"
    parts = ["anos"] if years else _where(field)
    if parts[0] in FACET_FILE:
        return _plan_facets(con, root, study, parts, value)
    path = root / "outputs" / study / "protocol.json"
    cur = protocol.latest(con, study)
    try:
        draft = protocol.Protocol.model_validate_json(path.read_text()) if path.exists() else None
    except ValidationError as e:
        if not cur:
            raise SystemExit(f"litsynth: {path} inválido: {str(e)[:400]}") from e
        draft = False
    if not cur and not draft:
        protocol.require(con, study)
    base = cur[1] if cur else draft
    data = base.model_dump()
    if years:
        first, last = _years(value)
        before = f"{base.year_from or 'qualquer'} a {base.year_to or 'qualquer'}"
        data |= {"year_from": first, "year_to": last}
        field, after = "anos", f"{first or 'qualquer'} a {last or 'qualquer'}"
        what = f"publication years set to {first or 'any'} to {last or 'any'}"
    else:
        field, before, after, what = _edit(data, parts, value)
    try:
        new = protocol.Protocol.model_validate(data)
    except ValidationError as e:
        raise SystemExit(f"litsynth: valor inválido para {field}: {str(e)[:400]}") from e
    if cur and draft is not None and draft not in (base, new):
        raise SystemExit(f"litsynth: {path} tem edições não aprovadas; aprove-as (study approve --reason) ou desfaça antes")
    if cur and new.problems():
        raise SystemExit("litsynth: a mudança deixaria o protocolo incompleto:\n  - " + "\n  - ".join(new.problems()))
    if new.queries != base.queries and protocol.missing_key(new):
        raise SystemExit(f"litsynth: {protocol.NO_SCOPUS}.")
    warnings = []
    if cur and new != base:
        if decided := lost_decisions(con, study, base, new):
            warnings.append(f"as {decided} decisões de triagem registradas deixam de valer para os novos critérios: a triagem seria "
                            "refeita (voltar ao valor anterior as recupera).")
        if (new.quality, new.extraction) != (base.quality, base.extraction) and _has(
                con, "SELECT count(*) FROM answers WHERE study=? AND kind IN ('quality','extraction')", study):
            warnings.append("a avaliação de qualidade ou a extração alterada teria de ser refeita.")
        if _has(con, "SELECT count(*) FROM meta WHERE key IN (?,?)", f"report:{study}:slr", f"report:{study}:mapping"):
            warnings.append("os relatórios já escritos passam a contar como desatualizados: o /auto vai querer refazê-los.")
    return Change(path, new, bool(cur), field, before, after, what, warnings)


def preview(change: Change) -> str:
    return "\n".join([f"  {change.field}", f"    antes:  {change.before}".replace("\n  ", "\n      "),
                      f"    depois: {change.after}".replace("\n  ", "\n      "), *(f"  Atenção: {w}" for w in change.warnings)])


def apply(con, root: Path, study: str, field: str, value: str, reason: str = "") -> str:
    """Grava a mudança; com versão já aprovada, cria a próxima com o motivo no histórico."""
    c = plan(con, root, study, field, value)
    facets = isinstance(c.new, mapping.Scheme)
    if c.approved:
        old = mapping.scheme(con, study) if facets else protocol.require(con, study)
        if c.new == old:
            return "Já está assim; nada mudou."
    c.path.write_text(c.new.model_dump_json(indent=2))
    warned = "".join(f"\n  Atenção: {w}" for w in c.warnings)
    if not c.approved:
        return f"Rascunho alterado ({c.what}). " + ("Revise e rode study facets approve." if facets else
                                                    "Ainda não foi aprovado: o /auto pede a aprovação.") + warned
    screened = not facets and _has(con, "SELECT count(*) FROM decisions WHERE study=?", study)
    why = f"{protocol.POST_HOC + ' (after screening)' if screened else 'Changed'} by the author: {c.what}"
    why += f" ({reason.strip()})" if reason.strip() else ""
    if facets:
        number, _ = mapping.approve(con, root, study, why)
        return f"Facetas v{number}: {c.what}.{warned}"
    number, _ = protocol.approve(con, root, study, why)
    return f"Protocolo v{number}: {c.what}.{warned}"


def show(con, root: Path, study: str, field: str | None = None) -> str:
    """Os campos e valores atuais (listas numeradas a partir de 1)."""
    if not STUDY.fullmatch(study):
        raise SystemExit(f"litsynth: nome de estudo inválido: {study!r}")
    data: dict = {}
    cur = protocol.latest(con, study)
    path = root / "outputs" / study / "protocol.json"
    try:
        if cur or path.exists():
            data |= (cur[1] if cur else protocol.Protocol.model_validate_json(path.read_text())).model_dump(exclude=set(HIDDEN))
        facets = root / "outputs" / study / "facets.json"
        if facets.exists():
            data |= mapping.Scheme.model_validate_json(facets.read_text()).model_dump()
    except ValidationError as e:
        raise SystemExit(f"litsynth: arquivo do estudo inválido: {str(e)[:400]}") from e
    if not data:
        protocol.require(con, study)
    if field:
        parts = ["year_from"] if field.lower() == "anos" else _where(field)
        node = data
        for n, seg in enumerate(parts):
            node = node[_index(node, seg, ".".join(parts[:n]) or "arquivo")]
        return f"{'.'.join(parts)}: {_show(node)}"
    return "\n".join([f"Campos do estudo '{study}' (mude com study set CAMPO VALOR):",
                      *(f"{k}: {_show(v)}" for k, v in data.items()), "", USAGE])
