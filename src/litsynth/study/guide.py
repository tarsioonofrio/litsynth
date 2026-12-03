"""`/auto` (e `litsynth auto`): faz o próximo passo do estudo, em sequência, e só para quando precisa do usuário.

Decisões do usuário: aprovar o protocolo e as facetas, conferir amostras (um item por vez, no terminal) e resolver problemas.
Tudo é salvo a cada resposta: interromper e chamar de novo continua do mesmo ponto.
"""
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import textwrap
import time
from collections import Counter, deque
from pathlib import Path

from pydantic import ValidationError

from .. import backends, names, obs, project, report_html, viewer
from . import (advice, answers, edit, estimate, flow, landscape, mapping, overview, preprints, protocol, querystring, recovery, screen, search, select, slr,
               snowball, workload)
from .edit import apply as apply_edit
from .protocol import POST_HOC

PILOT_SIZE, PILOT_SAMPLE = 25, 10  # modo piloto: resultados por consulta e mínimo da amostra
# o texto do usuário menciona cada escolha? (só para dizer "você pediu" ou "sugestão minha")
_ASKED = {"databases": r"scopus|openalex|arxiv|\bbases?\b|database|string de busca",
          "snowballing": r"snowball|bola de neve|cita[çc][õo]es|refer[êe]ncias|citations",
          "mapping": r"mapeamento|mapping|\bmapa\b|\bSMS\b",
          "review": r"revis[ãa]o sistem[áa]tica|systematic (literature )?review|\bSLR\b|\bRSL\b"}
RESUME = "Pausado. Use /auto (ou litsynth auto) para retomar."


class Pause(Exception):
    pass


class Replan(Exception):
    """A pessoa mudou a quantidade de artigos: o próximo passo é recalculado."""


# ---------------------------------------------------------------- onde o estudo está

def _waive_key(study: str, *parts) -> str:
    return ":".join(["waive", study, *map(str, parts)])


def waived(con, study: str, *parts) -> bool:
    """O usuário decidiu seguir apesar de uma amostra reprovada (o relatório continua mostrando a reprovação)."""
    return con.execute("SELECT 1 FROM meta WHERE key=?", (_waive_key(study, *parts),)).fetchone() is not None


def screening_pending(con, study: str, phase: str, p) -> list[int]:
    crit = p.criteria_hash()
    return [b for b in screen.unchecked(con, study, phase, p) if not waived(con, study, phase, crit, b)]


def forced(con, study: str) -> bool:
    return con.execute("SELECT 1 FROM meta WHERE key LIKE ?", (_waive_key(study) + ":%",)).fetchone() is not None


def _draft_changed(root: Path, study: str, approved) -> bool:
    path = root / "outputs" / study / "protocol.json"
    if not path.exists():
        return False
    try:
        return protocol.Protocol.model_validate_json(path.read_text()) != approved
    except ValidationError:
        return True


# etapas cujo custo cresce com o número de artigos: antes delas o volume é conferido
_EXPENSIVE = ("fetch", "facets", "classify", "quality", "extract", "review")


def _checkpoint_key(study: str, p) -> str:
    return f"checkpoint:{study}:{p.criteria_hash()}:{p.year_from}:{p.year_to}"


def oversize(con, study: str, p) -> int | None:
    """Quantos artigos seguiriam adiante, se forem mais do que o usuário já aceitou; senão None."""
    if not p.checkpoint:
        return None
    n = len(screen.included(con, study, p)[0])
    if n == 0:  # leitura completa começou e ainda não incluiu ninguém
        return None
    accepted = con.execute("SELECT value FROM meta WHERE key=?", (_checkpoint_key(study, p),)).fetchone()
    limit = int(accepted[0]) + p.checkpoint if accepted else p.checkpoint  # o snowballing pode fazer o conjunto crescer
    return n if n > limit else None


def accept_volume(con, study: str, p, n: int) -> None:
    con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (_checkpoint_key(study, p), str(n)))
    con.commit()
    obs.event("study_volume_accepted", study=study, articles=n)


def state(con, root: Path, study: str) -> tuple[str, str | None]:
    """(próximo passo, detalhe), deduzido do banco e dos arquivos do estudo."""
    code, arg = _next(con, root, study)
    if code in _EXPENSIVE or (code, arg) == ("screen", "fulltext"):
        if n := oversize(con, study, protocol.require(con, study)):
            return "checkpoint", str(n)
    if code == "review":
        p = protocol.require(con, study)
        if n := unsized(con, study, p):
            return "size", str(n)
    return code, arg


ASK_SIZE = 30  # a partir de quantos estudos a pessoa decide o tamanho da redação


def _select_key(study: str) -> str:
    return f"select:{study}"


def ask_selection(con, study: str) -> None:
    """Pedido de `study select`: o próximo /auto abre a seleção por prioridade."""
    con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?, '1')", (_select_key(study),))
    con.commit()


def _size_key(study: str, p) -> str:
    return f"size:{study}:{p.criteria_hash()}:{p.year_from}:{p.year_to}"


def unsized(con, study: str, p) -> int | None:
    """Número de estudos, se falta decidir quantos a redação discute."""
    n = len(screen.included(con, study, p)[0])
    if n <= ASK_SIZE or con.execute("SELECT 1 FROM meta WHERE key=?", (_size_key(study, p),)).fetchone():
        return None
    return n


def _next(con, root: Path, study: str) -> tuple[str, str | None]:
    cur = protocol.latest(con, study)
    draft = root / "outputs" / study / "protocol.json"
    if not cur:
        return ("approve", None) if draft.exists() else ("new", None)
    p = cur[1]
    if _draft_changed(root, study, p):
        return "approve", "changed"
    if len(search.runs(con, study, p)) < len(p.queries):
        return "search", None
    if p.known_papers:
        registered = {r[0] for r in con.execute("SELECT note FROM snow_runs WHERE study=? AND direction='start' AND complete=1", (study,))}
        if set(p.known_papers) - registered:
            return "start_set", None
    crit = p.criteria_hash()
    for phase in screen.PHASES:
        if phase == "fulltext":
            if con.execute("SELECT 1 FROM meta WHERE key=?", (_select_key(study),)).fetchone():
                return "select", None
            if p.selection_limit and select.unscored(con, study, p):
                return "prioritize", None
            title = screen.decisions(con, study, "title", crit)
            ids = {r["id"] for r in screen.eligible(con, study, "title", p)}
            wanted = {c for c, v in title.items() if c in ids and v.get("final", {}).get("decision") == "include"}
            if wanted - select.deferred(con, study, p) - {r[0] for r in con.execute("SELECT candidate_id FROM pdfs")}:
                return "fetch", None
        rows = screen.eligible(con, study, phase, p)
        d = screen.decisions(con, study, phase, crit)
        if any("final" not in d.get(r["id"], {}) for r in rows):
            return "screen", phase
        if rows and p.human_check and screening_pending(con, study, phase, p):
            return "sample", phase
    if "snowballing" in p.methods:
        if con.execute("SELECT 1 FROM meta WHERE key=?", (f"snow_open:{study}",)).fetchone() or snowball.frontier(con, study, p):
            return "snowball", None
    ids = [r["id"] for r in screen.included(con, study, p)[0]]
    if "mapping" in p.methods:
        try:
            scheme = mapping.scheme(con, study)
        except SystemExit:
            return ("facets_approve", None) if mapping.draft_path(root, study).exists() else ("facets", None)
        if _facets_changed(root, study, scheme):
            return "facets_approve", "changed"
        version = mapping.answer_version(con, study, p)
        covered = [r["id"] for r in mapping.mapped(con, study, p)]
        if not answers.report_current(con, study, "mapping", covered, f"{cur[0]}:{version}"):
            if any(i not in answers.load(con, study, "classification", version) for i in covered) or not covered:
                return "classify", None
            r = answers.result(con, study, "classification", version, p)
            if p.human_check and (not r or (not r["passed"] and not waived(con, study, "classification", version))):
                return "sample", "classification"
            return "map", None
    if "review" in p.methods:
        versions = slr.versions(p)
        if not answers.report_current(con, study, "slr", ids, str(cur[0])):
            for kind, step in (("quality", "quality"), ("extraction", "extract")):
                if any(i not in answers.load(con, study, kind, versions[kind]) for i in ids) or not ids:
                    return step, None
                r = answers.result(con, study, kind, versions[kind], p)
                if p.human_check and (not r or (not r["passed"] and not waived(con, study, kind, versions[kind]))):
                    return "sample", kind
            return "review", None
    return "done", None


def _facets_changed(root: Path, study: str, approved) -> bool:
    path = root / "outputs" / study / "facets.json"
    if not path.exists():
        return False
    try:
        return mapping.Scheme.model_validate_json(path.read_text()) != approved
    except ValidationError:
        return True


def summary(con, root: Path) -> list[str]:
    """Situação de cada estudo com protocolo, para o /status e o Advisor do chat (que não vê o banco)."""
    out = []
    for (study,) in con.execute("SELECT DISTINCT study FROM protocols ORDER BY study").fetchall():
        p = protocol.require(con, study)
        d = {ph: screen.decisions(con, study, ph, p.criteria_hash()) for ph in screen.PHASES}
        rows = search.records(con, study, p)
        ids = {r["id"] for r in rows if screen.in_years(p, r["year"])}
        title, full = ([v["final"]["decision"] for c, v in d[ph].items() if c in ids and "final" in v] for ph in screen.PHASES)
        code, arg = state(con, root, study)
        out += [f"  estudo '{study}' ({', '.join(p.methods)}; conduzido por /auto): {len(rows)} registros únicos",
                *([f"    recorte de anos do protocolo: {p.year_from or '…'} a {p.year_to or '…'}; {len(ids)} registros dentro dele "
                   "(as contagens abaixo são só deles)"] if p.year_from or p.year_to else []),
                f"    título e resumo: {title.count('include')} incluídos, {title.count('exclude')} excluídos",
                f"    texto completo: {full.count('include')} incluídos, {full.count('exclude')} excluídos",
                *([f"    seleção por prioridade (até {p.selection_limit}): seguem {len(screen.included(con, study, p)[0])}"]
                  if p.selection_limit else [f"    seguem para a análise: {len(screen.included(con, study, p)[0])}"]),
                f"    próximo passo: {command_for(code, arg)}"]
    return out


