"""How much of each subscription's 5-hour window what is left will spend, per step and per scope (how many studies go on).

It is an order-of-magnitude calculation, in characters sent: missing items × size per call (measured in the project itself
when there is a record), divided by what fits in a 5 h window of each provider. For Claude, with a weight per model and a capacity
learned from the recorded use (or measured once); for Codex and OpenCode Go, only the observed values below.
"""
import ast
import json
import time

from .. import backends, obs, record
from . import answers, select, slr, snowball
from .protocol import Protocol
from .screen import FULL_SYS, decisions, eligible, included

# characters sent per call; title and priority count per article (the calls carry batches)
SIZES = {"title": 1_900, "priority": 1_000, "fulltext": 48_000, "quality": 48_000, "extraction": 55_000, "check": 1_200,
         "note": 70_000, "writing": 30_000, "abstract": 3_500,
         "excerpts": 22_000}  # excerpts: title, abstract and ~20 thousand of excerpts (mean measured on 01/12/2026)  # writing: writing beyond the card, per discussed study (the least measured part)
LABELS = {"title": "title and abstract screening", "priority": "priority scores", "fulltext": "full-text screening",
          "keywords": "keywording", "classification": "classification", "quality": "quality", "extraction": "extraction and checking",
          "writing": "writing"}
WEIGHTS = {"haiku": (1 / 3, 1.0), "sonnet": (1.0, 1.0), "opus": (5 / 3, 5 / 3)}  # in "Sonnet characters": assumptions
CAPACITY = (5_400_000, 8_700_000)  # per 5 h window, in Sonnet characters (two windows observed on 29/11/2026)
# characters per 5 h window in the other providers: (minimum, maximum; None = the ceiling is not known)
OTHER_CAPACITY = {
    # 61 million went through in one window without refusal (29/11/2026, Plus plan): it is a floor
    ("codex", "gpt-6-luna"): (61_000_000, None),
    # floor: refusal for lack of balance after 70 million in one window (29/11/2026); ceiling: US$ 20 per window at the recorded cost
    ("opencode", "opencode-go/deepseek-v4.1-flash"): (70_000_000, 180_000_000),
}
NAMES = {"claude": "Claude", "codex": "Codex", "opencode": "OpenCode Go"}
TIEBREAK = 0.05  # fraction of screenings that goes to tie-break
TITLE_RATE, FULL_RATE = 0.4, 0.8  # assumed included fraction while there are not enough decisions
SCOPES = (30, 100, 200)
MIN_DELTA = 0.15  # use observed inside a window for it to serve as a measure
STAGES = {"base": "the database search", "title": "the title and abstract screening", "fulltext": "the full-text screening",
          "snowball": "the snowballing", "mapping": "the mapping", "review": "the systematic review"}
PARTS = {"base": ("title", "priority", "fulltext"), "title": ("title",), "fulltext": ("priority", "fulltext"), "snowball": ("title", "fulltext"), "mapping": ("keywords", "classification"),
         "review": ("quality", "extraction", "writing")}
NEW_PER_PAPER = 30  # new records per article expanded in snowballing, while there is no round to measure


def _weights(model: str) -> tuple[float, float] | None:
    """(optimistic weight, pessimistic weight) in the quota; None = not Claude."""
    provider, name, _ = backends.parse(model or "")
    if provider != "claude":
        return None
    return next((w for k, w in WEIGHTS.items() if k in name), (1.0, 1.0))


# ---------------------------------------------------------------- measures of the project itself

def sizes(root) -> tuple[dict, list[str]]:
    """Mean size per call measured in the project's records; (sizes, measured steps)."""
    from ..agents.survey import NOTE_SYS
    prompts = {"fulltext": FULL_SYS, "quality": slr.QUALITY_SYS, "extraction": slr.EXTRACT_SYS, "check": slr.JUDGE_SYS, "note": NOTE_SYS}
    # title screening and full-text screening start the same: the compared passage must go beyond the common part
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
    """For each weight assumption: ((smallest, largest) capacity of a window, whether it came from the recorded use)."""
    windows: dict[float, list[dict]] = {}
    for e in obs.read_events(20_000):
        if e.get("kind") == "llm_backend" and e.get("provider") == "claude" and e.get("resets") and e.get("used") is not None:
            windows.setdefault(e["resets"], []).append(e)
    out = []
    for h in (0, 1):
        found = []
        for calls in windows.values():
            delta = max(c["used"] for c in calls) - calls[0]["used"]
            if delta >= MIN_DELTA:  # includes the other use of the account in the period: it is what is really left for the tool
                spent = sum(c["prompt_chars"] * (_weights("claude:" + c["model"]) or (1, 1))[h] for c in calls[1:])
                if spent:
                    found.append(spent / delta)
        out.append(((min(found), max(found)), True) if found else (CAPACITY, False))
    return out


