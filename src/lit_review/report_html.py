"""Relatórios em HTML: o Markdown gerado pelo código vira um arquivo único (figuras embutidas, sem scripts nem nada externo).

Títulos, resumos e respostas vêm de artigos e da web (não confiáveis): HTML cru é escapado, só imagens da própria pasta do
relatório entram, e a política de conteúdo da página bloqueia scripts e qualquer carregamento de fora.
"""
import base64
import html
import re
from pathlib import Path

from latex2mathml.converter import convert as to_mathml
from markdown_it import MarkdownIt
from mdit_py_plugins.dollarmath import dollarmath_plugin

from . import obs

# links entre eles apontam para o .html
REPORTS = ("mapping", "slr", "flow", "citations", "evidence", "prisma", "stability", "replay", "review", "review_checks", "report")
IMAGES = {".svg": "image/svg+xml", ".png": "image/png"}
CSP = "default-src 'none'; img-src data:; style-src 'unsafe-inline'"

STYLE = """
:root { --bg: #ffffff; --fg: #1d2125; --muted: #5b6670; --line: #d9dee3; --soft: #f4f6f8; --link: #1f5f93; color-scheme: light dark; }
@media (prefers-color-scheme: dark) { :root { --bg: #15181b; --fg: #e3e6e9; --muted: #9aa4ad; --line: #333a41; --soft: #1f2428; --link: #7fb5e0; } }
body { background: var(--bg); color: var(--fg); font: 16px/1.6 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; margin: 0; }
main { max-width: 62rem; margin: 0 auto; padding: 2rem 1rem 4rem; overflow-wrap: break-word; }
h1 { font-size: 1.7rem; line-height: 1.25; } h2 { margin-top: 2.4rem; border-bottom: 1px solid var(--line); padding-bottom: .3rem; }
a { color: var(--link); } :target { background: var(--soft); outline: 2px solid var(--link); outline-offset: 3px; }
blockquote { margin: 1rem 0; padding: .6rem 1rem; border-left: 4px solid #c98a1b; background: var(--soft); }
nav { background: var(--soft); border-radius: 6px; padding: .6rem 1.2rem; font-size: .92rem; }
nav ul { margin: .3rem 0; padding-left: 1.2rem; }
.scroll { overflow-x: auto; margin: 1rem 0; }
table { border-collapse: collapse; font-size: .86rem; }
th, td { border: 1px solid var(--line); padding: .35rem .6rem; text-align: left; vertical-align: top; overflow-wrap: normal; }
th { background: var(--soft); }
code { background: var(--soft); border-radius: 3px; padding: .1em .3em; font-size: .88em; overflow-wrap: anywhere; }
pre { background: var(--soft); padding: .8rem; overflow-x: auto; } pre code { overflow-wrap: normal; }
figure { margin: 1rem 0; overflow-x: auto; } img { background: #fff; border-radius: 4px; max-width: none; }
img.fit { max-width: 100%; height: auto; }
math[display="block"] { margin: 1rem 0; overflow-x: auto; }
@media print { nav { display: none; } .scroll, figure { overflow: visible; } img { max-width: 100%; } table { font-size: .7rem; } }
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
        fit = "" if path.stem.startswith("citations") else ' class="fit"'  # o grafo grande rola em vez de encolher
        return f'<img{fit} src="data:{IMAGES[path.suffix.lower()]};base64,{data}" alt="{alt}">'

    return render


def render(text: str, folder: Path) -> str:
    md = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
    md.use(dollarmath_plugin, allow_space=False, allow_digits=False,
           renderer=lambda content, config: _math(content, config["display_mode"]))
    md.add_render_rule("image", _image(folder))
    md.add_render_rule("table_open", lambda *a: '<div class="scroll"><table>\n')
    md.add_render_rule("table_close", lambda *a: "</table></div>\n")
    env: dict = {}
    tokens = md.parse(text, env)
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
