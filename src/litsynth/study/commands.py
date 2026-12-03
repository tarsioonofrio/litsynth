"""`litsynth study ...` e `/study ...` no chat: mesmas ações."""
import argparse
from pathlib import Path

from .. import backends, obs, record, report_html
from . import (answers, citations, edit, estimate, flow, landscape, mapping, overview, package, preprints, protocol, replay, screen, search, slr,
               snowball, stability)

ACTIONS = ("new", "show", "approve", "count", "search", "abstracts", "screen", "select", "set", "quota", "sample", "check", "fetch", "snowball", "facets",
           "classify", "mapcheck", "map", "quality", "extract", "review", "flow", "explore", "resolve", "revert", "html", "graph", "package", "replay", "stability", "next")
KINDS = ("classification", "quality", "extraction")
PHASES = screen.PHASES + KINDS

HELP = """Uso normal: litsynth auto (ou /auto no chat). Etapa por etapa:
study new --methods review,mapeamento,snowballing "pergunta"   Advisor propõe outputs/<estudo>/protocol.json
study approve [--reason "..."]     congela o protocolo (mudanças exigem motivo)
study show                         protocolo aprovado e histórico
study set [CAMPO [VALOR]]          mostra ou muda qualquer campo do protocol.json e do facets.json, gravando a versão nova:
                                   set anos 2024-2026 | set metodos review,mapping | set volume 100 | set inclusao.2 TEXTO |
                                   set exclusao.+ TEXTO | set exclusao.3 - | set facetas.1.categories.+ NOME (itens a partir de 1)
study quota [N ...]                estima a cota do Claude que falta, para N estudos (padrão: 30, 100, 200 e todos)
study count                        total de resultados de cada consulta (piloto, nada é baixado para o banco)
study search                       baixa todos os resultados das consultas aprovadas
study abstracts                    completa resumos que faltam (Scopus, Semantic Scholar, OpenAlex)
study screen title|fulltext        dois modelos + desempate (--force ignora a amostra pendente)
study select                       ficar só com os artigos mais importantes (o próximo /auto abre a escolha)
study sample FASE                  sorteia a amostra para você conferir (CSV)
study check FASE [csv]             confere a amostra preenchida
                                   FASE: title, fulltext, classification, quality, extraction
study revert                        desfaz as edições não aprovadas do protocolo (volta à última versão aprovada)
study fetch [--force]              baixa os PDFs dos incluídos por título/resumo (--force repete os que já falharam)
study flow                         números do fluxo de seleção
study resolve [--force] [--merge]  troca venue, ano e DOI dos preprints do arXiv pelos da versão publicada (OpenAlex; sem modelos)
study explore                      panorama de tudo o que as bases e o snowballing devolveram (sem modelos de linguagem)
study html                         refaz o HTML dos relatórios a partir dos .md (sem modelos; /open faz isso sozinho)
study graph                        grafo de citações dos incluídos: citations.html, .graphml e .csv
study package [--pdfs]             zip arquivável: banco, respostas das bases, chamadas aos modelos, saídas, manifesto e SHA-256
study replay [pacote.zip]          refaz o estudo só com o que está gravado (sem bases nem modelos) e compara: replay.html
study stability FASE [--runs 2] [--sample 20]
                                   repete uma amostra com os modelos (tem custo) e mede quanto muda: stability.html
                                   FASE: title, fulltext, classification, quality, extraction
study next                         diz qual é o próximo passo
Snowballing:
study snowball [--from-title]      uma iteração (referências e citações dos incluídos); depois triar e repetir
                                   (--force: segue mesmo com falha de uma fonte, registrando a lacuna)
Mapeamento:
study facets                       keywording e proposta de facetas (outputs/<estudo>/facets.json)
study facets approve [--reason]    congela as facetas
study classify                     classifica cada artigo do mapeamento, com citação
study mapcheck [N]                 compara a classificação por resumo com a por texto completo (N artigos; padrão: todos os
                                   já classificados pelo texto); gasta cota do Candidate
                                   alcance e leitura: study set alcance todos|selecionados; study set leitura resumo|texto
study map                          mapping.html (e .md), gráficos SVG, mapping.csv
                                   (mesmos dados = mesmas respostas; --force pede respostas novas)
Revisão sistemática (exige a triagem por texto completo):
study quality                      avaliação de qualidade (dois modelos; divergências ficam no relatório)
study extract                      formulário de extração, conferido pelo Reviewer
study review                       revisão: síntese longa em review.html (e .md)
Opção comum: --study NOME (padrão: main)."""


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # no chat, um argumento errado não pode encerrar o programa
        raise SystemExit(f"litsynth study: {message}\n{HELP}")


