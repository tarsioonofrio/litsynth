"""Quanto da janela de 5 horas de cada assinatura o que falta vai gastar, por etapa e por escopo (quantos estudos seguem).

É uma conta de ordem de grandeza, em caracteres enviados: itens que faltam × tamanho por chamada (medido no próprio projeto
quando há registro), dividido pelo que cabe numa janela de 5 h de cada provedor. No Claude, com peso por modelo e capacidade
aprendida com o uso registrado (ou medida uma vez); no Codex e no OpenCode Go, só os valores observados abaixo.
"""
import ast
import json
import time

from .. import backends, obs, record
from . import answers, select, slr, snowball
from .protocol import Protocol
from .screen import FULL_SYS, decisions, eligible, included

# caracteres enviados por chamada; o título e a prioridade valem por artigo (as chamadas levam lotes)
SIZES = {"title": 1_900, "priority": 1_000, "fulltext": 48_000, "quality": 48_000, "extraction": 55_000, "check": 1_200,
         "note": 70_000, "writing": 30_000, "abstract": 3_500,
         "excerpts": 22_000}  # trechos: título, resumo e ~20 mil de trechos (média medida em 01/12/2026)  # writing: redação além da ficha, por estudo discutido (a parte menos medida)
LABELS = {"title": "triagem por título e resumo", "priority": "notas de prioridade", "fulltext": "triagem por texto completo",
          "keywords": "keywording", "classification": "classificação", "quality": "qualidade", "extraction": "extração e conferência",
          "writing": "redação"}
WEIGHTS = {"haiku": (1 / 3, 1.0), "sonnet": (1.0, 1.0), "opus": (5 / 3, 5 / 3)}  # em "caracteres de Sonnet": hipóteses
CAPACITY = (5_400_000, 8_700_000)  # por janela de 5 h, em caracteres de Sonnet (duas janelas observadas em 29/11/2026)
# caracteres por janela de 5 h nos outros provedores: (mínimo, máximo; None = não se conhece o teto)
OTHER_CAPACITY = {
    # 61 milhões passaram numa janela sem recusa (29/11/2026, plano Plus): é um piso
    ("codex", "gpt-6-luna"): (61_000_000, None),
    # piso: recusa por falta de saldo após 70 milhões numa janela (29/11/2026); teto: US$ 20 por janela ao custo registrado
    ("opencode", "opencode-go/deepseek-v4.1-flash"): (70_000_000, 180_000_000),
}
NAMES = {"claude": "Claude", "codex": "Codex", "opencode": "OpenCode Go"}
TIEBREAK = 0.05  # fração das triagens que vai ao desempate
TITLE_RATE, FULL_RATE = 0.4, 0.8  # fração incluída suposta enquanto não há decisões suficientes
SCOPES = (30, 100, 200)
MIN_DELTA = 0.15  # uso observado dentro de uma janela para ela servir de medida
STAGES = {"base": "a busca em bases", "title": "a triagem por título e resumo", "fulltext": "a triagem por texto completo",
          "snowball": "o snowballing", "mapping": "o mapeamento", "review": "a revisão sistemática"}
