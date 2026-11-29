"""Estudo inteiro com bases e modelos falsos na fronteira da rede: registro, evidência, PRISMA, repetição e estabilidade."""
import json
import os
import re
import zipfile

import httpx
import pymupdf
import pytest

from lit_review import embed, llm, obs, record
from lit_review.db import connect
from lit_review.report_html import render
from lit_review.study import (commands, evidence, flow, mapping, package, prisma, protocol, replay, screen, search, slr, snowball,
                              stability)
from lit_review.tools.search import common

from test_methods import SENT, make

MODELS = {"A": "A", "B": "B", "C": "C"}
CFG = {"candidate": "A", "reviewer": "B", "advisor": "C"}
quiet = lambda *a: None  # noqa: E731


def work(n, title):
    return {"id": f"https://openalex.org/W{n}", "title": title, "publication_year": 2023, "doi": f"https://doi.org/10.1/{n}",
            "abstract_inverted_index": {w: [i] for i, w in enumerate(f"Abstract number {n} about softmax units in hardware".split())}}


def add_pdfs(con, folder, ids):
    for i in ids:
        pdf = folder / f"{i}.pdf"
        d = pymupdf.open()
        page = d.new_page()
        page.insert_text((40, 60), SENT)
        for k in range(3):  # texto suficiente para virar um trecho indexado
            page.insert_text((40, 90 + 20 * k), f"Further details of experiment {k} on paper {i} with the softmax unit.")
        d.save(pdf)
        con.execute("INSERT OR REPLACE INTO pdfs(candidate_id,path,status,source,sha256) VALUES(?,?,'ok','x',?)",
                    (i, str(pdf), record.sha256(pdf)))
    con.commit()


def database(method, url, **kw):
    """OpenAlex (busca) e Semantic Scholar (snowballing)."""
    params = kw.get("params") or {}
    if "openalex" in url:
        assert params.get("api_key") == "segredo-openalex"
        data = {"meta": {"count": 2, "next_cursor": None},
                "results": [work(1, "Separable softmax unit for hardware"), work(2, "Unrelated study of other things")]}
    elif url.endswith("/references"):
        data = {"data": [{"citedPaper": {"title": "An older softmax approximation paper", "year": 2020, "abstract": "old abstract",
                                         "externalIds": {"DOI": "10.1/old"}}}]}
    elif url.endswith("/citations"):
        data = {"data": []}
    else:
        data = {"paperId": "abc", "title": "found"}
    return httpx.Response(200, json=data, request=httpx.Request(method, url))


def answer(system, user, state):
    if system.startswith(screen.TITLE_SYS):
        ids = re.findall(r"\[id (\d+)\] (.+?) \(", user)
        return {"votes": [{"id": int(i), "decision": "exclude" if "Unrelated" in t else "include", "criterion": "E1", "reason": "r|*"}
                          for i, t in ids]}
    if system.startswith(screen.FULL_SYS):
        return {"decision": "include", "criterion": "I1", "reason": "r", "quote": SENT}
    if system.startswith(mapping.KEYWORD_SYS):
        return {"papers": [{"id": int(i), "keywords": ["softmax"]} for i in re.findall(r"\[id (\d+)\]", user)]}
    if system.startswith(mapping.SCHEME_SYS):
        return {"facets": [{"name": "Technique", "categories": ["lookup", "linear"]}]}
    if system.startswith(mapping.CLASSIFY_SYS):
        return {"choices": [{"facet": "Technique", "category": state.get("category", "linear"), "quote": SENT}]}
    if system.startswith(mapping.ANSWER_SYS):
        return {"answers": [{"rq": 1, "text": "Linear units appear."}]}
    if system.startswith(slr.QUALITY_SYS):
        return {"grades": [{"n": n, "answer": "yes", "quote": SENT} for n in (1, 2)]}
    if system.startswith(slr.EXTRACT_SYS):
        return {"items": [{"n": 1, "value": "12.5%", "quote": SENT}, {"n": 2, "value": None}]}
    if system.startswith(slr.JUDGE_SYS):
        return {"supported": "yes", "issue": ""}
    from lit_review.agents import survey
    if system.startswith(survey.FRAME_SYS):
        return {"title": "Softmax: A Systematic Review", "question": "q"}
    if system.startswith(survey.NOTE_SYS):
        return {"relevance": "core", "technique": "unit", "findings": [{"claim": "c", "quote": SENT}]}
    if system.startswith(survey.OUTLINE_SYS):
        return {"sections": [{"heading": "Units", "focus": "f", "papers": re.findall(r"^(P\d+) ", user, re.M)}]}
    if system.startswith(survey.GUIDE_SYS):
        return {"general": ["Compare units."]}
    if system.startswith(survey.ORIENT_SYS):
        return {"changes": []}
    if system.startswith(survey.CHECK_SYS):
        return {"problems": []}
    raise AssertionError(system[:80])


