"""`/auto` (e `lit-review auto`): faz o próximo passo do estudo, em sequência, e só para quando precisa do usuário.

Decisões do usuário: aprovar o protocolo e as facetas, conferir amostras (um item por vez, no terminal) e resolver problemas.
Tudo é salvo a cada resposta: interromper e chamar de novo continua do mesmo ponto.
"""
import os
import shlex
import subprocess
import sys
import textwrap
from pathlib import Path

from pydantic import ValidationError

from .. import obs
from . import answers, flow, mapping, protocol, screen, search, slr, snowball, workload

PILOT_SIZE, PILOT_SAMPLE = 25, 10  # modo piloto: resultados por consulta e mínimo da amostra
RESUME = "Pausado. Use /auto (ou lit-review auto) para retomar."


class Pause(Exception):
    pass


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


def state(con, root: Path, study: str) -> tuple[str, str | None]:
    """(próximo passo, detalhe), deduzido do banco e dos arquivos do estudo."""
    cur = protocol.latest(con, study)
    draft = root / "outputs" / study / "protocol.json"
    if not cur:
        return ("approve", None) if draft.exists() else ("new", None)
    p = cur[1]
    if _draft_changed(root, study, p):
        return "approve", "changed"
    if len(search.runs(con, study, p)) < len(p.queries):
        return "search", None
    if "snowballing" in p.methods:
        registered = {r[0] for r in con.execute("SELECT note FROM snow_runs WHERE study=? AND direction='start' AND complete=1", (study,))}
        if set(p.known_papers) - registered:
            return "start_set", None
    crit = p.criteria_hash()
    for phase in screen.PHASES:
        if phase == "fulltext":
            title = screen.decisions(con, study, "title", crit)
            ids = {r["id"] for r in screen.eligible(con, study, "title", p)}
            wanted = {c for c, v in title.items() if c in ids and v.get("final", {}).get("decision") == "include"}
            if wanted - {r[0] for r in con.execute("SELECT candidate_id FROM pdfs")}:
                return "fetch", None
        rows = screen.eligible(con, study, phase, p)
        d = screen.decisions(con, study, phase, crit)
        if any("final" not in d.get(r["id"], {}) for r in rows):
            return "screen", phase
        if rows and screening_pending(con, study, phase, p):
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
        version = scheme.version()
        if not answers.report_current(con, study, "mapping", ids, f"{cur[0]}:{version}"):
            if any(i not in answers.load(con, study, "classification", version) for i in ids):
                return "classify", None
            r = answers.result(con, study, "classification", version, p)
            if not r or (not r["passed"] and not waived(con, study, "classification", version)):
                return "sample", "classification"
            return "map", None
    if "slr" in p.methods:
        versions = slr.versions(p)
        if not answers.report_current(con, study, "slr", ids, str(cur[0])):
            for kind, step in (("quality", "quality"), ("extraction", "extract")):
                if any(i not in answers.load(con, study, kind, versions[kind]) for i in ids) or not ids:
                    return step, None
                r = answers.result(con, study, kind, versions[kind], p)
                if not r or (not r["passed"] and not waived(con, study, kind, versions[kind])):
                    return "sample", kind
            return "slr", None
    return "done", None


def _facets_changed(root: Path, study: str, approved) -> bool:
    path = root / "outputs" / study / "facets.json"
    if not path.exists():
        return False
    try:
        return mapping.Scheme.model_validate_json(path.read_text()) != approved
    except ValidationError:
        return True


def command_for(code: str, arg: str | None) -> str:
    """O mesmo passo como subcomando de `study` (para quem quer executar etapa por etapa)."""
    if code == "sample":
        return f"study sample {arg}, preencha o CSV e rode study check {arg}"
    if code == "screen":
        return ("study abstracts (se ainda não rodou), depois " if arg == "title" else "") + f"study screen {arg}"
    return {"new": 'study new --methods ... "pergunta"', "approve": "study approve (revise antes o protocol.json)",
            "start_set": "study snowball (registra o conjunto inicial)", "facets_approve": "study facets approve",
            "done": "concluído (study flow mostra os números)"}.get(code, f"study {code}")


# ---------------------------------------------------------------- conversa

