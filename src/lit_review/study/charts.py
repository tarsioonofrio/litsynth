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


def citations(nodes: list[dict], edges: list[tuple]) -> str:
    """Grafo de citações em ordem cronológica: uma coluna por ano; a área do círculo cresce com as citações recebidas."""
    years = sorted({n["year"] for n in nodes if n["year"]}) + ([None] if any(not n["year"] for n in nodes) else [])
    columns = [[n for n in nodes if (n["year"] or None) == y] for y in years]
    row: dict = {}
    for column in columns:  # da esquerda para a direita: perto do que se cita; sem ligação nenhuma, no fim
        def place(n):
            near = [row[b] for a, b, _ in edges if a == n["id"] and b in row] + [row[a] for a, b, _ in edges if b == n["id"] and a in row]
            linked = bool(n["cited"] or n["cites"])
            return (not linked, sum(near) / len(near) if near else -n["cited"], -n["cited"], n["key"])

        column.sort(key=place)
        row |= {n["id"]: i for i, n in enumerate(column)}
    cw, rh, left, top = max(200, 840 // max(len(years) - 1, 1)) if len(years) < 5 else 200, 58, 100, 66
    width = left * 2 + cw * max(len(years) - 1, 0)
    height = top + rh * max([len(c) for c in columns] + [1])
    biggest = max([n["cited"] for n in nodes] + [1])
    at = {n["id"]: (left + cw * j, top + rh * i, 6 + 12 * math.sqrt(n["cited"] / biggest), n)
          for j, column in enumerate(columns) for i, n in enumerate(column)}
    body = ['<defs><marker id="a" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto">'
            '<path d="M0 0L8 4L0 8z" fill="#7a8791"/></marker></defs>', _text(10, 20, "Citation graph", extra=' font-weight="bold"')]
    body += [_text(left + cw * j, 40, y or "no year", "middle") for j, y in enumerate(years)]
    for a, b, _ in edges:
        (x1, y1, r1, _n), (x2, y2, r2, _m) = at[a], at[b]
        if x1 == x2:  # mesmo ano: arco pelo lado
            c1, c2 = (x1 + 70, y1), (x2 + 70, y2)
        else:
            c1, c2 = ((x1 + x2) / 2, y1), ((x1 + x2) / 2, y2)

        def edge(x, y, towards, r):
            d = math.dist((x, y), towards) or 1
            return x + (towards[0] - x) * r / d, y + (towards[1] - y) * r / d

        (sx, sy), (ex, ey) = edge(x1, y1, c1, r1), edge(x2, y2, c2, r2 + 1)
        body.append(f'<path d="M{sx:.1f} {sy:.1f}C{c1[0]:.1f} {c1[1]:.1f} {c2[0]:.1f} {c2[1]:.1f} {ex:.1f} {ey:.1f}" fill="none" '
                    'stroke="#7a8791" stroke-opacity="0.55" marker-end="url(#a)"/>')
    for x, y, r, n in at.values():
        dash = "" if n["listed"] else ' stroke-dasharray="3 2"'
        body += [f'<circle cx="{x}" cy="{y}" r="{r:.1f}" fill="{"#cfe0ee" if n["cited"] else "#eef1f3"}" stroke="{BLUE}"{dash}>'
                 f'<title>{escape(n["key"])}: cited by {n["cited"]}</title></circle>',
                 _text(x, y + r + 13, textwrap.shorten(n["key"], 30, placeholder="…"), "middle",
                       ' paint-order="stroke" stroke="#ffffff" stroke-width="3"')]
    return _svg(max(width, 260), height, body)


def flow(main: list[tuple[str, list[str]]], side: dict[int, tuple[str, list[str]]]) -> str:
    """Diagrama de fluxo: caixas principais de cima para baixo; `side[i]` é o que sai ao lado da caixa i."""
    width, box, gap, line = 330, 20, 34, 17

    def lines(content: list[str]) -> list[str]:
        return [x for item in content for x in textwrap.wrap(item, 46) or [""]]

    body, y = [], 20
    for i, (title, content) in enumerate(main):
        cells = [(20, title, lines(content))] + ([(20 + width + 60, side[i][0], lines(side[i][1]))] if i in side else [])
        height = box + line * (1 + max(len(c[2]) for c in cells))
        for x, head, rows in cells:
            body.append(f'<rect x="{x}" y="{y}" width="{width}" height="{box + line * (1 + len(rows))}" rx="4" fill="#eef3f7" '
                        f'stroke="{BLUE}"/>')
            body.append(_text(x + width / 2, y + 22, head, "middle", ' font-weight="bold"'))
            body += [_text(x + width / 2, y + 22 + line * (k + 1), r, "middle") for k, r in enumerate(rows)]
        if i in side:
            body.append(f'<path d="M{20 + width} {y + 28}H{20 + width + 52}m-7 -4l7 4l-7 4" fill="none" stroke="#5b6670"/>')
        if i < len(main) - 1:
            mid, bottom = 20 + width / 2, y + box + line * (1 + len(cells[0][2]))
            body.append(f'<path d="M{mid} {bottom}V{y + height + gap - 1}m-4 -7l4 7l4 -7" fill="none" stroke="#5b6670"/>')
        y += height + gap
    return _svg(20 * 2 + width * 2 + 60, y, body)
