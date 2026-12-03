"""Protocolo de um estudo: o Advisor propõe, o usuário edita e aprova; aprovado, só muda com versão nova e motivo."""
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from .. import obs
from ..llm import chat_model
from ..tools.search.common import norm_doi, norm_title
from . import querystring

METHODS = {"review": "review", "revisao": "review", "revisão": "review", "slr": "review", "mapeamento": "mapping", "mapping": "mapping", "sms": "mapping", "snowballing": "snowballing"}
DATABASES = ("scopus", "openalex", "arxiv")
NO_HUMAN = ("No human verification: study selection and data were produced by language models and were not checked by a person. "
            "The result is an automated, AI-assisted review, not a systematic review in the methodological sense.")
POST_HOC = "Post hoc amendment"  # começo do motivo de uma mudança feita depois de ver os resultados
NO_SCOPUS = ("há consultas ao Scopus, mas ELSEVIER_API_KEY não está definida: configure a chave em ~/.config/litsynth/env "
             "ou retire essas consultas")


def available() -> tuple[str, ...]:
    """Bases utilizáveis nesta máquina (o Scopus exige chave)."""
    return tuple(d for d in DATABASES if d != "scopus" or os.environ.get("ELSEVIER_API_KEY"))


def missing_key(p: "Protocol") -> bool:
    return "scopus" not in available() and any(q.source == "scopus" for q in p.queries)


class Query(BaseModel):
    source: Literal["scopus", "openalex", "arxiv"]
    query: str
    origin: str = ""  # "string": sua string convertida por regra; "adapted": adaptada pelo Advisor; "": proposta


class Picoc(BaseModel):
    population: str = ""
    intervention: str = ""
    comparison: str = ""
    outcome: str = ""
    context: str = ""


