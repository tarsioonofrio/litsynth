"""Estimativa grosseira do que o usuário terá de conferir, mostrada antes de aprovar o protocolo."""
import math

from . import answers
from .protocol import Protocol

INCLUDED = (0.10, 0.30)  # fração incluída suposta (não há como saber antes da triagem)
MINUTES = {"title": 0.5, "fulltext": 5.0, "answer": 1.5}  # por item conferido, suposição


def _sample(total: float, p: Protocol) -> int:
    return min(math.ceil(total), max(p.sample_min, math.ceil(p.sample_fraction * total)))


def estimate(p: Protocol, records: int) -> list[str]:
    """records: soma dos resultados das consultas (com duplicatas: é um teto)."""
    if p.pilot:
        records = min(records, p.pilot * len(p.queries))
    if not records:
        return ["Tamanho do trabalho: não dá para estimar sem os totais das consultas."]
    low, high = (records * f for f in INCLUDED)
    rows = [("triagem por título e resumo", _sample(records, p), _sample(records, p), MINUTES["title"])]
    if set(p.methods) & {"slr", "snowballing"} or "mapping" in p.methods:
        rows.append(("triagem por texto completo", _sample(low, p), _sample(high, p), MINUTES["fulltext"]))
    if "mapping" in p.methods:  # facetas ainda não existem: supõe 3 a 6 respostas por artigo
        rows.append(("classificações do mapeamento", _sample(low * 3, p), _sample(high * 6, p), MINUTES["answer"]))
    if "slr" in p.methods:
        rows.append(("notas de qualidade", _sample(low * len(p.quality), p), _sample(high * len(p.quality), p), MINUTES["answer"]))
        rows.append(("valores extraídos", _sample(low * len(p.extraction), p), _sample(high * len(p.extraction), p), MINUTES["answer"]))
    hours = [sum(row[i] * row[3] for row in rows) / 60 for i in (1, 2)]
    out = [f"Tamanho do trabalho (estimativa grosseira): até {records} registros antes de remover duplicados.",
           "Itens que VOCÊ vai conferir:"]
    out += [f"  - {name}: {a if a == b else f'{a} a {b}'}" for name, a, b, _ in rows]
    out.append(f"  tempo seu: cerca de {hours[0]:.1f} a {hours[1]:.1f} h (supondo {INCLUDED[0]:.0%} a {INCLUDED[1]:.0%} incluídos, "
               f"{MINUTES['title']} min por resumo, {MINUTES['fulltext']:.0f} min por texto completo e {MINUTES['answer']} min por resposta)")
    if "snowballing" in p.methods:
        out.append("  o snowballing acrescenta rodadas e novas amostras; não está na conta")
    out.append("  o tempo da máquina é à parte: a leitura dos artigos e a redação podem levar horas")
    return out


def remaining(con, study: str, p: Protocol, rows: list, phase: str) -> list[str]:
    """Chamadas a modelos que faltam para estes artigos (máximos: nem todo item gera conferência ou desempate)."""
    from .slr import versions
    n = len(rows)
    ids = {r["id"] for r in rows}
    out = []
    if phase == "title":
        out.append(f"  texto completo: baixar {n} PDFs e {2 * n} leituras, mais os desempates")
    if "mapping" in p.methods:
        out.append(f"  mapeamento: leitura e classificação de {n} artigos")
    if "slr" in p.methods:
        v = versions(p)
        graded = [ids & set(answers.load(con, study, "quality", v["quality"], role)) for role in ("A", "B")]
        settled = ids & set(answers.load(con, study, "quality", v["quality"]))
        extracted = ids & set(answers.load(con, study, "extraction", v["extraction"]))
        if left := 2 * n - sum(map(len, graded)):
            out.append(f"  qualidade: {left} leituras")
        if left := n - len(settled):
            out.append(f"  desempate da qualidade: até {left} leituras do texto inteiro pelo Advisor")
        if left := n - len(extracted):
            out.append(f"  extração: {left} leituras e até {left * len(p.extraction)} conferências do Reviewer")
        deep = min(n, p.deep_limit or n)
        out.append(f"  redação: {deep} estudos lidos em detalhe, se mantido o limite atual (você decide antes de escrever)")
    return ["O que falta, em chamadas a modelos:", *out] if out else []
