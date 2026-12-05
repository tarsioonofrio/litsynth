"""prisma.md/.html: support for reporting by the PRISMA 2020 and PRISMA-S checklists, filled in with what is recorded.

Only states what the database shows; what the tool does not know is marked for the authors. It is not a compliance statement.

Item text reproduced from (CC BY 4.0 license):
- Page MJ et al. The PRISMA 2020 statement. BMJ 2021;372:n71. doi:10.1136/bmj.n71
- Rethlefsen ML et al. PRISMA-S. Syst Rev 2021;10:39. doi:10.1186/s13643-020-01542-z
"""
import json
from pathlib import Path

from .. import report_html
from . import answers, charts
from .evidence import esc, link
from .protocol import NO_HUMAN, Protocol, folder
from .screen import included
from . import manual, ranked
from .select import rule_text
from .search import runs
from .snowball import served

AUTHORS = "**Authors:** not recorded by the tool."
PLATFORM = {"scopus": "Scopus, searched through the Elsevier Scopus Search API", "openalex": "OpenAlex, searched through the OpenAlex API",
            "arxiv": "arXiv, searched through the arXiv API", "dblp": "DBLP, searched through its publication search API",
            "google_scholar-hand": "Google Scholar, searched by a person and imported from BibTeX exports",
            "semanticscholar": "Semantic Scholar, through its Academic Graph API",
            "crossref": "Crossref, searched through its REST API (relevance ranking; the boolean query applied by the tool)",
            "mdpi": "MDPI publications, searched through the Crossref REST API restricted to the DOI prefix 10.3390",
            "ieee": "IEEE Xplore, search results collected automatically from its HTML pages",
            "ieee-api": "IEEE Xplore, searched through the IEEE Xplore Metadata API",
            "ieee-hand": "IEEE Xplore, searched by a person on the website; the exported results were imported into the tool",
            "acm": "ACM Digital Library, search results collected automatically from its HTML pages",
            "acm-hand": "ACM Digital Library, searched by a person on the website; the exported results were imported into the tool"}