def parser() -> argparse.ArgumentParser:
    ap = _Parser(prog="litsynth study", description=HELP, formatter_class=argparse.RawDescriptionHelpFormatter, add_help=False)
    ap.add_argument("action", nargs="?", choices=ACTIONS, type=lambda x: "review" if x == "slr" else x)  # nome antigo
    ap.add_argument("args", nargs="*")
    ap.add_argument("--study", default="main")
    ap.add_argument("--methods")
    ap.add_argument("--reason", default="")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--merge", action="store_true")
    ap.add_argument("--from-title", action="store_true")
    ap.add_argument("--pdfs", action="store_true")
    ap.add_argument("--workers", type=int, default=screen.WORKERS)
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--sample", type=int, default=20)
    return ap


def _phase(a, allowed=screen.PHASES) -> str:
    if not a.args or a.args[0] not in allowed:
        raise SystemExit(f"litsynth: informe a fase: {', '.join(allowed)}")
    return a.args[0]


def next_step(con, root: Path, study: str) -> str:
    """O próximo subcomando, olhando o que já está no banco."""
    from .guide import command_for, state
    return command_for(*state(con, root, study))


SKIP_AFTER = 5  # falhas seguidas, sem nenhum PDF, de uma mesma editora (prefixo do DOI) até deixá-la de lado nesta rodada


def fetch_included(con, root: Path, cfg: dict, study: str, p, say=print, retry: bool = False) -> dict:
    """Baixa os PDFs que faltam. O que já falhou não é tentado de novo (cada falha custa minutos): só com `retry`."""
    from ..inbox import import_inbox
    from ..tools.fetch import fetch
    from ..tools.fetch.browser import BrowserAgent
    say(f"  inbox: {import_inbox(con, root, say)}")
    d = screen.decisions(con, study, "title", p.criteria_hash())
    from .select import deferred
    skip = deferred(con, study, p)
    wanted = [r for r in screen.eligible(con, study, "title", p)
              if d.get(r["id"], {}).get("final", {}).get("decision") == "include" and r["id"] not in skip]
    have = {r[0] for r in con.execute("SELECT candidate_id FROM pdfs WHERE status='ok'")}
    before = len([r for r in wanted if r["id"] in have])
    tried = {r[0] for r in con.execute("SELECT candidate_id FROM pdfs")}
    todo = [r for r in wanted if r["id"] not in have and (retry or r["id"] not in tried)]
    agent = BrowserAgent(cfg["browser"]["max_steps"], cfg["browser"]["min_interval_s"]) if todo else None
    got, streak, closed = 0, {}, set()
    for r in todo:
        house = (r["doi"] or "").split("/")[0]  # editora, pelo prefixo do DOI
        if house in closed:
            res = {"status": "pending", "source": "none", "error": f"pulado: {SKIP_AFTER} falhas seguidas da editora {house} nesta rodada"}
        else:
            res = fetch({"arxiv_id": r["arxiv_id"], "doi": r["doi"], "title": r["title"]}, root / "pdfs", agent)
            if house:
                streak[house] = 0 if res["status"] == "ok" else streak.get(house, 0) + 1
                if streak[house] >= SKIP_AFTER and house not in closed:
                    closed.add(house)
                    say(f"  editora {house}: {SKIP_AFTER} falhas seguidas; deixo as outras dela para depois (study fetch --force)")
        con.execute("INSERT OR REPLACE INTO pdfs(candidate_id,path,source,sha256,status,error) VALUES(?,?,?,?,?,?)",
                    (r["id"], res.get("path"), res.get("source"), res.get("sha256"), res["status"], res.get("error")))
        con.commit()
        got += res["status"] == "ok"
        say(f"  #{r['id']} {res['status']} {res.get('source', '')}")
    have = {r[0] for r in con.execute("SELECT candidate_id FROM pdfs WHERE status='ok'")}
    missing = [r for r in wanted if r["id"] not in have]
    out = {"incluidos_no_titulo": len(wanted), "ja_tinham_pdf": before, "baixados_agora": got, "faltam": len(missing)}
    if missing:
        out["lista"] = str(missing_list(con, root, study, missing))
    return out


