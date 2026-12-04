"""Preprints do arXiv: venue, ano e DOI vêm de onde foram publicados; o ID do arXiv fica para achar o PDF."""
from litsynth.db import connect
from litsynth.study import preprints, protocol
from litsynth.tools.search import arxiv, openalex
from litsynth.tools.search.common import add_candidates

quiet = lambda s: None  # noqa: E731


def work(arxiv_id, title, venue=None, year=2025, doi="https://doi.org/10.1109/x.1", kind="conference"):
    locations = [{"source": {"type": "repository", "display_name": "arXiv"}}]
    if venue:
        locations.insert(0, {"source": {"type": kind, "display_name": venue}})
    return {"ids": {"arxiv": f"https://arxiv.org/abs/{arxiv_id}"}, "title": title, "publication_year": year, "doi": doi,
            "type": "conference-paper", "locations": locations}


def world(tmp_path, monkeypatch, results):
    con = connect(tmp_path / "x.db")
    items = [{"title": "Fast softmax unit", "year": 2024, "arxiv_id": "2401.00001v2", "venue": "arXiv", "source": "arxiv"},
             {"title": "Only a preprint", "year": 2024, "arxiv_id": "2402.00002", "venue": "arXiv", "source": "arxiv"},
             {"title": "Same id, other paper", "year": 2024, "arxiv_id": "2403.00003", "venue": "arXiv", "source": "arxiv"},
             {"title": "Already in the base", "year": 2024, "arxiv_id": "2404.00004", "venue": "arXiv", "source": "arxiv"},
             {"title": "Already in the base (journal)", "year": 2025, "doi": "10.1109/dup.4", "venue": "IEEE TC", "source": "scopus"}]
    add_candidates(con, items)
    asked = []
    monkeypatch.setattr(openalex, "get", lambda params, **kw: asked.append(params) or {"results": results})
    return con, asked


RESULTS = [work("2401.00001", "Fast softmax unit", "HPCA", 2025), work("2403.00003", "A different title entirely", "ISCA", 2025),
           work("2404.00004", "Already in the base", "IEEE TC", 2025, "https://doi.org/10.1109/dup.4", "journal")]


def test_troca_venue_ano_e_doi_pelos_da_versao_publicada(tmp_path, monkeypatch):
    con, asked = world(tmp_path, monkeypatch, RESULTS)
    counts = preprints.resolve(con, quiet)
    assert counts == {"consultados": 4, "publicados": 2, "só preprint": 1, "título diferente": 1, "duplicados": 1, "falhou": 0}
    assert len(asked) == 1 and asked[0]["filter"].startswith("doi:10.48550/arxiv.2401.00001|")  # versão e endereço saem do ID
    first = con.execute("SELECT * FROM candidates WHERE title='Fast softmax unit'").fetchone()
    assert (first["venue"], first["year"], first["doi"], first["arxiv_id"]) == ("HPCA", 2025, "10.1109/x.1", "2401.00001v2")
    kept = con.execute("SELECT * FROM preprints WHERE candidate_id=?", (first["id"],)).fetchone()
    assert (kept["state"], kept["arxiv_year"], kept["arxiv_venue"]) == ("published", 2024, "arXiv")  # o de antes fica guardado
    other = {r["title"]: r for r in con.execute("SELECT * FROM candidates")}
    assert other["Only a preprint"]["venue"] == "arXiv" and other["Only a preprint"]["year"] == 2024
    assert other["Same id, other paper"]["venue"] == "arXiv"  # o título não confere: nada muda
    dup = other["Already in the base"]
    assert dup["venue"] == "IEEE TC" and dup["doi"] is None  # o DOI já é de outro registro
    assert con.execute("SELECT duplicate_of FROM preprints WHERE candidate_id=?", (dup["id"],)).fetchone()[0] == other["Already in the base (journal)"]["id"]
    assert "2 of 4 have a published version" in preprints.describe(counts) and "already exist in the database" in preprints.describe(counts)


def test_nao_consulta_de_novo_antes_do_prazo_e_falha_de_rede_fica_para_depois(tmp_path, monkeypatch):
    con, asked = world(tmp_path, monkeypatch, RESULTS)
    preprints.resolve(con, quiet)
    assert preprints.resolve(con, quiet)["consultados"] == 0 and len(asked) == 1
    assert preprints.resolve(con, quiet, force=True)["consultados"] == 2  # só os que seguem como preprint

    (tmp_path / "b").mkdir()
    con2, _ = world(tmp_path / "b", monkeypatch, [])

    def down(params, **kw):
        raise RuntimeError("fora do ar")

    monkeypatch.setattr(openalex, "get", down)
    got = preprints.resolve(con2, quiet)
    assert got["falhou"] == 4 and got["publicados"] == 0
    assert con2.execute("SELECT count(*) FROM preprints").fetchone()[0] == 0  # nada gravado: tenta de novo na próxima