@pytest.fixture
def world(tmp_path, monkeypatch):
    obs.init(tmp_path, "teste")
    monkeypatch.setenv("OPENALEX_API_KEY", "segredo-openalex")
    monkeypatch.setenv("EMBED_MODEL", "falso")
    state: dict = {"calls": 0}

    def model(name, messages, **kw):
        from lit_review.agents import survey
        state["calls"] += 1
        system, user = messages[0]["content"], messages[1]["content"]
        return json.dumps(answer(system, user, state))

    def stream(name, messages, on_token, on_wait, meta, **kw):
        from lit_review.agents import survey
        state["calls"] += 1
        system = messages[0]["content"]
        if "comparative synthesis" in messages[1]["content"]:
            return "Overview.\n===\nSynthesis."
        return "Text."

    def vectors(url, json=None, **kw):
        data = [{"index": i, "embedding": [1.0, float(len(t) % 7), 2.0]} for i, t in enumerate(json["input"])]
        return httpx.Response(200, json={"data": data}, request=httpx.Request("POST", url))

    monkeypatch.setattr(llm, "_chat", model)
    monkeypatch.setattr(llm, "_stream", stream)
    monkeypatch.setattr(embed.httpx, "post", vectors)
    monkeypatch.setattr(common.httpx, "request", database)
    monkeypatch.setattr(snowball, "SOURCES", {"semanticscholar": snowball.s2_neighbours})
    snowball._found.clear()
    (tmp_path / "lit-review.toml").write_text('[models]\ncandidate = "A"\nreviewer = "B"\nadvisor = "C"\n[embedding]\nmodel = "openai:falso"\n')
    p = make(methods=["mapping", "slr", "snowballing"], queries=[{"source": "openalex", "query": '"softmax" AND "hardware"'}],
             known_papers=[], human_check=False)
    con = connect(tmp_path / "x.db")
    (protocol.folder(tmp_path, "main") / "protocol.json").write_text(p.model_dump_json())
    protocol.approve(con, tmp_path, "main")
    search.run_queries(con, tmp_path / "cache", "main", p, quiet)
    screen.screen(con, "main", p, "title", MODELS, quiet)
    add_pdfs(con, tmp_path, [r[0] for r in con.execute("SELECT candidate_id FROM decisions WHERE role='final' AND decision='include'")])
    screen.screen(con, "main", p, "fulltext", MODELS, quiet)
    snowball.iterate(con, "main", p, say=quiet)
    screen.screen(con, "main", p, "title", MODELS, quiet)
    mapping.propose(con, tmp_path, "main", p, MODELS, quiet)
    mapping.approve(con, tmp_path, "main")
    mapping.classify(con, "main", p, MODELS, quiet)
    slr.quality(con, "main", p, MODELS, quiet)
    slr.extract(con, "main", p, MODELS, quiet)
    mapping.report(con, tmp_path, "main", p, MODELS, quiet)
    slr.report(con, tmp_path, "main", p, {"models": CFG}, quiet)
    mapping.report(con, tmp_path, "main", p, MODELS, quiet)  # flow e evidence refletem o estado final
    slr.report(con, tmp_path, "main", p, {"models": CFG}, quiet)
    return tmp_path, con, p, state