def missing_list(con, root: Path, study: str, missing: list) -> Path:
    """CSV dos que não vieram, para baixar à mão: salve o PDF em inbox/ com o nome <id>.pdf e chame /auto."""
    import csv
    path = protocol.folder(root, study) / "pdfs_faltando.csv"
    errors = {r[0]: r[1] for r in con.execute("SELECT candidate_id,error FROM pdfs")}
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "arquivo em inbox/", "title", "doi", "link", "erro"])
        for r in missing:
            doi = r["doi"] or ""
            w.writerow([r["id"], f"{r['id']}.pdf", r["title"], doi, f"https://doi.org/{doi}" if doi else "", (errors.get(r["id"]) or "")[:200]])
    return path


def run(con, root: Path, cfg: dict, argv: list[str], request: str = "", say=print) -> None:
    try:
        _run(con, root, cfg, argv, request, say)
    except backends.QuotaExhausted as e:
        obs.error("study.quota", e, argv=argv)
        raise SystemExit(f"litsynth: {e}") from e


def _run(con, root: Path, cfg: dict, argv: list[str], request: str, say) -> None:
    a = parser().parse_args(argv)
    if not a.action:
        say(HELP)
        return
    if a.action == "new":
        if not a.methods:
            raise SystemExit("litsynth: escolha os métodos: --methods review,mapeamento,snowballing")
        methods = protocol.parse_methods(a.methods)
        asked = "\n".join(x for x in (" ".join(a.args), request) if x.strip())
        if not asked:
            raise SystemExit('litsynth: descreva a pergunta: study new --methods ... "pergunta"')
        say("O Advisor está montando o protocolo...")
        path = protocol.propose(root, a.study, methods, asked, cfg["models"]["advisor"])
        p = protocol.Protocol.model_validate_json(path.read_text())
        say(path.read_text())
        say(f"\nRascunho em {path}. Edite o arquivo se quiser e rode study approve.")
        if p.problems():
            say("Pendências antes de aprovar:\n  - " + "\n  - ".join(p.problems()))
        return
    if a.action == "approve":
        draft = protocol.folder(root, a.study) / "protocol.json"
        if draft.exists() and '"scopus"' in draft.read_text() and "scopus" not in protocol.available():
            raise SystemExit(f"litsynth: {protocol.NO_SCOPUS}.")
        version, changed = protocol.approve(con, root, a.study, a.reason)
        say(f"Protocolo v{version} aprovado" + (f" (mudou: {', '.join(changed)})" if changed else "") + ".")
        return
    if a.action == "set":
        if len(a.args) < 2:
            say(edit.show(con, root, a.study, a.args[0] if a.args else None))
            return
        say(edit.apply(con, root, a.study, a.args[0], " ".join(a.args[1:]), a.reason))
        say(f"Próximo: {next_step(con, root, a.study)}")
        return
    if a.action == "select":
        from .guide import ask_selection
        protocol.require(con, a.study)
        ask_selection(con, a.study)
        say("Chame /auto (ou litsynth auto) para escolher os artigos mais importantes.")
        return
    if a.action == "show":
        say(protocol.render(con, a.study))
        return
    cache = root / "cache"
    if a.action == "count":  # piloto: vale também antes de aprovar, lendo o rascunho
        draft = protocol.folder(root, a.study) / "protocol.json"
        p = protocol.Protocol.model_validate_json(draft.read_text()) if draft.exists() else protocol.require(con, a.study)
        for q in p.queries:
            try:
                total = search.count(q)
                say(f"  {total:>7}{'  ACIMA DO LIMITE' if total > p.max_per_query else ''}  {q.source}: {q.query}")
            except Exception as e:  # noqa: BLE001
                obs.error("study.count", e, source=q.source, query=q.query)
                say(f"     ERRO  {q.source}: {type(e).__name__}: {str(e)[:200]}")
        return
    if a.action == "html":
        out = protocol.folder(root, a.study)
        if cur := protocol.latest(con, a.study):
            overview.build(con, root, a.study, cur[1])  # o relatório único junta o que já foi escrito
        made = report_html.rebuild(out)
        if not made:
            raise SystemExit(f"litsynth: não há relatórios em {out}.")
        start = out / "report.html" if out / "report.html" in made else made[0]
        say(f"HTML refeito ({len(made)} relatórios em {out}).\nComece por: {start}\nNo chat: /open")
        if (out / "review.md").exists() and (out / "slr.md").exists():
            say(f"A revisão atual é {out / 'review.html'}. Os arquivos slr.* são da versão anterior (nome antigo) e não foram "
                "refeitos; pode apagá-los.")
        return
    if a.action == "next":
        say(f"Próximo: {next_step(con, root, a.study)}")
        return
    if a.action == "package":
        say(f"Pacote salvo em {package.build(con, root, a.study, a.pdfs, say)}")
        return
    if a.action == "replay":
        given = Path(a.args[0]).expanduser() if a.args else None
        say(f"Comparação salva em {replay.run(con, root, a.study, given, say)}")
        return
    p = protocol.require(con, a.study)
    m = cfg.get("models", {})
    if a.action != "quota":  # só estimar não usa modelo
        protocol.record_models(con, m)
    models = {"A": m.get("candidate"), "B": m.get("reviewer"), "C": m.get("advisor")}
    if a.action == "quota":
        if not all(x.isdigit() for x in a.args):
            raise SystemExit("litsynth: use study quota [N ...] (números de estudos, ex.: study quota 50 100)")
        say("\n".join(estimate.report(con, root, a.study, p, models, [int(x) for x in a.args])))
        return
    if a.action == "stability":
        path = stability.run(con, root, a.study, p, models, _phase(a, stability.PHASES), a.runs, a.sample, say, a.workers)
        say(f"Estabilidade salva em {path}")
        return
    stage = {"search": "base", "snowball": "snowball", "facets": "mapping", "quality": "review"}.get(a.action)
    if stage and not (a.action == "facets" and a.args):  # o comando já é a decisão de rodar: aqui a estimativa só informa
        try:
            count = sum(search.count(q) for q in p.queries) if stage == "base" and not screen.eligible(con, a.study, "title", p) \
                else None
            say("\n".join(estimate.stage(con, root, a.study, p, models, stage, count)))
        except (Exception, SystemExit) as e:  # noqa: BLE001
            obs.error("study.estimate.stage", e, study=a.study, stage=stage)
            say(f"Não consegui estimar o consumo ({type(e).__name__}).")
    if a.action == "search":
        say(f"  {search.run_queries(con, cache, a.study, p, say)}")
        if p.known_papers:
            snowball.start_set(con, a.study, p, say)  # os artigos citados entram na triagem em qualquer método
        for k, ok in search.known_found(con, a.study, p):
            say(f"  artigo conhecido {'achado' if ok else 'NÃO ACHADO'}: {k}")
    elif a.action == "abstracts":
        say(f"  {search.fill_abstracts(con, search.records(con, a.study, p), say)}")
    elif a.action == "screen":
        say(f"  {screen.screen(con, a.study, p, _phase(a), models, say, a.workers, a.force)}")
    elif a.action == "sample":
        phase = _phase(a, PHASES)
        if phase in screen.PHASES:
            path = screen.draw_sample(con, root, a.study, phase, p)
            say(f"Preencha a 2ª coluna de {path} com include ou exclude e rode: study check {phase}")
        else:
            version = mapping.answer_version(con, a.study, p) if phase == "classification" else slr.versions(p)[phase]
            labels = ({f"Q{i}": t for i, t in enumerate(p.quality, 1)} if phase == "quality"
                      else {f"F{i}": t for i, t in enumerate(p.extraction, 1)} if phase == "extraction" else {})
            path = answers.draw(con, root, a.study, phase, version, p, labels)
            say(f"Preencha a 3ª coluna de {path} com sim ou nao e rode: study check {phase}")
    elif a.action == "check":
        phase = _phase(a, PHASES)
        given = Path(a.args[1]).expanduser() if len(a.args) > 1 else None
        if phase in screen.PHASES:
            batch = screen.next_batch(con, a.study, phase, p)
            r = screen.check_sample(con, a.study, phase, p, given or screen.sample_file(root, a.study, phase, batch), batch)
            fix = "ajuste os critérios no protocol.json, aprove com --reason e refaça a triagem"
        else:
            version = mapping.answer_version(con, a.study, p) if phase == "classification" else slr.versions(p)[phase]
            r = answers.check(con, root, a.study, phase, version, p, given)
            fix = "ajuste " + ("as facetas (study facets approve --reason) e reclassifique" if phase == "classification"
                               else "o protocolo (--reason) e refaça a etapa")
        say(f"  {r['errors']} erros em {r['n']} ({r['error']:.1%}; limite {p.max_error:.0%}): "
            + ("APROVADA" if r["passed"] else f"REPROVADA: {fix}"))
        for key, label in (("false_exclusions", "excluídos por engano"), ("false_inclusions", "incluídos por engano"),
                           ("wrong", "respostas erradas (id, item)")):
            if r.get(key):
                say(f"  {label}: {r[key]}")
    elif a.action == "snowball":
        say(f"  {snowball.iterate(con, a.study, p, a.from_title, say, a.force)}")
        say("  novos artigos: study abstracts, depois study screen title")
    elif a.action == "facets":
        if a.args[:1] == ["approve"]:
            n, version = mapping.approve(con, root, a.study, a.reason)
            say(f"Facetas v{n} aprovadas ({version}).")
        else:
            path = mapping.propose(con, root, a.study, p, models, say)
            say(path.read_text())
            say(f"Revise {path} e rode: study facets approve")
    elif a.action == "classify":
        say(f"  {mapping.classify(con, a.study, p, models, say, a.workers)}")
    elif a.action == "mapcheck":
        if a.args and not a.args[0].isdigit():
            raise SystemExit("litsynth: use study mapcheck [N] (número de artigos)")
        path = mapping.compare(con, root, a.study, p, models, say, a.workers, int(a.args[0]) if a.args else 0)
        say(f"Comparação salva em {path.with_suffix('.html')} (no chat: /open comparacao)")
    elif a.action == "map":
        say(f"Mapeamento salvo em {mapping.report(con, root, a.study, p, models, say, a.force).with_suffix('.html')}")
    elif a.action == "quality":
        say(f"  {slr.quality(con, a.study, p, models, say, a.workers, a.force)}")
    elif a.action == "extract":
        say(f"  {slr.extract(con, a.study, p, models, say, a.workers, a.force)}")
    elif a.action == "review":
        res = slr.report(con, root, a.study, p, cfg, say, a.force)
        say(f"Revisão salva em {res['html']}: {res['words']} palavras, {res['references']} referências")
        if res["open_issues"] or res["skipped"] or res["editor_warning"]:
            say(f"  AVISO: {res['open_issues']} parágrafos com ressalvas (review_checks.html); {res['skipped']} estudos sem ficha; "
                f"{res['editor_warning']}")
    elif a.action == "graph":
        record.snapshot(protocol.folder(root, a.study))
        citations.build(con, root, a.study, p, say)
        record.snapshot(protocol.folder(root, a.study))
        say(f"Grafo salvo em {protocol.folder(root, a.study) / 'citations.html'}")
    elif a.action == "fetch":
        say(f"  {fetch_included(con, root, cfg, a.study, p, say, retry=a.force)}")
    elif a.action == "revert":
        say(f"  protocol.json voltou à versão aprovada v{protocol.revert(con, root, a.study)} (o rascunho ficou em protocol.json.bak).")
    elif a.action == "resolve":
        say("  " + preprints.describe(preprints.resolve(con, say, force=a.force)))
        if a.merge:
            preprints.merge(con, say)
        say("\n".join(preprints.effect(con, p)))
    elif a.action == "explore":
        made = [landscape.build(con, root, a.study, p, scope, say) for scope in landscape.SCOPES]
        if not any(made):
            raise SystemExit("litsynth: ainda não há registros neste estudo (rode study search).")
        overview.build(con, root, a.study, p)
        report_html.rebuild(protocol.folder(root, a.study))
        say("Panorama salvo em:\n" + "\n".join(f"  {x.with_suffix('.html')}" for x in made if x) + "\nNo chat: /open panorama")
    elif a.action == "flow":
        path = flow.write_flow(con, root, a.study, p)
        report = overview.build(con, root, a.study, p)
        say(path.read_text())
        say(f"Salvo em {path.with_suffix('.html')}")
        say(f"Relatório do estudo, com uma seção por etapa: {report.with_suffix('.html')}")
