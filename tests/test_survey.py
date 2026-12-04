"""Revisão completa com modelos falsos: citações, conferência, montagem e retomada."""
import json
import re

import pymupdf

from litsynth.agents import survey
from litsynth.db import connect
from litsynth.task import Task

SENT = "Our separable kernel reaches 12.5% lower perplexity on the frozen model."


def test_citacoes_e_numeros():
    text, bad = survey.clean_citations("A [P1, P2]. B [@P9] . C [@P1; @P9].", {"P1", "P2"})
    assert text == "A [@P1; @P2]. B. C [@P1]." and bad == ["P9", "P9"]
    out, order = survey.number_citations("x [@P7] y [@P3; @P7]")
    assert out == "x [1] y [1, 2]" and order == ["P7", "P3"]
    assert survey.unsupported_numbers("gain of 12.5% and 3× on 7 layers [@P1]", "we report 12.5 % speedup") == ["3"]
    assert survey.unsupported_numbers("at 1.5 GHz", "runs at 11.5 GHz") == ["1.5"]


def test_formulas_e_celulas():
    assert survey.dollar_math("a \\(x^2\\) b".replace("\\\\", "\\")) == "a $x^2$ b"
    assert survey.dollar_math(r"\[" + "\ny\n" + r"\]") == "$$\ny\n$$"
    assert survey._cell("um dois três quatro", 12) == "um dois …"


def test_referencias_removidas_do_texto():
    pages = ["intro " * 200, "body\nReferences\n[1] Someone", "Appendix A\nproof"]
    t = survey.body_text(pages)
    assert "Someone" not in t and "proof" in t


def test_revisao_de_ponta_a_ponta(tmp_path, monkeypatch):
    con = connect(tmp_path / "x.db")
    for i, title in enumerate(["Separable kernels for attention", "Hardware softmax unit", "Unrelated vision application"], 1):
        pdf = tmp_path / f"{i}.pdf"
        d = pymupdf.open()
        d.new_page().insert_text((40, 60), SENT)
        d.save(pdf)
        con.execute("INSERT INTO candidates(id,title,authors,year,status,source,doi) VALUES(?,?,?,?,?,?,?)",
                    (i, title, "Silva A.", 2024, "include", "x", f"10.1/{i}"))
        con.execute("INSERT INTO pdfs(candidate_id,path,status,source) VALUES(?,?,?,?)", (i, str(pdf), "ok", "arxiv"))
        con.execute("INSERT INTO chunks(candidate_id,page,text,embedding) VALUES(?,?,?,?)", (i, 1, SENT, b""))
    con.execute("INSERT INTO candidates(id,title,year,status,source) VALUES(4,'Missing paper',2025,'maybe','x')")
    calls = []

    guided: list[str] = []

    def fake_model(model, system, user, schema, log=None, **kw):
        calls.append(schema.__name__)
        if schema is survey.Frame:
            return schema(title="Separable Attention: A Survey", question="Can softmax be replaced?", field_labels=["Kernel"])
        if schema is survey.Note:
            assert model == "c"
            return schema(relevance="off_topic" if "Unrelated" in user else "core", technique="kernel", findings=[
                {"claim": "ok", "quote": SENT}, {"claim": "fake", "quote": "this sentence is not in the paper at all"}],
                criteria=[{"n": 1, "answer": "yes", "quote": "not in the paper either, invented"}], doubts=["which precision?"])
        if schema is survey.Guidance:
            assert model == "a" and "which precision?" in user
            guided.append(user)
            return schema(general=["Separate kernels from hardware."], papers=[{"paper": "P1", "instruction": "Say precision is unknown."},
                                                                               {"paper": "P99", "instruction": "invented"}])
        if schema is survey.Outline:
            assert model == "c" and "Separate kernels from hardware." in user
            return schema(sections=[{"heading": "Kernel methods", "focus": "f", "papers": ["P1", "P99"]}])
        if schema is survey.Orientation:
            assert model == "a" and "is the gain measured?" in user and "READING NOTES" in user
            blocks = dict(re.findall(r"\[B(\d+)\]\n(.*)", user))
            group = next(int(n) for n, line in blocks.items() if line.startswith("### Group"))
            return schema(changes=[{"block": group, "instruction": "Add the caveat about P1."}, {"block": 999, "instruction": "x"}])
        bad = "99.9%" in user.split("SOURCES:")[0]
        return schema(problems=[{"sentence": "99.9%", "issue": "unsupported"}] if bad else [])

    revisions: list[str] = []

    def fake_stream(model, messages, meta=None, **kw):
        system, user = messages[0]["content"], messages[1]["content"]
        assert model == "c"  # o Advisor nunca escreve
        if system == survey.REVISE_SYS:
            revisions.append(user)
            return "## Invented section\n\nRevised with the caveat [@P1; @P55].\nDOUBT: still unsure"
        if system == survey.FIX_SYS:
            return "The authors report 12.5% lower perplexity " + re.search(r"\[@P\d+\]", user).group(0) + "."
        if "comparative synthesis" in user:
            return "Overview [@P1].\n===\nSynthesis [@P1; @P2; @P77]."
        if "detailed discussion" in user or "Write ONLY" in user:
            assert "ADVISOR GUIDANCE:" in user and ("P1" not in user or "Say precision is unknown." in user)
            first = re.search(r"### (P[0-9]+):", user).group(1)
            return f"### Group\n\nThe authors claim 99.9% gains [@{first}].\n\n**DOUBT:** is the gain measured?"
        return "Text [@P1]." if "Abstract" not in user else "An abstract."

    monkeypatch.setattr(survey, "chat_model", fake_model)
    monkeypatch.setattr(survey, "chat_stream", fake_stream)
    monkeypatch.setattr(survey, "search_chunks", lambda *a, **k: [{"page": 1, "text": SENT}])
    monkeypatch.setattr(survey, "search_all", lambda *a, **k: [{"candidate_id": 1, "title": "t", "year": 2024, "page": 1, "text": SENT}])
    task = Task(question="q", extract_fields=["P1: kernel? (sim/não)"])
    models = {"candidate": "c", "advisor": "a", "reviewer": "r"}
    res = survey.write_survey(con, tmp_path, task, models, say=lambda *a: None)
    doc = (tmp_path / "outputs" / "review.md").read_text()
    assert res["core"] == 2 and res["off"] == 1 and res["no_pdf"] == 1 and res["references"] == 2
    assert res["unverified_quotes"] == 3 and res["revised"] >= 1 and res["open_issues"] == 0
    assert "99.9" not in doc and "@P" not in doc and "P77" not in doc
    assert "Other related approaches" in doc and "yes (unverified)" in doc
    assert "Missing paper" in doc and "Unrelated vision application (2024)" in doc
    assert re.search(r"^\[1\] Silva A\.", doc, re.M) and "silva2024_1" in (tmp_path / "outputs" / "review.bib").read_text()
    assert json.loads((tmp_path / "outputs" / "outline.json").read_text())["sections"][1]["papers"] == ["P2"]
    assert "Revised with the caveat" in doc and "Invented section" not in doc and "DOUBT" not in doc and "P55" not in doc
    assert "Approved by the independent reviewer" in doc and res["editor_warning"] == ""
    assert res["changes_requested"] == 1 and res["changes_applied"] == 1 and len(guided) == 1
    assert "INSTRUCTION FROM YOUR EDITOR: Add the caveat about P1." in revisions[0] and "invented" not in revisions[0]
    heads = re.findall(r"^## (.+)$", doc, re.M)
    assert heads[:3] == ["Abstract", "1. Introduction", "2. Review methodology"]
    assert heads.index(next(h for h in heads if "Comparative analysis" in h)) < heads.index(next(h for h in heads if "Conclusion" in h))
    n = len(calls)
    survey.write_survey(con, tmp_path, task, models, say=lambda *a: None)
    assert len(calls) == n  # tudo veio do cache