PARTS = {"base": ("title", "priority", "fulltext"), "title": ("title",), "fulltext": ("priority", "fulltext"), "snowball": ("title", "fulltext"), "mapping": ("keywords", "classification"),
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
        if p.mapping_scope == "all" or (_own_mapping(p) and limit == (p.selection_limit or None)):  # "all" não depende do corte
            _mapping_need(con, study, p, size, add)
        else:
            classified = known & set(answers_of(con, study, "classification"))
            add("keywords", "A", studies - len(classified), size["title"])
            add("classification", "A", studies - len(classified), size["fulltext"])
    if "review" in p.methods:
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


READINGS = {"fulltext": ("texto completo", "texto completo quando houver"),
            "excerpts": ("trechos por embeddings", "título, resumo e trechos escolhidos por embeddings quando houver texto"),
            "abstract": ("só título e resumo", "título e resumo")}
INDEX_SECONDS = 10  # indexar um artigo na CPU: 8,9 s em 8 artigos (01/12/2026), uma medida só; ordem de grandeza


def reading_options(con, root, study: str, p: Protocol, models: dict) -> list[str]:
    """O consumo do mapeamento em cada modo de leitura, lado a lado, para a pessoa escolher."""
    from . import excerpts, mapping
    size, _ = sizes(root)
    caps, out = capacity(), []
    papers = mapping.mapped(con, study, p)
    for mode, (label, _) in READINGS.items():
        own: dict = {}

        def add(stage: str, role: str, items: float, chars: int) -> None:
            by = own.setdefault(stage, {})
            by[role] = by.get(role, 0) + items * chars

        _mapping_need(con, study, p.model_copy(update={"mapping_reading": mode}), size, add)
        need = {k: v for k, v in own.items() if k == "classification" and sum(v.values()) >= 1}
        if models.get("B") == "none":
            need = without_reviewer(need)
        got = usage(need, models, caps)
        chars = sum(sum(v.values()) for v in need.values())
        line = f"  {label}: {_millions(chars)}" + "".join(f" · {NAMES[k]} {share(*v[:2])}" for k, v in got.items())
        if mode == "excerpts" and (todo := excerpts.to_index(con, papers)):
            line += f" · indexar {todo} artigos antes (CPU, cerca de {todo * INDEX_SECONDS // 60 + 1} min)"
        out.append(line + ("   <- atual" if mode == p.mapping_reading else ""))
    return out


def _own_mapping(p: Protocol) -> bool:
    """O mapeamento tem alcance ou leitura próprios: a conta não acompanha a da análise."""
    return p.mapping_scope == "all" or p.mapping_reading != "fulltext"


def _mapping_need(con, study: str, p: Protocol, size: dict, add) -> int:
    """Soma o que falta do mapeamento com os artigos que ele cobre de fato; devolve quantos cobre."""
    from . import mapping
    papers = mapping.mapped(con, study, p)
    try:
        done, approved = set(answers.load(con, study, "classification", mapping.answer_version(con, study, p))), True
    except SystemExit:  # facetas ainda não aprovadas
        done, approved = set(), False
    for r in papers:
        if r["id"] in done:
            continue
        read = p.mapping_reading != "abstract" and answers.pdf_path(con, r["id"])
        if not approved:  # o keywording só existe antes de aprovar as facetas
            add("keywords", "A", 1, size["title"])
        add("classification", "A", 1, (size["excerpts"] if p.mapping_reading == "excerpts" else size["fulltext"]) if read
            else size["abstract"])
    return len(papers)


def answers_of(con, study: str, kind: str) -> list[int]:
    return [r[0] for r in con.execute("SELECT DISTINCT candidate_id FROM answers WHERE study=? AND kind=?", (study, kind))]


def without_reviewer(need: dict) -> dict:
    """Sem revisor: não há segundo voto, desempate nem amostra de prioridade; as conferências passam ao Advisor."""
    out = {}
    for stage, roles in need.items():
        roles = dict(roles)
        second = roles.pop("B", 0)
        if stage in ("title", "fulltext"):
            roles.pop("C", None)
        elif stage in ("extraction", "writing") and second:
            roles["C"] = roles.get("C", 0) + second
        out[stage] = roles
    return out


def usage(need: dict, models: dict, caps: list) -> dict[str, tuple[float | None, float | None, float]]:
    """{provedor: (janelas no melhor caso, no pior, caracteres)}; None = não se sabe."""
    out: dict[str, list] = {}
    for roles in need.values():
        for role, chars in roles.items():
            model = models.get(role)
            if not model:
                continue
            provider, name, _ = backends.parse(model)
            if provider not in NAMES:  # modelo local não tem cota
                continue
            if provider == "claude":
                w = _weights(model)
                low, high = chars * w[0] / caps[0][0][1], chars * w[1] / caps[1][0][0]
            else:
                least, most = OTHER_CAPACITY.get((provider, name), (None, None))
                low = chars / most if most else 0.0 if least else None
                high = chars / least if least else None
            total = out.setdefault(provider, [0.0, 0.0, 0.0])
            total[0] = None if low is None or total[0] is None else total[0] + low
            total[1] = None if high is None or total[1] is None else total[1] + high
            total[2] += chars
    return {k: tuple(v) for k, v in out.items()}


def current() -> dict[str, tuple[float, float]]:
    """{provedor: (fração já usada da janela de 5 h, quando renova)}, onde dá para saber sem gastar tokens."""
    out = {}
    last = next((e for e in reversed(obs.read_events(2000))
                 if e.get("kind") == "llm_backend" and e.get("provider") == "claude" and e.get("resets")), None)
    if last and last["resets"] > time.time():
        out["claude"] = (last["used"], last["resets"])
    elif last:
        out["claude"] = (0.0, 0)  # a janela do último registro já renovou
    if got := backends.codex_usage():
        out["codex"] = got
    return out


def _pct(x: float) -> str:
    v = x * 100
    return "0%" if v == 0 else "<1%" if v < 1 else f"{v:.0f}%"


def share(low: float | None, high: float | None) -> str:
    """"4% a 7%" da janela de 5 h; acima de uma janela, diz quantas."""
    if high is None:
        return "não medido"
    if not low:
        text = f"até {_pct(high)}"
    else:
        text = _pct(low) if _pct(low) == _pct(high) else f"{_pct(low)} a {_pct(high)}"
    if high > 1:
        windows = [f"{x:.1f}".replace(".", ",") for x in (low or 0, high)]
        text += f" ({windows[1]} janelas no máximo)" if not low else f" ({windows[0]} a {windows[1]} janelas)"
    return text


def _basis(models: dict, caps: list, measured: list[str]) -> str:
    used = {backends.parse(m)[0] for m in models.values() if m}
    parts = []
    if "claude" in used:
        parts.append("Claude: capacidade " + ("aprendida com o uso registrado neste projeto" if all(c[1] for c in caps) else
                                              "medida uma única vez em outra execução")
                     + (", com o Haiku pesando entre 1/3 e o mesmo que o Sonnet" if any("haiku" in (m or "") for m in models.values())
                        else ""))
    if "codex" in used:
        parts.append("Codex: só se conhece um piso da janela, por isso “até”")
    if "opencode" in used:
        parts.append("OpenCode Go: uma recusa observada e o custo registrado")
    return ("Ordem de grandeza; os valores observados são de uma conta, a sua pode ser diferente. " + "; ".join(parts)
            + ("; tamanhos medidos neste projeto." if measured else "."))


def report(con, root, study: str, p: Protocol, models: dict, limits: list[int] | None = None) -> list[str]:
    """Linhas prontas para mostrar. models: {"A": candidate, "B": reviewer, "C": advisor}."""
    if not eligible(con, study, "title", p):
        return ["Estimativa de consumo: ainda não há registros; rode a busca primeiro."]
    size, measured = sizes(root)
    caps = capacity()
    total, _ = remaining(con, study, p, None, size)
    solo = models.get("B") == "none"
    wanted = limits or [*SCOPES, *([p.selection_limit] if p.selection_limit else [])]
    scopes = [*sorted({n for n in wanted if 0 < n < total}), None]
    needs = [(limit, *remaining(con, study, p, limit, size)) for limit in scopes]
    if solo:
        needs = [(limit, n, without_reviewer(need)) for limit, n, need in needs]
    biggest = needs[-1][2]
    providers = [k for k in NAMES if k in usage(biggest, models, caps)]
    if not providers:
        return ["Estimativa de consumo: não falta nada que chame modelos de assinatura."]
    out = ["Consumo da janela de 5 h para o que FALTA, por quantidade de estudos (acima de 100% = mais de uma janela):",
           f"{'estudos':>12} | " + " | ".join(f"{NAMES[k]:<24}" for k in providers)]
    for limit, n, need in needs:
        got = usage(need, models, caps)
        label = f"todos (~{n})" if limit is None else str(limit)
        out.append(f"{label:>12} | " + " | ".join(f"{share(*got[k][:2]) if k in got else '0%':<24}" for k in providers))
    parts = {s: sum(r.values()) for s, r in biggest.items()}
    if sum(parts.values()):
        out.append("Onde vão os caracteres (todos): " + ", ".join(
            f"{LABELS[s]} {v / sum(parts.values()):.0%}" for s, v in sorted(parts.items(), key=lambda x: -x[1]) if v))
    out += _now(current(), providers)
    out.append(_basis(models, caps, measured) + " A redação é contada inteira, mesmo se já começou; não inclui snowballing nem "
               "repetições por falha.")
    return out


def _now(now: dict, providers: list[str]) -> list[str]:
    got = [f"{NAMES[k]} {now[k][0]:.0%}" + (f" (renova {backends.when(now[k][1])})" if now[k][1] else "")
           for k in providers if k in now]
    return ["Já usado da janela atual: " + ", ".join(got) + "."] if got else []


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


def _stage_need(con, study: str, p: Protocol, name: str, size: dict, limit: int, records: int | None) -> tuple[str, dict, int]:
    """(volume em palavras, chamadas que faltam, quantos artigos há para limitar) com no máximo `limit` (0 = todos)."""
    every = p.model_copy(update={"selection_limit": 0})
    cap = f", no máximo {limit}" if limit else ""
    if name == "base" and records is not None:
        records = min(records, p.pilot * len(p.queries)) if p.pilot else records
        need = _screening(records, size)
        available = round(records * TITLE_RATE * FULL_RATE)
        if limit and limit < available:
            need["fulltext"] = {r: v * limit / available for r, v in need["fulltext"].items()}
            need["priority"] = {"A": records * TITLE_RATE * size["priority"]}
        return (f"até {records} registros nas bases (com repetidos), supondo que {TITLE_RATE:.0%} passem pelo resumo; "
                f"cerca de {available} estudos ao fim{cap}"), need, available
    if name == "snowball":
        papers, new, how = _expand(con, study, every)
        used = min(papers, limit) if limit else papers
        new = new * used / papers if papers else new
        return f"{used} artigos a expandir; cerca de {new:.0f} registros novos para triar ({how})", _screening(new, size), papers
    if name == "mapping" and _own_mapping(p):
        own: dict = {}

        def add(stage: str, role: str, items: float, chars: int) -> None:
            by = own.setdefault(stage, {})
            by[role] = by.get(role, 0) + items * chars

        n = _mapping_need(con, study, p, size, add)
        how = READINGS[p.mapping_reading][1]
        return f"{n} estudos no mapeamento ({how})", own, n
    available, everything = remaining(con, study, every, None, size)
    if name in ("mapping", "review"):
        available = len(included(con, study, every)[0])
    q = p.model_copy(update={"selection_limit": limit})
    if not limit or limit >= available:
        studies, need = (available, everything) if limit != p.selection_limit else remaining(con, study, p, limit or None, size)
    else:  # com notas dá para saber quais ficam; sem elas, o que já foi feito é contado como se fosse dos escolhidos
        studies, need = remaining(con, study, every if select.unscored(con, study, q) else q, limit, size)
    if name in ("mapping", "review"):
        studies = min(limit or available, available)
        detail = f"; a redação discute em detalhe no máximo {p.deep_limit}" if name == "review" and 0 < p.deep_limit < studies else ""
        return f"{studies} estudos{detail}", need, available
    if name == "title":
        return f"{len(eligible(con, study, 'title', p))} registros", need, available
    return f"cerca de {studies} estudos ao fim{cap}", need, available


def stage(con, root, study: str, p: Protocol, models: dict, name: str, records: int | None = None,
          limit: int | None = None) -> list[str]:
    """Consumo estimado de uma etapa com no máximo `limit` artigos (padrão: o do protocolo; 0 = todos) e, quando a quantidade
    muda o consumo, a mesma conta para outras quantidades."""
    size, measured = sizes(root)
    limit = p.selection_limit if limit is None else limit
    def part(n):
        volume, need, available = _stage_need(con, study, p, name, size, n, records)
        return volume, without_reviewer(need) if models.get("B") == "none" else need, available
    keep = lambda need: {k: v for k, v in need.items() if k in PARTS[name] and sum(v.values()) >= 1}  # noqa: E731
    volume, need, available = part(limit)
    need = keep(need)
    out = [f"Estimativa para {STAGES[name]}: {volume}.",
           *(f"  - {LABELS[k]}: {_millions(sum(v.values()))}" for k, v in need.items())]
    caps, now = capacity(), current()
    subscribed = bool(usage(need, models, caps))
    if need and not subscribed:
        out.append("  nenhum modelo de assinatura nesta etapa.")
    elif need:
        out.append("Quanto da janela de 5 h esta etapa deve consumir:")
        for provider, (low, high, chars) in usage(need, models, caps).items():
            line = f"  {NAMES.get(provider, provider)}: {share(low, high)}"
            if provider in now:
                used, resets = now[provider]
                line += f" · já usado {used:.0%}" + (f", renova {backends.when(resets)}" if resets else "")
                if high is not None:
                    most = backends._quota["max"] if provider == "claude" else 1.0
                    line += " · cabe na janela atual" if used + high <= most else " · pode não caber na janela atual"
            if high is None:
                line += f" ({_millions(chars)})"
            out.append(line)
        if set(usage(need, models, caps)) & {"claude", "codex", "opencode"}:
            out.append(f"  No Claude e no Codex a ferramenta pausa sozinha em {backends._quota['max']:.0%}; no OpenCode Go, só quando "
                       "ele recusa.")
    else:
        out.append("  nada que chame modelos.")
    if name != "title" and available > 1:
        scopes = sorted({n for n in (*SCOPES, limit) if 0 < n < available})
        rows = [(n, usage(keep(part(n)[1]), models, caps)) for n in (*scopes, 0)]
        providers = [k for k in NAMES if any(k in got for _, got in rows)]
        if providers:
            out += ["Esta etapa com outra quantidade de artigos:",
                    f"{'artigos':>14} | " + " | ".join(f"{NAMES[k]:<24}" for k in providers),
                    *(f"{str(n) if n else f'todos (~{available})':>14} | "
                      + " | ".join(f"{share(*got[k][:2]) if k in got else '0%':<24}" for k in providers) for n, got in rows)]
    if subscribed:
        out.append(_basis(models, caps, measured))
    return out


def _millions(chars: float) -> str:
    return f"{chars / 1e6:.1f} milhões de caracteres".replace(".", ",") if chars >= 1e6 else \
        f"{max(1, round(chars / 1e3))} mil caracteres"
