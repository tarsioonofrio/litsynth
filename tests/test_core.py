import sqlite3

from lit_review.agents.extract import quote_in_pdf
from lit_review.agents.review import Verdict
from lit_review.db import connect
from lit_review.llm import _skeleton
from lit_review.tools.search.common import add_candidates, norm_doi
from lit_review.tools.fetch.validate import validate_pdf


def test_quote_accepts_hyphenation_and_rejects_fabrication():
    pages = ["We propose a 16-bit fixed-point softmax unit imple-\nmented in 28 nm CMOS at 1 GHz.", "x"]
    assert quote_in_pdf("a 16-bit fixed-point softmax unit implemented in 28 nm CMOS", pages, 1) == 1
    assert quote_in_pdf("an 8-bit floating softmax unit implemented in 7 nm technology", pages, 1) is None
    assert quote_in_pdf("curta", pages, 1) is None  # citação curta demais não vale como evidência


def test_skeleton_is_example_not_schema():
    assert _skeleton(Verdict.model_json_schema()) == {"supported": "yes|no|partial", "issue": "texto"}


def test_dedup_by_doi_arxiv_and_title(tmp_path):
    con = connect(tmp_path / "t.db")
    a = {"title": "Softmax: A Study!", "doi": "https://doi.org/10.1/ABC", "year": 2023, "source": "scopus"}
    b = {"title": "Other title", "doi": "10.1/abc", "year": 2023, "source": "openalex", "abstract": "abs"}
    c = {"title": "softmax a study", "year": 2023, "arxiv_id": "2301.00001", "source": "arxiv"}
    assert add_candidates(con, [a]) == (1, 0)
    assert add_candidates(con, [b, c]) == (0, 2)
    row = con.execute("select doi, abstract, arxiv_id from candidates").fetchone()
    assert row["doi"] == "10.1/abc" and row["abstract"] == "abs" and row["arxiv_id"] == "2301.00001"
    assert norm_doi("DOI:10.1/X") == "10.1/x"


def test_validate_rejects_html(tmp_path):
    f = tmp_path / "x.pdf"
    f.write_text("<!doctype html>" + "x" * 40000)
    ok, msg = validate_pdf(f)
    assert not ok and "%PDF" in msg


def test_bibkey_variants():
    from lit_review.export import bibkey
    assert bibkey({"authors": "Raehyeong Kim; X Y", "year": 2025, "id": 1}) == "kim2025_1"
    assert bibkey({"authors": "Marchisio A.", "year": 2023, "id": 2}) == "marchisio2023_2"
    assert bibkey({"authors": "Silva, João; B", "year": None, "id": 3}) == "silvand_3"
    assert bibkey({"authors": "", "year": 2020, "id": 4}) == "anon2020_4"


def test_inbox_matches_by_name_and_rejects_unknown(tmp_path):
    from lit_review.inbox import match_candidate
    con = connect(tmp_path / "t.db")
    add_candidates(con, [{"title": "A very specific title about softmax", "doi": "10.1/abc", "year": 2023, "source": "x"}])
    f = tmp_path / "10.1_abc.pdf"
    f.write_bytes(b"x")
    assert match_candidate(con, f) == (1, "nome=doi")
    g = tmp_path / "1.pdf"
    g.write_bytes(b"x")
    assert match_candidate(con, g) == (1, "nome=id")
    h = tmp_path / "qualquer.pdf"
    h.write_bytes(b"x")
    assert match_candidate(con, h)[0] is None


def test_export_creates_files(tmp_path):
    from lit_review.export import export
    con = connect(tmp_path / "t.db")
    add_candidates(con, [{"title": "Paper One about softmax", "doi": "10.1/one", "year": 2022, "authors": "Ana Souza", "venue": "IEEE Transactions on X", "source": "x"}])
    con.execute("UPDATE candidates SET status='include'")
    con.execute("INSERT INTO evidence(candidate_id,field,value,quote,page,verified,reviewed) VALUES(1,'precisão','INT8','uses INT8 softmax',3,1,1)")
    con.commit()
    names = {p.name for p in export(con, tmp_path)}
    assert names == {"candidates.csv", "evidence.csv", "search_log.csv", "refcheck.csv", "references.bib", "report.md", "report.html"}
    assert "@article{souza2022_1" in (tmp_path / "outputs" / "references.bib").read_text()
    assert "INT8" in (tmp_path / "outputs" / "report.md").read_text()


def test_verify_compare_and_status():
    from lit_review.verify import _compare, overall
    c = {"title": "Softmax Accelerator for Transformers", "year": 2020, "doi": "10.1109/x"}
    ok = _compare(c, {"found": True, "title": "Softmax accelerator for transformers", "year": 2021, "doi": "10.1109/x"})
    assert ok["title_match"] > 0.95 and ok["year_ok"] == 1 and ok["doi_ok"] == 1 and overall([ok]) == "verified"
    pre = _compare(c, {"found": True, "title": "Softmax Accelerator for Transformers", "year": 2020, "doi": "10.48550/arXiv.2009.1"})
    assert pre["doi_ok"] is None and overall([pre]) == "verified"
    other = _compare(c, {"found": True, "title": "A totally different paper about GPUs", "year": 2020, "doi": None})
    assert overall([other]) == "mismatch"
    assert overall([_compare(c, {"found": False})]) == "unverified"