# ---------------------------------------------------------------- what is left

def remaining(con, study: str, p: Protocol, limit: int | None, size: dict) -> tuple[int, dict[str, dict[str, float]]]:
    """(studies that reach the end, {step: {role: characters}}) with at most `limit` studies; None = no cut."""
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
    from . import mapping
    if mapping.abstract_only(con, study, p):  # no PDF and no full-text screening: only priority scores and classification
        possible = len(inside) + unjudged * rate
        studies = possible if limit is None else min(limit, possible)
        if limit is not None and limit < possible:
            scored = answers.load(con, study, select.KIND, select.version(p))
            add("priority", "A", sum(c not in scored for c in inside) + unjudged * rate, size["priority"])
        try:
            done = set(answers.load(con, study, "classification", mapping.answer_version(con, study, p)))
            approved = True
        except SystemExit:  # facets not approved yet
            done, approved = set(), False
        left = max(0, studies - len(done & set(inside)))
        if not approved:
            add("keywords", "A", left, size["title"])
        add("classification", "A", left, size["abstract"])
        return round(studies), need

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
    if limit is not None and limit < possible:  # cutting requires scoring the candidates first
        scored = answers.load(con, study, select.KIND, select.version(p))
        left = sum(c not in scored and c not in gone for c in inside) + unjudged * rate
        add("priority", "A", left, size["priority"])
        add("priority", "B", min(left, select.SAMPLE) if not scored else 0, size["priority"])
    for role in ("A", "B"):
        half = sum(role in full.get(c, {}) for c in unread)  # one reviewer already read it
        add("fulltext", role, to_read - min(half, to_read), size["fulltext"])
    add("fulltext", "C", to_read * TIEBREAK, size["fulltext"])

    known = set(kept)
    if limit is not None and limit == p.selection_limit:  # the current selection: only what belongs to it counts as done
        known &= {r["id"] for r in included(con, study, p)[0]}
    if "mapping" in p.methods:
        if p.mapping_scope == "all" or (_own_mapping(p) and limit == (p.selection_limit or None)):  # "all" does not depend on the cut
            _mapping_need(con, study, p, size, add)
        else:
            classified = known & set(answers_of(con, study, "classification"))
            add("keywords", "A", studies - len(classified), size["title"])
            add("classification", "A", studies - len(classified), size["abstract" if p.mapping_reading == "abstract" else "fulltext"])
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


READINGS = {"fulltext": ("full text", "full text when there is one"),
            "excerpts": ("excerpts by embeddings", "title, abstract and excerpts chosen by embeddings when there is text"),
            "abstract": ("title and abstract only", "title and abstract")}
INDEX_SECONDS = 10  # indexing one article on the CPU: 8.9 s on 8 articles (01/12/2026), a single measure; order of magnitude


def reading_options(con, root, study: str, p: Protocol, models: dict) -> list[str]:
    """The consumption of the mapping in each reading mode, side by side, for the person to choose."""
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
            line += f" · index {todo} articles first (CPU, about {todo * INDEX_SECONDS // 60 + 1} min)"
        out.append(line + ("   <- current" if mode == p.mapping_reading else ""))
    if mapping.by_abstract(con, study, p):
        out.append("  Title and abstract needs no PDF. The other two first download the PDFs and screen them at full text "
                   "(more time and quota, not counted above).")
    return out


def _own_mapping(p: Protocol) -> bool:
    """The mapping has its own scope or reading: the calculation does not follow that of the analysis."""
    return p.mapping_scope == "all" or p.mapping_reading != "fulltext"


