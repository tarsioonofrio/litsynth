"""/auto: one command conducts the whole study, pauses, resumes and asks only for the decisions."""
import json

import pytest

from litsynth.study import advice, answers, guide, mapping, protocol, recovery, screen, search, slr, snowball

from test_methods import SENT, add_pdfs, make, screening, setup


class User:
    """Answers by the kind of question; `stop_at` simulates a pause at the n-th check."""

    def __init__(self, stop_at=None, wrong=False):
        self.asked, self.stop_at, self.wrong, self.samples = [], stop_at, wrong, 0

    def __call__(self, prompt):
        assert len(self.asked) < 200, "the guide is repeating the same question"
        self.asked.append(prompt)
        if "article be included" in prompt or "answer correct" in prompt:
            self.samples += 1
            if self.samples == self.stop_at:
                return "p"
            return "n" if self.wrong else "s"
        if "FAILED" in prompt or "What to do" in prompt:
            return "c"
        if prompt.startswith(("What do I do with this plan", "What do I do with this classification")):
            return "a"
        if "PDFs did not come" in prompt:
            return "c"
        return ""


CFG = {"models": {"candidate": "A", "reviewer": "B", "advisor": "C"}}


def world(tmp_path, monkeypatch, p):
    screening(monkeypatch)
    monkeypatch.setattr(search, "count", lambda q: 3)
    monkeypatch.setattr(search, "PAGES", {s: (lambda query, pos: ([], 0, None)) for s in ("scopus", "openalex", "arxiv")})
    monkeypatch.setattr(search, "ABSTRACT_SOURCES", ())
    monkeypatch.setattr(snowball, "SOURCES", {"a": lambda *a: [], "b": lambda *a: []})

    def fake_fetch(con, root, cfg, study, p, say=print):
        add_pdfs(con, root, [1])
        return {"missing": 0}

    from litsynth.study import commands
    monkeypatch.setattr(commands, "fetch_included", fake_fetch)
    scheme = mapping.Scheme(facets=[mapping.Facet(name="Technique", categories=["lookup", "linear"])])

    def mapper(name, system, user, schema, **kw):
        if schema is mapping.KeywordBatch:
            return schema(papers=[mapping.Keywords(id=1, keywords=["softmax"])])
        if schema is mapping.Scheme:
            return scheme
        if schema is mapping.Classification:
            return schema(choices=[mapping.Choice(facet="Technique", category="linear", quote=SENT)])
        return schema(answers=[])

    monkeypatch.setattr(mapping, "chat_model", mapper)


def test_one_command_from_protocol_to_report(tmp_path, monkeypatch):
    p = make(methods=["mapping", "snowballing"])
    world(tmp_path, monkeypatch, p)
    con = setup(tmp_path, p)
    con.execute("DELETE FROM protocols")  # still to be approved
    cfg = CFG
    said: list[str] = []
    first = User(stop_at=1)
    guide.run(con, tmp_path, cfg, ask=first, say=said.append)
    assert said[-1] == guide.RESUME and guide.state(con, tmp_path, "main") == ("sample", "title")
    assert protocol.latest(con, "main")[0] == 1
    user = User()
    guide.run(con, tmp_path, cfg, ask=user, say=said.append)
    assert "finished" in said[-1], said[-8:]
    assert guide.state(con, tmp_path, "main") == ("done", None)
    assert (tmp_path / "outputs" / "main" / "mapping.md").exists() and (tmp_path / "outputs" / "main" / "flow.md").exists()
    assert user.samples >= 3 and not list((tmp_path / "outputs" / "main").glob("sample_*.csv"))
    n = len(user.asked)
    guide.run(con, tmp_path, cfg, ask=user, say=said.append)
    assert len(user.asked) == n  # finished: asks nothing else


def test_failed_sample_may_proceed_and_is_recorded(tmp_path, monkeypatch):
    p = make(methods=["mapping", "snowballing"])
    world(tmp_path, monkeypatch, p)
    con = setup(tmp_path, p)
    said: list[str] = []
    guide.run(con, tmp_path, CFG, ask=User(wrong=True), say=said.append)
    assert guide.state(con, tmp_path, "main") == ("done", None), said[-8:]
    assert guide.forced(con, "main") and "FAILED" in (tmp_path / "outputs" / "main" / "flow.md").read_text()


