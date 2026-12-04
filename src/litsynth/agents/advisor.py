"""Advisor: turns the user's question into a structured Task (plan) for approval."""
import json
import os

from ..llm import chat_model
from ..task import Task

SYSTEM = """You are the Advisor of a rigorous academic literature review workflow (PhD, computer architecture / AI accelerators).
Convert the user's question into a research plan that tools can execute.
- Write `question`, `scope_in/out`, `inclusion/exclusion` in the language of the user's question; the search queries in English.
- `queries`: 3 to 6 families. `scopus_query` must use Scopus syntax, e.g. TITLE-ABS-KEY("softmax" AND ("approximation" OR "hardware")).
  Use synonyms and variants (acronyms, spellings) and avoid terms that are too generic.
- `seeds`: only include titles the user cited; NEVER invent articles, authors, DOIs or titles.
- `extract_fields`: fields to be extracted from the articles (e.g. numerical precision, technology node, prefill/decode, evaluation method).
- Do not fill in `stages` (leave the default list).
- Be specific and conservative; record doubts in `scope_out` or `exclusion`, do not assume."""


def make_plan(con, question: str, notes: str = "", log=None) -> Task:
    model = os.environ["ADVISOR_MODEL"]
    task = chat_model(model, SYSTEM, f"User question:\n{question}\n\nAdditional notes:\n{notes or '-'}",
                      Task, log=log)
    task.stages = list(Task.model_fields["stages"].default_factory())  # orchestrator control, not the model's
    con.execute("INSERT INTO tasks(json, approved) VALUES(?,0)", (task.model_dump_json(),))
    con.commit()
    return task


def render_plan(task: Task) -> str:
    L = ["# Research plan", "", f"**Question:** {task.question}", ""]
    for title, items in (("Scope (includes)", task.scope_in), ("Scope (excludes)", task.scope_out),
                         ("Inclusion criteria", task.inclusion), ("Exclusion criteria", task.exclusion),
                         ("Fields to extract", task.extract_fields), ("Seeds", task.seeds)):
        L += [f"## {title}", *(f"- {i}" for i in items or ["(none)"]), ""]
    L += ["## Queries", *(f"- **{q.name}**: `{q.scopus_query}` {q.notes}" for q in task.queries), ""]
    L += [f"## Steps\n{' → '.join(task.stages)}", ""]
    return "\n".join(L)


def latest(con) -> tuple[int, Task, bool] | None:
    r = con.execute("SELECT id, json, approved FROM tasks ORDER BY id DESC LIMIT 1").fetchone()
    return (r["id"], Task.model_validate(json.loads(r["json"])), bool(r["approved"])) if r else None
