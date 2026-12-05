"""Snowballing, mapping and SLR with fake databases and models."""
import csv
import re
import xml.etree.ElementTree as ET

import pymupdf
import pytest

from litsynth.agents import survey
from litsynth.db import connect
from litsynth.study import answers, charts, commands, flow, mapping, protocol, screen, search, slr, snowball
from conftest import unlinked

SENT = "Our separable softmax unit reaches 12.5% lower energy on the frozen model."


def make(**kw):
    base = dict(methods=["review", "mapping", "snowballing"], question="Can softmax be approximated?", research_questions=["Which units?"],
                picoc={"population": "transformers", "intervention": "approximation", "outcome": "energy"},
                inclusion=["About softmax hardware."], exclusion=["Training only."], quality=["Is the baseline fair?", "Is energy measured?"],
                extraction=["energy reduction", "technology node"], known_papers=["Seed paper about softmax units"], sample_min=100,
                human_check=True, mapping_reading="fulltext")
    return protocol.Protocol(**(base | kw))


def setup(tmp_path, p):
    con = connect(tmp_path / "x.db")
    (protocol.folder(tmp_path, "main") / "protocol.json").write_text(p.model_dump_json())
    protocol.approve(con, tmp_path, "main")
    con.execute("INSERT INTO candidates(id,title,year,venue,abstract,authors,source,doi) VALUES(1,'Seed paper about softmax units',2023,"
                "'V','seed abstract','Silva A.','x','10.1/seed')")
    return con


def screening(monkeypatch):
    def model(name, system, user, schema, **kw):
        if schema is screen.Votes:
            ids = [int(i) for i in re.findall(r"\[id (\d+)\]", user)]
            bad = {int(i) for i, t in re.findall(r"\[id (\d+)\] (.+?) \(", user) if "Unrelated" in t}
            return schema(votes=[screen.Vote(id=i, decision="exclude" if i in bad else "include", criterion="E1") for i in ids])
        return schema(decision="include", quote=SENT)

    monkeypatch.setattr(screen, "chat_model", model)


def fill(con, root, p, phase):
    """Fills in the sample agreeing with the models."""
    path = screen.draw_sample(con, root, "main", phase, p)
    batch = screen.next_batch(con, "main", phase, p)
    d = screen.decisions(con, "main", phase, p.criteria_hash())
    table = list(csv.reader(path.open()))
    csv.writer(path.open("w", newline="")).writerows([table[0]] + [[r[0], d[int(r[0])]["final"]["decision"], *r[2:]] for r in table[1:]])
    assert screen.check_sample(con, "main", phase, p, path, batch)["passed"]
    return path


def add_pdfs(con, tmp_path, ids):
    for i in ids:
        pdf = tmp_path / f"{i}.pdf"
        d = pymupdf.open()
        d.new_page().insert_text((40, 60), SENT)
        d.save(pdf)
        con.execute("INSERT OR REPLACE INTO pdfs(candidate_id,path,status,source) VALUES(?,?, 'ok','x')", (i, str(pdf)))
    con.commit()


def test_snowballing_to_saturation_and_resume(tmp_path, monkeypatch):
    p = make(methods=["snowballing"])
    con = setup(tmp_path, p)
    screening(monkeypatch)
    graph = {1: {"backward": ["Old softmax work with details", "Unrelated vision paper here"], "forward": ["Newer softmax work with details"]}}
    fail = {"on": True}

    def source(name):
        def get(c, direction, limit):
            if name == "b" and fail["on"] and direction == "forward":
                raise RuntimeError("fora do ar")
            if name == "a" and c["id"] != 1:
                return None
            return [{"title": t, "year": 2022, "source": name} for t in graph.get(c["id"], {}).get(direction, [])]
        return get

    monkeypatch.setattr(snowball, "SOURCES", {"a": source("a"), "b": source("b")})
    quiet = lambda *a: None  # noqa: E731
    with pytest.raises(SystemExit, match="without .* screening"):
        snowball.iterate(con, "main", p, say=quiet)  # the start set is screened too
    screen.screen(con, "main", p, "title", {"A": "A", "B": "B", "C": "C"}, quiet)
    res = snowball.iterate(con, "main", p, from_title=True, say=quiet)
    assert res["iteration"] == 1 and res["new_articles"] == 3 and res["failures"] == [(1, "forward", "b")]
    assert commands.next_step(con, tmp_path, "main").startswith(("study abstracts", "study screen title"))
    assert snowball.expanded(con, "main") == {(1, "backward")}
    fail["on"] = False
    res = snowball.iterate(con, "main", p, from_title=True, say=quiet)  # finishes the same iteration, without requiring screening first
    assert res["iteration"] == 1 and "failures" not in res and res["new_articles"] == 3
    screen.screen(con, "main", p, "title", {"A": "A", "B": "B", "C": "C"}, quiet)
    fill(con, tmp_path, p, "title")  # round 0
    assert screen.unchecked(con, "main", "title", p) == [1]
    assert fill(con, tmp_path, p, "title").name == "sample_title_it1.csv" and not screen.unchecked(con, "main", "title", p)
    res = snowball.iterate(con, "main", p, from_title=True, say=quiet)
    assert res["iteration"] == 2 and res["expanded"] == 2 and res["new_articles"] == 0
    assert "saturated" in snowball.iterate(con, "main", p, from_title=True, say=quiet)["status"]
    rows = snowball.table(con, "main", p)
    assert [r["new"] for r in rows] == [1, 3, 0] and rows[1]["included"] == 2 and rows[2]["expanded"] == 2
    text = flow.write_flow(con, tmp_path, "main", p).read_text()
    assert "## Snowballing" in text and "| Duplicates removed | 0 |" in text


