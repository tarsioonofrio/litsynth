"""Panorama do levantamento e a parada depois de cada estudo."""
import gzip
import json

import pytest

from litsynth import report_html
from litsynth.study import commands, guide, landscape, refs

from test_ask import fake_embed
from test_guide import CFG
from test_methods import make, prepared


@pytest.fixture
def world(tmp_path, monkeypatch):
    p = make()
    con, _ = prepared(tmp_path, monkeypatch, p)
    monkeypatch.setattr("litsynth.study.ask.embed", fake_embed)
    folder = tmp_path / "record" / "http" / "ab"
    folder.mkdir(parents=True)
    entry = {"eid": "e", "prism:doi": "10.1/2", "author": [{"authid": "1", "authname": "Wang Z.", "afid": [{"$": "9"}]},
                                                          {"authid": "2", "authname": "Wang Z."}], "authkeywords": "Softmax | <b>FPGA</b>", "citedby-count": "7",
             "subtypeDescription": "Article", "affiliation": [{"afid": "9", "affilname": "Example University", "affiliation-country": "Brazil"}]}
    (folder / "x.gz").write_bytes(gzip.compress(json.dumps({"search-results": {"entry": [entry]}}).encode()))
    (folder / "pdf.gz").write_bytes(gzip.compress(b"not json"))
    return tmp_path, con, p


def test_panorama_calculado_do_banco_e_das_respostas_gravadas(world):
    root, con, p = world
    path = landscape.build(con, root, "main", p, "base" if p.queries else "snowball", lambda s: None)
    text = path.read_text()
    out = path.parent
    assert "Records by outcome" in text and "excluded (abstract)" in (out / (path.stem + ".csv")).read_text()
    assert "Brazil" in (out / "figures" / f"{path.stem}-countries.json").read_text() and "| 7 |" in text
    page = path.with_suffix(".html").read_text()
    assert 'class="viz chart"' in page and "<b>FPGA</b>" not in page and "<img " not in page
    assert any("Palavras-chave: " in x and "Softmax" in x for x in landscape.summary(out, path.stem.split("-")[1]))
    (out / "figures" / f"{path.stem}-countries.svg").write_text("<svg/>")  # dados e figura divergem: mostra a imagem
    assert report_html.write(path).read_text().count('<img class="fit"') == 1


def test_mapa_de_temas_agrupa_e_e_interativo(world):
    root, con, p = world
    for i in range(10, 22):
        word = "softmax" if i % 2 else "latency"
        con.execute("INSERT INTO candidates(id,title,year,abstract,source) VALUES(?,?,2025,?,'x')",
                    (i, f"{word} study {i}", f"{word} {word} analysis"))
    rows = [dict(r) | {"batch": 0, "people": [], "keywords": [], "countries": [], "institutions": [], "type": "", "citations": None,
                       "fate": "not screened"} for r in con.execute("SELECT * FROM candidates")]
    landscape.collect, saved = (lambda *a: rows), landscape.collect
    try:
        path = landscape.build(con, root, "main", p, "base", lambda s: None)
    finally:
        landscape.collect = saved
    page = path.with_suffix(".html").read_text()
    assert 'class="viz graph map"' in page and 'class="theme-key g0"' in page and "Selection so far" not in path.read_text()
    spec = json.loads((path.parent / "figures" / "landscape-base-map.json").read_text())
    assert len(spec["points"]) == len(rows) and len(spec["groups"]) >= 3


def test_sem_embeddings_o_resto_do_panorama_sai(world, monkeypatch):
    root, con, p = world

    def broken(texts):
        raise RuntimeError("sem modelo")

    monkeypatch.setattr("litsynth.study.ask.embed", broken)
    said = []
    path = landscape.build(con, root, "main", p, "base" if p.queries else "snowball", said.append)
    assert "Theme map not available" in path.read_text() and any("sem mapa de temas" in s for s in said)


def test_resultado_do_estudo_para_e_so_pergunta_uma_vez(world):
    root, con, p = world
    replies, menus, said = iter(["p"]), [], []

    def ask(prompt):
        menus.append(prompt)
        return next(replies)

    g = guide.Guide(con, root, CFG, ask=ask, say=said.append)
    with pytest.raises(guide.Pause):
        g.milestone("main", "facets", None)
    text = "\n".join(said)
    assert ("=== Triagem das bases concluída ===" if p.queries else "=== Snowballing concluído ===") in text
    assert "Panorama: " in text and "continuar (facetas)" in menus[0]
    replies = iter(["x", ""])
    g.milestone("main", "facets", None)  # pausou: pergunta de novo; Enter segue
    g.milestone("main", "facets", None)  # já visto
    assert len(menus) == 3