def test_efeito_nos_anos_do_estudo(tmp_path, monkeypatch):
    con, _ = world(tmp_path, monkeypatch, RESULTS)
    preprints.resolve(con, quiet)
    p = protocol.Protocol(methods=["mapping"], question="q", research_questions=["r"], inclusion=["i"], exclusion=["e"],
                          year_from=2025, year_to=2026)
    text = "\n".join(preprints.effect(con, p))
    assert "changed year: 2 (enter the range 2025–2026: 2; leave it: 0)" in text and "HPCA" in text
    assert "repeats #" in text


def test_arxiv_traz_o_doi_publicado_dos_autores():
    xml = ('<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">'
           '<entry><id>http://arxiv.org/abs/2401.00001v1</id><title>A</title><summary>S</summary><published>2024-01-02T00:00:00Z</published>'
           '<author><name>Lima C.</name></author><arxiv:doi>10.1109/X.1</arxiv:doi></entry>'
           '<entry><id>http://arxiv.org/abs/2401.00002v1</id><title>B</title><summary>S</summary><published>2024-01-02T00:00:00Z</published>'
           '<author><name>Lima C.</name></author><arxiv:doi>10.48550/arXiv.2401.00002</arxiv:doi></entry></feed>')
    got = arxiv.parse(xml)
    assert got[0]["doi"] == "10.1109/x.1" and got[1]["doi"] is None and got[0]["arxiv_id"] == "2401.00001"


def test_funde_o_mesmo_artigo_ficando_com_o_que_tem_mais_trabalho(tmp_path, monkeypatch):
    con, _ = world(tmp_path, monkeypatch, RESULTS)
    ids = {r["title"]: r["id"] for r in con.execute("SELECT id, title FROM candidates")}
    arxiv_row, journal = ids["Already in the base"], ids["Already in the base (journal)"]
    run = con.execute("INSERT INTO query_runs(study,source,query,total,retrieved,complete,pilot,responses) VALUES('main','arxiv','q',1,1,1,0,'')").lastrowid
    con.execute("INSERT INTO hits VALUES(?,?)", (run, arxiv_row))
    preprints.resolve(con, quiet)
    assert preprints.merge(con, quiet) == [(journal, arxiv_row)]  # sem trabalho gravado, fica o que não é do arXiv
    kept = con.execute("SELECT * FROM candidates WHERE id=?", (journal,)).fetchone()
    assert (kept["arxiv_id"], kept["doi"], kept["venue"]) == ("2404.00004", "10.1109/dup.4", "IEEE TC")
    assert con.execute("SELECT run_id FROM hits WHERE candidate_id=?", (journal,)).fetchone()[0] == run  # a busca passa ao que fica
    assert con.execute("SELECT count(*) FROM hits WHERE candidate_id=?", (arxiv_row,)).fetchone()[0] == 0
    gone = con.execute("SELECT * FROM candidates WHERE id=?", (arxiv_row,)).fetchone()
    assert gone and gone["doi"] is None and gone["arxiv_id"] is None  # não foi apagado
    assert con.execute("SELECT state, duplicate_of FROM preprints WHERE candidate_id=?", (arxiv_row,)).fetchone()[:] == ("merged", journal)
    # uma nova busca cai no que ficou, não no que saiu
    ids2: list[int] = []
    add_candidates(con, [{"title": "Already in the base", "year": 2025, "source": "scopus"}], ids2)
    assert ids2 == [journal]
    assert "merged" in "\n".join(preprints.effect(con, protocol.Protocol(methods=["mapping"], question="q", research_questions=["r"],
                                                                         inclusion=["i"], exclusion=["e"])))


def test_funde_mantendo_o_preprint_quando_ele_ja_tem_decisoes(tmp_path, monkeypatch):
    con, _ = world(tmp_path, monkeypatch, RESULTS)
    ids = {r["title"]: r["id"] for r in con.execute("SELECT id, title FROM candidates")}
    arxiv_row, journal = ids["Already in the base"], ids["Already in the base (journal)"]
    con.execute("INSERT INTO decisions(study,phase,crit,candidate_id,role,model,decision) VALUES('main','title','c',?,'final','m','include')",
                (arxiv_row,))
    preprints.resolve(con, quiet)
    assert preprints.merge(con, quiet) == [(arxiv_row, journal)]
    kept = con.execute("SELECT * FROM candidates WHERE id=?", (arxiv_row,)).fetchone()
    assert (kept["doi"], kept["venue"], kept["year"], kept["arxiv_id"]) == ("10.1109/dup.4", "IEEE TC", 2025, "2404.00004")