def test_new_study_and_stage_that_does_not_advance(tmp_path, monkeypatch):
    p = make(methods=["mapping", "snowballing"])
    world(tmp_path, monkeypatch, p)
    con = setup(tmp_path, p)
    con.execute("DELETE FROM protocols")
    (tmp_path / "outputs" / "main" / "protocol.json").unlink()
    seen = {}

    def propose(root, study, methods, request, model, log=None, previous=None, **kw):
        seen.update(methods=methods, request=request)
        path = protocol.folder(root, study) / "protocol.json"
        path.write_text(p.model_dump_json())
        return path

    monkeypatch.setattr(protocol, "propose", propose)

    def broken(*a, **k):
        raise RuntimeError("modelo fora do ar")

    monkeypatch.setattr(screen, "chat_model", broken)
    monkeypatch.setattr(recovery, "chat_model", broken)
    # request, approval, start of the search (estimate), screening confirmation, pause on failure
    replies = iter(["minha pergunta; não pode faltar: Seed paper about softmax units", "a", "", "", "p"])
    said: list[str] = []
    guide.run(con, tmp_path, CFG, ask=lambda prompt: next(replies), say=said.append)
    assert seen["methods"] is None and "não pode faltar: Seed paper" in seen["request"]
    text = "\n".join(said)
    assert "trying again once" in text and "did not finish" in text and said[-1] == guide.RESUME


def test_protocol_change_asks_reason(tmp_path, monkeypatch):
    p = make(methods=["mapping", "snowballing"])
    world(tmp_path, monkeypatch, p)
    con = setup(tmp_path, p)
    changed = p.model_copy(update={"exclusion": ["Other."]})
    (tmp_path / "outputs" / "main" / "protocol.json").write_text(changed.model_dump_json())
    assert guide.state(con, tmp_path, "main") == ("approve", "changed")
    replies = iter(["a", "piloto", "p"])
    guide.run(con, tmp_path, CFG, ask=lambda prompt: next(replies), say=lambda s: None)
    assert protocol.latest(con, "main")[0] == 2


def _many(tmp_path, monkeypatch, **kw):
    """Study screened by title with more articles than the protocol limit."""
    p = make(methods=["mapping"], known_papers=[], human_check=False, checkpoint=2,
             queries=[{"source": "openalex", "query": '"softmax"'}], **kw)
    world(tmp_path, monkeypatch, p)
    con = setup(tmp_path, p)
    con.execute("INSERT INTO query_runs(study,source,query,total,retrieved,complete,pilot) VALUES('main',?,?,4,4,1,0)",
                (p.queries[0].source, p.queries[0].query))
    run = con.execute("SELECT max(id) FROM query_runs").fetchone()[0]
    for i, year in ((1, 2023), (2, 2024), (3, 2025), (4, 2026)):
        if i > 1:
            con.execute("INSERT INTO candidates(id,title,year,abstract,source) VALUES(?,?,?,'a','x')", (i, f"Paper {i} on softmax", year))
        con.execute("INSERT INTO hits(run_id,candidate_id) VALUES(?,?)", (run, i))
    for q in p.queries[1:]:
        con.execute("INSERT INTO query_runs(study,source,query,total,retrieved,complete,pilot) VALUES('main',?,?,0,0,1,0)",
                    (q.source, q.query))
    con.commit()
    screen.screen(con, "main", p, "title", {"A": "A", "B": "B", "C": "C"}, lambda *a: None)
    return p, con


