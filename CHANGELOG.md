# Versions

To see what is installed: `lit-review --version`. To update: `lit-review update`.

## Unreleased

- The chat says when a new version is available; **`/update`** installs it and reopens the chat.
- **Time of each step:** progress lines show the time elapsed and an estimate of the time left, recalculated at every notice; the program also says what the same step took in earlier runs (issue #4).
- **Exclusions and the search** (issue #3): when a new exclusion leaves the search queries unchanged, the plan says so (the exclusion criterion only acts at screening); the Advisor is told to put an excluded sense of a term into the queries with the database's `NOT`; the plan summary lists the words the queries keep out of the search.
- The Advisor sees the themes of the overview and uses them in plan revisions; it also gets today's date and can look things up in the collection with `/study find`, `/study sources` and `/study themes` (code only, no article text).
- The Advisor can propose the listed steps you ask for (`/auto`, search, screen, fetch, find...); nothing runs until you confirm, and steps that use model quota say so.
- `litsynth debug` now includes the protocol versions (criteria and queries), the searches run, the screening counts and the titles included at title and abstract.

- Manual import: whole proceedings volumes (`@proceedings`) are left out and declared; an RSS feed is refused with an explanation.
- **IEEE Xplore through its API** when `IEEE_API_KEY` is set (otherwise by hand on the website; also offered when the API refuses). Read IEEE's API terms. Study packages leave the raw IEEE responses out.
- Fixed: the plan screen did not list the Crossref and MDPI queries.
- **Crossref and MDPI as databases, on request** (no key; MDPI through Crossref). Crossref has no boolean search: one search per combination of terms, the most relevant works are examined (`crossref_top`) and the query is applied by the program to title and abstract; the reports declare that it is not exhaustive.
- **IEEE Xplore and ACM Digital Library as databases, without an API:** the program gives the search link, you export the results (BibTeX, RIS or CSV) and it imports, deduplicates and records them (`/auto` or `study import`). Ask for them in the research description, or `/study set queries.+ ieee`. The program does not access these sites.
- **The whole program is now in English** (screen, reports, prompts, files and result messages). The Portuguese words you already
  typed (`anos`, `alcance`, `leitura`, `refazer`, `s`/`n`...) are still accepted, and the Advisor answers in the language you write
  in. Some names changed: `missing_pdfs.csv`, `WARN`/`FAIL` in `doctor`, `weight 0.8` in the priority selection. `study replay` of
  studies made before this version may show some items as different or not verifiable, because texts and prompts changed.
- macOS: the browser installed by the setup is found and opens a window, copying in the chat uses `pbcopy`, and the installation
  resolves on Apple Silicon and Intel (Python limited to 3.11–3.13; PyMuPDF 1.x on Intel).
- Plain `litsynth` guides the first run step by step (model programs and logins, database keys, browser, search model, project).
- README with a quick start, animations of the terminal and of a report, and what is traceable and replicable.
- arXiv: 3 s interval also between processes, retry with a wait when it refuses (403/429/503), and `ARXIV_CONTACT` in the User-Agent.
- `/auto` no longer drops a database because of an access or quota error: it pauses without changing the protocol.
- The Advisor now sees the output of the diagnostic commands you ran (`/doctor`, `/status`, `/show`, `/study show|quota|count|resolve|select|set`...), without secrets and limited to 8 thousand characters.
- Before the mapping, `/auto` asks the size of its base (all accepted, or only those selected for the review, with the numbers for each); before the review, the size of its base (priority cut). With both methods, the number at the mapping stop no longer affects the review.
- PDF download: what already failed is not tried again in the same run or the next (`study fetch --force` repeats); a publisher (DOI prefix) with 5 failures in a row and no PDF is set aside for the round; the missing ones go to `outputs/<study>/pdfs_faltando.csv` (title, DOI, link and file name for `inbox/`).
- Changing the question, research questions, inclusion or exclusion discards the screening: the plan approval screen shows what changed and how many decisions are lost, asks for "refazer" to confirm and offers `r` (go back to the approved one); `study revert` does the same. The Advisor now warns about this and proposes ways that preserve the screening, and the plain-words plan adjustment no longer rewrites the criteria after screening.
- Mapping reading accepts `completo`.
- arXiv preprints now take the venue, year and DOI of the published version (OpenAlex, in batches), and the arXiv ID is kept only to find
  the PDF. In a new study this happens before title screening; in a study in progress, `study resolve` does the swap and shows how many
  records change year, enter or leave the range and already exist in the base with the same DOI. arXiv also now brings the DOI that the
  authors report. `study resolve --merge` merges the preprint and the published version that were already in the base as two records
  (the one with more recorded work stays; the other leaves the studies without being deleted).
- Before starting the mapping, `/auto` asks how to read the articles (`t` full text, `e` only excerpts chosen by
  embeddings, `r` only title and abstract) and shows the consumption of each mode side by side. New `study set leitura trechos`; the answers of
  each mode are kept apart and the report declares which one was used.
- New project with Claude and Codex, without OpenCode: Advisor `claude:sonnet`, Candidate `codex:gpt-6-luna@high` and Reviewer
  `claude:haiku` (before, Haiku wrote and Luna reviewed).
- The mapping can have its own scope (`study set alcance todos`) and classify only by title and abstract
  (`study set leitura resumo`); new `study mapcheck` compares the two readings per facet.
- Overview of each part of the survey (`study explore`, `/open panorama`) with tables, interactive charts and a topic map, and
  a stop in `/auto` after the search, the screening, the snowballing and the mapping to decide where to go next.
- In the overview, a citation network of the whole survey: interactive graph, citations between topics, most cited outside the selection and
  works the search did not bring.
- New `/ask` (`litsynth ask`): questions about the included articles, answered by the Candidate with the Advisor's guidance, from
  passages retrieved by embeddings, with literal quotes checked by the code and `--check` for the Reviewer.
- Interactive reports: in the citation graph, references on hover, a panel with who cites and what is cited, zoom,
  drag, search and full screen; in the mapping charts, the studies of each bar or bubble with the checked excerpt; citations
  with the reference on hover, a menu between reports, current section in the table of contents and tables with sorting and filter.
- New `/open` (`litsynth open`): opens the report in the browser, redoing outdated HTML.
- A formatting-only change to the HTML no longer creates a version in `versions/`.
- The quota pause now also applies to Codex (at the window limit and on refusal) and to OpenCode Go (on refusal, with a
  retry every 15 minutes). A limit that does not return within the 5 h window stops the step, instead of marking items as failed.
- `study html` no longer redoes the old `slr.html` when `review.md` already exists, and says which is the current review.
- Adjustments requested in the reorganization are now applied passage by passage, and draft-like language ("the notes",
  "the supplied material") is rewritten at the end, without changing numbers or citations.
- Fixes the writing that duplicated sections (and could copy a truncated table row) when the reorganization asked for new
  text: rewrites of the section itself are now left out, with a warning, and the context is no longer cut in the middle of a line.
- Reports in the electronic-journal format: side table of contents, numbered tables and figures, ranged citations, references
  in numeric style with search links and long tables in supplementary material.
- HTML reports that look like an article: citations linked to references, clickable DOI and arXiv, internal codes
  ("P21") replaced by the reference number and A4 printing. New `study html` redoes the HTML without calling models.
- AGPL-3.0-or-later license.
- Repository renamed to `litsynth` and opened; the history was rewritten to remove PDF articles versioned by mistake.
  Old clones need to be redone.
- No-reviewer option (`reviewer = "none"`), offered when creating the project if only one model program is ready: one
  assessment per article, quotes checked by the Advisor and the absence of a second assessor declared in the reports.
- Those who have only Codex now use `gpt-6.1-terra@high` as Advisor (Candidate and Reviewer stay on `gpt-6-luna`).
- Several commands pasted into the chat run one per line, stopping at the first error and before approving newly proposed facets.
- The review is now called `review`: method `review`, command `study review` and files `review.md/.html`. `slr` is still
  accepted, and old studies keep `slr.html` until the review is written again.
- **The tool is now called litsynth** (command `litsynth`; files `litsynth.toml`, `litsynth.db`,
  `~/.config/litsynth/env`; `LITSYNTH_*` variables). Projects, credentials, downloaded models and variables under the `lit-review` name
  are still read, with nothing renamed. If you had already installed it: after updating, in the clone folder,
  `uv tool uninstall lit-review && uv tool install --editable .`.
- `study set` edits any field of `protocol.json` and `facets.json`, with validation, version and reason; the Advisor can
  propose the change in the chat, which shows the before and after and asks for confirmation.
- Circular citation graph: the most cited at the center, one ring per number of citations; the figure adjusts to the page width.
- The stop with an estimate now also applies before the title and full-text screenings, shows the consumption for other
  numbers of articles and accepts a number to limit how many go on (priority selection).
- The estimates (`study quota` and the stop before each stage) now say how much of the 5-hour window each subscription
  should consume (Claude, Codex and OpenCode Go), with what was already used where it can be queried without spending tokens.
- Before starting the database search, each snowballing round, the mapping and the review, `/auto` shows the estimated consumption and
  waits for Enter, also in autonomous mode.
- Single `report.html` report, with separate sections for database search, snowballing, mapping and review.
- `study quota [N ...]`: estimates the Claude quota still needed for different numbers of studies (5 h windows, pauses and
  weeks). The estimate also appears at the volume stop and in the priority selection.
- Claude quota: on reaching 80% of the 5-hour window (`[quota] five_hour` in `lit-review.toml`), calls wait for the
  renewal and continue by themselves; if the window runs out midway, the call is repeated later. With the weekly quota exhausted, the step
  stops with the renewal date.
- With only Claude, the default Reviewer is now `claude:haiku`, the same model as the Candidate: it spends less quota and loses
  the independence between the two (the program warns).
- Quality without an Advisor tie-break: when the two assessors disagree, the report says so (summary, table with both
  answers and limitations) and the score counts the lower one. Tie-breaks made earlier are replaced by the same rule, at no cost.
- A model switch goes into the history, with the reason, and appears in the reports' limitations. `study replay` uses the models
  that actually answered (and those from when the report was written), not those in the current file.
- `study set` changes years, volume limit, studies in detail and selection size. In the chat, the Advisor proposes the command and the
  program only executes it if you confirm.
- `/status` and the chat Advisor now see the `/auto` study (records, included by phase, next step); before they
  saw only the old flow and said there was no plan.
- The chat Advisor receives what each command does and the `/study` actions, to guide with the right command (it does not execute).
- Priority selection (`m` at the volume stop, or `study select`): scores from title and abstract, order and cut by a
  declared rule (with metadata and Semantic Scholar citations), quantity recommended by the Advisor and decided by you, with forced entry
  and exit. The reports separate "not prioritized" from excluded and declare the review as non-exhaustive.
- Writing: the Advisor no longer writes. It reads the cards and the Candidate's doubts and guides, then reads the whole document and asks for
  changes to the text and the structure, which the Candidate applies; the fixes requested by the Reviewer are also the Candidate's.
- The search of the old flow (`/run`) sends the OpenAlex key; an access refusal or exhausted quota says how to configure it.
  The `.env` template (project and `.env.example`) lists the current keys, and `doctor` checks the OpenAlex one.
- README: how to get the Scopus, Semantic Scholar and OpenAlex keys, for the person and for the agent.
- Protocol fixes (such as a database dropped for failure) appear in the limitations of the SLR, the mapping and the flow.
- With more than 200 articles, `/auto` stops before the expensive stages: it shows the volume per year and the calls still needed, and allows
  continuing, cutting by year or narrowing the criteria. The change is declared in the SLR report.
- Before writing an SLR with more than 30 studies, the Advisor recommends how many to discuss in detail and you decide; the rest
  (with the lowest quality score) stay in the tables.
- Reading cards are requested 4 at a time, and the Advisor's final pass is skipped, with a warning, if the document is too large.
- Database responses saved with date and SHA-256 (`record/`), linked to each search and expansion; embeddings and hash of the extracted
  text too; the study package now includes them, with the library versions.
- `study replay`: redoes the study from the record, without databases or models, and compares it with the results.
- `study stability`: repeats a sample with the models and measures how much the answers change.
- `evidence.html`: the numbers in the reports open the articles, decisions and quotes behind them.
- `prisma.html`: support for reporting by PRISMA 2020 and PRISMA-S, with a flow diagram.
- Traceability: every model call is kept in `record/calls.jsonl` (prompts, response, model and versions); decisions and
  answers point to it; what is redone stays in the `history` table and previous reports in `versions/`.
- The mapping repeats the answers to the questions when the data do not change (`study map --force` asks for new ones).
- `study package`: archivable zip of the study with manifest and SHA-256.
- HTML reports (single file, embedded figures, no scripts); the Markdown stays beside them.
- Citation graph among the included in the mapping and the SLR, and `study graph`: figure, GraphML, CSV, most cited and
  outside works cited by several included ones.
- Snowballing with Scopus as the primary source (if there is a key); Semantic Scholar and OpenAlex as alternatives. The flow
  (`flow.md`) shows the source of each expansion.
- `/auto` infers from the text the collection (databases, snowballing) and the analysis (mapping, systematic review), recognizes your
  search string and shows everything, marking what you asked for and what is a suggestion, for confirmation.
- `/auto` asks for a single text: articles cited in it (title, DOI or arXiv) are recognized and enter screening in any method.
- `/auto` works as an automatic research: few questions, confirms the plan and delivers the report, without article-by-article
  checking; the report declares that there was no human verification. Sample checking is optional (`c` on the plan).

## 0.3.0
- Simpler use: `lit-review` alone prepares and opens everything; plan summarized in Portuguese, adjusted by writing what you want to
  change; numbered steps; `/help` shows only the essentials (`/help tudo` brings the manual flow).
- Full-screen chat: formatted Markdown (bold, tables, code), history with scrolling and search, copy of the last answer.
  The plain-text chat is still at `lit-review chat --plain`. Selecting with the mouse copies.
- `/auto`: transient failures are retried by themselves; for the others, the Advisor proposes fixes that you only choose.

## 0.2.0
- Studies with a method (mapping, systematic review, snowballing), driven by `/auto`; manual flow kept.
- Long review in English with three roles; hosted models per role; arXiv HTML.
- Embedded embeddings by default (no server).
- Installation: `lit-review setup`, model choice according to the logged-in programs, diagnostics with the fix, `update`.
- Before approving the protocol: estimated size of the work and pilot mode.
- `/read` puts a file you choose into the conversation.
