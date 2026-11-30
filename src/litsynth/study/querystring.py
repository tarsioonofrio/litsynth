"""String de busca informada pelo usuário: conferida no texto dele e convertida para cada base por regra, sem modelo.

A conversão só troca a sintaxe (campo e negação); termos, parênteses e operadores ficam como foram escritos. Quando isso
não é possível sem mudar o sentido, não há conversão automática (e quem chama avisa que a consulta foi adaptada).
"""
import re

_QUOTES = str.maketrans({"“": '"', "”": '"', "„": '"', "‘": "'", "’": "'"})
_TOKEN = re.compile(r'"[^"]*"|\(|\)|\bAND\s+NOT\b|\bANDNOT\b|\bAND\b|\bOR\b|\bNOT\b|[^\s()"]+')
_OPERATORS = {"AND", "OR", "NOT", "ANDNOT", "AND NOT"}
# TITLE(, KEY(, PUBYEAR, abs:... — um operador seguido de parêntese ("AND (") não é campo
_FIELD = re.compile(r"\b(?!(?:AND|NOT|ANDNOT|OR)\b)[A-Z][A-Z-]{2,}\s*\(|\bPUBYEAR\b|\b(?:ti|abs|all|cat|au):")


def flat(text: str) -> str:
    return " ".join(text.translate(_QUOTES).split())


def written(query: str, text: str) -> bool:
    """A string está literalmente no texto do usuário (a menos de espaços, quebras de linha e aspas tipográficas)?"""
    q = flat(query)
    return len(q) >= 5 and q in flat(text)


def looks_like_query(text: str) -> bool:
    return bool(re.search(r'(\)|")\s*\b(AND|OR)\b\s*(\(|")', flat(text)))


def _core(query: str) -> str | None:
    """A expressão sem o envelope TITLE-ABS-KEY(...); None se houver outros campos ou sintaxe própria de uma base."""
    q = flat(query)
    m = re.fullmatch(r"TITLE-ABS-KEY\s*\((.*)\)", q)
    if m:
        q = m.group(1).strip()
    if _FIELD.search(re.sub(r'"[^"]*"', '""', q)) or "{" in q or q.count("(") != q.count(")") or q.count('"') % 2:
        return None
    return q


def _tokens(core: str) -> list[str] | None:
    """Tokens da expressão; None se houver dois termos seguidos sem operador (cada base os combina de um jeito)."""
    out = [" ".join(t.split()) for t in _TOKEN.findall(core)]
    term = lambda t: t not in _OPERATORS and t not in "()"  # noqa: E731
    for a, b in zip(out, out[1:]):
        if (term(a) or a == ")") and (term(b) or b == "("):
            return None
    return out


def _join(tokens: list[str]) -> str:
    return " ".join(tokens).replace("( ", "(").replace(" )", ")")


def convert(query: str, source: str) -> str | None:
    if source == "scopus":
        q = flat(query)
        if _FIELD.search(re.sub(r'"[^"]*"', '""', q)):
            return q  # já está na sintaxe do Scopus: vai exatamente como foi escrita
        core = _core(query)
        if core is None:
            return None
        parts = core.split('"')  # o Scopus só nega com "AND NOT"; o que está entre aspas não muda
        parts[::2] = [re.sub(r"(?<!AND )\bNOT\b", "AND NOT", re.sub(r"\bANDNOT\b", "AND NOT", x)) for x in parts[::2]]
        return f'TITLE-ABS-KEY({chr(34).join(parts)})'
    core = _core(query)
    tokens = None if core is None else _tokens(core)
    if tokens is None or any("*" in t or "?" in t for t in tokens):  # curingas não valem fora do Scopus
        return None
    negation = ("NOT", "ANDNOT", "AND NOT")
    if source == "openalex":
        out = ["NOT" if t in negation else t for t in tokens]
        for i in range(len(out) - 1, 0, -1):
            if out[i] == "NOT" and out[i - 1] == "AND":
                del out[i - 1]
        text = _join(out)
        return None if "," in text else text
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
