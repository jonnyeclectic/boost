# CLAUDE.md — working rules for the boost workspace

boost is a "Homebrew for AI coding skills": a Python CLI (`boost_cli`) that finds,
installs, and governs the skill/rule/workflow files that AI coding agents run on.
Package name on PyPI is `boost-skill-cli`; the command is `boost`.

## Common commands

```bash
make venv                                      # .venv from the hash-pinned requirements/*.txt
.venv/bin/pytest tests/unit/test_catalog.py -q                    # one test file
.venv/bin/pytest tests/unit/test_catalog.py::TestScanDir -q       # one test class
.venv/bin/pytest tests/unit/test_catalog.py::TestScanDir::test_skill_md_at_repo_root_uses_root_dirname -q   # one test
.venv/bin/pytest tests/functional -q -k install                   # functional tests matching "install"
make lint                                      # the whole static tier — read the recipe, it is long
make test                                      # unit + functional with 90% coverage gate
make check                                     # the full required gate — see table below

# run boost itself against a disposable HOME (never your real ~/.boost):
export HOME=/tmp/boost-sandbox && mkdir -p $HOME
python3 tests/make_fixture.py /tmp/fixture-tap
./boost tap /tmp/fixture-tap
./boost install brainstorming
./boost doctor
```

`make venv` installs from `requirements/*.txt`, which are hash-pinned and are the
same files CI installs (`scripts/lock_toolchain.py --check` gates them against
drift) — so a dev venv and a runner resolve to identical bytes. Don't `pip
install` a lint or test tool by hand; add it to the right requirements file and
regenerate the lock, or `make lint` passes for you and fails in CI.

The functional/unit `sandbox` fixture (`tests/conftest.py`) also sets
`BOOST_NO_AI=1` and `BOOST_ASSUME_YES=1` so tests are deterministic and never
block on a confirm prompt or a real AI call — override explicitly in a test
that means to exercise the AI or confirmation path.

**`sandbox` also chdirs into `tmp_path/"cwd"`**, because the working directory
is the one input *project* scope resolves against: `scopes.resolve_base` walks
up from `os.getcwd()` looking for a `.git`, so a test installing with
`scope="project"` and no explicit `base=` used to write `.boost/skill-lock.json`
plus a full five-agent fan-out into the developer's own checkout — all of it
gitignored, so `git status` never said a word, and the next full run read the
leftover lock back and failed a dozen tests that assert an empty install state.
The sandbox cwd is a *sibling* of the fake `$HOME`, never `$HOME` itself
(`scopes.project_root` refuses to call `$HOME` a project, which would make
`resolve_base` return `None` and change what every project-scope test means),
and it carries no `.git`: **a test that needs a real project root plants its own
marker and chdirs into it.** The backstop is the autouse `_repo_root_guard`
fixture, which snapshot-diffs the project-scope paths under the checkout *and*
under the directory pytest started in, and fails the offending test by nodeid.
Two details there are load-bearing. **The checkout is found by walking up for a
VCS marker, never from `__file__`**: mutmut copies `tests/` into `mutants/` and
runs the suite from there, so under the mutation gate — the one run the guard
exists for — `Path(__file__).parent.parent` *is* `mutants/`, it coincides with
the start directory, and a derivation from either watches only `mutants/` while
`scopes.resolve_base` puts the escaped install at the real repo root. That walk
**stops at `$HOME`**, where `scopes.project_root` stops: a dotfiles `~/.git` is
common, no scope-resolved writer can put a project install at `$HOME`, and
without the stop the guard fingerprints the live `~/.claude`, `~/.codex` and
`~/.boost` trees — so a `boost install` in another terminal fails whichever
test happened to be running. And a
watched **directory** is fingerprinted by its immediate entries with each
file's size and `mtime_ns`, not by name alone, or replacing a slash command the
developer wrote by hand leaves the listing identical; a watched **file** by
content, except an agent **context file** (`CLAUDE.local.md`, `GEMINI.md`,
`AGENTS.md`), which is prose a human also edits and is fingerprinted by its
`<!-- boost:rule:… -->` marker lines alone — a whole-file hash turns a teammate
appending a line during a tens-of-minutes `make check` into a flake in a
required gate. The probe list is derived
from the live agent table over `config.DEFAULTS["agents"]`, plus
`rules.CONTEXT_FILES` and `hookhost.hosts()`, so a new write target is covered
by adding it to those tables, not to the guard — and it reads that config
defensively, because an autouse fixture that can raise is a setup error on
every test in the suite rather than one failure. The standing exception is
`store.project_mcp_sidecar` (`<repo>/.mcp.json`), which no table names because
`register_project_mcp` joins it straight onto the base; it is probed by name,
and it is the one project-scope artifact that is committable, so a report that
omitted it would have the developer clean up everything the guard named and
commit one file anyway.

## The one gate that matters

Before calling any change done, run the full gate:

```bash
make check          # == lint eval evals test smoke mutation
```

It is six gates and **all must pass**:

| Gate       | Command                                        | Threshold |
|------------|------------------------------------------------|-----------|
| `lint`     | `ruff check boost_cli tests` + `mypy`          | zero errors |
| `eval`     | `ensure_eval_corpus.sh` + `eval_retrieval.py --build -k 10` with four floors | BM25 recall@k **≥ 0.78**, hit@1 ≥ 0.40, MRR ≥ 0.52, nDCG@k ≥ 0.58 |
| `evals`    | `python3 scripts/eval_gate.py --run`            | floors over the hermetic `evals/` golden set, no significant regression vs `evals/baseline.json` |
| `test`     | `pytest tests/unit tests/functional --cov`     | **90%** coverage (`fail_under = 90`, `branch = true`) |
| `smoke`    | `bash tests/smoke.sh`                           | 0 failed |
| `mutation` | `python3 scripts/mutation_gate.py --run --min 80` | **80%** of `boost_cli/core` mutants killed |

The `eval` gate is the Tier 1 retrieval-quality check: it runs boost's RAG
engines over the golden set (`tests/eval/golden.jsonl`) and floors **four**
metrics on BM25 — recall@k, hit@1, MRR and nDCG@k. Flooring recall alone was a
hole rather than a simplification: a ranker that finds the right answer every
time and never ranks it first scores recall@10 1.000 with hit@1 0.000, and
passed. The golden set grades real catalog items **by the body they name**, so it
needs a corpus: `scripts/ensure_eval_corpus.sh` first taps the pinned repo list in
`tests/eval/taps.txt` (`boost tap --defaults` is NOT enough, it omits every
rule/workflow repo). The list is **twenty** repos and **not one of them
can be dropped**: the first six are the set the name-graded floors were first
measured on, and the `# --- scale` divider below them no longer separates
"targets" from "filler" — `golden.jsonl` pins exemplars into two repos below
it and `golden-natural.jsonl` into five, so no proper subset of the file can
score either set. The rest exist so the corpus is a realistic size. That matters more than it sounds — over the six
alone (923 entries at the current pins) BM25 scored 0.989 / 0.769 / 0.848 /
0.880, and over the twenty (11,115) it scores **0.846 / 0.484 / 0.603 / 0.656**
(what `tests/eval/baseline.json` records), so three of the four old floors fail
once the corpus stops being tiny. The six-repo row is **historical**: it was
measured name-graded, before the set was pinned, and cannot be re-run against
today's `golden.jsonl` — see the coupling rule below. It stays re-derivable:
`git show e11a34f2:tests/eval/golden.jsonl` scored over a six-tap corpus
reproduces it exactly.

**The ranked list de-duplicates on the content hash, not the name.** A grade key
decides both relevance and identity, and keying identity on the name collapsed
13 different skills called `code-reviewer` into one rank slot — crediting the
ranker with a compression that existed only in the scoring code, and worth about
one query of recall@10. That is where the old "recall is 1.000" folklore came
from; the six-repo corpus measured 0.978 at the pins of the time once mirrors
collapse and homonyms do not. Relevance is decided by the content class of the
bodies a row pins in its `exemplar`, or by name for a row that pins none. The
two conventions coexist so a set can migrate a row at a time, and **both
shipped sets have now finished** — `golden.jsonl` 91/91 here, and
`golden-natural.jsonl` 50/50 back in #434. So no shipped set exercises the
name path any more: it is kept for a set added outside this repo, and unit
tests (`TestNameGradingIsUnchanged`) are the only thing covering it. Don't
delete it on the strength of the coverage report, and don't claim a shipped
set still uses it.

The floors are fixed absolute values, and the uniform "~10%" margin this file
claimed from 170d52c0 (2026-07-31) onward was never one of them. They sit under
their measured values (7.8% / 17.3% / 13.7% / 11.6%), recall@k the tightest —
loose enough that upstream drift can't flake the build, tight enough to catch a
collapse, but a 2.21x spread rather than one number, and the tightest of them
is worth 6.0 queries of 91. The spread is the design working, not drifting: the
monthly refresh re-measures the row and deliberately leaves the floors where
they are, so every refresh that improves a metric widens that metric's margin.
Floors are re-stated after a refresh, never re-derived — a floor that follows
its own measurement ratchets down with the corpus and ends up measuring the
corpus. `test_corpus_prose.py` holds every margin above to `baseline.json`, to
`golden.jsonl` and to the argv of the `Makefile`'s own `eval` recipe — read
through `eval_retrieval.build_parser()` rather than matched, because the
tightest floor is `--fail-under` and not a `--floor`, and because a tab-indented
comment is argv to a regex and a no-op to make. So a refresh that moves the row
fails the build until someone writes the new margin down and looks at it.
Regression-vs-baseline stays relaxed (`--regression-eps 1`), so the absolute
floors are the real gate.

