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


def _rings(nodes: list[dict]) -> list[tuple[float, list[dict]]]:
    """Anéis de dentro para fora: um nível por número de citações recebidas; sem citação e depois sem ligação por último."""
    def level(n):
        return (0, -n["cited"]) if n["cited"] else (1, 0) if n["cites"] else (2, 0)

    rings: list[tuple[float, list[dict]]] = []
    radius = 0.0
    for key in sorted({level(n) for n in nodes}):
        rest = sorted((n for n in nodes if level(n) == key), key=lambda n: (-n["cites"], n["key"]))
        space, gap = (125, 78) if key[0] == 0 else (19, 125 if key[0] == 1 else 135)  # rótulo horizontal ou radial
        while rest:
            if rings:
                radius += gap
            elif len(rest) > 1:  # empate no topo: um anel pequeno em volta do centro
                radius = max(70.0, space * len(rest) / math.tau)
            if key[0]:
                radius = max(radius, min(len(rest), 150) * space / math.tau)
            room = max(1, int(math.tau * radius // space))
            rings.append((radius, rest[:room]))
            rest = rest[room:]
    return rings


def layout(nodes: list[dict], edges: list[tuple]) -> tuple[float, dict]:
    """(meio lado do desenho, {id: (x, y, raio do círculo, ângulo, nó)}) do grafo circular."""
    biggest = max([n["cited"] for n in nodes] + [1])
    rings = _rings(nodes)
    half = (rings[-1][0] if rings else 0) + 150
    at: dict = {}
    angle: dict = {}
    beside: dict = {}
    for a, b, _ in edges:
        beside.setdefault(a, []).append(b)
        beside.setdefault(b, []).append(a)
    for number, (radius, ring) in enumerate(rings):
        step = math.tau / len(ring)

        def wanted(n):  # direção média dos vizinhos já colocados, para encurtar as setas
            near = [angle[o] for o in beside.get(n["id"], ()) if o in angle]
            if not near:
                return None
            return math.atan2(sum(map(math.sin, near)), sum(map(math.cos, near))) % math.tau

        want = {n["id"]: wanted(n) for n in ring}
        order = sorted(ring, key=lambda n: (want[n["id"]] is None, want[n["id"]] or 0, -n["cites"], n["key"]))
        shift = [want[n["id"]] - step * i for i, n in enumerate(order) if want[n["id"]] is not None]
        start = (math.atan2(sum(map(math.sin, shift)), sum(map(math.cos, shift))) if shift
                 else -math.pi / 2 + 0.4 * number)
        for i, n in enumerate(order):
            t = (start + step * i) % math.tau
            if radius:
                angle[n["id"]] = t
            at[n["id"]] = (half + radius * math.cos(t), half + radius * math.sin(t),
                           6 + 14 * math.sqrt(n["cited"] / biggest) if n["cited"] else 5, t, n)
    return half, at


def spiral(nodes: list[dict]) -> tuple[float, dict]:
    """Como `layout`, para grafos grandes: espiral compacta (girassol) com os mais citados no centro; cada círculo ocupa
    uma área proporcional ao seu tamanho, sem anéis vazios entre níveis de citação."""
    biggest = max([n["cited"] for n in nodes] + [1])
    order = sorted(nodes, key=lambda n: (-n["cited"], -n["cites"], n["id"]))
    placed, area = [], 0.0
    for i, n in enumerate(order):
        r = 7 + 27 * math.sqrt(n["cited"] / biggest) if n["cited"] else 6
        room = (r + 9) ** 2 * 1.5
        radius = math.sqrt(area + room / 2) if i else 0.0
        area += room
        placed.append((radius, i * math.pi * (3 - math.sqrt(5)), r, n))
    half = (placed[-1][0] if placed else 0) + 60
    return half, {n["id"]: (half + d * math.cos(t), half + d * math.sin(t), r, t % math.tau, n) for d, t, r, n in placed}


def citations(nodes: list[dict], edges: list[tuple], large: bool = False) -> str:
    """Grafo de citações circular: os mais citados no centro; a área do círculo cresce com as citações recebidas.
    `large`: grafo de todo o levantamento (espiral; nomes só nos mais citados)."""
    half, at = spiral(nodes) if large else layout(nodes, edges)
    named = {n["id"] for n in sorted(nodes, key=lambda n: (-n["cited"], n["id"]))[:25]}
    body = ['<defs><marker id="a" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto">'
            '<path d="M0 0L8 4L0 8z" fill="#7a8791"/></marker></defs>', _text(10, 20, "Citation graph", extra=' font-weight="bold"')]
    for a, b, _ in edges:
        (x1, y1, r1, *_a), (x2, y2, r2, *_b) = at[a], at[b]
        d = math.dist((x1, y1), (x2, y2)) or 1
        ux, uy = (x2 - x1) / d, (y2 - y1) / d
        body.append(f'<path d="M{x1 + ux * r1:.1f} {y1 + uy * r1:.1f}L{x2 - ux * (r2 + 1):.1f} {y2 - uy * (r2 + 1):.1f}" '
                    'fill="none" stroke="#7a8791" stroke-opacity="0.4" marker-end="url(#a)"/>')
    halo = ' paint-order="stroke" stroke="#ffffff" stroke-width="3"'
    for x, y, r, t, n in at.values():
        dash = "" if n["listed"] else ' stroke-dasharray="3 2"'
        body.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}" fill="{"#cfe0ee" if n["cited"] else "#eef1f3"}" '
                    f'stroke="{BLUE}"{dash}><title>{escape(n["key"])}: cited by {n["cited"]}</title></circle>')
        label = textwrap.shorten(n["key"], 30, placeholder="…")
        if large and n["id"] not in named:
            continue
        if n["cited"]:  # número dentro do círculo, chave embaixo
            body += [_text(f"{x:.1f}", f"{y + 4:.1f}", n["cited"], "middle"),
                     _text(f"{x:.1f}", f"{y + r + 13:.1f}", label, "middle", halo)]
        else:  # chave na direção do raio, para fora
            deg, left = math.degrees(t), math.pi / 2 < t < 3 * math.pi / 2
            lx, ly = x + (r + 4) * math.cos(t), y + (r + 4) * math.sin(t)
            body.append(_text(f"{lx:.1f}", f"{ly:.1f}", label, "end" if left else "start",
                              f' font-size="10" dominant-baseline="middle" transform="rotate({deg - 180 if left else deg:.1f} '
                              f'{lx:.1f} {ly:.1f})"'))
    size = max(round(2 * half), 260)
    return _svg(size, size, body)