ITEMS_2020 = [
    ("1", "Title", "Identify the report as a systematic review."),
    ("2", "Abstract", "See the PRISMA 2020 for Abstracts checklist."),
    ("3", "Rationale", "Describe the rationale for the review in the context of existing knowledge."),
    ("4", "Objectives", "Provide an explicit statement of the objective(s) or question(s) the review addresses."),
    ("5", "Eligibility criteria", "Specify the inclusion and exclusion criteria for the review and how studies were grouped for the syntheses."),
    ("6", "Information sources", "Specify all databases, registers, websites, organisations, reference lists and other sources searched or consulted to identify studies. Specify the date when each source was last searched or consulted."),
    ("7", "Search strategy", "Present the full search strategies for all databases, registers and websites, including any filters and limits used."),
    ("8", "Selection process", "Specify the methods used to decide whether a study met the inclusion criteria of the review, including how many reviewers screened each record and each report retrieved, whether they worked independently, and if applicable, details of automation tools used in the process."),
    ("9", "Data collection process", "Specify the methods used to collect data from reports, including how many reviewers collected data from each report, whether they worked independently, any processes for obtaining or confirming data from study investigators, and if applicable, details of automation tools used in the process."),
    ("10a", "Data items", "List and define all outcomes for which data were sought. Specify whether all results that were compatible with each outcome domain in each study were sought (e.g. for all measures, time points, analyses), and if not, the methods used to decide which results to collect."),
    ("10b", "Data items", "List and define all other variables for which data were sought (e.g. participant and intervention characteristics, funding sources). Describe any assumptions made about any missing or unclear information."),
    ("11", "Study risk of bias assessment", "Specify the methods used to assess risk of bias in the included studies, including details of the tool(s) used, how many reviewers assessed each study and whether they worked independently, and if applicable, details of automation tools used in the process."),
    ("12", "Effect measures", "Specify for each outcome the effect measure(s) (e.g. risk ratio, mean difference) used in the synthesis or presentation of results."),
    ("13a", "Synthesis methods", "Describe the processes used to decide which studies were eligible for each synthesis (e.g. tabulating the study intervention characteristics and comparing against the planned groups for each synthesis (item #5))."),
    ("13b", "Synthesis methods", "Describe any methods required to prepare the data for presentation or synthesis, such as handling of missing summary statistics, or data conversions."),
    ("13c", "Synthesis methods", "Describe any methods used to tabulate or visually display results of individual studies and syntheses."),
    ("13d", "Synthesis methods", "Describe any methods used to synthesize results and provide a rationale for the choice(s). If meta-analysis was performed, describe the model(s), method(s) to identify the presence and extent of statistical heterogeneity, and software package(s) used."),
    ("13e", "Synthesis methods", "Describe any methods used to explore possible causes of heterogeneity among study results (e.g. subgroup analysis, meta-regression)."),
    ("13f", "Synthesis methods", "Describe any sensitivity analyses conducted to assess robustness of the synthesized results."),
    ("14", "Reporting bias assessment", "Describe any methods used to assess risk of bias due to missing results in a synthesis (arising from reporting biases)."),
    ("15", "Certainty assessment", "Describe any methods used to assess certainty (or confidence) in the body of evidence for an outcome."),
    ("16a", "Study selection", "Describe the results of the search and selection process, from the number of records identified in the search to the number of studies included in the review, ideally using a flow diagram."),
    ("16b", "Study selection", "Cite studies that might appear to meet the inclusion criteria, but which were excluded, and explain why they were excluded."),
    ("17", "Study characteristics", "Cite each included study and present its characteristics."),
    ("18", "Risk of bias in studies", "Present assessments of risk of bias for each included study."),
    ("19", "Results of individual studies", "For all outcomes, present, for each study: (a) summary statistics for each group (where appropriate) and (b) an effect estimate and its precision (e.g. confidence/credible interval), ideally using structured tables or plots."),
    ("20a", "Results of syntheses", "For each synthesis, briefly summarise the characteristics and risk of bias among contributing studies."),
    ("20b", "Results of syntheses", "Present results of all statistical syntheses conducted. If meta-analysis was done, present for each the summary estimate and its precision (e.g. confidence/credible interval) and measures of statistical heterogeneity. If comparing groups, describe the direction of the effect."),
    ("20c", "Results of syntheses", "Present results of all investigations of possible causes of heterogeneity among study results."),
    ("20d", "Results of syntheses", "Present results of all sensitivity analyses conducted to assess the robustness of the synthesized results."),
    ("21", "Reporting biases", "Present assessments of risk of bias due to missing results (arising from reporting biases) for each synthesis assessed."),
    ("22", "Certainty of evidence", "Present assessments of certainty (or confidence) in the body of evidence for each outcome assessed."),
    ("23a", "Discussion", "Provide a general interpretation of the results in the context of other evidence."),
    ("23b", "Discussion", "Discuss any limitations of the evidence included in the review."),
    ("23c", "Discussion", "Discuss any limitations of the review processes used."),
    ("23d", "Discussion", "Discuss implications of the results for practice, policy, and future research."),
    ("24a", "Registration and protocol", "Provide registration information for the review, including register name and registration number, or state that the review was not registered."),
    ("24b", "Registration and protocol", "Indicate where the review protocol can be accessed, or state that a protocol was not prepared."),
    ("24c", "Registration and protocol", "Describe and explain any amendments to information provided at registration or in the protocol."),
    ("25", "Support", "Describe sources of financial or non-financial support for the review, and the role of the funders or sponsors in the review."),
    ("26", "Competing interests", "Declare any competing interests of review authors."),
    ("27", "Availability of data, code and other materials", "Report which of the following are publicly available and where they can be found: template data collection forms; data extracted from included studies; data used for all analyses; analytic code; any other materials used in the review."),
]