def rows(path):
    """Contagens da tabela de resumo do replay.md: {rótulo: (iguais, diferentes, não verificáveis)}."""
    out = {}
    for stage, label in replay.LABEL.items():
        m = re.search(rf"^\| {re.escape(label)} \| (\S+) \| (\S+) \| (\S+) \|$", path.read_text(), re.M)
        out[stage] = None if m.group(1) == "—" else tuple(map(int, m.groups()))
    return out


def test_respostas_das_bases_ficam_gravadas_sem_segredos_e_ligadas(world):
    root, con, p, _ = world
    entries = record.read_lines(record.responses_path(root))
    assert {x["source"] for x in entries} == {"openalex", "semanticscholar"}
    everything = record.responses_path(root).read_text()
    assert "segredo-openalex" not in everything and "api_key" not in everything
    for table in ("query_runs", "snow_runs"):
        where = "WHERE parent_id IS NOT NULL" if table == "snow_runs" else ""
        got = [r[0] for r in con.execute(f"SELECT responses FROM {table} {where}")]
        assert got and all(set(json.loads(v)) <= {x["id"] for x in entries} for v in got)
    assert record.read_lines(record.texts_path(root)) and record.read_lines(record.embeddings_path(root))
    first = len(entries)
    p2 = p.model_copy(update={"queries": p.queries})
    con.execute("DELETE FROM query_runs")
    search.run_queries(con, root / "cache", "main", p2, quiet)  # veio do cache: a linha aponta para a resposta original
    again = json.loads(con.execute("SELECT responses FROM query_runs").fetchone()[0])
    assert again and len(record.read_lines(record.responses_path(root))) == first


def test_numeros_ligam_a_evidencia_e_prisma(world):
    root, con, p, _ = world
    out = protocol.folder(root, "main")
    page = (out / "evidence.html").read_text()
    anchors = set(re.findall(r'id="([\w-]+)"', page))
    linked = set()
    for name in ("flow.md", "mapping.md", "slr.md", "prisma.md"):
        found = set(re.findall(r"evidence\.md#([\w-]+)", (out / name).read_text()))
        assert found, name
        linked |= found
    assert linked <= anchors, linked - anchors
    assert "r\\|\\*" in (out / "evidence.md").read_text() and "r|*" in page  # texto de artigo não vira marcação
    assert 'href="evidence.html#c0-0"' in (out / "mapping.html").read_text() or 'href="evidence.html#c0-1"' in (out / "mapping.html").read_text()
    text = (out / "prisma.md").read_text()
    assert all(f"| {i} | " in text for i in ("1", "7", "16a", "27")) and '"softmax" AND "hardware"' in text
    assert "not** a statement of compliance" in text and "**Authors:**" in text and "no multi-database platform" in text
    assert (out / "figures" / "prisma-flow.svg").read_text().startswith("<svg")
    assert '<h2 id="x-1">T</h2>' in render("## T {#x-1}", out)


def test_repeticao_do_projeto_e_do_pacote(world):
    root, con, p, state = world
    calls = state["calls"]
    before = {f.name: f.read_bytes() for f in protocol.folder(root, "main").glob("*.md")}
    n = len(record.read_lines(record.responses_path(root))), len(record.read_calls(root))
    report = replay.run(con, root, "main", None, quiet).with_suffix(".md")
    got = rows(report)
    assert all(v is None or v[1:] == (0, 0) for v in got.values()), report.read_text()
    for stage in ("responses", "search", "snowball", "decisions", "answers", "texts", "reports"):
        assert got[stage] and got[stage][0] > 0, (stage, report.read_text())
    assert state["calls"] == calls and (len(record.read_lines(record.responses_path(root))), len(record.read_calls(root))) == n
    assert {f.name: f.read_bytes() for f in protocol.folder(root, "main").glob("*.md") if f.name != "replay.md"} == before
    assert os.environ["EMBED_MODEL"] == "falso" and record.replay_now() is None

    bundle = package.build(con, root, "main", with_pdfs=True, say=quiet)
    with zipfile.ZipFile(bundle) as z:
        names = z.namelist()
        manifest = json.loads(z.read("manifest.json"))
    assert any(x.startswith("record/http/") for x in names) and "record/embeddings.jsonl" in names
    assert manifest["database_responses"]["total"] == n[0] and "pymupdf" in manifest["dependencies"] and manifest["extracted_texts"]
    got = rows(replay.run(con, root, "main", bundle, quiet).with_suffix(".md"))
    assert got["integrity"][1] == 0 and all(v is None or v[1:] == (0, 0) for v in got.values()), report.read_text()
    assert got["reports"][0] > 5

    got = rows(replay.run(con, root, "main", package.build(con, root, "main", say=quiet), quiet).with_suffix(".md"))
    assert got["answers"][2] > 0 and got["texts"][2] > 0 and got["search"][1:] == (0, 0)  # sem PDFs não dá para conferir


