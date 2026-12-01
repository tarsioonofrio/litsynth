// Interação dos relatórios do litsynth. É o único script que a página autoriza (por hash); não carrega nada de fora.
// Textos vêm de artigos (não confiáveis): entram sempre por textContent, nunca como HTML.
(() => {
  "use strict";
  const SVG = "http://www.w3.org/2000/svg";
  const $ = (s, root = document) => root.querySelector(s);
  const $$ = (s, root = document) => Array.from(root.querySelectorAll(s));
  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const blob = $("#lit-data");
  const data = blob ? JSON.parse(blob.textContent) : { studies: {}, charts: {} };
  const studies = data.studies;
  document.documentElement.classList.add("js");

  // ------------------------------------------------------------ referências

  const link = (href, label) => {
    const a = el("a", "", label);
    a.href = href;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    return a;
  };
  const where = (s) => [s.venue, s.year ? `(${s.year})` : ""].filter(Boolean).join(" ");
  const short = (s) => `${s.who || s.key || ""}${s.year ? ` (${s.year})` : ""} — ${s.title}`;

  function reference(s, links) {
    const box = el("div", "ref-card");
    box.append(el("div", "ref-title", s.title || s.key || "Untitled"));
    if (s.authors) box.append(el("div", "ref-authors", s.authors));
    if (where(s)) box.append(el("div", "ref-where", where(s)));
    if (links) {
      const row = el("div", "ref-links");
      if (s.doi) row.append(link(`https://doi.org/${encodeURI(s.doi)}`, `doi:${s.doi}`));
      row.append(link(`https://scholar.google.com/scholar?q=${encodeURIComponent(s.title || "")}`, "Google Scholar"));
      box.append(row);
    }
    return box;
  }

  // ------------------------------------------------------------ dica flutuante

  const tip = el("div", "tip");
  tip.setAttribute("role", "tooltip");
  tip.hidden = true;
  document.body.append(tip);
  let tipTimer = 0;

  function showTip(content, x, y, sticky) {
    clearTimeout(tipTimer);
    const host = document.fullscreenElement || document.body;
    if (tip.parentNode !== host) host.append(tip);
    tip.replaceChildren(content);
    tip.classList.toggle("sticky", !!sticky);
    tip.hidden = false;
    moveTip(x, y);
  }
  function moveTip(x, y) {
    const w = tip.offsetWidth, h = tip.offsetHeight;
    const maxX = document.documentElement.clientWidth, maxY = window.innerHeight;
    let left = x + 14, top = y + 16;
    if (left + w > maxX - 8) left = Math.max(8, x - w - 14);
    if (top + h > maxY - 8) top = Math.max(8, y - h - 12);
    tip.style.left = `${left}px`;
    tip.style.top = `${top}px`;
  }
  const hideTip = (later) => {
    clearTimeout(tipTimer);
    if (later) tipTimer = setTimeout(() => { tip.hidden = true; }, 250);
    else tip.hidden = true;
  };
  tip.addEventListener("pointerenter", () => clearTimeout(tipTimer));
  tip.addEventListener("pointerleave", () => hideTip(true));
  window.addEventListener("scroll", () => hideTip(false), { passive: true });
  const centre = (node) => {
    const r = node.getBoundingClientRect();
    return [r.left + r.width / 2, r.bottom - 8];
  };

  // ------------------------------------------------------------ grafo de citações

  function graph(box, chart) {
    const stage = $(".viz-stage", box), svg = $("svg", stage), panel = $(".viz-panel", box);
    const nodes = new Map($$(".node", svg).map((n) => [n.dataset.id, n]));
    const edges = $$(".edge", svg);
    const cites = new Map(), citedBy = new Map();
    for (const id of nodes.keys()) { cites.set(id, []); citedBy.set(id, []); }
    for (const [a, b] of chart.edges) { cites.get(String(a)).push(String(b)); citedBy.get(String(b)).push(String(a)); }
    const prefix = box.dataset.chart;
    const full = { x: 0, y: 0, w: chart.size, h: chart.size };
    const points = Array.from(nodes, ([id, n]) => ({ id, n, x: Number(n.dataset.x), y: Number(n.dataset.y),
      r: Number($(".dot", n).getAttribute("r")) }));
    const hidden = (n) => n.classList.contains("below") || (n.classList.contains("lone") && svg.classList.contains("only-linked"));
    const hubs = Array.from(nodes).filter(([, n]) => n.classList.contains("cited"))
      .sort((a, b) => citedBy.get(b[0]).length - citedBy.get(a[0]).length)
      .map(([, n]) => ({ n, x: Number(n.dataset.x), y: Number(n.dataset.y), r: Number($(".dot", n).getAttribute("r")),
        label: $(".label", n), count: $(".count", n) }));
    let view = { ...full }, pinned = null, active = false;

    // enquadramento: o menor quadrado com todos os estudos à mostra
    function framed() {
      let shown = points.filter((p) => !hidden(p.n)).map((p) => p.n);
      if (!shown.length) shown = Array.from(nodes.values());
      const xs = shown.map((n) => Number(n.dataset.x)), ys = shown.map((n) => Number(n.dataset.y));
      const left = Math.min(...xs), right = Math.max(...xs), above = Math.min(...ys), below = Math.max(...ys);
      const w = Math.max(right - left, below - above, 160) + 110;
      return { x: (left + right - w) / 2, y: (above + below - w) / 2, w, h: w };
    }

    // nomes dos mais citados sempre legíveis (tamanho mínimo na tela), sem um por cima do outro
    function labels(scale) {
      const px = Math.max(11, Math.min(14, 12 * scale));
      const taken = hubs.map((h) => ({ x: (h.x - h.r) * scale, y: (h.y - h.r) * scale, w: 2 * h.r * scale, h: 2 * h.r * scale, of: h }));
      const seen = svg.viewBox.baseVal;
      let tried = 0;
      for (const h of hubs) {
        const away = h.x < seen.x - 100 || h.x > seen.x + seen.width + 100 || h.y < seen.y - 100 || h.y > seen.y + seen.height + 100;
        if (hidden(h.n) || away || tried > 250) { h.n.classList.add("crowded"); continue; }  // grafos grandes: só o que se vê
        tried += 1;
        const size = px / scale;
        h.label.style.fontSize = `${size}px`;
        h.label.setAttribute("y", h.y + h.r + size);
        const count = Math.min(Math.max(12, 9 / scale), h.r * 1.4);
        h.count.style.fontSize = `${count}px`;
        h.count.setAttribute("y", h.y + count * 0.36);
        const w = h.label.textContent.length * px * 0.56, x = h.x * scale - w / 2, y = (h.y + h.r) * scale;
        const free = taken.every((t) => t.of === h || x > t.x + t.w || x + w < t.x || y > t.y + t.h || y + px < t.y);
        h.n.classList.toggle("crowded", !free);
        if (free) taken.push({ x, y, w, h: px });
      }
    }

    if (chart.themes) for (const e of edges) e.removeAttribute("marker-end");

    function apply() {
      svg.setAttribute("viewBox", `${view.x} ${view.y} ${view.w} ${view.h}`);
      const r = svg.getBoundingClientRect();
      const scale = Math.min(r.width / view.w, r.height / view.h);
      svg.classList.toggle("far", scale * 10 < 6.5);  // rótulos pequenos demais só poluem
      if (scale) labels(scale);
    }
    const point = (cx, cy) => new DOMPoint(cx, cy).matrixTransform(svg.getScreenCTM().inverse());
    function zoom(factor, cx, cy) {
      const r = svg.getBoundingClientRect();
      const p = point(cx ?? r.left + r.width / 2, cy ?? r.top + r.height / 2);
      const w = Math.min(full.w * 1.5, Math.max(Math.min(160, full.w), view.w * factor));
      const f = w / view.w;
      view = { x: p.x - (p.x - view.x) * f, y: p.y - (p.y - view.y) * f, w, h: view.h * f };
      apply();
    }
    function fit() { view = framed(); apply(); }
    // o painel cobre a direita: o estudo escolhido vai para o meio do espaço livre
    function uncovered() { return panel.hidden || panel.offsetWidth >= stage.clientWidth * 0.8 ? 0 : panel.offsetWidth; }
    function centreOn(id, span) {
      const n = nodes.get(id), w = Math.min(view.w, span);
      view = { x: view.x, y: view.y, w, h: w };
      apply();
      const r = svg.getBoundingClientRect();
      const now = point(r.left + (r.width - uncovered()) / 2, r.top + r.height / 2);
      view = { ...view, x: view.x + Number(n.dataset.x) - now.x, y: view.y + Number(n.dataset.y) - now.y };
      apply();
    }

    function highlight(id) {
      svg.classList.toggle("focus", id !== null);
      for (const [key, n] of nodes) {
        n.classList.toggle("on", key === id);
        n.classList.toggle("is-out", id !== null && cites.get(id).includes(key));
        n.classList.toggle("is-in", id !== null && citedBy.get(id).includes(key));
      }
      for (const e of edges) {
        const out = e.dataset.a === id, into = e.dataset.b === id;
        e.classList.toggle("out", out);
        e.classList.toggle("in", into);
        // sem ponta solta nas apagadas; no grafo grande as setas só aparecem no estudo escolhido
        const arrow = out ? "out" : into ? "in" : id === null && !chart.themes ? "all" : null;
        if (arrow) e.setAttribute("marker-end", `url(#${prefix}-${arrow})`);
        else e.removeAttribute("marker-end");
        if (out || into) e.parentNode.append(e);  // por cima das outras
      }
    }

    function group(title, ids, limit, onPick) {
      const part = el("div", "ref-group");
      part.append(el("div", "ref-head", `${title} (${ids.length})`));
      const list = el("ul");
      const ordered = ids.slice().sort((a, b) => citedBy.get(b).length - citedBy.get(a).length);
      for (const other of ordered.slice(0, limit)) {
        const item = el("li");
        if (onPick) {
          const button = el("button", "ref-pick", short(studies[other]));
          button.type = "button";
          button.addEventListener("click", () => onPick(other));
          button.addEventListener("pointerenter", () => nodes.get(other).classList.add("peek"));
          button.addEventListener("pointerleave", () => nodes.get(other).classList.remove("peek"));
          item.append(button);
        } else item.textContent = short(studies[other]);
        list.append(item);
      }
      if (ids.length > limit) list.append(el("li", "more", `+ ${ids.length - limit} more — click the study to see all`));
      if (ids.length) part.append(list);
      return part;
    }

    // tema e resultado da seleção (grafo de todo o levantamento)
    function kind(id) {
      const d = nodes.get(id).dataset;
      return [chart.themes?.[d.theme], chart.outcomes?.[d.outcome]].filter(Boolean).join(" · ");
    }

    function card(id) {
      const s = studies[id], content = el("div");
      content.append(reference(s, false), el("div", "ref-counts", chart.map ? chart.groups[Number(nodes.get(id).dataset.g)]
        : `Cited by ${citedBy.get(id).length} · cites ${cites.get(id).length} (within this set)`));
      if (kind(id)) content.append(el("div", "ref-counts", kind(id)));
      if (citedBy.get(id).length) content.append(group("Cited by", citedBy.get(id), 5));
      if (cites.get(id).length) content.append(group("Cites", cites.get(id), 5));
      if (nodes.get(id).classList.contains("unlisted")) content.append(el("div", "ref-counts", "Reference list not available."));
      return content;
    }

    function pin(id, move) {
      if (id !== null) nodes.get(id).classList.remove("below");  // escolhido pela busca ou pela lista: aparece
      pinned = id;
      hovered = null;
      highlight(id);
      hideTip(false);
      if (id === null) { panel.hidden = true; return; }
      const close = el("button", "viz-close", "×");
      close.type = "button";
      close.setAttribute("aria-label", "Close details");
      close.addEventListener("click", () => pin(null));
      const pick = (other) => pin(other, true);
      panel.replaceChildren(close, reference(studies[id], true));
      if (kind(id)) panel.append(el("div", "ref-counts", kind(id)));
      if (chart.map) panel.append(el("div", "ref-counts", chart.groups[Number(nodes.get(id).dataset.g)]));
      else panel.append(group("Cited by", citedBy.get(id), Infinity, pick), group("Cites", cites.get(id), Infinity, pick));
      if (nodes.get(id).classList.contains("unlisted")) panel.append(el("div", "ref-counts", "Reference list not available."));
      panel.hidden = false;
      panel.scrollTop = 0;
      const dot = $(".dot", nodes.get(id)).getBoundingClientRect(), side = panel.getBoundingClientRect();
      if (move) centreOn(id, Math.min(view.w, Math.max(view.w * 0.8, 500)));
      else if (uncovered() && dot.right > side.left - 12) centreOn(id, view.w);
    }

    // o estudo mais perto do ponteiro: de longe os círculos são pequenos demais para acertar em cheio
    function nearest(e) {
      const reach = e.pointerType === "touch" ? 24 : chart.map ? 8 : 12;
      const at = point(e.clientX, e.clientY), scale = svg.getScreenCTM().a;
      let best = null, gap = Infinity;
      for (const p of points) {
        if (hidden(p.n)) continue;
        const d = (Math.hypot(at.x - p.x, at.y - p.y) - p.r) * scale;
        if (d < gap) { gap = d; best = p.id; }
      }
      return gap <= reach ? best : e.target.closest(".node")?.dataset.id ?? null;
    }
    let hovered = null;
    function hover(id, e) {
      if (id !== hovered) {
        hovered = id;
        svg.classList.toggle("pointing", id !== null);
        highlight(id ?? pinned);
        if (id === null) hideTip(false);
        else showTip(card(id), e.clientX, e.clientY);
      } else if (id !== null) moveTip(e.clientX, e.clientY);
    }
    svg.addEventListener("pointermove", (e) => { if (e.pointerType !== "touch" && !pointers.size) hover(nearest(e), e); });
    svg.addEventListener("pointerleave", (e) => { if (e.pointerType !== "touch") hover(null, e); });

    for (const [id, n] of nodes) {
      n.addEventListener("focus", () => { highlight(id); if (n.matches(":focus-visible")) showTip(card(id), ...centre(n)); });
      n.addEventListener("blur", () => { highlight(pinned); hideTip(false); });
      n.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pin(id, false); }
      });
    }

    // arrastar, pinça e clique
    const pointers = new Map();
    let dragging = false, start = null, pressed = null;
    svg.addEventListener("pointerdown", (e) => {
      if (e.button > 0) return;
      pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (pointers.size === 1) {
        start = { x: e.clientX, y: e.clientY };
        pressed = nearest(e);
        hover(null, e);
        dragging = false;
      }
    });
    svg.addEventListener("pointermove", (e) => {
      const last = pointers.get(e.pointerId);
      if (!last) return;
      if (pointers.size === 2) {
        const [a, b] = [...pointers.values()];
        const before = Math.hypot(a.x - b.x, a.y - b.y);
        pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
        const [c, d] = [...pointers.values()];
        const after = Math.hypot(c.x - d.x, c.y - d.y);
        dragging = true;
        if (before && after) zoom(before / after, (c.x + d.x) / 2, (c.y + d.y) / 2);
        return;
      }
      if (!dragging && Math.hypot(e.clientX - start.x, e.clientY - start.y) < 4) return;
      if (!dragging) {
        dragging = true;
        svg.setPointerCapture(e.pointerId);
        svg.classList.add("dragging");
        hideTip(false);
      }
      const from = point(last.x, last.y), to = point(e.clientX, e.clientY);
      view = { ...view, x: view.x - (to.x - from.x), y: view.y - (to.y - from.y) };
      pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
      apply();
    });
    const release = (e) => {
      if (!pointers.delete(e.pointerId)) return;
      if (pointers.size) return;
      svg.classList.remove("dragging");
      if (e.type === "pointerup" && !dragging) {
        activate(true);
        pin(pressed);
      }
      dragging = false;
    };
    svg.addEventListener("pointerup", release);
    svg.addEventListener("pointercancel", release);
    svg.addEventListener("dblclick", (e) => { if (nearest(e) === null) zoom(0.6, e.clientX, e.clientY); });

    // a rolagem da página continua normal até a pessoa clicar no grafo (ou usar Ctrl/⌘, ou a tela cheia)
    function activate(on) { active = on; box.classList.toggle("active", on); }
    stage.addEventListener("wheel", (e) => {
      if (e.target.closest(".viz-panel")) return;
      if (!(active || e.ctrlKey || e.metaKey || document.fullscreenElement === box)) {
        box.classList.add("hinting");
        return;
      }
      e.preventDefault();
      hideTip(false);
      const unit = e.deltaMode === 1 ? 16 : 1;
      zoom(Math.exp(Math.max(-60, Math.min(60, e.deltaY * unit)) * (e.ctrlKey ? 0.01 : 0.0035)), e.clientX, e.clientY);
    }, { passive: false });
    box.addEventListener("pointerleave", () => box.classList.remove("hinting"));
    document.addEventListener("pointerdown", (e) => { if (!box.contains(e.target)) activate(false); });

    box.addEventListener("keydown", (e) => {
      if (e.target.matches("input")) return;
      const step = view.w * 0.1;
      const move = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key];
      if (e.key === "+" || e.key === "=") zoom(0.75);
      else if (e.key === "-" || e.key === "−") zoom(1 / 0.75);
      else if (e.key === "0") fit();
      else if (e.key === "Escape") { pin(null); activate(false); hideTip(false); }
      else if (move) { view = { ...view, x: view.x + move[0], y: view.y + move[1] }; apply(); }
      else return;
      e.preventDefault();
    });
    for (const button of $$("button[data-act]", box)) {
      button.addEventListener("click", () => {
        const act = button.dataset.act;
        if (act === "in") zoom(0.7);
        else if (act === "out") zoom(1 / 0.7);
        else if (act === "fit") { fit(); pin(null); }
        else if (document.fullscreenElement) document.exitFullscreen();
        else box.requestFullscreen();
      });
    }
    const fullButton = $('button[data-act="full"]', box);
    if (!box.requestFullscreen) fullButton.hidden = true;
    document.addEventListener("fullscreenchange", () => {
      fullButton.textContent = document.fullscreenElement === box ? "Exit full screen" : "Full screen";
      hideTip(false);
      requestAnimationFrame(apply);
    });

    const search = $(".viz-search", box), found = $(".viz-found", box);
    let matches = [];
    // busca por texto e, no mapa, os temas marcados na legenda
    function filter() {
      const words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
      const themes = new Set($$('.theme-key[aria-pressed="true"]', box).map((b) => b.dataset.g));
      const active = words.length > 0 || themes.size > 0;
      matches = [];
      for (const [id, n] of nodes) {
        const s = studies[id];
        const text = `${s.key} ${s.authors} ${s.title} ${s.venue} ${s.year}`.toLowerCase();
        const hit = active && words.every((w) => text.includes(w)) && (!themes.size || themes.has(n.dataset.g));
        n.classList.toggle("match", hit);
        if (hit) matches.push(id);
      }
      svg.classList.toggle("searching", active);
      found.textContent = active ? `${matches.length} found${matches.length ? " — Enter opens the first" : ""}` : "";
    }
    search.addEventListener("input", filter);
    for (const key of $$(".theme-key", box)) {
      key.addEventListener("click", () => {
        key.setAttribute("aria-pressed", String(key.getAttribute("aria-pressed") !== "true"));
        filter();
      });
    }
    search.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && matches.length) {
        const next = matches[(matches.indexOf(pinned) + 1) % matches.length];
        pin(next, true);
      } else if (e.key === "Escape") { search.value = ""; search.dispatchEvent(new Event("input")); pin(null); }
    });
    const linked = $(".viz-linked", box);
    if (linked) linked.addEventListener("change", () => { svg.classList.toggle("only-linked", linked.checked); fit(); });

    // grafo de todo o levantamento: mínimo de citações à mostra e o que a cor indica
    const least = $(".viz-least", box), colour = $(".viz-colour", box);
    if (least) {
      const filterCited = () => {
        const min = Number(least.value);
        let shown = 0;
        for (const p of points) {
          const below = Number(p.n.dataset.cited) < min;
          p.n.classList.toggle("below", below);
          shown += below ? 0 : 1;
        }
        for (const e of edges) {
          e.classList.toggle("below", nodes.get(e.dataset.a).classList.contains("below")
            || nodes.get(e.dataset.b).classList.contains("below"));
        }
        $(".viz-shown", box).textContent = `${min} — ${shown} of ${points.length} shown`;
        fit();
      };
      least.addEventListener("input", filterCited);
      const paint = () => {
        const key = colour.value, names = key === "theme" ? chart.themes : chart.outcomes;
        for (const p of points) {
          p.n.setAttribute("class", `${p.n.getAttribute("class").replace(/ ?\bg\d\b/g, "")}${
            p.n.dataset[key] === undefined ? "" : ` g${p.n.dataset[key]}`}`);
        }
        $(".viz-colours", box).replaceChildren(...names.map((name, i) => {
          const item = el("span");
          item.append(el("i", `key theme-dot g${i % 8}`), document.createTextNode(name));
          return item;
        }));
      };
      colour.addEventListener("change", paint);
      paint();
      filterCited();
    }

    if (window.ResizeObserver) new ResizeObserver(apply).observe(stage);
    window.addEventListener("beforeprint", () => { pin(null); fit(); svg.classList.remove("far"); });
    window.addEventListener("afterprint", apply);
    let sized = false;
    const first = () => { if (!sized && svg.getBoundingClientRect().width) { sized = true; fit(); } };
    if (window.ResizeObserver) new ResizeObserver(first).observe(stage);
    fit();
  }

  // ------------------------------------------------------------ barras e bolhas

  function marks(box, chart) {
    const list = $(".viz-list", box);
    let open = null;
    const marked = $$(".mark[data-m]", box);
    function card(mark) {
      const m = chart.marks[Number(mark.dataset.m)], content = el("div");
      const share = chart.total ? Math.round((100 * m.ids.length) / chart.total) : 0;
      content.append(el("div", "tip-value", `${m.ids.length} ${m.ids.length === 1 ? "study" : "studies"} · ${share}%`),
        el("div", "tip-label", m.label));
      const items = el("ul");
      for (const id of m.ids.slice(0, 6)) items.append(el("li", "", short(studies[id])));
      if (m.ids.length > 6) items.append(el("li", "more", `+ ${m.ids.length - 6} more — click to list all`));
      content.append(items);
      return content;
    }
    function toggle(mark) {
      const same = open === mark;
      for (const x of marked) x.classList.remove("open");
      open = same ? null : mark;
      list.hidden = same;
      if (same) return;
      mark.classList.add("open");
      const m = chart.marks[Number(mark.dataset.m)];
      const head = el("div", "list-head", `${m.label} — ${m.ids.length} of ${chart.total} studies`);
      const close = el("button", "viz-close", "×");
      close.type = "button";
      close.setAttribute("aria-label", "Close list");
      close.addEventListener("click", () => { toggle(mark); mark.focus(); });
      const items = el("ol");
      for (const id of m.ids) {
        const item = el("li");
        item.append(reference(studies[id], true));
        for (const [facet, category] of m.facets) {
          const [quote, page] = (data.quotes[id] || {})[`${facet}\t${category}`] || [];
          if (!quote) continue;
          const q = el("blockquote");
          q.append(el("span", "", `“${quote}”`), el("cite", "", ` — ${facet}${page ? `, p. ${page}` : ""}`));
          item.append(q);
        }
        items.append(item);
      }
      list.replaceChildren(close, head, items);
      list.scrollTop = 0;
    }
    for (const mark of marked) {
      mark.addEventListener("pointerenter", (e) => { if (e.pointerType !== "touch") showTip(card(mark), e.clientX, e.clientY); });
      mark.addEventListener("pointermove", (e) => { if (!tip.hidden) moveTip(e.clientX, e.clientY); });
      mark.addEventListener("pointerleave", () => hideTip(false));
      mark.addEventListener("focus", () => { if (mark.matches(":focus-visible")) showTip(card(mark), ...centre(mark)); });
      mark.addEventListener("blur", () => hideTip(false));
      mark.addEventListener("click", () => { hideTip(false); toggle(mark); });
      mark.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(mark); }
        if (e.key === "Escape") hideTip(false);
      });
    }
  }

  for (const box of $$(".viz[data-chart]")) {
    const chart = data.charts[box.dataset.chart];
    if (chart) (chart.kind === "graph" ? graph : marks)(box, chart);
  }

  // ------------------------------------------------------------ citações no texto

  const back = el("button", "float back", "↩ Back to where you were");
  back.type = "button";
  back.hidden = true;
  const top = el("button", "float top", "↑ Top");
  top.type = "button";
  top.hidden = true;
  const dock = el("div", "dock");
  dock.append(back, top);
  document.body.append(dock);
  let origin = null;
  document.addEventListener("click", (e) => {
    const a = e.target.closest('a[href^="#"]');
    if (!a || a.closest("aside")) return;
    origin = window.scrollY;
    back.hidden = false;
    hideTip(false);
  });
  back.addEventListener("click", () => { window.scrollTo(0, origin); back.hidden = true; });
  top.addEventListener("click", () => window.scrollTo({ top: 0, behavior: "smooth" }));

  for (const a of $$("a.cite")) {
    const target = document.getElementById(a.getAttribute("href").slice(1));
    if (!target) continue;
    const show = () => {
      const copy = target.cloneNode(true);
      for (const extra of $$(".reflinks, .check", copy)) extra.remove();
      const content = el("div");
      content.append(el("div", "ref-text", copy.textContent.trim()));
      const row = el("div", "ref-links");
      for (const x of $$("a:not(.cite)", target)) {
        if (/^https:\/\//.test(x.getAttribute("href"))) {
          row.append(link(x.getAttribute("href"), x.textContent.startsWith("https://doi.org/") ? "DOI" : x.textContent));
        }
      }
      const check = $(".check", target);
      content.append(row);
      if (check) content.append(el("div", "ref-counts", check.textContent));
      const r = a.getBoundingClientRect();
      showTip(content, r.left, r.bottom - 10, true);
    };
    a.addEventListener("pointerenter", (e) => { if (e.pointerType !== "touch") show(); });
    a.addEventListener("pointerleave", () => hideTip(true));
    a.addEventListener("focus", () => { if (a.matches(":focus-visible")) show(); });
    a.addEventListener("blur", () => hideTip(true));
  }
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") hideTip(false); });

  // ------------------------------------------------------------ tabelas: ordenar e filtrar

  const collator = new Intl.Collator("en", { numeric: true, sensitivity: "base" });
  for (const figure of $$("figure.table")) {
    const table = $("table", figure), body = table.tBodies[0];
    if (!body || body.rows.length < 5) continue;
    const original = Array.from(body.rows);
    const heads = $$("thead th", table);
    heads.forEach((th, column) => {
      th.tabIndex = 0;
      th.classList.add("sortable");
      th.title = "Sort";
      const sort = () => {
        const now = th.getAttribute("aria-sort");
        const next = now === "ascending" ? "descending" : now === "descending" ? null : "ascending";
        for (const other of heads) other.removeAttribute("aria-sort");
        if (next) th.setAttribute("aria-sort", next);
        const sign = next === "descending" ? -1 : 1;
        const value = (row) => (row.cells[column] ? row.cells[column].textContent.trim() : "");
        const rows = next ? original.slice().sort((a, b) => sign * collator.compare(value(a), value(b))) : original;
        body.append(...rows);
      };
      th.addEventListener("click", sort);
      th.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); sort(); } });
    });
    if (original.length < 10) continue;
    const bar = el("div", "table-tools");
    const input = el("input");
    input.type = "search";
    input.placeholder = "Filter rows";
    input.setAttribute("aria-label", "Filter table rows");
    const count = el("span", "table-count", `${original.length} rows`);
    count.setAttribute("aria-live", "polite");
    bar.append(input, count);
    $(".scroll", figure).before(bar);
    const texts = original.map((row) => row.textContent.toLowerCase());
    input.addEventListener("input", () => {
      if (!table.style.minWidth) table.style.minWidth = `${table.offsetWidth}px`;  // as colunas não pulam ao filtrar
      const words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
      let shown = 0;
      original.forEach((row, i) => {
        row.hidden = !words.every((w) => texts[i].includes(w));
        shown += row.hidden ? 0 : 1;
      });
      count.textContent = words.length ? `${shown} of ${original.length} rows` : `${original.length} rows`;
    });
    window.addEventListener("beforeprint", () => { for (const row of original) row.hidden = false; });
    window.addEventListener("afterprint", () => input.dispatchEvent(new Event("input")));
  }

  // ------------------------------------------------------------ sumário lateral

  const aside = $("aside");
  const entries = $$('aside a[href^="#"]').map((a) => [a, document.getElementById(a.getAttribute("href").slice(1))])
    .filter(([, t]) => t && /^H[23]$/.test(t.tagName));
  let current = null, waiting = false;
  function spy() {
    waiting = false;
    top.hidden = window.scrollY < 600;
    let found = null;
    for (const [a, target] of entries) {
      if (target.getBoundingClientRect().top <= 120) found = a;
      else break;
    }
    if (found === current) return;
    if (current) current.classList.remove("current");
    current = found;
    if (!current) return;
    current.classList.add("current");
    const box = aside.getBoundingClientRect(), r = current.getBoundingClientRect();
    if (r.top < box.top + 40 || r.bottom > box.bottom - 40) aside.scrollTop += r.top - box.top - box.height / 3;
  }
  window.addEventListener("scroll", () => { if (!waiting) { waiting = true; requestAnimationFrame(spy); } }, { passive: true });
  spy();

  if (aside) {
    const menu = el("button", "menu", "☰ Contents");
    menu.type = "button";
    menu.setAttribute("aria-expanded", "false");
    $("nav", aside).prepend(menu);
    menu.addEventListener("click", () => menu.setAttribute("aria-expanded", String(aside.classList.toggle("open"))));
    aside.addEventListener("click", (e) => {
      if (e.target.closest("a")) { aside.classList.remove("open"); menu.setAttribute("aria-expanded", "false"); }
    });
  }
})();
