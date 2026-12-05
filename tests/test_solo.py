"""Project without a reviewer: one assessor, no tie-break, the Advisor checks quotes and the reports declare it."""
import pytest

from litsynth import accounts, backends, project
from litsynth.agents import survey
from litsynth.study import answers, estimate, protocol, replay, screen, slr, snowball

from test_methods import SENT, add_pdfs, make, screening, setup

SOLO = {"A": "A", "B": "none", "C": "C"}


def test_choice_at_creation_with_one_program(tmp_path):
    one = {"claude": "ok", "codex": "no-cli", "opencode": "no-cli"}
    models = accounts.choose_models(one)[0]
    assert models["reviewer"] == "none"  # two agents by default
    assert accounts.offer_third(one, models, lambda q: "")["reviewer"] == "none"
    assert accounts.offer_third(one, models, lambda q: "y", lambda s: None)["reviewer"] == "claude:haiku"
    two = one | {"codex": "ok"}
    pair = accounts.choose_models(two)[0]
    assert pair["reviewer"] != "none"
    accounts.offer_third(two, pair, lambda q: pytest.fail("with two programs there is no question"))
    root = project.init(tmp_path / "p", models=models | {"reviewer": "none"})
    cfg = project.load(root)
    assert cfg["models"]["reviewer"] == "none" and backends.checker(cfg["models"]) == cfg["models"]["advisor"]
    assert backends.checker({"B": "x", "C": "y"}) == "x" and backends.checker(SOLO) == "C"
    with pytest.raises(backends.BackendError, match="no reviewer"):
        backends.run("none", [{"role": "user", "content": "oi"}])


def test_screening_with_one_assessor_no_tie_break(tmp_path, monkeypatch):
    p = make(methods=["review"], human_check=False, queries=[{"source": "openalex", "query": '"softmax"'}])
    con = setup(tmp_path, p)
    for i in (2, 3):
        con.execute("INSERT INTO candidates(id,title,year,abstract,source) VALUES(?,?,2024,'a','x')", (i, f"Paper {i}"))
    asked = []

    def model(name, system, user, schema, **kw):
        asked.append(name)
        assert schema is screen.Votes
        return screen.Votes(votes=[screen.Vote(id=1, decision="include"), screen.Vote(id=2, decision="unsure", criterion="I1"),
                                   screen.Vote(id=3, decision="exclude", criterion="E1")])

    monkeypatch.setattr(screen, "chat_model", model)
    monkeypatch.setattr(screen, "runs", lambda *a: p.queries)
    monkeypatch.setattr(screen, "eligible", lambda *a: [dict(r) for r in con.execute("SELECT *, 'V' venue FROM candidates")])
    got = screen.screen(con, "main", p, "title", SOLO, lambda *a: None)
    d = screen.decisions(con, "main", "title", p.criteria_hash())
    assert asked == ["A"] and got["tie_breaks"] == 0 and got["pending"] == 0
    assert [d[i]["final"]["decision"] for i in (1, 2, 3)] == ["include", "include", "exclude"]
    assert all(set(x) == {"A", "final"} and x["final"]["model"] == screen.SINGLE for x in d.values())
    assert any("3 records were decided by a single model" in x for x in protocol.amendments(con, "main"))


def test_quality_with_one_assessor_and_advisor_check(tmp_path, monkeypatch):
    p = make(methods=["review"], human_check=False, queries=[{"source": "openalex", "query": '"softmax"'}])
    con = setup(tmp_path, p)
    rows = [dict(con.execute("SELECT * FROM candidates").fetchone())]
    monkeypatch.setattr(slr, "studies", lambda *a: rows)
    asked = []

    def model(name, system, user, schema, **kw):
        asked.append((name, schema.__name__))
        if schema is slr.Grades:
            return slr.Grades(grades=[slr.Grade(n=n, answer="no", reason="r") for n in range(1, len(p.quality) + 1)])
        if schema is slr.Data:
            return slr.Data(items=[slr.Datum(n=n, value="v", quote="seed abstract") for n in range(1, len(p.extraction) + 1)])
        return slr.Verdict(supported="yes")

    monkeypatch.setattr(slr, "chat_model", model)
    monkeypatch.setattr(answers, "verify", lambda *a: (True, 1))
    assert slr.quality(con, "main", p, SOLO, lambda *a: None)["assessed"] == 1
    slr.extract(con, "main", p, SOLO, lambda *a: None)
    assert {n for n, kind in asked if kind == "Grades"} == {"A"} and {n for n, kind in asked if kind == "Verdict"} == {"C"}
    v = slr.versions(p)["quality"]
    assert answers.load(con, "main", "quality", v) and not answers.load(con, "main", "quality", v, "B")
    assert "single model, without a second assessor, for 1 of 1" in slr.disagreement(con, "main", p, {1})
    assert any("Quality assessment: 1 studies" in x for x in protocol.amendments(con, "main"))


