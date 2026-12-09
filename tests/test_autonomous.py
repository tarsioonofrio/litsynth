"""Autonomous /auto: little information, the plan, the start of each stage and the report, without article-by-article checking."""
from litsynth.agents import survey
from litsynth.study import guide, mapping, overview, protocol, recovery, screen, search, slr, snowball

from test_guide import CFG, world
from test_methods import SENT, make, setup


def test_from_plan_to_report_with_one_confirmation(tmp_path, monkeypatch):
    p = make(methods=["mapping", "snowballing"], human_check=False)
    world(tmp_path, monkeypatch, p)
    con = setup(tmp_path, p)
    con.execute("DELETE FROM protocols")
    menus, said = [], []

    def ask(prompt):
        menus.append(prompt)
        if "[a] start" in prompt:
            return "a"
        # besides the plan, only the start of the stages and the result of each finished study
        assert "Enter to start" in prompt or "Where to go?" in prompt, prompt
        return ""

    guide.run(con, tmp_path, CFG, ask=ask, say=said.append)
    text = "\n".join(said)
    assert "[a] start" in menus[0] and "[c] I want to check samples" in menus[0]
    starts = [x for x in said if x.startswith("\nBefore starting")]
    # this study starts from the start set only: there is no database stage
    results = [x for x in menus if "Where to go?" in x]
    assert results and "=== Snowballing finished ===" in text
    assert len(starts) == len(menus) - 1 - len(results) and "the snowballing" in starts[0] and "the mapping" in starts[-1]
    assert any("the snowballing (round 1)" in x for x in starts) and "Estimate for the snowballing:" in text
    combined = (tmp_path / "outputs" / "main" / "report.md").read_text()
    assert [x for x in combined.splitlines() if x.startswith("## ")] == [
        "## 1. Snowballing {#snowballing}", "## 2. Mapping study {#mapping-study}"]
    assert "### Mapped studies" in combined and 'id="snowballing"' in (tmp_path / "outputs" / "main" / "report.html").read_text()
    assert guide.state(con, tmp_path, "main") == ("done", None), text[-1500:]
    assert "without asking you to check" in text and "No human verification" in text and "I need you" not in text
    assert not con.execute("SELECT 1 FROM samples").fetchone() and not con.execute("SELECT 1 FROM checks").fetchone()
    report = (tmp_path / "outputs" / "main" / "mapping.md").read_text()
    flow = (tmp_path / "outputs" / "main" / "flow.md").read_text()
    for doc in (report, flow):
        assert "No human verification" in doc and "random sample" not in doc and "Human verification sample" not in doc
    assert report.startswith("# Automated mapping")


def test_broad_search_is_fixed_without_asking(tmp_path, monkeypatch):
    p = make(methods=["mapping"], human_check=False, max_per_query=5,
             queries=[{"source": "arxiv", "query": "abs:softmax"}])
    con = setup(tmp_path, p)
    narrow = "abs:softmax AND abs:fpga"

    def page(query, pos):
        total = 3 if query == narrow else 900
        return [{"title": f"{query} {i}", "year": 2024, "source": "arxiv"} for i in range(3)], total, None

    monkeypatch.setattr(search, "PAGES", {"arxiv": page})
    monkeypatch.setattr(recovery, "chat_model", lambda *a, **k: recovery.Advice(diagnosis="ampla", new_query=narrow))
    g = guide.Guide(con, tmp_path, CFG, ask=lambda prompt: 1 / 0, say=lambda s: None)
    g.search("main", protocol.require(con, "main"))
    g.search("main", protocol.require(con, "main"))
    now = protocol.require(con, "main")
    assert now.queries[0].query == narrow and "automatic fix of the search" in protocol.render(con, "main")
    assert len(search.runs(con, "main", now)) == 1


def test_only_safe_automatic_fixes():
    options = [("usar a consulta sugerida", {"q": 1}), ("modo piloto", {"pilot": 25}), ("retirar esta consulta", {"x": 1}),
               ("seguir sem a base scopus", {"y": 1})]
    assert guide.Guide.automatic_fix("too_many", True, options) == options[0]
    assert guide.Guide.automatic_fix("auth", False, options) is None  # only the person chooses to drop a database because of an access failure
    assert guide.Guide.automatic_fix("too_many", False, options[1:]) is None  # does not become a pilot nor raise a limit by itself
    assert guide.Guide.automatic_fix("network", False, options[1:]) is None


