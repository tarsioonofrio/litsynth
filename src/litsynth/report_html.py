"""Relatórios em HTML: o Markdown gerado pelo código vira um arquivo único (figuras embutidas, sem scripts nem nada externo).

Títulos, resumos e respostas vêm de artigos e da web (não confiáveis): HTML cru é escapado, só imagens da própria pasta do
relatório entram, e a política de conteúdo da página bloqueia scripts e qualquer carregamento de fora.
"""
import base64
import html
import re
from pathlib import Path
from urllib.parse import quote

from latex2mathml.converter import convert as to_mathml
from markdown_it import MarkdownIt
from markdown_it.token import Token
from mdit_py_plugins.dollarmath import dollarmath_plugin

from . import obs

# links entre eles apontam para o .html
REPORTS = ("mapping", "slr", "flow", "citations", "evidence", "prisma", "stability", "replay", "review", "review_checks", "report",
           "selection")
IMAGES = {".svg": "image/svg+xml", ".png": "image/png"}
CSP = "default-src 'none'; img-src data:; style-src 'unsafe-inline'"

# aparência de artigo: papel claro, serifa, texto justificado e tabelas só com filetes horizontais
STYLE = """
:root { --fg: #111418; --muted: #555d66; --rule: #1d2125; --line: #cfd4da; --soft: #f5f6f7; --link: #14467a; color-scheme: light; }
html { background: #fff; }
body { background: #fff; color: var(--fg); margin: 0; font: 17px/1.55 "Source Serif 4", "Source Serif Pro", Charter, "XCharter",
  "Libertinus Serif", "STIX Two Text", Cambria, Georgia, "Times New Roman", serif; }
main { max-width: 46rem; margin: 0 auto; padding: 3rem 1.2rem 5rem; overflow-wrap: break-word; counter-reset: table; }
p { text-align: justify; hyphens: auto; margin: .55rem 0; }
h1 { font-size: 1.65rem; line-height: 1.3; text-align: center; margin: 0 auto 1.4rem; max-width: 40rem; }
h2 { font-size: 1.22rem; margin: 2.2rem 0 .7rem; }
h3 { font-size: 1.05rem; margin: 1.5rem 0 .5rem; }
h4, h5, h6 { font-size: 1rem; font-style: italic; margin: 1.2rem 0 .4rem; }
a { color: var(--link); text-decoration: none; } a:hover { text-decoration: underline; }
:target { background: #fff3c4; }
blockquote { margin: 1.2rem 0; padding: .5rem 1rem; border: 1px solid var(--line); border-radius: 3px; background: var(--soft);
  color: var(--muted); font-size: .86rem; } blockquote p { text-align: left; }
nav { border-top: 1px solid var(--line); border-bottom: 1px solid var(--line); padding: .6rem 0; margin: 1.5rem 0; font-size: .9rem; }
nav ul { margin: .3rem 0 0; padding: 0; list-style: none; columns: 2 18rem; }
p.abstract { margin-left: 2rem; margin-right: 2rem; font-size: .95rem; }
li { margin: .15rem 0; }
.scroll { overflow-x: auto; margin: 1.1rem 0; }
table { border-collapse: collapse; margin: 0 auto; font-size: .82rem; line-height: 1.35; border-top: 1.5px solid var(--rule);
  border-bottom: 1.5px solid var(--rule); }
th { border-bottom: 1px solid var(--rule); font-weight: 600; }
th, td { padding: .3rem .6rem; text-align: left; vertical-align: top; overflow-wrap: normal; }
tbody tr + tr td { border-top: 1px solid #e6e9ec; }
code { font: .84em ui-monospace, "DejaVu Sans Mono", Menlo, Consolas, monospace; background: var(--soft); border-radius: 2px;
  padding: .05em .25em; overflow-wrap: anywhere; }
pre { background: var(--soft); padding: .8rem; overflow-x: auto; } pre code { overflow-wrap: normal; }
figure { margin: 1.2rem 0; overflow-x: auto; } img { background: #fff; max-width: none; }
img.fit { max-width: 100%; height: auto; display: block; margin: 0 auto; }
math[display="block"] { margin: 1rem 0; overflow-x: auto; }
a.cite { white-space: nowrap; }
p.ref { font-size: .88rem; line-height: 1.4; padding-left: 2.8rem; text-indent: -2.8rem; text-align: left; overflow-wrap: anywhere; }
.check { color: var(--muted); font-size: .85em; }
@media (max-width: 36rem) { body { font-size: 16px; } p { text-align: left; } p.abstract { margin-left: 0; margin-right: 0; } }
@page { size: A4; margin: 22mm 20mm; }
@media print { body { font-size: 10.5pt; } main { max-width: none; padding: 0; } nav { display: none; } a { color: inherit; }
  h1, h2, h3, h4 { break-after: avoid; } tr, figure, p.ref { break-inside: avoid; } .scroll, figure { overflow: visible; }
  img { max-width: 100%; } table { font-size: 8pt; } thead { display: table-header-group; } }
"""


