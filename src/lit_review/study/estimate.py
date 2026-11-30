"""Quanto da cota do Claude o que falta vai gastar, para diferentes escopos (quantos estudos seguem para a leitura completa).

É uma conta de ordem de grandeza, em caracteres enviados: itens que faltam × tamanho por chamada (medido no próprio projeto
quando há registro) × peso do modelo na cota (suposição), dividido pela capacidade de uma janela de 5 h (aprendida com o uso
registrado do projeto ou, sem isso, o valor medido uma vez).
"""
import ast
import json
import math

from .. import backends, obs, record
from . import answers, select, slr, snowball
from .protocol import Protocol
from .screen import FULL_SYS, decisions, eligible, included

# caracteres enviados por chamada; o título e a prioridade valem por artigo (as chamadas levam lotes)
SIZES = {"title": 1_900, "priority": 1_000, "fulltext": 48_000, "quality": 48_000, "extraction": 55_000, "check": 1_200,
         "note": 70_000, "writing": 30_000}  # writing: redação além da ficha, por estudo discutido (a parte menos medida)
LABELS = {"title": "triagem por título e resumo", "priority": "notas de prioridade", "fulltext": "triagem por texto completo",
          "keywords": "keywording", "classification": "classificação", "quality": "qualidade", "extraction": "extração e conferência",
          "writing": "redação"}
WEIGHTS = {"haiku": (1 / 3, 1.0), "sonnet": (1.0, 1.0), "opus": (5 / 3, 5 / 3)}  # em "caracteres de Sonnet": hipóteses
CAPACITY = (5_400_000, 8_700_000)  # por janela de 5 h, em caracteres de Sonnet (duas janelas observadas em 29/11/2026)
WINDOWS_PER_WEEK = 10  # observado na mesma data: uma janela inteira consumiu cerca de 10% da semana
TIEBREAK = 0.05  # fração das triagens que vai ao desempate
TITLE_RATE, FULL_RATE = 0.4, 0.8  # fração incluída suposta enquanto não há decisões suficientes
SCOPES = (30, 100, 200)
MIN_DELTA = 0.15  # uso observado dentro de uma janela para ela servir de medida
STAGES = {"base": "a busca em bases", "snowball": "o snowballing", "mapping": "o mapeamento", "review": "a revisão sistemática"}
PARTS = {"base": ("title", "priority", "fulltext"), "snowball": ("title", "fulltext"), "mapping": ("keywords", "classification"),
         "review": ("quality", "extraction", "writing")}
NEW_PER_PAPER = 30  # registros novos por artigo expandido no snowballing, enquanto não há rodada para medir


def _weights(model: str) -> tuple[float, float] | None:
    """(peso otimista, peso pessimista) na cota; None = não é Claude."""
    provider, name, _ = backends.parse(model or "")
    if provider != "claude":
        return None
    return next((w for k, w in WEIGHTS.items() if k in name), (1.0, 1.0))


# ---------------------------------------------------------------- medidas do próprio projeto

