"""Publisher search routing plus import of user-exported citations."""
import csv
import gzip
import hashlib
import io
import json
import os
import re
import time
import unicodedata
import urllib.parse
from pathlib import Path
from types import SimpleNamespace

from .. import obs, record
from ..tools import proxy
from ..tools.search import ieee
from ..tools.search.common import add_candidates, norm_doi, norm_title

NAMES = {"ieee": "IEEE Xplore", "acm": "ACM Digital Library", "google_scholar": "Google Scholar"}
SOURCES = tuple(NAMES)
SUFFIXES = (".bib", ".ris", ".csv", ".txt")
HOW = {
    "ieee": ["On the results page, use Export (or Download) and take all the results, as CSV, or citations with abstract in "
             "BibTeX or RIS.",
             "If the site exports only part at a time, export each part: all the files are read together."],
    "acm": ["On the results page, select the results, then Export Citations, in BibTeX (a .bib file; not the RSS button).",
            "The site exports one page at a time: set 50 results per page and export every page."],
    "google_scholar": ["Search the results manually. For each relevant result, choose Cite, then BibTeX, and save the citation as a .bib file.",
                        "Scholar does not provide bulk export for automated tools; this route reads only the citations you export yourself."],
}


def search_url(source: str, query: str, year_from: int | None = None, year_to: int | None = None) -> str:
    if source == "google_scholar":
        params = {"hl": "en", "q": query}
        if year_from:
            params["as_ylo"] = year_from
        if year_to:
            params["as_yhi"] = year_to
        return "https://scholar.google.com/scholar?" + urllib.parse.urlencode(params)
    if source == "ieee":
        params = {"newsearch": "true", "queryText": query}
        if year_from or year_to:
            params["ranges"] = f"{year_from or 1884}_{year_to or time.gmtime().tm_year}_Year"
        return "https://ieeexplore.ieee.org/search/searchresult.jsp?" + urllib.parse.urlencode(params)
    params = {"AllField": query, "pageSize": 50}
    if year_from:
        params["AfterYear"] = year_from
    if year_to:
        params["BeforeYear"] = year_to
    return "https://dl.acm.org/action/doSearch?" + urllib.parse.urlencode(params)


def folder(root: Path, study: str, source: str, query: str) -> Path:
    """Where the person puts the exports of one query (a changed query gets another folder)."""
    return root / "exports" / study / f"{source}-{hashlib.sha256(query.encode()).hexdigest()[:6]}"


def files_in(paths: list[Path]) -> list[Path]:
    out: list[Path] = []
    for path in paths:
        if path.is_dir():
            out += sorted(f for f in path.iterdir() if f.is_file() and f.suffix.lower() in SUFFIXES)
        else:
            out.append(path)
    return out


def by_hand(source: str, auto=()) -> bool:
    """Does the person run this search on the website? Google Scholar always (it offers no sanctioned bulk-search API)."""
    return source in SOURCES and via(source, auto) == "manual"


API_NOTE = json.dumps({"api": True, "method": "api"})
SCRAPE_NOTE = json.dumps({"method": "html_scrape"})


# DOI prefixes of each publisher, to find its works in other databases
PREFIXES = {"ieee": ("10.1109", "10.23919"), "acm": ("10.1145",)}
DATABASE_NAMES = {"openalex": "OpenAlex", "scopus": "Scopus"}


def substitutes() -> tuple[str, ...]:
    """The other databases that answer for a publisher whose own search is not available."""
    return ("openalex", "scopus") if os.environ.get("ELSEVIER_API_KEY") else ("openalex",)


# automatic access to a publisher's website: off until the person asks for it, per study (user decision, 05/12/2026)
PERMISSIONS = ("ieee-metadata", "ieee-pdf", "acm-metadata", "acm-pdf")


def via(source: str, auto=()) -> str:
    """How a publisher's own search is done (user decision, 05/12/2026). The open databases are always consulted for its works
    too; besides them: IEEE through its API when there is a key; with an institutional proxy, by the person on the website, or
    automatically if they asked (`auto`, the protocol's `publisher_auto`); without either, only the open databases."""
    if source == "google_scholar":
        return "manual"
    if source == "ieee" and ieee.has_key():
        return "api"
    if not proxy.configured():
        return "other_db"
    return "html_scrape" if f"{source}-metadata" in auto else "manual"