**Every row of `taps.txt` pins a commit SHA**, and `scripts/eval_corpus.py`
checks each clone out at it — most of the corpus is one third-party repo, so an
unpinned list left a required check hostage to someone else's push. The size
and that share are stated once, in a block at the top of `taps.txt` that
`--relock` and `--refresh` write from the rows; the sizes and the twenty-repo
scores quoted above (and in the `Makefile` and `docs/eval.html`) are checked
against the rows and `baseline.json` by `tests/unit/test_corpus_prose.py`,
because the monthly refresh moves both and nothing else would notice. CI and
`make eval` must invoke the gate with identical arguments, not just identical
floors — `-k` decides what two of them measure; `tests/unit/test_eval_corpus.py`
parses both calls and fails the build if they diverge, which they had (CI
floored recall alone at 0.85 against a measured 0.863 — a buffer of 1.15
queries out of 91 — and applied none of the other three). Moving a pin means
regenerating the baseline; the file says how.

**A pinned golden row couples the set to a corpus, and that is the trade.**
An `exemplar` is `tap::skill_md`, so a row can only be scored over a corpus
holding that tap: `prepare_row` raises `SystemExit` on a spec it cannot
resolve, deliberately, because a silent fall back to name grading turns a typo
into a quietly weaker gate that still reports a number. Consequences:

- **A subset corpus can no longer score `golden.jsonl`.** The six-repo
  comparison figure is historical for this reason, not stale. `taps-scale.txt`
  is fine — it holds every row of `taps.txt` and 129 more, so
  `eval-scale.yml` keeps scoring the same set.
- **A pin move can invalidate a path.** `eval-corpus-refresh.yml`'s re-baseline
  step is not `continue-on-error`, so a renamed file stops the monthly refresh
  before its pull request opens. That is the intended signal and the fix is to
  re-resolve the path in the new clone — `--worksheet` will not help, because
  it lists rows still graded **by name** and a pinned row is not one.
- **Do not "fix" it by tolerating an unresolvable spec in a multi-spec list.**
  A refresh that drops a repo would then narrow every such row's class to
  whatever still resolves, which is the same silent weakening one level down.

**Baselines are keyed by query set** (`name@content-digest`), so one file holds
both `golden.jsonl` and `golden-natural.jsonl` without either overwriting the
other. Before that, running the natural-language set printed eight confident
"REGRESSION vs baseline" lines that were only the gap between two different
question sets. The key names the questions but not the corpus, so a pin move
must regenerate the row of **every** set: the monthly refresh once moved only
the keyword row, and on the new corpus the natural set then reported
`catalog.search recall@k: 0.080 -> 0.060` as a regression nobody caused. It
now runs `--save-baseline -k 10 --all-sets`, which reads the list from the
directory (`tests/eval/golden*.jsonl`, see `query_sets`) rather than naming
two files, and `tests/unit/test_eval_query_sets.py` fails while any committed
set lacks a row at its current digest. Add `--floor NAME=VALUE` (repeatable) to
gate any metric; a misspelled metric name is a hard error rather than a
silently skipped floor. Edit `taps.txt` or a query set → regenerate
`tests/eval/baseline.json`. The `eval` gate runs in CI's `lint` job
(pure-stdlib BM25, no `ANTHROPIC_API_KEY`; needs network to tap). The opt-in
evals stay out of `check` and all degrade cleanly:

- `make eval-ai` / `eval-rec` — key-gated LLM evals (Tier 2a rerank / 2b recommend).
- `make eval-natural` — the natural-language set over the same pinned corpus,
  exemplar-graded on every row. CI runs it after the required gate, with
  `continue-on-error`. Its floors sit ~10% under the recorded BM25 row
  (0.360 / 0.120 / 0.214 / 0.242), and at 50 queries one query moves a metric
  by 0.02, so hit@1 has one query of slack: too thin for a required check a
  refresh can move. `test_eval_corpus.py` holds the `Makefile`, CI and refresh
  calls to one argv, like `eval`, and fails when the row falls below a floor or
  rises more than one query above the row that floor was set on, so the floors
  move with the row in both directions. `test_corpus_prose.py` holds the four
  figures above to the row.
- `make eval-stats` — Tier 1b `ranx` paired-t-test between engines (`--stats`).
- `make eval-scan` — `injectscan` over every SKILL.md in the pinned corpus: per-rule
  HIGH/MED rates, HIGH rules held under the ceilings in `tests/eval/scan_baseline.json`,
  and recall 1.0 on the labelled `tests/eval/scan_malicious/` fixtures.
- `make eval-explain` — Tier 2c `ragas` faithfulness for `boost explain`; needs
  the `[eval]` extra **and** a judge key (`OPENAI_API_KEY`, or `ANTHROPIC_API_KEY`
  with `langchain-anthropic`) plus boost AI to generate the explanations.

- `make eval-tools` — Tier 3 tool-call **behaviour**. Every tier above grades
  what boost returns *once it is asked*; this grades whether it is asked, which
  is the step they all depend on — a gate flooring recall@k at 0.78 reports
  nothing when retrieval was never invoked. It scores **two** numbers and
  gating on one would be the same hole `eval` had before hit@1: a floor on a
  should-call prompt set, and a **ceiling on a should-not-call set** drawn from
  the shipped skip list, because call rate alone rewards making the tool
  descriptions maximally assertive — the capture `core/mcp.py` is written to
  avoid. Rates carry a Wilson interval over N runs and floors are judged
  against the bound, not the point estimate: at 3/3 the normal approximation
  claims [1.00, 1.00] and would let a wording regression hide behind one lucky
  run. A bound judged that way needs **enough N to be reachable**, and the
  ceiling half is where that bites: at k=0 the Wilson upper bound is
  z²/(n+z²), a function of N alone, so at the old `--runs 1` default a
  flawless host was told it FAILED (0.3244 against a 0.20 ceiling, which no
  sample below n=16 can clear). `--runs` defaults to 3, `min_n_for_ceiling` computes the
  minimum for any ceiling, and a sample below it reports INCONCLUSIVE with its
  own exit code (2) rather than a red that says nothing about the host —
  unless its Wilson *lower* bound is already over the ceiling. Too small to
  pass is not too small to fail: a conclusive red below the minimum is still a
  red (exit 1), and a no-call half with no observations at all is
  INCONCLUSIVE, never a pass. The
  ceiling is 0.25 so one slip in 24 passes and two do not — a zero-tolerance
  half beside a floor that absorbs four misses is not the same measurement
  twice. Drives a real host, so it is opt-in, out of `check`, and degrades
  cleanly when `claude` is not on `PATH`.

The `[eval]` extra (`pip install -e '.[eval]'`) carries `ranx` + `ragas`; nothing
in it is ever imported by the CLI or the required gate. It pins the langchain 0.3
stack because ragas 0.2.x breaks against langchain ≥1.0 — an isolated cost of the
ragas dependency.

New/changed core logic needs tests that both cover it *and* kill mutants —
untested code counts as unkilled mutants, so the mutation gate fails even at 80%
line coverage. Target `boost_cli/core` behavior with assertions, not just imports.

## Non-obvious rules

- **`boost_cli/data/registries.json` is GENERATED — never hand-edit it.** The
  source of truth is `scripts/build_registries.py` (the `SKILLS` / `RULES` /
  `WORKFLOWS` tuples). Edit those, then regenerate:
  `python3 scripts/build_registries.py`. Each row is
  `(owner/repo, category, focus, est_items, confidence)`. Add awesome-list repos
  to `LIST_ONLY` so item-count math stays honest. Verify a repo is real
  (`gh api repos/<owner/repo>`) before adding it.
- **`est_items` is measured, and `len(scan_dir(repo))` is not the measurement.**
  Run `python3 scripts/measure_registry.py <clone>`; it hashes each item's body
  with the frontmatter dropped and agent dotdir tokens normalized, so one skill
  rendered into `.claude/`, `.cursor/`, `.gemini/`, … counts once. Registries
  increasingly ship a copy per agent: a raw walk of `pbakaus/impeccable` finds
  40 items for the 9 it has, and `Owl-Listener/ai-design-skills` shipped as 80
  for years because `claude-plugin/<pack>/commands/x.md` and
  `commands/<pack>/x.md` were counted as two commands.
  `measure_registry.py --self-check ~/.boost/repos` re-derives committed counts
  from local clones, so the convention stays falsifiable.
- **Category comes from the names of the items a repo ships, not its README or
  its own name.** `bergside/awesome-design-skills` reads like an index and is a
  67-item visual-style corpus (`brutalism`, `claymorphism`, `bento`);
  `Owl-Listener/ai-design-skills` reads like design and is prompt/agent design
  (`chain-of-thought-design`, `guardrail-design`), so it is `ai`, not `ui`.
  `tests/unit/test_registry_categories.py::TestDesignDomain` pins both
  directions.
