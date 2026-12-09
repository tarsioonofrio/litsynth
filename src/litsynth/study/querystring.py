"""Search string given by the user: checked against their text and converted to each database by rule, without a model.

The conversion only changes syntax; terms and boolean meaning stay as written. When that is not possible without changing
the meaning, there is no automatic conversion (and the caller warns that the query was adapted).
"""
import re

_QUOTES = str.maketrans({"“": '"', "”": '"', "„": '"', "‘": "'", "’": "'"})
_TOKEN = re.compile(r'"[^"]*"|\(|\)|\bAND\s+NOT\b|\bANDNOT\b|\bAND\b|\bOR\b|\bNOT\b|[^\s()"]+')
_OPERATORS = {"AND", "OR", "NOT", "ANDNOT", "AND NOT"}
# TITLE(, KEY(, PUBYEAR, abs:... — an operator followed by a parenthesis ("AND (") is not a field
_FIELD = re.compile(r"\b(?!(?:AND|NOT|ANDNOT|OR)\b)[A-Z][A-Z-]{2,}\s*\(|\bPUBYEAR\b|\b(?:ti|abs|all|cat|au):")


def flat(text: str) -> str:
    return " ".join(text.translate(_QUOTES).split())


def written(query: str, text: str) -> bool:
    """Is the string literally in the user's text (apart from spaces, line breaks and typographic quotes)?"""
    q = flat(query)
    return len(q) >= 5 and q in flat(text)


def looks_like_query(text: str) -> bool:
    return bool(re.search(r'(\)|")\s*\b(AND|OR)\b\s*(\(|")', flat(text)))


def _core(query: str) -> str | None:
    """The expression without the TITLE-ABS-KEY(...) wrapper; None if there are other fields or syntax specific to one database."""
    q = flat(query)
    m = re.fullmatch(r"TITLE-ABS-KEY\s*\((.*)\)", q)
    if m:
        q = m.group(1).strip()
    if _FIELD.search(re.sub(r'"[^"]*"', '""', q)) or "{" in q or q.count("(") != q.count(")") or q.count('"') % 2:
        return None
    return q


def _tokens(core: str) -> list[str] | None:
    """Tokens of the expression; None if there are two consecutive terms without an operator (each database combines them its own way)."""
    out = [" ".join(t.split()) for t in _TOKEN.findall(core)]
    term = lambda t: t not in _OPERATORS and t not in "()"  # noqa: E731
    for a, b in zip(out, out[1:]):
        if (term(a) or a == ")") and (term(b) or b == "("):
            return None
    return out


def _join(tokens: list[str]) -> str:
    return " ".join(tokens).replace("( ", "(").replace(" )", ")")


def _semantic_scholar(tokens: list[str]) -> str | None:
    """Plain boolean to the bulk search syntax (+ | -). Its documentation states no precedence: every mixed group is
    parenthesized with the usual one (NOT before AND before OR)."""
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
        return parts[0] if len(parts) == 1 else "(" + " | ".join(parts) + ")"

    def both():
        parts = [atom()]
        while peek() in ("AND", "NOT", "ANDNOT", "AND NOT"):
            if take() == "AND":
                parts.append(atom())
            else:
                parts.append("-" + atom())
        return parts[0] if len(parts) == 1 else "(" + " + ".join(parts) + ")"

    def atom():
        token = peek()
        if token is None or token in _OPERATORS or token == ")":
            if token == "NOT":
                take()
                return "-" + atom()
            raise ValueError
        take()
        if token == "(":
            inside = either()
            if peek() != ")":
                raise ValueError
            take()
            return inside
        word = token[1:-1] if token.startswith('"') else token
        if not word.strip() or any(c in word for c in '"()|+~'):
            raise ValueError
        return word if re.fullmatch(r"\w+", word) else f'"{word}"'

    try:
        out = either()
    except ValueError:
        return None
    return out if at == len(tokens) else None