def method_note(source: str, how: str | None = None) -> str | None:
    """How a publisher search was performed, for the run's record."""
    if source not in SOURCES:
        return None
    how = how or via(source)
    if how == "manual":
        return json.dumps({"method": "manual"})
    if how == "api":
        return API_NOTE
    return SCRAPE_NOTE if how == "html_scrape" else json.dumps({"method": "other_db", "databases": list(substitutes())})


def method(run) -> str:
    """Return api, html_scrape, or manual; supports older records that only marked API calls."""
    note = json.loads(run["note"] or "{}")
    return note.get("method") or ("api" if note.get("api") else "manual")


def was_manual(run) -> bool:
    """Was this recorded run imported from files (and not fetched through an API)?"""
    return run["source"] in SOURCES and method(run) == "manual"


# ---------------------------------------------------------------- formats

_ACCENTS = {"'": "\u0301", "`": "\u0300", "^": "\u0302", '"': "\u0308", "~": "\u0303"}


def _latex(text: str) -> str:
    text = re.sub(r"\\([\'`^\"~])\s*\{?\\?([A-Za-z])\}?", lambda m: unicodedata.normalize("NFC", m[2] + _ACCENTS[m[1]]), text)
    text = re.sub(r"\\c\s*\{([cC])\}", lambda m: unicodedata.normalize("NFC", m[1] + "\u0327"), text)
    text = re.sub(r"\\([&%_#$])", r"\1", text)
    text = re.sub(r"\\(?:textit|textbf|emph|textsc|texttt|mathrm|text)\b", "", text)
    return " ".join(text.replace("{", "").replace("}", "").replace("~", " ").split())


def _value(text: str, i: int) -> tuple[str, int]:
    """One BibTeX value starting at `i`: in braces, in quotes or bare. Returns (value, position after it)."""
    if text[i:i + 1] not in ('{', '"'):
        m = re.compile(r"[^,}\n]*").match(text, i)
        return m[0].strip(), m.end()
    quoted, depth, j = text[i] == '"', 0, i + 1
    while j < len(text):
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            if not quoted and depth == 0:
                return text[i + 1:j], j + 1
            depth -= 1
        elif c == '"' and quoted and depth == 0:
            return text[i + 1:j], j + 1
        j += 1
    raise ValueError("BibTeX: a value is not closed (file cut?)")


def _bibtex(text: str) -> list[dict]:
    out, pos = [], 0
    start, name = re.compile(r"@\s*(\w+)\s*\{"), re.compile(r"[\s,]*([\w:.-]+)\s*=\s*")
    while m := start.search(text, pos):
        pos = m.end()
        kind = m[1].lower()
        if kind in ("comment", "preamble", "string"):
            continue
        comma = text.find(",", pos)
        if comma < 0:
            break
        pos, fields = comma, {}
        while f := name.match(text, pos):
            value, pos = _value(text, f.end())
            fields[f[1].lower()] = _latex(value)
        authors = []
        for who in re.split(r"\s+and\s+", fields.get("author", "")):
            last, _, first = who.partition(",")
            authors.append(f"{first.strip()} {last.strip()}".strip())
        out.append({"title": fields.get("title", ""), "authors": "; ".join(a for a in authors if a), "year": fields.get("year"),
                    "venue": fields.get("journal") or fields.get("booktitle") or "", "doi": fields.get("doi"),
                    "abstract": fields.get("abstract", ""), "volume": kind == "proceedings"})
    return out


def _ris(text: str) -> list[dict]:
    out, record_, tag = [], {}, None
    for line in text.splitlines():
        if m := re.match(r"([A-Z][A-Z0-9])  -(?: (.*))?$", line):
            tag = m[1]
            if tag == "ER":
                get = lambda *tags: next((record_[t][0] for t in tags if record_.get(t)), "")  # noqa: E731
                authors = []
                for who in record_.get("AU", []) or record_.get("A1", []):
                    last, _, first = who.partition(",")
                    authors.append(f"{first.strip()} {last.strip()}".strip())
                out.append({"title": get("TI", "T1"), "authors": "; ".join(authors), "year": get("PY", "Y1", "DA"),
                            "venue": get("T2", "JO", "JF", "BT"), "doi": get("DO"), "abstract": get("AB", "N2")})
                record_, tag = {}, None
            else:
                record_.setdefault(tag, []).append((m[2] or "").strip())
        elif tag and line.strip() and record_.get(tag):
            record_[tag][-1] += " " + line.strip()
    return out


