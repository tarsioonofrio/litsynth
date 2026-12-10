"""`/auto` (and `litsynth auto`): does the next step of the study, in sequence, and only stops when it needs the user.

User decisions: approve the protocol and the facets, check samples (one item at a time, in the terminal) and solve problems.
Everything is saved at each answer: interrupting and calling again continues from the same point.
"""
import csv
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import textwrap
import time
from collections import Counter, deque
from pathlib import Path

from pydantic import ValidationError

from .. import backends, names, obs, project, report_html, viewer
from ..tools import clock, proxy
from ..tools.fetch import publisher_of
from . import (advice, answers, edit, estimate, flow, intent, landscape, lookup, manual, mapping, overview, preprints, protocol, querystring, ranked, recovery, screen, search, select, slr,
               snowball, workload)
from .edit import apply as apply_edit
from .protocol import POST_HOC

PILOT_SIZE, PILOT_SAMPLE = 25, 10  # pilot mode: results per query and sample minimum
IEEE_HTML_EXPORT_MIN_RESULTS = 51  # more than two 25-result HTML pages
# does the user's text mention each choice? (only to say "you asked" or "my suggestion")
_ASKED = {"databases": r"scopus|openalex|arxiv|semantic ?scholar|dblp|ieee|\bacm\b|google scholar|crossref|mdpi|\bbases?\b|database|string de busca",
          "snowballing": r"snowball|bola de neve|cita[çc][õo]es|refer[êe]ncias|citations",
          "mapping": r"mapeamento|mapping|\bmapa\b|\bSMS\b",
          "review": r"revis[ãa]o sistem[áa]tica|systematic (literature )?review|\bSLR\b|\bRSL\b"}
RESUME = "Paused. Use /auto (or litsynth auto) to resume."


class Pause(Exception):
    pass


class Replan(Exception):
    """The person changed the number of articles: the next step is recomputed."""


# ---------------------------------------------------------------- where the study is

def _waive_key(study: str, *parts) -> str:
    return ":".join(["waive", study, *map(str, parts)])


def waived(con, study: str, *parts) -> bool:
    """The user decided to go on despite a failed sample (the report still shows the failure)."""
    return con.execute("SELECT 1 FROM meta WHERE key=?", (_waive_key(study, *parts),)).fetchone() is not None


def screening_pending(con, study: str, phase: str, p) -> list[int]:
    crit = p.criteria_hash()
    return [b for b in screen.unchecked(con, study, phase, p) if not waived(con, study, phase, crit, b)]


def forced(con, study: str) -> bool:
    return con.execute("SELECT 1 FROM meta WHERE key LIKE ?", (_waive_key(study) + ":%",)).fetchone() is not None


def _ieee_export_key(study: str, q) -> str:
    digest = hashlib.sha256(q.query.encode()).hexdigest()[:16]
    return f"ieee-export:{study}:{digest}"


def _draft_changed(root: Path, study: str, approved) -> bool:
    path = root / "outputs" / study / "protocol.json"
    if not path.exists():
        return False
    try:
        return protocol.stored(path.read_text()) != approved
    except ValidationError:
        return True


# steps whose cost grows with the number of articles: before them the volume is checked
_EXPENSIVE = ("fetch", "facets", "classify", "quality", "extract", "review")


def _checkpoint_key(study: str, p) -> str:
    return f"checkpoint:{study}:{p.criteria_hash()}:{p.year_from}:{p.year_to}"


def oversize(con, study: str, p) -> int | None:
    """How many articles would go on, if more than the user already accepted; otherwise None."""
    if not p.checkpoint:
        return None
    n = len(screen.included(con, study, p)[0])
    if n == 0:  # full reading started and included nobody yet
        return None
    accepted = con.execute("SELECT value FROM meta WHERE key=?", (_checkpoint_key(study, p),)).fetchone()
    limit = int(accepted[0]) + p.checkpoint if accepted else p.checkpoint  # snowballing can make the set grow
    return n if n > limit else None


def accept_volume(con, study: str, p, n: int) -> None:
    con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (_checkpoint_key(study, p), str(n)))
    con.commit()
    obs.event("study_volume_accepted", study=study, articles=n)


def state(con, root: Path, study: str) -> tuple[str, str | None]:
    """(next step, detail), deduced from the database and the study files."""
    code, arg = _next(con, root, study)
    if code in _EXPENSIVE or (code, arg) == ("screen", "fulltext"):
        if n := oversize(con, study, protocol.require(con, study)):
            return "checkpoint", str(n)
    if code == "review":
        p = protocol.require(con, study)
        if n := unsized(con, study, p):
            return "size", str(n)
    return code, arg


ASK_SIZE = 30  # from how many studies on the person decides the size of the writing


def _select_key(study: str) -> str:
    return f"select:{study}"


def ask_selection(con, study: str) -> None:
    """`study select` request: the next /auto opens the priority selection."""
    con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?, '1')", (_select_key(study),))
    con.commit()


def _size_key(study: str, p) -> str:
    return f"size:{study}:{p.criteria_hash()}:{p.year_from}:{p.year_to}"


def unsized(con, study: str, p) -> int | None:
    """Number of studies, if it remains to decide how many the writing discusses."""
    n = len(screen.included(con, study, p)[0])
    if n <= ASK_SIZE or con.execute("SELECT 1 FROM meta WHERE key=?", (_size_key(study, p),)).fetchone():
        return None
    return n


def _mapping_step(con, root: Path, study: str, version_number: int, p) -> tuple[str, str | None] | None:
    """The next step of the mapping; None when its report is up to date."""
    try:
        scheme = mapping.scheme(con, study)
    except SystemExit:
        return ("facets_approve", None) if mapping.draft_path(root, study).exists() else ("facets", None)
    if _facets_changed(root, study, scheme):
        return "facets_approve", "changed"
    version = mapping.answer_version(con, study, p)
    covered = [r["id"] for r in mapping.mapped(con, study, p)]
    if answers.report_current(con, study, "mapping", covered, f"{version_number}:{version}"):
        return None
    if any(i not in answers.load(con, study, "classification", version) for i in covered) or not covered:
        return "classify", None
    r = answers.result(con, study, "classification", version, p)
    if p.human_check and (not r or (not r["passed"] and not waived(con, study, "classification", version))):
        return "sample", "classification"
    return "map", None


def _next(con, root: Path, study: str) -> tuple[str, str | None]:
    cur = protocol.latest(con, study)
    draft = root / "outputs" / study / "protocol.json"
    if not cur:
        return ("approve", None) if draft.exists() else ("new", None)
    p = cur[1]
    if _draft_changed(root, study, p):
        return "approve", "changed"
    if len(search.runs(con, study, p)) < len(p.queries):
        return "search", None
    if p.known_papers:
        registered = {r[0] for r in con.execute("SELECT note FROM snow_runs WHERE study=? AND direction='start' AND complete=1", (study,))}
        if set(p.known_papers) - registered:
            return "start_set", None
    crit = p.criteria_hash()
    abstract_only = mapping.abstract_only(con, study, p)  # a mapping by abstract needs no PDF: only a review downloads
    for phase in screen.PHASES:
        if phase == "fulltext":
            if con.execute("SELECT 1 FROM meta WHERE key=?", (_select_key(study),)).fetchone():
                return "select", None
            if p.selection_limit and select.unscored(con, study, p):
                return "prioritize", None
            if abstract_only:
                continue
            # with a review, the mapping by abstract comes first (with snowballing, after it: the set still grows)
            if "snowballing" not in p.methods and mapping.by_abstract(con, study, p):
                if step := _mapping_step(con, root, study, cur[0], p):
                    return step
            title = screen.decisions(con, study, "title", crit)
            ids = {r["id"] for r in screen.eligible(con, study, "title", p)}
            wanted = {c for c, v in title.items() if c in ids and v.get("final", {}).get("decision") == "include"}
            if wanted - select.deferred(con, study, p) - {r[0] for r in con.execute("SELECT candidate_id FROM pdfs")}:
                return "fetch", None
        rows = screen.eligible(con, study, phase, p)
        d = screen.decisions(con, study, phase, crit)
        if any("final" not in d.get(r["id"], {}) for r in rows):
            return "screen", phase
        if rows and p.human_check and screening_pending(con, study, phase, p):
            return "sample", phase
    if "snowballing" in p.methods:
        if con.execute("SELECT 1 FROM meta WHERE key=?", (f"snow_open:{study}",)).fetchone() or snowball.frontier(con, study, p):
            return "snowball", None
    ids = [r["id"] for r in screen.included(con, study, p)[0]]
    if "mapping" in p.methods and (step := _mapping_step(con, root, study, cur[0], p)):
        return step
    if "review" in p.methods:
        versions = slr.versions(p)
        if not answers.report_current(con, study, "slr", ids, str(cur[0])):
            for kind, step in (("quality", "quality"), ("extraction", "extract")):
                if any(i not in answers.load(con, study, kind, versions[kind]) for i in ids) or not ids:
                    return step, None
                r = answers.result(con, study, kind, versions[kind], p)
                if p.human_check and (not r or (not r["passed"] and not waived(con, study, kind, versions[kind]))):
                    return "sample", kind
            return "review", None
    return "done", None


def _facets_changed(root: Path, study: str, approved) -> bool:
    path = root / "outputs" / study / "facets.json"
    if not path.exists():
        return False
    try:
        return mapping.Scheme.model_validate_json(path.read_text()) != approved
    except ValidationError:
        return True


def summary(con, root: Path) -> list[str]:
    """State of each study with a protocol, for /status and the chat Advisor (which does not see the database)."""
    out = []
    for (study,) in con.execute("SELECT DISTINCT study FROM protocols ORDER BY study").fetchall():
        p = protocol.require(con, study)
        d = {ph: screen.decisions(con, study, ph, p.criteria_hash()) for ph in screen.PHASES}
        rows = search.records(con, study, p)
        ids = {r["id"] for r in rows if screen.in_years(p, r["year"])}
        title, full = ([v["final"]["decision"] for c, v in d[ph].items() if c in ids and "final" in v] for ph in screen.PHASES)
        code, arg = state(con, root, study)
        out += [f"  study '{study}' ({', '.join(p.methods)}; conducted by /auto): {len(rows)} unique records",
                *([f"    year range of the protocol: {p.year_from or '…'} to {p.year_to or '…'}; {len(ids)} records inside it "
                   "(the counts below are only theirs)"] if p.year_from or p.year_to else []),
                f"    title and abstract: {title.count('include')} included, {title.count('exclude')} excluded",
                f"    full text: {full.count('include')} included, {full.count('exclude')} excluded",
                *([f"    priority selection (up to {p.selection_limit}): {len(screen.included(con, study, p)[0])} go on"]
                  if p.selection_limit else [f"    go on to the analysis: {len(screen.included(con, study, p)[0])}"]),
                f"    next step: {command_for(code, arg)}"]
    return out


def command_for(code: str, arg: str | None) -> str:
    """The same step as a `study` subcommand (for those who want to run it step by step)."""
    if code == "sample":
        return f"study sample {arg}, fill in the CSV and run study check {arg}"
    if code == "screen":
        return ("study abstracts (if not run yet), then " if arg == "title" else "") + f"study screen {arg}"
    return {"new": 'study new --methods ... "question"', "approve": "study approve (review protocol.json first)",
            "start_set": "study snowball (records the start set)", "checkpoint": "/auto (decide what to do with the volume)",
            "size": "/auto (decide the size of the writing)", "select": "/auto (choose the most important articles)",
            "prioritize": "/auto (score the new articles)", "facets_approve": "study facets approve",
            "done": "finished (study flow shows the numbers)"}.get(code, f"study {code}")


