"""What the person meant by free text typed at a question of /auto: the answer, a question about something else or a request
for a command. The Advisor only reads and replies; it runs nothing (user request, 04/12/2026)."""
from typing import Literal

from pydantic import BaseModel

from .. import backends, obs
from ..llm import chat_model

LONG = 800  # a longer text is the material asked for (pasted description), not a side question


class Intent(BaseModel):
    kind: Literal["input", "both", "question", "command", "pause", "unclear"]
    reply: str = ""
    command: str = ""


SYSTEM = """

=== YOUR TASK NOW ===
The guided mode (/auto) asked the person something and they typed free text. Decide what they meant; do not assume it answers the
question.
- kind "input": it answers what was asked. A research topic or a research question IS a topic, even when written as a question
  ("how do language models run on FPGAs?"). So is a request to change the plan, when a change was asked for.
- kind "both": it answers what was asked and also asks you something else. Reply to the other part.
- kind "question": a question or comment about something else (the program, keys, databases, cost, a method, a greeting, doubt).
  Reply to it. It must not be used as the answer.
- kind "command": they want something done that is a command of the program (diagnostics, status, show, open a report...). Put the
  command in `command`, exactly as listed above, and say in `reply` what it does. You do not run it.
- kind "pause": they want to stop or leave.
- kind "unclear": you cannot tell whether it is the answer.
`reply`: in the language the person wrote, short and direct, only with what is above; if you do not know, say so. API keys are set
with `litsynth setup` in a terminal and checked with /doctor; never ask for a key. Databases: Scopus, OpenAlex, arXiv and Semantic Scholar;
DBLP, Google Scholar, Crossref, MDPI, IEEE Xplore and ACM only when the person names them in the research description (IEEE Xplore
also enters new plans when there is an IEEE API key). Open databases and open copies come first for IEEE and ACM; reading or
downloading from their websites automatically is off unless the person asks (/study set publisher_auto.+ ieee-metadata, ieee-pdf,
acm-metadata or acm-pdf; it needs a proxy). Empty for "input"."""


def interpret(model: str, context: str, waiting_for: str, text: str, previous: list[tuple[str, str]]) -> Intent | None:
    """None: it could not be interpreted (the caller asks the person)."""
    if len(text) > LONG:
        return Intent(kind="input")
    before = "".join(f"PERSON: {q}\nADVISOR: {a}\n" for q, a in previous[-4:])
    try:
        return chat_model(model, context + SYSTEM,
                          (f"Earlier side conversation:\n{before}\n" if before else "")
                          + f"The program asked for: {waiting_for}\n\nThe person typed:\n{text}", Intent, retries=1)
    except backends.QuotaExhausted:
        raise
    except Exception as e:  # noqa: BLE001
        obs.error("study.intent", e, waiting_for=waiting_for)
        return None