def test_little_information_at_the_start(tmp_path, monkeypatch):
    seen = {}

    def propose(root, study, methods, request, model, log=None, previous=None, **kw):
        seen.update(methods=methods, request=request)

    monkeypatch.setattr(protocol, "propose", propose)
    replies = iter(["softmax em hardware, só de 2024 em diante"])
    guide.Guide(None, tmp_path, CFG, ask=lambda p: next(replies), say=lambda s: None).new("main")
    assert seen["methods"] is None and "só de 2024 em diante" in seen["request"]
    assert (tmp_path / "outputs" / "main" / "request.txt").read_text().startswith("USER: softmax")


def test_unchecked_slr_declares_it_and_does_not_call_itself_systematic(tmp_path, monkeypatch):
    from test_methods import prepared

    p = make(methods=["review"], human_check=False, known_papers=["Seed paper about softmax units"])
    con, models = prepared(tmp_path, monkeypatch, make())
    changed = p.model_copy(update={"methods": ["review", "snowballing"]})
    method, tables, threats, _ = slr.sections(con, "main", changed, slr.studies(con, "main", changed))
    assert "This automated review follows the steps" in method and "systematic literature review follows a protocol" not in method
    assert "No human verification" in threats and "random samples" not in threats


def test_seeds_come_from_the_text_and_nothing_is_invented(tmp_path, monkeypatch):
    text = ("USER: softmax em hardware. Não podem faltar:\n- Efficient Attention: Attention with Linear Complex-\nities (2021)\n"
            "- https://arxiv.org/abs/2009.14794v4\n- doi 10.1145/ABC.123\nASSISTANT: talvez Paper Que O Advisor Sugeriu Sozinho")
    wanted = ["Efficient Attention: Attention with Linear Complexities", "arXiv:2009.14794", "10.1145/abc.123"]
    invented = ["Paper Que O Advisor Sugeriu Sozinho", "arXiv:1706.03762", "10.9999/nada", "attention"]
    monkeypatch.setattr(protocol, "chat_model", lambda *a, **k: make(methods=["mapping"], known_papers=wanted + invented))
    path = protocol.propose(tmp_path, "main", ["mapping"], text, "m")
    assert protocol.Protocol.model_validate_json(path.read_text()).known_papers == wanted


def test_seeds_enter_even_without_snowballing(tmp_path, monkeypatch):
    p = make(methods=["mapping"], human_check=False, known_papers=["arXiv:2009.14794"],
             queries=[{"source": "arxiv", "query": "abs:softmax"}])
    con = setup(tmp_path, p)
    con.execute("INSERT INTO candidates(id,title,arxiv_id,year) VALUES(7,'Rethinking Attention with Performers','2009.14794v4',2020)")
    monkeypatch.setattr(search, "PAGES", {"arxiv": lambda q, pos: ([{"title": "Other", "year": 2024, "source": "arxiv"}], 1, None)})
    search.run_queries(con, tmp_path / "c", "main", p, lambda s: None)
    assert guide.state(con, tmp_path, "main") == ("start_set", None)
    assert snowball.start_set(con, "main", p, lambda s: None) == 0
    assert 7 in [r["id"] for r in search.records(con, "main", p)] and guide.state(con, tmp_path, "main") == ("screen", "title")
    assert search.known_found(con, "main", p) == [("arXiv:2009.14794", False)]  # the query did not find it, and that is said
    con.execute("INSERT INTO snow_runs(study,iteration,parent_id,direction,source,found,complete,note) VALUES('main',1,7,'forward','x',1,1,'')")
    con.execute("INSERT INTO snow_links VALUES(last_insert_rowid(), 99)")
    assert 99 not in [r["id"] for r in search.records(con, "main", p)]


