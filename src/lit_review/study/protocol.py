"""Protocolo de um estudo: o Advisor propõe, o usuário edita e aprova; aprovado, só muda com versão nova e motivo."""
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from ..llm import chat_model
from ..tools.search.common import norm_doi, norm_title

METHODS = {"slr": "slr", "mapeamento": "mapping", "mapping": "mapping", "sms": "mapping", "snowballing": "snowballing"}
DATABASES = ("scopus", "openalex", "arxiv")
NO_HUMAN = ("No human verification: study selection and data were produced by language models and were not checked by a person. "
            "The result is an automated, AI-assisted review, not a systematic review in the methodological sense.")
NO_SCOPUS = ("há consultas ao Scopus, mas ELSEVIER_API_KEY não está definida: configure a chave em ~/.config/lit-review/env "
             "ou retire essas consultas")


def available() -> tuple[str, ...]:
    """Bases utilizáveis nesta máquina (o Scopus exige chave)."""
    return tuple(d for d in DATABASES if d != "scopus" or os.environ.get("ELSEVIER_API_KEY"))


def missing_key(p: "Protocol") -> bool:
    return "scopus" not in available() and any(q.source == "scopus" for q in p.queries)


class Query(BaseModel):
    source: Literal["scopus", "openalex", "arxiv"]
    query: str


class Picoc(BaseModel):
    population: str = ""
    intervention: str = ""
    comparison: str = ""
    outcome: str = ""
    context: str = ""


class Protocol(BaseModel):
    methods: list[Literal["slr", "mapping", "snowballing"]]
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
    summary: str = ""  # resumo em português, escrito pelo Advisor para a aprovação
    summary_of: str = ""  # a que conteúdo o resumo se refere (não é mostrado se o protocolo mudar por fora)
    human_check: bool = False  # True: a pessoa confere amostras (exigido para chamar o resultado de revisão sistemática)
    pilot: int = 0  # >0: ensaio com só os primeiros N resultados de cada consulta (não vale como revisão)
    max_per_paper: int = 2000  # snowballing: referências ou citações de um artigo
    quality: list[str] = Field(default_factory=list)  # SLR: perguntas de qualidade (yes/partial/no)
    extraction: list[str] = Field(default_factory=list)  # SLR: campos do formulário de extração
    sample_fraction: float = 0.10
    sample_min: int = 30
    max_error: float = 0.05
    seed: int = 1

    def criteria_hash(self) -> str:
        """Muda quando muda o que a triagem julga; decisões antigas deixam de valer."""
        data = [self.question, self.research_questions, self.inclusion, self.exclusion]
        return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()[:12]

    def summary_key(self) -> str:
        data = [self.criteria_hash(), [q.model_dump() for q in self.queries], self.year_from, self.year_to, self.methods]
        return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()[:12]

    def problems(self) -> list[str]:
        out = []
        if not self.methods:
            out.append("nenhum método escolhido")
        if not self.inclusion or not self.exclusion:
            out.append("faltam critérios de inclusão ou de exclusão")
        if set(self.methods) & {"slr", "mapping"} and not self.research_questions:
            out.append("faltam perguntas de pesquisa (research_questions)")
        if "slr" in self.methods and not all((self.picoc.population, self.picoc.intervention, self.picoc.outcome)):
            out.append("SLR: preencha ao menos população, intervenção e resultado (picoc)")
        if "slr" in self.methods and (not self.quality or not self.extraction):
            out.append("SLR: preencha quality (perguntas de qualidade) e extraction (campos a extrair)")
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
- mapping asks broad questions (what exists, how it is distributed, how it evolved); slr asks focused, answerable questions.
- queries: for EACH database (scopus, openalex, arxiv) write boolean queries expressing the same logic, in its own syntax:
  scopus: TITLE-ABS-KEY(("a" OR "b") AND "c")
  openalex: ("a" OR "b") AND "c"        (searched in title and abstract; uppercase operators; no commas, no field names)
  arxiv: (abs:"a" OR abs:"b") AND abs:c   (field prefixes all:, ti:, abs:; operators AND, OR, ANDNOT)
  Use synonyms and spelling variants. Prefer a few precise queries over one huge query.
- known_papers: ONLY titles or DOIs that the user wrote. NEVER invent papers, authors or DOIs.
- When slr is chosen: `quality` = 5 to 8 questions answerable with yes/partial/no about the reliability of one study
  (comparison fairness, measurement method, reporting, reproducibility); `extraction` = the data fields needed to answer the
  research questions, each a short name with units and conditions to record. Otherwise leave both empty.