class Protocol(BaseModel):
    methods: list[Literal["review", "mapping", "snowballing"]]
    question: str
    research_questions: list[str] = Field(default_factory=list)
    picoc: Picoc = Field(default_factory=Picoc)
    inclusion: list[str] = Field(default_factory=list)
    exclusion: list[str] = Field(default_factory=list)
    queries: list[Query] = Field(default_factory=list)
    year_from: int | None = None
    year_to: int | None = None
    known_papers: list[str] = Field(default_factory=list)  # DOI ou título que a busca deveria achar (informados pelo usuário)
    max_per_query: int = 2000
    user_queries: list[str] = Field(default_factory=list)  # strings de busca escritas pelo usuário, literais
    summary: str = ""  # resumo em português, escrito pelo Advisor para a aprovação
    summary_of: str = ""  # a que conteúdo o resumo se refere (não é mostrado se o protocolo mudar por fora)
    human_check: bool = False  # True: a pessoa confere amostras (exigido para chamar o resultado de revisão sistemática)
    pilot: int = 0  # >0: ensaio com só os primeiros N resultados de cada consulta (não vale como revisão)
    checkpoint: int = 200  # /auto para e pergunta quando mais artigos que isto iriam para as etapas caras (0: nunca)
    deep_limit: int = 60  # revisão: estudos discutidos em detalhe na redação; os demais ficam nas tabelas (0: todos)
    selection_limit: int = 0  # >0: só os N mais prioritários seguem para a leitura completa (study/select.py)
    selection_weight: float = 0.7  # peso da aderência (notas do modelo); o resto são metadados
    priorities: list[str] = Field(default_factory=list)  # o que a pessoa considera mais importante
    force_in: list[int] = Field(default_factory=list)  # ids que a pessoa manda entrar na seleção
    force_out: list[int] = Field(default_factory=list)
    # mapeamento: "all" cobre todos os elegíveis (sem o corte da seleção, e os aceitos pelo resumo que não foram lidos)
    mapping_scope: Literal["selected", "all"] = "selected"
    mapping_reading: Literal["fulltext", "excerpts", "abstract"] = "fulltext"  # texto completo quando houver (senão o resumo); só
    # os trechos escolhidos por embeddings (mais título e resumo); ou só título e resumo
    max_per_paper: int = 2000  # snowballing: referências ou citações de um artigo
    quality: list[str] = Field(default_factory=list)  # revisão: perguntas de qualidade (yes/partial/no)
    extraction: list[str] = Field(default_factory=list)  # revisão: campos do formulário de extração
    sample_fraction: float = 0.10
    sample_min: int = 30
    max_error: float = 0.05
    seed: int = 1

    @field_validator("methods", mode="before")
    @classmethod
    def _old_name(cls, value):  # protocolos gravados como "review"
        return ["review" if m == "slr" else m for m in value] if isinstance(value, list) else value

    @field_validator("mapping_scope", "mapping_reading", mode="before")
    @classmethod
    def _in_portuguese(cls, value):
        words = {"todos": "all", "selecionados": "selected", "selecao": "selected", "seleção": "selected", "resumo": "abstract", "trechos": "excerpts", "trecho": "excerpts", "embeddings": "excerpts",
                 "embedding": "excerpts",
                 "titulo e resumo": "abstract", "texto": "fulltext", "texto completo": "fulltext", "completo": "fulltext",
                 "completa": "fulltext", "tudo": "all", "todo": "all"}
        return words.get(value.strip().lower(), value.strip().lower()) if isinstance(value, str) else value

    def criteria_hash(self) -> str:
        """Muda quando muda o que a triagem julga; decisões antigas deixam de valer."""
        data = [self.question, self.research_questions, self.inclusion, self.exclusion]
        return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()[:12]

    def summary_key(self) -> str:
        data = [self.criteria_hash(), [q.model_dump(exclude={"origin"}) for q in self.queries], self.year_from, self.year_to,
                ["slr" if m == "review" else m for m in self.methods]]  # a chave não muda com o nome novo
        return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()[:12]

    def problems(self) -> list[str]:
        out = []
        if not self.methods:
            out.append("nenhum método escolhido")
        if not self.inclusion or not self.exclusion:
            out.append("faltam critérios de inclusão ou de exclusão")
        if set(self.methods) & {"review", "mapping"} and not self.research_questions:
            out.append("faltam perguntas de pesquisa (research_questions)")
        if "review" in self.methods and not all((self.picoc.population, self.picoc.intervention, self.picoc.outcome)):
            out.append("revisão: preencha ao menos população, intervenção e resultado (picoc)")
        if "review" in self.methods and (not self.quality or not self.extraction):
            out.append("revisão: preencha quality (perguntas de qualidade) e extraction (campos a extrair)")
        if not self.queries and not ("snowballing" in self.methods and self.known_papers):
            out.append("sem consultas às bases (só o snowballing dispensa, com o conjunto inicial em known_papers)")
        for q in self.queries:
            text = q.query
            if text.count("(") != text.count(")") or text.count('"') % 2:
                out.append(f"{q.source}: parênteses ou aspas sem par em {text!r}")
            if q.source == "openalex" and "," in text:
                out.append(f"openalex: vírgula não é aceita na consulta {text!r}")
            if q.source == "arxiv" and not any(p in text for p in ("all:", "ti:", "abs:", "cat:")):
                out.append(f"arxiv: use prefixos de campo (all:, ti:, abs:) em {text!r}")
        if not 0 < self.sample_fraction <= 1 or not 0 <= self.max_error < 1:
            out.append("sample_fraction deve estar em (0, 1] e max_error em [0, 1)")
        return out


