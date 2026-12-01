"""Relatórios em HTML: o Markdown gerado pelo código vira um arquivo único (figuras e script embutidos, nada externo).

Títulos, resumos e respostas vêm de artigos e da web (não confiáveis): HTML cru é escapado, só imagens da própria pasta do
relatório entram, e a política de conteúdo da página só deixa rodar o nosso `assets/report.js` (autorizado pelo hash) e
bloqueia qualquer carregamento de fora.
"""
import base64
import hashlib
import html
import re
import sqlite3
from pathlib import Path
from urllib.parse import quote

from latex2mathml.converter import convert as to_mathml
from markdown_it import MarkdownIt
from markdown_it.token import Token
from mdit_py_plugins.dollarmath import dollarmath_plugin

from . import names, obs, report_charts

# links entre eles apontam para o .html
REPORTS = ("mapping", "slr", "flow", "citations", "evidence", "prisma", "stability", "replay", "review", "review_checks", "report",
           "selection", "landscape-base", "landscape-snowball",
           "mapping-reading")
SPLIT = ("review", "slr", "mapping", "report")  # relatórios cujas tabelas longas vão para o material suplementar
SUPPLEMENT_ROWS = 30
IMAGES = {".svg": "image/svg+xml", ".png": "image/png"}
SCRIPT = (Path(__file__).parent / "assets" / "report.js").read_text(encoding="utf-8")
STYLE_VIZ = (Path(__file__).parent / "assets" / "report.css").read_text(encoding="utf-8")
CSP = ("default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'sha256-"
       + base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode() + "'")
# navegação entre os relatórios do estudo, nesta ordem
TITLES = {"report": "Study report", "landscape-base": "Landscape: databases", "landscape-snowball": "Landscape: snowballing",
          "review": "Systematic review", "slr": "Systematic review", "mapping": "Mapping study", "mapping-reading": "Reading comparison",
          "citations": "Citation graph", "selection": "Prioritised selection", "flow": "Study selection", "prisma": "PRISMA checklist",
          "evidence": "Evidence", "review_checks": "Review checks", "stability": "Stability", "replay": "Replay"}