def test_accepted_failure_becomes_a_gap(tmp_path, monkeypatch):
    p = make(methods=["snowballing"])
    con = setup(tmp_path, p)
    screening(monkeypatch)

    def broken(*a):
        raise RuntimeError("429")

    monkeypatch.setattr(snowball, "SOURCES", {"a": lambda *a: [], "b": broken})
    snowball.start_set(con, "main", p, lambda *a: None)
    screen.screen(con, "main", p, "title", {"A": "A", "B": "B", "C": "C"}, lambda *a: None)
    res = snowball.iterate(con, "main", p, from_title=True, say=lambda *a: None, accept_failures=True)
    assert "failures" not in res and "saturated" in snowball.iterate(con, "main", p, from_title=True, say=lambda *a: None)["status"]
    assert con.execute("SELECT count(*) FROM snow_runs WHERE note='falha aceita pelo usuário'").fetchone()[0] == 2


def prepared(tmp_path, monkeypatch, p):
    """Three articles screened up to full text (one excluded by title)."""
    con = setup(tmp_path, p)
    screening(monkeypatch)
    ids = []
    monkeypatch.setattr(snowball, "SOURCES", {"a": lambda *a: [], "b": lambda *a: []})
    snowball.start_set(con, "main", p, lambda *a: None)
    run = con.execute("INSERT INTO snow_runs(study,iteration,parent_id,direction,source,found,complete,note) "
                      "VALUES('main',0,NULL,'start','x',1,1,'')").lastrowid
    for i, title in ((2, "Second softmax unit paper"), (3, "Unrelated application")):
        con.execute("INSERT INTO candidates(id,title,year,venue,abstract,authors,source,doi) VALUES(?,?,2024,'W',?,'Souza B.','x',?)",
                    (i, title, f"abstract of {title}", f"10.1/{i}"))
        con.execute("INSERT INTO snow_links VALUES(?,?)", (run, i))
        ids.append(i)
    m = {"A": "A", "B": "B", "C": "C"}
    screen.screen(con, "main", p, "title", m, lambda *a: None)
    fill(con, tmp_path, p, "title")
    add_pdfs(con, tmp_path, [1, 2])
    screen.screen(con, "main", p, "fulltext", m, lambda *a: None)
    fill(con, tmp_path, p, "fulltext")
    return con, m


def test_analysis_requires_complete_screening(tmp_path, monkeypatch):
    p = make()
    con, models = prepared(tmp_path, monkeypatch, p)
    con.execute("INSERT INTO candidates(id,title,year,source) VALUES(9,'Late snowball paper',2024,'x')")
    con.execute("INSERT INTO snow_links VALUES((SELECT max(id) FROM snow_runs),9)")
    for fn in (lambda: slr.studies(con, "main", p), lambda: mapping.propose(con, tmp_path, "main", p, models)):
        with pytest.raises(SystemExit, match="without a decision in the phase 'title'"):
            fn()