def command_for(code: str, arg: str | None) -> str:
    """O mesmo passo como subcomando de `study` (para quem quer executar etapa por etapa)."""
    if code == "sample":
        return f"study sample {arg}, preencha o CSV e rode study check {arg}"
    if code == "screen":
        return ("study abstracts (se ainda não rodou), depois " if arg == "title" else "") + f"study screen {arg}"
    return {"new": 'study new --methods ... "pergunta"', "approve": "study approve (revise antes o protocol.json)",
            "start_set": "study snowball (registra o conjunto inicial)", "checkpoint": "/auto (decidir o que fazer com o volume)",
            "size": "/auto (decidir o tamanho da redação)", "select": "/auto (escolher os artigos mais importantes)",
            "prioritize": "/auto (pontuar os artigos novos)", "facets_approve": "study facets approve",
            "done": "concluído (study flow mostra os números)"}.get(code, f"study {code}")


# ---------------------------------------------------------------- conversa

class Guide:
    def __init__(self, con, root: Path, cfg: dict, ask=input, say=print, talk: str = "", edit_in_terminal: bool = True):
        self.changes: list[str] = []  # pedidos de mudança desde a última aprovação (viram o motivo no histórico)
        self.recent: deque[str] = deque(maxlen=40)  # últimas linhas mostradas: insumo do diagnóstico de um erro
        self.con, self.root, self.cfg, self.ask_, self.talk = con, root, cfg, ask, talk

        def tell(text) -> None:
            self.recent.append(str(text))
            say(text)

        self.say = tell
        self.sleep = time.sleep
        self.auto_confirm = False
        self.attended = False  # definido pelo protocolo: a pessoa quis conferir
        self.study = "main"
        self.edit_in_terminal = edit_in_terminal
        m = cfg.get("models", {})
        self.models = {"A": m.get("candidate"), "B": m.get("reviewer"), "C": m.get("advisor")}

    def ask(self, prompt: str) -> str:
        try:
            return self.ask_(prompt).strip()
        except EOFError:
            raise Pause from None

    def choose(self, prompt: str, options: dict[str, str]) -> str:
        menu = "  ".join(f"[{k}] {v}" for k, v in options.items())
        while True:
            got = self.ask(f"{prompt}\n  {menu}\n> ").lower()
            if got in options:
                if got == "p":
                    raise Pause
                return got
            self.say(f"Responda com uma das letras: {', '.join(options)}")

    def go(self, what: str) -> None:
        """Confirmação antes de uma etapa longa ou que gasta cota."""
        if not self.attended:
            self.say(f"\n{what}")
            return
        if self.auto_confirm:
            self.auto_confirm = False
            return
        if self.ask(f"\n{what}\n  Enter para continuar, p para pausar > ").lower().startswith("p"):
            raise Pause

    def edit(self, path: Path) -> None:
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
        if editor and self.edit_in_terminal and sys.stdin.isatty():
            try:
                subprocess.run([*shlex.split(editor), str(path)], check=False)
                return
            except OSError as e:
                obs.error("study.guide.editor", e, editor=editor)
                self.say(f"Não consegui abrir o editor ({e}).")
        self.ask(f"Edite e salve o arquivo:\n  {path}\nDepois tecle Enter > ")

    # ---- qual estudo ----
    def pick(self, name: str | None) -> str:
        if name:
            return name
        known = [r[0] for r in self.con.execute("SELECT DISTINCT study FROM protocols")]
        known += [f.parent.name for f in sorted(self.root.glob("outputs/*/protocol.json")) if f.parent.name not in known]
        if not known:
            if self.con.execute("SELECT 1 FROM tasks LIMIT 1").fetchone():
                self.say("Este projeto só tem o fluxo antigo (/plan, /run), que continua como está.")
                self.choose("Criar um estudo com método (mapeamento, revisão, snowballing)?", {"s": "sim", "p": "agora não"})
            return "main"
        if len(known) == 1:
            return known[0]
        listing = "\n".join(f"  {i}. {s} (próximo: {state(self.con, self.root, s)[0]})" for i, s in enumerate(known, 1))
        while True:
            got = self.ask(f"Qual estudo?\n{listing}\n  número (ou p para pausar) > ").lower()
            if got == "p":
                raise Pause
            if got.isdigit() and 1 <= int(got) <= len(known):
                return known[int(got) - 1]

    # ---- protocolo ----
    def new(self, study: str) -> None:
        question = self.ask("O que você quer pesquisar? Escreva ou cole um texto com o tema e, se quiser, o período, o que fica de "
                            "fora e artigos que não podem faltar." + (" (Enter = usar a conversa)" if self.talk else "") + "\n> ")
        if not question and not self.talk:
            raise Pause
        request = "\n".join(x for x in (f"USER: {question}" if question else "", self.talk) if x)
        (protocol.folder(self.root, study) / "request.txt").write_text(request)
        self.say("O Advisor está montando o plano...")
        protocol.propose(self.root, study, None, request, self.models["C"])

    def show_protocol(self, p) -> None:
        def block(title, items, prefix):
            if items:
                self.say(f"{title}:")
                for i, t in enumerate(items, 1):
                    self.say(textwrap.fill(f"{prefix}{i}. {t}", 110, initial_indent="  ", subsequent_indent="      "))

        self.say(f"\nProtocolo — {', '.join(p.methods)}\n{textwrap.fill(p.question, 110)}")
        block("Perguntas", p.research_questions, "RQ")
        block("Inclusão", p.inclusion, "I")
        block("Exclusão", p.exclusion, "E")
        block("Qualidade", p.quality, "QA")
        block("Extração", p.extraction, "F")
        block("Artigos conhecidos", p.known_papers, "K")
        if p.pilot:
            self.say(f"MODO PILOTO: só os primeiros {p.pilot} resultados de cada consulta; serve para ensaiar, não vale como revisão.")
        if p.year_from or p.year_to:
            self.say(f"Anos: {p.year_from or '…'} a {p.year_to or '…'}")
        if p.human_check:
            self.say(f"Amostra que você confere: {p.sample_fraction:.0%}, no mínimo {p.sample_min} por rodada; erro máximo {p.max_error:.0%}")

    def count(self, p) -> tuple[int, list[tuple]]:
        """(total de resultados, [(consulta, total ou texto de erro)])."""
        total, rows = 0, []
        for q in (q for q in p.queries if q.source in protocol.available()):
            try:
                n = search.count(q)
                total += n
                rows.append((q, f"{n}{' ACIMA DO LIMITE' if n > p.max_per_query else ''}"))
            except Exception as e:  # noqa: BLE001  (a contagem é só informativa)
                obs.error("study.guide.count", e, source=q.source, query=q.query)
                rows.append((q, f"erro ({type(e).__name__})"))
        return total, rows

    def said(self, p) -> str:
        """O que o usuário escreveu para este estudo (guardado no começo, para dizer o que foi pedido e o que é sugestão)."""
        try:
            path = self.root / "outputs" / self.study / "request.txt"
            return protocol.user_text(path.read_text())
        except OSError:
            return ""

    def show_summary(self, p, records: int, rows: list) -> None:
        """O que a pessoa precisa para decidir; o resto fica em "ver detalhes"."""
        said = self.said(p)
        self.say("\nConfira o plano da pesquisa")
        if p.summary and p.summary_of == p.summary_key():
            self.say(p.summary.strip())
        else:  # protocolo editado à mão ou antigo: mostra os próprios campos
            self.say(textwrap.fill(p.question, 110))
            for title, items in (("Entra", p.inclusion), ("Fica de fora", p.exclusion)):
                self.say(f"{title}:")
                for item in items:
                    self.say(textwrap.fill(item, 110, initial_indent="  - ", subsequent_indent="    "))
        def asked(key: str) -> str:
            mentioned = re.search(_ASKED[key], said, re.I) or (key == "databases" and p.user_queries)  # deu a string: quer bases
            return "você pediu" if mentioned else "sugestão minha"

        get = ([f"busca nas bases ({asked('databases')})"] if p.queries else []) + (
            [f"snowballing: referências e citações ({asked('snowballing')})"] if "snowballing" in p.methods else [])
        analyse = [f"{label} ({asked(key)})" for key, label in (("mapping", "mapeamento da área"), ("review", "revisão sistemática"))
                   if key in p.methods]
        self.say(f"\nComo obter os artigos: {'; '.join(get) or 'nada definido'}")
        self.say(f"Como analisar: {'; '.join(analyse)}")
        if p.known_papers:
            self.say(f"Sementes que você informou ({len(p.known_papers)}):")
            for k in p.known_papers:
                self.say(textwrap.fill(k, 110, initial_indent="  - ", subsequent_indent="    "))
        else:
            self.say("Sementes: nenhuma identificada")
        if p.user_queries:
            self.say("Sua string de busca:")
            for q in p.user_queries:
                self.say(textwrap.fill(q, 110, initial_indent="  ", subsequent_indent="    ", break_on_hyphens=False))
            self.say("Como será enviada:")
            for q in p.queries:
                how = " (ADAPTADA por mim: confira)" if q.origin == "adapted" else "" if q.origin == "string" else " (proposta minha)"
                self.say(textwrap.fill(q.query, 110, initial_indent=f"  {q.source}{how}: ", subsequent_indent="    ",
                                       break_on_hyphens=False))
        else:
            if querystring.looks_like_query(said):
                self.say("ATENÇÃO: parece haver uma string de busca no seu texto que não reconheci; cole só a string aqui.")
            if p.queries:
                self.say("String de busca: você não informou; as consultas são proposta minha (veja em [d])")
        sources = ", ".join(dict.fromkeys(q.source for q, _ in rows)) or "só pelas citações dos artigos conhecidos"
        over = any("ACIMA" in n for _, n in rows)
        errors = any(n.startswith("erro") for _, n in rows)
        years = ", antes de aplicar o filtro de anos" if p.year_from or p.year_to else ""
        self.say(f"Onde busca: {sources}" + (f" — cerca de {records} resultados, com repetidos{years}" if records else "")
                 + (" (há consulta grande demais: ajusto na busca)" if over else "")
                 + (" (alguma base não respondeu à contagem)" if errors else ""))
        if p.human_check:
            estimate = workload.estimate(p, records)
            if hours := next((line for line in estimate if "tempo seu" in line), ""):
                items = next(line for line in estimate if "título e resumo" in line).split(": ")[-1]
                total = hours.split(" (")[0].replace("  tempo seu: cerca de ", "")
                self.say(f"Você vai conferir amostras (a primeira, de {items} artigos); ao todo, cerca de {total.replace('.', ',')}, "
                         "numa estimativa grosseira.")
        else:
            self.say("Eu faço o resto sozinho, sem pedir conferência. Pode levar horas e consome as suas assinaturas; o relatório "
                     "dirá que não houve verificação humana.")
        if p.pilot:
            self.say(f"MODO PILOTO: só os primeiros {p.pilot} resultados de cada consulta; serve para ensaiar, não vale como revisão.")

    def show_details(self, p, records: int, rows: list) -> None:
        self.show_protocol(p)
        if rows:
            self.say("Consultas (resultados em cada base):")
            for q, n in rows:
                self.say(f"  [{n}] {q.source}: {q.query}")
        self.say("\n" + "\n".join(workload.estimate(p, records)))
        self.say(f"Arquivo: {self.root / 'outputs'}")

    def request(self, prompt: str, options: dict[str, str]) -> tuple[str, str]:
        """Uma das opções, ou um pedido de mudança escrito em linguagem comum: ("mudar", texto)."""
        menu = "  ".join(f"[{k}] {v}" for k, v in options.items())
        while True:
            got = self.ask(f"{prompt}\n  {menu}\n  (ou escreva o que quer mudar)\n> ")
            if got.lower() in (*options, "e"):  # "e" (editar o arquivo) continua aceito, sem ocupar o menu
                if got.lower() == "p":
                    raise Pause
                return got.lower(), ""
            if len(got) >= 6:
                return "mudar", got
            self.say(f"Responda com uma das letras ({', '.join(options)}) ou escreva a mudança que quer.")

    def revise(self, study: str, p, change: str) -> None:
        """O Advisor reescreve o rascunho a partir de um pedido em linguagem comum."""
        self.say("O Advisor está ajustando o plano...")
        kept = {"pilot": p.pilot, "sample_min": p.sample_min, "human_check": p.human_check, "checkpoint": p.checkpoint,
                "deep_limit": p.deep_limit, "mapping_scope": p.mapping_scope, "mapping_reading": p.mapping_reading,
                **{name: getattr(p, name) for name in protocol.SELECTION}}
        note = protocol.folder(self.root, study) / "request.txt"
        with note.open("a") as f:  # o pedido de mudança também é texto do usuário
            f.write(f"\nUSER: {change}")
        keep = ("" if not self.con.execute("SELECT 1 FROM decisions WHERE study=? LIMIT 1", (study,)).fetchone() else
                "\nThe screening is already done. Keep question, research_questions, inclusion, exclusion and picoc EXACTLY as they are "
                "(same words) unless the requested change is about them: rewording them discards every screening decision. Do not add "
                "research questions or criteria for the sake of mapping or the report.")
        path = protocol.propose(self.root, study, None, f"Current protocol:\n{p.model_dump_json()}\n\nUSER: Requested change: "
                                f"{change}{keep}", self.models["C"], previous=p)
        new = protocol.Protocol.model_validate_json(path.read_text()).model_copy(update=kept)
        path.write_text(new.model_dump_json(indent=2))
        self.changes.append(change)

    def ask_change(self, study: str, why: str) -> None:
        change = self.ask(f"{why}\n> ")
        if not change:
            raise Pause
        self.revise(study, protocol.require(self.con, study), change)

    def approve(self, study: str) -> None:
        self.study = study
        path = protocol.folder(self.root, study) / "protocol.json"
        counted: tuple | None = None
        while True:
            try:
                p = protocol.Protocol.model_validate_json(path.read_text())
            except ValidationError as e:
                self.say(f"O protocol.json está inválido: {str(e)[:400]}")
                self.choose("O que fazer?", {"e": "editar", "p": "pausar"})
                self.edit(path)
                continue
            key = (p.summary_key(), p.max_per_query)
            if not counted or counted[0] != key:
                counted = (key, *self.count(p))
            records, rows = counted[1], counted[2]
            self.show_summary(p, records, rows)
            old = protocol.latest(self.con, study)
            lost = edit.lost_decisions(self.con, study, old[1], p) if old and old[1] != p else 0
            if old and old[1] != p:
                self.say(f"\nO plano mudou em relação à versão aprovada (v{old[0]}): {', '.join(edit.changed_fields(old[1], p))}.")
                if lost:
                    self.say(f"ATENÇÃO: mudou {', '.join(edit.criteria_changes(old[1], p))}. Aprovar assim joga fora as {lost} decisões de "
                             "triagem já feitas e REFAZ a triagem (e o que depende dela). Para evitar isso, desfaça com r.")
            options = {"a": "começar" if not p.human_check else "aprovar", "d": "ver detalhes",
                       "t": "sair do modo piloto" if p.pilot else "só ensaiar (poucos artigos)",
                       "c": "não quero conferir artigos" if p.human_check else "quero conferir amostras (mais rigor)", "p": "pausar"}
            if old and old[1] != p:
                options["r"] = f"desfazer as mudanças (voltar à versão aprovada v{old[0]})"
            if p.problems():
                self.say("Falta resolver antes de aprovar:\n  - " + "\n  - ".join(p.problems()))
                del options["a"]
            if protocol.missing_key(p):
                self.say(f"Atenção: {protocol.NO_SCOPUS}.")
                options.pop("a", None)
                options = {"s": "retirar as consultas do Scopus", **options}
            got, change = self.request("O que faço com este plano?", options)
            if got == "mudar":
                self.revise(study, p, change)
            elif got == "r":
                self.say(f"Voltei à versão aprovada v{protocol.revert(self.con, self.root, study)} (o rascunho ficou em protocol.json.bak).")
                self.changes.clear()
            elif got == "c":
                path.write_text(p.model_copy(update={"human_check": not p.human_check}).model_dump_json(indent=2))
            elif got == "d":
                self.show_details(p, records, rows)
            elif got == "t":
                default = protocol.Protocol(methods=p.methods, question="x").sample_min
                new = {"pilot": 0, "sample_min": default} if p.pilot else {"pilot": PILOT_SIZE, "sample_min": min(p.sample_min, PILOT_SAMPLE)}
                path.write_text(p.model_copy(update=new).model_dump_json(indent=2))
            elif got == "s":
                kept = [q for q in p.queries if q.source != "scopus"]
                path.write_text(p.model_copy(update={"queries": kept}).model_dump_json(indent=2))
            elif got == "e":
                self.edit(path)
            else:
                if lost and self.ask(f"Isso refaz a triagem ({lost} decisões descartadas). Digite 'refazer' para confirmar, ou Enter para "
                                     "voltar > ").strip().lower() != "refazer":
                    continue
                reason = ""
                if old and old[1] != p:  # o que a pessoa pediu já explica a mudança
                    reason = "; ".join(self.changes) or self.ask("Por que o plano mudou? (fica no histórico)\n> ")
                    if not reason:
                        continue
                version, _ = protocol.approve(self.con, self.root, study, reason)
                self.changes.clear()
                self.say(f"Plano aprovado (versão {version}).")
                return

    def auto_facets(self, study: str) -> bool:
        """Aprova sozinho uma classificação válida proposta pelo Advisor; False se for preciso perguntar."""
        for attempt in range(2):
            try:
                s = mapping.Scheme.model_validate_json(mapping.draft_path(self.root, study).read_text())
                problems = s.problems()
            except ValidationError as e:
                s, problems = None, [str(e)[:300]]
            if not problems:
                had = self.con.execute("SELECT 1 FROM schemes WHERE study=?", (study,)).fetchone()
                n, _ = mapping.approve(self.con, self.root, study, "aprovação automática" if had else "")
                self.say(f"Classificação adotada (versão {n}): " + "; ".join(f.name for f in s.facets))
                return True
            self.say(f"A classificação proposta tem problemas: {'; '.join(problems)}")
            if not attempt:
                mapping.propose(self.con, self.root, study, protocol.require(self.con, study), self.models, self.say,
                                "fix these problems: " + "; ".join(problems))
        return False

    def facets_approve(self, study: str) -> None:
        path = mapping.draft_path(self.root, study)
        while True:
            try:
                s = mapping.Scheme.model_validate_json(path.read_text())
                problems = s.problems()
            except ValidationError as e:
                s, problems = None, [str(e)[:400]]
            if s:
                self.say("\nComo vou classificar os artigos:")
                for f in s.facets:
                    self.say(textwrap.fill(f"{f.name}: {', '.join(f.categories)}", 110, initial_indent="  - ", subsequent_indent="      "))
            options = {"a": "aprovar", "r": "propor de novo", "p": "pausar"}
            if problems:
                self.say("Falta resolver:\n  - " + "\n  - ".join(problems))
                del options["a"]
            got, change = self.request("O que faço com esta classificação?", options)
            if got == "e":
                self.edit(path)
            elif got in ("r", "mudar"):
                if got == "mudar":
                    self.changes.append(change)
                mapping.propose(self.con, self.root, study, protocol.require(self.con, study), self.models, self.say, change)
            else:
                had = self.con.execute("SELECT 1 FROM schemes WHERE study=?", (study,)).fetchone()
                reason = ("; ".join(self.changes) or self.ask("Por que a classificação mudou?\n> ")) if had else ""
                if had and not reason:
                    continue
                self.say(f"Classificação aprovada (versão {mapping.approve(self.con, self.root, study, reason)[0]}).")
                self.changes.clear()
                return

    # ---- amostras ----
    def answer(self, n: int, total: int, question: str) -> bool:
        got = self.choose(f"{question}  ({n}/{total})", {"s": "sim", "n": "não", "p": "pausar"})
        return got == "s"

    def sample_screen(self, study: str, p, phase: str) -> None:
        crit = p.criteria_hash()
        batch = screen.next_batch(self.con, study, phase, p)
        screen.draw_sample(self.con, self.root, study, phase, p)
        rows = screen.batches(self.con, study, phase, p)[batch]
        todo = [r[0] for r in self.con.execute("SELECT candidate_id FROM samples WHERE study=? AND phase=? AND crit=? AND batch=? "
                                               "AND human IS NULL", (study, phase, crit, batch)) if r[0] in rows]
        if todo:
            self.say(f"\nPreciso de você: conferir {len(todo)} artigos ({'título e resumo' if phase == 'title' else 'texto completo'}). "
                     "Decida sem ver a resposta dos modelos.")
            self.show_protocol_criteria(p)
        order = sorted(todo, key=lambda c: (c * 7919 + p.seed) % 10007)  # ordem embaralhada e estável
        for n, cid in enumerate(order, 1):
            r = rows[cid]
            self.say(f"\n#{cid} {r['title']} ({r['year']}; {r['venue'] or 'sem veículo'})")
            self.say(textwrap.fill(r["abstract"] or "(sem resumo)", 110, initial_indent="  ", subsequent_indent="  "))
            if r.get("pdf_path"):
                self.say(f"  PDF: {r['pdf_path']}")
            include = self.answer(n, len(order), "Este artigo deve ser incluído?")
            self.con.execute("UPDATE samples SET human=? WHERE study=? AND phase=? AND crit=? AND candidate_id=?",
                             ("include" if include else "exclude", study, phase, crit, cid))
            self.con.commit()
        screen.sample_file(self.root, study, phase, batch).unlink(missing_ok=True)  # respondida aqui: o CSV ficaria desatualizado
        r = screen.sample_result(self.con, study, phase, p, batch)
        if not r:
            return
        self.say(f"\nAmostra: {r['errors']} divergências em {r['n']} ({r['error']:.1%}; limite {p.max_error:.0%}).")
        if r["passed"]:
            return
        self.say(f"REPROVADA. Excluídos por engano: {r['false_exclusions']}; incluídos por engano: {r['false_inclusions']}")
        got = self.choose("O que fazer?", {"e": "ajustar os critérios (refaz a triagem)", "c": "continuar assim mesmo (fica no relatório)",
                                           "p": "pausar"})
        if got == "e":
            self.ask_change(study, "O que mudar nos critérios? (ex.: o que deveria ter entrado ou saído; Enter pausa)")
        else:
            self.waive(study, phase, crit, batch)

    def show_protocol_criteria(self, p) -> None:
        for prefix, items in (("I", p.inclusion), ("E", p.exclusion)):
            for i, t in enumerate(items, 1):
                self.say(textwrap.fill(f"{prefix}{i}. {t}", 110, initial_indent="  ", subsequent_indent="      "))

    def sample_answers(self, study: str, p, kind: str) -> None:
        version = mapping.answer_version(self.con, study, p) if kind == "classification" else slr.versions(p)[kind]
        labels = ({f"Q{i}": t for i, t in enumerate(p.quality, 1)} if kind == "quality"
                  else {f"F{i}": t for i, t in enumerate(p.extraction, 1)} if kind == "extraction" else {})
        path = answers.draw(self.con, self.root, study, kind, version, p, labels)
        data = answers.load(self.con, study, kind, version)
        todo = [(r[0], r[1]) for r in self.con.execute(
            "SELECT candidate_id,item FROM checks WHERE study=? AND kind=? AND version=? AND human IS NULL ORDER BY candidate_id,item",
            (study, kind, version)) if r[1] in data.get(r[0], {})]
        name = {"classification": "classificações", "quality": "notas de qualidade", "extraction": "valores extraídos"}[kind]
        if todo:
            self.say(f"\nPreciso de você: conferir {len(todo)} {name} no texto dos artigos.")
        for n, (cid, item) in enumerate(todo, 1):
            a = data[cid][item]
            title = self.con.execute("SELECT title FROM candidates WHERE id=?", (cid,)).fetchone()[0]
            self.say(f"\n#{cid} {title}")
            self.say(textwrap.fill(f"{labels.get(item.split(':')[0], item.split(':')[0])}", 110, initial_indent="  Item: "))
            self.say(textwrap.fill(str(a["value"]), 110, initial_indent="  Resposta: ", subsequent_indent="    "))
            if a["quote"]:
                self.say(textwrap.fill(f"“{a['quote']}”" + ("" if a["verified"] else " (NÃO localizada no texto)"), 110,
                                       initial_indent="  Citação: ", subsequent_indent="    "))
            if pdf := answers.pdf_path(self.con, cid):
                self.say(f"  PDF: {pdf}")
            ok = self.answer(n, len(todo), "A resposta está correta?")
            self.con.execute("UPDATE checks SET human=? WHERE study=? AND kind=? AND version=? AND candidate_id=? AND item=?",
                             (int(ok), study, kind, version, cid, item))
            self.con.commit()
        path.unlink(missing_ok=True)
        r = answers.result(self.con, study, kind, version, p)
        if not r:
            return
        self.say(f"\nAmostra: {r['errors']} erros em {r['n']} ({r['error']:.1%}; limite {p.max_error:.0%}).")
        if r["passed"]:
            return
        fix = "ajustar as facetas" if kind == "classification" else "ajustar o protocolo"
        got = self.choose("REPROVADA. O que fazer?", {"e": f"{fix} (refaz a etapa)", "c": "continuar assim mesmo (fica no relatório)",
                                                       "p": "pausar"})
        if got == "c":
            self.waive(study, kind, version)
        elif kind == "classification":
            if change := self.ask("O que mudar na classificação? (Enter pausa)\n> "):
                self.changes.append(change)
                mapping.propose(self.con, self.root, study, p, self.models, self.say, change)
            else:
                raise Pause
        else:
            self.ask_change(study, "O que mudar nas perguntas de qualidade ou nos campos extraídos? (Enter pausa)")

    def waive(self, study: str, *parts) -> None:
        self.con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?, '1')", (_waive_key(study, *parts),))
        self.con.commit()
        obs.event("study_sample_waived", study=study, parts=list(map(str, parts)))

    # ---- volume ----
    def checkpoint(self, study: str, p, n: int) -> None:
        """Muitos artigos antes das etapas caras: a pessoa decide se segue, recorta ou muda os critérios."""
        rows, phase = screen.included(self.con, study, p)
        read = "por título e resumo" if phase == "title" else "depois da leitura completa"
        self.say(f"\n{n} artigos foram incluídos {read}. É muito: as próximas etapas custam tempo e cota.")
        years = Counter(r["year"] for r in rows if r["year"])
        if len(years) > 1:
            self.say("Se ficar só com os mais recentes:")
            total = 0
            for year in sorted(years, reverse=True)[:6]:
                total += years[year]
                self.say(f"  de {year} em diante: {total}")
        self.say("\n".join(workload.remaining(self.con, study, p, rows, phase, self.models["B"] == "none")))
        self.quota(study, p)
        options = {"s": f"seguir com os {n}", "m": "ficar com os mais importantes (título, resumo e metadados)",
                   "a": "recortar por ano (reaproveita o que já foi feito)", "p": "pausar"}
        if "review" in p.methods:
            self.say("Quantos estudos a redação vai discutir em detalhe eu pergunto antes de escrever, com a recomendação do Advisor.")
        self.say("Você também pode escrever um critério novo para restringir; isso refaz a triagem.")
        got, change = self.request("O que faço?", options)
        if got == "s":
            accept_volume(self.con, study, p, n)
        elif got == "m":
            self.select(study, p)
        elif got == "a":
            self.restrict_years(study, p, rows)
        elif got == "mudar":
            self.revise(study, p, change)  # o plano alterado volta para aprovação
            self.changes[-1] = f"{POST_HOC} (after seeing {n} included studies): {change}"
        elif got == "e":
            self.edit(protocol.folder(self.root, study) / "protocol.json")

    def quota(self, study: str, p, limits: list[int] | None = None) -> None:
        """Estimativa da cota na hora de decidir o volume; é só informação e não interrompe o estudo."""
        try:
            self.say("\n".join(estimate.report(self.con, self.root, study, p, self.models, limits)))
        except Exception as e:  # noqa: BLE001
            obs.error("study.estimate", e, study=study)
            self.say(f"Não consegui estimar a cota ({type(e).__name__}); diagnóstico: /debug.")

    def restrict_years(self, study: str, p, rows: list) -> None:
        got = self.ask("A partir de que ano? (Enter volta)\n> ")
        if not got:
            return
        year = int(got) if got.isdigit() else 0
        kept = sum(r["year"] is None or r["year"] >= year for r in rows)  # sem ano continua elegível (regra da triagem)
        if year < 1900 or (p.year_to and year > p.year_to) or not kept or (p.year_from and year <= p.year_from):
            self.say("Esse ano não recorta nada ou não deixa nenhum artigo.")
            return
        new = p.model_copy(update={"year_from": year})
        self.change_protocol(study, new, f"{POST_HOC} (after seeing {len(rows)} included studies): restricted to publications "
                                         f"from {year} onwards")
        accept_volume(self.con, study, new, kept)
        self.say(f"Ficam {kept} artigos.")

    # ---- seleção por prioridade ----
    def select(self, study: str, p, wanted: int = 0) -> None:
        """O Candidate pontua, o código ordena, o Advisor recomenda quantos e a pessoa decide."""
        con = self.con
        rows = select.pool(con, study, p)
        if not rows:
            self.say("Não há artigos incluídos para priorizar.")
            return self._selection_done(study)
        saved = con.execute("SELECT value FROM meta WHERE key=?", (f"priorities:{study}",)).fetchone()
        old = p.priorities or (saved[0].split("\n") if saved and saved[0] else [])
        self.say(f"\nVou ordenar {len(rows)} artigos por aderência às perguntas de pesquisa e por metadados.")
        self.say("O que mais importa para você? Ex.: modelos de linguagem; resultados medidos em hardware")
        if old:
            self.say("Prioridades atuais: " + "; ".join(old))
        got = self.ask(f"Separe por ';'. Enter = {'manter' if old else 'só as perguntas de pesquisa'}; - = nenhuma\n> ")
        priorities = [] if got == "-" else [x.strip() for x in got.split(";") if x.strip()] or old
        con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (f"priorities:{study}", "\n".join(priorities)))
        con.commit()
        q = p.model_copy(update={"priorities": priorities})
        if left := len(select.unscored(con, study, q, rows)):
            self.go(f"Vou pontuar {left} artigos (cerca de {-(-left // screen.BATCH)} chamadas ao Candidate, mais uma amostra no Reviewer).")
        select.fetch_metrics(con, self.root / "cache", rows, self.say)
        if left := select.score(con, study, q, self.models, rows, self.say):
            raise SystemExit(f"litsynth: {left} artigos ficaram sem nota")
        ranked = select.ranking(con, study, q, rows)
        if a := select.agreement(con, study, q):
            self.say(f"Concordância com o segundo avaliador ({a['papers']} artigos): notas iguais em {a['same']:.0%}, "
                     f"opostas em {a['far']:.0%}.")
        limit = wanted or q.selection_limit
        if not limit:
            self.say("O Advisor está avaliando quantos manter...")
            tip = advice.recommend_cut(q, ranked, self.models["C"])
            limit = tip.studies if tip else min(100, len(ranked))
            if tip:
                self.say(textwrap.fill(tip.reason, 110, initial_indent=f"Advisor recomenda {limit}: ", subsequent_indent="  "))
            else:
                self.say(f"O Advisor não respondeu; o padrão é {limit}.")
        limit = min(limit, len(ranked))
        self.quota(study, q, [*estimate.SCOPES, limit])
        while True:
            q = q.model_copy(update={"selection_limit": limit})
            self.show_selection(study, q, ranked)
            got = self.ask("a = aprovar; um número = quantidade; +12 força a entrada do #12; -7 força a saída; peso 0.8 = peso "
                           "da aderência; 0 = não selecionar; p = pausar\n> ").lower().strip()
            known = {r["id"] for r in ranked}
            if got == "p":
                raise Pause
            if got in ("a", "0"):
                break
            if got.isdigit():
                limit = min(int(got), len(ranked))
            elif m := re.fullmatch(r"peso\s+(0(?:[.,]\d+)?|1(?:[.,]0+)?)", got):
                q = q.model_copy(update={"selection_weight": float(m.group(1).replace(",", "."))})
                ranked = select.ranking(con, study, q, rows)
            elif re.fullmatch(r"(?:[+-]#?\d+[\s,]*)+", got):
                inside, outside = list(q.force_in), list(q.force_out)
                for sign, number in re.findall(r"([+-])#?(\d+)", got):
                    cid = int(number)
                    if cid not in known:
                        self.say(f"#{cid} não está entre os artigos a priorizar.")
                        continue
                    add, drop = (inside, outside) if sign == "+" else (outside, inside)
                    if cid in drop:
                        drop.remove(cid)
                    if cid not in add:
                        add.append(cid)
                q = q.model_copy(update={"force_in": inside, "force_out": outside})
            else:
                self.say("Não entendi.")
        if got == "0":
            q = p.model_copy(update={"selection_limit": 0})
        if q != p:
            what = (f"priority selection of {q.selection_limit} of {len(rows)} records" if q.selection_limit
                    else "priority selection removed")
            self.change_protocol(study, q, f"{POST_HOC} (after seeing {len(rows)} included records): {what}")
        self._selection_done(study)
        if q.selection_limit:
            n = len(screen.included(con, study, q)[0])
            if q.checkpoint and n > q.checkpoint:
                accept_volume(con, study, q, n)
            self.say(f"Seguem {n} artigos. Lista completa: {select.write_list(con, self.root, study, q)}")

    def _selection_done(self, study: str) -> None:
        self.con.execute("DELETE FROM meta WHERE key=?", (_select_key(study),))
        self.con.commit()

    def show_selection(self, study: str, p, ranked: list) -> None:
        chosen = select.cut(ranked, p)
        path = select.write_list(self.con, self.root, study, p, p.selection_limit)
        years = Counter(r["year"] or 0 for r in ranked if r["id"] in chosen)
        total = Counter(r["year"] or 0 for r in ranked)
        self.say(f"\n{len(chosen)} de {len(ranked)} selecionados (aderência {p.selection_weight:.0%}). Por ano: "
                 + ", ".join(f"{y or 's/ano'}: {years[y]} de {total[y]}" for y in sorted(total, reverse=True)[:6]))
        outside = [r for r in ranked if r["id"] not in chosen][:5]
        if outside:
            self.say("Logo abaixo do corte (confira):")
            for r in outside:
                self.say(f"  #{r['id']} {r['score']:.2f} ({r['year']}) {r['title'][:90]}")
        self.say(f"Lista com notas e justificativas: {path}")

    def size(self, study: str, p, n: int) -> None:
        """Antes de escrever: o Advisor recomenda quantos estudos discutir e a pessoa decide."""
        rows = screen.included(self.con, study, p)[0]
        self.say(f"\n{n} estudos entram na revisão. Todos ficam nas tabelas; falta decidir quantos a redação lê e discute em detalhe "
                 "(os de maior nota de qualidade; empate, o mais recente).")
        self.say("O Advisor está avaliando...")
        got = advice.recommend(self.con, study, p, rows, self.models["C"])
        suggested = got.studies if got else min(n, p.deep_limit or n)
        if got:
            self.say(textwrap.fill(got.reason, 110, initial_indent=f"Advisor recomenda {suggested}: ", subsequent_indent="  "))
        else:
            self.say(f"O Advisor não respondeu; o padrão é {suggested}.")
        while True:
            answer = self.ask(f"Quantos discutir em detalhe? Enter = {suggested}; um número; 0 = todos os {n}; p = pausar\n> ").lower()
            if answer == "p":
                raise Pause
            if not answer or answer.isdigit():
                break
            self.say("Responda com um número, Enter ou p.")
        limit = int(answer) if answer else suggested
        limit = 0 if limit == 0 or limit >= n else limit
        if limit != p.deep_limit:
            self.change_protocol(study, p.model_copy(update={"deep_limit": limit}),
                                 f"Narrative synthesis set to {limit or 'all'} of {n} included studies"
                                 + (f" (Advisor suggested {got.studies})" if got else ""))
            p = protocol.require(self.con, study)
        self.con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (_size_key(study, p), str(limit)))
        self.con.commit()

    # ---- resultado de cada estudo concluído ----
    def milestone(self, study: str, code: str, arg: str | None) -> None:
        """Quando um estudo termina (busca, triagem das bases, snowballing, mapeamento) e outro vai começar: mostra o resultado
        e a pessoa decide para onde ir. A revisão é a última e é mostrada na entrega."""
        if code in ("new", "approve"):
            return
        p = protocol.require(self.con, study)
        iterated = self.con.execute("SELECT 1 FROM snow_runs WHERE study=? AND iteration>0", (study,)).fetchone()
        if code in ("search", "start_set"):
            rank = 0
        elif code == "snowball":
            rank = 2
        elif code in ("checkpoint", "prioritize", "select", "fetch", "screen") or (code == "sample" and arg in screen.PHASES):
            rank = 2 if iterated else 1
        elif code in ("facets", "facets_approve", "classify", "map") or (code == "sample" and arg == "classification"):
            rank = 3
        else:
            rank = 4
        reached = [name for name, level, wanted in (
            ("search", 1, bool(p.queries)), ("base", 2, bool(p.queries)), ("snowball", 3, "snowballing" in p.methods),
            ("mapping", 4, "mapping" in p.methods and "review" in p.methods)) if wanted and rank >= level]
        if not reached:
            return
        records = search.records(self.con, study, p)
        kept = [r["id"] for r in screen.included(self.con, study, p)[0]]

        def key(name: str) -> str:
            what = [p.criteria_hash(), p.year_from, p.year_to, len(records)]
            if name != "search":
                what += [p.selection_limit, len(kept)]
            return f"milestone:{study}:{name}:" + hashlib.sha256(json.dumps(what, default=str).encode()).hexdigest()[:16]

        name = reached[-1]
        if self.con.execute("SELECT 1 FROM meta WHERE key=?", (key(name),)).fetchone():
            return
        report = self.result(study, p, name, records, kept)
        following = LABELS.get(code, code) + (f" ({PHASE_LABELS[arg]})" if arg in PHASE_LABELS else "")
        while True:
            got = self.ask(f"\nPara onde seguir? Enter: continuar ({following}); a: abrir o relatório; p: pausar;\n"
                           "ou escreva o que quer mudar (consultas, anos, critérios, métodos...)\n> ")
            if got.lower() == "a" and report:
                try:
                    viewer.show(self.root, study, report, self.say)
                except SystemExit as e:
                    self.say(str(e))
                continue
            if got.lower() == "p":
                raise Pause
            if not got or len(got) >= 6:
                break
            self.say("Não entendi.")
        for passed in reached:  # visto: não pergunta de novo enquanto os resultados forem estes
            self.con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?, '1')", (key(passed),))
        self.con.commit()
        obs.event("study_milestone", study=study, milestone=name, change=bool(got))
        if got:
            self.revise(study, p, got)
            raise Replan

    def result(self, study: str, p, name: str, records: list, kept: list) -> str | None:
        """Mostra o resultado do estudo concluído; devolve o nome do relatório para abrir."""
        out = protocol.folder(self.root, study)
        title = {"search": "Busca nas bases concluída", "base": "Triagem das bases concluída",
                 "snowball": "Snowballing concluído", "mapping": "Mapeamento concluído"}[name]
        self.say(f"\n=== {title} ===")
        if name == "mapping":
            report = out / "mapping.md"
            if report.is_file() and (part := re.search(r"(?ms)^## Answers to the research questions\n(.*?)(?=^## |\Z)",
                                                       report.read_text())):
                body = part.group(1).strip()
                self.say(f"{body[:3000]}{' […]' if len(body) > 3000 else ''}")
            self.say(f"Relatório: {report.with_suffix('.html')}")
            return "mapping"
        scope = "snowball" if name == "snowball" or not p.queries else "base"  # sem consultas, tudo vem do snowballing
        added = [r for r in records if (r["batch"] != 0) == (scope == "snowball")] if p.queries else records
        ids = {r["id"] for r in added}
        self.say(f"  {len(added)} registros" + ("" if name == "search" else f"; incluídos até aqui: {len(ids & set(kept))}"))
        try:
            made = landscape.build(self.con, self.root, study, p, scope, self.say)
            if not made:
                return None
            if name != "search":
                flow.write_flow(self.con, self.root, study, p)
            overview.build(self.con, self.root, study, p)
            report_html.rebuild(out)
        except Exception as e:  # noqa: BLE001  (sem panorama a pessoa ainda decide)
            obs.error("study.guide.landscape", e, study=study, scope=scope)
            self.say(f"Não consegui montar o panorama ({type(e).__name__}: {str(e)[:150]}); diagnóstico: /debug.")
            return None
        self.say("\n".join(landscape.summary(out, scope)))
        self.say(f"Panorama: {made.with_suffix('.html')}")
        return made.stem

    # ---- parada antes das etapas ----
    def gate(self, study: str, p, code: str, arg: str | None) -> None:
        """Antes de começar cada etapa (busca, triagens, rodada de snowballing, mapeamento e revisão): mostra o consumo
        estimado, deixa limitar a quantidade de artigos e espera a pessoa, também no modo autônomo."""
        name = {"title": "title", "fulltext": "fulltext"}.get(arg) if code == "screen" else STAGE_OF.get(code)
        if not name or (name == "base" and not p.queries) or (code == "start_set" and p.queries):
            return  # com buscas, o conjunto inicial faz parte da etapa das bases
        extra = snowball.next_iteration(self.con, study) if code == "snowball" else 0 if code == "start_set" else None

        def key(q) -> str:
            what = [name, study, q.criteria_hash(), q.year_from, q.year_to, q.selection_limit, extra]
            if name == "base":
                what.append(q.summary_key())
            return "estimate:" + hashlib.sha256(json.dumps(what, default=str).encode()).hexdigest()[:16]

        if self.con.execute("SELECT 1 FROM meta WHERE key=?", (key(p),)).fetchone():
            return
        title = estimate.STAGES[name] + (f" (rodada {extra})" if code == "snowball" else "")
        self.say(f"\nAntes de começar {title}:")
        wanted, records, reading, scope_before = p.selection_limit, None, p.mapping_reading, p.mapping_scope
        choose_reading = name == "mapping" and "mapping" in p.methods
        choose_scope = name == "mapping" and "mapping" in p.methods  # a base do mapeamento se escolhe à parte da revisão
        # todos os registros são triados pelo resumo, qualquer que seja o limite; com revisão, o número é o da revisão (outra pergunta)
        adjustable = name != "title" and not (choose_scope and "review" in p.methods)
        try:
            if name == "base" and not screen.eligible(self.con, study, "title", p):
                records = self.count(p)[0]
        except Exception as e:  # noqa: BLE001
            obs.error("study.estimate.count", e, study=study)
        while True:
            try:
                if choose_reading:
                    self.say("Como o mapeamento lê os artigos? Consumo de cada modo (só a classificação):\n"
                             + "\n".join(estimate.reading_options(self.con, self.root, study, p, self.models)))
                self.say("\n".join(estimate.stage(self.con, self.root, study, p, self.models, name, records, wanted)))
                if base := self.base_sizes(study, p, name, wanted):
                    self.say(base)
            except Exception as e:  # noqa: BLE001  (sem estimativa a pessoa ainda decide)
                obs.error("study.estimate.stage", e, study=study, stage=name)
                self.say(f"Não consegui estimar o consumo ({type(e).__name__}: {str(e)[:150]}); diagnóstico: /debug.")
            change = ""
            if wanted != p.selection_limit:
                change = f" com {'no máximo ' + str(wanted) if wanted else 'todos os'} artigos"
            got = self.ask(f"Enter para começar{change}; " + ("um número para limitar quantos artigos seguem (0 = todos); "
                           if adjustable else "") + ("a para mapear todos os aceitos, s para só os selecionados da revisão; "
                           if choose_scope else "") + ("t, e ou r para ler o texto completo, só trechos por embeddings ou só o resumo; "
                           if choose_reading else "") + "p para pausar > ").lower()
            if got.startswith("p"):
                raise Pause
            if not got:
                break
            if adjustable and got.isdigit():
                wanted = int(got)
            elif choose_scope and got in ("a", "s"):
                scope = {"a": "all", "s": "selected"}[got]
                if scope != p.mapping_scope:
                    self.say(apply_edit(self.con, self.root, study, "mapping_scope", scope, "escolha da pessoa antes do mapeamento"))
                    p = protocol.require(self.con, study)
            elif choose_reading and got in ("t", "e", "r"):
                mode = {"t": "fulltext", "e": "excerpts", "r": "abstract"}[got]
                if mode != p.mapping_reading:
                    self.say(apply_edit(self.con, self.root, study, "mapping_reading", mode, "escolha da pessoa antes do mapeamento"))
                    p = protocol.require(self.con, study)
            else:
                self.say("Não entendi.")
        changed = wanted != p.selection_limit or p.mapping_reading != reading or p.mapping_scope != scope_before
        if wanted != p.selection_limit:
            self.limit_articles(study, p, wanted)
            p = protocol.require(self.con, study)
        self.con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?, '1')", (key(p),))
        self.con.commit()
        obs.event("study_stage_started", study=study, stage=name, iteration=extra, limit=p.selection_limit)
        if changed:
            raise Replan
        # a confirmação vale também para o aviso da própria etapa (modo com conferência)
        self.auto_confirm = code in ("screen", "snowball", "facets", "classify", "quality", "extract", "review")

    def base_sizes(self, study: str, p, name: str, wanted: int) -> str:
        """O tamanho da base de cada método antes de ele começar, para a pessoa escolher com os números à vista."""
        if name not in ("mapping", "review") or protocol.latest(self.con, study) is None:
            return ""
        try:
            every = len(mapping.mapped(self.con, study, p.model_copy(update={"mapping_scope": "all", "selection_limit": 0})))
            chosen = len(mapping.mapped(self.con, study, p.model_copy(update={"mapping_scope": "selected"})))
        except SystemExit:  # ainda sem triagem completa
            return ""
        if name == "mapping":
            return (f"Base do mapeamento: {every} artigos se mapear todos os aceitos, {chosen} se mapear só os selecionados para a "
                    f"revisão. Hoje: {'todos os aceitos' if p.mapping_scope == 'all' else 'os selecionados'}.")
        limit = f"os {wanted} mais prioritários" if wanted else "sem corte"
        return (f"Base da revisão: {chosen} artigos hoje ({limit}); sem corte seriam {every}. O mapeamento pode continuar com uma base "
                f"maior (alcance: {'todos' if p.mapping_scope == 'all' else 'selecionados'}).")

    def limit_articles(self, study: str, p, wanted: int) -> None:
        """Aplica a quantidade escolhida pela seleção por prioridade: com registros já triados, abre a escolha; antes disso,
        grava o limite no protocolo e o corte acontece depois da triagem por resumo."""
        if wanted and select.pool(self.con, study, p):
            return self.select(study, p, wanted)
        seen = bool(screen.decisions(self.con, study, "title", p.criteria_hash()))
        what = f"priority selection limited to {wanted} studies" if wanted else "priority selection removed"
        self.change_protocol(study, p.model_copy(update={"selection_limit": wanted}),
                             f"{POST_HOC} (during the study): {what}" if seen else f"Set before screening: {what}")

    # ---- passos ----
    def step(self, study: str, code: str, arg: str | None) -> None:
        con, root, say, models = self.con, self.root, self.say, self.models
        if code == "new":
            return self.new(study)
        if code == "approve":
            return self.approve(study)
        p = protocol.require(con, study)
        force = forced(con, study)
        self.gate(study, p, code, arg)
        if code == "checkpoint":
            self.checkpoint(study, p, int(arg))
        elif code == "size":
            self.size(study, p, int(arg))
        elif code == "select":
            self.select(study, p)
        elif code == "prioritize":
            rows = select.pool(con, study, p)
            self.go(f"Vou pontuar {len(select.unscored(con, study, p, rows))} artigos novos para a seleção por prioridade.")
            select.fetch_metrics(con, root / "cache", rows, say)
            select.score(con, study, p, models, rows, say)
        elif code == "search":
            self.search(study, p)
        elif code == "start_set":
            if snowball.start_set(con, study, p, say):
                found = {r[0] for r in con.execute("SELECT note FROM snow_runs WHERE study=? AND direction='start'", (study,))}
                kept = [k for k in p.known_papers if k in found]
                if not self.attended and (kept or p.queries):
                    lost = "; ".join(k for k in p.known_papers if k not in found)
                    self.say(f"  não achei nas bases e sigo sem: {lost}. Para incluir, ponha o PDF em {root / 'inbox'}.")
                    self.change_protocol(study, p.model_copy(update={"known_papers": kept}),
                                         "correção automática: artigos conhecidos não achados foram retirados: "
                                         + "; ".join(k for k in p.known_papers if k not in found))
                    return
                self.ask_change(study, "Há artigos do conjunto inicial que não achei. Escreva o título correto ou o DOI, "
                                       "ou diga para retirá-los (Enter pausa).")
        elif code == "screen":
            if arg == "title":
                rows = search.records(con, study, p)
                if not screen.decisions(con, study, "title", p.criteria_hash()):  # estudo novo: os anos já valem os publicados
                    say("\nPreprints do arXiv:")
                    say("  " + preprints.describe(preprints.resolve(con, say, [r["id"] for r in rows])))
                    rows = search.records(con, study, p)
                if any(not (r["abstract"] or "").strip() and r["doi"] for r in rows):
                    say("\nCompletando resumos...")
                    search.fill_abstracts(con, rows, say)
            d = screen.decisions(con, study, arg, p.criteria_hash())
            n = sum("final" not in d.get(r["id"], {}) for r in screen.eligible(con, study, arg, p))
            self.go(f"Vou triar {n} artigos por {'título e resumo' if arg == 'title' else 'texto completo'} ("
                    + ("um modelo, sem revisor)." if models["B"] == "none" else "dois modelos + desempate)."))
            while True:
                res = screen.screen(con, study, p, arg, models, say, force=force)
                say(f"  {res}")
                if arg != "fulltext" or not p.selection_limit or res["erros"]:
                    break
                # excluído na leitura abre vaga para o próximo da ordem; se o PDF já existe, é lido agora
                have = screen.decisions(con, study, arg, p.criteria_hash())
                if all("final" in have.get(r["id"], {}) for r in screen.eligible(con, study, arg, p)):
                    break
        elif code == "fetch":
            from .commands import fetch_included
            self.go("Vou baixar os PDFs dos artigos incluídos por título e resumo.")
            while True:
                tried = con.execute("SELECT count(*) FROM pdfs").fetchone()[0]
                res = fetch_included(con, root, self.cfg, study, p, say)
                say(f"  {res}")
                # com seleção por prioridade, PDF indisponível abre vaga: baixa o próximo da ordem
                if not p.selection_limit or state(con, root, study) != ("fetch", None) \
                        or con.execute("SELECT count(*) FROM pdfs").fetchone()[0] == tried:
                    break
            if res["faltam"] and not self.attended:
                say(f"  {res['faltam']} PDFs não vieram; sigo sem eles (constam no relatório). Para incluí-los depois, ponha em "
                    f"{root / 'inbox'} e chame /auto. Lista com título, DOI e link: {res.get('lista')}")
            elif res["faltam"]:
                self.choose(f"{res['faltam']} PDFs não vieram. Dá para baixá-los à mão e pôr em {root / 'inbox'} (nome <id>.pdf); a lista com título, DOI e link está em {res.get('lista')}.",
                            {"c": "continuar sem eles", "p": "pausar para baixar"})
        elif code == "sample":
            if arg in screen.PHASES:
                self.sample_screen(study, p, arg)
            else:
                self.sample_answers(study, p, arg)
        elif code == "snowball":
            self.go("Vou buscar referências e citações dos artigos incluídos (snowballing).")
            res = snowball.iterate(con, study, p, say=say)
            say(f"  {res}")
            if res.get("scopus_falhou"):  # não troca de fonte sem avisar: o resultado não deve depender de uma queda
                self.choose(f"O Scopus falhou em {res['scopus_falhou']} listas, mesmo repetindo.",
                            {"a": "usar Semantic Scholar e OpenAlex nesses artigos (fica registrado)",
                             "p": "pausar e tentar o Scopus depois"})
                say(f"  {snowball.iterate(con, study, p, say=say, accept_failures=True)}")
            elif res.get("falhas") and not self.attended:
                say("  algumas fontes de citação falharam; registro a lacuna e sigo")
                say(f"  {snowball.iterate(con, study, p, say=say, accept_failures=True)}")
            elif res.get("falhas"):
                self.choose("Algumas fontes falharam.", {"c": "registrar a lacuna e seguir", "p": "pausar e tentar depois"})
                say(f"  {snowball.iterate(con, study, p, say=say, accept_failures=True)}")
        elif code == "facets":
            self.go("Vou ler os resumos dos incluídos e propor as facetas do mapeamento.")
            mapping.propose(con, root, study, p, models, say)
        elif code == "facets_approve":
            if self.attended or not self.auto_facets(study):
                self.facets_approve(study)
        elif code == "classify":
            self.go(f"Vou classificar {len(mapping.mapped(con, study, p))} artigos"
                    + {"abstract": " por título e resumo.", "excerpts": " por título, resumo e trechos escolhidos por embeddings."}
                    .get(p.mapping_reading, "."))
            say(f"  {mapping.classify(con, study, p, models, say)}")
        elif code == "map":
            say(f"\nMapeamento salvo em {mapping.report(con, root, study, p, models, say).with_suffix('.html')}")
        elif code in ("quality", "extract"):
            what = "avaliar a qualidade" if code == "quality" else "extrair os dados"
            self.go(f"Vou {what} de {len(screen.included(con, study, p)[0])} estudos.")
            say(f"  {getattr(slr, code)(con, study, p, models, say, force=force)}")
        elif code == "review":
            self.go("Vou escrever o relatório. É a etapa mais demorada.")
            res = slr.report(con, root, study, p, self.cfg, say, force)
            say(f"\nRevisão salva em {res['html']}: {res['words']} palavras, {res['references']} referências")
            if res["open_issues"] or res["skipped"] or res["editor_warning"]:
                say(f"  AVISO: {res['open_issues']} parágrafos com ressalvas (review_checks.html); {res['skipped']} estudos sem ficha; "
                    f"{res['editor_warning']}")

    # ---- erros ----
    def wait(self, seconds: int) -> None:
        for left in range(seconds, 0, -1):
            if left == seconds or left % 15 == 0:
                self.say(f"  tentando de novo em {left}s... (Ctrl+C pausa)")
            self.sleep(1)

    def search(self, study: str, p) -> None:
        self.say("\nBuscando nas bases...")
        for wait in (*recovery.RETRY_WAITS, None):
            failures: list[dict] = []
            self.say(f"  {search.run_queries(self.con, self.root / 'cache', study, p, self.say, failures)}")
            if wait is None or not failures or any(f["kind"] not in recovery.TRANSIENT for f in failures):
                break
            self.wait(wait)  # só falhas passageiras: repete sozinho (as consultas completas não são refeitas)
        for k, ok in search.known_found(self.con, study, p):
            self.say(f"  artigo conhecido {'achado' if ok else 'NÃO ACHADO'}: {k}")
        if failures:
            self.fix_search(study, p, failures[0], len(failures))

    def fix_search(self, study: str, p, failure: dict, pending: int) -> None:
        """Mostra o problema de uma consulta e aplica a correção escolhida (as demais voltam na rodada seguinte)."""
        source, query, kind = failure["source"], failure["query"], failure["kind"]
        self.say(f"\nProblema na busca ({pending} consulta{'s' if pending > 1 else ''}) — {source}: {recovery.LABELS[kind]}"
                 + (f" ({failure['total']} resultados; limite {p.max_per_query})" if kind == "too_many" else ""))
        self.say(textwrap.fill(query, 110, initial_indent="  consulta: ", subsequent_indent="    "))
        if kind != "too_many":
            self.say(f"  erro: {failure['message'][:300]}")
        self.say("O Advisor está analisando...")
        diagnosis, better, total = recovery.suggestion(p, failure, self.models["C"], search.count, self.say)
        if diagnosis:
            self.say(textwrap.fill(diagnosis, 110, initial_indent="Advisor: ", subsequent_indent="  "))
        if kind == "auth":
            self.say("  Para corrigir o acesso: litsynth setup (num terminal) ou conecte-se à rede da instituição.")

        options: list[tuple[str, dict | None]] = []
        others = [q for q in p.queries if (q.source, q.query) != (source, query)]
        if better:
            self.say(textwrap.fill(better, 110, initial_indent=f"  sugestão ({total} resultados): ", subsequent_indent="    "))
            queries = [q.model_copy(update={"query": better, "origin": "adapted"}) if (q.source, q.query) == (source, query) else q
                       for q in p.queries]
            options.append((f"usar a consulta sugerida ({total} resultados)", {"queries": queries}))
        if kind in (*recovery.TRANSIENT, "quota", "other"):
            options.append(("tentar de novo agora", {}))
        if kind == "too_many":
            options.append((f"baixar todos: aumentar o limite para {failure['total']} (mais artigos para triar)",
                            {"max_per_query": failure["total"]}))
        if not p.pilot:
            options.append((f"modo piloto: só {PILOT_SIZE} resultados por consulta (ensaio, não vale como revisão)",
                            {"pilot": PILOT_SIZE, "sample_min": min(p.sample_min, PILOT_SAMPLE)}))
        if others:
            options.append(("retirar esta consulta", {"queries": others}))
            if kind in ("auth", "quota") and (rest := [q for q in p.queries if q.source != source]) and len(rest) < len(others):
                options.append((f"seguir sem a base {source} (retira todas as consultas dela)", {"queries": rest}))
        mine = any(q.origin == "string" for q in p.queries if (q.source, q.query) == (source, query))
        if mine:
            self.say("  Esta consulta vem da SUA string de busca: só mudo se você escolher.")
        if not self.attended and not (mine and kind not in ("auth", "quota")):
            automatic = self.automatic_fix(kind, bool(better), options)
            if automatic:
                label, change = automatic
                self.change_protocol(study, p.model_copy(update=change), f"correção automática da busca ({source}, "
                                     f"{recovery.LABELS[kind]}): {label}; consulta anterior: {query}")
                return None
            if kind in (*recovery.TRANSIENT, "auth", "quota"):
                self.say("A base continua indisponível." if kind in recovery.TRANSIENT else
                         f"Parei sem mudar o protocolo: {recovery.LABELS[kind]}. Resolva e rode /auto de novo; a consulta fica como está.")
                raise Pause
        menu = {str(i): label for i, (label, _) in enumerate(options, 1)} | {"p": "pausar"}
        got, change = self.request("Como corrigir?" + (" (1 é a recomendada)" if better else ""), menu)
        if got == "mudar":
            return self.revise(study, p, change)  # o plano alterado volta para aprovação
        if got == "e":
            return self.edit(protocol.folder(self.root, study) / "protocol.json")
        label, change = options[int(got) - 1]
        if not change:
            return None
        self.change_protocol(study, p.model_copy(update=change), f"correção da busca ({source}, {recovery.LABELS[kind]}): {label}; "
                             f"consulta anterior: {query}")
        return None

    @staticmethod
    def automatic_fix(kind: str, suggested: bool, options: list) -> tuple | None:
        """A correção que dispensa perguntar: só a consulta sugerida e validada. Retirar uma base por falha de acesso ou de cota
        muda o estudo (menos registros, base ausente do relatório): só a pessoa escolhe."""
        return options[0] if suggested else None

    def change_protocol(self, study: str, new, reason: str) -> None:
        """A escolha do usuário é a aprovação: grava nova versão com o motivo no histórico."""
        path = protocol.folder(self.root, study) / "protocol.json"
        path.write_text(new.model_dump_json(indent=2))
        version, _ = protocol.approve(self.con, self.root, study, reason)
        self.say(f"Protocolo v{version} gravado ({reason[:90]}...).")

    def troubleshoot(self, step: str, problem: str) -> None:
        """Uma etapa falhou: o Advisor explica; o usuário repete, troca o modelo envolvido ou pausa."""
        output = "\n".join([*self.recent, problem])
        self.say(f"\nA etapa '{LABELS.get(step, step)}' não terminou: {problem[:300]}")
        self.say("O Advisor está analisando...")
        if text := recovery.explain(step, output, self.models["C"]):
            self.say(textwrap.fill(text, 110, initial_indent="Advisor: ", subsequent_indent="  "))
        switches = recovery.model_alternatives(self.cfg.get("models", {}), output)
        menu = {"1": "tentar de novo"}
        menu |= {str(i): f"usar {model} como {role} neste projeto e tentar de novo" for i, (role, model) in enumerate(switches, 2)}
        got = self.choose("Como continuar? (diagnóstico completo: /debug)", menu | {"p": "pausar"})
        if got != "1":
            role, model = switches[int(got) - 2]
            path = names.config(self.root)
            path.write_text(project.set_models(path.read_text(), {role: model}))
            self.cfg["models"][role] = model
            os.environ[f"{role.upper()}_MODEL"] = model
            self.models = {"A": self.cfg["models"].get("candidate"), "B": self.cfg["models"].get("reviewer"),
                           "C": self.cfg["models"].get("advisor")}
            obs.event("study_model_switched", role=role, model=model, step=step)
            protocol.record_models(self.con, self.cfg["models"], f"switched after a failure in step '{step}': {problem[:200]}")
            self.say(f"{role} agora é {model}.")

    def progress(self, study: str, code: str, arg: str | None) -> str:
        """"Etapa 3 de 6 — Triagem por resumo (...)": onde se está no caminho inteiro."""
        cur = protocol.latest(self.con, study)
        methods = cur[1].methods if cur else []
        stages = ["Plano", "Busca", "Triagem por resumo", "Triagem por texto completo",
                  *(["Snowballing"] if "snowballing" in methods else []), *(["Mapeamento"] if "mapping" in methods else []),
                  *(["Revisão sistemática"] if "review" in methods else [])]
        stage = {"new": "Plano", "approve": "Plano", "checkpoint": "Triagem por texto completo", "size": "Revisão sistemática", "select": "Triagem por texto completo", "prioritize": "Triagem por texto completo", "search": "Busca", "start_set": "Busca", "fetch": "Triagem por texto completo",
                 "snowball": "Snowballing", "facets": "Mapeamento", "facets_approve": "Mapeamento", "classify": "Mapeamento",
                 "map": "Mapeamento", "quality": "Revisão sistemática", "extract": "Revisão sistemática", "review": "Revisão sistemática"}.get(code)
        if code in ("screen", "sample"):
            stage = {"title": "Triagem por resumo", "fulltext": "Triagem por texto completo", "classification": "Mapeamento",
                     "quality": "Revisão sistemática", "extraction": "Revisão sistemática"}[arg]
        what = LABELS[code] + (f" ({PHASE_LABELS[arg]})" if arg in PHASE_LABELS and arg not in ("title", "fulltext") else "")
        where = f"Etapa {stages.index(stage) + 1} de {len(stages)} — {stage}" if cur and stage in stages else "Etapa 1 — Plano"
        return f"=== {where}: {what}"

    def deliver(self, study: str, p) -> None:
        """Entrega: o resumo do relatório na tela e onde estão os arquivos."""
        folder = self.root / "outputs" / study
        self.say(f"\nRelatório do estudo, com uma seção por etapa: {overview.build(self.con, self.root, study, p).with_suffix('.html')}")
        for name in (slr.document(folder), "mapping.md"):
            report = folder / name
            if not report.exists():
                continue
            text = report.read_text()
            part = re.search(r"(?ms)^## (?:Abstract|Answers to the research questions)\n(.*?)(?=^## |\Z)", text)
            if part:
                body = part.group(1).strip()
                self.say(f"\n{name}:\n\n{body[:3500]}{' […]' if len(body) > 3500 else ''}")
            self.say(f"\nRelatório completo: {report.with_suffix('.html')}")
        report_html.rebuild(folder)  # agora que todos existem, o menu de cada página leva aos outros
        if not p.human_check:
            self.say("Sem verificação humana: confira nos artigos o que for usar.")
        which = "" if study == "main" else f" --study {study}"
        self.say(f"\nEstudo '{study}' concluído. Para ler no navegador: /open{which} (ou litsynth open{which})\nRelatórios em {folder}\n"
                 f"Para arquivar com manifesto e hashes: litsynth study package --study {study}; para conferir o que está gravado: "
                 f"litsynth study replay --study {study}")

    def note_models(self) -> None:
        """Modelo trocado desde a última vez (ex.: à mão no litsynth.toml) entra no histórico, com o motivo."""
        current = self.cfg.get("models", {})
        changed = [c for c in protocol.pending_models(self.con, current) if c[1]]
        reason = ""
        if changed:
            self.say("\nModelo trocado desde a última execução: " + "; ".join(f"{r}: {a} → {b}" for r, a, b in changed))
            reason = self.ask("Por que trocou? (aparece nas limitações dos relatórios; Enter = não informar)\n> ")
        protocol.record_models(self.con, current, reason)

    def run(self, name: str | None = None) -> None:
        try:
            study = self.pick(name)
            self.note_models()
            retried: tuple | None = None
            while True:
                if any((self.root / "inbox").glob("*.pdf")):
                    from ..inbox import import_inbox
                    self.say(f"inbox: {import_inbox(self.con, self.root, self.say)}")
                code, arg = state(self.con, self.root, study)
                if code == "done":
                    p = protocol.require(self.con, study)
                    flow.write_flow(self.con, self.root, study, p)
                    self.deliver(study, p)
                    return
                try:
                    self.milestone(study, code, arg)
                except Replan:
                    continue
                self.say("\n" + self.progress(study, code, arg))
                self.recent.clear()
                cur = protocol.latest(self.con, study)
                self.attended = bool(cur and cur[1].human_check)
                try:
                    self.step(study, code, arg)
                except SystemExit as e:
                    self.troubleshoot(code, str(e))
                    continue
                except Pause:
                    raise
                except Replan:
                    continue
                except backends.QuotaExhausted as e:  # não adianta tentar de novo: para e diz quando voltar
                    obs.error("study.guide.quota", e, study=study, step=code)
                    raise SystemExit(f"litsynth: {e}") from e
                except Exception as e:  # noqa: BLE001
                    obs.error("study.guide.step", e, study=study, step=code)
                    self.troubleshoot(code, f"{type(e).__name__}: {e}")
                    continue
                # etapa automática que não avançou (erros do modelo ou da rede): repete uma vez sozinha, depois pergunta
                if code not in ("new", "approve", "checkpoint", "size", "select", "facets_approve", "sample", "search", "start_set") \
                        and state(self.con, self.root, study) == (code, arg):
                    if retried != (code, arg):
                        retried = (code, arg)
                        self.say("A etapa não terminou; tentando de novo uma vez.")
                        self.auto_confirm = True  # já foi confirmada
                        continue
                    self.troubleshoot(code, "houve falhas em parte dos itens (veja as linhas acima)")
                    retried = None
        except Pause:
            self.say(RESUME)
        except SystemExit as e:
            self.say(f"Parou: {e}\n{RESUME}")