- **A tap clone holds Markdown and nothing else.** Taps clone
  `--filter=blob:none --sparse` with a cone covering exactly what
  `catalog.scan_dir` opens (`gitutil.SPARSE_PATTERNS`, pinned against catalog's
  own constants by `tests/unit/test_gitutil_sparse.py` — `gitutil` can't
  import `catalog`, `catalog` imports `gitutil`). 458 taps held 12 GB to index
  1.9 GB of Markdown; `Shopify/agent-skills` was 611 MB for its 30 SKILL.md
  files and is 11 MB under the cone, with a byte-identical catalog. So
  **anything reading a tap's real files must go through
  `store.source_dir_for`**, which calls
  `gitutil.materialize` first — a skill's own `scripts/`/`assets/` sit outside
  the cone, and `_copy_skill` is a `copytree` that would copy the half of the
  directory that exists and report success. Use `sparse-checkout add`, never
  `set`: `set` replaces the pattern list and un-fetches every skill materialized
  before it. `boost import` clones `sparse=False` — it reads the whole repo.
  `boost compact` narrows clones that predate this (offline; measured 177 MB →
  93 MB), and must `update-index --refresh` first, because git silently declines
  to remove a path whose stat data looks dirty and otherwise reports success
  having changed nothing.
- **Tapping many registries goes through `registry.add_many`, and the reason is
  the config file.** `add` ends in `config.load()` -> append -> `config.save()`,
  which is read-modify-write on one JSON file: run it from N threads and taps
  vanish at random. `add_many` clones in a `ThreadPoolExecutor` and writes the
  config **once**, on one thread, after every clone has finished
  (`tests/unit/test_registry_parallel.py` asserts the single write and the
  concurrency separately). It is worth it because a clone is *latency*, not
  bandwidth or CPU: ~1.6 s whether one runs or twelve, so `boost tap --catalog`
  was 463 x 1.6 s = 13 minutes of waiting and is now **2 min 10 s** for the same
  463 registries. Scanning stays serial on the caller's thread — it is 3 ms per
  registry and writes a per-tap cache file, so parallelising it buys nothing and
  scrambles output order. Cleanup after a failed clone must tolerate a
  directory that was never created: `util.rmtree`'s read-only retry hook calls
  `chmod` on the missing path and raises `FileNotFoundError`, which out of a worker thread
  turns one 404 into a crashed catalog tap.

- **`~/.boost/cache/` holds boost's own indexes, not just tap catalogs.**
  `paths.INTERNAL_CACHE_FILES` names them. `boost clean` sweeps `cache/*.json`
  whose stem is not a configured tap, which described `rag_index.json` and
  `discovery.json` perfectly — it deleted the BM25 index on every run, and
  rebuilding it re-parses every tap catalog on the machine (~71k items). A new
  derived artifact goes in that set or `tests/unit/test_clean_internal_cache.py`
  fails.
- **Sandbox tests via env, and export separately.** boost state lives under
  `HOME`/`BOOST_HOME`; tests point them at a tempdir. In zsh, one-line chains
  like `export A=$(...) B=$A/x` leave `B` broken — use separate `export`
  statements.
- **Versioning is setuptools-scm from git tags.** **Only `vX.Y.Z` tags count**, and
  two settings say so: `git_describe_command`'s `--match v[0-9]*` decides which
  tag is *found* and `tag_regex` decides how it is *parsed*. Both are load-
  bearing since the repo gained a deliberate non-version tag — `shards-latest`,
  the rolling release hosting the vector shards. At defaults, `git describe`
  returned `shards-latest-1-g82c3e6a`, the build called itself
  `vshards-latest-…`, and `boost self-update` then reported "already up to
  date" against a newer PyPI release, because it compares version tuples and
  that string parses as none. A silent wrong answer in the command whose job is
  to detect being behind. There is no `__version__`
  constant and `boost_cli/_version.py` is generated + gitignored. Don't hardcode
  or assert exact versions; version tests are shape-only (`^boost \S+$`). The
  publish workflow filename must stay `publish.yml` (PyPI Trusted Publisher
  matches on it).
- **Target Python ≥ 3.12** (`requires-python = ">=3.12"`). Structural pattern
  matching and runtime `X | Y` unions are now legal. The `typing.List` → `list`
  sweep is **done**: UP006/UP035/UP045 are selected, not ignored, and report zero
  violations. (This entry described the sweep as deferred long after it landed —
  measure before trusting a "not done yet" note.) `UP031` printf-formatting *is*
  still ignored, and deliberately: it is an unsafe fix over ~1,000 call sites in
  `boost_cli` alone. Write new code in the modern style; don't bulk-rewrite old
  code in an unrelated PR.
- **A catalog entry has two identities, and they are not interchangeable.**
  *Row* identity is `(tap, skill_md)` (`rag.entry_key`) — which file, in which
  tap. *Content* identity is `entry["content"]`, a truncated sha256 of
  `name + "\n" + description + "\n" + body` stamped by `catalog._content_digest`
  at scan time. Use the row key to address a row and the digest to ask whether
  two rows are the same thing. The digest must stay byte-identical to what
  `rag.read_body` assembles — `tests/unit/test_content_identity.py` pins the
  parity, because a digest that drifts keeps *looking* right while clustering
  nothing. Name-based keys are wrong at both layers: over 60,047 real entries,
  hashing the body alone merges 259 clusters spanning different names, and
  name+description over-collapses 3,383 clusters of genuinely different prose.
  Consumers must degrade cleanly when `content` is absent (a cache written
  before `CACHE_FORMAT`, or a synthesised entry) — and must never treat two
  absences as a match.
- **The tap cache is versioned; bump `catalog.CACHE_FORMAT` to backfill.** It is
  how a new entry field reaches 460 caches on a real machine without a re-tap:
  `load_tap` rescans a stale cache *when the clone is still there*, and serves
  the stale entries as-is when it is not. Never make a stale cache an error —
  that trades a missing field for a missing catalogue.
- **Three item kinds, one scanner.** `core/catalog.scan_dir` indexes `skill`
  (SKILL.md), `rule` (.mdc/.cursorrules/.windsurfrules/.clinerules and
  Copilot's `*.instructions.md`), and `workflow` (commands/agents/workflows
  Markdown, Copilot's `*.prompt.md`/`*.agent.md`/`*.chatmode.md`, or a loose
  file whose frontmatter marks a subagent or a command). A workflow's slot
  is `workflows.detect_slot(path, meta)`: Copilot suffix, then directory,
  then frontmatter — `tools` or `color` without `allowed-tools`/`argument-hint`
  is a subagent. Pass the frontmatter: by path alone, all 166 of
  VoltAgent/awesome-claude-code-subagents installed as slash commands.
  **All three install**, and
  each honors `scope`: `store.install` dispatches to `_install_rule` /
  `_install_workflow` and only raises for a kind outside those three. They land
  in different places, which is the part to get right — a skill is copied into
  the canonical store and symlinked out, a rule is materialised into each
  agent's context file (`rules.CONTEXT_FILES`, e.g. `~/.claude/CLAUDE.md`), and
  a workflow is rendered per agent (TOML for Gemini, see
  `workflows.TOML_COMMAND_AGENTS`). Installing a rule therefore edits a file the
  user reads every session — treat it as more invasive than a skill, not less.
- **A settable value is read at the type its `DEFAULTS` entry already declares.**
  `core/typedvalue.py` turns `config.DEFAULTS` / `policy.DEFAULTS` into a
  parser (`config.spec_for`, `policy.spec_for`), so a new key needs no
  validation code — only a default of the right type. Four rules, each a bug
  that shipped: **`bool` is tested before `int`**, because in Python a `bool`
  *is* an `int` and the natural order types every `bool` key as a number;
  **a list key never raises**, because its documented surface is a comma list,
  which is what turns `policy set blocked_skills 42` from a stored `42` (and
  `TypeError: argument of type 'int' is not iterable` out of the next install)
  into `["42"]`; **a key `DEFAULTS` has never heard of keeps the old lenient
  parse**, because `boost config set` accepts keys integrations invent; and
  **`policy.load()` coerces and reports, it never raises** — a hand-edited
  value it cannot read falls back to the default and is named by
  `policy.invalid_values()` in `policy list`/`check`,
  because a traceback from inside an install is not a remedy and a silent
  substitution is not honest. The failure this closes was not the crash but the
  inversion: `policy set pin_only no` stored the *string* `"no"`, which is
  truthy, so boost reported "pin-only mode is on" and froze every install for a
  user who had just turned it off.

- **A long line is either chrome or data, and only chrome may be wrapped.**
  `out.wrap()` folds prose to the pane, and the emitters take it opt-in —
  `warn`/`info`/`dim`/`kv` accept `wrap=True` and each pays for its own prefix,
  so continuations align under the message rather than folding to column zero.
  It is opt-in because always-on wrapping would fold the lines that must stay
  long: `pulse`'s `source=` paths and `fingerprint`'s 64-character hash are the
  information the line exists to carry, and a hash split across two lines
  cannot be compared by eye. **A backtick span is one atomic token**, spaces
  and all — `doctor` and `search` both interpolate `dense.fix_hint()`, whose
  answers end in `pip install "boost-skill-cli[rag]"`, and a wrap that splits
  that hands the user a command which does not run. A token wider than the pane
  overflows whole rather than breaking. Wrap *before* adding color: `out.role`
  brackets its argument with a start code and a reset, so coloring first and
  splitting after leaves line one unterminated and line two plain. And
  budget the emitter's own indent — wrapping to the full `term_width()` and
  then letting `out.info` add two spaces is what put `boost search`'s hint one
  column past the pane it had just been fitted to.

