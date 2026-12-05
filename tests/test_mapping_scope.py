"""Scope and reading mode of the mapping, and the comparison between abstract and full text."""
import json

import numpy as np
import pytest

from litsynth.study import commands, edit, estimate, excerpts, guide, mapping, protocol, refs

from test_methods import SENT
from test_record import _mapped

quiet = lambda s: None  # noqa: E731
BRIEF = "abstract of the unread study about lookup tables"


@pytest.fixture
def world(tmp_path, monkeypatch):
    p, con, models, _ = _mapped(tmp_path, monkeypatch)
    # accepted by the abstract, without PDF and without full-text decision
    run = con.execute("SELECT run_id FROM snow_links LIMIT 1").fetchone()[0]
    con.execute("INSERT INTO candidates(id,title,year,venue,abstract,authors,source,doi) VALUES(4,'Unread lookup study',2024,'W',?,"
                "'Lima C.','x','10.1/4')", (BRIEF,))
    con.execute("INSERT INTO snow_links VALUES(?,4)", (run,))
    con.execute("INSERT INTO decisions(study,phase,crit,candidate_id,role,model,decision) VALUES('main','title',?,4,'final',"
                "'acordo','include')", (p.criteria_hash(),))
    con.execute("INSERT INTO pdfs(candidate_id,status,source) VALUES(4,'error','x')")
    seen: list[str] = []

    def model(name, system, user, schema, **kw):
        if schema is mapping.Classification:
            seen.append(user)
            quote = BRIEF if "unread study" in user else SENT if "FULL TEXT" in user else "abstract of Second softmax unit paper"
            return schema(choices=[mapping.Choice(facet="Technique", category="linear" if "FULL TEXT" in user else "lookup",
                                                  quote=quote)])
        return schema(answers=[mapping.Answer(rq=1, text="Text.")])

    monkeypatch.setattr(mapping, "chat_model", model)
    return tmp_path, con, p, models, seen


def test_new_plans_read_the_abstract_and_older_saved_ones_keep_the_full_text():
    new = protocol.Protocol(methods=["mapping"], question="x")
    assert new.mapping_reading == "abstract"
    old = new.model_dump(exclude={"mapping_reading"})
    assert protocol.stored(json.dumps(old)).mapping_reading == "fulltext"
    assert protocol.stored(new.model_dump_json()).mapping_reading == "abstract"


def test_full_text_reading_keeps_the_unmarked_version(world):
    root, con, p, models, seen = world
    assert [r["id"] for r in mapping.mapped(con, "main", p)] == [1, 2]
    assert mapping.answer_version(con, "main", p) == mapping.scheme(con, "main").version()


def test_scope_all_includes_abstract_accepted_and_declares(world):
    root, con, p, models, seen = world
    wide = p.model_copy(update={"mapping_scope": "all"})
    assert [r["id"] for r in mapping.mapped(con, "main", wide)] == [1, 2, 4]
    mapping.classify(con, "main", wide, models, quiet)
    assert len(seen) == 1 and "FULL TEXT" not in seen[0]  # the two already done are reused
    text = mapping.report(con, root, "main", wide, models, quiet).read_text()
    assert "Mapped studies: 3" in text
    assert "2 were classified from the full text and 1 from title and abstract only" in text
    assert "1 of them were included by title and abstract only" in text


def test_abstract_reading_is_kept_apart_and_sends_no_text(world):
    root, con, p, models, seen = world
    short = p.model_copy(update={"mapping_reading": "abstract", "mapping_scope": "all"})
    mapping.classify(con, "main", short, models, quiet)
    assert len(seen) == 3 and not any("FULL TEXT" in x for x in seen)
    assert len(mapping.answers.load(con, "main", "classification", mapping.scheme(con, "main").version())) == 2  # intact
    text = mapping.report(con, root, "main", short, models, quiet).read_text()
    assert "All were classified from title and abstract only" in text and "titles and abstracts only" in text