# aparência de artigo: papel claro, serifa, texto justificado e tabelas só com filetes horizontais
STYLE = """
:root { --fg: #111418; --muted: #555d66; --rule: #1d2125; --line: #cfd4da; --soft: #f5f6f7; --link: #14467a; color-scheme: light; }
html { background: #fff; }
body { background: #fff; color: var(--fg); margin: 0; font: 17px/1.55 "Source Serif 4", "Source Serif Pro", Charter, "XCharter",
  "Libertinus Serif", "STIX Two Text", Cambria, Georgia, "Times New Roman", serif; }
main { max-width: 46rem; margin: 0 auto; padding: 3rem 1.2rem 5rem; overflow-wrap: break-word; min-width: 0; }
.page { display: grid; grid-template-columns: 17rem minmax(0, 46rem); gap: 1.5rem; justify-content: center; }
.page main { margin: 0; width: 100%; box-sizing: border-box; }
aside { position: sticky; top: 0; align-self: start; max-height: 100vh; overflow-y: auto; box-sizing: border-box;
  padding: 2rem .8rem 2rem 1rem; border-right: 1px solid var(--line); font-size: .8rem; line-height: 1.35; }
p { text-align: justify; hyphens: auto; margin: .55rem 0; }
h1 { font-size: 1.65rem; line-height: 1.3; text-align: center; margin: 0 auto 1.4rem; max-width: 40rem; }
h2 { font-size: 1.22rem; margin: 2.2rem 0 .7rem; }
h3 { font-size: 1.05rem; margin: 1.5rem 0 .5rem; }
h4, h5, h6 { font-size: 1rem; font-style: italic; margin: 1.2rem 0 .4rem; }
a { color: var(--link); text-decoration: none; } a:hover { text-decoration: underline; }
:target { background: #fff3c4; }
blockquote { margin: 1.2rem 0; padding: .5rem 1rem; border: 1px solid var(--line); border-radius: 3px; background: var(--soft);
  color: var(--muted); font-size: .86rem; } blockquote p { text-align: left; }
nav strong { display: block; margin: 1rem 0 .3rem; text-transform: uppercase; letter-spacing: .05em; font-size: .72rem; }
nav ul { margin: 0; padding: 0; list-style: none; } nav li { margin: .28rem 0; } nav ul ul { padding-left: .8rem; font-size: .95em; }
figure.table { margin: 1.6rem 0; } figcaption, .caption { display: block; font-size: .85rem; line-height: 1.35; margin: 0 0 .4rem; }
.figure { display: block; margin: 1.4rem 0; } .figure .caption { margin: .5rem 0 0; }
.supplement { font-size: .9rem; border-left: 3px solid var(--line); padding-left: .8rem; text-align: left; }
.reflinks { display: block; text-indent: 0; font-size: .82em; } .reflinks a { margin-right: .9rem; }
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
@media (max-width: 68rem) { .page { display: block; } .page main { margin: 0 auto; }
  aside { position: static; max-height: 18rem; border-right: 0; border-bottom: 1px solid var(--line); padding-top: .5rem; } }
@media (max-width: 36rem) { body { font-size: 16px; } p { text-align: left; } p.abstract { margin-left: 0; margin-right: 0; } }
@page { size: A4; margin: 22mm 20mm; }
@media print { body { font-size: 10.5pt; } main { max-width: none; padding: 0; } .page { display: block; } aside, .reflinks { display: none; } a { color: inherit; }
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


def _image(folder: Path, figures: "report_charts.Figures"):
    def render(self, tokens, i, options, env):
        token = tokens[i]
        src, alt = str(token.attrGet("src") or ""), html.escape(token.content)
        path = (folder / src).resolve()
        if "://" in src or path.suffix.lower() not in IMAGES or not path.is_relative_to(folder.resolve()) or not path.is_file():
            return f"<em>{alt}</em>"
        number = (token.meta or {}).get("n")
        shown = figures.markup(path) if number and (token.meta or {}).get("block") else None
        if not shown:
            data = base64.b64encode(path.read_bytes()).decode()
            shown = f'<img class="fit" src="data:{IMAGES[path.suffix.lower()]};base64,{data}" alt="{alt}">'
        if not number:
            return shown
        tag = "div" if token.meta.get("block") else "span"  # <div> não cabe dentro de parágrafo ou célula
        return (f'<{tag} class="figure" id="fig-{number}">{shown}<span class="caption"><b>Fig. {number}.</b> {alt}</span></{tag}>')

    return render


_REFS = re.compile(r"^#{1,6}\s+References\s*$", re.M)
_CITES = re.compile(r"\[(\d{1,4}(?:\s*[,;]\s*\d{1,4})*)\]")
_IDENT = re.compile(r"(?:\bdoi:\s?|https://doi\.org/)(10\.\d{4,9}/\S+)|(?:\barXiv:\s?|https://arxiv\.org/abs/)(\d{4}\.\d{4,5}(?:v\d+)?)")
_ENTRY = re.compile(r"^\[(\d+)\] (.*?) “(.*)”\. (.*?) ?\((\d{4}|None)\)\. (?:doi:(\S+)|arXiv:(\S+)|no identifier)\. (Reference check: .*)$")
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


def _author(name: str) -> str:
    """"Chen C.T." (Scopus) vira "C.T. Chen"; outras formas ficam como estão."""
    family, _, initials = name.strip().rpartition(" ")
    return f"{initials} {family}" if family and re.fullmatch(r"(?:-?[^\W\d_]{1,2}\.)+", initials) else name.strip()


def _bibliography(text: str, start: int) -> tuple[str, dict[str, dict]]:
    """Referências no estilo numérico da Elsevier ("[1] C.T. Chen, H.G. Mun, Título, Veículo (2025). https://doi.org/…").

    Devolve o texto e {número: {doi, title}} para os links de busca. Linha em outro formato fica como está.
    """
    out, found = [], {}
    for line in text[start:].split("\n"):
        if m := _ENTRY.match(line):
            n, authors, title, venue, year, doi, arxiv, rest = m.groups()
            authors = authors[:-1] if authors.endswith("..") else authors
            authors = ", ".join(_author(a) for a in authors.split(";") if a.strip())
            doi = _trim(doi) if doi else ""
            url = f"https://doi.org/{doi}" if doi else f"https://arxiv.org/abs/{arxiv}" if arxiv else ""
            where = " ".join(x for x in (venue, "" if year == "None" else f"({year})") if x)
            line = f"[{n}] " + ", ".join(x for x in (authors, title, where) if x) + "." + (f" {url}" if url else "") + f" {rest}"
            found[n] = {"doi": doi, "title": title}
        out.append(line)
    return text[:start] + "\n".join(out), found


def _search_links(entry: dict, eids: dict) -> list[Token]:
    links = []
    if entry["doi"]:
        links.append(("Crossref", f"https://search.crossref.org/?q={quote(entry['doi'], safe='')}"))
    if eid := eids.get(entry["doi"].lower()):
        links.append(("Scopus", f"https://www.scopus.com/record/display.uri?eid={quote(eid, safe='-.')}&origin=resultslist"))
    title = re.sub(r"[\\*_]", "", entry["title"])
    links.append(("Google Scholar", f"https://scholar.google.com/scholar?q={quote(title, safe='')}"))
    start, end = Token("reflinks_open", "span", 1), Token("reflinks_close", "span", -1)
    return [start, *[t for label, href in links for t in _link(href, label)], end]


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
            runs: list[list[int]] = []
            for n in sorted({int(x) for x in numbers}):
                if runs and n == runs[-1][-1] + 1:
                    runs[-1].append(n)
                else:
                    runs.append([n])
            parts = [_text_token("[")]
            for run in runs:  # [1,2] e [1–3]
                shown = [(run[0], ""), (run[-1], "–")] if len(run) > 2 else [(x, "," if i else "") for i, x in enumerate(run)]
                for i, (n, joined) in enumerate(shown):
                    lead = joined if i else ("," if len(parts) > 1 else "")
                    parts += ([_text_token(lead)] if lead else []) + _link(f"#ref-{n}", str(n), "cite")
            found.append((m.start(), m.end(), [*parts, _text_token("]")]))
    out, at = [], 0
    for start, end, tokens in sorted(found, key=lambda x: x[0]):
        if start >= at:
            out += [_text_token(content[at:start]), *tokens]
            at = end
    return [*out, _text_token(content[at:])] if out else []


def _academic(tokens: list, refs: set[str], entries: dict, eids: dict) -> None:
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
        if number in entries:
            children += _search_links(entries[number], eids)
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


def _plain(text: str) -> str:
    return re.sub(r"\\(.)", r"\1", _ANCHOR.sub("", text)).replace("**", "").strip()


def _numbered(tokens: list, split: str | None) -> tuple[list, list, list, list]:
    """Numera tabelas e figuras; com `split`, tira as tabelas longas. Devolve (corpo, suplemento, tabelas, figuras)."""
    body, moved, tables, figures = [], [], [], []
    label, used, i = "Table", {}, 0
    while i < len(tokens):
        token = tokens[i]
        if token.type == "heading_open":
            label = _plain(tokens[i + 1].content)
        elif token.type == "paragraph_open" and re.fullmatch(r"\*\*[^*]+\*\*", tokens[i + 1].content.strip()):
            label = _plain(tokens[i + 1].content)
        for child in token.children or []:
            if child.type == "image":
                alone = tokens[i - 1].type == "paragraph_open" and len(token.children) == 1
                if alone:  # figura sozinha vira bloco próprio, sem o <p> em volta
                    tokens[i - 1].hidden = tokens[i + 1].hidden = True
                child.meta = {"n": len(figures) + 1, "block": alone}
                figures.append((f"fig-{len(figures) + 1}", f"Fig. {len(figures) + 1}. {child.content}"))
        if token.type != "table_open":
            body.append(token)
            i += 1
            continue
        end = next(j for j in range(i, len(tokens)) if tokens[j].type == "table_close")
        rows = sum(t.type == "tr_open" for t in tokens[i:end]) - 1
        used[label] = used.get(label, 0) + 1
        caption = label + (" (continued)" if used[label] > 1 else "")
        if split and rows > SUPPLEMENT_ROWS:
            number = f"S{len(moved) + 1}"
            note = Token("supplement_note", "p", 0)
            note.meta = {"n": number, "rows": rows, "href": f"{split}#tab-{number}"}
            body.append(note)
            tables.append((note.meta["href"], f"Table {number}. {caption}"))
            token.meta = {"n": number, "caption": caption}
            moved.append(tokens[i:end + 1])
        else:
            number = str(sum(not h.startswith(f"{split}#") for h, _ in tables) + 1)
            token.meta = {"n": number, "caption": caption}
            tables.append((f"tab-{number}", f"Table {number}. {caption}"))
            body += tokens[i:end + 1]
        i = end + 1
    return body, moved, tables, figures


def _items(entries: list) -> str:
    return "".join(f'<li><a href="{html.escape(h if "#" in h else "#" + h)}">{html.escape(t)}</a></li>' for h, t in entries)


def _page(title: str, body: str, aside: str = "", data: str = "") -> str:
    main = f"<main>\n{body}</main>"
    content = f'<div class="page">\n<aside><nav>{aside}</nav></aside>\n{main}\n</div>' if aside else main
    block = f'<script type="application/json" id="lit-data">{data}</script>\n' if data else ""
    return (f'<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            f'<meta http-equiv="Content-Security-Policy" content="{CSP}">\n'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>{html.escape(title)}</title>\n'
            f"<style>{STYLE}{STYLE_VIZ}</style>\n</head>\n<body>\n{content}\n{block}<script>{SCRIPT}</script>\n</body>\n</html>\n")


def _reports(folder: Path, current: str) -> str:
    """Menu para os outros relatórios da pasta."""
    have = {f.stem for f in folder.glob("*.md")}
    if "review" in have:
        have.discard("slr")  # versão com o nome antigo
    listed = [(n, t) for n, t in TITLES.items() if n in have]
    if len(listed) < 2:
        return ""
    here = ' aria-current="page"'
    items = "".join(f'<li><a href="{n}.html"{here if n == current else ""}>{html.escape(t)}</a></li>' for n, t in listed)
    return f'<strong>Reports</strong><ul class="reports">{items}</ul>'


def _render(text: str, folder: Path, name: str = "", eids: dict | None = None,
            known: dict | None = None) -> tuple[str, str | None]:
    """(página, material suplementar ou None). `name`: nome do arquivo sem extensão."""
    md = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
    md.use(dollarmath_plugin, allow_space=False, allow_digits=False,
           renderer=lambda content, config: _math(content, config["display_mode"]))
    figures_ = report_charts.Figures(folder, lambda ident, found: _describe((known or {}).get(ident), found))
    md.add_render_rule("image", _image(folder, figures_))

    def table_open(self, tokens, i, options, env):
        meta = tokens[i].meta
        return (f'<figure class="table" id="tab-{meta["n"]}"><figcaption><b>Table {meta["n"]}.</b> {html.escape(meta["caption"])}'
                '</figcaption><div class="scroll"><table>\n')

    def note(self, tokens, i, options, env):
        meta = tokens[i].meta
        return (f'<p class="supplement">Table {meta["n"]} ({meta["rows"]} rows) is in the '
                f'<a href="{meta["href"]}">supplementary material</a>.</p>\n')

    md.add_render_rule("table_open", table_open)
    md.add_render_rule("table_close", lambda *a: "</table></div></figure>\n")
    md.add_render_rule("supplement_note", note)
    for kind, markup in (("check_open", '<span class="check">'), ("check_close", "</span>"),
                         ("reflinks_open", '<span class="reflinks">'), ("reflinks_close", "</span>")):
        md.add_render_rule(kind, lambda *a, markup=markup: markup)
    env: dict = {}
    references = _REFS.search(text)
    refs = set(re.findall(r"^\[(\d+)\] ", text[references.end():], re.M)) if references else set()
    entries: dict = {}
    if refs:
        text = _internal_keys(text)
        text, entries = _bibliography(text, _REFS.search(text).end())
    tokens = _without_repeated_titles(md.parse(text, env))
    title, toc = "Report", []  # toc: [(âncora, título, [(âncora, subtítulo)])]
    for i, token in enumerate(tokens):
        anchored = ""
        if token.type == "heading_open" and (m := _ANCHOR.search(tokens[i + 1].content)):  # "## Título {#ancora}"
            anchored = m.group(1)
            token.attrSet("id", anchored)
            inline = tokens[i + 1]
            inline.content = _ANCHOR.sub("", inline.content)
            if inline.children and inline.children[-1].type == "text":
                inline.children[-1].content = _ANCHOR.sub("", inline.children[-1].content)
        if token.type == "heading_open" and token.tag in ("h1", "h2", "h3"):
            heading = _plain(tokens[i + 1].content)
            if token.tag == "h1" and title == "Report":
                title = heading
            elif token.tag == "h2":
                anchor = anchored or f"s{len(toc) + 1}"
                token.attrSet("id", anchor)
                toc.append((anchor, heading, []))
            elif token.tag == "h3" and toc:
                anchor = anchored or f"{toc[-1][0]}-{len(toc[-1][2]) + 1}"
                token.attrSet("id", anchor)
                toc[-1][2].append((anchor, heading))
        for child in token.children or []:
            if child.type == "link_open":
                href = str(child.attrGet("href") or "")
                if (m := re.fullmatch(r"([\w-]+)\.md(#[\w-]+)?", href)) and m.group(1) in REPORTS:
                    child.attrSet("href", f"{m.group(1)}.html{m.group(2) or ''}")
    _academic(tokens, refs, entries, eids or {})
    extra = f"{name}-supplement.html" if name in SPLIT else None
    tokens, moved, tables, figures = _numbered(tokens, extra)
    body = md.renderer.render(tokens, md.options, env)
    aside = _reports(folder, name)
    if len(toc) > 2:
        aside += "<strong>Outline</strong><ul>" + "".join(
            f'<li><a href="#{a}">{html.escape(h)}</a>' + (f"<ul>{_items(sub)}</ul>" if sub else "") + "</li>"
            for a, h, sub in toc) + "</ul>"
        aside += f"<details><summary>Figures</summary><ul>{_items(figures)}</ul></details>" if figures else ""
        aside += f"<details><summary>Tables</summary><ul>{_items(tables)}</ul></details>" if tables else ""
        aside += f'<strong><a href="{extra}">Supplementary material</a></strong>' if moved else ""
    data = figures_.data() if figures_.charts else ""
    if not moved:
        return _page(title, body, aside, data), None
    parts = [f"<h1>Supplementary material</h1>\n<p>{html.escape(title)}. "
             f'<a href="{name}.html">Back to the article</a>.</p>\n']
    for group in moved:
        parts.append(md.renderer.render(group, md.options, env).replace('href="#ref-', f'href="{name}.html#ref-'))
    listed = [(h.split("#", 1)[1], t) for h, t in tables if h.startswith(f"{extra}#")]
    return _page(title, body, aside, data), _page(f"Supplementary material: {title}", "".join(parts),
                                                  _reports(folder, "") + f"<strong>Tables</strong><ul>{_items(listed)}</ul>")


def render(text: str, folder: Path) -> str:
    return _render(text, folder)[0]


def _candidates(folder: Path) -> tuple[dict, dict]:
    """({doi: eid}, {id: referência}) do banco do projeto (pasta outputs/<estudo>), só para leitura."""
    root = folder.parent.parent
    database = names.database(root)
    if not names.config(root).is_file() or not database.is_file():
        return {}, {}
    try:
        con = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
        try:
            rows = con.execute("SELECT id, doi, eid, title, authors, year, venue FROM candidates").fetchall()
        finally:
            con.close()
    except sqlite3.Error as e:
        obs.error("report.candidates", e, database=str(database))
        return {}, {}
    return ({r[1].lower(): r[2] for r in rows if r[1] and r[2]},
            {r[0]: {"doi": r[1], "title": r[3], "authors": r[4], "year": r[5], "venue": r[6]} for r in rows})


def _describe(row: dict | None, found: dict) -> dict:
    """A referência de um estudo para as figuras: o banco primeiro, completado pelo que o arquivo da figura sabe."""
    row = row or {}
    people = [_author(a) for a in str(row.get("authors") or "").split(";") if a.strip()]
    short = "" if not people else people[0] if len(people) == 1 else f"{people[0]} et al."
    doi = row.get("doi") or found.get("doi") or ""
    return {"key": str(found.get("key") or ""), "who": short, "authors": ", ".join(people),
            "title": str(row.get("title") or found.get("title") or ""), "venue": str(row.get("venue") or ""),
            "year": str(row.get("year") or found.get("year") or ""), "doi": _trim(doi) if doi else ""}


def write(source: Path) -> Path:
    """Gera `<nome>.html` (e `<nome>-supplement.html`, se houver tabelas longas) ao lado do Markdown; devolve o primeiro."""
    path = source.with_suffix(".html")
    page, supplement = _render(source.read_text(), source.parent, source.stem, *_candidates(source.parent))
    path.write_text(page, encoding="utf-8")
    extra = source.with_name(f"{source.stem}-supplement.html")
    if supplement:
        extra.write_text(supplement, encoding="utf-8")
    elif source.stem in SPLIT:
        extra.unlink(missing_ok=True)  # sobra de uma geração anterior
    return path


def rebuild(folder: Path) -> list[Path]:
    """Refaz o HTML de todos os relatórios da pasta a partir dos Markdown, sem chamar modelos nem mudar o texto."""
    sources = [f for f in sorted(folder.glob("*.md")) if (f.stem in REPORTS or f.with_suffix(".html").exists())
               and not (f.stem == "slr" and (folder / "review.md").exists())]  # a revisão antiga não parece atual
    return [write(f) for f in sources]