class Guide:
    def __init__(self, con, root: Path, cfg: dict, ask=input, say=print, talk: str = ""):
        self.con, self.root, self.cfg, self.ask_, self.say, self.talk = con, root, cfg, ask, say, talk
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
        if self.ask(f"\n{what}\n  Enter para continuar, p para pausar > ").lower().startswith("p"):
            raise Pause

    def edit(self, path: Path) -> None:
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
        if editor and sys.stdin.isatty():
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
                self.choose("Criar um estudo com método (mapeamento, SLR, snowballing)?", {"s": "sim", "p": "agora não"})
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
        question = self.ask("Qual é a sua pergunta de pesquisa?" + (" (Enter = usar a conversa)" if self.talk else "") + "\n> ")
        if not question and not self.talk:
            raise Pause
        while True:
            got = self.ask("Métodos? 1 mapeamento, 2 SLR, 3 snowballing (ex.: 1 3)\n> ").replace(",", " ").split()
            names = {"1": "mapping", "2": "slr", "3": "snowballing"}
            if got and all(x in names for x in got):
                methods = list(dict.fromkeys(names[x] for x in got))
                break
        known = []
        if "snowballing" in methods:
            self.say("Artigos que você já conhece e quer no conjunto inicial (título ou DOI, um por linha; linha vazia termina):")
            while line := self.ask("> "):
                known.append(line)
        request = "\n".join(x for x in (question, self.talk, *(f"Known paper given by the user: {k}" for k in known)) if x)
        self.say("O Advisor está montando o protocolo...")
        protocol.propose(self.root, study, methods, request, self.models["C"])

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
        self.say(f"Amostra que você confere: {p.sample_fraction:.0%}, no mínimo {p.sample_min} por rodada; erro máximo {p.max_error:.0%}")

    def approve(self, study: str) -> None:
        path = protocol.folder(self.root, study) / "protocol.json"
        while True:
            try:
                p = protocol.Protocol.model_validate_json(path.read_text())
            except ValidationError as e:
                self.say(f"O protocol.json está inválido: {str(e)[:400]}")
                self.choose("O que fazer?", {"e": "editar", "p": "pausar"})
                self.edit(path)
                continue
            self.show_protocol(p)
            records = 0
            if p.queries:
                self.say("Consultas (resultados em cada base):")
                for q in (q for q in p.queries if q.source in protocol.available()):
                    try:
                        total = search.count(q)
                        records += total
                        note = f"{total}{' ACIMA DO LIMITE' if total > p.max_per_query else ''}"
                    except Exception as e:  # noqa: BLE001  (a contagem é só informativa)
                        obs.error("study.guide.count", e, source=q.source, query=q.query)
                        note = f"erro ({type(e).__name__})"
                    self.say(f"  [{note}] {q.source}: {q.query}")
            self.say("\n" + "\n".join(workload.estimate(p, records)))
            options = {"a": "aprovar", "e": "editar", "r": "pedir mudanças ao Advisor",
                       "t": "sair do modo piloto" if p.pilot else "modo piloto (poucos artigos, para ensaiar)", "p": "pausar"}
            if p.problems():
                self.say("Falta resolver antes de aprovar:\n  - " + "\n  - ".join(p.problems()))
                del options["a"]
            if protocol.missing_key(p):
                self.say(f"Atenção: {protocol.NO_SCOPUS}.")
                options.pop("a", None)
                options = {"s": "retirar as consultas do Scopus", **options}
            got = self.choose("Protocolo:", options)
            if got == "t":
                default = protocol.Protocol(methods=p.methods, question="x").sample_min
                change = {"pilot": 0, "sample_min": default} if p.pilot else {"pilot": PILOT_SIZE, "sample_min": min(p.sample_min, PILOT_SAMPLE)}
                path.write_text(p.model_copy(update=change).model_dump_json(indent=2))
            elif got == "s":
                kept = [q for q in p.queries if q.source != "scopus"]
                path.write_text(p.model_copy(update={"queries": kept}).model_dump_json(indent=2))
            elif got == "e":
                self.edit(path)
            elif got == "r":
                change = self.ask("O que mudar?\n> ")
                if change:
                    self.say("O Advisor está revisando o protocolo...")
                    protocol.propose(self.root, study, p.methods, f"Current protocol:\n{p.model_dump_json()}\n\nRequested change: "
                                     f"{change}\n" + "\n".join(p.known_papers), self.models["C"])
            else:
                old = protocol.latest(self.con, study)
                reason = ""
                if old and old[1] != p:
                    reason = self.ask("Por que o protocolo mudou? (fica no histórico)\n> ")
                    if not reason:
                        continue
                version, _ = protocol.approve(self.con, self.root, study, reason)
                self.say(f"Protocolo v{version} aprovado.")
                return

    def facets_approve(self, study: str) -> None:
        path = mapping.draft_path(self.root, study)
        while True:
            try:
                s = mapping.Scheme.model_validate_json(path.read_text())
                problems = s.problems()
            except ValidationError as e:
                s, problems = None, [str(e)[:400]]
            if s:
                self.say("\nFacetas do mapeamento:")
                for f in s.facets:
                    self.say(textwrap.fill(f"{f.name}: {', '.join(f.categories)}", 110, initial_indent="  ", subsequent_indent="      "))
            options = {"a": "aprovar", "e": "editar", "r": "propor de novo", "p": "pausar"}
            if problems:
                self.say("Falta resolver:\n  - " + "\n  - ".join(problems))
                del options["a"]
            got = self.choose("Facetas:", options)
            if got == "e":
                self.edit(path)
            elif got == "r":
                mapping.propose(self.con, self.root, study, protocol.require(self.con, study), self.models, self.say)
            else:
                had = self.con.execute("SELECT 1 FROM schemes WHERE study=?", (study,)).fetchone()
                reason = self.ask("Por que as facetas mudaram?\n> ") if had else ""
                if had and not reason:
                    continue
                self.say(f"Facetas v{mapping.approve(self.con, self.root, study, reason)[0]} aprovadas.")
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
            self.edit(protocol.folder(self.root, study) / "protocol.json")
        else:
            self.waive(study, phase, crit, batch)

    def show_protocol_criteria(self, p) -> None:
        for prefix, items in (("I", p.inclusion), ("E", p.exclusion)):
            for i, t in enumerate(items, 1):
                self.say(textwrap.fill(f"{prefix}{i}. {t}", 110, initial_indent="  ", subsequent_indent="      "))

    def sample_answers(self, study: str, p, kind: str) -> None:
        version = mapping.scheme(self.con, study).version() if kind == "classification" else slr.versions(p)[kind]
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
            self.edit(mapping.draft_path(self.root, study))
        else:
            self.edit(protocol.folder(self.root, study) / "protocol.json")

    def waive(self, study: str, *parts) -> None:
        self.con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?, '1')", (_waive_key(study, *parts),))
        self.con.commit()
        obs.event("study_sample_waived", study=study, parts=list(map(str, parts)))

    # ---- passos ----
    def step(self, study: str, code: str, arg: str | None) -> None:
        con, root, say, models = self.con, self.root, self.say, self.models
        if code == "new":
            return self.new(study)
        if code == "approve":
            return self.approve(study)
        p = protocol.require(con, study)
        force = forced(con, study)
        if code == "search":
            say("\nBuscando nas bases...")
            say(f"  {search.run_queries(con, root / 'cache', study, p, say)}")
            for k, ok in search.known_found(con, study, p):
                say(f"  artigo conhecido {'achado' if ok else 'NÃO ACHADO'}: {k}")
            if len(search.runs(con, study, p)) < len(p.queries):
                if self.choose("A busca ficou incompleta.", {"e": "editar o protocolo", "p": "pausar e tentar depois"}) == "e":
                    self.edit(protocol.folder(root, study) / "protocol.json")
        elif code == "start_set":
            if snowball.start_set(con, study, p, say):
                self.choose("Há artigos do conjunto inicial que não achei.", {"e": "editar known_papers", "p": "pausar"})
                self.edit(protocol.folder(root, study) / "protocol.json")
        elif code == "screen":
            if arg == "title":
                rows = search.records(con, study, p)
                if any(not (r["abstract"] or "").strip() and r["doi"] for r in rows):
                    say("\nCompletando resumos...")
                    search.fill_abstracts(con, rows, say)
            d = screen.decisions(con, study, arg, p.criteria_hash())
            n = sum("final" not in d.get(r["id"], {}) for r in screen.eligible(con, study, arg, p))
            self.go(f"Vou triar {n} artigos por {'título e resumo' if arg == 'title' else 'texto completo'} (dois modelos + desempate).")
            say(f"  {screen.screen(con, study, p, arg, models, say, force=force)}")
        elif code == "fetch":
            from .commands import fetch_included
            self.go("Vou baixar os PDFs dos artigos incluídos por título e resumo.")
            res = fetch_included(con, root, self.cfg, study, p, say)
            say(f"  {res}")
            if res["faltam"]:
                self.choose(f"{res['faltam']} PDFs não vieram. Dá para baixá-los à mão e pôr em {root / 'inbox'} (nome <id>.pdf).",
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
            if res.get("falhas"):
                self.choose("Algumas fontes falharam.", {"c": "registrar a lacuna e seguir", "p": "pausar e tentar depois"})
                say(f"  {snowball.iterate(con, study, p, say=say, accept_failures=True)}")
        elif code == "facets":
            self.go("Vou ler os resumos dos incluídos e propor as facetas do mapeamento.")
            mapping.propose(con, root, study, p, models, say)
        elif code == "facets_approve":
            self.facets_approve(study)
        elif code == "classify":
            self.go(f"Vou classificar {len(screen.included(con, study, p)[0])} artigos.")
            say(f"  {mapping.classify(con, study, p, models, say)}")
        elif code == "map":
            say(f"\nMapeamento salvo em {mapping.report(con, root, study, p, models, say)}")
        elif code in ("quality", "extract"):
            what = "avaliar a qualidade" if code == "quality" else "extrair os dados"
            self.go(f"Vou {what} de {len(screen.included(con, study, p)[0])} estudos.")
            say(f"  {getattr(slr, code)(con, study, p, models, say, force=force)}")
        elif code == "slr":
            self.go("Vou escrever a síntese da SLR. É a etapa mais demorada.")
            res = slr.report(con, root, study, p, self.cfg, say, force)
            say(f"\nSLR salva em {res['path']}: {res['words']} palavras, {res['references']} referências")
            if res["open_issues"] or res["skipped"] or res["editor_warning"]:
                say(f"  AVISO: {res['open_issues']} parágrafos com ressalvas (review_checks.md); {res['skipped']} estudos sem ficha; "
                    f"{res['editor_warning']}")

    def run(self, name: str | None = None) -> None:
        try:
            study = self.pick(name)
            while True:
                if any((self.root / "inbox").glob("*.pdf")):
                    from ..inbox import import_inbox
                    self.say(f"inbox: {import_inbox(self.con, self.root, self.say)}")
                code, arg = state(self.con, self.root, study)
                if code == "done":
                    p = protocol.require(self.con, study)
                    flow.write_flow(self.con, self.root, study, p)
                    self.say(f"\nEstudo '{study}' concluído. Relatórios em {self.root / 'outputs' / study}")
                    return
                self.say(f"\n[{study}] {LABELS[code]}{' — ' + PHASE_LABELS[arg] if arg in PHASE_LABELS else ''}")
                self.step(study, code, arg)
                # etapa automática que não avançou (erros do modelo ou da rede): parar em vez de repetir sem fim
                if code not in ("new", "approve", "facets_approve", "sample", "search", "start_set") \
                        and state(self.con, self.root, study) == (code, arg):
                    self.say("A etapa não terminou (veja os erros acima). /auto tenta de novo; diagnóstico: /debug.")
                    return
        except Pause:
            self.say(RESUME)
        except SystemExit as e:
            self.say(f"Parou: {e}\n{RESUME}")


LABELS = {"new": "novo protocolo", "approve": "aprovação do protocolo", "search": "busca", "start_set": "conjunto inicial",
          "screen": "triagem", "fetch": "download dos PDFs", "sample": "sua conferência", "snowball": "snowballing",
          "facets": "facetas", "facets_approve": "aprovação das facetas", "classify": "classificação", "map": "mapeamento",
          "quality": "qualidade", "extract": "extração", "slr": "síntese da SLR"}
PHASE_LABELS = {"title": "título e resumo", "fulltext": "texto completo", "classification": "classificação",
                "quality": "qualidade", "extraction": "extração", "changed": "o arquivo mudou"}


def run(con, root: Path, cfg: dict, study: str | None = None, ask=input, say=print, talk: str = "") -> None:
    Guide(con, root, cfg, ask, say, talk).run(study)