ITEMS_S = [
    ("1", "Database name", "Name each individual database searched, stating the platform for each."),
    ("2", "Multi-database searching", "If databases were searched simultaneously on a single platform, state the name of the platform, listing all of the databases searched."),
    ("3", "Study registries", "List any study registries searched."),
    ("4", "Online resources and browsing", "Describe any online or print source purposefully searched or browsed (e.g., tables of contents, print conference proceedings, web sites), and how this was done."),
    ("5", "Citation searching", "Indicate whether cited references or citing references were examined, and describe any methods used for locating cited/citing references (e.g., browsing reference lists, using a citation index, setting up email alerts for references citing included studies)."),
    ("6", "Contacts", "Indicate whether additional studies or data were sought by contacting authors, experts, manufacturers, or others."),
    ("7", "Other methods", "Describe any additional information sources or search methods used."),
    ("8", "Full search strategies", "Include the search strategies for each database and information source, copied and pasted exactly as run."),
    ("9", "Limits and restrictions", "Specify that no limits were used, or describe any limits or restrictions applied to a search (e.g., date or time period, language, study design) and provide justification for their use."),
    ("10", "Search filters", "Indicate whether published search filters were used (as originally designed or modified), and if so, cite the filter(s) used."),
    ("11", "Prior work", "Indicate when search strategies from other literature reviews were adapted or reused for a substantive part or all of the search, citing the previous review(s)."),
    ("12", "Updates", "Report the methods used to update the search(es) (e.g., rerunning searches, email alerts)."),
    ("13", "Dates of searches", "For each search strategy, provide the date when the last search occurred."),
    ("14", "Peer review", "Describe any search peer review process."),
    ("15", "Total records", "Document the total number of records identified from each database and other information sources."),
    ("16", "Deduplication", "Describe the processes and any software used to deduplicate records from multiple database searches and other information sources."),
]


def _join(items) -> str:
    return "; ".join(items) or "none recorded"


def _search_items(con, study: str, p: Protocol, n: dict) -> dict[str, str]:
    done = runs(con, study, p)
    dbs = sorted({q.source for q in p.queries})
    hand = {r["source"] for r in done if manual.was_manual(r)}
    api = {r["source"] for r in done if manual.method(r) == "api"}
    elsewhere = {r["source"]: json.loads(r["note"])["databases"] for r in done if manual.method(r) == "other_db"}
    also = {r["source"]: o["databases"] for r in done if (o := json.loads(r["note"] or "{}").get("open")) and not o.get("failed")}
    snow = served(con, study) if "snowballing" in p.methods else []
    snow_sources = sorted({s for r in snow for s in r["sources"]})
    last = [f"{r['source']}: {r['ts'][:10]} (UTC), {r['retrieved']} of {r['total']} records" for r in done]
    dates = [r[0][:10] for r in con.execute("SELECT ts FROM snow_runs WHERE study=? AND parent_id IS NOT NULL AND complete=1 "
                                            "ORDER BY ts", (study,))]
    repeated = con.execute("SELECT count(*) FROM (SELECT source, query FROM query_runs WHERE study=? AND complete=1 "
                           "GROUP BY source, query HAVING count(*) > 1)", (study,)).fetchone()[0]
    limits = [f"publication years {p.year_from or 'any'} to {p.year_to or 'any'}, applied by the tool after retrieval"
              if p.year_from or p.year_to else "no year limit recorded in the protocol",
              f"a query returning more than {p.max_per_query} records stops the search instead of being truncated"]
    if set(dbs) & set(ranked.SOURCES):
        limits.append(f"Crossref and MDPI have no boolean search: for each query only the works ranked most relevant for each "
                      f"combination of its terms were examined (about {p.crossref_top} per query), and the tool applied the query "
                      "to title and abstract")
    if p.pilot:
        limits.insert(0, f"**PILOT RUN: only the first {p.pilot} results of each query were retrieved**")
    return {
        "1": _join(f"{manual.NAMES[d]} not searched: works with its DOI prefixes looked for in "
                   + " and ".join(manual.DATABASE_NAMES[x] for x in elsewhere[d]) if d in elsewhere
                   else PLATFORM.get(f"{d}-api" if d in api else f"{d}-hand" if d in hand else d, d)
                   + (f" (its DOI prefixes also looked for in {' and '.join(manual.DATABASE_NAMES[x] for x in also[d])})"
                      if d in also else "") for d in dbs) if dbs else "No database query in the protocol.",
        "2": "Each database was queried separately through its own interface; no multi-database platform was used by the tool.",
        "3": f"The tool searches no study registry. {AUTHORS}",
        "4": f"The tool does no browsing or hand searching. {AUTHORS}",
        "5": (f"Backward (cited) and forward (citing) snowballing, {len(snow)} expansions over {len({r['iteration'] for r in snow})} "
              f"iteration(s); lists from {', '.join(PLATFORM.get(s, s) for s in snow_sources) or 'no source'}. Source of each "
              "expansion: [flow.md](flow.md)." if snow else "No citation searching was recorded for the selection of studies."),
        "6": f"The tool contacts nobody. {AUTHORS}",
        "7": (f"Start set given in the protocol ({len(p.known_papers)}): " + _join(esc(k) for k in p.known_papers)
              if p.known_papers else "No start set or other method recorded."),
        "8": ("Copied exactly as sent, in the table below." + (" For the databases searched by hand, this is the string given to the "
              "person; the tool cannot check what was typed on the website." if hand else "")
              if p.queries else "No database query."),
        "9": "; ".join(limits) + f". Justification: {AUTHORS}",
        "10": f"The tool adds no search filter to the queries. State whether the queries include a published filter. {AUTHORS}",
        "11": AUTHORS,
        "12": (f"{repeated} queries were run more than once; the last complete run of each is used." if repeated
               else "No update of the searches is recorded."),
        "13": _join(last) + (f"; citation searching from {dates[0]} to {dates[-1]} (UTC)" if dates else ""),
        "14": f"No peer review of the search strategy is recorded (approving the protocol is not peer review). {AUTHORS}",
        "15": (_join(f"{s}: {v}" for s, v in sorted(n["identified"].items())) + f"; unique records from all sources: {n['unique']}, "
               f"of which {n['unique'] - n['from_databases']} did not come from the database queries"),
        "16": (f"By litsynth: records with the same DOI, arXiv identifier or Scopus EID, or the same normalised title in the same "
               f"year (or with the year missing), are merged. Duplicates among the database results: {n['duplicates']}."),
    }


