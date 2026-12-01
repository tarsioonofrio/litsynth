"""Relatórios em HTML e grafo de citações."""
import csv
import re
import xml.etree.ElementTree as ET

from litsynth import report_html
from litsynth.study import citations, commands, mapping, search, snowball

from test_methods import make, prepared


def test_html_escapa_conteudo_e_so_embute_imagens_da_pasta(tmp_path):
    (tmp_path / "figures").mkdir()
    (tmp_path / "figures" / "years.svg").write_text("<svg/>")
    (tmp_path.parent / "segredo.svg").write_text("<svg>segredo</svg>")
    md = tmp_path / "mapping.md"
    md.write_text("# T <script>alert(1)</script>\n\n## A\n\n<img src=x onerror=alert(1)>\n\n[x](javascript:alert(1)) "
                  "[fluxo](flow.md)\n\n![ok](figures/years.svg) ![fora](../segredo.svg) ![web](https://x.test/a.svg)\n\n"
                  "| a | b |\n|---|---|\n| $x^2$ | 2 |\n\n## B\n\n$$\\frac{1}{2}$$\n\nCusta $5 e $10.\n\n## C\n")
    out = report_html.write(md).read_text()
    assert "<script" not in out and "<img src=x" not in out and 'href="javascript' not in out
    assert out.count("data:image/svg+xml;base64,") == 1 and 'src="https' not in out and "segredo.svg" not in out
    assert 'href="flow.html"' in out and "<math" in out and "Custa $5 e $10." in out
    assert "default-src 'none'" in out and '<div class="scroll"><table>' in out and 'href="#s2"' in out


def graph_world(tmp_path, monkeypatch):
    p = make(methods=["mapping", "snowballing"])
    con = prepared(tmp_path, monkeypatch, p)[0]
    titles = {r["id"]: r["title"] for r in con.execute("SELECT id, title FROM candidates")}
    outside = {"title": "A classic work everybody cites", "year": 2017, "doi": "10.5/classic"}

    def refs(c, direction, limit):
        other = 2 if c["id"] == 1 else 1
        first = [{"title": titles[other].upper(), "year": 2024}] if c["id"] == 2 else []
        return [*first, dict(outside)]

    monkeypatch.setattr(snowball, "SOURCES", {"semanticscholar": refs, "openalex": refs})
    return p, con


def test_grafo_entre_incluidos_sem_mexer_na_selecao(tmp_path, monkeypatch):
    p, con = graph_world(tmp_path, monkeypatch)
    before = con.execute("SELECT count(*) FROM candidates").fetchone()[0], len(search.records(con, "main", p))
    lines = "\n".join(citations.build(con, tmp_path, "main", p, lambda *a: None))
    assert before == (con.execute("SELECT count(*) FROM candidates").fetchone()[0], len(search.records(con, "main", p)))
    out = tmp_path / "outputs" / "main"
    edges = list(csv.DictReader((out / "citations.csv").open()))
    assert [(e["citing_id"], e["cited_id"]) for e in edges] == [("2", "1")]
    assert edges[0]["sources"] == "openalex;semanticscholar"
    shared = list(csv.DictReader((out / "citations-outside.csv").open()))
    assert shared[0]["title"] == "A classic work everybody cites" and shared[0]["cited_by"] == "2" and shared[0]["status"] in ("not retrieved", "outside the year range")
    ns = {"g": "http://graphml.graphdrawing.org/xmlns"}
    tree = ET.parse(out / "citations.graphml")
    assert len(tree.findall(".//g:node", ns)) == 2 and len(tree.findall(".//g:edge", ns)) == 1
    ET.parse(out / "figures" / "citations.svg")
    assert "2 included studies (1 links" in lines and "obtained for 2 of 2" in lines
    assert "data:image/svg+xml" in (out / "citations.html").read_text()
    monkeypatch.setattr(snowball, "SOURCES", {n: None for n in snowball.SOURCES})  # não busca de novo
    citations.build(con, tmp_path, "main", p, lambda *a: None)


def test_falha_do_scopus_fica_pendente(tmp_path, monkeypatch):
    p, con = graph_world(tmp_path, monkeypatch)
    down = {"on": True}

    def scopus(c, direction, limit):
        if down["on"]:
            raise RuntimeError("503")
        return None

    monkeypatch.setattr(snowball, "PRIMARY", {"scopus": scopus})
    text = "\n".join(citations.build(con, tmp_path, "main", p, lambda *a: None))
    assert "2 are pending" in text and "obtained for 0 of 2" in text
    down["on"] = False
    text = "\n".join(citations.build(con, tmp_path, "main", p, lambda *a: None))
    assert "obtained for 2 of 2" in text and "pending" not in text


def test_listas_do_snowballing_sao_reaproveitadas(tmp_path, monkeypatch):
    p, con = graph_world(tmp_path, monkeypatch)
    for parent, direction, child in ((1, "forward", 2), (2, "backward", 1), (1, "backward", 3)):
        run = con.execute("INSERT INTO snow_runs(study,iteration,parent_id,direction,source,found,complete,note) "
                          "VALUES('main',1,?,?,'scopus',1,1,'')", (parent, direction)).lastrowid
        con.execute("INSERT INTO snow_links VALUES(?,?)", (run, child))
    monkeypatch.setattr(snowball, "SOURCES", {n: lambda *a: (_ for _ in ()).throw(AssertionError) for n in snowball.SOURCES})
    from litsynth.study.screen import included
    g = citations.graph(con, "main", p, included(con, "main", p)[0])
    assert not [c for c in included(con, "main", p)[0] if citations.pending(con, "main", c["id"])]
    assert [(a, b) for a, b, _ in g["edges"]] == [(2, 1)]