def test_repeticao_aponta_o_que_foi_alterado(world):
    root, con, p, _ = world
    bundle = package.build(con, root, "main", say=quiet)
    con.execute("UPDATE decisions SET decision='exclude' WHERE phase='title' AND role='A' AND decision='include'")
    con.execute("DELETE FROM hits WHERE candidate_id=2")
    con.commit()
    (protocol.folder(root, "main") / "mapping.md").write_text("editado à mão")
    report = replay.run(con, root, "main", None, quiet).with_suffix(".md")
    got = rows(report)
    assert got["decisions"][1] > 0 and got["search"][1] == 1 and got["reports"][1] > 0 and "mapping.md" in report.read_text()
    broken = root / "alterado.zip"
    with zipfile.ZipFile(bundle) as a, zipfile.ZipFile(broken, "w") as b:
        for name in a.namelist():
            b.writestr(name, b"trocado" if name == "outputs/main/flow.md" else a.read(name))
    assert rows(replay.run(con, root, "main", broken, quiet).with_suffix(".md"))["integrity"][1] == 1
    with pytest.raises(SystemExit, match="--study"):
        replay.run(con, root, "outro", bundle, quiet)


def test_estabilidade_mede_sem_alterar_o_estudo(world):
    root, con, p, state = world
    dump = lambda: [tuple(r) for r in con.execute("SELECT * FROM answers ORDER BY kind, candidate_id, item, role")]  # noqa: E731
    before = dump()
    state["category"] = "lookup"  # o modelo "muda de ideia" nas repetições
    path = stability.run(con, root, "main", p, MODELS, "classification", 2, 1, quiet)
    assert dump() == before
    text = path.read_text()
    assert "| final | 1 | 0 (0%) | 33% | 0 |" in text and "| linear | lookup | lookup |" in text
    stability.run(con, root, "main", p, MODELS, "title", 1, 50, quiet)
    text = path.read_text()
    assert "## title" in text and "## classification" in text and "(100%) | 100%" in text
    assert con.execute("SELECT count(*) FROM stability WHERE rep=1 AND calls IS NOT NULL").fetchone()[0]
    con.execute("DELETE FROM answers WHERE kind='quality'")
    with pytest.raises(SystemExit, match="termine a etapa"):
        stability.run(con, root, "main", p, MODELS, "quality", 1, 1, quiet)


def test_repeticoes_da_estabilidade_nao_confundem_a_conferencia(world):
    root, con, p, state = world
    state["category"] = "lookup"
    stability.run(con, root, "main", p, MODELS, "classification", 1, 50, quiet)  # mesmos prompts, respostas diferentes
    got = rows(replay.run(con, root, "main", None, quiet).with_suffix(".md"))
    assert got["answers"][1] == 0 and got["answers"][0] > 0


def test_comandos():
    assert commands.parser().parse_args(["stability", "title", "--runs", "3", "--sample", "5"]).runs == 3
    assert commands.parser().parse_args(["replay", "x.zip"]).args == ["x.zip"]