# ---------------------------------------------------------------- conversation

class Guide:
    def __init__(self, con, root: Path, cfg: dict, ask=input, say=print, talk: str = "", edit_in_terminal: bool = True):
        self.changes: list[str] = []  # change requests since the last approval (they become the reason in the history)
        self.asides: list[tuple[str, str]] = []  # questions the person asked in the middle of the guide
        self.recent: deque[str] = deque(maxlen=40)  # last lines shown: input for the diagnosis of an error
        self.con, self.root, self.cfg, self.ask_, self.talk = con, root, cfg, ask, talk

        def tell(text) -> None:
            self.recent.append(str(text))
            say(text)

        self.say = tell
        self.sleep = time.sleep
        self.auto_confirm = False
        self.attended = False  # set by the protocol: the person wanted to check
        self.study = "main"
        self.edit_in_terminal = edit_in_terminal
        m = cfg.get("models", {})
        self.models = {"A": m.get("candidate"), "B": m.get("reviewer"), "C": m.get("advisor")}

    def ask(self, prompt: str) -> str:
        try:
            return self.ask_(prompt).strip()
        except EOFError:
            raise Pause from None

    def understand(self, text: str, waiting_for: str) -> str | None:
        """Free text typed at a question: the text, if it answers it; None if it was something else, already replied to."""
        if text.startswith("/"):
            self.say(f"'{text.split()[0]}' is a command: type p to leave this step, run it in the chat and come back with /auto.")
            return None
        from ..chat import COMMANDS, _system
        try:
            context = _system(self.con, self.cfg, self.root)
        except Exception as e:  # noqa: BLE001  (the reading still works without the state of the project)
            obs.error("study.guide.understand", e)
            context = "You are the Advisor of litsynth, a tool for literature reviews."
        got = intent.interpret(self.models["C"], context, waiting_for, text, self.asides)
        if got is None or got.kind == "unclear":
            if got and got.reply:
                self.say(f"Advisor: {got.reply}")
            sure = self.ask(f"Should I use what you wrote as {waiting_for}? [y] yes  [n] no\n> ").lower()
            return text if sure in ("y", "yes", "s", "sim") else None
        obs.event("study_intent", meaning=got.kind, command=got.command)
        if got.kind == "pause":
            raise Pause
        if got.kind == "input":
            return text
        if got.reply:
            self.say(f"Advisor: {got.reply}")
        self.asides.append((text, got.reply))
        if got.kind == "both":
            return text
        name = got.command.strip().lstrip("/").split(" ")[0]
        if got.kind == "command" and name in COMMANDS:
            self.say(f"To run it: type p to pause, then {'/' + got.command.strip().lstrip('/')} (and /auto to come back).")
        return None

    def choose(self, prompt: str, options: dict[str, str]) -> str:
        menu = "  ".join(f"[{k}] {v}" for k, v in options.items())
        while True:
            got = self.ask(f"{prompt}\n  {menu}\n> ").lower()
            if got in ("s", "sim") and "y" in options and "s" not in options:  # Portuguese yes still accepted
                got = "y"
            if got in options:
                if got == "p":
                    raise Pause
                return got
            if len(got) >= 6:
                self.understand(got, f"one of these letters: {menu} (question: {prompt})")
            self.say(f"Answer with one of the letters: {', '.join(options)}")

    def go(self, what: str) -> None:
        """Confirmation before a long step or one that spends quota."""
        if not self.attended:
            self.say(f"\n{what}")
            return
        if self.auto_confirm:
            self.auto_confirm = False
            return
        if self.ask(f"\n{what}\n  Enter to continue, p to pause > ").lower().startswith("p"):
            raise Pause

    def edit(self, path: Path) -> None:
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
        if editor and self.edit_in_terminal and sys.stdin.isatty():
            try:
                subprocess.run([*shlex.split(editor), str(path)], check=False)
                return
            except OSError as e:
                obs.error("study.guide.editor", e, editor=editor)
                self.say(f"Could not open the editor ({e}).")
        self.ask(f"Edit and save the file:\n  {path}\nThen press Enter > ")

    # ---- which study ----
    def pick(self, name: str | None) -> str:
        if name:
            return name
        known = [r[0] for r in self.con.execute("SELECT DISTINCT study FROM protocols")]
        known += [f.parent.name for f in sorted(self.root.glob("outputs/*/protocol.json")) if f.parent.name not in known]
        if not known:
            if self.con.execute("SELECT 1 FROM tasks LIMIT 1").fetchone():
                self.say("This project only has the old flow (/plan, /run), which keeps working as it is.")
                self.choose("Create a study with a method (mapping, review, snowballing)?", {"y": "yes", "p": "not now"})
            return "main"
        if len(known) == 1:
            return known[0]
        listing = "\n".join(f"  {i}. {s} (next: {state(self.con, self.root, s)[0]})" for i, s in enumerate(known, 1))
        while True:
            got = self.ask(f"Which study?\n{listing}\n  number (or p to pause) > ").lower()
            if got == "p":
                raise Pause
            if got.isdigit() and 1 <= int(got) <= len(known):
                return known[int(got) - 1]

    # ---- protocolo ----
    def new(self, study: str) -> None:
        while True:
            question = self.ask("What do you want to research? Write or paste a text with the topic and, if you want, the period, what is "
                                "left out and articles that cannot be missing." + (" (Enter = use the conversation)" if self.talk else "")
                                + "\n> ")
            if question.lower() == "p" or not question and not self.talk:
                raise Pause
            if not question or (question := self.understand(question, "the research topic")) is not None:
                break
        request = "\n".join(x for x in (f"USER: {question}" if question else "", self.talk) if x)
        (protocol.folder(self.root, study) / "request.txt").write_text(request)
        self.say("The Advisor is building the plan...")
        protocol.propose(self.root, study, None, request, self.models["C"])

    def show_protocol(self, p) -> None:
        def block(title, items, prefix):
            if items:
                self.say(f"{title}:")
                for i, t in enumerate(items, 1):
                    self.say(textwrap.fill(f"{prefix}{i}. {t}", 110, initial_indent="  ", subsequent_indent="      "))

        self.say(f"\nProtocol — {', '.join(p.methods)}\n{textwrap.fill(p.question, 110)}")
        block("Questions", p.research_questions, "RQ")
        block("Inclusion", p.inclusion, "I")
        block("Exclusion", p.exclusion, "E")
        block("Quality", p.quality, "QA")
        block("Extraction", p.extraction, "F")
        block("Known articles", p.known_papers, "K")
        if p.pilot:
            self.say(f"PILOT MODE: only the first {p.pilot} results of each query; it serves as a rehearsal, it does not count as a review.")
        if p.year_from or p.year_to:
            self.say(f"Years: {p.year_from or '…'} a {p.year_to or '…'}")
        if p.human_check:
            self.say(f"Sample you check: {p.sample_fraction:.0%}, at least {p.sample_min} per round; maximum error {p.max_error:.0%}")

    def count(self, p) -> tuple[int, list[tuple]]:
        """(total results, [(query, total or error text)])."""
        total, rows = 0, []
        for q in (q for q in p.queries if manual.by_hand(q.source, p.publisher_auto)):
            rows.append((q, "by hand on the website"))
        for q in (q for q in p.queries if not manual.by_hand(q.source, p.publisher_auto) and (q.source not in protocol.DATABASES
                                                                              or q.source in protocol.available())):
            try:
                if q.source in ranked.SOURCES:
                    n = search.count(q, ranked.top_of(q.source, p))
                    rows.append((q, f"up to {n} most relevant works examined, then filtered"))
                else:
                    n = search.count(q, **({'auto': p.publisher_auto} if q.source in ('ieee', 'acm') else {}))
                    rows.append((q, f"{n}{' ABOVE THE LIMIT' if n > p.max_per_query else ''}"))
                total += n
            except Exception as e:  # noqa: BLE001  (the count is only informative)
                obs.error("study.guide.count", e, source=q.source, query=q.query)
                rows.append((q, f"error ({type(e).__name__})"))
        return total, rows

    def said(self, p) -> str:
        """What the user wrote for this study (saved at the start, to say what was asked and what is a suggestion)."""
        try:
            path = self.root / "outputs" / self.study / "request.txt"
            return protocol.user_text(path.read_text())
        except OSError:
            return ""

    @staticmethod
    def kept_out(p) -> list[str]:
        """Words the queries leave out, from all databases, without repeating (case aside)."""
        seen: dict[str, str] = {}
        for q in p.queries:
            for term in querystring.excluded(q.query):
                seen.setdefault(term.lower(), term)
        return list(seen.values())

    def show_summary(self, p, records: int, rows: list) -> None:
        """What the person needs to decide; the rest is in "see details"."""
        said = self.said(p)
        self.say("\nCheck the research plan")
        if p.summary and p.summary_of == p.summary_key():
            self.say(p.summary.strip())
        else:  # protocol edited by hand or old: shows the fields themselves
            self.say(textwrap.fill(p.question, 110))
            for title, items in (("Included", p.inclusion), ("Left out", p.exclusion)):
                self.say(f"{title}:")
                for item in items:
                    self.say(textwrap.fill(item, 110, initial_indent="  - ", subsequent_indent="    "))
        def asked(key: str) -> str:
            mentioned = re.search(_ASKED[key], said, re.I) or (key == "databases" and p.user_queries)  # gave the string: wants databases
            return "you asked" if mentioned else "my suggestion"

        get = ([f"database search ({asked('databases')})"] if p.queries else []) + (
            [f"snowballing: references and citations ({asked('snowballing')})"] if "snowballing" in p.methods else [])
        analyse = [f"{label} ({asked(key)})" for key, label in (("mapping", "mapping of the area"), ("review", "systematic review"))
                   if key in p.methods]
        self.say(f"\nHow to obtain the articles: {'; '.join(get) or 'nothing defined'}")
        self.say(f"How to analyze: {'; '.join(analyse)}")
        if p.known_papers:
            self.say(f"Seeds you gave ({len(p.known_papers)}):")
            for k in p.known_papers:
                self.say(textwrap.fill(k, 110, initial_indent="  - ", subsequent_indent="    "))
        else:
            self.say("Seeds: none identified")
        if p.user_queries:
            self.say("Your search string:")
            for q in p.user_queries:
                self.say(textwrap.fill(q, 110, initial_indent="  ", subsequent_indent="    ", break_on_hyphens=False))
            self.say("How it will be sent:")
            for q in p.queries:
                how = " (ADAPTED by me: check it)" if q.origin == "adapted" else "" if q.origin == "string" else " (my proposal)"
                self.say(textwrap.fill(q.query, 110, initial_indent=f"  {q.source}{how}: ", subsequent_indent="    ",
                                       break_on_hyphens=False))
        else:
            if querystring.looks_like_query(said):
                self.say("WARNING: there seems to be a search string in your text that I did not recognize; paste only the string here.")
            if p.queries:
                self.say("Search string: you did not give one; the queries are my proposal (see [d])")
        if kept := self.kept_out(p):
            self.say(f"Words kept out of the search ({len(kept)}): " + ", ".join(kept[:15]) + (f" and {len(kept) - 15} more" if len(kept) > 15 else "")
                     + ".\n  Articles with them in the title or abstract are never retrieved, and the screening cannot recover them: "
                       "check that your wanted articles do not use these words.")
        sources = ", ".join(dict.fromkeys(q.source for q, _ in rows)) or "only through the citations of the known articles"
        over = any("ABOVE" in n for _, n in rows)
        errors = any(n.startswith("error") for _, n in rows)
        years = ", before applying the year filter" if p.year_from or p.year_to else ""
        self.say(f"Where it searches: {sources}" + (f" — about {records} results, with duplicates{years}" if records else "")
                 + (" (some query is too large: I adjust it at search time)" if over else "")
                 + (" (some database did not answer the count)" if errors else ""))
        if manual.ieee.has_key() and any(q.source == "ieee" for q in p.queries) and "ieee" not in protocol.asked_for(said):
            self.say("IEEE Xplore is in the plan because there is an IEEE API key; to leave it out, write \"without IEEE\".")
        if p.human_check:
            estimate = workload.estimate(p, records)
            if hours := next((line for line in estimate if "your time" in line), ""):
                items = next(line for line in estimate if "title and abstract" in line).split(": ")[-1]
                total = hours.split(" (")[0].replace("  your time: about ", "")
                self.say(f"You will check samples (the first one, of {items} articles); in all, about {total}, "
                         "as a rough estimate.")
        else:
            self.say("I do the rest by myself, without asking you to check. It may take hours and uses your subscriptions; the report "
                     "will say there was no human verification.")
        if p.pilot:
            self.say(f"PILOT MODE: only the first {p.pilot} results of each query; it serves as a rehearsal, it does not count as a review.")

    def show_details(self, p, records: int, rows: list) -> None:
        self.show_protocol(p)
        if rows:
            self.say("Queries (results in each database):")
            for q, n in rows:
                self.say(f"  [{n}] {q.source}: {q.query}")
        self.say("\n" + "\n".join(workload.estimate(p, records)))
        self.say(f"File: {self.root / 'outputs'}")

    def request(self, prompt: str, options: dict[str, str]) -> tuple[str, str]:
        """One of the options, or a change request written in plain language: ("mudar", text)."""
        menu = "  ".join(f"[{k}] {v}" for k, v in options.items())
        while True:
            got = self.ask(f"{prompt}\n  {menu}\n  (or write what you want to change)\n> ")
            if got.lower() in ("s", "sim") and "y" in options and "s" not in options:  # Portuguese yes still accepted
                got = "y"
            if got.lower() in (*options, "e"):  # "e" (edit the file) is still accepted, without taking room in the menu
                if got.lower() == "p":
                    raise Pause
                return got.lower(), ""
            if len(got) >= 6:
                if (change := self.understand(got, f"a letter of the menu or a change request (question: {prompt})")) is not None:
                    return "mudar", change
                continue
            self.say(f"Answer with one of the letters ({', '.join(options)}) or write the change you want.")

    def revise(self, study: str, p, change: str) -> None:
        """The Advisor rewrites the draft from a request in plain language."""
        self.say("The Advisor is adjusting the plan...")
        kept = {"pilot": p.pilot, "sample_min": p.sample_min, "human_check": p.human_check, "checkpoint": p.checkpoint,
                "deep_limit": p.deep_limit, "crossref_top": p.crossref_top, "mapping_scope": p.mapping_scope, "mapping_reading": p.mapping_reading,
                **{name: getattr(p, name) for name in protocol.SELECTION}}
        note = protocol.folder(self.root, study) / "request.txt"
        with note.open("a") as f:  # the change request is also the user's text
            f.write(f"\nUSER: {change}")
        keep = ("" if not self.con.execute("SELECT 1 FROM decisions WHERE study=? LIMIT 1", (study,)).fetchone() else
                "\nThe screening is already done. Keep question, research_questions, inclusion, exclusion and picoc EXACTLY as they are "
                "(same words) unless the requested change is about them: rewording them discards every screening decision. Do not add "
                "research questions or criteria for the sake of mapping or the report.")
        path = protocol.propose(self.root, study, None, f"Current protocol:\n{p.model_dump_json()}\n\nUSER: Requested change: "
                                f"{change}{keep}", self.models["C"], previous=p,
                                context="\n".join(lookup.themes(self.root, study)))
        new = protocol.stored(path.read_text()).model_copy(update=kept)
        path.write_text(new.model_dump_json(indent=2))
        self.changes.append(change)

    def ask_change(self, study: str, why: str) -> None:
        while True:
            change = self.ask(f"{why}\n> ")
            if not change or change.lower() == "p":
                raise Pause
            if (change := self.understand(change, f"a change request ({why})")) is not None:
                break
        self.revise(study, protocol.require(self.con, study), change)

    def approve(self, study: str) -> None:
        self.study = study
        path = protocol.folder(self.root, study) / "protocol.json"
        counted: tuple | None = None
        while True:
            try:
                p = protocol.stored(path.read_text())
            except ValidationError as e:
                self.say(f"protocol.json is invalid: {str(e)[:400]}")
                self.choose("What to do?", {"e": "edit", "p": "pause"})
                self.edit(path)
                continue
            key = (p.summary_key(), p.max_per_query)
            if not counted or counted[0] != key:
                counted = (key, *self.count(p))
            records, rows = counted[1], counted[2]
            self.show_summary(p, records, rows)
            old = protocol.latest(self.con, study)
            lost = edit.lost_decisions(self.con, study, old[1], p) if old and old[1] != p else 0
            if old and old[1] != p:
                self.say(f"\nThe plan changed with respect to the approved version (v{old[0]}): {', '.join(edit.changed_fields(old[1], p))}.")
                if added := edit.exclusion_not_in_search(old[1], p):
                    self.say("Note: the search queries did not change, so the databases will still return articles about "
                             + "; ".join(f"\"{t}\"" for t in added) + ". The screening removes them (they cost a little reading). "
                             "To keep them out of the search too, ask for the unwanted words to be excluded in the queries.")
                if lost:
                    self.say(f"WARNING: {', '.join(edit.criteria_changes(old[1], p))} changed. Approving like this throws away the {lost} screening "
                             "decisions already made and REDOES the screening (and what depends on it). To avoid that, undo with r.")
            options = {"a": "start" if not p.human_check else "approve", "d": "see details",
                       "t": "leave pilot mode" if p.pilot else "only rehearse (few articles)",
                       "c": "I do not want to check articles" if p.human_check else "I want to check samples (more rigor)", "p": "pause"}
            if old and old[1] != p:
                options["r"] = f"undo the changes (go back to the approved version v{old[0]})"
            if p.problems():
                self.say("To be solved before approving:\n  - " + "\n  - ".join(p.problems()))
                del options["a"]
            if protocol.missing_key(p):
                self.say(f"Warning: {protocol.NO_SCOPUS}.")
                options.pop("a", None)
                options = {"s": "skip Scopus (remove its queries)", **options}
            got, change = self.request("What do I do with this plan?", options)
            if got == "mudar":
                self.revise(study, p, change)
            elif got == "r":
                self.say(f"Back to the approved version v{protocol.revert(self.con, self.root, study)} (the draft was kept in protocol.json.bak).")
                self.changes.clear()
            elif got == "c":
                path.write_text(p.model_copy(update={"human_check": not p.human_check}).model_dump_json(indent=2))
            elif got == "d":
                self.show_details(p, records, rows)
            elif got == "t":
                default = protocol.Protocol(methods=p.methods, question="x").sample_min
                new = {"pilot": 0, "sample_min": default} if p.pilot else {"pilot": PILOT_SIZE, "sample_min": min(p.sample_min, PILOT_SAMPLE)}
                path.write_text(p.model_copy(update=new).model_dump_json(indent=2))
            elif got == "s":
                kept = [q for q in p.queries if q.source != "scopus"]
                path.write_text(p.model_copy(update={"queries": kept}).model_dump_json(indent=2))
            elif got == "e":
                self.edit(path)
            else:
                if lost and self.ask(f"This redoes the screening ({lost} decisions discarded). Type 'redo' to confirm, or Enter to "
                                     "go back > ").strip().lower() not in ("redo", "refazer"):
                    continue
                reason = ""
                if old and old[1] != p:  # what the person asked already explains the change
                    reason = "; ".join(self.changes) or self.ask("Why did the plan change? (kept in the history)\n> ")
                    if not reason:
                        continue
                version, _ = protocol.approve(self.con, self.root, study, reason)
                self.changes.clear()
                self.say(f"Plan approved (version {version}).")
                return

    def auto_facets(self, study: str) -> bool:
        """Approves by itself a valid classification proposed by the Advisor; False if it is necessary to ask."""
        for attempt in range(2):
            try:
                s = mapping.Scheme.model_validate_json(mapping.draft_path(self.root, study).read_text())
                problems = s.problems()
            except ValidationError as e:
                s, problems = None, [str(e)[:300]]
            if not problems:
                had = self.con.execute("SELECT 1 FROM schemes WHERE study=?", (study,)).fetchone()
                n, _ = mapping.approve(self.con, self.root, study, "automatic approval" if had else "")
                self.say(f"Classification adopted (version {n}): " + "; ".join(f.name for f in s.facets))
                return True
            self.say(f"The proposed classification has problems: {'; '.join(problems)}")
            if not attempt:
                mapping.propose(self.con, self.root, study, protocol.require(self.con, study), self.models, self.say,
                                "fix these problems: " + "; ".join(problems))
        return False

    def facets_approve(self, study: str) -> None:
        path = mapping.draft_path(self.root, study)
        while True:
            try:
                s = mapping.Scheme.model_validate_json(path.read_text())
                problems = s.problems()
            except ValidationError as e:
                s, problems = None, [str(e)[:400]]
            if s:
                self.say("\nHow I will classify the articles:")
                for f in s.facets:
                    self.say(textwrap.fill(f"{f.name}: {', '.join(f.categories)}", 110, initial_indent="  - ", subsequent_indent="      "))
            options = {"a": "approve", "r": "propose again", "p": "pause"}
            if problems:
                self.say("To be solved:\n  - " + "\n  - ".join(problems))
                del options["a"]
            got, change = self.request("What do I do with this classification?", options)
            if got == "e":
                self.edit(path)
            elif got in ("r", "mudar"):
                if got == "mudar":
                    self.changes.append(change)
                mapping.propose(self.con, self.root, study, protocol.require(self.con, study), self.models, self.say, change)
            else:
                had = self.con.execute("SELECT 1 FROM schemes WHERE study=?", (study,)).fetchone()
                reason = ("; ".join(self.changes) or self.ask("Why did the classification change?\n> ")) if had else ""
                if had and not reason:
                    continue
                self.say(f"Classification approved (version {mapping.approve(self.con, self.root, study, reason)[0]}).")
                self.changes.clear()
                return

    # ---- samples ----
    def answer(self, n: int, total: int, question: str) -> bool:
        got = self.choose(f"{question}  ({n}/{total})", {"y": "yes", "n": "no", "p": "pause"})
        return got == "y"

    def sample_screen(self, study: str, p, phase: str) -> None:
        crit = p.criteria_hash()
        batch = screen.next_batch(self.con, study, phase, p)
        screen.draw_sample(self.con, self.root, study, phase, p)
        rows = screen.batches(self.con, study, phase, p)[batch]
        todo = [r[0] for r in self.con.execute("SELECT candidate_id FROM samples WHERE study=? AND phase=? AND crit=? AND batch=? "
                                               "AND human IS NULL", (study, phase, crit, batch)) if r[0] in rows]
        if todo:
            self.say(f"\nI need you: check {len(todo)} articles ({'title and abstract' if phase == 'title' else 'full text'}). "
                     "Decide without seeing the models' answer.")
            self.show_protocol_criteria(p)
        order = sorted(todo, key=lambda c: (c * 7919 + p.seed) % 10007)  # shuffled and stable order
        for n, cid in enumerate(order, 1):
            r = rows[cid]
            self.say(f"\n#{cid} {r['title']} ({r['year']}; {r['venue'] or 'no venue'})")
            self.say(textwrap.fill(r["abstract"] or "(no abstract)", 110, initial_indent="  ", subsequent_indent="  "))
            if r.get("pdf_path"):
                self.say(f"  PDF: {r['pdf_path']}")
            include = self.answer(n, len(order), "Should this article be included?")
            self.con.execute("UPDATE samples SET human=? WHERE study=? AND phase=? AND crit=? AND candidate_id=?",
                             ("include" if include else "exclude", study, phase, crit, cid))
            self.con.commit()
        screen.sample_file(self.root, study, phase, batch).unlink(missing_ok=True)  # answered here: the CSV would be outdated
        r = screen.sample_result(self.con, study, phase, p, batch)
        if not r:
            return
        self.say(f"\nSample: {r['errors']} disagreements in {r['n']} ({r['error']:.1%}; limit {p.max_error:.0%}).")
        if r["passed"]:
            return
        self.say(f"FAILED. Excluded by mistake: {r['false_exclusions']}; included by mistake: {r['false_inclusions']}")
        got = self.choose("What to do?", {"e": "adjust the criteria (redoes the screening)", "c": "continue anyway (stays in the report)",
                                           "p": "pause"})
        if got == "e":
            self.ask_change(study, "What to change in the criteria? (e.g. what should have been in or out; Enter pauses)")
        else:
            self.waive(study, phase, crit, batch)

    def show_protocol_criteria(self, p) -> None:
        for prefix, items in (("I", p.inclusion), ("E", p.exclusion)):
            for i, t in enumerate(items, 1):
                self.say(textwrap.fill(f"{prefix}{i}. {t}", 110, initial_indent="  ", subsequent_indent="      "))

    def sample_answers(self, study: str, p, kind: str) -> None:
        version = mapping.answer_version(self.con, study, p) if kind == "classification" else slr.versions(p)[kind]
        labels = ({f"Q{i}": t for i, t in enumerate(p.quality, 1)} if kind == "quality"
                  else {f"F{i}": t for i, t in enumerate(p.extraction, 1)} if kind == "extraction" else {})
        path = answers.draw(self.con, self.root, study, kind, version, p, labels)
        data = answers.load(self.con, study, kind, version)
        todo = [(r[0], r[1]) for r in self.con.execute(
            "SELECT candidate_id,item FROM checks WHERE study=? AND kind=? AND version=? AND human IS NULL ORDER BY candidate_id,item",
            (study, kind, version)) if r[1] in data.get(r[0], {})]
        name = {"classification": "classifications", "quality": "quality scores", "extraction": "extracted values"}[kind]
        if todo:
            self.say(f"\nI need you: check {len(todo)} {name} against the text of the articles.")
        for n, (cid, item) in enumerate(todo, 1):
            a = data[cid][item]
            title = self.con.execute("SELECT title FROM candidates WHERE id=?", (cid,)).fetchone()[0]
            self.say(f"\n#{cid} {title}")
            self.say(textwrap.fill(f"{labels.get(item.split(':')[0], item.split(':')[0])}", 110, initial_indent="  Item: "))
            self.say(textwrap.fill(str(a["value"]), 110, initial_indent="  Answer: ", subsequent_indent="    "))
            if a["quote"]:
                self.say(textwrap.fill(f"“{a['quote']}”" + ("" if a["verified"] else " (NOT found in the text)"), 110,
                                       initial_indent="  Quote: ", subsequent_indent="    "))
            if pdf := answers.pdf_path(self.con, cid):
                self.say(f"  PDF: {pdf}")
            ok = self.answer(n, len(todo), "Is the answer correct?")
            self.con.execute("UPDATE checks SET human=? WHERE study=? AND kind=? AND version=? AND candidate_id=? AND item=?",
                             (int(ok), study, kind, version, cid, item))
            self.con.commit()
        path.unlink(missing_ok=True)
        r = answers.result(self.con, study, kind, version, p)
        if not r:
            return
        self.say(f"\nSample: {r['errors']} errors in {r['n']} ({r['error']:.1%}; limit {p.max_error:.0%}).")
        if r["passed"]:
            return
        fix = "adjust the facets" if kind == "classification" else "adjust the protocol"
        got = self.choose("FAILED. What to do?", {"e": f"{fix} (redoes the step)", "c": "continue anyway (stays in the report)",
                                                       "p": "pause"})
        if got == "c":
            self.waive(study, kind, version)
        elif kind == "classification":
            if change := self.ask("What to change in the classification? (Enter pauses)\n> "):
                self.changes.append(change)
                mapping.propose(self.con, self.root, study, p, self.models, self.say, change)
            else:
                raise Pause
        else:
            self.ask_change(study, "What to change in the quality questions or in the extracted fields? (Enter pauses)")

    def waive(self, study: str, *parts) -> None:
        self.con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?, '1')", (_waive_key(study, *parts),))
        self.con.commit()
        obs.event("study_sample_waived", study=study, parts=list(map(str, parts)))

    # ---- volume ----
    def checkpoint(self, study: str, p, n: int) -> None:
        """Many articles before the expensive steps: the person decides whether to go on, cut or change the criteria."""
        rows, phase = screen.included(self.con, study, p)
        read = "by title and abstract" if phase == "title" else "after full reading"
        self.say(f"\n{n} articles were included {read}. That is a lot: the next steps cost time and quota.")
        years = Counter(r["year"] for r in rows if r["year"])
        if len(years) > 1:
            self.say("If you keep only the most recent ones:")
            total = 0
            for year in sorted(years, reverse=True)[:6]:
                total += years[year]
                self.say(f"  from {year} on: {total}")
        self.say("\n".join(workload.remaining(self.con, study, p, rows, phase, self.models["B"] == "none")))
        self.quota(study, p)
        options = {"y": f"continue with the {n}", "m": "keep the most important ones (title, abstract and metadata)",
                   "a": "cut by year (reuses what was already done)", "p": "pause"}
        if "review" in p.methods:
            self.say("I ask how many studies the writing will discuss in detail before writing, with the Advisor's recommendation.")
        self.say("You can also write a new criterion to narrow down; that redoes the screening.")
        got, change = self.request("What do I do?", options)
        if got == "y":
            accept_volume(self.con, study, p, n)
        elif got == "m":
            self.select(study, p)
        elif got == "a":
            self.restrict_years(study, p, rows)
        elif got == "mudar":
            self.revise(study, p, change)  # the changed plan goes back to approval
            self.changes[-1] = f"{POST_HOC} (after seeing {n} included studies): {change}"
        elif got == "e":
            self.edit(protocol.folder(self.root, study) / "protocol.json")

    def quota(self, study: str, p, limits: list[int] | None = None) -> None:
        """Quota estimate when deciding the volume; it is only information and does not interrupt the study."""
        try:
            self.say("\n".join(estimate.report(self.con, self.root, study, p, self.models, limits)))
        except Exception as e:  # noqa: BLE001
            obs.error("study.estimate", e, study=study)
            self.say(f"Could not estimate the quota ({type(e).__name__}); diagnostics: /debug.")

    def restrict_years(self, study: str, p, rows: list) -> None:
        got = self.ask("From which year on? (Enter goes back)\n> ")
        if not got:
            return
        year = int(got) if got.isdigit() else 0
        kept = sum(r["year"] is None or r["year"] >= year for r in rows)  # without a year stays eligible (screening rule)
        if year < 1900 or (p.year_to and year > p.year_to) or not kept or (p.year_from and year <= p.year_from):
            self.say("That year cuts nothing or leaves no article.")
            return
        new = p.model_copy(update={"year_from": year})
        self.change_protocol(study, new, f"{POST_HOC} (after seeing {len(rows)} included studies): restricted to publications "
                                         f"from {year} onwards")
        accept_volume(self.con, study, new, kept)
        self.say(f"{kept} articles remain.")

    # ---- priority selection ----
    def select(self, study: str, p, wanted: int = 0) -> None:
        """The Candidate scores, the code sorts, the Advisor recommends how many and the person decides."""
        con = self.con
        rows = select.pool(con, study, p)
        if not rows:
            self.say("There are no included articles to prioritize.")
            return self._selection_done(study)
        saved = con.execute("SELECT value FROM meta WHERE key=?", (f"priorities:{study}",)).fetchone()
        old = p.priorities or (saved[0].split("\n") if saved and saved[0] else [])
        self.say(f"\nI will rank {len(rows)} articles by fit to the research questions and by metadata.")
        self.say("What matters most to you? E.g.: language models; results measured on hardware")
        if old:
            self.say("Current priorities: " + "; ".join(old))
        got = self.ask(f"Separate with ';'. Enter = {'keep' if old else 'only the research questions'}; - = none\n> ")
        priorities = [] if got == "-" else [x.strip() for x in got.split(";") if x.strip()] or old
        con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (f"priorities:{study}", "\n".join(priorities)))
        con.commit()
        q = p.model_copy(update={"priorities": priorities})
        if left := len(select.unscored(con, study, q, rows)):
            self.go(f"I will score {left} articles (about {-(-left // screen.BATCH)} calls to the Candidate, plus a sample on the Reviewer).")
        select.fetch_metrics(con, self.root / "cache", rows, self.say)
        if left := select.score(con, study, q, self.models, rows, self.say):
            raise SystemExit(f"litsynth: {left} articles were left without a score")
        ranked = select.ranking(con, study, q, rows)
        if a := select.agreement(con, study, q):
            self.say(f"Agreement with the second assessor ({a['papers']} articles): equal scores in {a['same']:.0%}, "
                     f"opposite in {a['far']:.0%}.")
        limit = wanted or q.selection_limit
        if not limit:
            self.say("The Advisor is assessing how many to keep...")
            tip = advice.recommend_cut(q, ranked, self.models["C"])
            limit = tip.studies if tip else min(100, len(ranked))
            if tip:
                self.say(textwrap.fill(tip.reason, 110, initial_indent=f"Advisor recommends {limit}: ", subsequent_indent="  "))
            else:
                self.say(f"The Advisor did not answer; the default is {limit}.")
        limit = min(limit, len(ranked))
        self.quota(study, q, [*estimate.SCOPES, limit])
        while True:
            q = q.model_copy(update={"selection_limit": limit})
            self.show_selection(study, q, ranked)
            got = self.ask("a = approve; a number = how many; +12 forces #12 in; -7 forces it out; weight 0.8 = weight "
                           "of the fit; 0 = do not select; p = pause\n> ").lower().strip()
            known = {r["id"] for r in ranked}
            if got == "p":
                raise Pause
            if got in ("a", "0"):
                break
            if got.isdigit():
                limit = min(int(got), len(ranked))
            elif m := re.fullmatch(r"(?:weight|peso)\s+(0(?:[.,]\d+)?|1(?:[.,]0+)?)", got):
                q = q.model_copy(update={"selection_weight": float(m.group(1).replace(",", "."))})
                ranked = select.ranking(con, study, q, rows)
            elif re.fullmatch(r"(?:[+-]#?\d+[\s,]*)+", got):
                inside, outside = list(q.force_in), list(q.force_out)
                for sign, number in re.findall(r"([+-])#?(\d+)", got):
                    cid = int(number)
                    if cid not in known:
                        self.say(f"#{cid} is not among the articles to prioritize.")
                        continue
                    add, drop = (inside, outside) if sign == "+" else (outside, inside)
                    if cid in drop:
                        drop.remove(cid)
                    if cid not in add:
                        add.append(cid)
                q = q.model_copy(update={"force_in": inside, "force_out": outside})
            else:
                self.say("I did not understand.")
        if got == "0":
            q = p.model_copy(update={"selection_limit": 0})
        if q != p:
            what = (f"priority selection of {q.selection_limit} of {len(rows)} records" if q.selection_limit
                    else "priority selection removed")
            self.change_protocol(study, q, f"{POST_HOC} (after seeing {len(rows)} included records): {what}")
        self._selection_done(study)
        if q.selection_limit:
            n = len(screen.included(con, study, q)[0])
            if q.checkpoint and n > q.checkpoint:
                accept_volume(con, study, q, n)
            self.say(f"{n} articles go on. Full list: {select.write_list(con, self.root, study, q)}")

    def _selection_done(self, study: str) -> None:
        self.con.execute("DELETE FROM meta WHERE key=?", (_select_key(study),))
        self.con.commit()

    def show_selection(self, study: str, p, ranked: list) -> None:
        chosen = select.cut(ranked, p)
        path = select.write_list(self.con, self.root, study, p, p.selection_limit)
        years = Counter(r["year"] or 0 for r in ranked if r["id"] in chosen)
        total = Counter(r["year"] or 0 for r in ranked)
        self.say(f"\n{len(chosen)} of {len(ranked)} selected (fit {p.selection_weight:.0%}). By year: "
                 + ", ".join(f"{y or 'no year'}: {years[y]} of {total[y]}" for y in sorted(total, reverse=True)[:6]))
        outside = [r for r in ranked if r["id"] not in chosen][:5]
        if outside:
            self.say("Just below the cut (check):")
            for r in outside:
                self.say(f"  #{r['id']} {r['score']:.2f} ({r['year']}) {r['title'][:90]}")
        self.say(f"List with scores and justifications: {path}")

    def size(self, study: str, p, n: int) -> None:
        """Before writing: the Advisor recommends how many studies to discuss and the person decides."""
        rows = screen.included(self.con, study, p)[0]
        self.say(f"\n{n} studies enter the review. All of them stay in the tables; it remains to decide how many the writing reads and discusses in detail "
                 "(the ones with the highest quality score; on a tie, the most recent).")
        self.say("The Advisor is assessing...")
        got = advice.recommend(self.con, study, p, rows, self.models["C"])
        suggested = got.studies if got else min(n, p.deep_limit or n)
        if got:
            self.say(textwrap.fill(got.reason, 110, initial_indent=f"Advisor recommends {suggested}: ", subsequent_indent="  "))
        else:
            self.say(f"The Advisor did not answer; the default is {suggested}.")
        while True:
            answer = self.ask(f"How many to discuss in detail? Enter = {suggested}; a number; 0 = all {n}; p = pause\n> ").lower()
            if answer == "p":
                raise Pause
            if not answer or answer.isdigit():
                break
            self.say("Answer with a number, Enter or p.")
        limit = int(answer) if answer else suggested
        limit = 0 if limit == 0 or limit >= n else limit
        if limit != p.deep_limit:
            self.change_protocol(study, p.model_copy(update={"deep_limit": limit}),
                                 f"Narrative synthesis set to {limit or 'all'} of {n} included studies"
                                 + (f" (Advisor suggested {got.studies})" if got else ""))
            p = protocol.require(self.con, study)
        self.con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (_size_key(study, p), str(limit)))
        self.con.commit()

    # ---- result of each finished study ----
    def milestone(self, study: str, code: str, arg: str | None) -> None:
        """When a study finishes (search, database screening, snowballing, mapping) and another is about to start: shows the result
        and the person decides where to go. The review is the last one and is shown at delivery."""
        if code in ("new", "approve"):
            return
        p = protocol.require(self.con, study)
        iterated = self.con.execute("SELECT 1 FROM snow_runs WHERE study=? AND iteration>0", (study,)).fetchone()
        if code in ("search", "start_set"):
            rank = 0
        elif code == "snowball":
            rank = 2
        elif code in ("checkpoint", "prioritize", "select", "fetch", "screen") or (code == "sample" and arg in screen.PHASES):
            rank = 2 if iterated else 1
        elif code in ("facets", "facets_approve", "classify", "map") or (code == "sample" and arg == "classification"):
            rank = 3
        else:
            rank = 4
        reached = [name for name, level, wanted in (
            ("search", 1, bool(p.queries)), ("base", 2, bool(p.queries)), ("snowball", 3, "snowballing" in p.methods),
            ("mapping", 4, "mapping" in p.methods and "review" in p.methods)) if wanted and rank >= level]
        if (code == "fetch" or (code, arg) == ("screen", "fulltext")) and "review" in p.methods and mapping.by_abstract(
                self.con, study, p) and (protocol.folder(self.root, study) / "mapping.md").is_file():
            reached.append("mapping")
        if not reached:
            return
        records = search.records(self.con, study, p)
        kept = [r["id"] for r in screen.included(self.con, study, p)[0]]

        def key(name: str) -> str:
            what = [p.criteria_hash(), p.year_from, p.year_to, len(records)]
            if name != "search":
                what += [p.selection_limit, len(mapping.mapped(self.con, study, p)) if name == "mapping" else len(kept)]
            return f"milestone:{study}:{name}:" + hashlib.sha256(json.dumps(what, default=str).encode()).hexdigest()[:16]

        name = reached[-1]
        if self.con.execute("SELECT 1 FROM meta WHERE key=?", (key(name),)).fetchone():
            return
        report = self.result(study, p, name, records, kept)
        following = LABELS.get(code, code) + (f" ({PHASE_LABELS[arg]})" if arg in PHASE_LABELS else "")
        while True:
            got = self.ask(f"\nWhere to go? Enter: continue ({following}); a: open the report; p: pause;\n"
                           "or write what you want to change (queries, years, criteria, methods...)\n> ")
            if got.lower() == "a" and report:
                try:
                    viewer.show(self.root, study, report, self.say)
                except SystemExit as e:
                    self.say(str(e))
                continue
            if got.lower() == "p":
                raise Pause
            if not got:
                break
            if len(got) >= 6:
                if (change := self.understand(got, "a change to the plan, or Enter to continue")) is not None:
                    got = change
                    break
                continue
            self.say("I did not understand.")
        for passed in reached:  # seen: does not ask again while the results are these
            self.con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?, '1')", (key(passed),))
        self.con.commit()
        obs.event("study_milestone", study=study, milestone=name, change=bool(got))
        if got:
            self.revise(study, p, got)
            raise Replan

    def result(self, study: str, p, name: str, records: list, kept: list) -> str | None:
        """Shows the result of the finished study; returns the name of the report to open."""
        out = protocol.folder(self.root, study)
        title = {"search": "Database search finished", "base": "Database screening finished",
                 "snowball": "Snowballing finished", "mapping": "Mapping finished"}[name]
        self.say(f"\n=== {title} ===")
        if name == "mapping":
            report = out / "mapping.md"
            if report.is_file() and (part := re.search(r"(?ms)^## Answers to the research questions\n(.*?)(?=^## |\Z)",
                                                       report.read_text())):
                body = part.group(1).strip()
                self.say(f"{body[:3000]}{' […]' if len(body) > 3000 else ''}")
            self.say(f"Report: {report.with_suffix('.html')}")
            return "mapping"
        scope = "snowball" if name == "snowball" or not p.queries else "base"  # without queries, everything comes from snowballing
        added = [r for r in records if (r["batch"] != 0) == (scope == "snowball")] if p.queries else records
        ids = {r["id"] for r in added}
        self.say(f"  {len(added)} records" + ("" if name == "search" else f"; included so far: {len(ids & set(kept))}"))
        try:
            made = landscape.build(self.con, self.root, study, p, scope, self.say)
            if not made:
                return None
            if name != "search":
                flow.write_flow(self.con, self.root, study, p)
            overview.build(self.con, self.root, study, p)
            report_html.rebuild(out)
        except Exception as e:  # noqa: BLE001  (without the overview the person still decides)
            obs.error("study.guide.landscape", e, study=study, scope=scope)
            self.say(f"Could not build the overview ({type(e).__name__}: {str(e)[:150]}); diagnostics: /debug.")
            return None
        self.say("\n".join(landscape.summary(out, scope)))
        self.say(f"Panorama: {made.with_suffix('.html')}")
        return made.stem

    # ---- stop before the steps ----
    def gate(self, study: str, p, code: str, arg: str | None) -> None:
        """Before starting each step (search, screenings, snowballing round, mapping and review): shows the estimated
        consumption, lets the person limit the number of articles and waits, also in autonomous mode."""
        name = {"title": "title", "fulltext": "fulltext"}.get(arg) if code == "screen" else STAGE_OF.get(code)
        if not name or (name == "base" and not p.queries) or (code == "start_set" and p.queries):
            return  # with searches, the start set is part of the database step
        extra = snowball.next_iteration(self.con, study) if code == "snowball" else 0 if code == "start_set" else None

        def key(q) -> str:
            what = [name, study, q.criteria_hash(), q.year_from, q.year_to, q.selection_limit, extra]
            if name == "base":
                what.append(q.summary_key())
            return "estimate:" + hashlib.sha256(json.dumps(what, default=str).encode()).hexdigest()[:16]

        if self.con.execute("SELECT 1 FROM meta WHERE key=?", (key(p),)).fetchone():
            return
        title = estimate.STAGES[name] + (f" (round {extra})" if code == "snowball" else "")
        self.say(f"\nBefore starting {title}:")
        wanted, records, reading, scope_before = p.selection_limit, None, p.mapping_reading, p.mapping_scope
        ieee_exports, count_rows = [], []
        choose_reading = name == "mapping" and "mapping" in p.methods
        choose_scope = name == "mapping" and "mapping" in p.methods  # the mapping base is chosen apart from the review
        # all records are screened by abstract, whatever the limit; with a review, the number is the review's (another question)
        adjustable = name != "title" and not (choose_scope and "review" in p.methods)
        try:
            if name == "base" and not screen.eligible(self.con, study, "title", p):
                records, count_rows = self.count(p)
                if any(q.source in ("ieee", "acm") for q in p.queries):
                    for source in sorted({q.source for q in p.queries if q.source in ("ieee", "acm")}):
                        used = " and ".join(manual.DATABASE_NAMES[d] for d in manual.substitutes())
                        then = {"api": "then its Metadata API", "html_scrape": "then its website, automatically, as you asked",
                                "manual": "then you search its website and export (or ask there for the automatic way)",
                                "other_db": f"its own database is not searched (to search it, export from its website and use "
                                            f"study import {source})"}[manual.via(source, p.publisher_auto)]
                        self.say(f"({manual.NAMES[source]}: first its works in {used}, by DOI prefix; {then}.)")
                if manual.via("ieee", p.publisher_auto) == "html_scrape":
                    ieee_exports = [q for q, count in count_rows
                                    if q.source == "ieee" and (match := re.match(r"\s*(\d+)", str(count)))
                                    and int(match[1]) >= IEEE_HTML_EXPORT_MIN_RESULTS]
        except Exception as e:  # noqa: BLE001
            obs.error("study.estimate.count", e, study=study)
        while True:
            try:
                if choose_reading:
                    self.say("How does the mapping read the articles? Consumption of each mode (classification only):\n"
                             + "\n".join(estimate.reading_options(self.con, self.root, study, p, self.models)))
                self.say("\n".join(estimate.stage(self.con, self.root, study, p, self.models, name, records, wanted)))
                if base := self.base_sizes(study, p, name, wanted):
                    self.say(base)
                if adjustable and not wanted:
                    for line in estimate.economy_hint(self.con, self.root, study, p, self.models, name, records):
                        self.say(line)
            except Exception as e:  # noqa: BLE001  (without an estimate the person still decides)
                obs.error("study.estimate.stage", e, study=study, stage=name)
                self.say(f"Could not estimate the consumption ({type(e).__name__}: {str(e)[:150]}); diagnostics: /debug.")
            change = ""
            if wanted != p.selection_limit:
                change = f" with {'at most ' + str(wanted) if wanted else 'all the'} articles"
            export_choice = (f"x to export IEEE searches with at least {IEEE_HTML_EXPORT_MIN_RESULTS} results and import them; "
                             if ieee_exports else "")
            got = self.ask(f"Enter to start{change}; " + export_choice + ("a number to limit how many articles go on (0 = all); "
                           if adjustable else "") + ("a to map all the accepted ones, s for only the ones selected for the review; "
                           if choose_scope else "") + ("t, e or r to read the full text, only excerpts by embeddings or only the abstract; "
                           if choose_reading else "") + "p to pause > ").lower()
            if len(got) >= 6 and not got.isdigit():
                if self.understand(got, f"Enter, a number or a letter to start the stage {name}") is not None:
                    self.say("I did not understand.")
                continue
            if got.startswith("p"):
                raise Pause
            if not got:
                break
            if got == "x" and ieee_exports:
                for q in ieee_exports:
                    self.con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?, '1')", (_ieee_export_key(study, q),))
                self.con.commit()
                break
            if adjustable and got.isdigit():
                wanted = int(got)
            elif choose_scope and got in ("a", "s"):
                scope = {"a": "all", "s": "selected"}[got]
                if scope != p.mapping_scope:
                    self.say(apply_edit(self.con, self.root, study, "mapping_scope", scope, "person's choice before the mapping"))
                    p = protocol.require(self.con, study)
            elif choose_reading and got in ("t", "e", "r"):
                mode = {"t": "fulltext", "e": "excerpts", "r": "abstract"}[got]
                if mode != p.mapping_reading:
                    self.say(apply_edit(self.con, self.root, study, "mapping_reading", mode, "person's choice before the mapping"))
                    p = protocol.require(self.con, study)
            else:
                self.say("I did not understand.")
        changed = wanted != p.selection_limit or p.mapping_reading != reading or p.mapping_scope != scope_before
        if wanted != p.selection_limit:
            self.limit_articles(study, p, wanted)
            p = protocol.require(self.con, study)
        self.con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?, '1')", (key(p),))
        self.con.commit()
        obs.event("study_stage_started", study=study, stage=name, iteration=extra, limit=p.selection_limit)
        if changed:
            raise Replan
        # the confirmation also applies to the step's own notice (mode with checking)
        self.auto_confirm = code in ("screen", "snowball", "facets", "classify", "quality", "extract", "review")

    def base_sizes(self, study: str, p, name: str, wanted: int) -> str:
        """The size of each method's base before it starts, so the person chooses with the numbers in sight."""
        if name not in ("mapping", "review") or protocol.latest(self.con, study) is None:
            return ""
        try:
            every = len(mapping.mapped(self.con, study, p.model_copy(update={"mapping_scope": "all", "selection_limit": 0})))
            chosen = len(mapping.mapped(self.con, study, p.model_copy(update={"mapping_scope": "selected"})))
        except SystemExit:  # no complete screening yet
            return ""
        if name == "mapping":
            return (f"Mapping base: {every} articles if mapping all the accepted ones, {chosen} if mapping only those selected for the "
                    f"review. Today: {'all the accepted ones' if p.mapping_scope == 'all' else 'the selected ones'}.")
        limit = f"the {wanted} highest priority ones" if wanted else "no cut"
        return (f"Review base: {chosen} articles today ({limit}); without a cut it would be {every}. The mapping can go on with a larger base "
                f"(scope: {'all' if p.mapping_scope == 'all' else 'selected'}).")

    def limit_articles(self, study: str, p, wanted: int) -> None:
        """Applies the chosen number through the priority selection: with records already screened, opens the choice; before that,
        writes the limit into the protocol and the cut happens after the abstract screening."""
        if wanted and select.pool(self.con, study, p):
            return self.select(study, p, wanted)
        seen = bool(screen.decisions(self.con, study, "title", p.criteria_hash()))
        what = f"priority selection limited to {wanted} studies" if wanted else "priority selection removed"
        self.change_protocol(study, p.model_copy(update={"selection_limit": wanted}),
                             f"{POST_HOC} (during the study): {what}" if seen else f"Set before screening: {what}")

    # ---- passos ----
    def step(self, study: str, code: str, arg: str | None) -> None:
        con, root, say, models = self.con, self.root, self.say, self.models
        if code == "new":
            return self.new(study)
        if code == "approve":
            return self.approve(study)
        p = protocol.require(con, study)
        force = forced(con, study)
        self.gate(study, p, code, arg)
        if code == "checkpoint":
            self.checkpoint(study, p, int(arg))
        elif code == "size":
            self.size(study, p, int(arg))
        elif code == "select":
            self.select(study, p)
        elif code == "prioritize":
            rows = select.pool(con, study, p)
            self.go(f"I will score {len(select.unscored(con, study, p, rows))} new articles for the priority selection.")
            select.fetch_metrics(con, root / "cache", rows, say)
            select.score(con, study, p, models, rows, say)
        elif code == "search":
            self.search(study, p)
        elif code == "start_set":
            if snowball.start_set(con, study, p, say):
                found = {r[0] for r in con.execute("SELECT note FROM snow_runs WHERE study=? AND direction='start'", (study,))}
                kept = [k for k in p.known_papers if k in found]
                if not self.attended and (kept or p.queries):
                    lost = "; ".join(k for k in p.known_papers if k not in found)
                    self.say(f"  not found in the databases, going on without them: {lost}. To include one, put the PDF in {root / 'inbox'}.")
                    self.change_protocol(study, p.model_copy(update={"known_papers": kept}),
                                         "automatic fix: known articles not found were removed: "
                                         + "; ".join(k for k in p.known_papers if k not in found))
                    return
                self.ask_change(study, "There are articles of the start set that I did not find. Write the correct title or the DOI, "
                                       "or say to remove them (Enter pauses).")
        elif code == "screen":
            if arg == "title":
                rows = search.records(con, study, p)
                if not screen.decisions(con, study, "title", p.criteria_hash()):  # new study: the published years already apply
                    say("\narXiv preprints:")
                    say("  " + preprints.describe(preprints.resolve(con, say, [r["id"] for r in rows])))
                    rows = search.records(con, study, p)
                if any(not (r["abstract"] or "").strip() and r["doi"] for r in rows):
                    say("\nCompletando resumos...")
                    search.fill_abstracts(con, rows, say)
            d = screen.decisions(con, study, arg, p.criteria_hash())
            n = sum("final" not in d.get(r["id"], {}) for r in screen.eligible(con, study, arg, p))
            self.go(f"I will screen {n} articles by {'title and abstract' if arg == 'title' else 'full text'} ("
                    + ("one model, no reviewer)." if models["B"] == "none" else "two models + tie-break)."))
            while True:
                res = screen.screen(con, study, p, arg, models, say, force=force)
                say(f"  {res}")
                if arg != "fulltext" or not p.selection_limit or res["errors"]:
                    break
                # excluded at reading opens a place for the next in the order; if the PDF already exists, it is read now
                have = screen.decisions(con, study, arg, p.criteria_hash())
                if all("final" in have.get(r["id"], {}) for r in screen.eligible(con, study, arg, p)):
                    break
        elif code == "fetch":
            from .commands import fetch_included
            self.go("I will download the PDFs of the articles included by title and abstract.")
            while True:
                tried = con.execute("SELECT count(*) FROM pdfs").fetchone()[0]
                res = fetch_included(con, root, self.cfg, study, p, say)
                say(f"  {res}")
                # with priority selection, an unavailable PDF opens a place: downloads the next in the order
                if not p.selection_limit or state(con, root, study) != ("fetch", None) \
                        or con.execute("SELECT count(*) FROM pdfs").fetchone()[0] == tried:
                    break
            if res["missing"] and not self.attended:
                say(f"  {res['missing']} PDFs did not come; going on without them (they are listed in the report). To include them later, put them in "
                    f"{root / 'inbox'} and call /auto. List with title, DOI and link: {res.get('list')}")
            elif res["missing"]:
                while res["missing"] and self.missing_pdfs(study, p, res):  # something new was authorized: download again
                    p = protocol.require(con, study)
                    res = fetch_included(con, root, self.cfg, study, p, say)
                    say(f"  {res}")
        elif code == "sample":
            if arg in screen.PHASES:
                self.sample_screen(study, p, arg)
            else:
                self.sample_answers(study, p, arg)
        elif code == "snowball":
            self.go("I will fetch references and citations of the included articles (snowballing).")
            res = snowball.iterate(con, study, p, say=say)
            say(f"  {res}")
            if res.get("scopus_failed"):  # does not switch source without telling: the result must not depend on an outage
                self.choose(f"Scopus failed on {res['scopus_failed']} lists, even after retrying.",
                            {"a": "use Semantic Scholar and OpenAlex for those articles (recorded)",
                             "p": "pause and try Scopus later"})
                say(f"  {snowball.iterate(con, study, p, say=say, accept_failures=True)}")
            elif res.get("failures") and not self.attended:
                say("  some citation sources failed; I record the gap and go on")
                say(f"  {snowball.iterate(con, study, p, say=say, accept_failures=True)}")
            elif res.get("failures"):
                self.choose("Some sources failed.", {"c": "record the gap and go on", "p": "pause and try later"})
                say(f"  {snowball.iterate(con, study, p, say=say, accept_failures=True)}")
        elif code == "facets":
            self.go("I will read the abstracts of the included ones and propose the mapping facets.")
            mapping.propose(con, root, study, p, models, say)
        elif code == "facets_approve":
            if self.attended or not self.auto_facets(study):
                self.facets_approve(study)
        elif code == "classify":
            self.go(f"I will classify {len(mapping.mapped(con, study, p))} articles"
                    + {"abstract": " by title and abstract.", "excerpts": " by title, abstract and excerpts chosen by embeddings."}
                    .get(p.mapping_reading, "."))
            say(f"  {mapping.classify(con, study, p, models, say)}")
        elif code == "map":
            say(f"\nMapping saved in {mapping.report(con, root, study, p, models, say).with_suffix('.html')}")
        elif code in ("quality", "extract"):
            what = "assess quality" if code == "quality" else "extract the data"
            self.go(f"I will {what} of {len(screen.included(con, study, p)[0])} studies.")
            say(f"  {getattr(slr, code)(con, study, p, models, say, force=force)}")
        elif code == "review":
            self.go("I will write the report. It is the longest step.")
            res = slr.report(con, root, study, p, self.cfg, say, force)
            say(f"\nReview saved in {res['html']}: {res['words']} words, {res['references']} references")
            if res["open_issues"] or res["skipped"] or res["editor_warning"]:
                say(f"  WARNING: {res['open_issues']} paragraphs with remarks (review_checks.html); {res['skipped']} studies without a card; "
                    f"{res['editor_warning']}")

    # ---- errors ----
    def wait(self, seconds: int) -> None:
        for left in range(seconds, 0, -1):
            if left == seconds or left % 15 == 0:
                self.say(f"  trying again in {left}s... (Ctrl+C pauses)")
            self.sleep(1)

    def search(self, study: str, p) -> None:
        self.say("\nSearching the databases...")
        manual_ieee = [q for q in p.queries if q.source == "ieee" and
                       self.con.execute("SELECT 1 FROM meta WHERE key=?", (_ieee_export_key(study, q),)).fetchone()]
        automatic = p.model_copy(update={"queries": [q for q in p.queries if q not in manual_ieee]})
        for wait in (*recovery.RETRY_WAITS, None):
            failures: list[dict] = []
            self.say(f"  {search.run_queries(self.con, self.root / 'cache', study, automatic, self.say, failures)}")
            if wait is None or not failures or any(f["kind"] not in recovery.TRANSIENT for f in failures):
                break
            self.wait(wait)  # only transient failures: retries by itself (complete queries are not redone)
        for q in manual_ieee:
            imported = self.manual_search(study, p, q)
            self.con.execute("DELETE FROM meta WHERE key=?", (_ieee_export_key(study, q),))
            self.con.commit()
            if not imported:
                break  # the plan changed
        for k, ok in search.known_found(self.con, study, p):
            self.say(f"  known article {'found' if ok else 'NOT FOUND'}: {k}")
        others = [f for f in failures if f["kind"] != "manual"]
        if others:
            return self.fix_search(study, p, others[0], len(others))
        for f in failures:
            if not self.manual_search(study, p, protocol.Query(source=f["source"], query=f["query"])):
                break  # the plan changed
        return None

    def missing_pdfs(self, study: str, p, res: dict) -> bool:
        """PDFs that did not come: by hand by default; from IEEE or ACM automatically only if the person asks here (or in
        the protocol). True if the person authorized it here: the download is to run again."""
        sites = res.get("publisher_missing") or {}
        opened = 0
        while True:
            text = (f"{res['missing']} PDFs did not come. You can download them by hand and put them in {self.root / 'inbox'} "
                    f"(name <id>.pdf); the list with title, DOI and link is in {res.get('list')}.")
            options = {"c": "continue without them", "p": "pause to download"}
            if sites:
                text += " Not opened: " + ", ".join(f"{n} from {manual.NAMES[s]}" for s, n in sites.items()) + "."
                options["o"] = "open the next 5 of their pages in your browser"
                if proxy.configured():
                    options["a"] = "download them from those websites automatically (through your proxy)"
            got = self.choose(text, options)
            if got == "o":
                with open(res["list"], newline="", encoding="utf-8") as fh:
                    links = [r for r in csv.DictReader(fh) if publisher_of({"doi": r["doi"]}) in sites]
                for r in links[opened:opened + 5]:
                    shown = "" if viewer.open_url(r["link"]) else " (no browser on this session: open it on your machine)"
                    self.say(f"  {r['file in inbox/']}: {r['link']}{shown}")
                opened = opened + 5 if opened + 5 < len(links) else 0
                continue
            if got == "a":
                self.say("Note: the terms of these websites prohibit or restrict robots; access may be blocked.")
                for source in sites:
                    self.say(apply_edit(self.con, self.root, study, "publisher_auto.+", f"{source}-pdf",
                                        f"the person asked to download {manual.NAMES[source]} PDFs automatically"))
            return got == "a"

    def manual_search(self, study: str, p, q) -> bool:
        """A search made on the website: the person searches and exports, the program reads and records. False if removed."""
        name, where = manual.NAMES[q.source], manual.folder(self.root, study, q.source, q.query)
        where.mkdir(parents=True, exist_ok=True)
        url = manual.search_url(q.source, q.query, p.year_from, p.year_to)
        publisher_site = q.source in ("ieee", "acm")
        can_read = publisher_site and manual.via(q.source, p.publisher_auto) == "manual"  # a proxy, and not yet asked
        self.say(f"\n--- {name}: you run this search (the program does not access the site) ---")
        if publisher_site:
            self.say("Its works in the open databases are added to what you export.")
        self.say(f"1. Open this link:\n   {url}")
        self.say(f"   If the page does not show the search, paste the string in its search box:\n   {q.query}")
        for n, line in enumerate(manual.HOW[q.source], 2):
            self.say(textwrap.fill(line, 110, initial_indent=f"{n}. ", subsequent_indent="   "))
        self.say(f"{len(manual.HOW[q.source]) + 2}. Save the exported files in:\n   {where}")
        if viewer.open_url(url):
            self.say("   (I opened the link in your browser.)")
        while True:
            extra = ""
            if publisher_site:
                extra = "  [o] only what the open databases have, without exporting"
                if can_read:
                    extra += "\n  [a] read the results from the website automatically (needs your proxy)"
                extra += "\n"
            got = self.ask("Press Enter when the files are there (or type the path of a file or folder)\n"
                           f"{extra}  [r] go on without this database  [p] pause\n> ").strip()
            if got.lower() == "p":
                raise Pause
            if publisher_site and got.lower() == "o":
                if search.open_only(self.con, self.root / "cache", study, p, q, self.say):
                    return True
                continue
            if can_read and got.lower() == "a":
                self.say(f"Note: the terms of {name} prohibit or restrict robots; access may be blocked.")
                self.say(apply_edit(self.con, self.root, study, "publisher_auto.+", f"{q.source}-metadata",
                                    f"the person asked to read {name} results automatically"))
                return False
            if got.lower() == "r":
                rest = [x for x in p.queries if x.source != q.source]
                if not rest and "snowballing" not in p.methods:
                    self.say("It is the only database of the plan: change the plan before removing it.")
                    continue
                self.change_protocol(study, p.model_copy(update={"queries": rest}),
                                     f"the person went on without {name}; its queries were removed")
                return False
            items, files, problems = manual.read([Path(got.strip("'\"")).expanduser() if got else where], q.source)
            for problem in problems:
                self.say(f"  could not read {problem}")
            if not items:
                self.say("  No result read yet." + ("" if problems else f" Put .bib, .ris or .csv files in {where}."))
                continue
            kept = manual.articles(items)
            bare = sum(not it["abstract"].strip() for it in kept)
            self.say(f"  Read {len(items)} entries from {len(files)} file(s)"
                     + (f"; {len(items) - len(kept)} are whole proceedings volumes, which I leave out" if len(kept) < len(items) else "")
                     + (f"; {bare} without abstract (I look for them by DOI)." if bare else "."))
            if problems:
                self.say("  Fix or remove the files above and press Enter again.")
                continue
            total = self.ask(f"How many results did {name} show for this search? (Enter to add files first)\n> ").strip()
            total = re.sub(r"[.,\s]", "", total)
            if not total.isdigit() or not int(total):
                continue
            if int(total) != len(items) and not p.pilot:
                self.say(f"  The website shows {total} and I read {len(items)}. Usually a page or a part was not exported.")
                if self.ask("Type 'accept' to go on like this (the report declares the difference), or Enter to add files\n> "
                            ).strip().lower() not in ("accept", "aceitar"):
                    continue
            new = search.import_manual(self.con, self.root / 'cache', study, p, q, items, files, int(total))
            self.say(f"  {name}: {len(kept)} records imported, {new} new.")
            return True

    def fix_search(self, study: str, p, failure: dict, pending: int) -> None:
        """Shows the problem of a query and applies the chosen fix (the others come back in the next round)."""
        source, query, kind = failure["source"], failure["query"], failure["kind"]
        html_scrape = source in manual.SOURCES and manual.via(source, p.publisher_auto) != "api"
        if source in manual.SOURCES and (kind in ("auth", "quota") or (html_scrape and kind == "other")):
            self.say(f"\n{failure['message'][:300]}")
            if self.choose(f"The automated search of {manual.NAMES[source]} did not complete.",
                           {"m": "search it by hand on the website and import the results", "p": "pause and try again later"}) == "m":
                self.manual_search(study, p, protocol.Query(source=source, query=query))
            return None
        self.say(f"\nProblem in the search ({pending} quer{'ies' if pending > 1 else 'y'}) — {source}: {recovery.LABELS[kind]}"
                 + (f" ({failure['total']} results; limit {p.max_per_query})" if kind == "too_many" else ""))
        self.say(textwrap.fill(query, 110, initial_indent="  query: ", subsequent_indent="    "))
        if kind != "too_many":
            self.say(f"  error: {failure['message'][:300]}")
        self.say("The Advisor is analyzing...")
        diagnosis, better, total = recovery.suggestion(p, failure, self.models["C"], search.count, self.say)
        if diagnosis:
            self.say(textwrap.fill(diagnosis, 110, initial_indent="Advisor: ", subsequent_indent="  "))
        if kind == "auth":
            self.say("  To fix the access: litsynth setup (in a terminal) or connect to the institution's network.")

        options: list[tuple[str, dict | None]] = []
        others = [q for q in p.queries if (q.source, q.query) != (source, query)]
        if better:
            self.say(textwrap.fill(better, 110, initial_indent=f"  suggestion ({total} results): ", subsequent_indent="    "))
            queries = [q.model_copy(update={"query": better, "origin": "adapted"}) if (q.source, q.query) == (source, query) else q
                       for q in p.queries]
            options.append((f"use the suggested query ({total} results)", {"queries": queries}))
        if kind in (*recovery.TRANSIENT, "quota", "other"):
            options.append(("try again now", {}))
        if kind == "too_many":
            options.append((f"download all: raise the limit to {failure['total']} (more articles to screen)",
                            {"max_per_query": failure["total"]}))
        if not p.pilot:
            options.append((f"pilot mode: only {PILOT_SIZE} results per query (rehearsal, does not count as a review)",
                            {"pilot": PILOT_SIZE, "sample_min": min(p.sample_min, PILOT_SAMPLE)}))
        if others:
            options.append(("remove this query", {"queries": others}))
            if kind in ("auth", "quota") and (rest := [q for q in p.queries if q.source != source]) and len(rest) < len(others):
                options.append((f"go on without the database {source} (removes all its queries)", {"queries": rest}))
        mine = any(q.origin == "string" for q in p.queries if (q.source, q.query) == (source, query))
        if mine:
            self.say("  This query comes from YOUR search string: I only change it if you choose to.")
        if not self.attended and not (mine and kind not in ("auth", "quota")):
            automatic = self.automatic_fix(kind, bool(better), options)
            if automatic:
                label, change = automatic
                self.change_protocol(study, p.model_copy(update=change), f"automatic fix of the search ({source}, "
                                     f"{recovery.LABELS[kind]}): {label}; previous query: {query}")
                return None
            if kind in (*recovery.TRANSIENT, "auth", "quota"):
                self.say("The database is still unavailable." if kind in recovery.TRANSIENT else
                         f"I stopped without changing the protocol: {recovery.LABELS[kind]}. Solve it and run /auto again; the query stays as it is.")
                raise Pause
        menu = {str(i): label for i, (label, _) in enumerate(options, 1)} | {"p": "pause"}
        got, change = self.request("How to fix it?" + (" (1 is the recommended one)" if better else ""), menu)
        if got == "mudar":
            return self.revise(study, p, change)  # the changed plan goes back to approval
        if got == "e":
            return self.edit(protocol.folder(self.root, study) / "protocol.json")
        label, change = options[int(got) - 1]
        if not change:
            return None
        self.change_protocol(study, p.model_copy(update=change), f"search fix ({source}, {recovery.LABELS[kind]}): {label}; "
                             f"previous query: {query}")
        return None

    @staticmethod
    def automatic_fix(kind: str, suggested: bool, options: list) -> tuple | None:
        """The fix that needs no question: only the suggested and validated query. Removing a database because of an access or
        quota failure changes the study (fewer records, database missing from the report): only the person chooses."""
        return options[0] if suggested else None

    def change_protocol(self, study: str, new, reason: str) -> None:
        """The user's choice is the approval: writes a new version with the reason in the history."""
        path = protocol.folder(self.root, study) / "protocol.json"
        path.write_text(new.model_dump_json(indent=2))
        version, _ = protocol.approve(self.con, self.root, study, reason)
        self.say(f"Protocol v{version} saved ({reason[:90]}...).")

    def troubleshoot(self, step: str, problem: str) -> None:
        """A step failed: the Advisor explains; the user retries, changes the model involved or pauses."""
        output = "\n".join([*self.recent, problem])
        self.say(f"\nThe step '{LABELS.get(step, step)}' did not finish: {problem[:300]}")
        self.say("The Advisor is analyzing...")
        if text := recovery.explain(step, output, self.models["C"]):
            self.say(textwrap.fill(text, 110, initial_indent="Advisor: ", subsequent_indent="  "))
        switches = recovery.model_alternatives(self.cfg.get("models", {}), output)
        menu = {"1": "try again"}
        menu |= {str(i): f"use {model} as {role} in this project and try again" for i, (role, model) in enumerate(switches, 2)}
        got = self.choose("How to continue? (full diagnostics: /debug)", menu | {"p": "pause"})
        if got != "1":
            role, model = switches[int(got) - 2]
            path = names.config(self.root)
            path.write_text(project.set_models(path.read_text(), {role: model}))
            self.cfg["models"][role] = model
            os.environ[f"{role.upper()}_MODEL"] = model
            self.models = {"A": self.cfg["models"].get("candidate"), "B": self.cfg["models"].get("reviewer"),
                           "C": self.cfg["models"].get("advisor")}
            obs.event("study_model_switched", role=role, model=model, step=step)
            protocol.record_models(self.con, self.cfg["models"], f"switched after a failure in step '{step}': {problem[:200]}")
            self.say(f"{role} is now {model}.")

    def usual_time(self, code: str, arg: str | None) -> str:
        """Line before an automatic step: what earlier runs of it took (code only), or empty when there is no history."""
        got = clock.usual(self.con, code, arg)
        return f"  earlier runs of this step took about {clock.fmt(got[0])} (median of {got[1]})." if got else ""

    def stop_clock(self, study: str, code: str, arg: str | None, finished: bool) -> None:
        """Says how long the step took; only a step that finished feeds the estimate of the next ones."""
        c = clock.stop()
        if not c:
            return
        seconds = c.elapsed()
        if finished:
            clock.record(self.con, study, code, arg, seconds, c.total)
        if seconds >= 5:
            self.say(f"  {'step took' if finished else 'stopped after'} {clock.fmt(seconds)}"
                     + (f"; {clock.fmt(clock.total(self.con, study))} in this study so far" if finished else "") + ".")

    def progress(self, study: str, code: str, arg: str | None) -> str:
        """"Stage 3 of 6 — Abstract screening (...)": where we are in the whole path."""
        cur = protocol.latest(self.con, study)
        methods = cur[1].methods if cur else []
        stages = ["Plan", "Search", "Abstract screening", "Full-text screening",
                  *(["Snowballing"] if "snowballing" in methods else []), *(["Mapping"] if "mapping" in methods else []),
                  *(["Systematic review"] if "review" in methods else [])]
        stage = {"new": "Plan", "approve": "Plan", "checkpoint": "Full-text screening", "size": "Systematic review", "select": "Full-text screening", "prioritize": "Full-text screening", "search": "Search", "start_set": "Search", "fetch": "Full-text screening",
                 "snowball": "Snowballing", "facets": "Mapping", "facets_approve": "Mapping", "classify": "Mapping",
                 "map": "Mapping", "quality": "Systematic review", "extract": "Systematic review", "review": "Systematic review"}.get(code)
        if code in ("screen", "sample"):
            stage = {"title": "Abstract screening", "fulltext": "Full-text screening", "classification": "Mapping",
                     "quality": "Systematic review", "extraction": "Systematic review"}[arg]
        what = LABELS[code] + (f" ({PHASE_LABELS[arg]})" if arg in PHASE_LABELS and arg not in ("title", "fulltext") else "")
        where = f"Stage {stages.index(stage) + 1} of {len(stages)} — {stage}" if cur and stage in stages else "Stage 1 — Plan"
        return f"=== {where}: {what}"

    def deliver(self, study: str, p) -> None:
        """Delivery: the report summary on screen and where the files are."""
        folder = self.root / "outputs" / study
        self.say(f"\nStudy report, with one section per step: {overview.build(self.con, self.root, study, p).with_suffix('.html')}")
        for name in (slr.document(folder), "mapping.md"):
            report = folder / name
            if not report.exists():
                continue
            text = report.read_text()
            part = re.search(r"(?ms)^## (?:Abstract|Answers to the research questions)\n(.*?)(?=^## |\Z)", text)
            if part:
                body = part.group(1).strip()
                self.say(f"\n{name}:\n\n{body[:3500]}{' […]' if len(body) > 3500 else ''}")
            self.say(f"\nFull report: {report.with_suffix('.html')}")
        report_html.rebuild(folder)  # now that they all exist, the menu of each page leads to the others
        if not p.human_check:
            self.say("No human verification: check in the articles whatever you are going to use.")
        which = "" if study == "main" else f" --study {study}"
        self.say(f"\nStudy '{study}' finished. To read it in the browser: /open{which} (or litsynth open{which})\nReports in {folder}\n"
                 f"To archive with manifest and hashes: litsynth study package --study {study}; to check what is recorded: "
                 f"litsynth study replay --study {study}")

    def note_models(self) -> None:
        """A model changed since last time (e.g. by hand in litsynth.toml) goes into the history, with the reason."""
        current = self.cfg.get("models", {})
        changed = [c for c in protocol.pending_models(self.con, current) if c[1]]
        reason = ""
        if changed:
            self.say("\nModel changed since the last run: " + "; ".join(f"{r}: {a} → {b}" for r, a, b in changed))
            reason = self.ask("Why did you change it? (shows up in the limitations of the reports; Enter = do not say)\n> ")
        protocol.record_models(self.con, current, reason)

    def run(self, name: str | None = None) -> None:
        try:
            study = self.pick(name)
            self.note_models()
            retried: tuple | None = None
            while True:
                if any((self.root / "inbox").glob("*.pdf")):
                    from ..inbox import import_inbox
                    self.say(f"inbox: {import_inbox(self.con, self.root, self.say)}")
                code, arg = state(self.con, self.root, study)
                if code == "done":
                    p = protocol.require(self.con, study)
                    flow.write_flow(self.con, self.root, study, p)
                    self.deliver(study, p)
                    return
                try:
                    self.milestone(study, code, arg)
                except Replan:
                    continue
                self.say("\n" + self.progress(study, code, arg))
                self.recent.clear()
                cur = protocol.latest(self.con, study)
                self.attended = bool(cur and cur[1].human_check)
                if code not in WAITS_FOR_PERSON:
                    if usual := self.usual_time(code, arg):
                        self.say(usual)
                    clock.start(clock.prior_rate(self.con, code, arg))
                try:
                    self.step(study, code, arg)
                except SystemExit as e:
                    self.stop_clock(study, code, arg, False)
                    self.troubleshoot(code, str(e))
                    continue
                except Pause:
                    self.stop_clock(study, code, arg, False)
                    raise
                except Replan:
                    self.stop_clock(study, code, arg, False)
                    continue
                except backends.QuotaExhausted as e:  # no use retrying: stops and says when to come back
                    self.stop_clock(study, code, arg, False)
                    obs.error("study.guide.quota", e, study=study, step=code)
                    raise SystemExit(f"litsynth: {e}") from e
                except Exception as e:  # noqa: BLE001
                    self.stop_clock(study, code, arg, False)
                    obs.error("study.guide.step", e, study=study, step=code)
                    self.troubleshoot(code, f"{type(e).__name__}: {e}")
                    continue
                self.stop_clock(study, code, arg, True)
                # automatic step that did not advance (model or network errors): repeats once by itself, then asks
                if code not in ("new", "approve", "checkpoint", "size", "select", "facets_approve", "sample", "search", "start_set") \
                        and state(self.con, self.root, study) == (code, arg):
                    if retried != (code, arg):
                        retried = (code, arg)
                        self.say("The step did not finish; trying again once.")
                        self.auto_confirm = True  # already confirmed
                        continue
                    self.troubleshoot(code, "some items failed (see the lines above)")
                    retried = None
        except Pause:
            self.say(RESUME)
        except SystemExit as e:
            self.say(f"Stopped: {e}\n{RESUME}")


