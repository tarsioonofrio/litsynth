"""Texto estruturado de artigos do arXiv: o HTML gerado do LaTeX (tabelas e fórmulas) fica ao lado do PDF.

Só vale para PDFs baixados do arXiv (`arxiv_<id>.pdf`), na mesma versão do PDF. Sem HTML, quem chama usa o PDF.
O HTML é dado não confiável: aqui ele só é lido como texto.
"""
import re
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path

import httpx
import pymupdf

from . import obs
from .tools.search.common import http, throttle

MIN_RATIO = 0.4  # HTML com muito menos texto que o PDF = conversão incompleta

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_SKIP_TAGS = {"script", "style", "nav", "head", "button"}
_SKIP_CLASSES = {"ltx_bibliography", "ltx_page_header", "ltx_page_footer", "ltx_TOC", "ltx_note_mark", "ltx_tag_note"}
_BLOCK_TAGS = {"p", "div", "section", "article", "figure", "figcaption", "li", "ul", "ol", "blockquote", "pre", "tr",
               "table", "h1", "h2", "h3", "h4", "h5", "h6"}


# ---------------------------------------------------------------- HTML -> texto

class _Node:
    def __init__(self, tag: str, attrs: dict):
        self.tag, self.attrs, self.children = tag, attrs, []
        self.classes = set((attrs.get("class") or "").split())


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("root", {})
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, {k: v or "" for k, v in attrs})
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(_Node(tag, {k: v or "" for k, v in attrs}))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def _walk(node: _Node):
    for c in node.children:
        if isinstance(c, _Node):
            yield c
            yield from _walk(c)


def _is_table(n: _Node) -> bool:
    return "ltx_tabular" in n.classes


def _parts(node: _Node, kind: str):
    """Linhas (kind='tr') de uma tabela, sem entrar em tabelas internas."""
    for c in node.children:
        if not isinstance(c, _Node) or _is_table(c):
            continue
        if c.tag == kind or f"ltx_{kind}" in c.classes:
            yield c
        else:
            yield from _parts(c, kind)


def _span(n: _Node, name: str) -> int:
    v = n.attrs.get(name, "")
    return min(max(int(v), 1), 100) if v.isdigit() else 1


def _grid(table: _Node) -> list[list[str]]:
    """Células expandidas: o valor de colspan/rowspan se repete, para cada coluna manter seu cabeçalho."""
    cells: dict[tuple[int, int], str] = {}
    rows = list(_parts(table, "tr"))
    for r, tr in enumerate(rows):
        col = 0
        for c in tr.children:
            if not isinstance(c, _Node) or not (c.tag in ("td", "th") or c.classes & {"ltx_td", "ltx_th"}):
                continue
            while (r, col) in cells:
                col += 1
            text = " ".join(_render(c, inline=True).split()).replace("|", "\\|")
            for dr in range(min(_span(c, "rowspan"), len(rows) - r)):
                for dc in range(_span(c, "colspan")):
                    cells[(r + dr, col + dc)] = text
            col += _span(c, "colspan")
    width = max((c for _, c in cells), default=-1) + 1
    return [[cells.get((r, c), "") for c in range(width)] for r in range(len(rows))]


def _render(node, inline: bool = False) -> str:
    if isinstance(node, str):
        return re.sub(r"\s+", " ", node)
    if node.tag in _SKIP_TAGS or node.classes & _SKIP_CLASSES:
        return ""
    if node.tag == "math":
        tex = node.attrs.get("alttext") or "".join(c for c in node.children if isinstance(c, str))
        return f"${' '.join(tex.split())}$" if tex.strip() else ""
    if node.tag == "br":
        return " "
    if _is_table(node):
        grid = _grid(node)
        if inline:  # tabela dentro de célula (quebra de linha no LaTeX)
            return " ".join(c for row in grid for c in row if c)
        return "\n\n" + "\n".join("| " + " | ".join(row) + " |" for row in grid) + "\n\n"
    out = "".join(_render(c, inline) for c in node.children)
    if "ltx_tag" in node.classes:
        out += " "
    if "ltx_role_footnote" in node.classes:
        return f" (footnote: {' '.join(out.split())}) "
    if inline:
        return out + (" " if node.tag in _BLOCK_TAGS else "")
    if re.fullmatch(r"h[1-6]", node.tag):
        return f"\n\n## {' '.join(out.split())}\n\n"
    return f"\n\n{out}\n\n" if node.tag in _BLOCK_TAGS else out


def html_to_text(html: str) -> str:
    """Texto do <article> do LaTeXML, sem bibliografia; string vazia se a página não for um artigo convertido."""
    tree = _Tree()
    tree.feed(html)
    tree.close()
    doc = next((n for n in _walk(tree.root) if "ltx_document" in n.classes), None)
    if doc is None:
        return ""
    lines = [re.sub(r" {2,}", " ", l).strip() for l in _render(doc).split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# ---------------------------------------------------------------- arquivos

def arxiv_id_from_path(pdf: Path) -> str | None:
    m = re.fullmatch(r"arxiv_(.+)\.pdf", pdf.name)
    return m.group(1).replace("_", "/") if m else None


@lru_cache(maxsize=256)
def _converted(path: str, mtime: float) -> str:
    return html_to_text(Path(path).read_text(errors="replace"))


def text(pdf_path: str) -> str | None:
    """Texto do HTML salvo ao lado do PDF, ou None."""
    f = Path(pdf_path).with_suffix(".html")
    if not f.exists():
        return None
    try:
        return _converted(str(f), f.stat().st_mtime) or None
    except (OSError, RecursionError) as e:
        obs.error("fulltext.convert", e, path=str(f))
        return None


def ensure(pdf_path: str) -> bool:
    """Baixa o HTML da mesma versão do PDF, se for do arXiv. True se há texto estruturado.

    Quando o arXiv não tem HTML (ou ele veio incompleto), grava `.nohtml` para não repetir. Falha de rede não grava nada.
    """
    pdf = Path(pdf_path)
    html, none = pdf.with_suffix(".html"), pdf.with_suffix(".nohtml")
    aid = arxiv_id_from_path(pdf)
    if html.exists():
        return text(pdf_path) is not None
    if not aid or none.exists():
        return False
    try:
        with pymupdf.open(pdf) as d:
            pages = [p.get_text() for p in d]
        version = re.search(rf"arXiv:{re.escape(aid.split('v')[0])}(v\d+)", pages[0] if pages else "")
        url = f"https://arxiv.org/html/{aid}{version.group(1) if version and not re.search(r'v[0-9]+$', aid) else ''}"
        throttle("arxiv-html", 3.0)  # arXiv pede ≥3 s entre requisições
        r = http("arxiv-html", "GET", url, follow_redirects=True, timeout=120, headers={"User-Agent": "lit-review/0.1"})
        if r.status_code == 404:
            none.write_text(f"{url}: 404\n")
            return False
        r.raise_for_status()
        body = html_to_text(r.text)
        expected = MIN_RATIO * len("".join(pages))
        if len(body) < expected:
            art = obs.capture(f"arxiv-html-{aid}", {"page.html": r.text, "text.txt": body})
            obs.event("arxiv_html_unusable", url=url, chars=len(body), expected=int(expected), artifacts=str(art))
            none.write_text(f"{url}: {len(body)} caracteres, esperado ao menos {int(expected)}\n")
            return False
        html.write_text(r.text)
        return True
    except (httpx.HTTPError, OSError, RuntimeError, ValueError, RecursionError) as e:
        obs.error("fulltext.ensure", e, path=pdf_path)
        return False