def test_redacao_discute_so_os_melhores_e_mantem_todos_nas_tabelas(world, monkeypatch):
    from lit_review.agents import survey
    root, con, p, _ = world
    waiting = [r[0] for r in con.execute("SELECT candidate_id FROM decisions WHERE phase='title' AND role='final' "
                                         "AND decision='include' AND candidate_id NOT IN (SELECT candidate_id FROM pdfs)")]
    add_pdfs(con, root, waiting)  # o achado do snowballing também passa pela leitura completa
    screen.screen(con, "main", p, "fulltext", MODELS, quiet)
    slr.quality(con, "main", p, MODELS, quiet)
    slr.extract(con, "main", p, MODELS, quiet)
    total = len(slr.studies(con, "main", p))
    assert total > 1
    limited = p.model_copy(update={"deep_limit": 1})
    (protocol.folder(root, "main") / "protocol.json").write_text(limited.model_dump_json())
    protocol.approve(con, root, "main", f"{protocol.POST_HOC} (after seeing {total} included studies): test")
    con.execute("DELETE FROM survey")
    read, real = [], survey.Writer.note_prompt
    monkeypatch.setattr(survey.Writer, "note_prompt", lambda self, paper, frame: read.append(paper["id"]) or real(self, paper, frame))
    said: list[str] = []
    out = slr.report(con, root, "main", limited, {"models": CFG}, said.append)
    doc = (protocol.folder(root, "main") / "slr.md").read_text()
    assert len(read) == 1 and out["references"] == total and f"discusses 1 of the {total} included studies" in doc
    assert "Post hoc amendment" in doc and any("em detalhe" in x for x in said)
    quality = doc.split("### Study quality")[1].split("### F1")[0]
    assert quality.count("\n| [") == total
    mapping.classify(con, "main", limited, MODELS, quiet)
    mapping.report(con, root, "main", limited, MODELS, quiet)
    slr.report(con, root, "main", limited, {"models": CFG}, quiet)
    got = rows(replay.run(con, root, "main", None, quiet).with_suffix(".md"))
    assert got["answers"][1] == 0 and got["reports"][1] == 0


def test_deep_set_e_deterministico():
    papers = [{"id": 1, "year": 2024}, {"id": 2, "year": 2026}, {"id": 3, "year": 2025}, {"id": 4, "year": None}]
    assert slr.deep_set(papers, {1: 2.0, 2: 1.0, 3: 1.0, 4: 1.0}, 3) == [1, 2, 3]
    assert slr.deep_set(papers, {}, 0) is None and slr.deep_set(papers, {}, 4) is None


def test_fichas_em_paralelo_saem_na_ordem_dos_artigos(tmp_path, monkeypatch):
    import threading
    import time
    from lit_review.agents import survey
    from lit_review.task import Task

    obs.init(tmp_path, "teste")
    con = connect(tmp_path / "x.db")
    running, peak, lock = [0], [0], threading.Lock()

    def model(name, system, user, schema, **kw):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        n = int(user.split("PAPER: p")[1].split(" ")[0])
        time.sleep(0.02 * (8 - n))  # os últimos respondem primeiro
        with lock:
            running[0] -= 1
        if n == 3:
            raise ValueError("resposta ruim")
        return schema(relevance="core", technique=f"t{n}", findings=[])

    monkeypatch.setattr(survey, "chat_model", model)
    monkeypatch.setattr(survey.Writer, "note_prompt", lambda self, p, f: (f"PAPER: {p['title']} (2024)", [], None))
    task = Task(question="q", inclusion=[], exclusion=[], extract_fields=[])
    w = survey.Writer(con, tmp_path, task, {"reader": "A", "writer": "A", "editor": "C", "reviewer": "B"}, quiet)
    papers = [{"id": i, "title": f"p{i}", "pdf_path": "x"} for i in range(1, 8)]
    frame = survey.Frame(title="t", question="q")
    got = w.notes(papers, frame)
    assert list(got) == [f"P{i}" for i in (1, 2, 4, 5, 6, 7)] and peak[0] == survey.NOTE_WORKERS and len(w.skipped) == 1
    w.skipped.clear()
    assert list(w.notes(papers, frame)) == list(got)  # as fichas guardadas não voltam ao modelo