_ANCHOR = re.compile(r"\s*\{#([a-z0-9-]+)\}\s*$")


def _math(content: str, display: bool) -> str:
    try:
        out = to_mathml(content, display="block" if display else "inline")
        if "href" in out:
            raise ValueError("link em fórmula")
        return out
    except Exception as e:  # noqa: BLE001 — LaTeX escrito por modelo; o conversor falha de várias formas
        obs.event("report_math_unconverted", error=f"{type(e).__name__}: {e}"[:200], tex=content[:300])
        return f"<code>{html.escape(content)}</code>"


def _image(folder: Path):
    def render(self, tokens, i, options, env):
        token = tokens[i]
        src, alt = str(token.attrGet("src") or ""), html.escape(token.content)
        path = (folder / src).resolve()
        if "://" in src or path.suffix.lower() not in IMAGES or not path.is_relative_to(folder.resolve()) or not path.is_file():
            return f"<em>{alt}</em>"
        data = base64.b64encode(path.read_bytes()).decode()
        return f'<img class="fit" src="data:{IMAGES[path.suffix.lower()]};base64,{data}" alt="{alt}">'

    return render


_REFS = re.compile(r"^#{1,6}\s+References\s*$", re.M)
_CITES = re.compile(r"\[(\d{1,4}(?:\s*[,;]\s*\d{1,4})*)\]")
_IDENT = re.compile(r"\bdoi:\s?(10\.\d{4,9}/\S+)|\barXiv:\s?(\d{4}\.\d{4,5}(?:v\d+)?)")
_KEY = re.compile(r"(?<![\w@#/\-.])P(\d{1,6})(?![\w\-])")
_HARDWARE = re.compile(r"(Tesla|NVIDIA|Nvidia|GPU|Quadro)\s+$")  # "Tesla P100" não é um estudo
_SCORED = re.compile(r"^(\|\s*)P(\d+)(?=\s*\([\d.]+\)\s*\|)")  # linha de tabela "| P21 (4.5) |"
_ROW = re.compile(r"^\|\s*\[(\d+)\]\s*\|.*?evidence\.md#p(\d+)-", re.M)


def _internal_keys(text: str) -> str:
    """Chaves internas ("P878") que o modelo escreveu na prosa viram o número da referência; nos títulos, saem.

    O par número-artigo vem das tabelas do próprio relatório (linha "[18] | ... evidence.md#p21-..."); chave sem par fica.
    """
    numbers = {int(paper): n for n, paper in _ROW.findall(text)}
    if not numbers:
        return text
    out, code = [], False
    for line in text.split("\n"):
        if line.startswith("```"):
            code = not code
        elif not code and line.startswith("#"):
            line = re.sub(r"\s*\((?:P\d+(?:\s*[,;/]\s*P\d+)*)\)", "", line)
        elif not code and line.startswith("|"):
            line = _SCORED.sub(lambda m: f"{m[1]}[{numbers[int(m[2])]}]" if int(m[2]) in numbers else m[0], line)
        elif not code:
            line = _KEY.sub(lambda m: f"[{numbers[int(m[1])]}]" if int(m[1]) in numbers
                            and not _HARDWARE.search(m.string[:m.start()]) else m[0], line)
        out.append(line)
    return "\n".join(out)


