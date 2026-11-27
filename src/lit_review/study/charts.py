"""Gráficos em SVG desenhados pelo código a partir das contagens (sem dependência de biblioteca de gráficos)."""
import math
import textwrap
from html import escape

FONT = 'font-family="Helvetica, Arial, sans-serif" font-size="12" fill="#1a1a1a"'
BLUE = "#2f6f9f"


def _svg(width: int, height: int, body: list[str]) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">\n'
            f'<rect width="100%" height="100%" fill="#ffffff"/>\n<g {FONT}>\n' + "\n".join(body) + "\n</g>\n</svg>\n")


def _text(x, y, s, anchor="start", extra="") -> str:
    return f'<text x="{x}" y="{y}" text-anchor="{anchor}"{extra}>{escape(str(s))}</text>'


def bars(title: str, data: list[tuple[str, int]]) -> str:
    """Barras horizontais: (rótulo, contagem)."""
    left, width, row = 230, 640, 26
    top = max([v for _, v in data] + [1])
    body = [_text(10, 20, title, extra=' font-weight="bold"')]
    for i, (label, v) in enumerate(data):
        y = 40 + i * row
        w = (width - left - 60) * v / top
        body += [_text(left - 8, y + 14, textwrap.shorten(label, 34, placeholder="…"), "end"),
                 f'<rect x="{left}" y="{y + 2}" width="{w:.1f}" height="16" fill="{BLUE}"/>', _text(left + w + 6, y + 14, v)]
    return _svg(width, 50 + row * max(len(data), 1), body)


def bubbles(title: str, rows: list[str], cols: list[str], counts: dict[tuple[str, str], int]) -> str:
    """Gráfico de bolhas (linhas x colunas); a área da bolha é proporcional à contagem. Célula vazia fica vazia."""
    left, cw, rh, top = 230, 96, 52, 40
    height = top + rh * len(rows) + 70
    width = left + cw * len(cols) + 30
    biggest = max(list(counts.values()) + [1])
    body = [_text(10, 20, title, extra=' font-weight="bold"')]
    for j, c in enumerate(cols):
        x = left + cw * j + cw / 2
        body.append(f'<line x1="{x}" y1="{top}" x2="{x}" y2="{top + rh * len(rows)}" stroke="#e4e4e4"/>')
        for k, line in enumerate(textwrap.wrap(c, 14)[:3]):
            body.append(_text(x, top + rh * len(rows) + 18 + 14 * k, line, "middle"))
    for i, r in enumerate(rows):
        y = top + rh * i + rh / 2
        body += [f'<line x1="{left}" y1="{y}" x2="{left + cw * len(cols)}" y2="{y}" stroke="#e4e4e4"/>',
                 _text(left - 8, y + 4, textwrap.shorten(r, 34, placeholder="…"), "end")]
        for j, c in enumerate(cols):
            v = counts.get((r, c), 0)
            if v:
                x = left + cw * j + cw / 2
                radius = 8 + 15 * math.sqrt(v / biggest)
                body += [f'<circle cx="{x}" cy="{y}" r="{radius:.1f}" fill="#cfe0ee" stroke="{BLUE}"/>', _text(x, y + 4, v, "middle")]
    return _svg(width, height, body)