SYSTEM = """You are the Advisor preparing the PROTOCOL of a literature study (computer architecture / AI accelerators).
- Write question, research_questions, picoc, inclusion and exclusion in English; each criterion is one testable sentence.
- mapping asks broad questions (what exists, how it is distributed, how it evolved); review asks focused, answerable questions.
- queries: for EACH database (scopus, openalex, arxiv) write boolean queries expressing the same logic, in its own syntax:
  scopus: TITLE-ABS-KEY(("a" OR "b") AND "c")
  openalex: ("a" OR "b") AND "c"        (searched in title and abstract; uppercase operators; no commas, no field names)
  arxiv: (abs:"a" OR abs:"b") AND abs:c   (field prefixes all:, ti:, abs:; operators AND, OR, ANDNOT)
  Use synonyms and spelling variants. Prefer a few precise queries over one huge query.
- methods: infer from the user's text how the papers are obtained and how they are analysed. Acquisition: database search
  (write `queries`) and/or snowballing (include "snowballing" in methods; leave `queries` empty if the user wants ONLY
  snowballing). Analysis: "mapping" and/or "review" (systematic review). If the text does not say: database search and "review".
- user_queries: every search string the user wrote (boolean expression), copied LITERALLY, character by character; empty
  if none. Do not put your own queries here.
- known_papers: EVERY paper the user mentions as seed, reference or must-have, one entry each: the title exactly as written,
  or the DOI, or the arXiv identifier as "arXiv:2009.14794" (also from links). ONLY what the user wrote: NEVER invent papers,
  authors or DOIs.
- When review is chosen: `quality` = 5 to 8 questions answerable with yes/partial/no about the reliability of one study
  (comparison fairness, measurement method, reporting, reproducibility); `extraction` = the data fields needed to answer the
  research questions, each a short name with units and conditions to record. Otherwise leave both empty.
- `summary`: in Brazilian Portuguese, plain language, 4 to 7 short lines starting with "- ": what will be researched, what
  enters the review, what stays out, years if any. No acronyms without explanation, no query syntax. It must say the same as the
  English fields, adding nothing. Leave `summary_of` empty.
- Do not prefix items with numbers or labels (the tool numbers them).
- Do not add criteria about full-text availability or duplicates: the tool counts those separately.
- Leave the numeric sampling settings at their defaults. Set years only if the user asked; otherwise null."""


_ARXIV = re.compile(r"\b(\d{4}\.\d{4,5})(?:v\d+)?\b")


def arxiv_ref(ref: str) -> str | None:
    """Identificador arXiv, se a referência for um (arXiv:..., link ou DOI do arXiv)."""
    m = _ARXIV.search(ref) if re.search(r"(?i)arxiv", ref) or _ARXIV.fullmatch(ref.strip()) else None
    return m.group(1) if m else None


def cited(ref: str, text: str) -> bool:
    """A referência está mesmo no texto do usuário? Compara arXiv ID, DOI ou título (ignorando pontuação e quebras)."""
    if aid := arxiv_ref(ref):
        return aid in text
    doi = norm_doi(ref)
    if doi and doi.startswith("10."):
        return doi in text.lower()
    title = norm_title(ref)
    flat = norm_title(re.sub(r"-\s*\n\s*", "", text))  # título quebrado com hífen num texto colado
    # uma palavra solta apareceria em quase qualquer texto: não é um título
    return len(title.split()) >= 2 and len(title) >= 8 and (title in flat or title.replace(" ", "") in flat.replace(" ", ""))


def parse_methods(text: str) -> list[str]:
    bad = [m for m in text.lower().replace(" ", "").split(",") if m and m not in METHODS]
    if bad:
        raise SystemExit(f"litsynth: método desconhecido: {', '.join(bad)} (use review, mapeamento, snowballing)")
    return list(dict.fromkeys(METHODS[m] for m in text.lower().replace(" ", "").split(",") if m))


def folder(root: Path, study: str) -> Path:
    d = root / "outputs" / study
    d.mkdir(parents=True, exist_ok=True)
    return d


def latest(con, study: str) -> tuple[int, Protocol] | None:
    r = con.execute("SELECT version, json FROM protocols WHERE study=? ORDER BY version DESC LIMIT 1", (study,)).fetchone()
    return (r["version"], Protocol.model_validate_json(r["json"])) if r else None


def revert(con, root: Path, study: str) -> int:
    """Desfaz as edições não aprovadas: protocol.json volta a ser a última versão aprovada. Guarda o rascunho em protocol.json.bak."""
    cur = latest(con, study)
    if not cur:
        raise SystemExit(f"litsynth: o estudo '{study}' não tem protocolo aprovado para restaurar.")
    path = folder(root, study) / "protocol.json"
    if path.exists():
        path.with_name("protocol.json.bak").write_text(path.read_text())
    path.write_text(cur[1].model_dump_json(indent=2))
    return cur[0]