def test_mapping(tmp_path, monkeypatch):
    p = make()
    con, models = prepared(tmp_path, monkeypatch, p)
    scheme = mapping.Scheme(facets=[mapping.Facet(name="Technique", categories=["lookup table", "linear"]),
                                    mapping.Facet(name="Platform", categories=["ASIC", "FPGA"])], crosses=[["Technique", "Platform"]])

    def model(name, system, user, schema, **kw):
        if schema is mapping.KeywordBatch:
            return schema(papers=[mapping.Keywords(id=int(i), keywords=["softmax"]) for i in re.findall(r"\[id (\d+)\]", user)])
        if schema is mapping.Scheme:
            return scheme
        if schema is mapping.Classification:
            first = "Seed paper" in user
            return schema(choices=[
                mapping.Choice(facet="technique", category="Linear", quote=SENT),
                mapping.Choice(facet="Platform", category="ASIC" if first else "FPGA",
                               quote=SENT if first else "this sentence was invented by the model entirely"),
                mapping.Choice(facet="Platform", category="Quantum", quote=SENT)])
        return schema(answers=[mapping.Answer(rq=1, text="2 studies use linear units; 77 do not."), mapping.Answer(rq=9, text="x")])

    monkeypatch.setattr(mapping, "chat_model", model)
    quiet = lambda *a: None  # noqa: E731
    with pytest.raises(SystemExit, match="facets"):
        mapping.classify(con, "main", p, models, quiet)
    mapping.propose(con, tmp_path, "main", p, models, quiet)
    assert mapping.approve(con, tmp_path, "main")[0] == 1
    res = mapping.classify(con, "main", p, models, quiet)
    assert res["classified"] == 2 and res["answers_without_verified_quote"] == 1
    path = mapping.report(con, tmp_path, "main", p, models, quiet)
    text = unlinked(path.read_text())
    assert "| linear | 2 |" in text and "| unverified | 1 |" in text and "| ASIC | 1 |" in text and "Quantum" not in text
    assert "numbers 77 do not appear" in text and "not completed" in text and "### RQ9" not in text
    for svg in (path.parent / "figures").glob("*.svg"):
        ET.fromstring(svg.read_text())
    assert (path.parent / "figures" / "technique-x-platform.svg").exists()
    sample = answers.draw(con, tmp_path, "main", "classification", scheme.version(), p, {})
    table = list(csv.reader(sample.open()))
    csv.writer(sample.open("w", newline=""), delimiter=";").writerows(
        [table[0]] + [[r[0], r[1], "não" if n == 0 else "sim", *r[3:]] for n, r in enumerate(table[1:])])
    r = answers.check(con, tmp_path, "main", "classification", scheme.version(), p)
    assert r["errors"] == 1 and r["n"] == 4 and not r["passed"]
    with pytest.raises(SystemExit, match="reason"):
        (path.parent / "facets.json").write_text(scheme.model_copy(update={"facets": scheme.facets[:1], "crosses": []}).model_dump_json())
        mapping.approve(con, tmp_path, "main")