- **A new source file needs the licence header, and a new prose file needs
  adding to the vale list.** Every `.py`/`.sh` under `boost_cli`,
  `boost_langchain`, `evals`, `scripts`, `tests` plus `./boost` and
  `noxfile.py` opens with `# Copyright the boost contributors.` and
  `# SPDX-License-Identifier: Apache-2.0`. Run
  `python3 scripts/add_spdx_headers.py` (idempotent) — the file list and the
  expression live there (`SPDX_ID`), so changing the licence is one edit
  rather than hundreds, and `tests/unit/test_spdx_headers.py` pins this
  paragraph to that constant: #587 moved the tree off `GPL-3.0-only` and left
  this sentence naming the old expression for every agent that read it since.
  Separately, `prose-lint.yml` names the Markdown files vale checks
  **explicitly**: a new doc that is not added to that list is never linted, and
  `make lint` will not tell you.

- **Sub-actions of one action repo move in lockstep.** `github/codeql-action/{init,
  analyze,upload-sarif}` and `actions/cache{,/save,/restore}` are each *one repo at
  one commit*, but Dependabot tracks one `uses:` path as one dependency and raises a
  PR per sub-action — none of which can be merged on its own (`init` stamps its
  version into the config and `analyze` rejects another release's). `.github/
  dependabot.yml` groups them so a release arrives as one PR;
  `tests/unit/test_action_pin_lockstep.py` fails the build if a split lands anyway,
  and is parametrised over the families the workflows use, so a new multi-path
  action must be grouped before it passes. Bump all of a family's pins together, to
  the **peeled** commit SHA (`git ls-remote … 'refs/tags/vX.Y.Z^{}'`) or zizmor's
  `ref-version-mismatch` fails the PR.

## Parallel work & concurrent loops

More than one agent (or `/loop` session) may be working this repo at once. To
keep them from clobbering each other:

- **Never edit a checkout that has someone else's branch checked out.** The user
  works live in `~/boost`; long-running loops use a separate `git worktree`
  (e.g. `~/boost-loop`, which needs its **own** `.venv` because mutmut wants an
  editable `pip install -e .` pointed at that tree). Run `git worktree list` and
  `git status` before touching a tree — staged or unstaged changes mean another
  agent is mid-edit there, so pick a different worktree.
- **Branch off `origin/main`, one topic per branch.** `git fetch origin main`
  then `git checkout -B loop/<topic> origin/main`. Keep changes additive and
  file-scoped so parallel branches merge without conflicts.
- **Coordinate through PRs, not the working tree.** `gh pr merge` is server-side
  and won't touch anyone's local checkout. Before committing a file, inspect
  `git status` / `git diff` — if another session has it staged or dirty, leave
  it to that owner rather than committing over their in-flight work.
- **Every merge to `main` cuts a PyPI release.** Land one coherent change per PR,
  never merge onto a red release, and after merging confirm the publish workflow
  goes green — not just the PR checks.

### The roadmap is data-driven — add items, never hand-edit the HTML

`docs/roadmap.html` is **generated** from one file per item under
`docs/roadmap/items/*.md` by `scripts/build_roadmap.py` (this is what stopped the
roadmap being the repo's #1 merge-conflict source). To add or change a card:

1. Create/edit `docs/roadmap/items/<id>.md` — a Markdown-with-frontmatter file
   (`id, board: code, section, status, category, complexity, impact, wow, note,
   order, owner, pr, title` + the card body after the `---`).
2. Run `python3 scripts/build_roadmap.py` (or `make generate`) and commit both
   the item file and the regenerated HTML. Counters ("Loop finds" etc.) are
   **computed** — never hand-type them.

Never hand-edit the `<article>` cards or snapshot counters in `docs/roadmap.html`:
CI's `build_roadmap.py --check` and `tests/unit/test_roadmap_fresh.py` fail on
drift. Two loops adding two items now touch two *different files* → clean merge.

**Claiming an item (so two loops never pick the same one):** set `status:` and
`owner: loop/<topic>` in that item's file on your branch and open the PR. Two
loops claiming *different* items edit different files (no conflict); two loops
claiming the *same* item edit the same small file, so the second merge conflicts —
the intended "already claimed" signal, first-to-merge wins.

Both boards are data-driven: `docs/roadmap.html` from `board: code` items and
`docs/design-roadmap.html` from `board: design` items (track/impact/wow, rendered
into the per-track sections; the filter JS and counters are computed). Same rule
for both — edit items, run `build_roadmap.py`, never touch the HTML by hand.

## Architecture

**CLI dispatch.** `boost_cli/cli.py` holds `COMMANDS`, the single
source-of-truth list of `(name, group, module, summary)` for all 81 commands.
Each command is implemented as `def cmd_<name_with_underscores>(argv) -> int`
inside `boost_cli/commands/<module>.py`, and `_dispatch` imports that module
lazily on invocation — so `boost --help` stays instant and command modules are
decoupled from each other. To add a command: add a row to `COMMANDS`, add the
`cmd_*` function to the named module, and it's live. `docs/commands.html` is
**generated** from `COMMANDS` by `scripts/build_command_reference.py`, so a new
row means regenerating it (`make generate`) or the `--check` gate fails.

**commands/ vs core/.** `boost_cli/commands/` is thin CLI glue — argument
parsing, output formatting, calling into `core/`. `boost_cli/core/` is the
actual engine (catalog scanning, install/link logic, the lock file, registries,
search) and is what the mutation gate targets — put behavior there, not in
the command layer, so it's covered by both the unit suite and mutation
testing.

**Storage layout**, all resolved at call time from `$HOME` (or `$BOOST_HOME`)
in `boost_cli/core/paths.py`, which is what makes `HOME=<tempdir>` sandboxing
work in tests and the dev loop:

```text
~/.boost/repos/     blobless, sparse git clones of tapped registries
~/.boost/cache/     JSON catalogs built from SKILL.md/rule/workflow frontmatter
~/.boost/logs/      rotating diagnostic log + crash reports
~/.boost/state/     pins, tags, policy, profiles, pulse feed, snapshots
~/.boost/config.json
~/.agents/skills/                canonical store — single source of truth for installed skills
~/.agents/skills/.skill-lock.json   v3 lock file
~/.claude/skills/  ~/.windsurf/skills/  ~/.cursor/skills/   symlinked out from the canonical store
~/.gemini/                       rules (GEMINI.md) + workflows only — see below
$CODEX_HOME/ (~/.codex)          rules (AGENTS.md) only — reads the store, no links
```

**Six agent targets, and three of them skip symlinks.** Gemini CLI, Antigravity
CLI and Codex all discover `~/.agents/skills` — the canonical store —
*directly*, so each is configured with `links_skills: false`.
Linking into `~/.gemini/skills` too would put one skill in two of Gemini's
discovery tiers, where the `.agents` alias out-ranks whatever we linked, costing
the user a "Skill conflict detected" line per skill per session and buying
nothing. Consequences for code you write:

- Iterate `agents.linking_agents()` for anything symlink-shaped (link, unlink,
  stale-link sweeps, coverage counts) — `sync_plan`'s stale sweep walked
  `enabled_agents()` instead, and since its only ownership test is
  `points_into_store`, `boost sync` would delete another tool's links out of a
  native-store agent's skills dir with `--prune-duplicates` never typed.
  **`doctor`'s per-skill link check takes it too**: the lock's `agents` field is
  measured by `store.linked_agents`, so a native-store name in there is a stale
  row from before that agent's `links_skills` flipped, and looking it up in the
  *enabled* set made doctor report ``not linked for <agent> — run `boost sync```
  at a user whose `sync` answers "everything in sync". **Rules
  take `agents.materializing_agents()`** (not `enabled_agents()`, which would
  re-add the Antigravity rule write `skills_only` exists to prevent), and
  **workflows take `agents.workflow_agents()`**, narrower again.
  `agents.native_store_agents()` is the complement, for reporting. An `--agent`
  narrowing is applied per kind by `store.narrow_materializing`, which
  **raises** on an empty intersection: without it `boost install <workflow>
  --agent codex` wrote a lock row with zero `materializations` and exited 0, and
  `sync_plan`'s `any(... for m in materializations)` reads `any([])` as False,
  so nothing downstream could ever see the phantom. The refusal has to say
  *where* the narrowing came from: `preserved_agent_scope` replays a recorded
  scope before the guard runs, so by then a lock-replayed set and a typed
  `--agent` are the same list, and reporting the first as `--agent codex` told
  a user to stop passing a flag they never passed. Hence the `explicit` flag,
  captured as `only_agents is not None` *before* the replay. And a hint must
  name a command that exists — this one shipped pointing at `boost agents`,
  which never has; `test_command_reference_fresh.py` now checks every
  `` `boost <word>` `` span in the whole package against `cli.COMMANDS` — the
  command layer interpolates hints too, and scanning only `core/` missed them.
  The narrowing itself refuses an **empty** target set, not only an empty
  *intersection*: a config where every rule- or workflow-capable agent is off
  reached the same phantom lock row by the other road.
- **Boost not linking there does not mean nothing else does**, and the warning
  costs the user the same either way. `store.duplicate_discovery()` walks
  `native_store_agents()` for entries that resolve back into the canonical
  store — one skill in two of that agent's discovery tiers, whoever wrote it.
  On a real machine 24 of the 25 entries in `~/.gemini/skills` led to
  `~/.claude/skills` directories boost does not manage, and one resolved into
  the store, so the test is **topology, not ownership**: a sweep of "boost's
  stale links" would have deleted two dozen files belonging to another tool.
  `boost doctor` counts each hit as an issue; `boost heal` names them and
  removes nothing; `boost heal --prune-duplicates` removes them, re-checking at
  the point of deletion that the entry is still a symlink still resolving into
  the store. A real directory is never touched. The one exception to
  *counting* is a host in `agents.PRECEDENCE_ONLY` (Antigravity CLI), which
  loads one of the pair by a documented precedence rule and warns about
  neither: its hits carry `warns=False`, and `checkup.agent_notes` names them
  once per agent as an uncounted note in both doctors. A plain `boost heal`
  leaves them unsaid (an upgrade leaves one per installed skill), but they
  are still found, so `--prune-duplicates` still previews and removes them.
- **`points_into_store` and `resolves_into_store` answer different questions.**
  The first reads one `readlink()` because it judges *broken* links, where
  there is nothing to resolve. The second follows the whole chain, because the
  live shape is `~/.gemini/skills/x -> ../../.claude/skills/x -> the store` and
  one hop lands in another agent's dir. It resolves **both sides**: on macOS a
  `$HOME` under `/var/folders` resolves to `/private/var/...`, so resolving
  only the target compares a real path against a nominal one and never matches.
  `store._already_links` is the third, and asks the narrowest question: does
  this link lead to *this skill's* store dir? `link_agents` leaves such a link
  exactly as written rather than re-creating it — which is what lets a
  reinstall succeed in a skills dir that refuses writes — so a link into the
  store that leads to a different skill is still replaced, and a chained link
  that resolves to the right copy is kept as it stands.
- **Antigravity CLI (`agy`) is Gemini's successor and, since 1.5.16, a
  native-store agent.** Its `CHANGELOG.md` (`google-antigravity/antigravity-cli`)
  for 1.5.16, released 2026-11-24, reads "Added discovery of user-global
  skills in `~/.agents/skills` ... with skills in `~/.gemini` taking
  precedence on name collisions"; 1.6.1 (2026-12-18) still lists
  `~/.gemini/antigravity-cli/skills` as a skill root. So it is `links_skills:
  false`, and the links boost made into `~/.gemini/antigravity-cli/skills`
  before that are the same skill in a second tier. The host documents
  *precedence*, not a warning, and both entries lead to the same store copy,
  so they are harmless: `agents.PRECEDENCE_ONLY` marks it, doctor says them
  as a note rather than an issue (counting them flipped every agy user's
  doctor to exit 1 on upgrade), and `boost heal --prune-duplicates` removes
  them. Its old dir is named in `agents.FORMER_DEFAULT_LINK_DIRS`, read as if
  `link-dirs.json` recorded it: boost linked agy from 2026-08-30 but has
  recorded the directories it links into only since 2026-10-20, and without the
  fact uninstall and quarantine left an unrecorded link dangling where no
  sweep looked. A lock row that still names `antigravity` is not "unwritten"
  either: `store.unwritten_materializations` skips it at user scope while
  agy is enabled and reads the store, and only it — a row naming `gemini`
  is reported as it always was. An agy older than 1.5.16 reads only its own dir:
  `boost config set agents.antigravity.links_skills true` links it again.
  The dir stays the CLI-scoped one, never the *shared* `~/.gemini/skills`:
  Gemini CLI reads that path too and already sees the same skills through
  the `~/.agents/skills` alias, so a link there costs a "Skill conflict
  detected" line per skill per session. Its rules arrive through the
  `gemini` agent, which already writes the `~/.gemini/GEMINI.md` Antigravity
  reads; its **workflow** surface is not wired up, because that format has not
  been verified against the real CLI, and this file does not record guesses
  (see `hookhost.py` for the standard: name the sources). Its MCP surface is:
  `core/mcphost.py` carries agy as the third host, and every argv there was
  read off `agy mcp <subcommand> --help` rather than inferred.

- **Codex is the second native-store agent, and the ChatGPT desktop app is the
  same program.** `/Applications/ChatGPT.app` has bundle id `com.openai.codex`,
  ships its own `codex` binary and launches it with `CODEX_HOME` — so it is one
  boost target, not two. Verified against Codex CLI 0.156.1 with `codex debug
  prompt-input`, which renders the literal `<skills_instructions>` block and its
  skill-roots table: the roots are `<project>/.codex/skills`,
  `$CODEX_HOME/skills`, **`$HOME/.agents/skills`**, `$CODEX_HOME/skills/.system`
  and `<project>/.agents/skills`. Three consequences:
  - The canonical store is already a root, so `links_skills: false` — a symlink
    would be redundant work, not extra coverage.
  - Codex **de-duplicates by resolved path and says nothing**, where Gemini logs
    a conflict. That is a different bug shape, so it gets its own flag:
    `dedupes_by_path`, which `store.duplicate_discovery()` reads to skip an
    agent where there is no symptom to report. Warning about an invisible
    duplicate is noise; the topology test that finds it is still right for
    Gemini.
  - Its rules surface is `AGENTS.md` (`rules.CONTEXT_FILES`, both scopes), and
    it has **no user-installable slash-command format** in 0.156.1 — no
    `~/.codex/prompts`, no `~/.codex/commands`, no prompt subcommand. That is
    finer than `skills_only` can express (which would drop rules too), so the
    `workflows` flag exists and `agents.workflow_agents()` is the set that
    honours it. `~/.codex/rules/*.rules` is the `execpolicy` command-approval
    DSL, not an instructions dir — don't write there. Its **MCP host is wired
    up** (`core/mcphost.py`, fourth row — see below) and so is its **hooks**
    host (`core/hookhost.py`, third row — the `timeout` units this file used
    to record as unestablished are **seconds**, measured; see below).
  - **Its dir is the one agent path that is not fixed**, hence the
    `${CODEX_HOME:-~/.codex}/skills` default and `paths.expand`'s leading
    `${VAR:-fallback}` syntax. Only a *leading* reference expands and nesting
    is not supported. `${VAR}` with no fallback and nothing in the environment
    **raises**, because both of the answers that do not raise were measured and
    both are worse: the shell's empty string turns `${NOPE}/skills` into
    `/skills`, refused with `PermissionError` on a normal box and created for
    real in a root container; and leaving the reference literal makes it
    *relative*, which produced `./${NOPE}/skills/brainstorming` under the
    working directory plus a lock row and an "Installed 1 new skill" line, so a
    second working directory got a second copy and nothing said why. An
    explicit `${NOPE:-}` still asks for the shell behaviour and still gets it,
    and `boost config set` keeps working with a broken value in the file, so
    the raise is not a lockout. Skills reach a relocated Codex either way — the
    store root follows `$HOME` — but a rule written to `~/.codex/AGENTS.md`
    when `CODEX_HOME` points elsewhere is a file that CLI never opens, reported
    as installed. `AGENTS.override.md` *replaces* the chain rather than merging
    into it, so unlike `claude-code` there is no `.local` file to use for
    project scope: a project rule goes into the committed `<repo>/AGENTS.md`,
    which Cursor also reads.
  - **A movable user dir must not move the *project* dir.**
    `scopes.agent_root` derives a repo dotdir from the configured skills dir —
    `~/.cursor/skills` -> `<repo>/.cursor` — which is right for every agent
    whose path is fixed. Codex's is not: with `CODEX_HOME` relocated, the
    derivation put the project copy in a `<repo>/<whatever>/skills` with no
    leading dot. Codex's repo-scope root is the literal `<project>/.codex/skills`
    whatever `CODEX_HOME` says, so that copy sits where the CLI never looks and
    the install still reports success; and `projectlock` records the path
    **relative to the repo**, so the *committed* lock carries one developer's
    environment variable to everyone who clones. So the spec *declares*
    `project_dir: ".codex"` and `agents.project_dotdir` prefers a declared name
    over the derived one — validating it as a single safe component first,
    since `config.json` is user-editable and the value is joined under the
    project base. Everything that builds a project path takes the override:
    `scopes.agent_root`/`skill_target`, `rules.rule_target` and
    `workflows.workflow_target` all accept `dotdir=`, and the callers in
    `core/store.py` (install, sync plan) and `commands/pkg.py` (the
    `--dry-run` preview) all pass `agents.project_dotdir(...)`. They have to
    agree: the orphan scan in `store.project_sync_plan` deriving while the
    install declares would report a clean tree over an unreferenced copy, and
    the preview would name a path the install does not write. Those two
    modules take the argument rather than calling `agents` themselves so they
    stay pure functions of their arguments — their unit tests pass literal
    paths and read no config.

- Per-agent *formats* differ and are pure functions in `core/`: `rules.CONTEXT_FILES`
  maps an agent with no rules dir to its context file (`claude-code` → CLAUDE.md /
  CLAUDE.local.md, `gemini` → GEMINI.md and `codex` → AGENTS.md for both
  scopes), and
  `workflows.TOML_COMMAND_AGENTS` marks agents whose slash commands are TOML.
  Gemini's `commands/` slot is `.toml` (`workflows.render_gemini_command`); its
  `agents/` slot stays verbatim Markdown. Getting that backwards produces a file
  the agent silently never loads.
- `core/mcphost.py` holds the per-host `mcp add`/`remove` grammar.
  **Antigravity CLI (`agy`) is the third host and Codex CLI is the fourth**,
  and one argv rule of agy's own
  bites: flags must come *before* `<name>` (a flag after it is rejected). The
  `--` boost also emits is agy's documented separator and, measured on 1.1.22,
  inert — agy never consumes an argument that *follows* the command, and
  rejects a dash-leading command with or without it. It
  has **no scope** — one global file at `~/.gemini/config/mcp_config.json`,
  inherited from Gemini CLI, so there is no `~/.antigravity` — which is why
  `has_scope()` exists and the success line drops "(scope: user)" for it. Its
  `add` **upserts** where Claude's errors on a duplicate name; that asymmetry
  is what made `--host auto` abort on a machine already registered with
  Claude.

  **Codex agrees with none of the other three outright, and the difference
  with teeth is the flag spelling**: `--env` is long-form only — `codex mcp
  add x -e A=1 -- cmd` exits 2 with "unexpected argument `-e` found", and its
  own tip ("to pass `-e` as a value, use `-- -e`") is about the command, not
  the option. So the env flag is a per-host spelling (`mcphost.ENV_FLAG`, an
  override table whose absent rows mean `-e`) rather than one constant. It
  takes flags on *either* side of the name (agy rejects one after it), puts
  `--` on Claude's side, and there it is load-bearing rather than decorative:
  with it a dash-leading command is stored verbatim, where agy rejects the
  same input. Like agy it has **no scope** (one global
  `$CODEX_HOME/config.toml`) and its `add` upserts. Two things about *where*
  it writes are its own, and both are in `config_home`: the default home is
  **`$HOME/.codex`, a subdirectory** where the other three are rooted at
  `$HOME` itself (`CONFIG_HOME_DEFAULT_REL`), and a **relative `CODEX_HOME`
  is honoured against the current directory** (`RELATIVE_CONFIG_HOME_CWD`) —
  the exact opposite of Claude Code, which refuses a relative
  `CLAUDE_CONFIG_DIR` outright. That last one is why they cannot share a
  branch: Claude's "relative → fall back to `$HOME`" would have reported a
  write contained when it lands wherever the user happened to be standing.
  One more asymmetry is on the removal side: `codex mcp remove <missing>`
  prints `No MCP server named 'boost' found.` and exits **0**, which contains
  "found" but never "not found", so `_NOT_REGISTERED` carries a second marker
  or `classify_result` reports a removal that never happened. All measured
  against codex-cli 0.156.1 on 2026-09-27.

  Claude and
  Gemini disagree on name position, the `--` separator, and whether unregister
  needs an explicit scope — all three verified against the real CLIs and pinned
  by `tests/unit/test_mcphost.py`. **boost emits the separator for all three,
  and Gemini is the one that takes it *after* the command.** boost emitted none
  for Gemini at all, on the theory that its trailing variadic would pass a `--`
  through as a literal argument; against the real CLI 0.61.0 it does not, and
  `unknown-options-as-args` rescues only options gemini does *not* know —
  `gemini mcp add` knows ten. So the canonical GitHub spec's bare
  `-e GITHUB_PERSONAL_ACCESS_TOKEN` was claimed by gemini's own `--env`
  (`nargs: 1`, taking the name as its one value) and vanished, exit 0. The
  `-e KEY=value` spelling is *relocated* rather than dropped — into gemini's
  own `env` map, out of the args docker reads — so the container is equally
  tokenless; say relocated, not dropped, when reading a real entry. A `-t http`
  in a spec's args rewrites the entry as `{"url": "npx", "type": "http"}`. Emit
  the separator unconditionally: `add x npx --` is accepted and stores
  `args: []`. Don't "simplify" them into one shape —
  **one function, four branches**, which is what `mcphost.add_argv` is. It is
  the only copy of the `mcp add` grammar, and it is the only copy because
  `mcpdecl.register_argv` (the install path, registering a server a *skill*
  declares) used to be a second one: it had a Gemini branch and a Claude
  fallthrough, so agy — the one host whose CLI rejects Claude's shape — got it
  on every install. A host with no branch now raises rather than inheriting
  Claude's, and `test_mcpdecl.py` asserts the two callers agree, parametrised
  over `hosts()`. Add a host in `add_argv`, not around it. The two `remove`
  calls, meanwhile, now agree — both carry `--scope user` — and they agree on
  purpose, rather than by neglect: Gemini needs the flag or its removal is a
  no-op against a user-scope entry, and Claude, which needs none, is handed one
  so the argv cannot reach `<cwd>/.mcp.json`, the one scope outside every
  `$HOME` and so the one `mcphost.escapes_home` cannot judge.
- **`core/hookhost.py` is the same idea for hooks, and three hosts have them.**
  `boost hooks` writes Claude Code's `~/.claude/settings.json` (the default,
  unchanged), or behind `--host` the `~/.gemini/settings.json` that Gemini CLI
  reads or the `$CODEX_HOME/hooks.json` that Codex CLI reads;
  `core/claude_settings.py` takes `host=` throughout and asks the table for the
  differences. The `hooks` key and the `{matcher, hooks: [{type, command,
  timeout}]}` block shape are *identical* across all three, which is exactly
  what makes the real differences easy to ship wrong. Gemini's three:
  - **`timeout` units.** Claude's is **seconds**; Gemini's is **milliseconds**
    (`DEFAULT_HOOK_TIMEOUT = 6e4`, fed straight to `setTimeout`). Callers pass
    seconds and `hookhost.hook_entry` converts, so boost's `--timeout 10` is ten
    seconds on both. Gemini's own `hooks migrate --from-claude` copies the number
    verbatim, which turns a 10-second Claude hook into a 10-**millisecond**
    Gemini one; don't copy that.
  - **Event names.** Only `SessionStart`, `SessionEnd` and `Notification` are
    spelled alike. `CLAUDE_TO_GEMINI` maps all ten Claude events explicitly and
    `tests/unit/test_hookhost.py` fails if one is missing. `SubagentStop` and
    `SubagentStart` map to **`None`** — Gemini has no sub-agents, so boost
    refuses the hook and says why. (The upstream `EVENT_MAPPING` means to fold
    them into `AfterAgent` but keys `SubAgentStop`, a spelling Claude never
    emits, so `migrate` writes an event Gemini can never fire.)
  - **The `name` field.** Gemini's hook config takes one — it is what
    `/hooks panel` shows and `/hooks enable <name>` targets — and Claude's does
    not. The `# boost:<name>` command marker stays the ownership mechanism for
    both; `name` is added on top for Gemini, never instead.
  A `matcher` is **not** translated: `boost hooks add` is not porting a config,
  so it stays host-native — for a Gemini tool event it is a regular expression
  over *Gemini* tool names like `run_shell_command`, and for a lifecycle event
  it is an exact string. All of this was established against Gemini CLI
  0.57.0's own bundle — the `docs/hooks/` it ships, the `HookEventName` list and
  `EVENT_MAPPING` in the bundled JS, and an observed `migrate` run — and those
  sources are named at the top of `hookhost.py` so the next person can re-check
  them against a newer release.

  **Codex's four are different differences, and two of them are not about the
  block at all.** Measured against Codex CLI 0.156.1 on 2026-09-27, from four
  sources named at the top of `hookhost.py` (`codex app-server
  generate-json-schema`; `strings` over the binary the ChatGPT app ships;
  observed `codex app-server` `hooks/list` runs; the 23 embedded draft-07
  schemas its `schema_loader.rs` reads):
  - **The filename is `hooks.json`**, not `settings.json` — the only host
    where it is not, hence `hookhost.settings_file`. A `hooks` key in a
    `settings.json` is a file Codex never opens, and nothing says so.
  - **The user root moves.** `$CODEX_HOME` relocates it and a *relative* value
    is honoured against the current directory — the measured grammar lives
    once, in `mcphost.config_home`. The **project** root does not move: it is
    the literal `<project>/.codex` whatever `CODEX_HOME` says. Because the
    variable is ambient, `claude_settings.escaping_path` refuses a user-scope
    write that lands outside this `$HOME` unless `--force` comes with it —
    the same hole `test_mcp_install_sandbox_home.py` closes for `mcp add`,
    where a sandboxed `HOME` does not move `CODEX_HOME` and a test run wrote
    into the developer's live `~/.codex`. The sweeps in `commands/bmad.py`
    **skip** such a host with a warning rather than inheriting the refusal:
    an aborted `bmad on` would leave Claude without its hooks either. So
    `boost bmad` carries its own `--force`, and needs to: `bmad doctor` reads
    the relocated file and reports the hook that will actually run, and
    without the flag no `bmad` command could act on what `doctor` had just
    reported. `_autopilot_on` resolves its host list **before** writing the
    personas, because that resolution is the only step that can refuse and
    refusing after `write_personas` left files on disk that
    `_set_scope_state` never recorded.
  - **`timeout` is in seconds**, agreeing with Claude and not Gemini. (Also
    measured: `timeoutSec` is the *wire* spelling only — as a config key it is
    ignored and the hook silently falls back to Codex's 600-second default.)
  - **Event names are matched exactly, and an unknown one is dropped in
    silence.** Twelve PascalCase events; `NotARealEvent` and `sessionstart`
    each produced no hook, no warning and no error. So Codex is
    `strict_events` in the table and `translate` returns `None` rather than
    taking Gemini's warn-but-add fallthrough — the "looks installed and never
    fires" failure this module exists to prevent. `CLAUDE_TO_CODEX` maps all
    ten Claude events explicitly; only `Notification` has no counterpart
    (Codex *has* both sub-agent events, which is why the refusal's "has no
    sub-agents" clause is now a per-host `no_counterpart_note` rather than one
    hardcoded sentence).

  Two more Codex facts shape the writer rather than the block. A hook's trust
  key is positional — `<sourcePath>:<event>:<group_index>:<handler_index>` —
  so a re-add that drops a group and appends a new one re-keys every group
  after it and voids the user's trust grant on each (measured: an untouched
  neighbour moved `:0:0` -> `:1:0`). `add_hook` therefore **replaces in
  place**, for every host: shuffling a file boost does not own was never a
  feature, only never load-bearing. And a new hook does not run until the user
  trusts it at startup, with project scope also needing `trust_level =
  "trusted"` — `commands/hooks.py` says so after a Codex add, because "added"
  alone is true and useless.

  **Hook stdin and stdout are schema-validated, and both schemas were read
  rather than assumed.** Every event has an embedded pair,
  `<event>.command.{input,output}`, each `"additionalProperties": false`. The
  output side carries `hookSpecificOutput` -> `<Event>HookSpecificOutputWire`
  with `additionalContext` and a required `hookEventName` pinned to that
  event's PascalCase `const`, so `hookhost.context_output`'s Gemini-shaped
  JSON is what Codex wants too — Claude's plain-text `SessionStart` shortcut
  is the one thing that does not carry over. The input side uses Claude's
  snake_case keys (`prompt`, `session_id`, `cwd`, `hook_event_name`) plus
  Codex's own `model`/`permission_mode`/`turn_id`, so `bmad._read_hook_stdin`
  needs no per-host branch. Both were worth measuring rather than inferring:
  `_host_command` ends every non-Claude hook in `2>/dev/null || true`, so a
  key spelled wrong on either side is a router that prints nothing, on every
  prompt, with no error anywhere.

`core/catalog.scan_dir` walks a tap's clone and classifies each file into one
of the three item kinds (see Non-obvious rules above); `core/store.py` owns
install, uninstall and sync — copying into the canonical store, symlinking into
each agent's skills dir, and updating the lock file.

- **A tap pin lives in `config.json`, and `boost update` is what makes it real.**
  `boost tap --at <sha>` used to check a commit out and record nothing, so the
  next `boost update` reset the clone to the default branch — measured on a
  two-commit fixture: tapped at `fb61736`, updated, `6206d22`. That silently
  invalidates any shard imported for the old commit (stale vectors, still
  present, no error), which is also the reason **search must never refresh taps
  in the background**: `_hint_stale_taps` reads one mtime
  (`paths.tap_refresh_marker`, stamped by `registry.update`) and prints one
  line rather than fetching. `registry.update` skips a pinned tap; `--force`
  moves it *and* drops the pin, because deciding to move a tap is deciding to
  stop holding it still. After any tap actually moves, `pkg._resync_vectors`
  asks the manifest whether a shard exists for the new commit — importing it
  costs a download instead of an hour of CPU — and says plainly when one does
  not.

- **The shard matrix is packed, not sliced, and 256 is a hard ceiling.**
  GitHub runs at most 256 matrix jobs per workflow, so `shards.yml` cannot take
  one job per registry once the scope is the ~460-registry catalogue — the run
  fails before a job starts. `scripts/shard_plan.py` bin-packs by the measured
  `est_items` (longest-processing-time-first), which matters because cost is
  uneven: the largest catalogued registry is 880 items against a median of 30,
  so slicing puts several giants in one job while others idle, against a
  6-hour per-job ceiling. Packing is deterministic on purpose — a rerun that
  repacked differently would re-embed registries whose shards were already
  published. A matrix entry is a **space-separated list**, split in Python
  inside the job, never by shell word-splitting.

- **A shard run reuses what it already published, and the manifest is how.**
  Every weekly run used to embed the whole catalogue (~9 job-hours) on
  ephemeral runners with no memory of last week, although registries move
  slowly. `shards.unchanged(manifest, commits)` returns the rows whose pinned
  commit is the tap's commit *now*; the build job removes those taps before
  `reindex --dense`, and the publish job fetches last week's manifest from the
  release and carries their rows forward verbatim (`publish_shards.py manifest
  --carry-forward`). Carry forward, not import-and-re-export: the assets are
  still on the release byte for byte (`gh release upload --clobber` replaces,
  never deletes), so re-exporting would re-upload ~300 MB of identical vectors
  a week. Three refusals keep it honest — an empty local commit is a failed
  clone, not a match; a manifest in another embedding space reuses nothing;
  and a row is carried only when the job's commit and the manifest's agree.
  **Silence is a fourth answer, not a synonym for "gone".** A `fail-fast:
  false` job that dies uploads neither shards nor an `unchanged` file, so the
  publish job hears nothing about its ~10 registries — and rebuilding the
  manifest from what arrived deleted their rows while `--clobber` kept their
  assets, measured on the 2026-09-20 release as 8 orphans and 245.5 MB, one of
  them the 199 MB shard that costs 2 h 07 m. `shards.unreported` carries a row
  nobody reported on and drops one that has left the catalogue (`--known`,
  defaulting to the bundled catalogue); both counts are printed, because a
  manifest that shrinks quietly is the bug.

- **A published shard is only importable while three things match, and every
  mismatch is silent if waved through.** `core/shards.py` fetches
  `manifest.json` from a rolling `shards-latest` **prerelease** on this repo —
  prerelease and `--latest=false` deliberately, so release-drafter (which
  resolves the next version from published non-prereleases), the shields badge
  in the README and setuptools-scm's `--match *[0-9]*` all keep ignoring it.
  The manifest carries the embedding *space* once at the top, so
  `shards.incompatible()` can refuse before downloading 129 MB; each row pins
  the registry *commit*, checked in `shards.sync` and again in
  `dense.import_shard`, because a stale shard makes `dense.build` mark that tap
  "reused" forever; and each row's *sha256* is verified over the bytes written.
  A shard URL off the manifest's own host is refused — a manifest names what
  boost downloads, so it must not widen where the download goes. `boost tap
  --at <sha>` exists for the commit rule: `boost quickstart` pins each registry
  to the commit its vectors describe rather than tapping HEAD and hoping.
  **Publish keyless vectors only** — a shard exported from a machine holding
  `VOYAGE_API_KEY` is 1024-d `voyage-4` and can only be imported *or queried*
  by another key-holder; `scripts/publish_shards.py manifest` refuses to
  describe two spaces in one file.

- **`sync` and `ingest` differ in which side is authoritative, and only one of
  them survives a republish.** `shards.sync` takes this machine's commits as
  given and asks whether a published shard happens to match — right on setup
  day, wrong a week later, because the weekly run republishes against whatever
  the registries moved to. So for most taps the answer becomes "no", and the
  user is told their vectors are stale with no way to act on it but hours of
  local CPU: `boost update` chases branch HEAD and `--force` chases it while
  dropping the pin, neither of which can land on a commit a manifest names.
  `shards.ingest` reads the manifest as the **target**: a row for a tap held at
  another commit is a reason to move the tap (`registry.retarget` — checkout
  then pin, never the reverse), and `boost update --shards` is the surface. Two
  invariants are load-bearing. **Download and verify before moving**: a move
  followed by a failed download leaves vectors stale but present, the failure
  that looks like nothing at all — `retarget` is injected so the ordering is
  testable without a git remote. **Skip on `built`, not on `commits`**:
  `dense.tap_commits()` says which commit the *vectors* were built at, and a tap
  matching on both is skipped without a download, which is the whole reason a
  weekly cron line costs one manifest fetch. A registry that dropped out of the
  manifest is left pinned where it sits — falling back to HEAD would invent a
  target no published vectors describe. And a tap that moves invalidates more
  than vectors: its catalog cache and the BM25 index name entries from the old
  tree, so `catalog.rebuild_tap` and `rag.build` run for anything that moved.

- **Search reads two mtimes and makes zero network calls, and cheapness is not
  the argument.** The manifest is ~170 KB, so an inline check would be
  affordable; acting on its answer means moving taps and downloading hundreds of
  megabytes, which cannot happen inside a sub-second search. So the most an
  inline check could ever produce is the one line `_hint_stale_shards` already
  prints for one `stat` — at the price of a round trip per query and
  unannounced egress. `paths.shard_sync_marker()` lives under `state/`, not
  `cache/`, because `boost clean` sweeps `cache/*.json` and would delete it,
  after which search would nag about vectors refreshed that morning. The shard
  hint suppresses the tap-age hint when it fires: its remedy moves the taps too,
  and two staleness lines under one result set is how a hint becomes noise.

**Search has two engines**, both in `core/`: `rag.py` is the always-on,
zero-dependency BM25 engine (full-content index, auto-builds on first
search — this is what the required `eval` gate floors at recall@k ≥ 0.78).
`dense.py` is optional dense/vector retrieval behind the `[rag]` extra —
**no API key required**: `embed.py` tries Voyage, then OpenAI, then a local
`BAAI/bge-small-en-v1.5` that ships with the extra, so a key is a quality
upgrade rather than the entry fee. When both engines are built, `retrieve_any`
fuses them with reciprocal rank fusion (`rag.rrf_fuse`, `RRF_K = 60`) and
reports `hybrid RRF`; it degrades to whichever single engine is ready, and to
BM25 alone otherwise. `dense.status()` names which of the three links (extra,
backend, built store) is missing — or `disabled`, a fourth state that is no
missing link at all but the `BOOST_NO_EMBED` kill switch, which sits **first**
in the ladder (`embed.provider()` reads it before any key, so every other
remedy is a measured no-op under it) and is excluded from `degraded`, so a
deliberate opt-out never moves doctor's exit code. `model-unavailable` is the
**last** rung: the store matches, but the local model could not be fetched or
loaded. `status()` reads a record of that failure and never probes, because
the probe *is* the 133 MB fetch. `core/localembed.py` keeps the record in
memory and in `cache/models/<rev>/unavailable.json`, and holds back the next
attempt for an hour (`RETRY_AFTER`): measured on a 5-chunk store, each search
paid one failed fetch (~3.6 s against 0.1 s) while doctor said "active".
`boost reindex --dense` retries at once, because it is the remedy the hint
names. `dense.ready()` still answers for the store alone. `dense.fix_hint()` maps
whichever state it is to the one next action — `boost doctor`, `boost search`
and the MCP `SEARCH ENGINE` line all read that same table, so they can't give
contradictory advice. The shard surfaces (`reindex --fetch-shards`, `update
--shards`, `quickstart` and the vector refresh in `boost update`) answer a refused
manifest through `shards.remedy()`, which hands back to that table, with the
whole status, whenever the store or a missing provider is the real answer.

**The dense store ranks twice, and `vec0` is why.** `sqlite-vec` has no ANN
index: a float32 `MATCH` scores *every* vector in the store, which on a real
750,416-chunk / 1024-d install is 3.08 GB and **28.2 s per query** — it was ~85%
of a 33.9 s `boost search`. So a query runs a coarse pass over
`vec_chunks_bin` (binary-quantized, one bit per dimension — 114 MB, Hamming) and
re-ranks the top `RESCORE_POOL` (2048) on their exact float32 vectors from
`vec_raw`. Measured: **28.2 s → 1.05 s at recall@60 = 1.000** — the same rows in
the same order. Both stages are required: the binary pass alone recovers 0.667
of the true top 60, so deleting the rescore as an "optimization" is a quality
regression, and `tests/unit/test_dense_quantized.py` fails if it goes.
`vec_raw` is an ordinary rowid-keyed table on purpose — `id IN (...)` against a
vec0 table plans as a full scan (256 point lookups measured 3.2 s), so the
rescore would cost more than the thing it replaced.

Consequences for code you write here:

- **`dim` must be a multiple of 8** for `bit[N]`, so `_quantizable()` gates the
  layout and a non-conforming width keeps the old float32 `vec_chunks`. The
  toy 3-d fixtures elsewhere in the suite are what keep that fallback covered;
  `tests/unit/test_dense_quantized.py` uses 8-d.
- **`dense.quantize()` migrates in place and re-embeds nothing** — it re-encodes
  vectors already on disk. It counts rows into `vec_raw` and refuses to drop
  `vec_chunks` unless the copy is complete, because re-embedding 750k chunks is
  a bill, not an inconvenience. `boost reindex --dense` runs it; `boost doctor`
  names a ready-but-unquantized store. **It costs disk**: a plain table pays
  overflow-page overhead on 4 KB blobs that vec0's packed storage does not, so
  the measured trade is **3.40 GB → 3.87 GB (+14%), in 1360 s**, peaking at
  ~2× while both copies coexist. Don't describe it as size-neutral — an earlier
  draft of this section did, from prediction rather than measurement.
- **Embedding reports progress and commits as it goes.** `dense.build` takes
  `on_progress(done, total)` and `_embed_and_store` commits every
  `_COMMIT_EVERY` rows. Both are bug fixes, not polish: a full catalogue is
  tens of thousands of distinct chunks under one fixed spinner label, which a
  user reported as a hang after hours; and every row used to land in a single
  transaction that committed after the last one, so an interrupt threw away the
  whole build. Periodic commits are safe because `build` deletes each changed
  tap's rows *before* re-inserting, so a partial store is replaced rather than
  doubled. The total counts **distinct** texts, not rows — 42.9% of chunks on a
  real install are repeats and are embedded once — so a progress total taken
  from row count would over-report the work.

- **Dense reuse is decided at TWO levels, and the second one is why `chunks`
  carries a `digest`.** A tap whose git commit is unchanged is skipped whole.
  A tap whose commit *moved* is not therefore changed: `_split_by_digest`
  compares each entry's `content` digest against the one stored beside its
  chunks, and only the entries that really differ are deleted and re-embedded.
  Measured on a real 464-tap install: 19 taps drifted in 6.85 h and re-embedded
  112,081 chunks for 659 chunks of actual change (**170x**), and **10 of the
  19 changed nothing boost indexes at all** — badge `.json`, star-history
  `.svg`, CI `.yml` — for 40.0% of the bill. Three rules make it safe, and
  each was a real bug waiting: an entry is reused only when **every** stored
  chunk carries the current digest, because a half-written entry must not be
  served as a mixture of two versions' vectors; `_prune_stale_entries` drops
  rows for entries the catalog dropped, which whole-tap deletion used to sweep
  for free; and a **missing digest is never a match**, because two absences
  are two unknowns. The digest travels in a shard too — without it an imported
  shard re-embeds on the next build, spending the CPU the download existed to
  save. The lookup is scoped by tap through the `chunks_tap` index: reading
  the whole table instead measured 3.75 s cold on a 657,587-chunk store, and
  ran even on the build where nothing had changed.

- **The store holds one vector per distinct embedding, and `chunks.vid` is the
  indirection.** Every chunk row used to own its own `vec_raw` blob and its own
  `vec_chunks_bin` row, so a paragraph vendored into 1,464 skills was stored
  1,464 times. Measured on a real 657,587-chunk / 384-d store: the vector rows
  collapse to **396,638 distinct** (39.7% repeats), vectors are 81.6% of the
  1,634 MB file, and sharing them is **1,634 → ~1,140 MB, 1.43x whole-store**.
  `chunks` still gets one row per copy — tap deletion is scoped through
  `chunks.tap`, so collapsing rows would strand a tap's vectors — and names its
  vector through `vid`; `vectors(vid, hash)` is the relation, and `vec_raw` /
  `vec_chunks_bin` / `vec_chunks` are keyed by `vid`. Four rules:
  - **The key is `sha256(embedding)`, never the text.** `export_shard` ships
    `snip` (`text[:200]`), so the full chunk text is in neither the store nor
    the shard and `import_shard` has nothing to hash — a `text_hash` column
    could never be filled in on the import path. The blob is equivalent by
    construction (a provider is deterministic) and answers the same question
    for a local build, an imported shard *and* the migration.
  - **Deletion collects the freed vectors after the row delete, never
    before.** `_delete_matching` used to drop vectors then rows, which was
    right while they were one-to-one. Asking first counts references that the
    very next statement removes, so every shared vector reads as live and
    survives for good — nothing later revisits it, because every sweep here is
    scoped through `chunks`. The answer is derived (`_gc_vectors`, one indexed
    probe per candidate through `chunks_vid`) rather than stored in a counter,
    so it cannot drift out of step with the rows it describes.
  - **Migration is in place, not an `INDEX_VERSION` bump**, following
    `quantize()`'s precedent — v3's bump was meant to be the last re-embed and
    reclaiming disk is not a reason to break that. `_adopt_vectors` runs inside
    `_ensure_schema` and is *structural only*: `vid = id` is the identity those
    numbers already had, so it reads no blobs. `deduplicate()` is the expensive
    half — `boost reindex --dense` runs it **after** `quantize()`, because
    quantize moves vectors one `rowid` at a time and refuses a store whose
    vector rows no longer match its chunk rows. The survivor of a cluster is
    its lowest id, so nothing is rewritten: the copies are deleted and
    `chunks.vid` redirected.
  - **A NULL `hash` is never a match.** Adopted rows carry no hash because
    nothing hashed them, and `vectors.hash` is UNIQUE *and* accepts NULL, so
    SQLite holds those unknowns apart. A build stores its own copy rather than
    claiming a vector it never compared — a missed saving `deduplicate()`
    reclaims, against a wrong answer nothing would notice. That UNIQUE index is
    also what makes "already done" cheap: two hashed rows provably cannot hold
    the same bytes, so one `hash IS NULL` probe decides whether the pass has
    anything to do.
  Reuse is now cross-build and cross-tap: `_embed_and_store`'s `seen` dict only
  ever collapsed copies inside one run, so a newly tapped mirror registry cost
  a full set of vectors for content already on disk. The invariant to assert is
  **not** a `chunks.id` ↔ `vec_raw.id` bijection (sharing breaks one direction
  by design) but the pair `tests/unit/test_dense_vector_dedupe.py` pins: every
  `chunks.vid` resolves, and every vector has at least one referent.

- **Nothing on the search path may count `chunks`.** `SELECT COUNT(*)` scans the
  `chunks_tap` covering index — 8,419 pages / 34.5 MB, measured 1.94 s — and
  both `ready()` and `status()` did it on every search, the latter only to word
  one muted hint. The total now comes from `meta["chunks"]`, emptiness from a
  `LIMIT 1` probe, and the scan only when `status(count=True)` asks. A store
  that never recorded a total reports `chunks: None`, **not 0**: `fix_hint`
  reads a zero as an unfinished install and would send that user to the one
  remedy that re-embeds everything.

`core/ai.py` wraps the opt-in LLM-assisted paths (`search --smart`, `explain`, `distill`, `infer`,
`absorb`, `evolve`, `simulate`, …), shelling out to the `claude` CLI or
`ANTHROPIC_API_KEY` when available and degrading to heuristics when not.

## Layout

- `boost_cli/data/` — shipped catalog data (generated)   · `scripts/` — build/gate tooling
- `tests/unit`, `tests/functional`, `tests/smoke.sh` — the three test tiers
- `docs/` — `index.html` (visual guide), `commands.html` (every flag, generated), `DEBUGGING.md`; `roadmap.html` is generated from `docs/roadmap/items/*.md` (see above)
BE BRIEF
