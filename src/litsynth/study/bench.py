"""Tries another model on the title-and-abstract screening of a finished study, without changing the study (user request,
04/12/2026): how often it agrees with the decisions already taken and how many included records it would lose."""
import random
import re
import time
from pathlib import Path

from .. import backends, obs
from ..llm import chat_model
from .protocol import Protocol, folder
from .screen import BATCH, TITLE_SYS, Votes, _record, decisions, eligible, kappa, plan_text

SIZE = 200
KEEP = 0.95  # share of the included records that a new Candidate should still carry forward: a rule of thumb


def run(con, root: Path, study: str, p: Protocol, model: str, size: int = SIZE, say=print) -> Path:
    title = decisions(con, study, "title", p.criteria_hash())
    judged = [r for r in eligible(con, study, "title", p) if "final" in title.get(r["id"], {})]
    if not judged:
        raise SystemExit("litsynth: there is no title-and-abstract screening to compare with; finish one first.")
    chosen = sorted(random.Random(p.seed).sample(judged, min(size, len(judged))), key=lambda r: r["id"])
    plan = plan_text(p)
    jobs = [chosen[i:i + BATCH] for i in range(0, len(chosen), BATCH)]
    say(f"  {model}: {len(chosen)} records already screened, {len(jobs)} requests (nothing in the study changes)")
    got, failed, start = {}, 0, time.time()
    for n, batch in enumerate(jobs, 1):  # one at a time: free tiers limit requests per minute
        user = f"PROTOCOL\n{plan}\n\nPAPERS\n" + "\n\n".join(map(_record, batch))
        try:
            with backends.metadata_only():
                votes = chat_model(model, TITLE_SYS, user, Votes).votes
        except backends.QuotaExhausted as e:
            obs.error("study.bench", e, model=model, done=n - 1)
            say(f"  stopped: {e}")
            break
        except Exception as e:  # noqa: BLE001  (a failed batch is part of the result)
            obs.error("study.bench", e, model=model)
            failed += 1
            say(f"  request {n}: failed ({type(e).__name__}: {str(e)[:120]})")
            continue
        wanted = {r["id"] for r in batch}
        got |= {v.id: v.decision for v in votes if v.id in wanted}
        say(f"  {n} of {len(jobs)}")
    if not got:
        raise SystemExit(f"litsynth: {model} returned no decision; see litsynth debug.")
    pairs = [("exclude" if got[r["id"]] == "exclude" else "include", title[r["id"]]["final"]["decision"]) for r in chosen
             if r["id"] in got]  # "unsure" goes on to the next step, as an inclusion does
    included = [r for r in chosen if r["id"] in got and title[r["id"]]["final"]["decision"] == "include"]
    lost = [r for r in included if got[r["id"]] == "exclude"]
    kept = 1 - len(lost) / len(included) if included else None
    k = kappa(pairs)
    used = sorted({v["model"] for r in chosen for role, v in title[r["id"]].items() if role != "final"})
    verdict = ("no included record in the sample: it does not tell what would be lost" if kept is None else
               f"it keeps {kept:.1%} of the included records; " + ("at or above" if kept >= KEEP else "BELOW") + f" the {KEEP:.0%} suggested")
    lines = [f"# Model comparison: {model}", "",
             "Title-and-abstract screening of this study repeated with another model. The reference is what the study decided "
             f"(models {', '.join(used)}), not a human judgement. Full-text steps and quotations were not tested.", "",
             "| Measure | Value |", "|---|---|", f"| Records compared | {len(got)} of {len(chosen)} |",
             f"| Requests that failed | {failed} of {len(jobs)} |",
             f"| Same decision | {sum(a == b for a, b in pairs) / len(pairs):.1%} |",
             f"| Cohen's kappa | {'not defined' if k is None else format(k, '.2f')} |",
             f"| Included records it would exclude | {len(lost)} of {len(included)} |",
             f"| Time | {(time.time() - start) / 60:.1f} min |", "", f"**Result:** {verdict}.", ""]
    if lost:
        lines += ["## Included records it would lose", "", *(f"- #{r['id']} {r['title']}" for r in lost), ""]
    path = folder(root, study) / f"bench-{re.sub(r'[^A-Za-z0-9._-]+', '-', model)}.md"
    path.write_text("\n".join(lines))
    say(f"  {verdict}")
    return path