def _human(samples: list[tuple[str, dict | None]], p: Protocol) -> str:
    """What was actually verified by a person."""
    if not p.human_check:
        return NO_HUMAN
    got = "; ".join(f"{name}: " + ("sample not completed" if not r else f"{r['errors']} disagreements in {r['n']} sampled items")
                    for name, r in samples)
    return f"Human verification by random sample, not independent double screening ({got})."


def _review_items(con, root: Path, study: str, p: Protocol, n: dict) -> dict[str, str]:
    t, f = n["phases"]["title"], n["phases"]["fulltext"]
    versions = con.execute("SELECT version, ts, reason FROM protocols WHERE study=? ORDER BY version", (study,)).fetchall()
    slr = "review" in p.methods
    human = _human([("title and abstract screening", t["sample"]), ("full-text screening", f["sample"])], p)
    third = "disagreements and unsure votes were decided by a third model"
    seconds = {r[0] for r in con.execute("SELECT 'screening' FROM decisions WHERE study=? AND role='B' UNION SELECT kind FROM "
                                         "answers WHERE study=? AND role='B'", (study, study))}
    alone = con.execute("SELECT count(*) FROM decisions WHERE study=? AND model='único'", (study,)).fetchone()[0]
    voting = (f"Two language models voted independently on each record (title and abstract) and on each retrieved full text; {third}"
              + (f"; {alone} decisions were taken by a single model, without a second assessor" if alone else "")
              if "screening" in seconds else
              "One language model decided on each record (title and abstract) and on each retrieved full text, without a second "
              "assessor or adjudication; records it was unsure about at title and abstract were carried forward")

    def checked(kind: str) -> str:
        from .slr import versions as form
        return _human([(kind, answers.result(con, study, kind, form(p)[kind], p))], p)

    if n["abstract_only"]:
        voting = voting.replace(" and on each retrieved full text", "") + "; full texts were not retrieved or assessed"
    chosen, phase = included(con, study, p)
    total = len(chosen)
    basis = " (selected by title and abstract only)" if total and phase == "title" else ""
    quality = con.execute("SELECT count(*) FROM answers WHERE study=? AND kind='quality'", (study,)).fetchone()[0]
    extraction = con.execute("SELECT count(*) FROM answers WHERE study=? AND kind='extraction'", (study,)).fetchone()[0]
    models = sorted({m for ph in (t, f) for m in ph["models"]})
    judges = [r[0] for r in con.execute("SELECT DISTINCT model FROM answers WHERE study=? AND kind=? AND role IN ('A','B') "
                                        "ORDER BY model", (study, "quality"))]
    extractors = [r[0] for r in con.execute("SELECT DISTINCT model FROM answers WHERE study=? AND kind=? ORDER BY model",
                                            (study, "extraction"))]
    out = {
        "1": (f"Check the title of the report. {AUTHORS}" if slr and p.human_check else
              f"Do not identify an unverified study, or one that is not a systematic review, as a systematic review. {AUTHORS}"),
        "4": _join(f"RQ{i}: {esc(q)}" for i, q in enumerate(p.research_questions, 1)),
        "5": ("Inclusion: " + _join(f"I{i}: {esc(x)}" for i, x in enumerate(p.inclusion, 1)) + ". Exclusion: "
              + _join(f"E{i}: {esc(x)}" for i, x in enumerate(p.exclusion, 1)) + f". Grouping for syntheses: {AUTHORS}"),
        "6": "See PRISMA-S items 1 to 7 and 13 below.",
        "7": "See PRISMA-S items 8 to 10 below.",
        "8": (f"{voting}. "
              f"Models: {_join(esc(m) for m in models)}. {human}"
              + (f" {esc(rule_text(p))}" if p.selection_limit else "") if models else "No screening recorded yet."),
        "13c": "Tables and figures generated by code from the recorded answers.",
        "16a": ("![PRISMA 2020 flow diagram](figures/prisma-flow.svg) — records: " + link(n["unique"], "records")
                + ", excluded by title and abstract: " + link(t["excluded"], "excluded-title") + ", excluded after full text: "
                + link(f["excluded"], "excluded-fulltext") + ", included: " + link(total, "included") + basis + "."),
        "16b": "Full texts were not retrieved or assessed: the mapping reads title and abstract." if n["abstract_only"] else (f"Excluded after full text, with criterion and reason: {link(f['excluded'], 'excluded-fulltext')} records; full texts "
                f"not retrieved: {link(f['not_retrieved'], 'not-retrieved')}. Which of them “appear to meet the criteria”: {AUTHORS}"),
        "17": f"Included studies{basis}: {link(total, 'included')}.",
        "24a": f"No registration is recorded. {AUTHORS}",
        "24b": f"Protocol approved before screening, in outputs/{study}/protocol.json and in the study package. Public location: {AUTHORS}",
        "24c": _join(f"v{r['version']} ({r['ts'][:10]}): {esc(r['reason'])}" for r in versions),
        "27": (f"`litsynth study package --study {study}` builds an archive with the database, the recorded database responses and "
               f"model calls, outputs and hashes. Whether and where it is public: {AUTHORS}"),
    }
    if slr:
        out["9"] = ((f"Data were extracted by one language model ({_join(map(esc, extractors))}); each value is kept as confirmed only "
                     f"if its quotation is located in the paper and a second model judges that the quotation supports it. No data "
                     f"were requested from study investigators by the tool. {checked('extraction')}") if extraction
                    else "Not performed yet.")
        out["10b"] = "Extraction form: " + _join(f"F{i}: {esc(x)}" for i, x in enumerate(p.extraction, 1)) \
                     + ". Fields not stated in a paper are recorded as “not reported”."
        out["11"] = ((f"Quality checklist (not a validated risk-of-bias instrument unless the authors say which): "
                      + _join(f"QA{i}: {esc(x)}" for i, x in enumerate(p.quality, 1))
                      + (f". Two language models assessed each study independently ({_join(map(esc, judges))}); disagreements were "
                         "not resolved: both answers are reported and scores count the lower one. " if "quality" in seconds else
                         f". One language model assessed each study ({_join(map(esc, judges))}); there was no second assessor. ")
                      + checked('quality'))
                     if quality else "Not performed yet.")
        out["13d"] = f"Narrative synthesis written and edited by language models; no meta-analysis. Rationale: {AUTHORS}"
        out["18"] = "Per study, in the quality table of [review.md](review.md) and in [evidence.md](evidence.md)."
        out["23c"] = f"The threats to validity section of [review.md](review.md) lists the limitations of the automated process. {AUTHORS}"
    return out