def _mapping_need(con, study: str, p: Protocol, size: dict, add) -> int:
    """Adds what is left of the mapping with the articles it really covers; returns how many it covers."""
    from . import mapping
    papers = mapping.mapped(con, study, p)
    try:
        done, approved = set(answers.load(con, study, "classification", mapping.answer_version(con, study, p))), True
    except SystemExit:  # facets not approved yet
        done, approved = set(), False
    for r in papers:
        if r["id"] in done:
            continue
        # an article whose PDF was not tried yet is counted as having text, so that the reading modes compare fairly
        read = p.mapping_reading != "abstract" and (answers.pdf_path(con, r["id"])
                                                    or not con.execute("SELECT 1 FROM pdfs WHERE candidate_id=?", (r["id"],)).fetchone())
        if not approved:  # keywording only exists before approving the facets
            add("keywords", "A", 1, size["title"])
        add("classification", "A", 1, (size["excerpts"] if p.mapping_reading == "excerpts" else size["fulltext"]) if read
            else size["abstract"])
    return len(papers)


def answers_of(con, study: str, kind: str) -> list[int]:
    return [r[0] for r in con.execute("SELECT DISTINCT candidate_id FROM answers WHERE study=? AND kind=?", (study, kind))]


def without_reviewer(need: dict) -> dict:
    """No reviewer: there is no second vote, tie-break or priority sample; the checks go to the Advisor."""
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
    """{provider: (windows in the best case, in the worst, characters)}; None = unknown."""
    out: dict[str, list] = {}
    for roles in need.values():
        for role, chars in roles.items():
            model = models.get(role)
            if not model:
                continue
            provider, name, _ = backends.parse(model)
            if provider not in NAMES:  # a local model has no quota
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
    """{provider: (fraction already used of the 5 h window, when it renews)}, where it can be known without spending tokens."""
    out = {}
    last = next((e for e in reversed(obs.read_events(2000))
                 if e.get("kind") == "llm_backend" and e.get("provider") == "claude" and e.get("resets")), None)
    if last and last["resets"] > time.time():
        out["claude"] = (last["used"], last["resets"])
    elif last:
        out["claude"] = (0.0, 0)  # the window of the last record already renewed
    if got := backends.codex_usage():
        out["codex"] = got
    return out


def _pct(x: float) -> str:
    v = x * 100
    return "0%" if v == 0 else "<1%" if v < 1 else f"{v:.0f}%"


def share(low: float | None, high: float | None) -> str:
    """"4% to 7%" of the 5 h window; above one window, says how many."""
    if high is None:
        return "not measured"
    if not low:
        text = f"up to {_pct(high)}"
    else:
        text = _pct(low) if _pct(low) == _pct(high) else f"{_pct(low)} to {_pct(high)}"
    if high > 1:
        windows = [f"{x:.1f}" for x in (low or 0, high)]
        text += f" ({windows[1]} windows at most)" if not low else f" ({windows[0]} to {windows[1]} windows)"
    return text


def _basis(models: dict, caps: list, measured: list[str]) -> str:
    used = {backends.parse(m)[0] for m in models.values() if m}
    parts = []
    if "claude" in used:
        parts.append("Claude: capacity " + ("learned from the use recorded in this project" if all(c[1] for c in caps) else
                                              "measured only once in another run")
                     + (", with Haiku weighing between 1/3 and the same as Sonnet" if any("haiku" in (m or "") for m in models.values())
                        else ""))
    if "codex" in used:
        parts.append("Codex: only a floor of the window is known, hence “up to”")
    if "opencode" in used:
        parts.append("OpenCode Go: one observed refusal and the recorded cost")
    return ("Order of magnitude; the observed values are from one account, yours may differ. " + "; ".join(parts)
            + ("; sizes measured in this project." if measured else "."))


def report(con, root, study: str, p: Protocol, models: dict, limits: list[int] | None = None) -> list[str]:
    """Lines ready to show. models: {"A": candidate, "B": reviewer, "C": advisor}."""
    if not eligible(con, study, "title", p):
        return ["Consumption estimate: there are no records yet; run the search first."]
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
        return ["Consumption estimate: nothing left that calls subscription models."]
    out = ["Consumption of the 5 h window for what is LEFT, by number of studies (above 100% = more than one window):",
           f"{'studies':>12} | " + " | ".join(f"{NAMES[k]:<24}" for k in providers)]
    for limit, n, need in needs:
        got = usage(need, models, caps)
        label = f"all (~{n})" if limit is None else str(limit)
        out.append(f"{label:>12} | " + " | ".join(f"{share(*got[k][:2]) if k in got else '0%':<24}" for k in providers))
    parts = {s: sum(r.values()) for s, r in biggest.items()}
    if sum(parts.values()):
        out.append("Where the characters go (all): " + ", ".join(
            f"{LABELS[s]} {v / sum(parts.values()):.0%}" for s, v in sorted(parts.items(), key=lambda x: -x[1]) if v))
    out += _now(current(), providers)
    out.append(_basis(models, caps, measured) + " The writing is counted whole, even if already started; it does not include snowballing or "
               "repetitions after failures.")
    return out