def require(con, study: str) -> Protocol:
    cur = latest(con, study)
    if not cur:
        raise SystemExit(f"litsynth: o estudo '{study}' não tem protocolo aprovado (study new, depois study approve).")
    return cur[1]


def user_text(request: str) -> str:
    """Só o que o usuário escreveu: na conversa, as falas do Advisor não contam."""
    return re.sub(r"(?ms)^ASSISTANT:.*?(?=^USER:|\Z)", "", request)


def apply_user_queries(p: "Protocol", bases: tuple[str, ...]) -> None:
    """Troca as consultas pela string do usuário convertida por regra; onde não dá, fica a do Advisor, marcada."""
    if not p.user_queries:
        return
    sources = [s for s in bases if any(q.source == s for q in p.queries)] or list(bases)
    out: list[Query] = []
    for source in sources:
        converted = [querystring.convert(text, source) for text in p.user_queries]
        if all(converted):
            out += [Query(source=source, query=q, origin="string") for q in converted]
        else:
            obs.event("user_query_not_convertible", source=source, queries=p.user_queries)
            out += [q.model_copy(update={"origin": "adapted"}) for q in p.queries if q.source == source]
    p.queries = out


SELECTION = ("selection_limit", "selection_weight", "priorities", "force_in", "force_out")  # só a pessoa define


def propose(root: Path, study: str, methods: list[str] | None, request: str, model: str, log=None,
            previous: "Protocol | None" = None) -> Path:
    """`methods` None: o Advisor infere do texto. `previous`: o plano que está sendo ajustado (seus itens continuam válidos)."""
    """Rascunho do Advisor em outputs/<estudo>/protocol.json (não aprova nada)."""
    bases = available()
    chosen = f"Methods chosen by the user: {methods}" if methods else "Methods: infer them from the user's text"
    p = chat_model(model, SYSTEM, f"{chosen}\nDatabases available (write queries ONLY for these): "
                   f"{', '.join(bases)}\n\nUser request and conversation:\n{request}", Protocol, log=log)
    p.queries = [q for q in p.queries if q.source in bases]
    if methods:
        p.methods = methods
    if not set(p.methods) & {"mapping", "review"}:
        p.methods = [*p.methods, "review"]
    p.methods = list(dict.fromkeys(p.methods))
    p.year_from, p.year_to = p.year_from or None, p.year_to or None
    for name in ("research_questions", "inclusion", "exclusion", "quality", "extraction"):
        setattr(p, name, [re.sub(r"^\s*(?:[MR]Q|QA|[IEQF])\d+\s*[:.)-]\s*", "", t) for t in getattr(p, name)])
    # na conversa, o que o Advisor escreveu não conta como informado pelo usuário
    said = user_text(request)
    asked = p.known_papers
    before = previous.known_papers if previous else []
    p.known_papers = list(dict.fromkeys(k for k in asked if k in before or cited(k, said)))
    if dropped := [k for k in asked if k not in p.known_papers]:
        obs.event("protocol_known_dropped", papers=dropped)
    defaults = Protocol(methods=p.methods, question="x")
    for f in ("human_check", "pilot", "checkpoint", "deep_limit", "mapping_scope", "mapping_reading", *SELECTION, "max_per_paper", "max_per_query", "sample_fraction", "sample_min", "max_error", "seed"):
        setattr(p, f, getattr(defaults, f))
    old = previous.user_queries if previous else []
    mine = [q for q in dict.fromkeys(p.user_queries) if q in old or querystring.written(q, said)]
    if old and not mine and [(q.source, q.query) for q in p.queries] == [(q.source, q.query) for q in previous.queries]:
        mine = old  # o ajuste não mexeu na busca
    p.user_queries = mine
    p.queries = [q.model_copy(update={"origin": ""}) for q in p.queries]
    apply_user_queries(p, bases)
    p.summary_of = p.summary_key() if p.summary.strip() else ""
    path = folder(root, study) / "protocol.json"
    if path.exists():
        path.replace(path.with_suffix(".json.bak"))
    path.write_text(p.model_dump_json(indent=2))
    return path


