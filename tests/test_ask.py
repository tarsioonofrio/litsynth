"""/ask: search by embeddings, checked quotes and what each model may see."""
import pymupdf
import pytest

from litsynth import chat, index
from litsynth.study import ask, screen

from test_methods import SENT, make, prepared

WORDS = ("softmax", "latency", "unrelated", "seed")


def fake_embed(texts, batch=32):
    return [[float(t.lower().count(w)) + 0.01 for w in WORDS] for t in texts]


@pytest.fixture
def world(tmp_path, monkeypatch):
    p = make()
    con, _ = prepared(tmp_path, monkeypatch, p)
    for i in (1, 2):  # the example PDFs have a single sentence, too short to become an excerpt
        d = pymupdf.open()
        page = d.new_page()
        page.insert_text((40, 60), SENT)
        page.insert_text((40, 80), "The latency of the softmax unit was measured in simulation.")
        d.save(tmp_path / f"{i}.pdf")
    monkeypatch.setattr(ask, "embed", fake_embed)
    monkeypatch.setattr(index, "embed", fake_embed)
    sent: dict = {}

    def model(name, system, user, schema, **kw):
        sent[schema.__name__] = (name, user)
        if schema is ask.Guidance:
            return schema(queries=["softmax latency"], cautions=["compare same node"])
        if schema is ask.Verdicts:
            return schema(verdicts=[{"n": 1, "supported": False, "reason": "fala de outra coisa"}])
        label = next(line[1:line.index("]")] for line in user.split("\n") if line.startswith("[A"))
        return schema(claims=[{"text": "Há um resultado.", "support": [{"excerpt": label, "quote": SENT}]},
                              {"text": "Inventado.", "support": [{"excerpt": label, "quote": "this sentence is not in any paper"}]}],
                      not_answered="energia")

    monkeypatch.setattr(ask, "chat_model", model)
    cfg = {"models": {"advisor": "ADV", "candidate": "CAND", "reviewer": "REV"}}
    return tmp_path, con, cfg, sent


def test_answers_with_checked_quote_and_marks_the_invented_one(world):
    root, con, cfg, sent = world
    said: list[str] = []
    text = ask.ask(con, root, cfg, "What is the latency of softmax?", say=said.append)
    assert "1. Há um resultado. [A1]" in text and f"“{SENT}”" in text
    assert "2. Inventado. [NOT CHECKED]" in text and "this sentence is not in any paper" not in text
    assert "The excerpts do not answer: energia" in text and "https://doi.org/10." in text
    assert sent["Guidance"][0] == "ADV" and sent["Reply"][0] == "CAND" and "Verdicts" not in sent
    assert SENT not in sent["Guidance"][1]  # the Advisor does not see the article text
    assert "CAUTIONS: compare same node" in sent["Reply"][1]
    assert any("indexing the text of 2 articles" in s for s in said)
    assert con.execute("SELECT count(*) FROM chat").fetchone()[0] == 0  # outside the Advisor history
    assert con.execute("SELECT count(*) FROM asks").fetchone()[0] == 1


def test_second_question_uses_index_and_only_candidate_sees_previous_answer(world):
    root, con, cfg, sent = world
    ask.ask(con, root, cfg, "softmax?", say=lambda s: None)
    said: list[str] = []
    text = ask.ask(con, root, cfg, "and the latency?", check=True, say=said.append)
    assert not any("indexing" in s for s in said)
    assert "Há um resultado" in sent["Reply"][1] and "Há um resultado" not in sent["Guidance"][1]
    assert "softmax?" in sent["Guidance"][1]
    assert sent["Verdicts"][0] == "REV" and "DOES NOT SUPPORT (fala de outra coisa)" in text
    ask.ask(con, root, cfg, "new topic", new=True, say=lambda s: None)
    assert "PREVIOUS CONVERSATION" not in sent["Reply"][1]


def test_abstracts_only_point_to_articles_outside_the_answer(world):
    root, con, cfg, sent = world
    p = make()
    excluded = [r for r in screen.eligible(con, "main", "title", p) if r["title"] == "Unrelated application"]
    assert excluded
    text = ask.ask(con, root, cfg, "unrelated application", say=lambda s: None)
    assert "These also seem to deal with it" in text and "Unrelated application. https://doi.org/10.1/3 [excluded" in text
    assert "abstract of Unrelated" not in sent["Reply"][1]


def test_warns_without_full_text(world):
    root, con, cfg, _ = world
    con.execute("DELETE FROM pdfs")
    with pytest.raises(SystemExit, match="full text"):
        ask.ask(con, root, cfg, "x?", say=lambda s: None)


def test_quote_tolerates_hyphenation_and_requires_length():
    assert ask.found("an accelerator for transformers", "We propose an acceler- ator for transformers.")
    assert not ask.found("short", "short text") and not ask.found("a sentence that was never written", "other text")


def test_chat_question_goes_as_written(tmp_path, monkeypatch):
    got = []
    monkeypatch.setattr(ask, "ask", lambda con, root, cfg, q, study, check, new: got.append((q, study, check, new)))

    class C:
        con = root = cfg = None
        failed = False

    chat._handle(C(), "/ask --check --study s2 what's the \"best\" design?")
    chat._handle(C(), "/ask is --check a word here?")
    assert got == [('what\'s the "best" design?', "s2", True, False), ("is --check a word here?", "main", False, False)]
