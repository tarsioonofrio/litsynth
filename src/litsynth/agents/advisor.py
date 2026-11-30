"""Advisor: transforma a pergunta do usuário em uma Task estruturada (plano) para aprovação."""
import json
import os

from ..llm import chat_model
from ..task import Task

SYSTEM = """Você é o Advisor de um fluxo de revisão de literatura acadêmica rigorosa (doutorado, arquitetura de computadores / aceleradores de IA).
Converta a pergunta do usuário em um plano de pesquisa executável por ferramentas.
- Escreva `question`, `scope_in/out`, `inclusion/exclusion` em português; as consultas de busca em inglês.
- `queries`: 3 a 6 famílias. `scopus_query` deve usar a sintaxe do Scopus, p.ex. TITLE-ABS-KEY("softmax" AND ("approximation" OR "hardware")).
  Use sinônimos e variantes (acrônimos, grafias) e evite termos genéricos demais.
- `seeds`: só inclua títulos que o usuário citou; NUNCA invente artigos, autores, DOIs ou títulos.
- `extract_fields`: campos que devem ser extraídos dos artigos (ex.: precisão numérica, nó tecnológico, prefill/decode, método de avaliação).
- Não preencha `stages` (deixe a lista padrão).
- Seja específico e conservador; marque dúvidas em `scope_out` ou em `exclusion`, não presuma."""


def make_plan(con, question: str, notes: str = "", log=None) -> Task:
    model = os.environ["ADVISOR_MODEL"]
    task = chat_model(model, SYSTEM, f"Pergunta do usuário:\n{question}\n\nObservações adicionais:\n{notes or '-'}",
                      Task, log=log)
    task.stages = list(Task.model_fields["stages"].default_factory())  # controle do orquestrador, não do modelo
    con.execute("INSERT INTO tasks(json, approved) VALUES(?,0)", (task.model_dump_json(),))
    con.commit()
    return task


def render_plan(task: Task) -> str:
    L = ["# Plano de pesquisa", "", f"**Pergunta:** {task.question}", ""]
    for title, items in (("Escopo (inclui)", task.scope_in), ("Escopo (exclui)", task.scope_out),
                         ("Critérios de inclusão", task.inclusion), ("Critérios de exclusão", task.exclusion),
                         ("Campos a extrair", task.extract_fields), ("Seeds", task.seeds)):
        L += [f"## {title}", *(f"- {i}" for i in items or ["(nenhum)"]), ""]
    L += ["## Consultas", *(f"- **{q.name}**: `{q.scopus_query}` {q.notes}" for q in task.queries), ""]
    L += [f"## Etapas\n{' → '.join(task.stages)}", ""]
    return "\n".join(L)


def latest(con) -> tuple[int, Task, bool] | None:
    r = con.execute("SELECT id, json, approved FROM tasks ORDER BY id DESC LIMIT 1").fetchone()
    return (r["id"], Task.model_validate(json.loads(r["json"])), bool(r["approved"])) if r else None
