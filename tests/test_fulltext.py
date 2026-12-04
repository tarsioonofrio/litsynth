"""arXiv HTML: conversion, download at the PDF version, excerpts and quote checking."""
import httpx
import pymupdf

from litsynth import fulltext, index
from litsynth.agents.extract import locate_quote
from litsynth.db import connect

HTML = r"""<html><head><title>t</title></head><body><nav>menu</nav><article class="ltx_document">
<h2 class="ltx_title"><span class="ltx_tag ltx_tag_section">1</span>Cost</h2>
<div class="ltx_para"><p class="ltx_p">The storage of our method grows as <math alttext="1/c^{r}"><mi>x</mi></math> with the ratio.<br>
Second sentence.</p></div>
<table class="ltx_tabular"><tbody>
<tr class="ltx_tr"><td class="ltx_td" rowspan="2">Method</td><td class="ltx_td" colspan="2">2x</td></tr>
<tr class="ltx_tr"><td class="ltx_td">A|B</td><td class="ltx_td"><table class="ltx_tabular"><tr class="ltx_tr"><td class="ltx_td">win</td></tr>
<tr class="ltx_tr"><td class="ltx_td">16</td></tr></table></td></tr>
</tbody></table>
<section class="ltx_bibliography"><p>Someone et al.</p></section></article></body></html>"""


def make_pdf(path, text):
    d = pymupdf.open()
    d.new_page().insert_text((40, 60), text)
    d.save(path)


def test_conversion():
    t = fulltext.html_to_text(HTML)
    assert "## 1 Cost" in t and "grows as $1/c^{r}$ with the ratio. Second sentence." in t
    assert "| Method | 2x | 2x |\n| Method | A\\|B | win 16 |" in t
    assert "Someone" not in t and "menu" not in t
    assert fulltext.html_to_text("<html><body><p>login</p></body></html>") == ""


def test_download_at_the_pdf_version(tmp_path, monkeypatch):
    pdf = tmp_path / "arxiv_2502.14051.pdf"
    make_pdf(pdf, "arXiv:2502.14051v3 [cs.LG] short body")
    urls = []

    def fake(source, method, url, **kw):
        urls.append(url)
        return httpx.Response(200, text=HTML, request=httpx.Request(method, url))

    monkeypatch.setattr(fulltext, "http", fake)
    assert fulltext.ensure(str(pdf)) and fulltext.ensure(str(pdf))
    assert urls == ["https://arxiv.org/html/2502.14051v3"] and "$1/c^{r}$" in fulltext.text(str(pdf))
    other = tmp_path / "10.1_x.pdf"
    make_pdf(other, "publisher")
    assert not fulltext.ensure(str(other)) and len(urls) == 1


def test_missing_html_is_marked_but_network_failure_is_not(tmp_path, monkeypatch):
    pdf = tmp_path / "arxiv_2302.04542.pdf"
    make_pdf(pdf, "body")

    def down(source, method, url, **kw):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(fulltext, "http", down)
    assert not fulltext.ensure(str(pdf)) and not pdf.with_suffix(".nohtml").exists()
    monkeypatch.setattr(fulltext, "http", lambda s, m, u, **kw: httpx.Response(404, request=httpx.Request(m, u)))
    assert not fulltext.ensure(str(pdf)) and pdf.with_suffix(".nohtml").exists() and fulltext.text(str(pdf)) is None


def test_indexing_switches_to_html(tmp_path, monkeypatch):
    pdf = tmp_path / "arxiv_2502.00001.pdf"
    make_pdf(pdf, "The storage of our method grows quickly. " * 3)
    monkeypatch.setattr(index, "embed", lambda xs: [[1.0, 0.0] for _ in xs])
    con = connect(tmp_path / "x.db")
    assert not index.is_indexed(con, 1, str(pdf))
    index.index_candidate(con, 1, str(pdf))
    assert index.is_indexed(con, 1, str(pdf))
    pdf.with_suffix(".html").write_text(HTML)
    assert not index.is_indexed(con, 1, str(pdf))
    index.index_candidate(con, 1, str(pdf))
    assert index.is_indexed(con, 1, str(pdf))
    assert con.execute("SELECT max(page) FROM chunks").fetchone()[0] == 0
    rows = [f"| row {i} | {'v' * 40} |" for i in range(80)]
    chunks = index.chunk_text("\n".join(rows))
    assert len(chunks) > 1 and all(l in rows for c in chunks for l in c.split("\n"))


def test_quote_in_pdf_or_html():
    pages = ["intro", "The storage of our method grows as 1/cr with the ratio."]
    html = fulltext.html_to_text(HTML)
    q = "The storage of our method grows as $1/c^{r}$ with the ratio."
    assert locate_quote(q, pages, html, None) == (True, 2)
    assert locate_quote(q, pages, None, None) == (False, None)
    assert locate_quote("an invented sentence that is nowhere", pages, html, 1) == (False, None)
