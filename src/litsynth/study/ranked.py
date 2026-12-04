"""Databases without boolean search (Crossref, and MDPI through it).

Crossref ranks by the words and ignores AND, OR and NOT; sending all the synonyms at once buries the relevant works under
those with the common words. So the tool makes one search per combination of the alternative terms, examines the most
relevant works of each (about `crossref_top` in all), looks for the missing abstracts by DOI and applies the boolean query
itself to title and abstract. It is not an exhaustive search, and every report says so.
"""
import json
import re
import unicodedata

from . import querystring

SOURCES = {"crossref": ("Crossref", ""), "mdpi": ("MDPI, through Crossref", "10.3390")}  # name, DOI prefix
MAX_TOP = 10000  # the API does not page further than this
MAX_SEARCHES = 60  # combinations of one query
MIN_DEPTH = 50  # works examined in each search, whatever the number of combinations (up to `crossref_top`)
_NEGATION = ("NOT", "ANDNOT", "AND NOT")


def parse(query: str):
    """The boolean query as a tree: ("or", ...), ("and", ...), ("not", x) or a term. ValueError if it is not plain boolean."""
    core = querystring._core(query)
    tokens = None if core is None else querystring._tokens(core)
    if not tokens:
        raise ValueError("write a plain boolean query (terms or quoted phrases joined by AND, OR, NOT; no field names)")
    at = 0

    def peek():
        return tokens[at] if at < len(tokens) else None

    def take():
        nonlocal at
        at += 1
        return tokens[at - 1]

    def either():
        parts = [both()]
        while peek() == "OR":
            take()
            parts.append(both())
        return parts[0] if len(parts) == 1 else ("or", *parts)

    def both():
        parts = [unary()]
        while peek() == "AND" or peek() in _NEGATION:
            word = take()
            parts.append(unary() if word == "AND" else ("not", unary()))
        return parts[0] if len(parts) == 1 else ("and", *parts)

    def unary():
        word = peek()
        if word is None or word in ("AND", "OR", ")"):
            raise ValueError(f"misplaced operator or parenthesis in {query!r}")
        take()
        if word in _NEGATION:
            return ("not", unary())
        if word == "(":
            inside = either()
            if peek() != ")":
                raise ValueError(f"unmatched parentheses in {query!r}")
            take()
            return inside
        if not _words(word):
            raise ValueError(f"empty term in {query!r}")
        return word

    tree = either()
    if at != len(tokens):
        raise ValueError(f"unmatched parentheses in {query!r}")
    return tree


def _words(text: str, keep: str = "") -> list[str]:
    flat = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.findall(rf"[a-z0-9{re.escape(keep)}]+", flat)


def matches(tree, text: str) -> bool:
    """Whole words and phrases (hyphens count as spaces); * and ? are wildcards; no stemming."""
    flat = " ".join(_words(text))

    def holds(node) -> bool:
        if isinstance(node, str):
            pattern = " ".join(w.replace("*", "[a-z0-9]*").replace("?", "[a-z0-9]") for w in _words(node, "*?"))
            return re.search(rf"(?<![a-z0-9]){pattern}(?![a-z0-9])", flat) is not None
        if node[0] == "not":
            return not holds(node[1])
        return (any if node[0] == "or" else all)(holds(x) for x in node[1:])

    return holds(tree)


def searches(tree) -> list[str]:
    """The word searches that cover the query: one per combination of its alternative terms (negated terms are not sent)."""
    def walk(node) -> list[tuple]:
        if isinstance(node, str):
            return [(node.strip('"').replace("*", "").replace("?", ""),)]
        if node[0] == "not":
            return [()]
        parts = [walk(x) for x in node[1:]]
        if node[0] == "or":
            out = [c for part in parts for c in part]
        else:
            out = [()]
            for part in parts:
                out = [a + b for a in out for b in part]
                if len(out) > MAX_SEARCHES:
                    break
        if len(out) > MAX_SEARCHES:
            raise ValueError(f"more than {MAX_SEARCHES} combinations of terms; use fewer synonyms or split it into several queries")
        return out

    found = list(dict.fromkeys(" ".join(c).lower() for c in walk(tree) if c))
    if not found:
        raise ValueError("the query has only negated terms")
    return found


def depth(top: int, n: int) -> int:
    """Works examined in each of the `n` searches."""
    return max(-(-top // n), min(top, MIN_DEPTH))


def top_of(source: str, p) -> int:
    """How many results are examined (0 for the databases with their own boolean search)."""
    return (p.pilot or p.crossref_top) if source in SOURCES else 0


def limitations(con, study: str, p) -> list[str]:
    out = []
    for q in p.queries:
        if q.source not in SOURCES:
            continue
        r = con.execute("SELECT * FROM query_runs WHERE study=? AND source=? AND query=? AND complete=1 AND pilot=? AND top=? "
                        "ORDER BY id DESC LIMIT 1", (study, q.source, q.query, p.pilot, top_of(q.source, p))).fetchone()
        if not r:
            continue
        n = json.loads(r["note"])
        out.append(f"- {SOURCES[q.source][0]} has no boolean search: the tool made {n['searches']} word search(es), one per "
                   f"combination of the alternative terms of the query, and examined the works ranked most relevant in each (up to "
                   f"{n['depth']} per search; the largest matched {r['total']} works), {n['examined']} different works in all "
                   f"({r['ts'][:10]}). It then applied the query to title and abstract (whole words, no stemming), keeping "
                   f"{r['retrieved']}. {n['without_abstract']} of those examined had no abstract and were matched on the title only. "
                   + ("Every work matched was examined." if n["exhaustive"] else "This search is not exhaustive."))
    return out
