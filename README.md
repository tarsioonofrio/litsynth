# litsynth

**Traceable and replicable literature reviews with AI models.**

You say what you want to research; litsynth proposes a plan (questions, criteria, database queries) and you approve it. It
then searches the databases, screens, downloads, classifies and writes the reports. Every step is recorded, so that each number
can be traced to its articles and the study can be checked again later.

The databases are Scopus, OpenAlex, arXiv and Semantic Scholar. On request it also searches DBLP through its publication API, Crossref and MDPI,
searches IEEE Xplore (by API with a key) and the ACM Digital Library, looking in the open databases first; their websites are
read automatically only if you ask. Results that you export from IEEE Xplore, ACM or Google Scholar can be imported too.

**Light on resources:** one subscription is enough (the project then has two agents), a mapping reads only titles and abstracts by
default and downloads no PDF, and the model that does the bulk of the reading can come from [an API with a free
tier](#a-model-from-an-api-free-tiers-included).

![Terminal: a research question typed in /auto turns into a plan to approve](docs/images/terminal.gif)

![HTML report: tables, interactive charts and the citation graph of the included studies](docs/images/report.gif)

<sub>Real screens of the program and of a report of a real study; in the terminal animation the plan and the result counts of that
study are replayed, without calling the models.</sub>

## Quick start

On Linux or macOS, with `git` and `curl` (on Windows, inside WSL):

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh        # installs uv; then open a new terminal
git clone https://github.com/tarsioonofrio/litsynth.git
cd litsynth && uv tool install --editable .
litsynth
```

**You do not need to read the rest before starting:** the first time, `litsynth` guides you step by step (AI model programs
and logins, database keys, browser, search model), creates your project folder and opens the chat, which asks what you want
to review. You need at least one subscription among Claude, ChatGPT and OpenCode Go; with only one, the project has two
agents and you are asked whether you want a third; with more, an independent model reviews the work. On a Mac, if `git` is
missing, macOS offers to install it the first time you type the command. It does not run natively on Windows; WSL should
work but was not tested (see [Installation](#installation)).

## Traceable and replicable

- **Everything is recorded:** queries, database responses (with date and SHA-256), candidates, decisions with reasons and quotes,
  every model call with prompt, answer, model and version, and each version of the reports.
- **Numbers lead to articles:** counts in the reports are links to the studies behind them; quotes are checked by the code against
  the text of the article.
- **Replay:** `study replay` rebuilds the records, decisions and reports from what was saved, without querying databases or models,
  and says what came out the same, different or not verifiable.
- **Archive:** `study package` produces a zip with database, records, outputs and `SHA256SUMS`, to deposit with the paper.
- **Limits, stated:** language models are not deterministic and databases change, so running a study again may give different
  results (`study stability` measures how much). Without human verification, every report says so and does not present itself as a
  systematic review.

## Installation

These steps take you from a bare machine to the first study. They are written for a person to follow; if an agent (Claude Code,
for example) is going to install it, it must also read [Instructions for the agent](#instructions-for-the-agent), at the end.

**Tested on:** Linux (Rocky 8.10), `uv` 0.11, Claude Code 2.1, Codex CLI 0.169, OpenCode 2.0. Other Linux distributions should
work.

**macOS:** the installation, the tests, the browser, the clipboard, the built-in search model and the guided first run were
checked on GitHub's Mac machines (macOS 26 on Apple Silicon and macOS 15 on Intel, 04/12/2026). Nobody has used it day to day on
a Mac yet, and it was not run there with the model programs logged in.

**Containers:** see [Running in a container](#running-in-a-container-podman-or-docker).

**Windows:** it does not run natively. Install [WSL](https://learn.microsoft.com/windows/wsl/install) (`wsl --install`), open
the Linux terminal and follow the Linux steps there. This was not tested.

### What you will need

| Item | Required? | What for |
|---|---|---|
| Linux, `git`, `curl` | yes | install and run |
| A few GB of free disk | yes | program, browser (~300 MB) and embedding model (~570 MB) |
| Model subscriptions: Claude, ChatGPT, OpenCode Go | at least one | one gives two agents; more give an independent reviewer (step 3) |
| Elsevier (Scopus) API key | recommended | Scopus search and snowballing |
| Institutional access (institution network or proxy) | recommended | Scopus abstracts and publisher PDFs (IEEE, ACM) |
| OpenAlex, Semantic Scholar and IEEE keys | OpenAlex in practice; others optional | larger searches, fewer rate-limit refusals ([step 4](#4-get-the-database-keys)) |
| GPU, model server | no | embeddings run inside the program, on the CPU |

Each person uses **their own accounts and keys**. Do not copy a colleague's credentials file.

### 1. Install `uv`

[`uv`](https://docs.astral.sh/uv/getting-started/installation/) installs the program and the Python it needs (3.11 to 3.13; it downloads one if the machine has none of these).

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Open a new terminal and check with `uv --version`.

### 2. Download and install litsynth

```bash
mkdir -p ~/repos && cd ~/repos
git clone https://github.com/tarsioonofrio/litsynth.git
cd litsynth
uv tool install --editable .
```

Check:

```bash
litsynth --help
```

If the terminal says the command does not exist, run `uv tool update-shell` and open a new terminal.

The installation is *editable*: the command uses the code in this folder. Do not delete or move it.

**Coming from `lit-review`?** The name changed to `litsynth` and the repository history was rewritten, so an old clone does not
update with `git pull`. Clone again (commands above) and, in the new folder, run
`uv tool uninstall lit-review; uv tool install --editable --reinstall .`. Your projects (`lit-review.toml`, `lit-review.db`) and
`~/.config/lit-review/env` keep working unchanged.

> **Home on a network disk (NFS):** if `uv` fails with an input/output error, point the cache to a local disk before
> installing: `export UV_CACHE_DIR=/local/path/uv-cache UV_LINK_MODE=copy`.

### 3. Install and authenticate the models

Each role uses an official program, with your subscription. Install the ones you subscribe to and log in to each. One is enough;
with all three you get the default setup.

#### Claude Code (Advisor role)

Requires a paid Claude plan. [Documentation](https://code.claude.com/docs/en/setup).

```bash
curl -fsSL https://claude.ai/install.sh | bash
claude auth login
```

#### Codex CLI (Reviewer role)

Uses a ChatGPT account. [Documentation](https://github.com/openai/codex).

```bash
curl -fsSL https://chatgpt.com/codex/install.sh | sh
codex login
```

On a machine without a browser (SSH access): `codex login --device-auth`.

#### OpenCode 2 (Candidate role)

Requires the **OpenCode Go** subscription. [Documentation](https://opencode.ai/v2/docs/go/). It must be version 2.

```bash
curl -fsSL https://opencode.ai/v2/install | bash
opencode
```

1. At [opencode.ai/console](https://opencode.ai/console), subscribe to Go and copy your key.
2. Inside OpenCode, type `/connect`, choose **OpenCode Go** and paste the key.
3. Quit the program.

Check that `opencode --version` shows `2.x`.

#### I do not have all three subscriptions

You do not need to do anything: the first run (step 5) checks which programs are installed and logged in and distributes the
roles among them.

| What you have | Roles |
|---|---|
| Claude, Codex and OpenCode Go | Sonnet advises, DeepSeek writes, Luna reviews |
| Claude and Codex | Sonnet advises, Luna writes, Haiku reviews |
| **Only one program** | **two agents** (Advisor and Candidate); creating the project asks whether you want a third |

With only Claude, for example:

```toml
[models]
advisor = "claude:sonnet"
candidate = "claude:haiku"
reviewer = "none"          # or "claude:haiku" for a third agent
```

Without a reviewer each article is assessed by a single model, and the reports say so. A third agent on the same program spends
much more quota, and when it is the same model that writes, its review is less independent. To change roles later, edit
`litsynth.toml`; the format is `provider:model[@effort]`, with providers `claude`, `codex`, `opencode` or one you declare for [an
API](#a-model-from-an-api-free-tiers-included). **Local** models (no prefix) require a server compatible with the OpenAI API at
`base_url` and a machine with a GPU; that is outside this guide. Using a single provider was not tested end to end.

The agent that resolves hard publisher pages only works with a local model (`browser` in `litsynth.toml`). Without it, direct
download keeps working, and you download by hand what does not arrive.

> **Privacy:** the conversation, titles, abstracts and excerpts (or the whole text) of the articles are sent to the providers you
> choose. Check the publishers' terms first.

### 4. Get the database keys

Each person requests their **own** keys. A key is like a password: **never put it in git, in an issue, in the chat or in a
message**. You type it only in `litsynth setup`, which hides what you type.

**You can start without any key** (the search then uses OpenAlex, arXiv and Semantic Scholar, with limits) and add them later.

| Key | Variable | Priority | How you get it | Without it |
|---|---|---|---|---|
| [OpenAlex](#openalex) | `OPENALEX_API_KEY` | **get it first** | free account; copy it in the settings | queries with more than 200 results fail |
| [Scopus (Elsevier)](#scopus-elsevier) | `ELSEVIER_API_KEY` | recommended, if your institution subscribes | developer portal | no Scopus search or snowballing |
| [Semantic Scholar](#semantic-scholar) | `SEMANTIC_SCHOLAR_API_KEY` | recommended | request form; arrives by e-mail | its search is often refused for rate limit; abstracts and citations may be missing |
| [IEEE Xplore](#ieee-xplore) | `IEEE_API_KEY` | optional | registration; issued by IEEE staff, takes days | no API search; open databases, and [your exports](#ieee-xplore-and-acm-digital-library) |

arXiv, Crossref and MDPI (searched through Crossref) need no key.

Screens, forms and limits change. The steps below were checked on the official pages in November and on 04/12/2026; when they
differ from what you see, follow the official page.

#### OpenAlex

1. Create an account at [openalex.org/signup](https://openalex.org/signup).
2. Confirm your e-mail through the link they send.
3. Copy the key at **Settings → API key** ([openalex.org/settings/api-key](https://openalex.org/settings/api-key)). A new key only
   works after the e-mail is confirmed.

The key is free. On 04/12/2026 the documentation stated a budget of US$ 1 per day, ten times the one without a key
([authentication](https://help.openalex.org/api/authentication/)).

#### Scopus (Elsevier)

The key identifies the program, but **does not give access by itself**: Elsevier releases the access after checking your
entitlement, which for academic research means a link with an institution that subscribes to Scopus.

1. Go to [dev.elsevier.com](https://dev.elsevier.com) and choose **I want an API Key** (or **My API Key**). Log in or create an
   account, preferably with your institutional e-mail.
2. Click **Create API Key**. Fill in a name (e.g. `litsynth`) and, if the form asks for a website, the institution's. Read and
   accept the terms, and copy the key.
3. Use it **inside the institution's network**, through its VPN or through its proxy (`PROXY_HOST` as `host:port`, `PROXY_USER`,
   `PROXY_PASS`; `litsynth setup` asks for them, and [finds the address](#finding-the-proxy-address) if you only have the
   instructions).
4. Check in a project with `litsynth doctor`.

**Limits and terms:** quotas are renewed every seven days; academic use is non-commercial only and restricts which metadata may
be used; for text mining outside the European Union and the United Kingdom, the portal says to consult Elsevier's data support.

**To ask for a larger quota or a restricted API**, write to Elsevier's
[API support](https://service.elsevier.com/app/contact/supporthub/researchproductsapis/) with your institution, the API and the
intended use. They ask for the key too: send it only through their support form.

**Search works but abstracts or citations are denied (401/403):** it is usually access, not the key. Check the network or the
proxy and talk to your library. litsynth does **not** use institutional tokens yet
([authentication](https://dev.elsevier.com/tecdoc_api_authentication.html)).

#### Semantic Scholar

1. Open [semanticscholar.org/product/api](https://www.semanticscholar.org/product/api) and click **Request an API Key**.
2. Fill in the form. In November 2026 it asked for: name, academic or corporate e-mail, affiliation and its website, country, type
   of use, a description of the project (at least 50 words), the endpoints, the expected requests per day, some declarations
   (read them and answer for yourself) and a reCAPTCHA.
3. Wait for the key by e-mail; the turnaround is not stated. The initial limit is 1 request per second.

The endpoints litsynth uses are `/paper/{id}`, `/paper/search`, `/paper/search/match`, `/paper/batch`,
`/paper/{id}/references` and `/paper/{id}/citations`. A description to **adapt to your real project**:

> I am conducting an academic literature review on [topic] at [institution]. I use an open-source research tool that looks up
> articles by DOI, arXiv identifier or title to verify references, to fill in missing abstracts, and to follow references and
> citations (snowballing). Use is non-commercial, with a low volume of requests that respects the rate limits.

#### IEEE Xplore

Read the [API terms](https://developer.ieee.org/API_Terms_of_Use2) **before** registering: use is limited to non-commercial
research and to IEEE customers (other cases need a license), and there are restrictions on storing and distributing the content
and on using it with AI systems. litsynth sends titles and abstracts to AI models for screening; check with your library or with
IEEE whether your use is allowed.

1. Create an account at [developer.ieee.org](https://developer.ieee.org) (**Register**) and confirm it through the link sent by e-mail.
2. Register an application: name, description of the use, how you heard about the API, type and name of your organization, and
   the **Metadata Search** API.
3. Read and accept the terms, and send the form.
4. Wait for IEEE to issue and activate the key. They do it on business days, 8 a.m. to 5 p.m. US Eastern time, and sometimes it
   takes longer.

**Limits shown in the form (04/12/2026):** 10 calls per second and 200 per day.

If litsynth reports `403 ... Account Inactive`, the key exists but is **not active yet**: wait for IEEE's e-mail or look at your
account on the portal. In the meantime, `/auto` lets you search on the website and import the results.

#### Where to put the keys

The easiest way: run **`litsynth setup`** in your terminal (the first run, step 5, already asks). It saves them in
`~/.config/litsynth/env`, readable only by you.

To do it by hand, edit that file, one key per line, only the ones you have:

```bash
OPENALEX_API_KEY=paste-here
ELSEVIER_API_KEY=paste-here
SEMANTIC_SCHOLAR_API_KEY=paste-here
IEEE_API_KEY=paste-here
```

```bash
chmod 600 ~/.config/litsynth/env
```

Then close `litsynth` and open it again.

#### Check that they work

In a project folder:

```bash
litsynth doctor          # shows which keys are set, never their values
litsynth doctor --deep   # also makes a real query to Scopus and Semantic Scholar
```

If a key leaks (pasted in a chat, committed to git, shown on screen to others), revoke it on the provider's site and create a new
one.

> **For the agent:** do not ask for, read or display keys; do not create accounts, accept terms or request keys on the person's
> behalf. Hand over the steps above, ask them to run `litsynth setup` in their own terminal, and check the result only with
> `litsynth doctor`, which does not show values. A missing key does not block the installation: say what stops working.

#### Finding the proxy address

Institutions often publish instructions instead of saying "host and port". When `litsynth setup` asks for `PROXY_HOST`, you can
give any of these:

- the address itself, `host:port`;
- the link to the **automatic configuration file** (`.pac`), the one browsers call "automatic proxy configuration URL";
- the link to the library or IT page with the instructions;
- the path of a saved page or PDF with them, or their text pasted (finish with an empty line).

The program lists the addresses it found and where, and you choose; nothing is saved without that. **Your password is sent to
this address**, so check that it belongs to your institution. Links that only open inside the institution have to be saved there
first. **EZproxy** (links with `login?url=`) is not supported: use the VPN or run inside the institution's network. After saving,
`litsynth doctor` tests the connection.

### 5. First run: guided preparation

```bash
litsynth
```

The first time on a machine, it guides you through five steps: AI model programs (shows the official install command and offers
to open the login), database keys (they **do not appear on screen**; Enter skips; saved to `~/.config/litsynth/env` with
permission 600), browser, embedding model and, finally, the project folder. If you stop in the middle, it is offered again the
next time. `litsynth setup` repeats the preparation whenever you want; what already exists is kept. Run it **in a terminal of your
own**.

The keys are the ones from step 4. Outside the institution's network, with no proxy or VPN, Scopus may deny abstracts and many
publisher PDFs will not download (you can download them by hand).

> **Home on a network disk (NFS):** add a local folder for the model to `~/.config/litsynth/env`,
> `LITSYNTH_MODELS=/local/path/litsynth-models`, before the first run.

### 6. Create other projects and check

A project is a folder per review topic. Running `litsynth` in a new folder offers to create one; by hand:

```bash
mkdir -p ~/reviews/pilot && cd ~/reviews/pilot
litsynth init            # detects the logged-in programs and chooses the models
litsynth doctor --deep
```

Each line with `WARN` or `FAIL` is followed by `->` with what to do.

`doctor --deep` makes a real call to each model, downloads the embedding model (a few minutes the first time) and queries
Scopus and Semantic Scholar. How to read it:

| Line | Must be `OK`? |
|---|---|
| `model advisor / candidate / reviewer` and `(real call)` | yes |
| `browser installed` | yes, to download publisher PDFs |
| `embeddings` | yes |
| `database`, `project`, `disk` | yes |
| `model broker`, `model browser` | no, if you do not use a local model |
| `Chrome (CDP)` | no: the browser starts by itself when needed |
| `env ...`, `institution proxy`, real queries | only for what you configured in steps 4 and 5 |

### Running in a container (Podman or Docker)

An alternative to steps 1 to 3: the image brings litsynth (with the locked dependencies), the three model programs, Chromium and
Xvfb. You need `git` and [Podman](https://podman.io/docs/installation) (4.3 or later; lighter, with no background service and no
administrator rights to run) or Docker. The script uses Podman when both are installed. On Linux, Podman without root needs a
range of subordinate user IDs for your account (`/etc/subuid` and `/etc/subgid`) and image storage on a local disk, not on a
network home; if your account comes from the institution's directory, ask the administrator. On a Mac, run `podman machine init`
and `podman machine start` first (not tested).

```bash
git clone https://github.com/tarsioonofrio/litsynth.git ~/repos/litsynth
~/repos/litsynth/container/litsynth.sh build           # a few minutes, a few GB
mkdir -p ~/reviews/pilot && cd ~/reviews/pilot
~/repos/litsynth/container/litsynth.sh                  # first time: guided preparation, then the chat
~/repos/litsynth/container/litsynth.sh doctor --deep    # any litsynth command works the same way
```

- **What is kept where.** Logins, keys, the search model and the browser profile stay in the volume `litsynth-home`; your project
  stays in its folder on your machine, mounted at the same path, so reports open there. Only that folder is visible inside.
  Nothing secret goes into the image. Removing the volume logs you out.
- **Logins** happen inside the container, during the preparation (or `litsynth.sh setup`): open on your machine the address that
  is shown. Your logins and `~/.config/litsynth/env` from outside the container are not used.
- **Reports** do not open by themselves: `/open` shows the file path; open it on your machine.
- **A model server on your machine** (Ollama and the like): use `http://host.containers.internal:PORT/v1` with Podman, or
  `http://host.docker.internal:PORT/v1` with Docker, and note that [API providers](#a-model-from-an-api-free-tiers-included)
  accept plain `http` only for `localhost`.
- **Updating:** `git pull` in the code folder and `litsynth.sh build` again (add `--no-cache` to also update the model programs).
- **Diagnosing:** `litsynth.sh shell` opens a shell inside, with the same folders. The build and these checks run on GitHub with
  Podman and Docker on Linux (`.github/workflows/container-check.yml`, started by hand); model logins inside it were not tested.
- **Browser:** inside the container Chromium runs without its own sandbox; the container is what isolates it. The model programs
  are installed by their official installers, in their current versions.
- A shortcut: `ln -s ~/repos/litsynth/container/litsynth.sh ~/.local/bin/litsynth-box`.

### 7. First use

```bash
cd ~/reviews/pilot
litsynth
```

In a new project the research starts right away (it is the same as typing `/auto` in the chat). The program asks what you want to research in a single text and extracts what it can: how to
obtain the articles (databases, snowballing or both), how to analyze them (mapping, systematic review or both), period,
exclusions, seeds and search string (yours is used as written; only the syntax is converted for each database). It shows the
plan and, after your `a`, does the rest by itself until the report. `Ctrl+C` pauses; `/auto` resumes.

For the first test, choose **mapping only** (it reads titles and abstracts, with no PDF download) and, on the plan screen, ask for narrow queries by writing what you want, something
like 50 to 100 results in total. Reports go to `outputs/main/` and open with `/open`. Use `tmux` if the machine is remote. More
details in [Studies with a method](#studies-with-a-method-review-mapping-snowballing). If you prefer to drive it step by step,
there is the manual flow (`/plan`, `/approve`, `/run`), described in [Usage](#usage).

### First-test script (pilot)

It serves to find where installation or use gets stuck, before a real review. About 30 to 60 minutes.

1. Run `litsynth` in a new folder.
2. Write a question you know well and ask for **mapping only**.
3. On the plan screen, press `t` (**trial run**: few results per query) and check the estimated size of the work.
4. Approve and go on to the report, checking the samples for real.
5. Write down and send to whoever maintains the tool: `litsynth --version`; where you stopped or got confused; how long it took;
   errors (file from `litsynth debug`, after looking at its content); and what in the report looked wrong.

The result of pilot mode **does not count as a review**: the search is cut short, and the reports say so.

### Update

```bash
litsynth update            # --check only shows what is new
litsynth --version
```

It only advances the code without conflicts, does nothing if there are local changes, and reinstalls when dependencies change.
Close and reopen any open `litsynth chat`. The first time, coming from a version without this command:
`cd ~/repos/litsynth && git pull --ff-only && uv tool install --editable --reinstall .`. The changes in each version are in the
[CHANGELOG](CHANGELOG.md).

### Remove

```bash
uv tool uninstall litsynth
```

Projects (`~/reviews`) and credentials (`~/.config/litsynth`) remain. The embedding model stays in
`~/.local/share/litsynth/models` (or in the `LITSYNTH_MODELS` folder).

### Common problems

| Symptom | What to do |
|---|---|
| `Permission denied (publickey)` on `git clone` | set up the SSH key on GitHub and confirm access to the repository |
| `CLI not found` in `doctor` | open a new terminal; if it is installed outside the `PATH`, set `LITSYNTH_CLAUDE_BIN`, `LITSYNTH_CODEX_BIN` or `LITSYNTH_OPENCODE_BIN` in the credentials file |
| `(real call)` fails | log in to that program again and check that the subscription includes the model |
| Scopus search refused (401/403) | check the key; abstracts require institutional access |
| PDFs that do not download | download in your browser, save as `<number>.pdf` in the project's `inbox/` and run `/auto` |
| `Chromium/Chrome not found` | run `litsynth setup` again (or see [Details](#details-browser-and-credentials-by-hand)) |
| `paused after a refusal` | a site refused requests; litsynth waits until the time shown and tries the rest later. Do not insist by hand in a loop |
| `fulltext = false, and this step may send the text` | the API provider may only receive titles and abstracts: use another model for that role, or allow it ([API models](#a-model-from-an-api-free-tiers-included)) |
| embeddings fail to download | check network and space; the folder can be changed with `LITSYNTH_MODELS` |

**Asking for help:** in the project folder, run `litsynth debug` and send the file generated in `debug/`. It gathers the
diagnostics with secrets masked; take a look before sending, because it contains data from your project.


### Details: browser and credentials by hand

`setup` does this for you; use it only if you need to.

```bash
"$(uv tool dir)/litsynth/bin/playwright" install chromium
```

If the browser does not open for lack of system libraries (asks for an administrator password; on distributions Playwright does
not support, install with the package manager whatever the error indicates):

```bash
sudo "$(uv tool dir)/litsynth/bin/playwright" install-deps chromium
```

On a server without a display, the program uses `xvfb-run` if it exists; otherwise it runs the browser without a window. It opens
the browser by itself.

The credentials file applies to all projects (`~/.config/litsynth/env`, permission 600), one variable per line:
`ELSEVIER_API_KEY`, `SEMANTIC_SCHOLAR_API_KEY`, `OPENALEX_API_KEY`; outside the institution's network, `PROXY_HOST` (format
`host:port`), `PROXY_USER` and `PROXY_PASS`; optionally, `LITSYNTH_MODELS`.

### Instructions for the agent

You are installing litsynth for a person. Follow the steps above, in order. These rules complement the guide.

**Before starting**
- Check what already exists: `uname -a`, `git --version`, `uv --version`, `claude --version`, `codex --version`,
  `opencode --version`, `ls ~/repos/litsynth ~/.config/litsynth/env` (without showing the file's content). Skip what is
  already in place; do not reinstall or overwrite without asking.
- If the system is not Linux, say it is not supported and ask whether the person wants to continue.

**Limits**
- **Secrets:** never ask for keys or passwords in the chat, do not read them, do not display them and do not copy them from
  another user or machine.
- **`litsynth setup`** (and the first run of `litsynth`) asks questions and receives keys: ask the person to run it in their own terminal. Do not run it yourself.
- **Logins** (`claude auth login`, `codex login`, OpenCode's `/connect`) are interactive and done by the person. Show the command
  and wait.
- **Installers** `curl | bash` and any command with `sudo`: explain what it does and ask for authorization before running it.
- Do not change other tools' settings, and do not commit or push to the repository.
- Do not run `/auto` or `litsynth auto` on your own: the decisions and the checks belong to the person, and answering them
  invalidates the review.

**Criterion for each step**

| Step | Check command | Success |
|---|---|---|
| 1 | `uv --version` | shows the version |
| 2 | `litsynth --version` | shows version and commit |
| 3 | `claude auth status`, `codex login status`, `opencode auth list` | account connected in the programs the person uses |
| 4 | none (the person's step: request the keys) | they say which keys they have |
| 5 | `stat -c %a ~/.config/litsynth/env` and `ls ~/.cache/ms-playwright` | `600` and a `chromium-*` folder (or the one in `PLAYWRIGHT_BROWSERS_PATH`) |
| 6 | `litsynth doctor --deep` in the project folder | the required lines of step 6 are `OK` |

`doctor` exits with code 1 if there is any `FAIL`; read the lines. `--deep` uses one call on each subscription: warn before and
do not repeat without reason.

**If something fails:** read the message, check "Common problems", try the indicated fix and verify again. If it persists, run
`litsynth debug` in the project folder and give the person the file path, with a summary of what you tried. Do not work around
checks and do not declare the installation done with required lines in `FAIL`.

**When done**, say what was installed, what is pending (logins, keys) and the first-use command (step 7).

## Flow

**Guided study (`/auto`):** plan → search → title-and-abstract screening → then, according to the plan:

| Plan | After the screening |
|---|---|
| mapping | classification by title and abstract; **no PDF** (unless you choose to read excerpts or full text) |
| mapping + review | mapping by abstract first, then PDF download, full-text screening, quality, extraction and writing |
| review | PDF download, full-text screening, quality, extraction and writing |
| with snowballing | iterations on the included ones; in a mapping alone, from the abstract-accepted ones; with a review, the full texts are read first |

**Manual flow (`/plan`, `/run`):**

Advisor (question → `Task` JSON, approved by the user) → search (Scopus, OpenAlex, arXiv, Semantic Scholar; on request Crossref, MDPI and IEEE Xplore with a key)
→ screen → fetch (PDFs; IEEE/ACM via Chrome CDP) → index → extract (verified literal quote)
→ review (gate) → verify → synthesize (review in English: Candidate writes → Advisor reads and guides → Candidate fixes → Reviewer reviews).

## Principles
- Each role uses a hosted model (through the official CLI) or a local one; embeddings can also be hosted.
- No LangGraph/CrewAI: our own loop, `state -> state` steps, everything recorded in `runs`.
- No new harness: the orchestrator is ours; the CLIs only receive text and return text, with no tools.
- Each extracted value needs a literal quote found in the PDF text; otherwise, `null`.
- Authenticated download only with the user's institutional access, at a human pace.

**To use** (after installing), in a folder for your topic:

```bash
litsynth
```

It prepares whatever is missing, creates the project, opens the chat and asks what you want to research. The next times, the same
command reopens where you stopped; `/auto` continues the research.

**To install:** see [Installation](#installation) (for people and for agents).

See `AGENTS.md` and `docs/DESIGN.md`.

## Models

| Role | Default | How it is called |
|---|---|---|
| Advisor | `claude:sonnet` | `claude -p` (Claude Code login) |
| Candidate | `opencode:opencode-go/deepseek-v4.1-flash` | `opencode run` (Go subscription) |
| Reviewer | `codex:gpt-6-luna@high` | `codex exec` (ChatGPT login) |
| Browser | `qwen3.8-27b` | local endpoint (local only) |
| Embeddings | `bge-m3` inside the program | `[embedding]`: `model` (and `base_url`/`api_key_env` for a server or hosted) |

With Claude and Codex, without OpenCode: Advisor `claude:sonnet`, Candidate `codex:gpt-6-luna@high` and Reviewer `claude:haiku`.

**With only one program, a project has two agents**, Advisor and Candidate, both on it (with only Codex: Advisor
`codex:gpt-6.1-terra@high`, Candidate `codex:gpt-6-luna@high`). When the project is created, litsynth asks whether you want a
third one, a Reviewer on the same program.

With a single program, `/auto` also proposes, at the stops where the number can be changed, limiting the study to 100 articles
when there are more (a rule of thumb). It is only a proposal: Enter keeps them all.

**No reviewer** (`reviewer = "none"`): the default with only one program, or written in `litsynth.toml`. Screening and
quality get a single assessment, with no tie-break (a doubt at the abstract goes on to the full reading); the Advisor checks
the quotes of the extraction and of the text; the reports state that there was no second assessor. It spends much less
quota, but occasional errors stop showing up as disagreements. The change in the middle of a study is recorded.

Change it in `[models]` of `litsynth.toml`: `provider:model[@effort]`; with no prefix, it is local (`base_url`). Projects already
created keep the old models until you edit the file.

- The CLIs run in an empty folder, without tools, memories, hooks, MCPs or personal instructions, because the prompt contains
  untrusted text. API keys from the environment are removed, so that usage falls on the subscription. `temperature` does not
  apply to them.
- **What leaves the machine:** the conversation with the Advisor, titles and abstracts in screening, and PDF excerpts in
  extraction and review. Check the publishers' terms. OpenCode Go states that it is aimed at coding agents and monitors traffic.
- `litsynth doctor` checks that the CLIs exist; `litsynth doctor --deep` makes a real call to each hosted model.
- **Embeddings (default):** `model = "builtin:bge-m3-int8"` runs `bge-m3` compressed to 8 bits inside the program (FastEmbed,
  CPU), with no server or key. The first indexing downloads about 570 MB to `~/.local/share/litsynth/models` (change it with
  `LITSYNTH_MODELS`). It is a third-party conversion (Xenova, on Hugging Face). In a test with 200 questions over 55 articles, the
  right passage was in the top 5 in 92% of cases (full: 91.5%; OpenAI 3-large: 87.5%). On 4 CPU threads, ~3 passages/s (75
  articles: about half an hour, once); memory peak of about 2 GB in the test. Full: `"builtin:bge-m3"` (2.3 GB). Your own
  server (e.g. Ollama or the workstation's): `model = "bge-m3"` and `base_url = "http://localhost:11435/v1"`.
- OpenAI embeddings: `model = "openai:text-embedding-3-large"` in `[embedding]` and `OPENAI_API_KEY` in
  `~/.config/litsynth/env` (an API key; the Codex/ChatGPT login does not work). When you change the model, the review reindexes by
  itself; for extraction, run `litsynth run index --force`.
- Hosted embeddings (example): the provider's `base_url`, `model`, `api_key_env = "VARIABLE_NAME"` and the key in `.env`.
  Changing the model requires `litsynth run index --force`.

### A model from an API (free tiers included)

For whoever lacks quota or a subscription for the Candidate: any provider with an OpenAI-compatible API can be declared in
`litsynth.toml`.

```toml
[providers.openrouter]
base_url = "https://openrouter.ai/api/v1"
key_env = "OPENROUTER_API_KEY"     # the key goes in this variable: run litsynth setup inside the project, or use its .env
rpm = 20                           # requests per minute (0 = no spacing)
rpd = 50                           # requests per day (0 = no count)
fulltext = false                   # only titles, abstracts and the protocol are sent

[models]
candidate = "openrouter:<exact model id>"
```

Some providers and their addresses. None was tested with litsynth, and free tiers change: check the provider's pages for models,
limits and data policy.

| Provider | `base_url` |
|---|---|
| [OpenRouter](https://openrouter.ai/docs/faq) | `https://openrouter.ai/api/v1` |
| [Groq](https://console.groq.com/docs/openai) | `https://api.groq.com/openai/v1` |
| [Google Gemini](https://ai.google.dev/gemini-api/docs/openai) | `https://generativelanguage.googleapis.com/v1beta/openai` |
| Mistral | `https://api.mistral.ai/v1` |
| [Cerebras](https://inference-docs.cerebras.ai/support/rate-limits) | `https://api.cerebras.ai/v1` |
| a local server (Ollama and the like) | `http://localhost:11434/v1`, without `key_env` |

Use the name you like in `[providers.NAME]`; several can be declared. Limits in tokens per minute are not controlled: a refusal for
them waits and repeats, or stops the stage.

- **One exact model.** Routers that pick the model (`.../auto`, `.../free`) are refused: the study would stop being traceable.
- **Text.** With `fulltext = false` the provider only does title-and-abstract screening, priority scores, facet keywords and the
  mapping by abstract: enough for a mapping by title and abstract. A step that sends article text stops with a message; allow it
  with `fulltext = true` after reading the provider's data policy (free models may record or reuse what you send; content from
  the IEEE API also has restrictions on AI use).
- **Limits.** The limits are those you declare; check the provider's current ones. At the daily limit or a long refusal the stage
  stops, and `/auto` continues from there later. The count is per machine.
- **Try it first.** On a project that already has a title screening: `litsynth study bench "openrouter:<model id>"` repeats a
  sample of 200 records with that model, changes nothing and shows agreement, kappa and which included records it would lose
  (`bench-<model>.md`). The reference is what your study decided, not a human judgement; full-text steps are not tested.
- The Advisor still needs one of the programs above (or a local model).

### Subscription quota

In a long study, the program waits for the quota to come back and **continues by itself**. Leave `litsynth` open (in `tmux`, if
the machine is remote) and the computer from suspending. Ctrl+C interrupts; what was done stays saved.

| Subscription | How it knows | What it does |
|---|---|---|
| Claude | usage reported on each call | pauses at the limit below and continues on renewal |
| Codex | asks the program itself for usage (spends no tokens), at most once a minute | same; if refused, waits for the reported time |
| OpenCode Go | only from the refusal, which does not say when it returns | retries every 15 minutes, for up to 5 h 30 |

```toml
[quota]
five_hour = 80   # Claude and Codex: % of the 5 h window; 100 = only pause when it runs out
```

The remainder is left for the rest of your usage, which counts in the same window. Calls already in progress finish, so usage may
go slightly over the limit. Chat and `doctor` do not wait. When the refusal is from a limit that only returns after the 5 h
window (week or month), or OpenCode Go keeps refusing beyond the deadline, the step **stops** and says what to do; run the
command again later.

To plan the size, `/study quota` (or `/study quota 50 150`) estimates how much of each subscription's **5-hour window** what
**remains** will consume, for each number of studies; above 100%, it says how many windows. It needs the search done and also
appears at the volume stop, at selection and, per stage, before each one. Where it can be queried without spending tokens, it shows
what has already been used of the window (Claude, from the last record; Codex, by asking the program itself).

It is an order of magnitude, with a weak basis outside Claude: for Codex only a floor of the window is known (hence "up to"), for
OpenCode Go there is one observed refusal and the recorded cost, and models without a measurement show as "not measured".

Before each stage (**database search**, **abstract screening**, **full-text screening**, each **snowballing** round,
**mapping** and **review**), `/auto` shows how much of the 5-hour window it is expected to consume, also in autonomous mode, and
waits: Enter starts, `p` pauses. A **number** limits how many articles go on (`0` = all): the table shows the consumption for
several quantities and the calculation is redone before confirming. The limit uses priority selection; if there are already
screened records, it opens so you can review who stays, and the change goes into the protocol history and the limitations. In
abstract screening there is no number, because all the records are screened.

The file `outputs/<study>/report.html` gathers the study with one section for each of these parts (the numbers of the databases
and of snowballing are kept separate). `mapping.html`, `review.html` and `flow.html` still exist.

## Usage

```bash
mkdir my-topic && cd my-topic            # after installing
litsynth init                            # litsynth.toml, .env, plan.md, litsynth.db, pdfs/ inbox/ cache/ outputs/
litsynth chat                            # conversation with the Advisor, structures the plan, approves and runs (recommended)
litsynth plan "your research question"   # non-interactive alternative: Advisor -> structured plan (plan.md)
litsynth approve                         # you approve the plan
litsynth run                             # search -> screen -> fetch -> index -> extract -> review -> verify -> synthesize (resumable)
```

Standalone steps: `search <scopus|openalex|arxiv> "query"`, `screen`, `fetch <doi|arxiv|url>` / `fetch --all`, `index`,
`extract`, `review`, `verify`, `status`, `inbox`, `export`. Browser for IEEE/ACM: `litsynth browser start --proxy host:port`
(proxy credentials in `PROXY_USER`/`PROXY_PASS`).
If the publisher's site fails, `fetch` looks on arXiv for a preprint with the same title (it is marked in the references).
Scopus: `ELSEVIER_API_KEY` in the project's `.env`.

## The review (`synthesize` step)
An English document at `outputs/review.html` (source in `review.md`; plus `review.bib` and `review_checks.html`), written with all
include/maybe articles that have a PDF:
1. A **card** for each article, reading the full text; results only enter with a literal quote found in the PDF or the HTML.
   Articles off the topic are dropped (listed in Appendix A).
2. An **outline** by method families in `outputs/outline.json`. In the chat, `/outline` shows it (and `/outline <instructions>`
   redoes it); you can edit the file before `/run synthesize`.
3. The **Advisor** reads the cards and the doubts the Candidate recorded in them (20 at a time) and guides the writing.
4. The **Candidate** writes each section following the guidance, with citations restricted to the articles given to the model,
   and notes what remained in doubt.
5. The **Advisor** reads the whole document, the doubts and the cards and lists changes by passage and, if needed, of structure
   (reorder, merge, split, rename, create or remove sections); the **Candidate** applies them. The Advisor does not write the
   text. A reorganization that would lose cited articles, abstract, introduction, conclusion or answers is refused; if a change
   fails, the previous version stays and `run` warns.
6. The **Reviewer** checks each cited paragraph against the sources (and the code checks numbers). The Candidate fixes the defects,
   in up to 3 checks; what remains goes to `review_checks.html` and the document is marked as not fully approved.
7. Methodology, comparison tables, limitations, references and appendices are assembled by the code.

It takes hours with dozens of articles and, with hosted models, uses a lot of the subscriptions. Everything is saved in the
database: if interrupted, run `/run synthesize` again and it continues.

## Studies with a method (review, mapping, snowballing)

### Crossref and MDPI (automatic, without boolean search)

No key is needed. **To include them:** ask in the research description ("search also Crossref and MDPI"), or, in an approved
study, `/study set queries.+ crossref` (or `mdpi`) and then `/auto`. MDPI is searched through Crossref, restricted to its DOI
prefix (10.3390).

Crossref **ignores AND, OR and NOT**: it ranks by the words. So the program makes one search per combination of the
alternative terms of your query (at most 60), examines the most relevant works of each (about `crossref_top` per query, 1000 by
default, at least 50 per combination; `/study set crossref_top 2000` examines more), looks for the missing abstracts by DOI and
applies your query itself to title and abstract (whole words and phrases, no stemming: include plurals). **It is not an
exhaustive search**, and the reports say so, with the numbers.

In one test (04/12/2026, softmax on FPGAs) this kept 18 records from Crossref and 4 from MDPI; sending all the terms in a single
search had kept none from Crossref.

### Semantic Scholar

Searched by default in new plans. A study approved before keeps its databases; to add it there, use
`/study set queries.+ semanticscholar` (the same boolean search, converted; or `queries.+ semanticscholar: STRING`). It uses the
bulk search of the Academic Graph API: `+` is AND, `|` is OR, `-` is NOT and quotes make a phrase, matched against title and
abstract with English stemming. The total it reports is approximate, so litsynth follows every page to the end; part of the
records come without abstract (litsynth looks for it by DOI). The [key](#semantic-scholar) is optional, but without it refusals for rate limit are frequent: `/auto` then pauses, and you can try
again later or choose to go on without this database.

### DBLP and Google Scholar

**DBLP** is available when requested in the research description (for example, “search DBLP too”) or added to an approved plan
with `/study set queries.+ dblp`. litsynth uses the [official publication search API](https://dblp.org/faq/How%2Bto%2Buse%2Bthe%2Bdblp%2Bsearch%2BAPI.html),
fetches 100 records per page, and waits two seconds between API calls as DBLP recommends. Its query syntax uses spaces for AND
and `|` for OR; it does not support phrase search or NOT. DBLP supplies publication metadata, not abstracts. A 403, 418 or 429
stops that query without retrying or attempting to bypass the denial or rate limit.

**Google Scholar** is available on request, but is searched by you in a browser; litsynth does not automate Scholar queries or
scrape result pages. Export citations with **Cite → BibTeX**, then import them through the guided `/auto` flow or
`study import google_scholar FILES --total N`. To add it to an existing plan, use `/study set queries.+ google_scholar: SEARCH STRING`.
The exported records, file hashes, query and result count are recorded for replay.
Google Scholar does not provide a sanctioned bulk-search API for this workflow; see its [help](https://scholar.google.com/intl/us/scholar/help.html)
and [Google Terms](https://www.google.com/intl/en/mobile/xhtml/terms_of_service.html).

### IEEE Xplore and ACM Digital Library

**IEEE Xplore through its API (optional).** With `IEEE_API_KEY` ([how to get it](#ieee-xplore)), IEEE queries use the Metadata API.
If the API refuses the search (inactive key, quota), `/auto` offers the manual route below.

**Read the [API terms](https://developer.ieee.org/API_Terms_of_Use2) before setting the key.** Among other things they limit use
to non-commercial research, restrict storing and distributing the content, and forbid using it to train or contribute to AI
systems. litsynth sends titles and abstracts to the AI models you configured to screen them, and keeps the responses in your
project; whether that is allowed is your responsibility to confirm. `study package` leaves the raw API responses out (so a
replay from a package cannot check that search), but the database and the model calls in it still contain titles and abstracts.

Checked against the live API on 04/12/2026 with one boolean query (28 results, all with abstract, DOI, authors and venue); paging
beyond the first page of results has not been checked live.

**Open databases first.** When IEEE or ACM is in the plan, litsynth first looks for the publisher's works in OpenAlex (and
Scopus, with its key), by DOI prefix (IEEE: 10.1109 and 10.23919; ACM: 10.1145), with or without a key or proxy. Then the
publisher's own search completes it, because those databases do not search the same way and may find much less (in one test
query, the IEEE API returned 28 records and OpenAlex 2):

| You have | Publisher's own search |
|---|---|
| `IEEE_API_KEY` (IEEE) | the Metadata API; IEEE also enters every **new** plan by itself (write "without IEEE" to leave it out) |
| an institutional proxy, no IEEE key; ACM with a proxy | **you** search on the website and export (the default); or ask `/auto` to read the results automatically |
| neither | none: every report declares that the database itself was **not searched**; an export can still be imported |

At the manual search `/auto` opens the link (or shows it, without a screen) and the folder for the files, and offers: `o` to
keep only what the open databases have, `a` to read the website automatically from then on.

**Automatic access is off until you ask**, per study: answer `a` at those questions, or type
`/study set publisher_auto.+ ieee-metadata` (also `ieee-pdf`, `acm-metadata`, `acm-pdf`). It needs the proxy, is recorded in
the protocol history and cannot be turned on by the Advisor. The terms of both publishers prohibit or restrict robots.

**Importing results you exported.** You search on the website, export, and litsynth reads the files:

- **Add the database to the plan:** ask in the research description ("search Scopus and ACM"), or type
  `/study set queries.+ acm` (or `ieee`; the same boolean search, or `queries.+ acm: STRING`).
- **Import before the search stage runs:** `study import ieee|acm FILES-or-FOLDER --total N`, where `N` is the number of results
  the site showed. A query already imported is not searched again; `/auto` screens only the new records.
- **Exporting:** IEEE Xplore: CSV of the results, or citations with abstract in BibTeX or RIS. ACM: Export Citations in BibTeX (a `.bib` file, not the RSS feed; entries for whole proceedings volumes are left out and declared);
  it exports one page at a time, so set 50 per page and export all pages (the files are read together). Narrow large searches:
  the ACM link searches all fields, and the site does not show more than the first 2000 results.
- **What is recorded:** the query, method, date, result counts, the exported files and their SHA-256; `study replay` can replay
  those files.

**Pace, to avoid blocks.** Intervals are shared by every litsynth process on the machine. There are 30 seconds between two
PDF downloads from IEEE, and the same for ACM (5 seconds for other publishers); search pages are 30 seconds apart on ACM and
120 on IEEE; arXiv gets one request every 3 seconds, counting API, PDF and HTML pages together. When a site refuses (IEEE or
ACM: 403, 429 or captcha; others: 429 or captcha), litsynth stops sending requests to it for 6 hours (arXiv: 1 hour) and
says until when; what was left is tried again after that. This lowers the risk of a block, but cannot rule it out.

**PDF download.** For IEEE and ACM works, open copies come first, with or without a key or proxy: arXiv (by identifier or
the same title) and other open-access copies listed by OpenAlex or Semantic Scholar (the report says when the copy may differ
from the published version). The publisher's website is opened only if you asked for automatic PDF download (`ieee-pdf`,
`acm-pdf`) and a proxy is configured; whether the database is in the search does not matter. Otherwise the missing ones go to
`missing_pdfs.csv`: download them by hand into `inbox/`. At that point `/auto` can open their pages in your browser, five at a
time, or switch the automatic download on. In `litsynth fetch`, ask with `--publishers ieee,acm`.

Before approving the protocol, the program shows the estimated size of the work and offers **pilot mode** (`t`).

**Writing at a question:** the Advisor reads what you type before using it. A question about something else (keys, a method, the
program) is answered and the guide asks again; a request for a command is explained, and you run it. If the Advisor cannot tell,
it asks you. This costs one short Advisor call per text.

**As an automatic research:** you say what you want to research and what to consider, confirm the plan and receive the report.
The plan appears summarized: start (`a`), see the details (`d`), try it with a few articles (`t`) or **write what
you want to change**. After that the program decides by itself (including search fixes, recorded in the history) and only stops
if there is no safe way out.

The report will say that there was **no human verification**: it serves to explore a topic, not as a publishable systematic
review. For that, press `c` on the plan: the program starts asking for sample checks and approvals. The steps are numbered, and
`/help` shows only the essentials (`/help all` brings the manual flow).

**Automatic mode.** `/auto` in the chat (or `litsynth auto`) asks for the question and the methods, and runs the steps in
sequence. With checking turned on (`c`), it asks for approvals, samples in the terminal itself (one item at a time: `y`, `n` or
`p`) and an Enter before long steps. `Ctrl+C` pauses; calling it again resumes. Each study (`/auto NAME`) has its own protocol
and writes to `outputs/<study>/`; PDFs and database are the project's.

**Changing the configuration** of a study, without editing files: `/study set FIELD VALUE` changes any field of
`protocol.json` and `facets.json`; `/study set` alone shows the current fields and values. List items count from 1:

```
/study set years 2024-2026                (or 2024, or all)
/study set methods review,mapping
/study set checkpoint 100                 (also deep_limit and selection_limit)
/study set inclusion.2 The study reports measured results.
/study set exclusion.+ The study is a poster.
/study set exclusion.3 -                  (removes the item)
/study set queries.1.query TITLE-ABS-KEY("transformer" AND "accelerator")
/study set facets.1.categories.+ Chiplet
```

The program validates before saving; with the protocol (or the facets) already approved, each change becomes a version, with the
reason in the history (`--reason "..."` adds yours). It warns when the change redoes screening, assessment or reports. You can
ask the Advisor in words ("add the mapping"): it proposes the command, the program shows the before and after and only executes
if you answer `y` (yes). `litsynth.toml` and `.env` are not changed by this path.

**Changing a criterion discards the screening.** The question, research questions, inclusion and exclusion criteria define the
screening. Changing any of them throws away the title and full-text decisions already made. Every way of saving the protocol
(`/study set`, plan approval, an adjustment in plain words) warns about this first and says how many decisions would be lost; plan
approval requires typing `redo` to go ahead, and `r` (or `study revert`) goes back to the last approved version. To
narrow the period use the `years` field, not the text of the inclusion criteria; to change how the mapping reads, use `scope` and
`reading`.

**Switching models** in the middle of a study (in `litsynth.toml`) is recorded: the next time `/auto` asks for the reason, and the
change appears in the reports' limitations.

**Choosing the most important** (option `m` when there are many articles; or `study select` and then `/auto`, with any volume).
You write what matters most (e.g. `language models; results measured on hardware`, or Enter to use only the research
questions). The Candidate scores from 0 to 2 by title and abstract; the Reviewer scores a sample of 30 to measure agreement. The
code sorts: 70% adherence and 30% metadata (citations compared within the same year, published or preprint, in how many queries it
appeared), reserving slots per question and per year. The Advisor recommends how many to keep, and you decide: a number, `+12`
forces entry, `-7` exit, `weight 0.8` changes the weight, `0` undoes, `a` approves. None of this repeats the scores. The full list
is in `outputs/<study>/selection.html` (and `.csv`). Whoever is excluded at full-text reading or has no PDF opens a slot for the
next one. The rest appear as **not prioritized** (they are not excluded), and the report states the rule and that the review is
not exhaustive. An abstract may promise more than the article: check the list just below the cut.

**When there are many articles** (more than 200), `/auto` stops before the expensive steps, even in autonomous mode. It shows how
many are left, how many remain from each year and the model calls still missing. You go on (`y`), keep the most important (`m`),
cut by year (`a`, reuses what was already done) or write a narrower criterion (redoes screening). The cut becomes a new version
of the protocol and the report declares it as a change made after seeing the results. The limit is `checkpoint` in
`protocol.json` (0 turns it off).

**When something fails**, `/auto` retries by itself what is transient (network, database unavailable). For the rest, the Advisor
explains and offers numbered fixes: in the search, a narrower query (already with the result count), raising the limit, pilot
mode or dropping the query or the database; in the other steps, trying again or changing the model. Nothing changes without your
choice, and changes to the protocol go into the history with the reason. An access or quota error never drops a database by
itself: `/auto` pauses without changing the protocol, and only you choose "continue without the database".

**Sizes of the mapping and of the review.** The two methods can start from different bases (a larger one for mapping, a smaller
one for the review). Before the mapping, `/auto` asks `a` (map all accepted) or `s` (map those selected for the review) and
shows both numbers; before the review it asks for the cut (`selection_limit`) and shows the base. During long steps such as the
PDF download there are no questions: `Ctrl+C` pauses and the state stays saved per article.

**PDF download.** Each failure costs minutes (anti-robot pages, timeouts), so what already has a row in `pdfs` is not retried
without `study fetch --force`; 5 failures in a row from the same DOI prefix (publisher) close that publisher for the round; the
ones that are missing go to `missing_pdfs.csv` so you can download them by hand into `inbox/` as `<id>.pdf`.

To redo or control a specific step there is `litsynth study` (or `/study`), described next.

**Common base**
1. `study new --methods review,mapping,snowballing "question"`: the Advisor proposes `protocol.json` (questions, PICOC, criteria,
   one Boolean query per database; for the review, a quality checklist and extraction form). Edit, `study count` (pilot) and
   `study approve`; changing it later requires `--reason`.
2. `study search` downloads **all** results, with the queries as approved; above `max_per_query` the query is refused, not
   truncated. `study abstracts` completes abstracts by DOI. OpenAlex has a daily quota without `OPENALEX_API_KEY`.
3. `study screen title`: Candidate and Reviewer decide separately, the Advisor breaks ties. `study sample title` generates a CSV
   without the decisions; fill it in and `study check title`. Then `study fetch`, `study screen fulltext` and a new sample (not
   needed for a mapping alone that reads title and abstract: go on to `study facets`).
4. `study flow`: flow numbers, agreement (kappa), samples, snowballing iterations and limitations.

**Snowballing** (Wohlin): the initial set is the protocol's `known_papers` (also screened) and/or the ones included from the
databases. `study snowball` expands the included ones by references and citations; screen the new ones and repeat until there is
no included one left to expand. With a Scopus key, it is the primary source (access to the lists depends on the subscription);
Semantic Scholar and OpenAlex come in when the article or the list is not in Scopus or access is denied. A transient Scopus
failure is retried; if it persists, you choose between pausing and using the alternatives (`--force` in manual mode). Without a
key, it uses only the other two. `flow.html` shows the source of each expansion. By default it requires the full-text decision
(`--from-title` waives it). An included article without a PDF is not expanded in that mode. Above `max_per_paper` the article
stays pending.

**Reports** in HTML: a single file, with the figures embedded, that opens in the browser without internet (the `.md` beside it is
the source generated by the program). Copy the `.html` to another computer or print it to PDF from the browser.

**To read:** `/open` in the chat (or `litsynth open`) opens the study report in the browser, first redoing any outdated HTML;
`/open mapping`, `/open graph`, `/open review` etc. open the others. Without a local display (SSH), it shows the file path;
to read on another computer, copy the whole `outputs/<study>` folder, and the links between the reports keep working.

**In the browser:**

- **Citation graph:** hover over a study to see its reference, who cites it and what it cites; click to pin the panel with the DOI
  and navigate between studies. Zoom with the `+`/`−` buttons, pinch, double click, `Ctrl`+scroll or, after a click on the graph,
  just scrolling; drag to move; there is search by author, title or year, an option to hide the unlinked ones and full screen.
- **Mapping charts:** hover over a bar or bubble to see the studies; click for the list with the checked excerpt that justifies
  each classification. If the folder's data do not reproduce the figure (for example, `facets.json` changed after the mapping),
  it appears as a plain image.
- **Text:** the reference shows when hovering over the citation, with a button to go back to where you came from; the side menu
  switches reports and marks the current section; tables sort by header and long ones have a filter.

The page only runs the script embedded by the tool (authorized by the hash in the security policy) and loads nothing from
outside. Printed, or without JavaScript, it shows the article with static figures or without the controls.

**Look of the reports:** the HTML follows the format of an electronic journal article, with a side table of contents (sections,
figures and tables), numbered tables and figures, `[1–3,5]` citations that lead to the reference, references in numeric style with
DOI, Crossref, Scopus and Google Scholar, and A4 printing. In reviews and mapping, tables with more than 30 rows go to
`<report>-supplement.html`. It is generated from the `.md` files: after updating the tool (or editing a `.md`), `study html`
redoes all of them without calling models or changing the text (`/open` does this when needed).

**Citation graph** among the included: it goes into the mapping and the review; `study graph` (re)generates it by itself in
`citations.html`, with `citations.graphml` (Gephi), `citations.csv` and `citations-outside.csv` (outside works cited by several
included ones). It uses the snowballing lists and fetches the missing references from the same sources, without adding articles
to the selection.

**Traceability and archive.**

What is saved, with no command at all:
- `record/calls.jsonl`: each call to a model (including the browser agent), with prompts, response or error, requested model, the
  exact name when the provider reports it, CLI version and litsynth version/commit.
- `record/responses.jsonl` and `record/http/`: each database response, with date, request (without keys or email) and SHA-256.
  Searches, snowballing and graph lists point to their responses. PDFs enter only by hash.
- `record/embeddings.jsonl` and `record/texts.jsonl`: vectors used in the long review and hash of each article's extracted text.
- In the database: decisions and answers point to the calls (`calls` column, also in the CSVs); the `history` table keeps
  everything that was written, including changes to records; each different version of the reports is kept in `versions/`.
- `study map` with the same data repeats the answers to the questions; `study map --force` asks for new answers.

To check and report:
- **`evidence.html`**: the numbers in the reports are links. Each one opens the articles behind it, with votes, reasons, answers
  and quotes. Numbers written by the model in running text have no link.
- **`prisma.html`**: PRISMA 2020 and PRISMA-S items filled in with what is recorded, search strategies, dates, totals and flow
  diagram. What the tool does not know appears as "Authors". It is a writing aid, not proof of compliance.
- **`study replay [package.zip]`**: without querying databases or models, redoes from the record the search and snowballing
  records, the decisions, the answers and the reports, and says what came out the same, different or not verifiable
  (`replay.html`). Without the PDFs, answers that depend on the full text are not verifiable. A report generated by another
  version of the tool, or before the last change to the study, appears as different.
- **`study stability PHASE [--runs 2] [--sample 20]`**: asks the models again for the answers of a sample, without changing the
  study, and measures how much they change (`stability.html`). It has a cost. It measures stability, not correctness.
- **`study package [--pdfs]`**: `outputs/packages/<study>-<date>.zip` with the database, `record/`, outputs, configuration,
  `manifest.json` (versions of the tool and libraries, protocol, scheme, models, hashes) and `SHA256SUMS`. Note the SHA-256
  printed or deposit the zip (e.g. Zenodo) to prove it did not change. **The package has the whole database, the chat, excerpts of
  the articles and database responses: check licenses (Scopus terms in particular) and personal content before sharing.**

This allows auditing the study and redoing the results from what was recorded. It does not guarantee that running it again gives
the same: models vary and databases change. What was done with earlier versions has no recorded answers or calls and shows as
not verifiable.

**Mapping** (Petersen): `study facets` (keywording and proposal) -> edit `facets.json` -> `study facets approve` ->
`study classify` -> `classification` sample -> `study map`: `mapping.html`, SVG charts in `figures/`, `mapping.csv` and `.bib`.
The counts come from the code; only answers with a quote found in the text enter a category.

In quality there is no tie-break: when the two assessors disagree, the report summary says how much, the table shows both
answers (e.g. `yes/partial`) and the score counts the lower one.

**Systematic review** (`review`; Kitchenham), only with full-text screening checked: `study quality` -> `study extract` ->
`quality` and `extraction` samples -> `study review`: the long review organized by the questions, in `review.html`, with
methodology, quality and extraction tables and threats to validity. There is no meta-analysis.

Roles in the writing: the Candidate reads the articles and writes, the Advisor reads the cards and the document and guides, the
Reviewer reviews. With more than 30 studies, `/auto` asks before writing how many to discuss in detail; the Advisor recommends a
number (seeing only the counts) and you decide. The ones with the highest quality score go in (tie: the most recent); the others
remain in the quality and extraction tables, and the report declares the rule. Outside `/auto`, `deep_limit` in `protocol.json`
applies (60; 0: all).

The old flow (`/plan`, `/run`) is kept.

## PDFs, database and results
- **PDFs:** `pdfs/` (name = DOI or `arxiv_<id>`); failures in `pending.txt`. Downloaded by hand? Drop them in `inbox/` and run
  `litsynth inbox` (or `/inbox` in the chat; the `fetch` step also imports): the article is identified by the name (`<id>.pdf`,
  DOI with `_`), or by DOI/arXiv/title in the text of the 1st page; invalid or unidentified PDFs stay in the inbox.
- **arXiv HTML:** for arXiv PDFs, `fetch` (or the review, for those already downloaded) saves alongside the HTML of the same
  version (`arxiv_<id>.html`), which preserves tables and LaTeX formulas; when it exists, it is the text that is read. If arXiv
  does not have it, a `.nohtml` is left (delete it to try again).
- **How the models read:** arXiv HTML or, without it, `pymupdf` per page -> 1200-character chunks -> embeddings (the `[embedding]`
  model) in `chunks` (SQLite; page 0 = HTML). The Candidate receives only the chunks retrieved per field and returns value +
  literal quote + page; the code reopens the PDF (and the HTML) and checks the quote; the Reviewer judges value x quote. Text
  only: no OCR (a scanned PDF is rejected) and no reading of figures.
- **Results:** `litsynth.db` (candidates, searches, PDFs, evidence, reviews, conversation, plans), `plan.md`,
  `outputs/review.md`, `cache/` (raw responses from the sources). `litsynth export` (or `/export`) generates in `outputs/`:
  `candidates.csv`, `evidence.csv`, `search_log.csv`, `references.bib` (include+maybe; the @article/@inproceedings type is a
  heuristic) and `report.md` (plan, summary, synthesis and evidence table with quote and page). The project's `.gitignore`
  ignores `pdfs/`, `inbox/`, `cache/`, `*.db`, `record/` and `outputs/packages/` (projects created before this version: add the
  last two): back up separately or adjust it if you want to version them.

## Diagnostics and debugging
Principle: **every failure leaves enough evidence to be fixed without running the command again and without access to the
project.**
- `litsynth debug` generates `debug/bundle-<date>.md`: a self-contained, **secret-redacted** package with context and command,
  exception with traceback, `doctor`, configuration, a database summary (PDFs that failed, divergent references, recent LLM
  calls), error events, latest events and the failure artifacts. On any unexpected failure the package is generated by itself and
  the path is printed. In the chat: `/debug`.
- `litsynth doctor [--deep]` (`/doctor`) checks versions, environment variables (only presence/length), database, model broker
  (and whether the configured models exist), embeddings, Chrome/CDP and proxy (tunnel to IEEE, ACM and Elsevier); `--deep` makes a
  real query to Scopus and Semantic Scholar. `-v` prints the events to stderr.
- `logs/events.jsonl`: one event per command, step, LLM call (model, time, sizes), HTTP request (source, URL, parameters, status,
  limit headers, error body) and download attempt; errors with traceback and context.
- `debug/artifacts/<date>-<run>-<name>/`: what existed at the moment of failure. Browser download: page state (text, candidate
  links, screenshot) and the trace of each `fetch` inside the tab (level, URL, status, type, bytes). Invalid JSON from the model:
  prompts, raw responses of each attempt and the validation error.
- Secrets: values of sensitive variables and of any loaded `.env`, authentication headers, credentials in URLs and key parameters
  become `<REDACTED:...>` before being saved. The packages have permission 0600. Even so, review before sharing outside the
  machine.

## Reference verification
The `verify` step (`litsynth verify`, `/verify`; runs before synthesis in `run`) looks up each include/maybe article in **Scopus**
(by DOI or title) and in **Semantic Scholar** (DOI, arXiv ID or title) and compares title (similarity ≥ 0.88), year (±1, because of
preprint x publication) and DOI. Statuses: `verified` (found in ≥1 source with consistent title and year), `mismatch` (found, but
differs) or `unverified` (not found). Network/limit errors (e.g. Semantic Scholar's 429 without a key) are recorded as errors and
do not count as verification; set `SEMANTIC_SCHOLAR_API_KEY` to avoid the limit. It only fills in empty DOI/venue/year when the
title matches almost exactly; it never overwrites. The result goes to the `refcheck` table, `outputs/refcheck.csv`, the
`ref_status` column of `candidates.csv`, the `note` field of `references.bib` and the "Reference verification" section of
`report.md` (with the citation count from each source). This checks that the reference exists and the metadata match; it does not
check whether the article's content supports the claim.

## Chat with the Advisor

`litsynth chat` opens full screen, with the Advisor's Markdown formatted and the project's saved conversation (the last 100;
`Ctrl+O` brings all of them).

| Key | Does |
|---|---|
| `Enter` / `Ctrl+J` | sends / breaks the line (pasting several paragraphs does not send) |
| `Tab` | completes commands, options and `/read` paths; repeat to cycle |
| `PgUp` / `PgDn` or mouse | scroll the conversation |
| `Ctrl+F`, `Enter`, `Esc` | search (from the most recent to the oldest) |
| select with the mouse | copies the passage (in `tmux`, to its buffer: paste with `prefix ]`) |
| `Ctrl+Y` | copies the whole last answer |
| `Ctrl+C` | interrupts the answer or the command; idle, twice quits |

The commands' questions (`/run`, `/auto`...) appear on the screen itself; answer in the box below. In `/auto`, the option to edit
a file asks you to edit it in another terminal. `litsynth chat --plain` uses the old plain-text mode.

For the copy to reach your computer's clipboard over SSH, the terminal must accept the OSC 52 sequence; inside `tmux`, this also
requires `set -s set-clipboard on`. Holding `Shift` while selecting uses the terminal's own selection.

Typing `/` shows the commands. Free text goes to the Advisor, which asks, recommends and points out risks. The Advisor also
reads the output of diagnostic commands you run in the chat (`/doctor`, `/status`, `/study quota`...), redacted and limited in
size, never the text of articles or the answers of `/ask`; before it suggests changing the question, research questions or
criteria, it says how many screening decisions would be redone and offers alternatives that keep them. Commands: `/plan`
(consolidates the conversation into a structured plan, a draft), `/show`, `/approve`, `/run [steps] [--force] [-y]` (asks for
confirmation), `/outline`, `/status`, `/open [report]`, `/clear`, `/help`, `/quit`. New commands go into `COMMANDS` in
`src/litsynth/chat.py` with the `@command` decorator.

**Overview and decision:** after the search, the screening of the databases, the snowballing and the mapping, `/auto` shows the
result and asks where to go next: Enter continues, `a` opens the report, `p` pauses, or you write what you want to change
(queries, years, criteria, methods) and the Advisor adjusts the protocol for you to approve. The overview
(`landscape-base.html` and `landscape-snowball.html`; `/study explore` redoes it, `/open landscape` opens it) covers everything
each part returned, not only the included ones: years, what the selection did, an interactive map of topics, keywords and terms
per year, venues, document types, authors, institutions, countries, co-author pairs, most cited, the citation network and a CSV.
The **citation network** covers the whole set: a spiral graph with the most cited at the center (control of the minimum number of
citations shown, color by topic or by what the selection did, zoom, search and references), citations between topics, the most
cited that were left out and the works cited by several records that the search did not bring. The reference lists are requested
in batches from Semantic Scholar and OpenAlex (only what is missing; a few minutes the first time), without changing the study;
recent preprints often have no list. None of this uses language models: it comes from the database, from those lists, from the
Scopus responses already saved (so keywords, affiliations and author identification only cover Scopus records) and from the
local embeddings of the abstracts. The first time it computes the vectors (on the CPU, it may take a while). Topics are automatic
groupings to guide reading, not a validated classification.

**arXiv preprints:** arXiv only serves to obtain the article. Before title screening, the tool looks in OpenAlex for the
published version (in batches, with only the arXiv ID) and starts using its venue, year and DOI, keeping what was there. When
nothing is found, the record continues as a preprint. In a study in progress, `study resolve` does the swap and shows how many
change year, enter or leave the year range and already exist in the base with the same DOI; with `--force`, it queries again the
ones that remain preprints. With `--merge`, it merges those that are the same article (preprint and published version with the
same DOI): the record with more recorded work stays, which receives the other's identifiers and searches; the other leaves the
studies, but is not deleted.

**What the mapping reads:** **by default, only title and abstract** (much cheaper). It then covers the records accepted by title
and abstract and **downloads nothing**: no PDF and no full-text screening, and the report says so. PDFs are downloaded only for a
review, which comes after the mapping (with snowballing in the plan, the full texts are read first, for the snowballing). Before
starting the mapping, `/auto` shows the consumption of each reading, and you can choose:

- `/study set reading excerpts`: title, abstract and only the passages of the text most similar to each facet (embeddings, ~20
  thousand characters; indexing takes about 9 s per article the first time; in a test it found again 78% of the full-text
  categories, against 89% for the repeated full text);
- `/study set reading fulltext`: the full text when there is one.

Both download and screen the full texts first. The readings are stored separately, and switching modes erases none. Studies
approved before keep the reading they had. `study mapcheck [N]` classifies by abstract articles already classified by the text and
measures, per facet, how much they agree (`mapping-reading.html`, `/open comparison`).

**Scope of the mapping:** by default it covers the selected articles. With `/study set scope all`, it covers all the eligible ones,
without the priority-selection cut and, when reading the text, plus those accepted by title and abstract that have no full-text
decision (no PDF or not read); the report says how many there are. In a mapping that covers more than the selection, the citation
graph uses the batch lists (Semantic Scholar and OpenAlex), without spending Scopus quota.

**Questions about the articles:** `/ask <question>` (or `litsynth ask "..."`) answers with the text of the articles included in
the study. The Advisor receives only the question and the protocol summary and proposes the search terms; the code finds the
passages by embeddings; the Candidate answers only with them, with one literal quote per claim; and the code checks whether each
quote is in the passage (one that is not appears as `NOT CHECKED`). Paragraphs of the review and the mapping appear
separately, as generated text, and articles outside the answer whose abstract resembles the question are listed with the reason
(excluded, not prioritized...). `--check` asks the Reviewer to check whether the quotes support the claims; `--new` forgets the
previous two questions; `--study NAME` chooses the study. The first question indexes the abstracts and the articles that are
missing (on the CPU, it may take a while; only what is new afterwards). With embeddings from a hosted service, that text is sent
to it. Finding the quote proves the sentence exists, not that the conclusion is right, and the answer covers only the retrieved
passages.

**Files:** the Advisor does not access the disk (it receives untrusted text, so the models run without tools). To show it a file,
use `/read <file> [question]`: text, Markdown, code or PDF, up to 60 thousand characters per file; the content stays in the
conversation and is sent to the model's provider. Files that look like credentials are refused, but check what you are sending.

## Credentials
Outside git. Variables in the project's `.env` or in other files listed in `[env] files` of `litsynth.toml` (loaded without
copying secrets): `ELSEVIER_API_KEY` (alias `SCOPUS`), `SEMANTIC_SCHOLAR_API_KEY` (alias `SEMANTIC_SCHOLAR`),
`OPENALEX_API_KEY`, `PROXY_USER`/`PROXY_PASS` (aliases `PUCRS_USER`/`PUCRS_PASS`), `OPENALEX_EMAIL` (optional), `ARXIV_CONTACT`
(an email or URL that goes into the User-Agent of arXiv queries; optional, reduces blocking; arXiv asks for 1 request every 3 s
and the tool waits that interval between processes and retries with a wait when it refuses with 403/429/503). How to get the keys:
step 4 of the installation.

## Status (2026-12-04)
Tested end to end with local models (Qwen3.8-27B, Gemma 4, bge-m3) on 5 articles: plan, OpenAlex/arXiv, screening, download
(arXiv + IEEE via browser), index, extraction with verified literal quote, review and cited synthesis. Scopus tested (25 results
via proxy, cache). On 2026-11-27: extraction, review and synthesis in three roles with the hosted models (1 article). On
2026-12-04: one live query on the IEEE API and on the Semantic Scholar bulk search. **Not tested live:** models from an API
provider (only with simulated answers), a project with a single program end to end, large download batch, the IEEE and ACM
website search through a proxy, ACM in the full flow.

## License

Copyright (C) 2026 Társio Onofrio.

litsynth is free software: you can redistribute it and modify it under the terms of the GNU Affero General Public License,
version 3 or later (`AGPL-3.0-or-later`), published by the Free Software Foundation. It is distributed without any warranty.
Full text in [LICENSE](LICENSE). The dependencies have their own licenses; PyMuPDF, used to read the PDFs, is distributed under
AGPL or a commercial license.