def _flow_figure(n: dict, included_now: int) -> str:
    t, f = n["phases"]["title"], n["phases"]["fulltext"]
    other = n["unique"] - n["from_databases"]
    main = [("Records identified", [*(f"{s}: {v}" for s, v in sorted(n["identified"].items())),
                                    *([f"other methods (new records): {other}"] if other else [])] or ["none"]),
            ("Records screened (title and abstract)", [f"n = {t['decided']}"]),
            ("Reports sought for retrieval", [f"n = {f['sought']}"]),
            ("Reports assessed for eligibility", [f"n = {f['decided']}"]),
            ("Studies included", [f"n = {included_now}"])]
    side = {0: ("Removed before screening", [f"duplicates: {n['duplicates']}", f"outside the year range: {n['outside_years']}"]),
            1: ("Records excluded", [f"n = {t['excluded']}",
                                     *([f"not prioritised (not read): {f['not_prioritised']}"] if f["not_prioritised"] else [])]),
            2: ("Reports not retrieved", [f"n = {f['not_retrieved']}"]),
            3: ("Reports excluded", ([f"{k}: {v}" for k, v in f["excluded_by_criterion"].items()] or [f"n = {f['excluded']}"])
                + ([f"not prioritised after reading: {f['not_prioritised_after_reading']}"] if f["not_prioritised_after_reading"] else []))}
    if n["abstract_only"]:  # nothing was retrieved: from the screening straight to the included ones
        main = [main[0], main[1], ("Studies included by title and abstract", [f"n = {included_now}", "full texts not sought"])]
        side = {0: side[0], 1: ("Records excluded", [f"n = {t['excluded']}", *([f"not prioritised: {t['not_prioritised']}"]
                                                     if t["not_prioritised"] else [])])}
    return charts.flow(main, side)