# cor de cada tema (sempre junto do número): paleta categórica na ordem validada
THEMES = ("#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647")


def map_points(points: list, width: int = 900) -> dict:
    """{id: (x, y, tema)} no desenho, a partir de [[id, x, y, tema]] em coordenadas livres."""
    xs, ys = [p[1] for p in points], [p[2] for p in points]
    span = max(max(xs) - min(xs), max(ys) - min(ys)) or 1
    scale = (width - 60) / span
    left, top = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
    return {i: (width / 2 + (x - left) * scale, width / 2 + (y - top) * scale, g) for i, x, y, g in points}


def centres(at: dict) -> dict:
    """Onde escrever o número de cada tema: a mediana dos seus pontos."""
    groups: dict = {}
    for x, y, g in at.values():
        groups.setdefault(g, ([], []))
        groups[g][0].append(x)
        groups[g][1].append(y)
    return {g: (sorted(xs)[len(xs) // 2], sorted(ys)[len(ys) // 2]) for g, (xs, ys) in groups.items()}


def theme_map(title: str, points: list, groups: list[str]) -> str:
    at = map_points(points)
    height = 900 + 20 * len(groups) + 10
    body = [_text(10, 20, title, extra=' font-weight="bold"')]
    body += [f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{THEMES[g % 8]}" fill-opacity="0.75"/>' for x, y, g in at.values()]
    halo = ' paint-order="stroke" stroke="#ffffff" stroke-width="5" font-size="18" font-weight="bold"'
    body += [_text(f"{x:.1f}", f"{y:.1f}", f"T{g + 1}", "middle", halo) for g, (x, y) in sorted(centres(at).items())]
    for g, name in enumerate(groups):
        y = 910 + 20 * g
        body += [f'<circle cx="20" cy="{y - 4}" r="6" fill="{THEMES[g % 8]}"/>', _text(34, y, name)]
    return _svg(900, height, body)


def threshold(nodes: list[dict], most: int = 150) -> int:
    """Menor número de citações que deixa no máximo `most` registros à mostra de início."""
    for least in range(0, max([n["cited"] for n in nodes] + [0]) + 1):
        if sum(n["cited"] >= least for n in nodes) <= most:
            return least
    return 1


def shown_graph(spec: dict) -> tuple[list[dict], list[tuple]]:
    nodes = [n for n in spec["nodes"] if n["cited"] >= spec["least"]]
    ids = {n["id"] for n in nodes}
    return nodes, [(a, b, []) for a, b in spec["edges"] if a in ids and b in ids]


def from_spec(spec: dict) -> str:
    """O SVG de uma figura descrita em dados (as do panorama)."""
    if spec["kind"] == "graph":  # a imagem parada mostra só os mais citados; o resto fica para a versão interativa
        return citations(*shown_graph(spec), large=True)
    if spec["kind"] == "bars":
        return bars(spec["title"], [(label, len(ids)) for label, ids in spec["rows"]])
    if spec["kind"] == "bubbles":
        return bubbles(spec["title"], spec["rows"], spec["cols"], {(r, c): len(ids) for r, c, ids in spec["cells"]})
    return theme_map(spec["title"], spec["points"], spec["groups"])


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
