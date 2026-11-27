"""Revisão completa com modelos falsos: citações, conferência, montagem e retomada."""
import json
import re

import pymupdf

from lit_review.agents import survey
from lit_review.db import connect
from lit_review.task import Task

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

    def fake_model(model, system, user, schema, log=None, **kw):
        calls.append(schema.__name__)
        if schema is survey.Frame:
            return schema(title="Separable Attention: A Survey", question="Can softmax be replaced?", field_labels=["Kernel"])
        if schema is survey.Note:
            return schema(relevance="off_topic" if "Unrelated" in user else "core", technique="kernel", findings=[
                {"claim": "ok", "quote": SENT}, {"claim": "fake", "quote": "this sentence is not in the paper at all"}],
                criteria=[{"n": 1, "answer": "yes", "quote": "not in the paper either, invented"}])
        if schema is survey.Outline:
            return schema(sections=[{"heading": "Kernel methods", "focus": "f", "papers": ["P1", "P99"]}])
        bad = "99.9%" in user.split("SOURCES:")[0]
        return schema(problems=[{"sentence": "99.9%", "issue": "unsupported"}] if bad else [])

    editor_calls = []

    def fake_stream(model, messages, meta=None, **kw):
        system, user = messages[0]["content"], messages[1]["content"]
        if system == survey.EDIT_SYS:
            assert model == "a"
            editor_calls.append(user.split("\n")[0])
            if "WHOLE survey" in user.split("\n")[0]:  # o Advisor reescreve o documento: nova seção e título
                body = user.split("DRAFT:\n")[1].split("\n\nMATERIAL:")[0]
                return f"DECISION: REWRITE\n{survey.MARK}\n{body}\n\n## Advisor outlook\n\nAdded by the editor [@P1].\n{survey.END}"
            return f"DECISION: APPROVE\n{survey.MARK}\n{survey.END}"
        assert model == ("a" if system == survey.FIX_SYS else "c")
        if system == survey.FIX_SYS:
            return "The authors report 12.5% lower perplexity " + re.search(r"\[@P\d+\]", user).group(0) + "."
        if "comparative synthesis" in user:
            return "Overview [@P1].\n===\nSynthesis [@P1; @P2; @P77]."
        if "detailed discussion" in user or "Write ONLY" in user:
            first = re.search(r"### (P[0-9]+):", user).group(1)
            return f"### Group\n\nThe authors claim 99.9% gains [@{first}]."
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
    assert "Advisor outlook" in doc and "Approved by the independent reviewer" in doc and res["editor_warning"] == ""
    assert any("WHOLE survey" in c for c in editor_calls) and len(editor_calls) > 5
    heads = re.findall(r"^## (.+)$", doc, re.M)
    assert heads[:3] == ["Abstract", "1. Introduction", "2. Review methodology"]
    assert heads.index(next(h for h in heads if "Comparative analysis" in h)) < heads.index(next(h for h in heads if "Conclusion" in h))
    n = len(calls)
    survey.write_survey(con, tmp_path, task, models, say=lambda *a: None)
    assert len(calls) == n  # tudo veio do cache


def test_edicao_do_advisor_exige_formato_completo():
    ok = f"DECISION: REWRITE\n{survey.MARK}\nnew\n{survey.END}"
    assert survey.parse_edit(ok, "old") == "new"
    assert survey.parse_edit(f"DECISION: APPROVE\n{survey.MARK}\n{survey.END}", "old") == "old"
    assert survey.parse_edit(f"DECISION: REWRITE\n{survey.MARK}\ncut off", "old") is None