def _text_token(content: str) -> Token:
    t = Token("text", "", 0)
    t.content = content
    return t


def _link(href: str, label: str, cls: str = "") -> list[Token]:
    start = Token("link_open", "a", 1)
    start.attrSet("href", href)
    if cls:
        start.attrSet("class", cls)
    return [start, _text_token(label), Token("link_close", "a", -1)]


def _trim(doi: str) -> str:
    """Sem a pontuação que fecha a frase; parênteses que fazem parte do DOI ficam."""
    while doi[-1] in ".,;:" or (doi[-1] in ")]" and doi.count(doi[-1]) > doi.count("(" if doi[-1] == ")" else "[")):
        doi = doi[:-1]
    return doi


def _linked(content: str, refs: set[str]) -> list[Token]:
    """O texto com as citações numéricas ligadas à lista de referências e DOI/arXiv ligados à origem."""
    found = []
    for m in _IDENT.finditer(content):
        doi = _trim(m[1]) if m[1] else ""
        end = m.end() - (len(m[1]) - len(doi) if m[1] else 0)
        href = f"https://doi.org/{quote(doi, safe='/():;.-_')}" if doi else f"https://arxiv.org/abs/{m[2]}"
        found.append((m.start(), end, _link(href, content[m.start():end])))
    for m in _CITES.finditer(content):
        numbers = re.findall(r"\d+", m[1])
        if refs and all(n in refs for n in numbers):
            parts = [_text_token("[")]
            for i, n in enumerate(numbers):
                parts += ([_text_token(", ")] if i else []) + _link(f"#ref-{n}", n, "cite")
            found.append((m.start(), m.end(), [*parts, _text_token("]")]))
    out, at = [], 0
    for start, end, tokens in sorted(found, key=lambda x: x[0]):
        if start >= at:
            out += [_text_token(content[at:start]), *tokens]
            at = end
    return [*out, _text_token(content[at:])] if out else []


def _academic(tokens: list, refs: set[str]) -> None:
    """Âncoras das referências, resumo destacado, citações e identificadores clicáveis."""
    section = ""
    for i, token in enumerate(tokens):
        if token.type == "heading_open":
            section = re.sub(r"^[\d.]+\s*", "", tokens[i + 1].content).strip().lower()
        if token.type != "inline" or not token.children:
            continue
        paragraph = i > 0 and tokens[i - 1].type == "paragraph_open"
        number = ""
        if paragraph and section == "abstract":
            tokens[i - 1].attrSet("class", "abstract")
        if paragraph and section == "references" and token.children[0].type == "text" and (
                m := re.match(r"\[(\d+)\] ", token.children[0].content)):
            number = m[1]
            tokens[i - 1].attrSet("id", f"ref-{number}")
            tokens[i - 1].attrSet("class", "ref")
        children, depth = [], 0
        for n, child in enumerate(token.children):
            depth += child.type == "link_open"
            depth -= child.type == "link_close"
            if child.type != "text" or depth:
                children.append(child)
                continue
            text, head, tail = child.content, [], []
            if number:
                text = re.sub(r"\.\.(\s+“)", r".\1", text)  # "Silva A.. “Título”"
                if n == 0:
                    head = [_text_token(f"[{number}] ")]
                    text = text[len(number) + 3:]
                if m := re.search(r"Reference check: .*$", text):
                    start, end = Token("check_open", "span", 1), Token("check_close", "span", -1)
                    start.attrSet("class", "check")
                    tail, text = [start, _text_token(m[0]), end], text[:m.start()]
            child.content = text
            children += [*head, *(_linked(text, refs) or [child]), *tail]
        token.children = children