def approve(con, root: Path, study: str, reason: str = "") -> tuple[int, list[str]]:
    """Congela outputs/<estudo>/protocol.json como nova versão. Devolve (versão, campos alterados)."""
    path = folder(root, study) / "protocol.json"
    if not path.exists():
        raise SystemExit(f"litsynth: {path} não existe; rode study new.")
    try:
        p = Protocol.model_validate_json(path.read_text())
    except ValidationError as e:
        raise SystemExit(f"litsynth: {path} inválido: {str(e)[:400]}") from e
    if p.problems():
        raise SystemExit("litsynth: protocolo incompleto:\n  - " + "\n  - ".join(p.problems()))
    cur = latest(con, study)
    changed = []
    if cur:
        old = cur[1].model_dump()
        changed = [k for k, v in p.model_dump().items() if old[k] != v]
        if not changed:
            return cur[0], []
        if not reason.strip():
            raise SystemExit(f"litsynth: o protocolo já foi aprovado e mudou ({', '.join(changed)}); informe o motivo com --reason.")
    version = cur[0] + 1 if cur else 1
    con.execute("INSERT INTO protocols(study,version,json,reason) VALUES(?,?,?,?)",
                (study, version, p.model_dump_json(), reason.strip() or "versão inicial"))
    con.commit()
    (folder(root, study) / "protocol.md").write_text(render(con, study))
    return version, changed


ROLES = ("candidate", "reviewer", "advisor")


def pending_models(con, models: dict) -> list[tuple[str, str | None, str]]:
    """[(papel, modelo registrado, modelo atual)] do que ainda não está no histórico."""
    out = []
    for role in ROLES:
        row = con.execute("SELECT new FROM model_changes WHERE role=? ORDER BY id DESC LIMIT 1", (role,)).fetchone()
        old, new = row[0] if row else None, models.get(role)
        if new and new != old:
            out.append((role, old, new))
    return out


def record_models(con, models: dict, reason: str = "") -> None:
    for role, old, new in pending_models(con, models):
        con.execute("INSERT INTO model_changes(role,old,new,reason) VALUES(?,?,?,?)", (role, old, new, reason.strip()))
        if old:
            obs.event("model_changed", role=role, old=old, new=new, reason=reason)
    con.commit()


def _model_changes(con) -> list[str]:
    return [f"- Model change ({r['role']}): {r['old']} to {r['new']}, recorded on {r['ts'][:10]}. Reason: "
            + (f"“{' '.join(r['reason'].split())}”." if r["reason"] else "not recorded.")
            for r in con.execute("SELECT * FROM model_changes WHERE old IS NOT NULL ORDER BY id")]


def _single_assessor(con, study: str) -> list[str]:
    """Quantas avaliações vigentes saíram de um modelo só (projeto sem revisor)."""
    out = []
    cur = latest(con, study)
    for phase, label in (("title", "Title and abstract"), ("fulltext", "Full-text")):
        n = con.execute("SELECT count(*) FROM decisions WHERE study=? AND phase=? AND crit=? AND role='final' AND model='único'",
                        (study, phase, cur[1].criteria_hash() if cur else "")).fetchone()[0]
        if n:
            out.append(f"- {label} screening: {n} records were decided by a single model, without a second assessor or adjudication.")
    n = con.execute("SELECT count(DISTINCT candidate_id) FROM answers a WHERE study=? AND kind='quality' AND role='final' AND NOT "
                    "EXISTS (SELECT 1 FROM answers b WHERE b.study=a.study AND b.kind=a.kind AND b.version=a.version AND "
                    "b.candidate_id=a.candidate_id AND b.role='B')", (study,)).fetchone()[0]
    if n:
        out.append(f"- Quality assessment: {n} studies were assessed by a single model, without a second assessor.")
    return out