STAGE_OF = {"search": "base", "start_set": "snowball", "fetch": "fulltext", "snowball": "snowball", "facets": "mapping", "facets_approve": "mapping",
            "classify": "mapping", "quality": "review", "extract": "review", "review": "review"}
LABELS = {"checkpoint": "volume de artigos", "select": "seleção dos mais importantes", "prioritize": "notas de prioridade", "size": "tamanho da redação", "new": "novo protocolo", "approve": "aprovação do protocolo", "search": "busca", "start_set": "conjunto inicial",
          "screen": "triagem", "fetch": "download dos PDFs", "sample": "sua conferência", "snowball": "snowballing",
          "facets": "facetas", "facets_approve": "aprovação das facetas", "classify": "classificação", "map": "mapeamento",
          "quality": "qualidade", "extract": "extração", "review": "síntese da revisão"}
PHASE_LABELS = {"title": "título e resumo", "fulltext": "texto completo", "classification": "classificação",
                "quality": "qualidade", "extraction": "extração", "changed": "o arquivo mudou"}


def run(con, root: Path, cfg: dict, study: str | None = None, ask=input, say=print, talk: str = "",
        edit_in_terminal: bool = True) -> None:
    Guide(con, root, cfg, ask, say, talk, edit_in_terminal).run(study)