def test_large_volume_stops_and_cuts_by_year_without_rescreening(tmp_path, monkeypatch):
    p, con = _many(tmp_path, monkeypatch)
    assert guide.state(con, tmp_path, "main") == ("checkpoint", "4")
    said: list[str] = []

    def nobody(prompt):
        if "Where to go?" in prompt:  # the search result comes first; goes on to the volume stop
            return ""
        raise EOFError

    guide.run(con, tmp_path, CFG, ask=nobody, say=said.append)  # nobody to answer: pauses, does not go on
    assert said[-1] == guide.RESUME and not con.execute("SELECT 1 FROM pdfs").fetchone()
    assert any("from 2025 on: 2" in x for x in said) and any("What is missing" in x for x in said)
    replies = iter(["a", "2025"])
    g = guide.Guide(con, tmp_path, CFG, ask=lambda prompt: next(replies), say=said.append)
    g.step("main", *guide.state(con, tmp_path, "main"))
    version, new = protocol.latest(con, "main")
    assert version == 2 and new.year_from == 2025 and new.criteria_hash() == p.criteria_hash()
    reason = con.execute("SELECT reason FROM protocols WHERE version=2").fetchone()[0]
    assert reason.startswith(protocol.POST_HOC) and "from 2025" in reason
    assert [r["id"] for r in screen.included(con, "main", new)[0]] == [3, 4]
    assert guide.state(con, tmp_path, "main") == ("fetch", None)


def test_accepted_volume_not_asked_again_and_new_criterion_returns_to_approval(tmp_path, monkeypatch):
    p, con = _many(tmp_path, monkeypatch)
    g = guide.Guide(con, tmp_path, CFG, ask=lambda prompt: "s", say=lambda *a: None)
    g.step("main", "checkpoint", "4")
    assert guide.state(con, tmp_path, "main") == ("fetch", None)
    con.execute("DELETE FROM meta WHERE key LIKE 'checkpoint:%'")
    assert guide.state(con, tmp_path, "main")[0] == "checkpoint"

    def propose(root, study, methods, request, model, log=None, previous=None, **kw):
        path = protocol.folder(root, study) / "protocol.json"
        path.write_text(previous.model_copy(update={"exclusion": ["Training only.", "Not about large language models."],
                                                    "checkpoint": 200}).model_dump_json())
        return path

    monkeypatch.setattr(protocol, "propose", propose)
    g = guide.Guide(con, tmp_path, CFG, ask=lambda prompt: "só modelos de linguagem", say=lambda *a: None)
    g.step("main", "checkpoint", "4")
    assert guide.state(con, tmp_path, "main") == ("approve", "changed") and g.changes[-1].startswith(protocol.POST_HOC)
    draft = json.loads((tmp_path / "outputs" / "main" / "protocol.json").read_text())
    assert draft["checkpoint"] == 2  # the Advisor adjustment does not touch the limits
    assert guide.oversize(con, "main", p.model_copy(update={"checkpoint": 0})) is None


def test_advisor_recommends_writing_size_and_person_decides(tmp_path, monkeypatch):
    p, con = _many(tmp_path, monkeypatch)
    p = p.model_copy(update={"methods": ["review"]})
    (tmp_path / "outputs" / "main" / "protocol.json").write_text(p.model_dump_json())
    protocol.approve(con, tmp_path, "main", "slr")
    monkeypatch.setattr(guide, "ASK_SIZE", 2)
    assert guide.unsized(con, "main", p) == 4
    seen = {}

    def advisor(name, system, user, schema, **kw):
        seen.update(name=name, user=user)
        return schema(studies=2, reason="Duas famílias bastam; perde-se detalhe das demais.")

    monkeypatch.setattr(advice, "chat_model", advisor)
    said: list[str] = []
    g = guide.Guide(con, tmp_path, CFG, ask=lambda prompt: "p", say=said.append)
    with pytest.raises(guide.Pause):
        g.step("main", "size", "4")
    assert protocol.require(con, "main").deep_limit == 60 and any("Advisor recommends 2" in x for x in said)
    assert seen["name"] == "C" and "Included studies: 4" in seen["user"] and "Paper 2" not in seen["user"]
    guide.Guide(con, tmp_path, CFG, ask=lambda prompt: "", say=said.append).step("main", "size", "4")
    new = protocol.require(con, "main")
    assert new.deep_limit == 2 and guide.unsized(con, "main", new) is None

    def offline(*a, **k):
        raise RuntimeError("sem cota")

    monkeypatch.setattr(advice, "chat_model", offline)
    con.execute("DELETE FROM meta WHERE key LIKE 'size:%'")
    replies = iter(["muitos", "0"])
    guide.Guide(con, tmp_path, CFG, ask=lambda prompt: next(replies), say=said.append).step("main", "size", "4")
    assert protocol.require(con, "main").deep_limit == 0 and any("did not answer" in x for x in said)