def test_comparison_measures_per_facet(world):
    root, con, p, models, seen = world
    said: list[str] = []
    path = mapping.compare(con, root, "main", p, models, said.append)
    text = path.read_text()
    assert "(2 studies)" in text and "| Technique | 0% | 0% | 100% |" in text
    assert len(seen) == 2 and any("Technique: 0%" in x for x in said)
    mapping.compare(con, root, "main", p, models, quiet)
    assert len(seen) == 2  # does not spend again
    assert path.with_suffix(".html").is_file()


def test_broad_mapping_citations_use_batch_lists(world, monkeypatch):
    root, con, p, models, seen = world
    wide = p.model_copy(update={"mapping_scope": "all"})
    found = lambda rows: {r["id"]: {"refs": [] if r["id"] == 1 else [{"doi": "10.1/seed", "title": "Seed paper about softmax units",
                                                                        "year": 2023}]} for r in rows}  # noqa: E731
    monkeypatch.setattr(refs, "FETCH", {"semanticscholar": (found, 100)})
    mapping.classify(con, "main", wide, models, quiet)
    path = mapping.report(con, root, "main", wide, models, quiet)
    assert "2 citation links between 3 of the 3 mapped studies" in path.read_text()
    assert 'class="viz graph network"' in path.with_suffix(".html").read_text()


def test_change_by_set_asks_next_step_and_goes_to_limitations(world, monkeypatch):
    root, con, p, models, seen = world
    monkeypatch.setattr(guide.snowball, "frontier", lambda *a: [])  # no pending snowballing round
    protocol.folder(root, "main").joinpath("protocol.json").write_text(p.model_dump_json())
    edit.apply(con, root, "main", "human_check", "nao", "teste")
    edit.apply(con, root, "main", "alcance", "todos", "")
    edit.apply(con, root, "main", "leitura", "resumo", "")
    new = protocol.require(con, "main")
    assert (new.mapping_scope, new.mapping_reading) == ("all", "abstract") and new.criteria_hash() == p.criteria_hash()
    assert guide.state(con, root, "main") == ("classify", None)
    assert any("mapping scope or reading mode changed" in x for x in protocol.amendments(con, "main"))
    with pytest.raises(SystemExit):
        edit.apply(con, root, "main", "leitura", "metade", "")
    said: list[str] = []
    commands.run(con, root, {"models": {"candidate": "A", "reviewer": "B", "advisor": "C"}}, ["classify"], say=said.append)
    assert guide.state(con, root, "main") == ("map", None)


def test_estimate_counts_mapping_articles(world):
    root, con, p, models, seen = world
    short = p.model_copy(update={"mapping_scope": "all", "mapping_reading": "abstract"})
    volume, need, available = estimate._stage_need(con, "main", short, "mapping", estimate.SIZES, 0, None)
    assert available == 3 and volume.startswith("3 studies in the mapping (title and abstract)")
    assert need["classification"]["A"] == 3 * estimate.SIZES["abstract"]


def test_chosen_excerpts_keep_text_order_and_rest_is_omitted(world):
    root, con, p, models, seen = world
    vecs = np.eye(4, dtype=np.float32)
    texts = ["abertura " * 3, "ruido " * 3, "lookup tables " * 3, "mais ruido " * 3]
    for i, text in enumerate(texts):
        con.execute("INSERT INTO chunks(candidate_id,page,text,embedding,model) VALUES(1,1,?,?,'bge-m3')", (text, vecs[i].tobytes()))
    query = np.array([[0, 0, 1, 0]], dtype=np.float32)
    got = excerpts.pick(con, 1, query, budget=len(texts[0]) + len(texts[2]))
    assert got == "\n".join([texts[0], "[...]", texts[2]])
    assert excerpts.pick(con, 2, query) is None  # no indexed excerpts