def test_documento_grande_e_lido_em_partes_e_falha_preserva_o_texto(tmp_path, monkeypatch):
    con = connect(tmp_path / "x.db")
    seen: list[str] = []

    def advisor(model, system, user, schema, **kw):
        seen.append(user)
        first = int(re.search(r"\[B(\d+)\]", user).group(1))
        return schema(changes=[{"block": first, "instruction": "tighten"}])

    def candidate(model, messages, meta=None, **kw):
        if "Alpha" in messages[1]["content"]:
            raise RuntimeError("cota")
        return "Shorter."

    monkeypatch.setattr(survey, "chat_model", advisor)
    monkeypatch.setattr(survey, "chat_stream", candidate)
    monkeypatch.setattr(survey, "WHOLE_LIMIT", 30)
    w = survey.Writer(con, tmp_path, Task(question="q"), {"reader": "c", "writer": "c", "editor": "a", "reviewer": "r"}, lambda *a: None)
    out = w.whole("## One\n\nAlpha text that is long.\n\n## Two\n\nBeta text that is long.", {}, set())
    assert len(seen) == 2 and "part 2 of 2" in seen[1]
    assert out == "## One\n\nAlpha text that is long.\n\n## Two\n\nShorter." and "was not applied" in w.editor_warnings[0]