def test_comando_graph():
    assert "graph" in commands.ACTIONS and hasattr(mapping, "citations")


def test_citacoes_referencias_e_chaves_internas(tmp_path):
    md = tmp_path / "review.md"
    md.write_text("# T\n\n## Abstract\n\nShort [1, 2].\n\n## 1. Introduction\n\n### Introduction\n\nP21 reports gains (P22); Tesla P21 is a GPU, "
                  "and P99 is unknown [7].\n\n### Fused units (P21)\n\n| Study (score) | X |\n|---|---|\n| P21 (4.5) | see P22 |\n\n"
                  "| Study | Score |\n|---|---|\n| [1] | [4/7](evidence.md#p21-quality) |\n| [2] | [3/7](evidence.md#p22-quality) |\n\n"
                  "## References\n\n[1] Silva A.. “One”. V (2025). doi:10.1145/12.34(5). Reference check: not checked.\n\n"
                  "[2] Souza B. “Two”. V (2024). arXiv:2401.01234v2. Reference check: ok.\n")
    out = report_html.write(md).read_text()
    body = out.split("</style>")[1]
    assert body.count('<a href="#ref-1" class="cite">1</a>') == 4 and 'href="#ref-2" class="cite"' in body
    assert '[<a href="#ref-1" class="cite">1</a>,<a href="#ref-2" class="cite">2</a>]' in body
    assert 'id="ref-1"' in body and 'class="ref"' in body and 'class="abstract"' in body and 'class="check"' in body
    assert 'href="https://doi.org/10.1145/12.34(5)"' in body and 'href="https://arxiv.org/abs/2401.01234v2"' in body
    assert "[1] A. Silva, One, V (2025). " in body and ">Crossref</a>" in body and ">Google Scholar</a>" in body and ">Scopus</a>" not in body
    assert "Tesla P21 is a GPU" in body and "P99 is unknown [7]" in body  # sem par, fica como está
    assert body.count("Introduction</h") == 1 and "Fused units</h3>" in body and "see P22" in body
    assert md.read_text().count("P21 reports") == 1  # o Markdown não muda
    (tmp_path / "slr.md").write_text("# antiga\n")
    assert report_html.rebuild(tmp_path) == [tmp_path / "review.html"] and not (tmp_path / "slr.html").exists()


def test_chaves_soltas_viram_citacao_na_redacao():
    from litsynth.agents import survey

    text = "## Units (P3)\nP3 beats [@P4; @P3] on a Tesla P4.\n| P4 (5.0) | P3 |\n"
    got = survey.bare_keys(text, {"P3": 1, "P4": 1})
    assert got == "## Units\n[@P3] beats [@P4; @P3] on a Tesla P4.\n| [@P4] (5.0) | P3 |\n"


def test_sumario_legendas_faixas_e_material_suplementar(tmp_path):
    (tmp_path / "lit-review.toml").write_text("")
    from litsynth.db import connect

    con = connect(tmp_path / "lit-review.db")
    con.execute("INSERT INTO candidates(title,doi,eid,source) VALUES('One','10.1/A','2-s2.0-1','x')")
    con.commit()
    con.close()
    out = tmp_path / "outputs" / "main"
    (out / "figures").mkdir(parents=True)
    (out / "figures" / "years.svg").write_text("<svg/>")
    refs = "\n\n".join(f"[{i}] Silva A.; Kim J.J.. “One”. V (2025). doi:10.1/{'a' if i == 1 else i}. Reference check: ok." for i in range(1, 6))
    big = "| Study | X |\n|---|---|\n" + "".join(f"| [{1 + i % 5}] | v |\n" for i in range(31))
    md = out / "review.md"
    md.write_text("# T\n\n## A\n\nSee [1, 2, 3, 5] and [4, 5].\n\n![Per year](figures/years.svg)\n\n## B\n\n### Small\n\n| a |\n|---|\n| 1 |\n\n"
                  f"### Study quality\n\n{big}\n## C\n\n## References\n\n{refs}\n")
    page = report_html.write(md).read_text().split("</style>")[1]
    extra = (out / "review-supplement.html").read_text().split("</style>")[1]
    flat = re.sub(r"<[^>]+>", "", page)
    assert "See [1–3,5] and [4,5]." in flat and "A. Silva, J.J. Kim, One, V (2025). https://doi.org/10.1/a" in flat
    assert '<aside><nav><strong>Outline</strong>' in page and 'href="#s2-1">Small</a>' in page
    assert "<b>Fig. 1.</b> Per year" in page and "<b>Table 1.</b> Small" in page and "<b>Table S1.</b>" not in page
    assert 'href="review-supplement.html#tab-S1"' in page and "(31 rows)" in page
    assert "<b>Table S1.</b> Study quality" in extra and 'href="review.html#ref-1"' in extra and 'href="#ref-' not in extra
    assert "scopus.com/record/display.uri?eid=2-s2.0-1" in page
    md.write_text("# T\n\n## A\n\ntext\n")
    report_html.write(md)
    assert not (out / "review-supplement.html").exists()