def test_pedido_de_mudanca_no_resultado_volta_para_o_protocolo(world, monkeypatch):
    root, con, p = world
    asked = []
    g = guide.Guide(con, root, CFG, ask=lambda prompt: "só depois de 2024", say=lambda *a: None)
    monkeypatch.setattr(g, "revise", lambda study, p, change: asked.append(change))
    with pytest.raises(guide.Replan):
        g.milestone("main", "facets", None)
    assert asked == ["só depois de 2024"]


def test_study_explore(world):
    root, con, p = world
    said = []
    commands.run(con, root, CFG, ["explore"], say=said.append)
    assert "landscape-" in said[-1] and "landscape-" in (root / "outputs" / "main" / "report.md").read_text()


def test_homonimos_separados_e_plural_junto(world):
    root, con, p = world
    path = landscape.build(con, root, "main", p, "base" if p.queries else "snowball", lambda s: None)
    names = [r[0] for r in json.loads((path.parent / "figures" / f"{path.stem}-authors.json").read_text())["rows"]]
    assert "Wang Z. (Example University)" in names and "Wang Z. (not identified)" in names
    assert landscape.terms("LLMs and neural networks analysis") >= {"llm", "neural network", "analysis"}


def fake_refs(rows):
    """2 e 3 citam o 1; todos citam um trabalho de fora."""
    seed = {"title": "Seed paper about softmax units", "doi": "10.1/seed", "year": 2023}
    outside = {"title": "A classic work everybody cites", "year": 2017, "doi": "10.5/classic"}
    return {r["id"]: {"refs": [*([] if r["id"] == 1 else [seed]), outside]} for r in rows}


def test_rede_de_citacoes_de_todo_o_levantamento(world, monkeypatch):
    root, con, p = world
    asked = []

    def source(rows):
        asked.append(len(rows))
        return fake_refs(rows)

    monkeypatch.setattr(refs, "FETCH", {"semanticscholar": (source, 100)})
    before = con.execute("SELECT count(*) FROM candidates").fetchone()[0]
    scope = "base" if p.queries else "snowball"
    path = landscape.build(con, root, "main", p, scope, lambda s: None)
    text = path.read_text()
    assert "## Citation network" in text and "2 citation links between 3 of the 3 records" in text
    assert "A classic work everybody cites" in text and "cited by several records" in text
    page = path.with_suffix(".html").read_text()
    assert 'class="viz graph network"' in page and page.count('class="edge"') == 2 and 'class="viz-least"' in page
    landscape.build(con, root, "main", p, scope, lambda s: None)
    assert asked == [3] and con.execute("SELECT count(*) FROM candidates").fetchone()[0] == before


def test_base_que_falha_e_declarada_e_pedida_de_novo(world, monkeypatch):
    root, con, p = world
    down = {"on": True}

    def source(rows):
        if down["on"]:
            raise RuntimeError("429")
        return fake_refs(rows)

    monkeypatch.setattr(refs, "FETCH", {"openalex": (lambda rows: {}, 50), "semanticscholar": (source, 100)})
    scope = "base" if p.queries else "snowball"
    said = []
    path = landscape.build(con, root, "main", p, scope, said.append)
    assert "No citation link" in path.read_text() and any("stopped at 0" in s for s in said)
    down["on"] = False
    assert "2 citation links" in landscape.build(con, root, "main", p, scope, said.append).read_text()


def test_lote_grande_demais_e_dividido(monkeypatch):
    sizes = []

    class Reply:
        status_code = 200

        def __init__(self, n):
            self.n = n

        def raise_for_status(self):
            pass

        def json(self):
            return [{"references": [{"title": "x"}] * (5000 if self.n > 1 else 3)}] * self.n

    def request(method, path, json, **kw):
        sizes.append(len(json["ids"]))
        return Reply(len(json["ids"]))

    monkeypatch.setattr(refs.semanticscholar, "_request", request)
    got = refs.semantic_scholar([{"id": i, "doi": f"10.1/{i}", "arxiv_id": None} for i in range(4)])
    assert sizes == [4, 2, 1, 1, 2, 1, 1] and len(got) == 4 and len(got[0]["refs"]) == 3


def test_sobrenome_nas_duas_grafias():
    assert [landscape.family(x) for x in ("Xiao G.; Lin J.", "Guangxuan Xiao; Ji Lin", "Van Der Berg J.-P.", "", None)] == \
        ["Xiao", "Xiao", "Van Der Berg", "?", "?"]