# steps where the program waits for the person: their time is not the program's
WAITS_FOR_PERSON = ("new", "approve", "checkpoint", "size", "select", "facets_approve", "sample")
STAGE_OF = {"search": "base", "start_set": "snowball", "fetch": "fulltext", "snowball": "snowball", "facets": "mapping", "facets_approve": "mapping",
            "classify": "mapping", "quality": "review", "extract": "review", "review": "review"}
LABELS = {"checkpoint": "article volume", "select": "selection of the most important", "prioritize": "priority scores", "size": "size of the writing", "new": "new protocol", "approve": "protocol approval", "search": "search", "start_set": "start set",
          "screen": "screening", "fetch": "PDF download", "sample": "your check", "snowball": "snowballing",
          "facets": "facets", "facets_approve": "facet approval", "classify": "classification", "map": "mapping",
          "quality": "quality", "extract": "extraction", "review": "review synthesis"}
PHASE_LABELS = {"title": "title and abstract", "fulltext": "full text", "classification": "classification",
                "quality": "quality", "extraction": "extraction", "changed": "the file changed"}


def run(con, root: Path, cfg: dict, study: str | None = None, ask=input, say=print, talk: str = "",
        edit_in_terminal: bool = True) -> None:
    Guide(con, root, cfg, ask, say, talk, edit_in_terminal).run(study)