def sizes(root) -> tuple[dict, list[str]]:
    """Tamanho médio por chamada medido nos registros do projeto; (tamanhos, etapas medidas)."""
    from ..agents.survey import NOTE_SYS
    prompts = {"fulltext": FULL_SYS, "quality": slr.QUALITY_SYS, "extraction": slr.EXTRACT_SYS, "check": slr.JUDGE_SYS, "note": NOTE_SYS}
    # a triagem por título e a por texto completo começam igual: o trecho comparado tem de ir além da parte comum
    starts = {k: v if v == FULL_SYS else v[:200] for k, v in prompts.items()}
    seen: dict[str, list[int]] = {}
    path = record.calls_path(root)
    if path.exists():
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                    messages = r["messages"]
                    messages = ast.literal_eval(messages) if isinstance(messages, str) else messages
                    system = messages[0]["content"]
                except (ValueError, KeyError, IndexError, SyntaxError) as e:
                    obs.event("study_estimate_bad_record", error=str(e)[:200])
                    continue
                kind = next((k for k, s in starts.items() if system.startswith(s)), None)
                if kind and not r.get("error"):
                    seen.setdefault(kind, []).append(sum(len(m["content"]) for m in messages))
    measured = {k: sum(v) // len(v) for k, v in seen.items() if len(v) >= 5}
    return SIZES | measured, sorted(measured)


def capacity() -> list[tuple[tuple[float, float], bool]]:
    """Para cada hipótese de peso: ((menor, maior) capacidade de uma janela, se veio do uso registrado)."""
    windows: dict[float, list[dict]] = {}
    for e in obs.read_events(20_000):
        if e.get("kind") == "llm_backend" and e.get("provider") == "claude" and e.get("resets") and e.get("used") is not None:
            windows.setdefault(e["resets"], []).append(e)
    out = []
    for h in (0, 1):
        found = []
        for calls in windows.values():
            delta = max(c["used"] for c in calls) - calls[0]["used"]
            if delta >= MIN_DELTA:  # inclui o outro uso da conta no período: é o que de fato sobra para a ferramenta
                spent = sum(c["prompt_chars"] * (_weights("claude:" + c["model"]) or (1, 1))[h] for c in calls[1:])
                if spent:
                    found.append(spent / delta)
        out.append(((min(found), max(found)), True) if found else (CAPACITY, False))
    return out


# ---------------------------------------------------------------- o que falta

def remaining(con, study: str, p: Protocol, limit: int | None, size: dict) -> tuple[int, dict[str, dict[str, float]]]:
    """(estudos que chegam ao fim, {etapa: {papel: caracteres}}) com no máximo `limit` estudos; None = sem corte."""
    crit = p.criteria_hash()
    need: dict[str, dict[str, float]] = {}

    def add(stage: str, role: str, items: float, chars: int) -> None:
        if items > 0:
            by = need.setdefault(stage, {})
            by[role] = by.get(role, 0) + items * chars

    records = eligible(con, study, "title", p)
    title = decisions(con, study, "title", crit)
    for role in ("A", "B"):
        left = sum(role not in title.get(r["id"], {}) for r in records)
        add("title", role, left, size["title"])
        add("title", "C", left * TIEBREAK / 2, size["title"])
    judged = [v["final"]["decision"] for c, v in title.items() if "final" in v]
    rate = judged.count("include") / len(judged) if len(judged) >= 50 else TITLE_RATE
    unjudged = sum("final" not in title.get(r["id"], {}) for r in records)
    inside = [r["id"] for r in records if title.get(r["id"], {}).get("final", {}).get("decision") == "include"]

    full = decisions(con, study, "fulltext", crit)
    gone = {r[0] for r in con.execute("SELECT candidate_id FROM pdfs WHERE status!='ok'")}
    done = [c for c in inside if "final" in full.get(c, {})]
    kept = [c for c in done if full[c]["final"]["decision"] == "include"]
    unread = [c for c in inside if c not in done and c not in gone]
    full_rate = len(kept) / len(done) if len(done) >= 20 else FULL_RATE
    waiting = len(unread) + unjudged * rate
    possible = len(kept) + waiting * full_rate
    studies = possible if limit is None else min(limit, possible)
    to_read = min(waiting, max(0.0, studies - len(kept)) / full_rate)
    if limit is not None and limit < possible:  # cortar exige pontuar os candidatos antes
        scored = answers.load(con, study, select.KIND, select.version(p))
        left = sum(c not in scored and c not in gone for c in inside) + unjudged * rate
        add("priority", "A", left, size["priority"])
        add("priority", "B", min(left, select.SAMPLE) if not scored else 0, size["priority"])
    for role in ("A", "B"):
        half = sum(role in full.get(c, {}) for c in unread)  # um revisor já leu
        add("fulltext", role, to_read - min(half, to_read), size["fulltext"])
    add("fulltext", "C", to_read * TIEBREAK, size["fulltext"])

    known = set(kept)
    if limit is not None and limit == p.selection_limit:  # a seleção atual: só conta como feito o que é dela
        known &= {r["id"] for r in included(con, study, p)[0]}
    if "mapping" in p.methods:
        classified = known & set(answers_of(con, study, "classification"))
        add("keywords", "A", studies - len(classified), size["title"])
        add("classification", "A", studies - len(classified), size["fulltext"])
    if "slr" in p.methods:
        v = slr.versions(p)
        for role in ("A", "B"):
            graded = known & set(answers.load(con, study, "quality", v["quality"], role))
            add("quality", role, studies - len(graded), size["quality"])
        extracted = known & set(answers.load(con, study, "extraction", v["extraction"]))
        add("extraction", "A", studies - len(extracted), size["extraction"])
        add("extraction", "B", (studies - len(extracted)) * len(p.extraction), size["check"])
        deep = min(studies, p.deep_limit or studies)
        add("writing", "A", deep, size["note"] + size["writing"] // 2)
        add("writing", "C", deep, size["writing"] // 3)
        add("writing", "B", deep, size["writing"] // 6)
    return round(studies), need


def answers_of(con, study: str, kind: str) -> list[int]:
    return [r[0] for r in con.execute("SELECT DISTINCT candidate_id FROM answers WHERE study=? AND kind=?", (study, kind))]


def _quota_chars(need: dict, models: dict) -> tuple[float, float, float]:
    """(Claude otimista, Claude pessimista, caracteres para outros provedores)."""
    low = high = other = 0.0
    for roles in need.values():
        for role, chars in roles.items():
            if w := _weights(models.get(role)):
                low, high = low + chars * w[0], high + chars * w[1]
            else:
                other += chars
    return low, high, other


def _windows(low: float, high: float, caps: list) -> tuple[float, float]:
    (a, _), (b, _) = caps
    return low / a[1], high / b[0]


def _range(a: str, b: str) -> str:
    return a if a == b else f"{a} a {b}"


def _n(x: float) -> str:
    return "<0,1" if 0 < x < 0.1 else f"{x:.1f}".replace(".", ",") if x < 10 else str(round(x))


def report(con, root, study: str, p: Protocol, models: dict, limits: list[int] | None = None) -> list[str]:
    """Linhas prontas para mostrar. models: {"A": candidate, "B": reviewer, "C": advisor}."""
    if not eligible(con, study, "title", p):
        return ["Estimativa de cota: ainda não há registros; rode a busca primeiro."]
    claude = {r: m for r, m in models.items() if _weights(m)}
    if not claude:
        return ["Estimativa de cota: nenhum papel usa o Claude."]
    size, measured = sizes(root)
    caps = capacity()
    total, _ = remaining(con, study, p, None, size)
    wanted = limits or [*SCOPES, *([p.selection_limit] if p.selection_limit else [])]
    scopes = [*sorted({n for n in wanted if 0 < n < total}), None]
    names = {"A": "Candidate", "B": "Reviewer", "C": "Advisor"}
    threshold = backends._quota["max"]
    out = ["Estimativa da cota do Claude para o que FALTA (ordem de grandeza). No Claude: "
           + ", ".join(f"{names[r]} {m.removeprefix('claude:')}" for r, m in claude.items()) + ".",
           f"{'estudos':>12} | janelas de 5 h | pausas (limite {threshold:.0%}) | semanas de cota"]
    biggest = None
    for limit in scopes:
        n, need = remaining(con, study, p, limit, size)
        low, high, other = _quota_chars(need, models)
        a, b = _windows(low, high, caps)
        pauses = [max(0, math.ceil(x / threshold) - 1) for x in (a, b)]
        label = f"todos (~{n})" if limit is None else str(limit)
        out.append(f"{label:>12} | {_n(a)} a {_n(b):<8} | {pauses[0]} a {pauses[1]:<14} | {_n(a / WINDOWS_PER_WEEK)} a "
                   f"{_n(b / WINDOWS_PER_WEEK)}")
        biggest = (need, other)
    need, other = biggest
    parts = {s: _quota_chars({s: r}, models)[1] for s, r in need.items()}
    if sum(parts.values()):
        out.append("Onde vai a cota (todos): " + ", ".join(
            f"{LABELS[s]} {v / sum(parts.values()):.0%}" for s, v in sorted(parts.items(), key=lambda x: -x[1]) if v))
    if other:
        out.append(f"Fora da cota do Claude (outros provedores): cerca de {other / 1e6:.0f} milhões de caracteres no escopo todo.")
    last = next((e for e in reversed(obs.read_events(2000)) if e.get("kind") == "llm_backend" and e.get("week")), None)
    if last:
        out.append(f"Uso semanal no último registro ({last['ts'][:16].replace('T', ' ')}): {last['week']:.0%}.")
    learned = all(c[1] for c in caps)
    out.append("Base: " + ("capacidade aprendida com o uso registrado neste projeto" if learned else
                           "capacidade medida uma única vez em outra execução (a sua pode ser diferente)")
               + ("; tamanhos medidos aqui: " + ", ".join(LABELS.get(k, {"note": "fichas", "check": "conferência"}.get(k, k))
                                                      for k in measured) if measured else "; tamanhos padrão")
               + (". O peso do Haiku na cota não é conhecido: a faixa vai de 1/3 do Sonnet a igual a ele"
                  if any("haiku" in m for m in claude.values()) else "") + ". A redação é contada inteira, mesmo se já começou; não inclui snowballing nem repetições por falha.")
    return out


# ---------------------------------------------------------------- antes de cada etapa

def _screening(records: float, size: dict) -> dict:
    """Triagem de registros que ainda não existem no banco."""
    read = records * TITLE_RATE
    return {"title": {"A": records * size["title"], "B": records * size["title"], "C": records * TIEBREAK * size["title"]},
            "fulltext": {"A": read * size["fulltext"], "B": read * size["fulltext"], "C": read * TIEBREAK * size["fulltext"]}}


def _expand(con, study: str, p: Protocol) -> tuple[int, float, str]:
    """(artigos a expandir, registros novos esperados, de onde veio a conta)."""
    open_ = con.execute("SELECT value FROM meta WHERE key=?", (f"snow_open:{study}",)).fetchone()
    if open_:
        papers = len(json.loads(open_[0])["ids"])
    elif not eligible(con, study, "title", p) or snowball.next_iteration(con, study) == 1 and not p.queries and \
            not decisions(con, study, "title", p.criteria_hash()):
        papers = len(p.known_papers)
    else:
        papers = len(snowball.frontier(con, study, p))
    rounds = [r for r in snowball.table(con, study, p) if r["iteration"] and r["expanded"]]
    if rounds:
        rate = sum(r["new"] for r in rounds) / sum(r["expanded"] for r in rounds)
        return papers, papers * rate, f"{rate:.0f} registros novos por artigo, como nas rodadas anteriores"
    return papers, papers * NEW_PER_PAPER, f"supondo {NEW_PER_PAPER} registros novos por artigo, ainda sem rodada para medir"


def stage(con, root, study: str, p: Protocol, models: dict, name: str, records: int | None = None) -> list[str]:
    """Consumo estimado de uma etapa. `records`: total contado nas bases, quando a busca ainda não rodou."""
    size, measured = sizes(root)
    if name == "base" and records is not None:
        records = min(records, p.pilot * len(p.queries)) if p.pilot else records
        need = _screening(records, size)
        volume = (f"até {records} registros nas bases (com repetidos), supondo que {TITLE_RATE:.0%} passem pelo resumo"
                  + (f"; a seleção por prioridade limita a leitura a {p.selection_limit}" if p.selection_limit else ""))
    elif name == "snowball":
        papers, new, how = _expand(con, study, p)
        need = _screening(new, size)
        volume = f"{papers} artigos a expandir; cerca de {new:.0f} registros novos para triar ({how})"
    else:
        studies, need = remaining(con, study, p, p.selection_limit or None, size)
        volume = f"cerca de {studies} estudos" if name == "base" else f"{len(included(con, study, p)[0])} estudos"
    need = {k: v for k, v in need.items() if k in PARTS[name] and sum(v.values()) >= 1}
    out = [f"Estimativa para {STAGES[name]}: {volume}.",
           *(f"  - {LABELS[k]}: {_millions(sum(v.values()))}" for k, v in need.items())]
    if not need:
        return [*out, "  nada que chame modelos."]
    low, high, _ = _quota_chars(need, models)
    if high:
        caps = capacity()
        a, b = _windows(low, high, caps)
        limit = backends._quota["max"]
        pauses = _range(*(str(max(0, math.ceil(x / limit) - 1)) for x in (a, b)))
        out.append(f"Claude: {_range(_n(a), _n(b))} janela(s) de 5 h; pausas esperadas (limite {limit:.0%}): {pauses}; "
                   f"{_range(_n(a / WINDOWS_PER_WEEK), _n(b / WINDOWS_PER_WEEK))} semana(s) de cota.")
    else:
        out.append("Claude: nada nesta etapa.")
    others: dict[str, float] = {}
    for roles in need.values():
        for role, chars in roles.items():
            if models.get(role) and not _weights(models[role]):
                others[models[role]] = others.get(models[role], 0) + chars
    out += [f"{m}: {_millions(v)} (a cota dele não é medida aqui)" for m, v in others.items()]
    out.append("Ordem de grandeza, em caracteres enviados" + ("; tamanhos medidos neste projeto" if measured else "") + ".")
    return out


def _millions(chars: float) -> str:
    return f"{chars / 1e6:.1f} milhões de caracteres".replace(".", ",") if chars >= 1e6 else \
        f"{max(1, round(chars / 1e3))} mil caracteres"