def amendments(con, study: str) -> list[str]:
    """O que mudou depois da primeira versão e afeta o conjunto de artigos, para as limitações dos relatórios."""
    rows = con.execute("SELECT version, reason, json FROM protocols WHERE study=? ORDER BY version", (study,)).fetchall()
    out = []
    for old, new in zip(rows, rows[1:]):
        a, b = (Protocol.model_validate_json(r["json"]) for r in (old, new))
        changes = []
        before, after = ([(q.source, q.query) for q in p.queries] for p in (a, b))
        if gone := sorted({s for s, _ in before} - {s for s, _ in after}):
            changes.append(f"database(s) removed from the search: {', '.join(gone)}")
        if any(q not in after and q[0] not in gone for q in before) or any(q not in before for q in after):
            changes.append("search queries changed")
        for label, name in (("known papers", "known_papers"), ("inclusion or exclusion criteria", "criteria"),
                            ("priority selection rule", "selection"), ("publication years", "years"), ("methods", "methods"), ("results kept per query", "limits"),
                            ("mapping scope or reading mode", "mapping")):
            fields = {"criteria": ("question", "research_questions", "inclusion", "exclusion"), "years": ("year_from", "year_to"),
                      "selection": SELECTION,
                      "limits": ("pilot", "max_per_query", "max_per_paper"),
                      "mapping": ("mapping_scope", "mapping_reading")}.get(name, (name,))
            if any(getattr(a, f) != getattr(b, f) for f in fields):
                changes.append(f"{label} changed")
        reason = new["reason"]
        if not changes and not reason.startswith(POST_HOC):
            continue
        kind = "Post hoc amendment" if reason.startswith(POST_HOC) else "Protocol amendment"
        out.append(f"- {kind}, version {new['version']}: {'; '.join(changes) or 'protocol changed'}. Recorded reason: "
                   f"“{' '.join(reason.split())}”.")
    return out + _model_changes(con) + _single_assessor(con, study)


def render(con, study: str) -> str:
    rows = con.execute("SELECT version, reason, ts, json FROM protocols WHERE study=? ORDER BY version", (study,)).fetchall()
    if not rows:
        return "Nenhuma versão aprovada."
    p = Protocol.model_validate_json(rows[-1]["json"])
    L = [f"# Protocol: {study} (version {rows[-1]['version']})", "",
         *([f"> **PILOT RUN:** only the first {p.pilot} results of each query. Not a valid review.", ""] if p.pilot else []),
         f"**Methods:** {', '.join(p.methods)}",
         f"**Question:** {p.question}", ""]
    for title, items, prefix in (("Research questions", p.research_questions, "RQ"), ("Inclusion criteria", p.inclusion, "I"),
                                 ("Exclusion criteria", p.exclusion, "E"), ("Known papers (snowballing start set)", p.known_papers, "K"),
                                 ("Quality checklist", p.quality, "QA"), ("Extraction form", p.extraction, "F")):
        if items or prefix not in ("QA", "F"):
            L += [f"## {title}", *([f"- {prefix}{i}: {t}" for i, t in enumerate(items, 1)] or ["- none"]), ""]
    if any(p.picoc.model_dump().values()):
        L += ["## PICOC", *(f"- {k}: {v or '—'}" for k, v in p.picoc.model_dump().items()), ""]
    if p.selection_limit:
        L += ["## Priority selection", f"At most {p.selection_limit} records carried forward to full-text reading; weight of the fit "
              f"scores: {p.selection_weight:.0%}. Forced in: {p.force_in or 'none'}; forced out: {p.force_out or 'none'}.",
              *(f"- P{i}: {t}" for i, t in enumerate(p.priorities, 1)), ""]
    L += ["## Search strings written by the author", *(f"- `{q}`" for q in p.user_queries), ""] if p.user_queries else []
    L += ["## Queries", *(f"- {q.source}: `{q.query}`" + (" (adapted by the model)" if q.origin == "adapted" else "")
                          for q in p.queries), "",
          f"Years: {p.year_from or '—'} to {p.year_to or '—'}. " + (
              f"Human verification sample: {p.sample_fraction:.0%} (at least {p.sample_min}); maximum error {p.max_error:.0%}; "
              f"seed {p.seed}." if p.human_check else NO_HUMAN), "", "## History",
          *(f"- v{r['version']} ({r['ts']} UTC): {r['reason']}" for r in rows), ""]
    return "\n".join(L)