def test_estimate_without_second_vote():
    need = {"title": {"A": 10, "B": 10, "C": 1}, "quality": {"A": 5, "B": 5}, "writing": {"A": 3, "B": 2, "C": 1}}
    assert estimate.without_reviewer(need) == {"title": {"A": 10}, "quality": {"A": 5}, "writing": {"A": 3, "C": 3}}


def test_whole_review_without_reviewer_and_replay(tmp_path, monkeypatch):
    p = make(methods=["review"], human_check=False, queries=[{"source": "openalex", "query": '"softmax"'}], known_papers=[])
    con = setup(tmp_path, p)
    screening(monkeypatch)
    monkeypatch.setattr(screen, "runs", lambda *a: p.queries)
    run = con.execute("INSERT INTO query_runs(study,source,query,total,retrieved,complete,pilot) VALUES('main','openalex',?,1,1,1,0)",
                      (p.queries[0].query,)).lastrowid
    con.execute("INSERT INTO hits(run_id,candidate_id) VALUES(?,1)", (run,))
    quiet = lambda *a: None  # noqa: E731
    screen.screen(con, "main", p, "title", SOLO, quiet)
    add_pdfs(con, tmp_path, [1])
    screen.screen(con, "main", p, "fulltext", SOLO, quiet)
    called = []

    def graded(name, system, user, schema, **kw):
        called.append(name)
        if schema is slr.Grades:
            return slr.Grades(grades=[slr.Grade(n=n, answer="yes", quote=SENT) for n in range(1, len(p.quality) + 1)])
        if schema is slr.Data:
            return slr.Data(items=[slr.Datum(n=n, value="12.5%", quote=SENT) for n in range(1, len(p.extraction) + 1)])
        return slr.Verdict(supported="yes")

    def written(name, system, user, schema, log=None, **kw):
        called.append(name)
        if schema is survey.Frame:
            return schema(title="Softmax: An Automated Review", question="q")
        if schema is survey.Note:
            return schema(relevance="core", technique="unit", findings=[{"claim": "c", "quote": SENT}])
        if schema is survey.Outline:
            return schema(sections=[{"heading": "Units", "focus": "f", "papers": ["P1"]}])
        return schema(problems=[])

    def stream(name, messages, meta=None, **kw):
        called.append(name)
        user = messages[1]["content"]
        if "comparative synthesis" in user:
            return "Overview [@P1].\n===\nSynthesis [@P1]."
        if "Answers to the research questions" in user:
            return "### RQ1\n\nUnits exist [@P1]."
        return "Text [@P1]." if "Abstract" not in user else "An abstract."

    monkeypatch.setattr(slr, "chat_model", graded)
    monkeypatch.setattr(survey, "chat_model", written)
    monkeypatch.setattr(survey, "chat_stream", stream)
    monkeypatch.setattr(survey, "search_chunks", lambda *a, **k: [{"page": 1, "text": SENT}])
    monkeypatch.setattr(survey, "search_all", lambda *a, **k: [{"candidate_id": 1, "title": "t", "year": 2024, "page": 1, "text": SENT}])
    monkeypatch.setattr(survey, "index_candidate", lambda *a: 1)
    monkeypatch.setattr(snowball, "SOURCES", {})
    slr.quality(con, "main", p, SOLO, quiet)
    slr.extract(con, "main", p, SOLO, quiet)
    for k in ("ADVISOR_MODEL", "CANDIDATE_MODEL", "REVIEWER_MODEL"):
        monkeypatch.delenv(k, raising=False)
    slr.report(con, tmp_path, "main", p, {"models": {"candidate": "A", "advisor": "C", "reviewer": "none"}}, quiet, force=True)
    out = tmp_path / "outputs" / "main"
    doc, checklist = (out / "review.md").read_text(), (out / "prisma.md").read_text()
    assert set(called) <= {"A", "C"} and "there is no separate reviewer" in doc
    assert "a single model assessor, without a second assessment" in doc and "two independent model assessors" not in doc
    assert "single model, without a second assessor" in doc.split("## Abstract")[1].split("\n## ")[0]
    assert "One language model decided on each record" in checklist and "Two language models" not in checklist
    assert "One language model assessed each study" in checklist
    found = replay.Results()
    replay._decisions(type("S", (), {"con": con, "records": tmp_path})(), "main", found)
    assert not [r for r in found.rows if r[0] == "decisions" and r[1] == replay.DIFF and "final" in r[2]]