def _without_repeated_titles(tokens: list) -> list:
    """Tira o subtítulo que só repete o título da seção ("### Introduction" logo abaixo de "## 1. Introduction")."""
    out, skip, parent = [], 0, ""
    for i, token in enumerate(tokens):
        if skip:
            skip -= 1
            continue
        if token.type == "heading_open":
            title = re.sub(r"^[\d.]+\s*", "", _ANCHOR.sub("", tokens[i + 1].content)).strip().lower()
            if token.tag != "h1" and out and title == parent:
                skip = 2
                continue
            parent = title
        out.append(token)
    return out


def render(text: str, folder: Path) -> str:
    md = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
    md.use(dollarmath_plugin, allow_space=False, allow_digits=False,
           renderer=lambda content, config: _math(content, config["display_mode"]))
    md.add_render_rule("image", _image(folder))
    md.add_render_rule("table_open", lambda *a: '<div class="scroll"><table>\n')
    md.add_render_rule("table_close", lambda *a: "</table></div>\n")
    env: dict = {}
    references = _REFS.search(text)
    refs = set(re.findall(r"^\[(\d+)\] ", text[references.end():], re.M)) if references else set()
    if refs:
        text = _internal_keys(text)
    md.add_render_rule("check_open", lambda *a: '<span class="check">')
    md.add_render_rule("check_close", lambda *a: "</span>")
    tokens = _without_repeated_titles(md.parse(text, env))
    title, toc = "Report", []
    for i, token in enumerate(tokens):
        anchored = ""
        if token.type == "heading_open" and (m := _ANCHOR.search(tokens[i + 1].content)):  # "## Título {#ancora}"
            anchored = m.group(1)
            token.attrSet("id", anchored)
            inline = tokens[i + 1]
            inline.content = _ANCHOR.sub("", inline.content)
            if inline.children and inline.children[-1].type == "text":
                inline.children[-1].content = _ANCHOR.sub("", inline.children[-1].content)
        if token.type == "heading_open" and token.tag in ("h1", "h2"):
            heading = tokens[i + 1].content
            if token.tag == "h1" and title == "Report":
                title = heading
            elif token.tag == "h2":
                anchor = anchored or f"s{len(toc) + 1}"
                token.attrSet("id", anchor)
                toc.append((anchor, re.sub(r"\\(.)", r"\1", heading)))
        for child in token.children or []:
            if child.type == "link_open":
                href = str(child.attrGet("href") or "")
                if (m := re.fullmatch(r"(\w+)\.md(#[\w-]+)?", href)) and m.group(1) in REPORTS:
                    child.attrSet("href", f"{m.group(1)}.html{m.group(2) or ''}")
    _academic(tokens, refs)
    body = md.renderer.render(tokens, md.options, env)
    if len(toc) > 2:
        nav = "<nav><strong>Contents</strong><ul>" + "".join(
            f'<li><a href="#{a}">{html.escape(h)}</a></li>' for a, h in toc) + "</ul></nav>\n"
        end = body.find("</h1>")
        body = body[:end + 5] + "\n" + nav + body[end + 5:] if end >= 0 else nav + body
    return (f'<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            f'<meta http-equiv="Content-Security-Policy" content="{CSP}">\n'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>{html.escape(title)}</title>\n'
            f"<style>{STYLE}</style>\n</head>\n<body>\n<main>\n{body}</main>\n</body>\n</html>\n")


def write(source: Path) -> Path:
    """Gera `<nome>.html` ao lado do Markdown e devolve o caminho."""
    path = source.with_suffix(".html")
    path.write_text(render(source.read_text(), source.parent), encoding="utf-8")
    return path


def rebuild(folder: Path) -> list[Path]:
    """Refaz o HTML de todos os relatórios da pasta a partir dos Markdown, sem chamar modelos nem mudar o texto."""
    sources = [f for f in sorted(folder.glob("*.md")) if f.stem in REPORTS or f.with_suffix(".html").exists()]
    return [write(f) for f in sources]