def _csv(text: str) -> list[dict]:
    rows = csv.DictReader(io.StringIO(text))
    head = rows.fieldnames or []
    if not {"Document Title", "Title"} & set(head):
        raise ValueError(f"CSV without a title column (columns: {', '.join(head)[:200]})")
    get = lambda row, *names: next((row[n].strip() for n in names if row.get(n)), "")  # noqa: E731
    return [{"title": get(r, "Document Title", "Title"), "authors": get(r, "Authors"), "year": get(r, "Publication Year", "Year"),
             "venue": get(r, "Publication Title", "Source title"), "doi": get(r, "DOI"), "abstract": get(r, "Abstract")} for r in rows]


def parse(content: bytes, source: str) -> list[dict]:
    """Items of one export file (BibTeX, RIS or CSV, recognized by the content). Entries without a title are left out."""
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = content.decode("latin-1")
    if re.search(r"(?m)^TY  - ", text):
        found = _ris(text)
    elif re.search(r"(?m)^\s*@\s*\w+\s*\{", text):
        found = _bibtex(text)
    elif re.search(r"<(rdf:RDF|rss|feed)[\s>]", text[:2000]):
        raise ValueError("this is the RSS feed of the search, which has no abstracts and few authors; export the citations instead "
                         "(ACM: select the results, Export Citations, BibTeX)")
    elif text.lstrip().startswith("<"):
        raise ValueError("this is a web page, not an export of results")
    else:
        found = _csv(text)
    out = []
    for it in found:
        year = re.search(r"\b(1[89]\d\d|20\d\d)\b", str(it["year"] or ""))
        if norm_title(it["title"]):
            out.append(it | {"year": int(year[1]) if year else None, "doi": it["doi"] or None, "arxiv_id": None, "source": source})
    if not out:
        raise ValueError("no entry with a title was found")
    return out


def _unique(items: list[dict]) -> list[dict]:
    """The same entry exported twice (overlapping pages) counts once."""
    seen: dict[tuple, dict] = {}
    for it in items:
        seen.setdefault((norm_doi(it["doi"]), norm_title(it["title"]), it["year"]), it)
    return list(seen.values())


def read(paths: list[Path], source: str) -> tuple[list[dict], list[tuple[Path, bytes]], list[str]]:
    """(items, files read, problems). A file that cannot be read is reported and does not count."""
    items, used, problems, seen = [], [], [], set()
    for path in files_in(paths):
        content = b""
        try:
            content = path.read_bytes()
            sha = hashlib.sha256(content).hexdigest()
            if sha in seen:
                continue
            found = parse(content, source)
        except (OSError, ValueError, csv.Error) as e:
            art = obs.capture("manual-export", {path.name: content[:200_000]}) if content else ""
            obs.error("study.manual.read", e, source=source, file=str(path), artifact=str(art))
            problems.append(f"{path.name}: {e}" + (f" [artifacts: {art}]" if art else ""))
            continue
        seen.add(sha)
        items += found
        used.append((path, content))
    return _unique(items), used, problems


# ---------------------------------------------------------------- study

def articles(items: list[dict]) -> list[dict]:
    """Without the entries for whole proceedings volumes (@proceedings: the book of a conference, not a study). They count
    in the comparison with the total of the website, and are not imported."""
    return [it for it in items if not it.get("volume")]

def save(con, study: str, p, q, items: list[dict], files: list[tuple[Path, bytes]], total: int, opened=None) -> int:
    """Records one manual search as a run of the query: files, records, hits. `total` is what the website showed. `opened`:
    (records, description) of the same publisher's works in the open databases, which come first. Returns new records."""
    kept = articles(items)
    volumes = len(items) - len(kept)
    kept = kept[:p.pilot] if p.pilot else kept
    with record.collect_responses() as got:
        for path, content in files:
            reply = SimpleNamespace(content=content, headers={"content-type": "text/plain"}, status_code=200)
            record.response(q.source, "FILE", path.name, {"original_sha256": hashlib.sha256(content).hexdigest()}, None, reply)
    found, info = opened or ([], None)
    note = ({"volumes": volumes} if volumes else {}) | ({"open": info} if info else {})
    ids: list[int] = []
    new, _ = add_candidates(con, found + kept, ids)
    run = con.execute("INSERT INTO query_runs(study,source,query,total,retrieved,complete,pilot,responses,note) VALUES(?,?,?,?,?,1,?,?,?)",
                      (study, q.source, q.query, total + (info["total"] if info else 0), len(found) + len(kept), p.pilot,
                       record.dumped(got + (info["responses"] if info else [])), json.dumps(note) if note else None)).lastrowid
    con.executemany("INSERT OR IGNORE INTO hits(run_id,candidate_id) VALUES(?,?)", [(run, i) for i in ids])
    con.commit()
    obs.event("manual_search_imported", source=q.source, total=total, retrieved=len(kept), files=len(files), new=new)
    return new


