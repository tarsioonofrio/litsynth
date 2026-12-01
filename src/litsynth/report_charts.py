"""Figuras interativas do relatório HTML, desenhadas a partir dos arquivos do estudo (sem banco novo e sem modelos).

O grafo de citações vem de `citations.graphml`; os gráficos do mapeamento, de `mapping.csv` e `facets.json`. Um gráfico só
vira interativo quando os dados reproduzem exatamente a figura gravada ao lado do texto; senão, a imagem original é mostrada,
para o gráfico nunca contradizer os números do relatório. O comportamento (passar o mouse, zoom) está em `assets/report.js`.
Títulos, autores e trechos vêm de artigos (não confiáveis): tudo é escapado aqui e inserido como texto pelo script.
"""
import csv
import json
import math
import re
import textwrap
import xml.etree.ElementTree as ET
from collections import Counter
from html import escape
from pathlib import Path

from . import obs
from .study import charts

NOT_REPORTED = "not reported"  # o mesmo de study/mapping.py
_GRAPHML = {"g": "http://graphml.graphdrawing.org/xmlns"}


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _n(x: float) -> str:
    return f"{x:.1f}".removesuffix(".0")


class Figures:
    """Uma página: guarda os estudos citados pelas figuras e os dados que vão para o script."""

    def __init__(self, folder: Path, describe):
        """`describe(id, o que o arquivo sabe)` devolve a referência do estudo para mostrar."""
        self.folder, self.describe = folder, describe
        self.studies: dict[str, dict] = {}
        self.charts: dict[str, dict] = {}
        self.quotes: dict[str, dict] = {}  # {id: {"faceta\tcategoria": [trecho, página]}}, uma vez por página
        self._mapping: dict | None = None

    def markup(self, path: Path) -> str | None:
        """O HTML interativo da figura, ou None para mostrar a imagem."""
        if path.parent != (self.folder / "figures").resolve() or path.suffix != ".svg":
            return None
        try:
            if path.name == "citations.svg":
                return self._graph(path)
            if path.with_suffix(".json").is_file():
                return self._spec(path)
            return self._chart(path)
        except (OSError, ValueError, KeyError, ET.ParseError, csv.Error) as e:
            obs.error("report.figure", e, figure=str(path))
            return None

    def data(self) -> str:
        """JSON seguro para dentro de <script type="application/json">."""
        text = json.dumps({"studies": self.studies, "quotes": self.quotes, "charts": self.charts}, ensure_ascii=False,
                          separators=(",", ":"))
        return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")

    def _study(self, ident: int, known: dict) -> str:
        if str(ident) not in self.studies:
            self.studies[str(ident)] = self.describe(ident, known)
        return str(ident)

    # ------------------------------------------------------------ grafo de citações

    def _graph(self, path: Path) -> str | None:
        source = self.folder / "citations.graphml"
        if not source.is_file():
            return None
        tree = ET.parse(source)
        # contorno tracejado = sem lista de referências: está só na figura gravada
        unlisted = set(re.findall(r'stroke-dasharray="3 2"><title>([^<]*): cited by', path.read_text(encoding="utf-8")))
        nodes = []
        for node in tree.findall(".//g:node", _GRAPHML):
            d = {x.get("key"): x.text or "" for x in node.findall("g:data", _GRAPHML)}
            nodes.append({"id": int(node.get("id")[1:]), "key": d.get("label", ""), "title": d.get("title", ""),
                          "year": d.get("year"), "doi": d.get("doi"), "cited": int(d.get("cited") or 0)})
        edges = [(int(e.get("source")[1:]), int(e.get("target")[1:]), []) for e in tree.findall(".//g:edge", _GRAPHML)]
        ids = {n["id"] for n in nodes}
        if not nodes or any(a not in ids or b not in ids for a, b, _ in edges):
            return None
        out = Counter(a for a, _, _ in edges)
        for n in nodes:
            n["cites"] = out[n["id"]]
            n["listed"] = escape(n["key"]) not in unlisted
        return self._network(nodes, edges)

    def _network(self, nodes: list[dict], edges: list[tuple], colors: dict | None = None) -> str:
        """Grafo circular interativo. `colors` (panorama): temas, resultados da seleção e o mínimo de citações inicial."""
        half, at = charts.spiral(nodes) if colors else charts.layout(nodes, edges)
        size = max(round(2 * half), 260)
        cid = f"c{len(self.charts) + 1}"
        body = ['<defs>' + "".join(
            f'<marker id="{cid}-{kind}" class="arrow {kind}" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" '
            'markerHeight="7" orient="auto"><path d="M0 0L8 4L0 8z"/></marker>' for kind in ("all", "out", "in")) + '</defs>',
            '<g class="edges">']
        for a, b, _ in edges:
            (x1, y1, r1, *_x), (x2, y2, r2, *_y) = at[a], at[b]
            d = math.dist((x1, y1), (x2, y2)) or 1
            ux, uy = (x2 - x1) / d, (y2 - y1) / d
            body.append(f'<path class="edge" data-a="{a}" data-b="{b}" marker-end="url(#{cid}-all)" '
                        f'd="M{_n(x1 + ux * r1)} {_n(y1 + uy * r1)}L{_n(x2 - ux * (r2 + 1))} {_n(y2 - uy * (r2 + 1))}"/>')
        body.append('</g><g class="nodes">')
        linked = {x for a, b, _ in edges for x in (a, b)}
        for x, y, r, t, n in at.values():
            ident = self._study(n["id"], n)
            kind = " ".join(k for k, on in (("node", True), ("cited", n["cited"]), ("lone", n["id"] not in linked),
                                            ("unlisted", not n["listed"])) if on)
            extra = f' data-cited="{n["cited"]}"'
            if colors:
                if n["theme"] is not None:
                    extra += f' data-theme="{n["theme"] % 8}"'
                extra += f' data-outcome="{n["outcome"] % 8}"' 
            label = escape(textwrap.shorten(n["key"], 30, placeholder="…"))
            name = escape(f'{n["key"]}: {n["title"]}. Cited by {n["cited"]} and cites {n["cites"]} studies in this set.')
            if colors and not n["cited"]:
                text = (f'<text class="label minor" x="{_n(x)}" y="{_n(y + r + 11)}" text-anchor="middle">{label}</text>')
            elif n["cited"]:
                text = (f'<text class="count" x="{_n(x)}" y="{_n(y + 4)}" text-anchor="middle">{n["cited"]}</text>'
                        f'<text class="label" x="{_n(x)}" y="{_n(y + r + 13)}" text-anchor="middle">{label}</text>')
            else:  # chave na direção do raio, para fora
                deg, left = math.degrees(t), math.pi / 2 < t < 3 * math.pi / 2
                lx, ly = x + (r + 4) * math.cos(t), y + (r + 4) * math.sin(t)
                text = (f'<text class="label minor" x="{_n(lx)}" y="{_n(ly)}" text-anchor="{"end" if left else "start"}" '
                        f'dominant-baseline="middle" transform="rotate({_n(deg - 180 if left else deg)} {_n(lx)} {_n(ly)})">'
                        f'{label}</text>')
            tab = 0 if not colors else -1  # milhares de nós não entram na ordem do teclado: use a busca
            body.append(f'<g class="{kind}" data-id="{ident}"{extra} data-x="{_n(x)}" data-y="{_n(y)}" tabindex="{tab}" role="button" '
                        f'aria-label="{name}"><circle class="hit" cx="{_n(x)}" cy="{_n(y)}" r="{_n(max(r + 3, 10))}"/>'
                        f'<circle class="dot" cx="{_n(x)}" cy="{_n(y)}" r="{_n(r)}"/>{text}</g>')
        body.append("</g>")
        self.charts[cid] = {"kind": "graph", "size": size, "edges": [[a, b] for a, b, _ in edges]}
        lone = len(nodes) - len(linked)
        controls, paint = "", ""
        if colors:
            self.charts[cid] |= {"themes": colors["themes"], "outcomes": colors["outcomes"]}
            most = max(n["cited"] for n in nodes)
            controls = (f'<label>Cited at least <input type="range" class="viz-least" min="0" max="{most}" value="{colors["least"]}">'
                        f' <output class="viz-shown"></output></label>'
                        '<label>Colour by <select class="viz-colour">'
                        + ('<option value="theme">theme</option>' if colors["themes"] else "")
                        + '<option value="outcome">selection outcome</option></select></label>')
            paint = " network"
        return (f'<div class="viz graph{paint}" data-chart="{cid}">'
                '<div class="viz-tools js-only">'
                '<input type="search" class="viz-search" placeholder="Search author, title or year" aria-label="Search studies">'
                '<span class="viz-found" aria-live="polite"></span>'
                + (f'<label><input type="checkbox" class="viz-linked"> Hide {lone} unlinked</label>' if lone and linked else "")
                + controls
                + '<span class="viz-buttons"><button type="button" data-act="out" title="Zoom out (−)">−</button>'
                '<button type="button" data-act="in" title="Zoom in (+)">+</button>'
                '<button type="button" data-act="fit" title="Show the whole graph (0)">Reset</button>'
                '<button type="button" data-act="full" title="Full screen">Full screen</button></span></div>'
                '<div class="viz-stage"><svg xmlns="http://www.w3.org/2000/svg" '
                f'viewBox="0 0 {size} {size}" role="group" aria-label="Citation graph of {len(nodes)} studies">'
                + "".join(body) +
                '</svg><div class="viz-hint js-only" aria-hidden="true">Click the graph, then scroll to zoom · drag to move</div>'
                '<div class="viz-panel" hidden></div></div>'
                '<div class="viz-legend"><span class="viz-colours"></span>'
                '<span><i class="key node-key"></i>number = citations received in this set</span>'
                '<span><i class="key dash-key"></i>no reference list</span>'
                '<span class="js-only"><i class="key out-key"></i>cites</span>'
                '<span class="js-only"><i class="key in-key"></i>cited by (selected study)</span></div></div>')

    # ------------------------------------------------------------ figuras com dados ao lado (panorama)

    def _spec(self, path: Path) -> str | None:
        spec = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        if charts.from_spec(spec) != path.read_text(encoding="utf-8"):
            obs.event("report_figure_static", figure=path.name, reason="os dados atuais não reproduzem a figura")
            return None
        if spec["kind"] == "map":
            return self._map(spec)
        if spec["kind"] == "graph":
            edges = [(a, b, []) for a, b in spec["edges"]]
            return self._network([dict(n) for n in spec["nodes"]], edges, spec)
        if spec["kind"] == "bars":
            total = len({i for _, ids in spec["rows"] for i in ids})
            return self._bars(spec["title"], [(label, ids, None) for label, ids in spec["rows"]], total)
        total = len({i for *_, ids in spec["cells"] for i in ids})
        cells = {(r, c): ids for r, c, ids in spec["cells"]}
        return self._bubbles(spec["title"], spec["rows"], spec["cols"], cells, (None, None), total)

    def _map(self, spec: dict) -> str:
        at = charts.map_points(spec["points"])
        cid = f"c{len(self.charts) + 1}"
        names = spec["groups"]
        body = ['<g class="nodes">']
        for i, (x, y, g) in at.items():
            ident = self._study(i, {})
            name = escape(f'{self.studies[ident].get("title", "")}. Theme T{g + 1}.')
            body.append(f'<g class="node g{g % 8}" data-id="{ident}" data-g="{g}" data-x="{_n(x)}" data-y="{_n(y)}" tabindex="-1" '
                        f'role="button" aria-label="{name}"><circle class="dot" cx="{_n(x)}" cy="{_n(y)}" r="4"/></g>')
        body.append('</g><g class="themes">')
        body += [f'<text class="theme" x="{_n(x)}" y="{_n(y)}" text-anchor="middle">T{g + 1}</text>'
                 for g, (x, y) in sorted(charts.centres(at).items())]
        body.append("</g>")
        self.charts[cid] = {"kind": "graph", "map": True, "size": 900, "edges": [], "groups": names}
        sizes = Counter(g for *_, g in at.values())
        keys = "".join(f'<button type="button" class="theme-key g{g % 8}" data-g="{g}" aria-pressed="false">'
                       f'<i class="key"></i>{escape(name)} ({sizes[g]})</button>' for g, name in enumerate(names))
        return (f'<div class="viz graph map" data-chart="{cid}">'
                '<div class="viz-tools js-only">'
                '<input type="search" class="viz-search" placeholder="Search author, title or year" aria-label="Search records">'
                '<span class="viz-found" aria-live="polite"></span>'
                '<span class="viz-buttons"><button type="button" data-act="out" title="Zoom out (−)">−</button>'
                '<button type="button" data-act="in" title="Zoom in (+)">+</button>'
                '<button type="button" data-act="fit" title="Show everything (0)">Reset</button>'
                '<button type="button" data-act="full" title="Full screen">Full screen</button></span></div>'
                '<div class="viz-stage"><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 900 900" role="group" '
                f'aria-label="Theme map of {len(at)} records">' + "".join(body) +
                '</svg><div class="viz-hint js-only" aria-hidden="true">Click the map, then scroll to zoom · drag to move</div>'
                f'<div class="viz-panel" hidden></div></div><div class="viz-legend">{keys}</div></div>')

    # ------------------------------------------------------------ gráficos do mapeamento

    def _load(self) -> dict | None:
        """mapping.csv e facets.json: {facets, papers: {id: {year, title, values: {faceta: {categoria: (trecho, página)}}}}}."""
        if self._mapping is None:
            table, scheme = self.folder / "mapping.csv", self.folder / "facets.json"
            if not table.is_file() or not scheme.is_file():
                self._mapping = {}
                return None
            s = json.loads(scheme.read_text(encoding="utf-8"))
            papers: dict[int, dict] = {}
            csv.field_size_limit(10_000_000)
            with table.open(newline="", encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    paper = papers.setdefault(int(row["id"]), {"title": row["title"], "year": int(row["year"] or 0), "values": {}})
                    ok = row["verified"] not in ("0", "False", "")
                    paper["values"].setdefault(row["facet"], {}).setdefault(
                        row["category"] if ok else "unverified", (row["quote"] if ok else "", row["page"] if ok else ""))
            self._mapping = {"facets": s["facets"], "crosses": s.get("crosses", []), "papers": papers}
        return self._mapping or None

    def _chart(self, path: Path) -> str | None:
        m = self._load()
        if not m:
            return None
        papers = m["papers"]
        years = [str(y) for y in sorted({p["year"] for p in papers.values() if p["year"]})]

        def having(facet: str) -> dict[str, list[int]]:
            out: dict[str, list[int]] = {}
            for i, p in sorted(papers.items()):
                for category in p["values"].get(facet, {}):
                    out.setdefault(category, []).append(i)
            return out

        def categories(f: dict, got: dict) -> list[str]:
            return [c for c in [*f["categories"], NOT_REPORTED, "unverified"] if c in got or c in f["categories"]]

        saved = path.read_text(encoding="utf-8")
        if path.stem == "years":
            rows = [(y, [i for i, p in sorted(papers.items()) if str(p["year"]) == y]) for y in years]
            if charts.bars("Studies per year", [(y, len(ids)) for y, ids in rows]) == saved:
                return self._bars("Studies per year", [(y, ids, None) for y, ids in rows])
        for f in m["facets"]:
            name = f["name"]
            got = having(name)
            cats = categories(f, got)
            if path.stem == _slug(name):
                if charts.bars(name, [(c, len(got.get(c, []))) for c in cats]) == saved:
                    return self._bars(name, [(c, got.get(c, []), name) for c in cats])
            if path.stem == f"{_slug(name)}-by-year":
                cells = {(c, y): [i for i in got.get(c, []) if str(papers[i]["year"]) == y] for c in cats for y in years}
                title = f"{name} by year"
                if charts.bubbles(title, cats, years, {k: len(v) for k, v in cells.items() if v}) == saved:
                    return self._bubbles(title, cats, years, cells, (name, None))
        by_name = {f["name"]: f for f in m["facets"]}
        for a, b in m["crosses"]:
            if path.stem != f"{_slug(a)}-x-{_slug(b)}":
                continue
            ga, gb = having(a), having(b)
            ra, rb = categories(by_name[a], ga), categories(by_name[b], gb)
            cells = {(x, y): sorted(set(ga.get(x, [])) & set(gb.get(y, []))) for x in ra for y in rb}
            if charts.bubbles(f"{a} × {b}", ra, rb, {k: len(v) for k, v in cells.items() if v}) == saved:
                return self._bubbles(f"{a} × {b}", ra, rb, cells, (a, b))
        obs.event("report_figure_static", figure=path.name, reason="os dados atuais não reproduzem a figura")
        return None

    def _mark(self, marks: list, label: str, ids: list[int], facets: list[tuple[str, str]]) -> int:
        """Registra o que uma barra ou bolha representa; `facets`: [(faceta, categoria)] para mostrar o trecho de cada estudo."""
        papers = (self._mapping or {}).get("papers", {})
        for i in ids:
            self._study(i, papers.get(i, {}))
            for facet, category in facets:
                quote = papers[i]["values"].get(facet, {}).get(category)
                if quote and quote[0]:
                    self.quotes.setdefault(str(i), {})[f"{facet}\t{category}"] = list(quote)
        marks.append({"label": label, "ids": [str(i) for i in ids], "facets": [list(f) for f in facets]})
        return len(marks) - 1

    def _wrap(self, title: str, width: int, height: int, body: list[str], marks: list, total: int | None = None) -> str:
        cid = f"c{len(self.charts) + 1}"
        total = total if total is not None else len(self._mapping["papers"])
        self.charts[cid] = {"kind": "marks", "title": title, "total": total, "marks": marks}
        return (f'<div class="viz chart" data-chart="{cid}"><div class="scroll"><svg xmlns="http://www.w3.org/2000/svg" '
                f'viewBox="0 0 {width} {height}" style="max-width:{width}px;min-width:{min(width, 480)}px" role="group" '
                f'aria-label="{escape(title)}">' + "".join(body) +
                '</svg></div><div class="viz-note js-only">Point to a mark to see its studies; click to list them.</div>'
                '<div class="viz-list" hidden></div></div>')

    def _bars(self, title: str, rows: list[tuple], total: int | None = None) -> str:
        left, cut = _labels([label for label, *_ in rows])
        width, row = left + 410, 26
        top = max([len(ids) for _, ids, _ in rows] + [1])
        body, marks = [], []
        for i, (label, ids, facet) in enumerate(rows):
            y = 8 + i * row
            w = (width - left - 60) * len(ids) / top
            k = self._mark(marks, label, ids, [(facet, label)] if facet else [])
            attrs = f' data-m="{k}" tabindex="0" role="button" aria-label="{escape(label)}: {len(ids)} studies"' if ids else ""
            body.append(
                f'<g class="mark"{attrs}><rect class="hit" x="0" y="{y - 3}" width="{width}" height="{row}"/>'
                f'<text x="{left - 8}" y="{y + 14}" text-anchor="end">{escape(textwrap.shorten(label, cut, placeholder="…"))}</text>'
                + (f'<path class="bar" d="{_bar(left, y + 2, w, 16)}"/>' if ids else "")
                + f'<text class="value" x="{_n(left + w + 6)}" y="{y + 14}">{len(ids)}</text></g>')
        body.append(f'<line class="axis" x1="{left}" y1="4" x2="{left}" y2="{8 + row * max(len(rows), 1)}"/>')
        return self._wrap(title, width, 14 + row * max(len(rows), 1), body, marks, total)

    def _bubbles(self, title: str, rows: list[str], cols: list[str], cells: dict, facets: tuple,
                 total: int | None = None) -> str:
        left, cut = _labels(rows)
        cw, rh, top = 96, 52, 8
        height = top + rh * len(rows) + 62
        width = left + cw * len(cols) + 30
        biggest = max([len(v) for v in cells.values()] + [1])
        body, marks = [], []
        for j, c in enumerate(cols):
            x = left + cw * j + cw / 2
            body.append(f'<line class="grid" x1="{_n(x)}" y1="{top}" x2="{_n(x)}" y2="{top + rh * len(rows)}"/>')
            body += [f'<text x="{_n(x)}" y="{top + rh * len(rows) + 18 + 14 * k}" text-anchor="middle">{escape(line)}</text>'
                     for k, line in enumerate(textwrap.wrap(c, 14)[:3])]
        for i, r in enumerate(rows):
            y = top + rh * i + rh / 2
            body += [f'<line class="grid" x1="{left}" y1="{_n(y)}" x2="{left + cw * len(cols)}" y2="{_n(y)}"/>',
                     f'<text x="{left - 8}" y="{_n(y + 4)}" text-anchor="end">'
                     f'{escape(textwrap.shorten(r, cut, placeholder="…"))}</text>']
        for i, r in enumerate(rows):
            y = top + rh * i + rh / 2
            for j, c in enumerate(cols):
                ids = cells.get((r, c), [])
                if not ids:
                    continue
                x = left + cw * j + cw / 2
                a, b = facets
                shown = [(a, r), (b, c)] if b else [(a, r)] if a else []
                k = self._mark(marks, f"{r} × {c}" if b or not a else f"{r}, {c}", ids, shown)
                radius = 8 + 15 * math.sqrt(len(ids) / biggest)
                body.append(f'<g class="mark" data-m="{k}" tabindex="0" role="button" '
                            f'aria-label="{escape(marks[k]["label"])}: {len(ids)} studies">'
                            f'<circle class="bubble" cx="{_n(x)}" cy="{_n(y)}" r="{_n(radius)}"/>'
                            f'<text class="value" x="{_n(x)}" y="{_n(y + 4)}" text-anchor="middle">{len(ids)}</text></g>')
        return self._wrap(title, width, height, body, marks, total)


def _labels(labels: list[str]) -> tuple[int, int]:
    """(largura da coluna de nomes, caracteres antes de cortar): nomes longos, como veículos, ganham mais espaço."""
    longest = max([len(x) for x in labels] + [0])
    left = min(410, max(230, round(longest * 6.9) + 14))
    return left, max(34, int((left - 14) / 6.9))


def _bar(x: float, y: float, w: float, h: float) -> str:
    """Barra com a ponta dos dados arredondada e a base reta."""
    r = min(4.0, w, h / 2)
    return (f"M{_n(x)} {_n(y)}h{_n(w - r)}a{_n(r)} {_n(r)} 0 0 1 {_n(r)} {_n(r)}v{_n(h - 2 * r)}"
            f"a{_n(r)} {_n(r)} 0 0 1 {_n(-r)} {_n(r)}h{_n(r - w)}z")