def test_advisor_pede_estrutura_e_o_candidate_reorganiza(tmp_path, monkeypatch):
    con = connect(tmp_path / "x.db")
    doc = ("## Abstract\n\nShort.\n\n## Linear units\n\nLinear [@P1].\n\n## Lookup units\n\nLookup [@P2].\n\n"
           "### Synthesis\n\nBoth are cheap [@P2].\n\n## Conclusion\n\nDone.")
    plans = [
        {"sections": [{"heading": "Abstract", "blocks": [1]}], "removed": [2, 3, 4, 5]},  # perderia artigos: recusado
        {"sections": [{"heading": "Abstract", "blocks": [1]},
                      {"heading": "Hardware units", "blocks": [3, 2], "write": "Compare them [P1] [P2]."},
                      {"heading": "Conclusion", "blocks": [5]}], "removed": [4]},
    ]
    asked: list[str] = []

    def model(name, system, user, schema, **kw):
        if schema is survey.Orientation:
            assert name == "a"
            return schema(structure=["Merge the two unit sections and drop the synthesis."])
        assert name == "c" and schema is survey.Plan
        asked.append(user)
        return schema(**plans[min(len(asked), len(plans)) - 1])

    def candidate(name, messages, meta=None, **kw):
        assert name == "c"
        return "## Extra\n\nCompared side by side [@P1; @P2; @P9].\nDOUBT: units differ"

    monkeypatch.setattr(survey, "chat_model", model)
    monkeypatch.setattr(survey, "chat_stream", candidate)
    notes = {k: {} for k in ("P1", "P2")}
    w = survey.Writer(con, tmp_path, Task(question="q"), {"reader": "c", "writer": "c", "editor": "a", "reviewer": "r"}, lambda *a: None)
    out = w.whole(doc, notes, {"P1", "P2"})
    assert "rejected: these papers would no longer be cited: P1, P2" in asked[1]
    assert out == ("## Abstract\n\nShort.\n\n## Hardware units\n\nLookup [@P2].\n\nLinear [@P1].\n\n"
                   "Compared side by side [@P1; @P2].\n\n## Conclusion\n\nDone.")
    assert w.stats["restructured"] == 1 and not w.editor_warnings

    plans[:] = [{"sections": [{"heading": "Summary", "blocks": [1, 2, 3, 4, 5]}]}]  # renomeia o resumo: sempre recusado
    con.execute("DELETE FROM survey")
    asked.clear()
    assert w.whole(doc, notes, {"P1", "P2"}) == doc and "requested structure change was not applied" in w.editor_warnings[-1]


def test_texto_novo_que_reescreve_a_secao_fica_de_fora():
    from litsynth.agents import survey

    old = ("### Units\n\n" + " ".join(f"word{i}" for i in range(60)) + "\n\n| P1 (5.0) | RTL synthesis and simulation with normalized "
           "cycles and energy | INT8 | 4.88x |\n")
    assert survey.repeats("### Units\n\nOther text.", old) == "same subheadings"
    assert survey.repeats(old.split("\n\n")[2], old) == "same table rows"
    assert "equal" in survey.repeats(" ".join(f"word{i}" for i in range(50)), old)
    assert survey.repeats("### Synthesis\n\n" + " ".join(f"fresh{i}" for i in range(60)), old) == ""
    text = "a" * 10 + "\n" + "| row " * 20
    assert survey._whole_lines(text, 30) == "a" * 10 + "\n[... the rest of the section is not shown ...]"
    assert survey._whole_lines(text, 1000) == text


def test_ajustes_por_trecho_e_linguagem_de_rascunho(tmp_path, monkeypatch):
    from litsynth.agents import survey

    assert survey._block_numbers("Keep B9 and absorb B12. B10–B11 stay.") == {9, 10, 11, 12}
    w = survey.Writer.__new__(survey.Writer)
    w.say, w.stats, w.editor_warnings = lambda *a: None, {}, []
    asked = []

    def write(kind, system, user, about="", **kw):
        asked.append(kind)
        if "break it" in user:
            return "The study reports 9 W [@P1]."
        return user.replace("The notes do not state", "The study does not state")

    w.write = write
    body = ("## A\n\nThe notes do not state power; 4 W [@P1].\n\nPlain text 3 [@P2].\n\nThe supplied material says break it: 5 W [@P1].")
    out = w.reword(body)
    assert "The study does not state power; 4 W [@P1]." in out and "break it: 5 W" in out and asked == ["reword", "reword"]
    assert w.stats["reworded"] == 1 and "stayed as it was" in w.editor_warnings[0]

    blocks, bodies = ["## S\n\nintro [@P1]", "### U\n\nunit [@P2]"], ["intro [@P1]", "### U\n\nunit [@P2]"]
    w.apply = lambda b, i, instruction, notes, allowed: "## S\n\nbetter intro [@P1]" if i == 0 else "### U\n\nlost"
    w.edit_blocks(survey.Part(heading="S", blocks=[1, 2], write="Reword B1 and B2."), blocks, bodies, {}, set())
    assert bodies == ["better intro [@P1]", "### U\n\nunit [@P2]"] and "would lose citations (P2)" in w.editor_warnings[-1]
