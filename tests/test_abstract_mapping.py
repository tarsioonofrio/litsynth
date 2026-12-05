"""A mapping by title and abstract downloads nothing; only a review does (user decision, 04/12/2026)."""
import re

import pytest

from litsynth.study import estimate, flow, guide, mapping, protocol, screen, snowball

from test_methods import make, screening, setup

quiet = lambda s: None  # noqa: E731
MODELS = {"A": "claude:haiku", "B": "claude:haiku", "C": "claude:sonnet"}


def study(tmp_path, monkeypatch, methods, **kw):
    p = make(methods=methods, human_check=False, mapping_reading="abstract", known_papers=[],
             queries=[{"source": "openalex", "query": '"softmax"'}], **kw)
    con = setup(tmp_path, p)
    con.execute("INSERT INTO query_runs(study,source,query,complete,pilot,top,retrieved) VALUES('main','openalex','\"softmax\"',1,0,0,0)")
    run = con.execute("INSERT INTO snow_runs(study,iteration,direction,source,found,complete) VALUES('main',0,'start','protocol',2,1)"
                      ).lastrowid
    for i in (2, 3):
        con.execute("INSERT INTO candidates(id,title,year,venue,abstract,authors,source,doi) VALUES(?,?,2024,'V','softmax abstract',"
                    "'A','x',?)", (i, f"Softmax unit {i}", f"10.1/{i}"))
        con.execute("INSERT INTO snow_links VALUES(?,?)", (run, i))
    screening(monkeypatch)
    p = protocol.require(con, "main")
    screen.screen(con, "main", p, "title", {"A": "A", "B": "B", "C": "C"}, quiet)
    return con, p


def test_mapping_alone_never_downloads(tmp_path, monkeypatch):
    con, p = study(tmp_path, monkeypatch, ["mapping"])
    assert mapping.abstract_only(con, "main", p)
    assert guide.state(con, tmp_path, "main") == ("facets", None)
    ids = {r["id"] for r in mapping.mapped(con, "main", p)}
    assert {2, 3} <= ids
    need = estimate.remaining(con, "main", p, None, estimate.SIZES)[1]
    assert "fulltext" not in need and need["classification"]["A"] == len(ids) * estimate.SIZES["abstract"]
    n = flow.numbers(con, "main", p)
    assert n["abstract_only"] and n["phases"]["fulltext"]["not_retrieved"] == 0
    text = flow.write_flow(con, tmp_path, "main", p).read_text()
    assert "not sought: the mapping reads title and abstract" in text and "Full texts not retrieved" not in text
    assert "Full texts were not retrieved" in (protocol.folder(tmp_path, "main") / "prisma.md").read_text()


def test_reading_the_full_text_is_the_persons_choice_and_downloads(tmp_path, monkeypatch):
    con, p = study(tmp_path, monkeypatch, ["mapping"])
    full = p.model_copy(update={"mapping_reading": "fulltext"})
    monkeypatch.setattr(guide.protocol, "latest", lambda *a: (1, full))
    monkeypatch.setattr(guide, "_draft_changed", lambda *a: False)
    assert guide._next(con, tmp_path, "main") == ("fetch", None)


def test_with_a_review_the_mapping_comes_first_and_stays_after_the_full_text(tmp_path, monkeypatch):
    con, p = study(tmp_path, monkeypatch, ["mapping", "review"])
    assert guide.state(con, tmp_path, "main") == ("facets", None)
    before = [r["id"] for r in mapping.mapped(con, "main", p)]
    mapping._pin(con, "main", p)  # what proposing the facets does
    con.execute("INSERT INTO decisions(study,phase,crit,candidate_id,role,model,decision) VALUES('main','fulltext',?,2,'final',"
                "'x','exclude')", (p.criteria_hash(),))
    assert mapping.by_abstract(con, "main", p) and [r["id"] for r in mapping.mapped(con, "main", p)] == before


def test_a_mapping_started_after_the_full_text_keeps_that_inclusion(tmp_path, monkeypatch):
    con, p = study(tmp_path, monkeypatch, ["mapping", "review"])
    con.execute("INSERT INTO decisions(study,phase,crit,candidate_id,role,model,decision) VALUES('main','fulltext',?,2,'final',"
                "'x','exclude')", (p.criteria_hash(),))
    assert not mapping.by_abstract(con, "main", p)


def test_snowballing_of_a_mapping_alone_starts_from_the_abstracts(tmp_path, monkeypatch):
    con, p = study(tmp_path, monkeypatch, ["mapping", "snowballing"])
    assert {r["id"] for r in snowball.frontier(con, "main", p)} >= {2, 3}
    assert guide.state(con, tmp_path, "main") == ("snowball", None)