def test_slr_up_to_synthesis(tmp_path, monkeypatch):
    p = make()
    con, models = prepared(tmp_path, monkeypatch, p)
    quiet = lambda *a: None  # noqa: E731

    def model(name, system, user, schema, **kw):
        if schema is slr.Grades:
            return schema(grades=[slr.Grade(n=1, answer="yes", quote=SENT),
                                  slr.Grade(n=2, answer="yes" if name == "A" else "no", quote=SENT)])
        if schema is slr.Data:
            return schema(items=[slr.Datum(n=1, value="12.5%", quote=SENT), slr.Datum(n=2, value=None)])
        return schema(supported="yes")

    monkeypatch.setattr(slr, "chat_model", model)
    seen = []

    def forgetful(name, system, user, schema, **kw):  # the first answer comes incomplete
        out = model(name, system, user, schema, **kw)
        if schema is slr.Grades and not seen:
            seen.append(1)
            return schema(grades=out.grades[:1])
        return out

    monkeypatch.setattr(slr, "chat_model", forgetful)
    assert slr.quality(con, "main", p, models, quiet)["assessed"] == 2
    assert slr.scores(con, "main", p) == {1: 1.0, 2: 1.0}  # yes x no: no tie-break, the lower one counts
    res = slr.extract(con, "main", p, models, quiet)
    assert res["extracted"] == 2 and res["unconfirmed_values"] == 0
    with pytest.raises(SystemExit, match="sample"):
        slr.report(con, tmp_path, "main", p, {}, quiet)
    assert commands.next_step(con, tmp_path, "main").startswith("study snowball")

    def fake_model(name, system, user, schema, log=None, **kw):
        if schema is survey.Frame:
            return schema(title="Softmax: A Systematic Review", question="q")
        if schema is survey.Note:
            return schema(relevance="off_topic", technique="unit", findings=[{"claim": "c", "quote": SENT}])
        if schema is survey.Outline:
            assert "research questions" in user
            return schema(sections=[{"heading": "Units", "focus": "f", "papers": ["P1", "P2"]}])
        return schema(problems=[])

    prompts = []

    def fake_stream(name, messages, meta=None, **kw):
        system, user = messages[0]["content"], messages[1]["content"]
        prompts.append(user)
        if "comparative synthesis" in user:
            return "Overview [@P1].\n===\nSynthesis [@P1; @P2]."
        if "Answers to the research questions" in user:
            return "### RQ1\n\nUnits exist [@P2]."
        if "detailed discussion" in user:
            return "Discussion [@P1; @P2]."
        return "Text [@P1]." if "Abstract" not in user else "An abstract."

    monkeypatch.setattr(survey, "chat_model", fake_model)
    monkeypatch.setattr(survey, "chat_stream", fake_stream)
    monkeypatch.setattr(survey, "search_chunks", lambda *a, **k: [{"page": 1, "text": SENT}])
    monkeypatch.setattr(survey, "search_all", lambda *a, **k: [{"candidate_id": 1, "title": "t", "year": 2024, "page": 1, "text": SENT}])
    monkeypatch.setattr(survey, "index_candidate", lambda *a: 1)
    cfg = {"models": {"candidate": "A", "advisor": "C", "reviewer": "B"}}
    out = slr.report(con, tmp_path, "main", p, cfg, quiet, force=True)
    assert "No human verification" not in (tmp_path / "outputs" / "main" / "review.md").read_text()
    doc = (tmp_path / "outputs" / "main" / "review.md").read_text()
    assert out["references"] == 2 and out["core"] == 0 and out["related"] == 2 and out["off"] == 0
    for expected in ("Answers to the research questions", "Threats to validity", "### Study quality", "1/2", "yes/no",
                     "disagreed on 2 of 4 answers (2 between yes and no)", "### F1: energy reduction",
                     "No quantitative pooling", "Data extraction — Human verification sample: not completed"):
        assert expected in doc, expected
    assert "disagreed on 2 of 4" in doc.split("## Abstract")[1].split("\n## ")[0]  # computed sentence, in the abstract
    assert "Appendix B" not in doc and "included or undecided" not in doc and "flow.md" in doc
    assert "@P" not in doc and any("STUDY QUALITY" in x and "P1=1" in x for x in prompts)
    assert (tmp_path / "outputs" / "main" / "quality.csv").exists() and not (tmp_path / "outputs" / "review.md").exists()
    titles = []
    monkeypatch.setattr(survey, "chat_model", lambda name, system, user, schema, log=None, **kw: (
        schema(title="Softmax: A Systematic Review", question="q2") if schema is survey.Frame else fake_model(name, system, user, schema)))
    prompts.clear()
    con.execute("DELETE FROM survey")
    slr.report(con, tmp_path, "main", p.model_copy(update={"human_check": False}), cfg, titles.append)
    doc = (tmp_path / "outputs" / "main" / "review.md").read_text()
    assert doc.startswith("# Softmax: An Automated Review")
    assert "No human verification" in doc.split("## ")[0] and any("never call this work a systematic review" in x for x in prompts)


def test_sample_covers_new_articles(tmp_path):
    p = make(sample_min=100)
    con = connect(tmp_path / "x.db")
    row = [{"item": "Q1", "value": "yes", "verified": True}]
    for i in (1, 2):
        con.execute("INSERT INTO candidates(id,title) VALUES(?,?)", (i, f"t{i}"))
    answers.save(con, "main", "quality", "v", 1, "final", "m", row)
    path = answers.draw(con, tmp_path, "main", "quality", "v", p, {})
    table = list(csv.reader(path.open()))
    csv.writer(path.open("w", newline="")).writerows([table[0], [table[1][0], table[1][1], "sim", *table[1][3:]]])
    assert answers.check(con, tmp_path, "main", "quality", "v", p)["passed"]
    answers.save(con, "main", "quality", "v", 2, "final", "m", row)
    assert answers.result(con, "main", "quality", "v", p) is None
    with pytest.raises(SystemExit, match="sample quality"):
        answers.check(con, tmp_path, "main", "quality", "v", p)
    again = list(csv.reader(answers.draw(con, tmp_path, "main", "quality", "v", p, {}).open()))
    assert [r[0] for r in again[1:]] == ["2"]


def test_protocol_by_method(tmp_path):
    assert "quality" in " ".join(make(quality=[]).problems())
    assert not make(methods=["snowballing"], queries=[], research_questions=[]).problems()
    assert "database queries" in " ".join(make(queries=[], known_papers=[]).problems())
    assert ET.fromstring(charts.bubbles("a & b", ["<x>"], ["y"], {("<x>", "y"): 3})) is not None