def build(con, root: Path, study: str, p: Protocol, n: dict) -> Path:
    """`n`: the numbers from flow.numbers."""
    out = folder(root, study)
    (out / "figures").mkdir(exist_ok=True)
    (out / "figures" / "prisma-flow.svg").write_text(_flow_figure(n, len(included(con, study, p)[0])))
    review, search = _review_items(con, root, study, p, n), _search_items(con, study, p, n)
    L = [f"# PRISMA reporting aid: {study}", "",
         "> Filled by litsynth from the study record. It is **not** a statement of compliance: check every line, and write the "
         "items marked “Authors”." + ("" if p.human_check else f" {NO_HUMAN}"), "",
         *([f"> **PILOT RUN:** only the first {p.pilot} results of each query were retrieved. Not a valid review.", ""] if p.pilot else []),
         *(["PRISMA 2020 is a guideline for systematic reviews; for a mapping study, consider whether a scoping-review extension fits "
            "better.", ""] if "review" not in p.methods else []),
         "## PRISMA 2020", "", "| Item | Topic | Checklist item | From the study record |", "|---|---|---|---|",
         *(f"| {i} | {topic} | {text} | {review.get(i, AUTHORS)} |" for i, topic, text in ITEMS_2020), "",
         "## PRISMA-S (search reporting)", "", "| Item | Topic | Checklist item | From the study record |", "|---|---|---|---|",
         *(f"| {i} | {topic} | {text} | {search[i]} |" for i, topic, text in ITEMS_S), ""]
    if p.queries:
        L += ["### Search strategies as run", ""]
        for q in p.queries:
            L += [f"**{q.source}**", "", "```text", q.query.replace("```", "'''"), "```", ""]
    L += ["## Sources of the checklists", "",
          "Item texts reproduced under CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/):", "",
          "- Page MJ, McKenzie JE, Bossuyt PM, et al. The PRISMA 2020 statement: an updated guideline for reporting systematic "
          "reviews. BMJ 2021;372:n71. doi:10.1136/bmj.n71",
          "- Rethlefsen ML, Kirtley S, Waffenschmidt S, et al. PRISMA-S: an extension to the PRISMA Statement for Reporting Literature "
          "Searches in Systematic Reviews. Syst Rev 2021;10:39. doi:10.1186/s13643-020-01542-z", ""]
    path = out / "prisma.md"
    path.write_text("\n".join(L))
    report_html.write(path)
    return path