def test_excerpt_reading_is_kept_apart_and_declared(world, monkeypatch):
    root, con, p, models, seen = world
    short = p.model_copy(update={"mapping_reading": "excerpts"})
    monkeypatch.setattr(excerpts, "selector", lambda con_, papers, scheme, say=print: lambda cid: "chosen passage " + SENT)
    mapping.classify(con, "main", short, models, quiet)
    assert len(seen) == 2 and all("EXCERPTS FROM THE FULL TEXT:\nchosen passage" in x for x in seen)
    assert mapping.answer_version(con, "main", short).endswith("-exc")
    assert len(mapping.answers.load(con, "main", "classification", mapping.scheme(con, "main").version())) == 2  # intact
    text = mapping.report(con, root, "main", short, models, quiet).read_text()
    assert "passages of the full text closest to each facet" in text and "read selected passages" in text


def test_estimate_shows_three_modes_side_by_side(world):
    root, con, p, models, seen = world
    lines = estimate.reading_options(con, root, "main", p.model_copy(update={"mapping_scope": "all"}), {"A": "claude:haiku",
                                     "B": "claude:haiku", "C": "claude:sonnet"})
    assert [x.split(":")[0].strip() for x in lines] == ["full text", "excerpts by embeddings", "title and abstract only"]
    assert sum("<- current" in x for x in lines) == 1 and "<- current" in lines[0]
    assert all("Claude" in x and "million" in x or "thousand" in x for x in lines)


def test_asks_how_to_read_before_mapping_and_saves_choice(world):
    root, con, p, models, seen = world
    said = []
    answers = iter(["x", "e", ""])  # "x" is not an option; "e" chooses the excerpts; then Enter
    g = guide.Guide(con, root, {"models": {"candidate": "claude:haiku", "reviewer": "claude:haiku", "advisor": "claude:sonnet"}},
                    ask=lambda prompt: next(answers), say=said.append)
    with pytest.raises(guide.Replan):
        g.gate("main", protocol.require(con, "main"), "facets", None)
    text = "\n".join(said)
    assert "How does the mapping read the articles?" in text and "excerpts by embeddings" in text and "I did not understand." in text
    assert protocol.require(con, "main").mapping_reading == "excerpts"
    assert any("mapping scope or reading mode changed" in x for x in protocol.amendments(con, "main"))
    # already decided: does not ask again
    g.gate("main", protocol.require(con, "main"), "facets", None)


def test_reading_accepts_portuguese_names():
    from litsynth.study.protocol import Protocol
    base = dict(methods=["mapping"], question="q", research_questions=["r"], inclusion=["i"], exclusion=["e"])
    for word, want in {"completo": "fulltext", "texto completo": "fulltext", "texto": "fulltext", "trechos": "excerpts", "resumo": "abstract"}.items():
        assert Protocol(**base, mapping_reading=word).mapping_reading == want


def test_asks_base_size_of_mapping_and_review(world):
    root, con, p, models, seen = world
    p = p.model_copy(update={"methods": ["review", "mapping"], "queries": [protocol.Query(source="arxiv", query="abs:x")]})  # with both methods, each base is chosen apart
    protocol.folder(root, "main").joinpath("protocol.json").write_text(p.model_dump_json(indent=2))
    protocol.approve(con, root, "main", "teste: os dois métodos")
    said = []
    answers = iter(["a", ""])
    cfg = {"models": {"candidate": "claude:haiku", "reviewer": "claude:haiku", "advisor": "claude:sonnet"}}
    g = guide.Guide(con, root, cfg, ask=lambda prompt: (said.append(prompt), next(answers))[1], say=said.append)
    p = protocol.require(con, "main")
    with pytest.raises(guide.Replan):
        g.gate("main", p, "facets", None)
    text = "\n".join(said)
    assert "Mapping base:" in text and "map all the accepted ones" in text and "a number" not in text
    assert protocol.require(con, "main").mapping_scope == "all"
    # review: asks the size (number) and shows the base
    said.clear()
    answers = iter([""])
    g2 = guide.Guide(con, root, cfg, ask=lambda prompt: (said.append(prompt), next(answers))[1], say=said.append)
    g2.gate("main", protocol.require(con, "main"), "quality", None)
    text = "\n".join(said)
    assert "Review base:" in text and "a number" in text