def convert(query: str, source: str) -> str | None:
    if source == "scopus":
        q = flat(query)
        if _FIELD.search(re.sub(r'"[^"]*"', '""', q)):
            return q  # already in Scopus syntax: goes exactly as written
        core = _core(query)
        if core is None:
            return None
        parts = core.split('"')  # Scopus only negates with "AND NOT"; what is inside quotes does not change
        parts[::2] = [re.sub(r"(?<!AND )\bNOT\b", "AND NOT", re.sub(r"\bANDNOT\b", "AND NOT", x)) for x in parts[::2]]
        return f'TITLE-ABS-KEY({chr(34).join(parts)})'
    core = _core(query)
    tokens = None if core is None else _tokens(core)
    if tokens is None or any("*" in t or "?" in t for t in tokens):  # wildcards do not work outside Scopus
        return None
    if source == "semanticscholar":
        return _semantic_scholar(tokens)
    if source == "dblp":
        if any(t in ("NOT", "ANDNOT", "AND NOT") for t in tokens):
            return None  # DBLP's search syntax has no negation operator.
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
            return parts[0] if len(parts) == 1 else "(" + "|".join(parts) + ")"

        def both():
            parts = [atom()]
            while peek() == "AND":
                take()
                parts.append(atom())
            return " ".join(parts)

        def atom():
            token = peek()
            if token is None or token in ("AND", "OR", ")"):
                raise ValueError
            take()
            if token == "(":
                inside = either()
                if peek() != ")":
                    raise ValueError
                take()
                return inside
            if token.startswith('"') and token.endswith('"'):
                token = token[1:-1]
                if not token or any(c.isspace() for c in token):
                    raise ValueError  # DBLP does not preserve phrase searches.
            if any(c in token for c in '"()|') or not token.strip():
                raise ValueError
            return token

        try:
            converted = either()
            if at != len(tokens):
                return None
            return converted
        except ValueError:
            return None
    negation = ("NOT", "ANDNOT", "AND NOT")
    if source in ("openalex", "ieee", "acm", "crossref", "mdpi"):  # the same plain boolean syntax
        out = ["NOT" if t in negation else t for t in tokens]
        for i in range(len(out) - 1, 0, -1):
            if out[i] == "NOT" and out[i - 1] == "AND":
                del out[i - 1]
        text = _join(out)
        return None if "," in text and source == "openalex" else text
    out = []
    for t in tokens:
        if t in negation:
            if out and out[-1] == "AND":
                out.pop()
            out.append("ANDNOT")
        elif t in _OPERATORS or t in "()":
            out.append(t)
        else:
            out.append(f"(ti:{t} OR abs:{t})")
    return _join(out)


_EXCL_TOKEN = re.compile(r'"[^"]*"|[()]|[|+]|(?<![\w"])-(?=[("\w])|[^\s()"|+]+')
_EXCL_OPS = {"AND", "OR", "NOT", "ANDNOT", "|", "+"}


def _term(token: str) -> str:
    return token.strip('"').split(":", 1)[-1].strip('"') if not token.startswith('"') else token.strip('"')


def excluded(query: str) -> list[str]:
    """Words and phrases a query keeps out (after NOT, ANDNOT or the `-` of Semantic Scholar), in any of the databases' syntaxes.
    Code only: the person sees what the search will never return."""
    tokens = _EXCL_TOKEN.findall(query or "")
    out: list[str] = []
    i = 0
    while i < len(tokens):
        if tokens[i] in ("NOT", "ANDNOT", "-") and i + 1 < len(tokens):
            i += 1
            if tokens[i] == "(":
                depth = 1
                while depth and i + 1 < len(tokens):
                    i += 1
                    if tokens[i] == "(":
                        depth += 1
                    elif tokens[i] == ")":
                        depth -= 1
                    elif tokens[i] not in _EXCL_OPS:
                        out.append(_term(tokens[i]))
            elif tokens[i] not in _EXCL_OPS:
                out.append(_term(tokens[i]))
        i += 1
    return [t for t in dict.fromkeys(out) if t]
