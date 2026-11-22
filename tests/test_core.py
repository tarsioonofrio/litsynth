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