def recorded(root: Path, source: str, ids: list[str], pilot: int = 0) -> list[dict]:
    """The items of a recorded manual search, parsed again from the saved files (replay)."""
    saved = {x["id"]: x for x in record.read_lines(record.responses_path(root))}
    items = []
    for i in ids:
        if i not in saved:
            raise record.ReplayMiss(f"export file {i} is not in the record")
        items += parse(gzip.decompress(record.body_path(root, saved[i]["sha256"]).read_bytes()), source)
    items = articles(_unique(items))
    return items[:pilot] if pilot else items


def limitations(con, study: str, queries: list) -> list[str]:
    """Declared in every report: limits of publisher API, HTML-scraped and manually imported searches."""
    out = []
    for q in queries:
        if q.source == "semanticscholar":
            r = con.execute("SELECT ts, retrieved FROM query_runs WHERE study=? AND source=? AND query=? AND complete=1 "
                            "ORDER BY id DESC LIMIT 1", (study, q.source, q.query)).fetchone()
            if r:
                out.append(f"- Semantic Scholar was searched through its bulk search ({r['ts'][:10]}; {r['retrieved']} records): it matches "
                           "title and abstract with English stemming, reports only an approximate total (every page was followed to the "
                           "end) and lacks the abstract of part of the records.")
            continue
        if q.source not in NAMES:
            continue
        r = con.execute("SELECT * FROM query_runs WHERE study=? AND source=? AND query=? AND complete=1 ORDER BY id DESC LIMIT 1",
                        (study, q.source, q.query)).fetchone()
        if not r:
            continue
        opened = json.loads(r["note"] or "{}").get("open")
        total, retrieved = r["total"], r["retrieved"]
        if opened:  # the numbers below are those of the publisher's own search
            total, retrieved = total - opened["total"], retrieved - opened["found"]
            used = " and ".join(DATABASE_NAMES[d] for d in opened["databases"])
            out.append(f"- The works of {NAMES[q.source]} could not be looked for in {used} before its own search: {opened['failed']}"
                       if opened.get("failed") else
                       f"- Before its own search, works with the DOI prefixes of {NAMES[q.source]} were looked for in {used} "
                       f"({opened['found']} records, which may repeat those of that search).")
        if method(r) == "api":
            out.append(f"- {NAMES[q.source]} was searched through its Metadata API ({r['ts'][:10]}). Study packages leave those "
                       "responses out (IEEE API terms), so a replay from a package cannot check this search.")
            continue
        if method(r) == "other_db":
            used = " and ".join(DATABASE_NAMES[d] for d in json.loads(r["note"])["databases"])
            out.append(f"- **{NAMES[q.source]} was not searched.** Works with its DOI prefixes ({', '.join(PREFIXES[q.source])}) were "
                       f"looked for in {used} ({r['ts'][:10]}; {r['retrieved']} records, which may repeat between them). Their coverage "
                       "and search fields differ from the publisher's: this does not replace a search of the database.")
            continue
        if method(r) == "html_scrape":
            out.append(f"- {NAMES[q.source]} search results were collected automatically from its HTML search pages ({r['ts'][:10]}; "
                       f"{retrieved} records). Publisher pages can change, and the search-page responses are left out of study packages; "
                       "a replay from a package cannot check this search. Search cards may omit abstracts or author details.")
            continue
        volumes = json.loads(r["note"]).get("volumes", 0) if r["note"] else 0
        gap = (f" {volumes} entries for whole proceedings volumes (not studies) were left out." if volumes else "") + (
            f" The count shown by the website and the entries in the files differ ({total} and {retrieved + volumes})."
            if total != retrieved + volumes and not r["pilot"] else "")
        out.append(f"- {NAMES[q.source]} was searched by a person on its website; the exported results were imported on {r['ts'][:10]} "
                   f"({retrieved} records; the files are kept in the study record). The tool cannot verify the query and filters "
                   f"used on the website, and cannot repeat this search by itself.{gap}")
    return out
