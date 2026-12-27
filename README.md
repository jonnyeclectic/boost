# boost — a package manager for AI coding skills

[![CI](https://github.com/jonnyeclectic/boost/actions/workflows/ci.yml/badge.svg)](https://github.com/jonnyeclectic/boost/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/jonnyeclectic/boost)](https://github.com/jonnyeclectic/boost/releases/latest)
[![Python 3.12–3.14](https://img.shields.io/badge/python-3.12%E2%80%933.14-blue)](https://github.com/jonnyeclectic/boost/blob/main/.github/workflows/ci.yml)
[![Coverage](https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fjonnyeclectic%2Fboost%2Fbadges%2Fcoverage.json)](https://github.com/jonnyeclectic/boost/actions/workflows/ci.yml)
[![Mutation score](https://img.shields.io/badge/mutation_score-%E2%89%A580%25_killed-blueviolet)](https://github.com/jonnyeclectic/boost/blob/main/scripts/mutation_gate.py)
[![Platform](https://img.shields.io/badge/platform-macOS%20%7C%20Linux%20%7C%20Windows-lightgrey)](https://github.com/jonnyeclectic/boost/actions/workflows/ci.yml)
[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/14275/badge)](https://www.bestpractices.dev/projects/14275)
[![OpenSSF Baseline](https://www.bestpractices.dev/projects/14275/baseline)](https://www.bestpractices.dev/projects/14275/baseline)
[![License](https://img.shields.io/github/license/jonnyeclectic/boost)](https://github.com/jonnyeclectic/boost/blob/main/LICENSE)

**Homebrew for AI coding skills.** boost finds, installs, and version-tracks skills
from GitHub-hosted registries, and wires each one into Claude Code, Windsurf,
Cursor, Gemini CLI, Antigravity CLI and Codex in a single pass.

**[Docs](https://jonnyeclectic.github.io/boost/) · [Every command](https://jonnyeclectic.github.io/boost/docs/commands.html) · [Roadmap](https://jonnyeclectic.github.io/boost/docs/roadmap.html)**

```bash
pipx install --python 3.13 --fetch-python=always "boost-skill-cli[rag]"
boost quickstart                       # taps the 7 starter registries, builds the index
boost search tdd                       # hybrid: BM25 + dense vectors, fused
boost install test-driven-development  # → every agent, version-pinned, one lock file
```

(No `pipx` yet? macOS ships neither it nor a new enough Python — run the
[prerequisites check](#prerequisites) first.)

No more copying `SKILL.md` into six agent folders and forgetting which one is
stale. The plain install (no `[rag]` extra) is pure stdlib, with no build step and no
dependencies; the command above adds the `[rag]` extra for semantic search.

<p align="center">
  <img src="https://raw.githubusercontent.com/jonnyeclectic/boost/main/docs/demo.gif" alt="boost demo: tap a registry, search for a skill, install it into every agent, then run doctor" width="820">
  <br>
  <sub><em>tap a registry → search → install into every agent → doctor — one flow</em></sub>
</p>

Then let your agents do the searching. boost is also an MCP server, and one
command registers it with every agent CLI on your PATH — Claude Code, Gemini
CLI, Antigravity CLI and Codex — so they can search and install mid-task:

```bash
boost mcp register             # asks before adding boost's rule to their instructions
```

[boost as an MCP server](#boost-as-an-mcp-server) has the details.

## What's a skill, exactly?

A skill is a `SKILL.md` file: Markdown plus a bit of YAML up top, giving an
agent a repeatable capability. A workflow to follow, a set of house rules, or
domain knowledge it wouldn't otherwise have. Agents like Claude Code pick these
up automatically out of `~/.claude/skills/`.

The tedious part is everything around that file: finding good skills, wiring
each one into every agent you use, keeping versions in sync, and handing them
to teammates. That is what boost takes over.

## Prerequisites

boost needs **Python 3.12+**, **git** and **pipx**. macOS ships `git`, but its
`python3` is 3.9 and it has no `pipx` — which is why `pipx install
boost-skill-cli` fails with `command not found` on a new machine.

Check before you install — each line prints `ok`, or what is missing:

```bash
python3 -c 'import sys; v=sys.version.split()[0]; print("python ok", v) if sys.version_info >= (3,12) else print("python TOO OLD", v)'
command -v git  >/dev/null && echo "git ok"  || echo "git MISSING"
command -v pipx >/dev/null && echo "pipx ok" || echo "pipx MISSING"
```

Install only what the check flagged — on macOS:

```bash
brew install python@3.13     # only if the check said python TOO OLD
brew install git             # only if it said git MISSING
brew install pipx            # only if it said pipx MISSING
pipx ensurepath
exec $SHELL -l
```

On Debian/Ubuntu: `sudo apt install python3.13 git pipx`, then the same
`pipx ensurepath` and new shell. If `ensurepath` answers `All pipx binary
directories have been appended to PATH ... try again with the '--force' flag`,
that is it reporting the PATH is already set up — you are done, and `--force`
is not what you want. `ensurepath` puts `~/.local/bin` on your PATH
and the fresh shell is what makes that take effect — skipping it is the other
way to end up at `boost: command not found`.

## Install

```bash
pipx install --python 3.13 --fetch-python=always "boost-skill-cli[rag]"
boost --version
boost quickstart
```

With uv it is
`uv tool install --managed-python --python 3.13 "boost-skill-cli[rag]"`.
Plain `pipx install boost-skill-cli` also works if you only want keyword
search.

The command pins the interpreter because pipx and uv build boost's
environment on one Python and keep a link to it. When Homebrew upgrades past
a `python@3.X` formula it deletes the old one, the link breaks, and `boost`
fails before it starts with `bad interpreter: no such file or directory`.
[DEBUGGING](https://github.com/jonnyeclectic/boost/blob/main/docs/DEBUGGING.md#boost-bad-interpreter-after-a-homebrew-upgrade)
has the one-command fix. `--fetch-python=always` (pipx 1.18 or later) makes
pipx download its own 3.13 even when Homebrew has one, and
`--managed-python` does the same for uv, so a Homebrew cleanup can't touch
either. The older flag, `--fetch-missing-python`, only downloads when no
`python3.13` is on PATH. On a Mac with Homebrew's 3.13 it uses that one, and
you are back where you started.

The install command pins 3.13 rather than the newest Python because the
`[rag]` extra's local embedding model runs on onnxruntime, and onnxruntime
has wheels for 3.11 to 3.14 but not 3.15. On 3.15 the extra installs without
it. Keyword search still works, and so does semantic search if you set
`VOYAGE_API_KEY` or `OPENAI_API_KEY`.

If you installed with plain `pipx install "boost-skill-cli[rag]"` or
`uv tool install "boost-skill-cli[rag]"` and landed on 3.15 with no key set,
`boost quickstart` and `boost self-update` offer to move boost to a Python
3.13 that pipx or uv downloads and manages. They ask first. Say yes and the
manager rebuilds boost's environment on 3.13 with the extra, and quickstart
then carries on from the new install. Pass `--keep-python` to either command
to stay where you are.

`pipx` keeps boost in its own isolated environment, which is why it is the recommended
route. Without pipx, use an explicit interpreter — a bare `pip` is often absent
or points at the wrong Python:

```bash
python3.13 -m pip install --user boost-skill-cli
```

If `boost: command not found` after a successful install, the install directory
is not on your PATH: run `pipx ensurepath` — or, for a `--user` pip install, add
the `bin` under `python3.13 -m site --user-base` — and reopen the shell.

Upgrading later is one command, whichever way you installed:

```bash
boost self-update             # detects pipx / pip / uv / a git checkout and drives it
boost self-update --dry-run   # print the command it would run, change nothing
boost self-update --python 3.13   # rebuild a pipx / uv install on another Python, extras kept
boost self-update --keep-python   # upgrade only, never move to Python 3.13
```

On a Python the `[rag]` extra has no onnxruntime wheel for, a pipx or uv
install with the extra and no API key gets one extra question: move to Python
3.13 first? Yes runs a single `pipx reinstall` or `uv tool install` on 3.13,
which also picks up the latest release. No runs the normal upgrade. `--dry-run`
prints the reason and the exact command without running it.

It reads evidence on disk — `.git`, then `pipx_metadata.json` or `uv-receipt.toml`,
then installed package metadata — and for a pip install runs `sys.executable -m pip`
rather than a bare `pip`, which can belong to a different interpreter and would
upgrade a different copy while reporting success.

By hand it is `upgrade`, not `install --upgrade`: with a bare package name the
latter matches the spec you already satisfy and silently does nothing.

```bash
pipx upgrade boost-skill-cli        # or: python3.13 -m pip install --user --upgrade boost-skill-cli
```

Or run it from a checkout. The runtime is stdlib-only, so there is nothing to
install beyond the shim:

```bash
git clone https://github.com/jonnyeclectic/boost ~/.boost-src
ln -s ~/.boost-src/boost ~/bin/boost        # anywhere on PATH works
```

The shim runs the first of `python3`, `python3.15`, `python3.14`,
`python3.13`, `python3.12` and `python` on PATH that is 3.12 or newer, so an
activated venv still wins, and a `python@3.13` installed beside an older
system `python3` is found without relinking anything.

## Search

`boost search` ranks with a built-in full-content BM25 engine. The index builds
itself on your first search, so there is nothing to set up.

BM25 matches words, which fails when your query shares no vocabulary with the
skill you want. Semantic search fixes that and needs no API key — only the
extra:

```bash
pipx inject boost-skill-cli "boost-skill-cli[rag]"   # or: uv tool install "boost-skill-cli[rag]"
boost quickstart                                     # downloads prebuilt vectors
```

The keyless model needs Python 3.14 or older until onnxruntime publishes 3.15
wheels. On 3.15, `boost quickstart` offers to move a pipx or uv install to
3.13 and keeps the extra. `boost self-update --python 3.13` does the same move
on its own.

`boost quickstart` is the fast path: it taps the starter registries **pinned to
the commits the published vectors were built from**, then downloads and imports
those vectors. It pins them even before the extra is installed, so running it
again once the extra is in place picks up the vectors; `--no-vectors` leaves the
taps unpinned, following their branch. Embedding is ~1.2 s/chunk on CPU — hours for a real corpus —
and importing the same rows takes 0.12 s, so the difference between the two is
the difference between semantic search being available and being reachable.

Want everything? `boost quickstart --catalog` taps every catalogued
registry, now that clones run in parallel (the 463 the catalog held in
August 2026 measured 2 min 10 s), and fetches vectors
for every one that has a published shard.

Already tapped? `boost reindex --fetch-shards` does the download half alone,
and `boost reindex --dense` embeds locally whatever has no published shard.

Vectors are republished weekly, and `boost update --shards` is the ingestion
side of that. It reads the manifest as the *target* state: each tap is moved
onto the commit its published vectors were built from, those vectors are
imported, and the keyword index is rebuilt for anything that moved. A tap
already sitting at the published commit with those vectors already built is
skipped without downloading anything, so in a week where a registry did not
move the command does nothing at all — which is what makes it safe to schedule:

```bash
# refresh prebuilt vectors every Monday at 09:00 — crontab -e
0 9 * * 1 /full/path/to/boost update --shards >> ~/.boost/logs/shards.log 2>&1
```

Plain `boost update` moves each tap to its branch head; `--shards` moves each
tap to the commit the published vectors describe. Two different targets, so
they are separate modes rather than one pass, and `--shards --taps-only` is
refused rather than silently picking one.

Because vectors are keyed to a registry's commit, `quickstart` **pins** every
registry that has published vectors, even when the `[rag]` extra is missing and
the vectors cannot load yet, and `boost update` skips a pinned tap rather than
moving it out from under them (`--force` moves it anyway and drops the pin). A
pinned tap with *no* clone is not skipped — there is nothing to hold still, so
it is cloned and checked out at its pin; if that pin cannot be reached the
clone is removed rather than left on HEAD with a pin that no longer describes
it, and `compact --reclone` follows the same rule. When a tap does move, boost
checks whether a newer shard exists for the new commit and imports it; if none
does, it says so instead of leaving stale vectors looking fresh. `boost search`
never refreshes taps behind your back, and never checks the manifest either —
acting on that answer means moving taps and downloading hundreds of megabytes,
which cannot happen inside a sub-second search. It prints one line when the
taps or the prebuilt vectors are more than two weeks old and leaves the
fetching to `boost update --taps-only` or `boost update --shards`. Every
download is checked against the sha256 in the manifest and refused on a
mismatch, and shards for a registry that has moved since publication are
refused rather than merged — stale vectors would otherwise look fresh forever.

When both indexes exist boost fuses the rankings rather than choosing between
them. See [docs/semantic-search.md](https://github.com/jonnyeclectic/boost/blob/main/docs/semantic-search.md) for the whole
setup, what it costs, and how to tell which engine is actually serving.

Search reads only the taps on your machine and sends nothing anywhere. To also
see install counts and repos you have not tapped, ask
[skills.sh](https://skills.sh), the index behind `npx skills find`:

```bash
boost search "pr review" --skills-sh        # this search only
boost config set skills_sh.enabled true     # every search, and boost_search for agents
```

This sends your query to skills.sh. Each hit says how to read it before you
install it, and `BOOST_NO_NET=1` turns it off.

To narrow a search to one source, `--tap anthropics/skills` keeps one tap's
rows and `--owner anthropics` keeps every tap that owner publishes. Both also
narrow the skills.sh block.

## The registry catalog

`boost tap --defaults` gives you seven registries. The full catalog is 661
classified GitHub registries (plus 25 awesome-list indexes) of skills,
Cursor/Windsurf rules and Claude Code workflows, indexing roughly 50,000 items.

```bash
boost tap --catalog --dry-run                 # browse the classified catalog
boost tap --catalog --type skill --limit 20   # the 20 biggest skill packs
boost tap --catalog --category infra          # Docker/Kubernetes/OpenShift packs
boost tap --catalog --category java           # Spring Boot / Kotlin / JVM packs
boost tap --catalog --category security       # filter by category
```

Taps clone in parallel — eight at once by default, `--jobs N` (or
`BOOST_TAP_JOBS`) to change it, capped at 16 because it is someone else's
server. A clone is network latency rather than bandwidth, so the whole catalog
measured **2 min 10 s for 463 registries** where one-at-a-time took 13 minutes.
That was August 2026; the catalog has grown since and has not been re-timed.

`est_items` is measured from the repository's file tree for every registry
added since 2026-07, and for older ones wherever a re-measure disagreed with
the original research estimate; the rest keep that estimate, which is what
`--limit` ranks by. Items are counted once however many
agents a repository renders them for, so a pack shipping a copy in `.claude/`,
`.cursor/` and twelve other dotdirs is not credited with fourteen skills.

Eight domains are curated end to end and each is tappable on its own: `ai`,
`architecture`, `backend`, `ui`, `java`, `ecommerce`, `infra` and `marketing`. Smaller
categories fill in around them.

One of those deserves a note. `efficiency` collects packs whose items exist to
make an agent emit less: less code (`ponytail`) or fewer output tokens
(`caveman`). Their `focus` lines describe what the items do and omit the
headline savings on purpose. Independent paired benchmarks reproduce roughly a
fifth of what each advertises, with no measured quality loss, so the effects are
real but much smaller than the marketing figure.

### Share the catalogue instead of re-tapping it

Tapping is the slowest thing a new install does, and the expensive artifact is
not the valuable one. Measured in August 2026 on a machine with 458 registries
tapped, the shallow clones were 12 GB, while the catalogue they produced was
10.9 MB gzipped. So hand someone the catalogue:

```bash
boost catalog --export catalogue.tgz    # 458 taps · 59,972 entries · 10.9 MB
boost catalog --show catalogue.tgz      # what is in it, without importing
boost catalog --import catalogue.tgz    # on the other machine
```

An entry is one catalogue row, and a registry that renders a skill into
`.claude/`, `.cursor/` and other agents' dotdirs contributes one row per copy.
The item estimate under "The registry catalog" counts each item once, which is
how 458 taps can hold more entries than the full catalog holds items.

Measured on a fresh `HOME` at the same time: import took 0.3 s, `boost reindex`
a further 3.8 s, and `boost search` then returned real hits over all 59,972
entries with zero repositories cloned. `install` still clones, but only the one
registry your chosen skill lives in.

Bundles carry catalogue JSON and nothing else. Derived indexes are excluded
because they rebuild in seconds, and vectors because they are only valid inside
the embedding space that made them. Import merges, so it never drops taps the
receiving machine already had.

A tap sourced from a local directory is bundled with its sender-machine path
as its URL — the catalogue still searches fine on the receiving machine, but
`boost update` on that tap will fail once that path is gone. `--import` names
which taps this applies to.

## Under the hood

```text
GitHub registries  ──boost update──▶  ~/.boost/repos/    (blobless sparse clones)
                                     ~/.boost/cache/    (JSON catalogs)
                   ──boost install─▶  ~/.agents/skills/ (canonical store)
                                     .skill-lock.json  (v3 lock file)
                   ────symlinks───▶  ~/.claude/skills/  ~/.windsurf/skills/  ~/.cursor/skills/
```

A tap clone holds only the files boost indexes: `SKILL.md`, workflow Markdown
and rule files. Everything else a registry ships is neither downloaded nor
checked out. `Shopify/agent-skills` is 611 MB as a normal clone and 11 MB as a
tap, and produces an identical catalog. When a skill you install owns its own
`scripts/` or `assets/`, those are fetched on demand at install time.

If you tapped heavily before this landed, `boost compact` narrows the clones you
already have, offline and with no loss of search coverage:

```bash
boost compact --dry-run            # what narrowing would reclaim
boost compact                      # narrow every clone in place
boost compact --reclone --dry-run  # what a re-clone would replace
boost compact --reclone            # also drop downloaded git objects (needs network)
```

Narrowing removes only files git tracks. A file you dropped into a clone by
hand stays where it is, so `--dry-run` does not count it. `--reclone` replaces
the whole clone, so its preview does count those files, plus the `.git` it
drops. It gives no net figure, because the size of the fresh clone is up to
the remote. The old clone goes only once the new one is ready: if the download
fails, you keep the clone you had.

boost indexes three item kinds from the same registries, and they install to
different places. A skill is copied into the canonical store and symlinked out.
A rule is materialised into each agent's context file (`~/.claude/CLAUDE.md`,
`~/.gemini/GEMINI.md`, `$CODEX_HOME/AGENTS.md`), so it has no directory to look
in — installing one edits a file you read every session, which makes it the most
invasive of the three. A workflow is rendered per agent that has a slash-command
format; Codex has none, so it takes rules and skills and no workflows.

```bash
boost list --kind rule                # just the rules, and where they landed
boost list --kind workflow            # and which slot each one fills
```

Gemini CLI, Antigravity CLI (`agy`) and Codex are the three agents that need
no symlink; Codex here means both the `codex` CLI and the ChatGPT desktop app,
which ships the same `codex` binary. All three discover `~/.agents/skills`
directly — Gemini CLI through the [Agent Skills](https://agentskills.io)
standard, Antigravity CLI since 1.5.16, Codex as one of its five skill roots —
so linking into their own skills directories as well would put the same skill
in two of their discovery tiers. Gemini CLI says so out loud, one "Skill
conflict detected" line per skill per session; Antigravity CLI picks one by
precedence; Codex collapses the pair silently. Rules still materialize under
`~/.gemini/` and `$CODEX_HOME/`.

Earlier releases linked every skill into `~/.gemini/antigravity-cli/skills`.
Those links are harmless, and `boost doctor` mentions them without counting
them as a problem; `boost heal --prune-duplicates` removes them. On an
Antigravity CLI older than 1.5.16, which reads only that dir,
`boost config set agents.antigravity.links_skills true` restores the links.

## User scope vs project scope

The default is user scope: the skills you want everywhere. The other half is the
npm `--save` half, for skills a team agrees on, which belong in the repository
where they can be reviewed in a PR and arrive with a `git clone`.

```bash
boost install requesting-code-review --local   # into THIS repo (= --scope project)
boost install requesting-code-review           # into your user config (default)
boost list --local                             # just what this repo carries
boost uninstall requesting-code-review --local
```

A `--local` install writes real directories into the repository's own agent
config and records them in a committable per-repo lock:

```text
<repo>/.claude/skills/<name>/     real copies, not symlinks
<repo>/.cursor/skills/<name>/
<repo>/.boost/skill-lock.json     commit this — it's what teammates clone
```

Real copies, deliberately: a symlink into your `~/.agents/skills` is a dangling
pointer on anyone else's machine. The two scopes use separate lock files, so
vendoring a skill into a repository never fights with the copy you use
everywhere, and `boost install --local` run from `src/deep/nested` walks up to
the repository root rather than scattering a `.claude/` three directories down.

"This repo" means the nearest `.git`/`.hg`/`.svn` above you, or the directory
you are standing in when there is none — a project does not have to be under
version control to be a good place to put its skills. Every command agrees on
that answer, so `verify`, `list`, `info`, `doctor` and `uninstall` find what
`install --local` wrote wherever it wrote it. The one directory that is never a
project is `$HOME`: a "project" install there would write into exactly the
directories user scope owns.

`--local` is not skills-only. A rule or a workflow installed with it lands in
the repository too — `<repo>/CLAUDE.local.md`, `<repo>/.cursor/rules/`,
`<repo>/.claude/commands/` — and `boost list --local` shows all three kinds.

After a fresh clone, `boost sync` re-materializes anything the project lock
records but the checkout is missing. It never deletes a skill directory boost
didn't write, and never overwrites a hand-written `.claude/skills/<name>/`;
`boost install <name> --local --force` is what replaces one.

`boost update` covers user scope only for now. To refresh a vendored skill, use
`boost install <skill> --local --force`.

## The usual workflow

```bash
boost search debugging                # look across every tapped registry
boost install systematic-debugging    # copy, link, lock — with a quality score attached
boost doctor                          # broken links, lock drift, stale taps
boost doctor --json                   # the same checks as a payload, for CI or an agent

# hand the whole setup to a team:
boost bundle dump > Boostfile     # everyone else runs: boost bundle install
boost bundle install --dry-run    # …or see what that would tap, install and edit first
```

The reporting commands all speak `--json` — `doctor`, `health`, `test`,
`changelog`, `log`, `trending`, `hooks list`, `clean`, `compact`, `context`
and `index` — so a script reads a payload instead of parsing prose. Exit codes
are the same either way.

## Browsing the catalogue

`boost browse` is a full-screen picker over every tapped item: a filterable list
on the left, the selected item's detail on the right.

```text
╭─ ●●●  boost browse  ──────────────────────────────────┬──────────────────────╮
│ ❯ co re                                          2/4  │ code-review  v1.0.0  │
│ match (●) all ( ) name ( ) descr ( ) tap              │ ──────────────────── │
│ ↑↓ move  ⇥ select  → detail  ^T scope  ↵ install      │ Review a pull …      │
├───────────────────────────────────────────────────────┤ ● installed          │
│  ★● code-review         [skill] v1.0.0 [acme/quality] │ SOURCE · FRONTMATTER │
╰─ ✓ 1 installed ───────────────────────────────────────┴──────────────────────╯
```

| key | does |
|---|---|
| any character, including space | types into the query |
| `↑` `↓` | walk the whole surface: query → match toggles → results |
| `→` `←` | into and out of the detail pane, where `↑`/`↓` scroll it |
| `⇥` | select, and multi-select for a batch install |
| `^T` | cycle the match toggles without leaving the results |
| `^G` `^R` `^K` | filter by category, tap or kind — see below |
| `↵` | install, in place, without leaving the browser |
| `esc` | quit |

The query splits on spaces and every token must match, so `code review` narrows
where `code` alone would not. Selection lives on `⇥` rather than space for
exactly that reason, and `q` stays a character so `quality` is searchable.

Matching is aligned, not just found. A token can skip letters, but the browser
prefers runs and word starts: `bmadarch` reads as `bmad` + `arch` in
`bmad-agent-architect`, not one letter fished out of each word, and that is what
lights up and what ranks. In the name any such spelling still matches — `gitwf`
finds `git-workflow` first — while in a description every piece must start a
word and be three letters or more (`codrev` meets "code review"; `crv` does
not), because over a long sentence letters scattered one per word match nearly
everything.

`^G`, `^R` and `^K` open one picker for three filters: category, tap and kind.
Its rows run A–Z with `all` first and `uncategorized` last, each with a count;
`^T` toggles to largest-first. Typing filters the rows with the same matching
the list uses for names (`as` finds `anthropics/skills`), `↑`/`↓` move, `↵`
applies, `⇥` or `←`/`→` switch to the next filter, and `esc` clears what you
typed before it closes the picker. Filters combine with each other and with
the query, and each rides in the query row as a chip: `#testing
@acme/quality kind:rule`. A picker's counts are taken under the *other*
active filters, so each number is what picking that row would leave; they
ignore the text query, which would mean re-indexing the catalogue on every
open. `boost browse --category testing` opens on a category, and `boost
browse --categories` lists every category with its count, A–Z
(`--by-count` for largest first).

Duplicates are collapsed. Registries render one skill into `.claude/`,
`.cursor/`, `.gemini/` and a plugin root, so on a real 60,047-entry catalogue
measured in August 2026, 22,535 rows (37%) were duplicates. Rows whose name and
description match, or are at least 95% alike, fold into one badged `×5`, with
`^D` to show them again. Identity is the description and never the name: in
that catalogue `code-reviewer` appeared 75 times with 42 different
descriptions, and those were 42 real skills.

Without a real TTY (a pipe, an IDE run console, a terminal curses can't drive)
`browse` falls back to a plain, deduped table — name, version, tap, kind — with
a footer breaking the total down by kind and pointing at `boost search` to
narrow it. The same fallback covers a curses initialization failure, so a
terminal that merely *claims* `isatty()` degrades gracefully instead of
crashing mid-draw.

## 81 commands, organized into 8 groups

`boost --help` prints the full grouped list. For every flag of every command see
[`docs/commands.html`](https://jonnyeclectic.github.io/boost/docs/commands.html); for a visual tour,
[`docs/index.html`](https://jonnyeclectic.github.io/boost/); for how boost is put together internally,
the C4 diagrams in [`docs/architecture/`](https://github.com/jonnyeclectic/boost/blob/main/docs/architecture/README.md).

| Group | Commands |
|---|---|
| Package Management | install · uninstall · sync · update · reinstall · bundle · import · pin · unpin · snapshot · export · adapt · run |
| Discovery & Search | search · reindex · discover · recommend · browse · index · trending · stats · count |
| Skill Information | list · info · cat · edit · preview · explain · log · home · deps · tag |
| Registry (Taps) | tap · untap · taps · outdated · catalog |
| Intelligence | chat · distill · simulate · infer · absorb · evolve · context · focus · impact |
| Quality & Health | doctor · lint · audit · verify · drift · test · fingerprint · quarantine · decay · heal · conflict · changelog · attest · health · trust |
| Configuration | quickstart · config · clean · compact · create · policy · onboard · completions · schedule · serve · mcp · hooks · bmad · self-update |
| Team & Collaboration | cohort · profile · protocol · pulse · replay · who |

The AI-assisted commands (`search --smart`, `explain`, `distill`, `infer`,
`absorb`, `evolve`, `simulate`) use whichever assistant CLI you already have —
`claude` first, then `gemini` — or `ANTHROPIC_API_KEY`, and fall back to plain
heuristics when none is available. boost handles the differences: Gemini takes
no separate system prompt, so it is folded into the message, and a model id
belonging to another vendor is never passed through.

The retrieval and faithfulness evals were measured against Claude, so treat
those floors as Claude-measured rather than a claim about every backend.

## boost as an MCP server

boost is itself an MCP server, so an agent can search and install skills
mid-task instead of waiting for you to shell out. `boost mcp register` wires it
into every agent CLI it finds on your PATH, and on a machine with no taps it
pulls in the starter registries first. Installing boost and running `boost mcp`
is the whole setup.

```bash
boost mcp register                 # every installed host (default: --host auto)
boost mcp register --host gemini   # just one
boost mcp register --no-seed       # register only; tap nothing
boost mcp register --dry-run       # print the resolved command per host; change nothing
boost mcp unregister               # same host selection, in reverse
```

The seed only fires when the catalog is empty, so re-running `boost mcp` on a
configured machine leaves your taps alone. Export `BOOST_NO_SEED=1` to keep it a
purely local operation, for CI images and air-gapped machines.

| Host | CLI | Registered in |
|------|-----|---------------|
| Claude Code | `claude` | `claude mcp add` → its user-scope MCP config |
| Gemini CLI | `gemini` | `gemini mcp add -s user` → `~/.gemini/settings.json` |
| Antigravity CLI | `agy` | `agy mcp add` → `~/.gemini/config/mcp_config.json` |
| Codex CLI | `codex` | `codex mcp add` → `${CODEX_HOME:-~/.codex}/config.toml` |

Seven tools are exposed: `boost_search`, `boost_list`, `boost_info`,
`boost_read`, `boost_install`, `boost_doctor` and
`boost_discover_github`. `boost_read` is the one that returns an item's
actual text — without it, installing was the only way to read a skill.

The server also returns MCP `instructions`, telling the agent when boost is
relevant. Claude Code and Gemini CLI place those differently, and it matters.
Claude Code loads them into the system prompt. Gemini CLI appends them to its
memory tier alongside `GEMINI.md`, and only in a trusted folder, so outside one
they are dropped silently. Each tool's own description therefore repeats its
trigger, because a tool description is the only part always in context at the
moment the agent chooses a tool.

Verify with `claude mcp list`, `gemini mcp list` or `codex mcp list`; boost
should show as Connected.

## Agent hooks and BMAD

`boost hooks` manages hooks for Claude Code, Gemini CLI and Codex CLI — in the
project by default (`.claude/settings.json`, `.gemini/settings.json`,
`.codex/hooks.json`), or with `--scope global` in `~/.claude/settings.json`,
`~/.gemini/settings.json` and `$CODEX_HOME/hooks.json` — translating between their event vocabularies and timeout units. `boost bmad on`
uses them to put the BMAD Method's personas in charge of every task, in one
command with no Node and no network.

```bash
boost hooks add SessionStart -c 'echo hello' -n greet
boost hooks add SessionStart --host codex -c 'echo hello' -n greet
boost bmad on
```

See [docs/bmad.md](https://github.com/jonnyeclectic/boost/blob/main/docs/bmad.md).

## The boost style

The visual identity behind the docs and demos ships as a small dependency-free
design system in [`style/`](https://github.com/jonnyeclectic/boost/tree/main/style): the Aurora living-glass look, a
cyan/violet/pink triad on a near-black ground. Drop
[`style/boost.css`](https://github.com/jonnyeclectic/boost/blob/main/style/boost.css) into any static page; see
[`style/README.md`](https://github.com/jonnyeclectic/boost/blob/main/style/README.md) for tokens and classes.

The same palette runs in the terminal, in 24-bit color where the terminal
advertises it, degrading to 16-color and then to plain text. The CLI palette is
[test-locked](https://github.com/jonnyeclectic/boost/blob/main/tests/unit/test_token_parity.py) to `style/boost.css` so the two
cannot drift. Color follows the [NO_COLOR](https://no-color.org) convention plus
a `BOOST_COLOR` override: set `BOOST_COLOR=never` to force plain output, or
`always` to keep color through a pipe.

## Roadmap

Two generated boards track what is shipped, in flight and planned:
[code](https://jonnyeclectic.github.io/boost/docs/roadmap.html) for engine and
tooling work, [design](https://jonnyeclectic.github.io/boost/docs/design-roadmap.html)
for the Visual Guide and docsite. Both are built from `docs/roadmap/items/*.md`
and reachable from the [Visual Guide](https://jonnyeclectic.github.io/boost/).

## Working on boost

```bash
# everything runs under a disposable HOME, so nothing touches your real setup:
export HOME=/tmp/boost-sandbox && mkdir -p $HOME
python3 tests/make_fixture.py /tmp/fixture-tap
./boost tap /tmp/fixture-tap
./boost install brainstorming
./boost doctor
```

Every path under `~/.boost` and `~/.agents/skills` is resolved from `$HOME` at
call time, which is what makes that sandboxing work.

Six gates are enforced, and `make check` runs all of them:

| Command | Gate |
|---|---|
| `make lint` | ruff, mypy, pyright, import-linter and the rest of the static tier — zero findings |
| `make eval` | four retrieval floors on BM25 over 20 pinned real registries |
| `make test` | ≥90% coverage of `boost_cli`, statements and branches |
| `make smoke` | 183 checks through the actual `./boost` shim |
| `make mutation` | ≥80% of the mutants in `boost_cli/core` killed |
| `make evals` | metric floors on the search ranker, plus no significant regression |

Search quality is the one thing the test gates cannot assert: every test can
pass while the ranker quietly gets worse. The eval harness is pure stdlib and
fully offline, generating its own corpus so a metric that moves can only mean
the ranker moved. See [`evals/README.md`](https://github.com/jonnyeclectic/boost/blob/main/evals/README.md).

[CONTRIBUTING.md](https://github.com/jonnyeclectic/boost/blob/main/CONTRIBUTING.md) has dev setup, the full gate list, the
generated-file rules and the PR process. Start with
[Good first tasks](https://github.com/jonnyeclectic/boost/blob/main/CONTRIBUTING.md#good-first-tasks).

When something misbehaves, boost keeps a rotating log at
`~/.boost/logs/boost.log` and writes a crash report on any unexpected error.
`boost --verbose` or `boost --debug` turn up detail, `boost log --diagnostics`
reads the trail, and [`docs/DEBUGGING.md`](https://github.com/jonnyeclectic/boost/blob/main/docs/DEBUGGING.md) covers the rest.