def test_pausing_before_a_stage_spends_nothing_and_asks_again(tmp_path, monkeypatch):
    p = make(methods=["mapping"], human_check=False, queries=[{"source": "arxiv", "query": "abs:softmax"}])
    con = setup(tmp_path, p)
    monkeypatch.setattr(search, "count", lambda q: 120)
    asked, said = [], []

    def ask(prompt):
        asked.append(prompt)
        return "p"

    for _ in range(2):
        guide.run(con, tmp_path, CFG, ask=ask, say=said.append)
    assert len(asked) == 2 and all("Enter to start" in a for a in asked) and said[-1] == guide.RESUME
    assert not con.execute("SELECT 1 FROM decisions").fetchone() and not con.execute("SELECT 1 FROM query_runs").fetchone()
    assert "Estimate for the database search: up to 120 records" in "\n".join(said)
    monkeypatch.setattr(search, "PAGES", {"arxiv": lambda q, pos: ([{"title": "A", "year": 2024, "source": "arxiv"}], 1, None)})
    search.run_queries(con, tmp_path / "c", "main", p, lambda s: None)
    doc = overview.build(con, tmp_path, "main", p).read_text()
    assert "## 1. Database search" in doc and "| arxiv | `abs:softmax` | 1 |" in doc and "| Unique records | 1 |" in doc


def test_review_has_its_own_section_and_estimate(tmp_path, monkeypatch):
    from litsynth.study import estimate
    from test_methods import prepared

    con, models = prepared(tmp_path, monkeypatch, make())
    p = protocol.require(con, "main")
    text = "\n".join(estimate.stage(con, tmp_path, "main", p, {"A": "claude:haiku", "B": "codex:x", "C": "claude:sonnet"}, "review"))
    assert "the systematic review" in text and "5 h" in text and "Codex: not measured" in text and "quality" in text
    assert "classificação" not in text
    both = p.model_copy(update={"methods": ["mapping", "review"]})
    doc = overview.build(con, tmp_path, "main", both).read_text()
    assert "## 1. Mapping study" in doc and "## 2. Systematic review" in doc and overview.PENDING in doc


def _answers(*first):
    """Answers the stops in order; whatever was not foreseen pauses."""
    replies, asked = iter(first), []

    def ask(prompt):
        asked.append(prompt)
        return next(replies, "p")

    return ask, asked


def test_limiting_before_the_search_recounts_and_saves_in_the_protocol(tmp_path, monkeypatch):
    p = make(methods=["mapping"], human_check=False, queries=[{"source": "arxiv", "query": "abs:softmax"}])
    con = setup(tmp_path, p)
    monkeypatch.setattr(search, "count", lambda q: 2000)
    monkeypatch.setattr(search, "PAGES", {"arxiv": lambda q, pos: ([{"title": "A", "year": 2024, "source": "arxiv"}], 1, None)})
    monkeypatch.setattr(search, "fill_abstracts", lambda *a: None)
    ask, asked = _answers("muitos", "50", "")
    said = []
    cfg = {**CFG, "models": {"candidate": "claude:haiku", "reviewer": "claude:haiku", "advisor": "claude:sonnet"}}
    guide.run(con, tmp_path, cfg, ask=ask, say=said.append)
    text = "\n".join(said)
    assert "I did not understand." in text and "at most 50" in text and "all (~640)" in text and "This step with another number" in text
    assert "a number to limit" in asked[0] and "Enter to start with at most 50 articles" in asked[2]
    now = protocol.require(con, "main")
    assert now.selection_limit == 50 and "Set before screening" in protocol.render(con, "main")
    # once the limit is confirmed, the search is not asked again
    assert sum(x.startswith("\nBefore starting the database search") for x in said) == 1


def test_limiting_with_screened_records_opens_the_selection(tmp_path, monkeypatch):
    from test_methods import prepared

    con, models = prepared(tmp_path, monkeypatch, make(human_check=False))
    p = protocol.require(con, "main")
    chosen = []
    monkeypatch.setattr(guide.Guide, "select", lambda self, study, q, wanted=0: chosen.append(wanted))
    ask, asked = _answers("1", "")
    g = guide.Guide(con, tmp_path, CFG, ask=ask, say=lambda s: None)
    try:
        g.gate("main", p, "quality", None)
        raise AssertionError("should recompute the step")
    except guide.Replan:
        pass
    assert chosen == [1] and len(asked) == 2
    ask, asked = _answers("7", "")  # in abstract screening there is no quantity to choose
    g = guide.Guide(con, tmp_path, CFG, ask=ask, say=lambda s: None)
    try:
        g.gate("main", p, "screen", "title")
    except guide.Pause:
        pass
    assert "um número" not in asked[0] and chosen == [1]