def _now(now: dict, providers: list[str]) -> list[str]:
    got = [f"{NAMES[k]} {now[k][0]:.0%}" + (f" (renews {backends.when(now[k][1])})" if now[k][1] else "")
           for k in providers if k in now]
    return ["Already used of the current window: " + ", ".join(got) + "."] if got else []


# ---------------------------------------------------------------- before each step

def _screening(records: float, size: dict) -> dict:
    """Screening of records that are not in the database yet."""
    read = records * TITLE_RATE
    return {"title": {"A": records * size["title"], "B": records * size["title"], "C": records * TIEBREAK * size["title"]},
            "fulltext": {"A": read * size["fulltext"], "B": read * size["fulltext"], "C": read * TIEBREAK * size["fulltext"]}}


ECONOMY_LIMIT = 100  # articles suggested to whoever has a single model program: a rule of thumb, not a measurement


def single_program(models: dict) -> bool:
    """Every role runs on the same subscription program, so all the work comes out of one quota."""
    used = {backends.parse(m)[0] for role, m in models.items() if role in ("A", "B", "C") and m and m != backends.NO_REVIEWER}
    return len(used) == 1 and used <= {*NAMES, *backends.api_providers()}


def economy_hint(con, root, study: str, p: Protocol, models: dict, name: str, records: int | None = None) -> list[str]:
    """With a single program and no limit yet, proposes one. Only a proposal: nothing is cut unless the person types it."""
    if p.selection_limit or name == "snowball" or not single_program(models):
        return []
    size, _ = sizes(root)
    available = _stage_need(con, study, p, name, size, 0, records)[2]
    if available <= ECONOMY_LIMIT:
        return []
    return [f"You have a single model program, so everything comes out of one quota: I suggest limiting to {ECONOMY_LIMIT} articles "
            f"(type {ECONOMY_LIMIT}). The most relevant are chosen by a declared rule and the report says the review is not "
            "exhaustive. Enter keeps them all."]


def _no_full_text(con, study: str, p: Protocol) -> bool:
    from . import mapping
    return mapping.abstract_only(con, study, p)


def _expand(con, study: str, p: Protocol) -> tuple[int, float, str]:
    """(articles to expand, expected new records, where the calculation came from)."""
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
        return papers, papers * rate, f"{rate:.0f} new records per article, as in the previous rounds"
    return papers, papers * NEW_PER_PAPER, f"assuming {NEW_PER_PAPER} new records per article, with no round to measure yet"