- `summary`: in Brazilian Portuguese, plain language, 4 to 7 short lines starting with "- ": what will be researched, what
  enters the review, what stays out, years if any. No acronyms without explanation, no query syntax. It must say the same as the
  English fields, adding nothing. Leave `summary_of` empty.
- Do not prefix items with numbers or labels (the tool numbers them).
- Do not add criteria about full-text availability or duplicates: the tool counts those separately.
- Leave the numeric sampling settings at their defaults. Set years only if the user asked; otherwise null."""


def parse_methods(text: str) -> list[str]:
    bad = [m for m in text.lower().replace(" ", "").split(",") if m and m not in METHODS]
    if bad:
        raise SystemExit(f"lit-review: método desconhecido: {', '.join(bad)} (use slr, mapeamento, snowballing)")
    return list(dict.fromkeys(METHODS[m] for m in text.lower().replace(" ", "").split(",") if m))


def folder(root: Path, study: str) -> Path:
    d = root / "outputs" / study
    d.mkdir(parents=True, exist_ok=True)
    return d


def latest(con, study: str) -> tuple[int, Protocol] | None:
    r = con.execute("SELECT version, json FROM protocols WHERE study=? ORDER BY version DESC LIMIT 1", (study,)).fetchone()
    return (r["version"], Protocol.model_validate_json(r["json"])) if r else None


def require(con, study: str) -> Protocol:
    cur = latest(con, study)
    if not cur:
        raise SystemExit(f"lit-review: o estudo '{study}' não tem protocolo aprovado (study new, depois study approve).")
    return cur[1]


def propose(root: Path, study: str, methods: list[str], request: str, model: str, log=None) -> Path:
    """Rascunho do Advisor em outputs/<estudo>/protocol.json (não aprova nada)."""
    bases = available()
    p = chat_model(model, SYSTEM, f"Methods chosen by the user: {methods}\nDatabases available (write queries ONLY for these): "
                   f"{', '.join(bases)}\n\nUser request and conversation:\n{request}", Protocol, log=log)
    p.queries = [q for q in p.queries if q.source in bases]
    said = norm_title(request)
    p.methods = methods
    p.year_from, p.year_to = p.year_from or None, p.year_to or None
    for name in ("research_questions", "inclusion", "exclusion", "quality", "extraction"):
        setattr(p, name, [re.sub(r"^\s*(?:[MR]Q|QA|[IEQF])\d+\s*[:.)-]\s*", "", t) for t in getattr(p, name)])
    p.known_papers = [k for k in p.known_papers if norm_title(k) in said or (norm_doi(k) or "") in request.lower()]
    defaults = Protocol(methods=methods, question="x")
    for f in ("human_check", "pilot", "max_per_paper", "max_per_query", "sample_fraction", "sample_min", "max_error", "seed"):
        setattr(p, f, getattr(defaults, f))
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
        raise SystemExit(f"lit-review: {path} não existe; rode study new.")
    try:
        p = Protocol.model_validate_json(path.read_text())
    except ValidationError as e:
        raise SystemExit(f"lit-review: {path} inválido: {str(e)[:400]}") from e
    if p.problems():
        raise SystemExit("lit-review: protocolo incompleto:\n  - " + "\n  - ".join(p.problems()))
    cur = latest(con, study)
    changed = []
    if cur:
        old = cur[1].model_dump()
        changed = [k for k, v in p.model_dump().items() if old[k] != v]
        if not changed:
            return cur[0], []
        if not reason.strip():
            raise SystemExit(f"lit-review: o protocolo já foi aprovado e mudou ({', '.join(changed)}); informe o motivo com --reason.")
    version = cur[0] + 1 if cur else 1
    con.execute("INSERT INTO protocols(study,version,json,reason) VALUES(?,?,?,?)",
                (study, version, p.model_dump_json(), reason.strip() or "versão inicial"))
    con.commit()
    (folder(root, study) / "protocol.md").write_text(render(con, study))
    return version, changed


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
    L += ["## Queries", *(f"- {q.source}: `{q.query}`" for q in p.queries), "",
          f"Years: {p.year_from or '—'} to {p.year_to or '—'}. " + (
              f"Human verification sample: {p.sample_fraction:.0%} (at least {p.sample_min}); maximum error {p.max_error:.0%}; "
              f"seed {p.seed}." if p.human_check else NO_HUMAN), "", "## History",
          *(f"- v{r['version']} ({r['ts']} UTC): {r['reason']}" for r in rows), ""]
    return "\n".join(L)