def _stage_need(con, study: str, p: Protocol, name: str, size: dict, limit: int, records: int | None) -> tuple[str, dict, int]:
    """(volume in words, missing calls, how many articles there are to limit) with at most `limit` (0 = all)."""
    every = p.model_copy(update={"selection_limit": 0})
    cap = f", at most {limit}" if limit else ""
    if name == "base" and records is not None:
        records = min(records, p.pilot * len(p.queries)) if p.pilot else records
        need = _screening(records, size)
        available = round(records * TITLE_RATE * FULL_RATE)
        if _no_full_text(con, study, p):
            need.pop("fulltext")
            available = round(records * TITLE_RATE)
        if limit and limit < available:
            need["fulltext"] = {r: v * limit / available for r, v in need["fulltext"].items()}
            need["priority"] = {"A": records * TITLE_RATE * size["priority"]}
        return (f"up to {records} records in the databases (with duplicates), assuming {TITLE_RATE:.0%} pass the abstract; "
                f"about {available} studies at the end{cap}"), need, available
    if name == "snowball":
        papers, new, how = _expand(con, study, every)
        used = min(papers, limit) if limit else papers
        new = new * used / papers if papers else new
        screening = _screening(new, size)
        if _no_full_text(con, study, p):
            screening.pop("fulltext")
        return f"{used} articles to expand; about {new:.0f} new records to screen ({how})", screening, papers
    if name == "mapping" and _own_mapping(p):
        own: dict = {}

        def add(stage: str, role: str, items: float, chars: int) -> None:
            by = own.setdefault(stage, {})
            by[role] = by.get(role, 0) + items * chars

        n = _mapping_need(con, study, p, size, add)
        how = READINGS[p.mapping_reading][1]
        return f"{n} studies in the mapping ({how})", own, n
    available, everything = remaining(con, study, every, None, size)
    if name in ("mapping", "review"):
        available = len(included(con, study, every)[0])
    q = p.model_copy(update={"selection_limit": limit})
    if not limit or limit >= available:
        studies, need = (available, everything) if limit != p.selection_limit else remaining(con, study, p, limit or None, size)
    else:  # with scores one knows which stay; without them, what was done counts as belonging to the chosen ones
        studies, need = remaining(con, study, every if select.unscored(con, study, q) else q, limit, size)
    if name in ("mapping", "review"):
        studies = min(limit or available, available)
        detail = f"; the writing discusses at most {p.deep_limit} in detail" if name == "review" and 0 < p.deep_limit < studies else ""
        return f"{studies} studies{detail}", need, available
    if name == "title":
        return f"{len(eligible(con, study, 'title', p))} records", need, available
    return f"about {studies} studies at the end{cap}", need, available


def stage(con, root, study: str, p: Protocol, models: dict, name: str, records: int | None = None,
          limit: int | None = None) -> list[str]:
    """Estimated consumption of a step with at most `limit` articles (default: the protocol's; 0 = all) and, when the number
    changes the consumption, the same calculation for other numbers."""
    size, measured = sizes(root)
    limit = p.selection_limit if limit is None else limit
    def part(n):
        volume, need, available = _stage_need(con, study, p, name, size, n, records)
        return volume, without_reviewer(need) if models.get("B") == "none" else need, available
    keep = lambda need: {k: v for k, v in need.items() if k in PARTS[name] and sum(v.values()) >= 1}  # noqa: E731
    volume, need, available = part(limit)
    need = keep(need)
    out = [f"Estimate for {STAGES[name]}: {volume}.",
           *(f"  - {LABELS[k]}: {_millions(sum(v.values()))}" for k, v in need.items())]
    caps, now = capacity(), current()
    subscribed = bool(usage(need, models, caps))
    if need and not subscribed:
        out.append("  no subscription model in this step.")
    elif need:
        out.append("How much of the 5 h window this step should consume:")
        for provider, (low, high, chars) in usage(need, models, caps).items():
            line = f"  {NAMES.get(provider, provider)}: {share(low, high)}"
            if provider in now:
                used, resets = now[provider]
                line += f" · already used {used:.0%}" + (f", renews {backends.when(resets)}" if resets else "")
                if high is not None:
                    most = backends._quota["max"] if provider == "claude" else 1.0
                    line += " · fits in the current window" if used + high <= most else " · may not fit in the current window"
            if high is None:
                line += f" ({_millions(chars)})"
            out.append(line)
        if set(usage(need, models, caps)) & {"claude", "codex", "opencode"}:
            out.append(f"  On Claude and Codex the tool pauses by itself at {backends._quota['max']:.0%}; on OpenCode Go, only when "
                       "it refuses.")
    else:
        out.append("  nothing that calls models.")
    if name != "title" and available > 1:
        scopes = sorted({n for n in (*SCOPES, limit) if 0 < n < available})
        rows = [(n, usage(keep(part(n)[1]), models, caps)) for n in (*scopes, 0)]
        providers = [k for k in NAMES if any(k in got for _, got in rows)]
        if providers:
            out += ["This step with another number of articles:",
                    f"{'articles':>14} | " + " | ".join(f"{NAMES[k]:<24}" for k in providers),
                    *(f"{str(n) if n else f'all (~{available})':>14} | "
                      + " | ".join(f"{share(*got[k][:2]) if k in got else '0%':<24}" for k in providers) for n, got in rows)]
    if subscribed:
        out.append(_basis(models, caps, measured))
    return out


def _millions(chars: float) -> str:
    return f"{chars / 1e6:.1f} million characters" if chars >= 1e6 else \
        f"{max(1, round(chars / 1e3))} thousand characters"
