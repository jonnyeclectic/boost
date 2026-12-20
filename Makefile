# boost — test & quality gates
# `make check` is the full production gate: unit + functional with >=90%
# coverage, the shell-level smoke suite, >=80% mutation strength, and the
# Tier 1 retrieval-quality gate (golden-set recall@k).

VENV      := .venv
PY        := $(VENV)/bin/python
PYTEST    := $(VENV)/bin/pytest
# Sandboxed boost home for the Tier 1 eval corpus (gitignored) — keeps the
# pinned taps out of the developer's real ~/.boost.
EVAL_HOME := $(CURDIR)/.eval-home

.PHONY: venv test unit functional smoke coverage patch-coverage mutation lint check demo carousel clean-test eval eval-natural eval-ai eval-rec eval-stats eval-explain eval-tools eval-scan evals evals-baseline evals-golden evals-online audit dist-check bdd bench bench-cli fuzz post-deploy

# Every tool comes from a hash-pinned requirements/*.txt — the same files CI
# installs (see scripts/lock_toolchain.py). pip enforces the hashes, so a dev
# venv and a CI runner resolve to identical bytes. mutation-tools.txt is a
# superset of test-tools.txt, so installing it alone covers both; the two are
# never layered because pip enforces hashes across the whole resolution.
venv:
	python3 -m venv $(VENV)
	$(VENV)/bin/pip -q install -r requirements/mutation-tools.txt
	$(VENV)/bin/pip -q install -r requirements/coverage-tools.txt
	$(VENV)/bin/pip -q install -r requirements/lint-tools.txt
	$(VENV)/bin/pip -q install -r requirements/release-tools.txt
	$(VENV)/bin/pip -q install uv     # regenerates the locks; not itself locked

unit:
	$(PYTEST) tests/unit -q

functional:
	$(PYTEST) tests/functional -q

# pytest suites with the 90% coverage gate (fail_under in pyproject.toml,
# measured over statements AND branches)
test:
	$(PYTEST) tests/unit tests/functional --cov=boost_cli --cov-report=term-missing -q

coverage: test

# patch-coverage: gate coverage on the lines THIS branch changed vs main — the
# same check CI runs on every PR. Needs a diff base, so run it on a branch.
patch-coverage:
	$(PYTEST) tests/unit tests/functional --cov=boost_cli --cov-report=xml --cov-fail-under=0 -q
	$(VENV)/bin/diff-cover coverage.xml --compare-branch=origin/main --fail-under=80

# shell-level functional suite: drives the real shim end-to-end in a sandbox
smoke:
	bash tests/smoke.sh

# mutation testing over boost_cli/core with the unit suite; 80% kill gate
mutation:
	$(PY) scripts/mutation_gate.py --run --min 80

lint:
	$(VENV)/bin/ruff check boost_cli boost_langchain tests evals scripts
	$(VENV)/bin/mypy
	$(VENV)/bin/pyright
	$(VENV)/bin/lint-imports
	$(VENV)/bin/vulture boost_cli --min-confidence 80
	$(VENV)/bin/xenon --max-absolute F --max-modules E --max-average B boost_cli
	$(VENV)/bin/interrogate boost_cli/core
	$(VENV)/bin/refurb boost_cli
	$(VENV)/bin/codespell boost_cli boost_langchain docs README.md
	@# actionlint does not lint `run:` blocks itself — it shells out to
	@# shellcheck, and if shellcheck is not on PATH it skips them silently and
	@# still exits 0. So `make lint` could report a clean workflow lint having
	@# never looked inside a single script. shellcheck is pinned in
	@# requirements/lint-tools.in for exactly this; put $(VENV)/bin on PATH so
	@# actionlint finds it, and fail loudly rather than run a hollow check.
	@if command -v actionlint >/dev/null 2>&1; then \
	  if [ ! -x $(VENV)/bin/shellcheck ]; then \
	    echo "shellcheck missing from $(VENV) — actionlint would skip every run: block. Re-run 'make venv'."; exit 1; \
	  fi; \
	  PATH="$(CURDIR)/$(VENV)/bin:$$PATH" actionlint; \
	else echo "actionlint not on PATH — skipping (CI enforces it)"; fi
	@# zizmor: workflow SAST, and it was MISSING from this recipe entirely while
	@# CI's lint job ran it — so `make lint` could return 0 on a branch whose
	@# lint job was already red. That happened: .github/zizmor.yml suppresses
	@# accepted findings by file:LINE, adding a header comment to
	@# ci-failure-issue.yml moved its `on:` block from line 12 to 28, and the
	@# un-anchored `dangerous-triggers` finding went live. Nothing local looked.
	@# `--offline` because the impostor/ref audits need GitHub API access the
	@# dev sandbox proxy flakes on; CI runs it online.
	@if [ -x $(VENV)/bin/zizmor ]; then \
	  $(VENV)/bin/zizmor --offline .github/workflows/; \
	else echo "zizmor not in $(VENV) — skipping (CI enforces it)"; fi
	$(PY) scripts/build_registries.py --check
	$(PY) scripts/build_roadmap.py --check
	$(PY) scripts/build_command_reference.py --check
	$(PY) scripts/build_vex.py --check
	$(PY) scripts/lock_toolchain.py --check
	$(PY) scripts/a11y_check.py
	$(PY) scripts/page_budget.py
	$(PY) scripts/import_budget.py
	$(PY) scripts/perf_gate.py
	$(PY) scripts/check_anchors.py
	$(PY) scripts/check_required_checks.py
	$(PY) evals/make_golden.py --check

# Supply-chain CVE gate: fail on a known OSV/PyPI advisory in the project's
# dependency closure. Mirrors the pip-audit CI workflow; run before releasing.
audit:
	$(VENV)/bin/pip-audit --strict --progress-spinner off .

# Pre-publish package-metadata gate: build then validate the dist. Mirrors the
# package-metadata CI workflow; run before releasing.
dist-check:
	rm -rf dist
	$(PY) -m build
	$(VENV)/bin/twine check --strict dist/*
	$(VENV)/bin/check-wheel-contents dist/*.whl
	$(VENV)/bin/pyroma --min 8 dist/*.tar.gz

# Tier 1 retrieval quality gate over a pinned corpus (tests/eval/taps.txt).
# Part of `check` and required in CI (the lint job). Taps the pinned repos into
# a sandboxed $(EVAL_HOME) first (network on the first run; a sentinel skips
# re-tapping after), then floors FOUR metrics on BM25, not just recall.
#
# recall@k alone could not fail this build for a ranker that found the right
# answer every time and never ranked it first — recall@10 1.000 with hit@1
# 0.000 passed.
#
# The floors are calibrated against a TWENTY-tap corpus, not the six it used to
# be. Over the six (923 entries) BM25 scored 0.989 / 0.769 / 0.848 / 0.880;
# over twenty it scores 0.846 / 0.484 / 0.603 / 0.656, which is what
# tests/eval/baseline.json records at the current pins. Not the same golden
# set: the six-repo row is name-graded and HISTORICAL, measured before every
# row pinned an exemplar, and today's golden.jsonl cannot be scored over six
# taps at all (a pin naming a tap outside the corpus is a hard error). It is
# still re-derivable -- `git show e11a34f2:tests/eval/golden.jsonl` over a
# six-tap corpus reproduces it to three places. The
# second set is what a real user sees, so flooring against the first was
# measuring the corpus rather than the retrieval — three of the four old floors
# fail outright once the corpus is realistic. The four floors sit a margin
# under their measured values (7.8% / 17.3% / 13.7% / 11.6%), recall@k the
# tightest at 6.0 queries of 91: loose enough that a query or two cannot flake
# the build, tight enough that a collapse fails it. That margin is not uniform
# and never was -- it is a 2.21x spread, because the row moves with every
# monthly refresh and the floors deliberately do not. So it is quoted rather
# than asserted, and tests/unit/test_corpus_prose.py fails until the new
# spread is written here. Regression-vs-baseline stays relaxed
# (--regression-eps 1); the absolute floors are the real gate. (It was relaxed
# while the corpus tracked upstream HEAD. tests/eval/taps.txt pins a commit per
# row now, so that is no longer the reason.)
#
# ci.yml and eval-corpus-refresh.yml run this same eval_retrieval.py call.
# tests/unit/test_eval_corpus.py parses all three with the script's own parser
# and fails the build on any difference, -k and --golden included.
eval:
	PYTHON=$(PY) BOOST_HOME=$(EVAL_HOME) bash scripts/ensure_eval_corpus.sh
	BOOST_HOME=$(EVAL_HOME) $(PY) scripts/eval_retrieval.py --build -k 10 \
	  --fail-under 0.78 --floor hit@1=0.40 --floor MRR=0.52 --floor nDCG@k=0.58 \
	  --regression-eps 1

# The natural-language set (tests/eval/golden-natural.jsonl) over the same
# pinned corpus: 50 questions that describe a problem instead of naming the
# skill, graded by exemplar on every row. ADVISORY — ci.yml runs it with
# continue-on-error and it is not in `check`. The floors sit ~10% under the
# BM25 row tests/eval/baseline.json records (0.360 / 0.120 / 0.214 / 0.242 at
# the current pins; tests/unit/test_corpus_prose.py holds this quote to it).
# At 50 queries one query moves a metric by 0.02, one query of slack on hit@1,
# so a required gate would go red on corpus movement a refresh brings. A
# refresh that drops the row below a floor, or lifts it more than one query
# above the row that floor was set on, moves the floor with it, in both
# directions: tests/unit/test_eval_corpus.py names each one. The
# default --regression-eps (0.02) is kept on purpose: the corpus is pinned and
# the scores reproduce exactly, so a regression line here means the ranker
# moved. ci.yml and eval-corpus-refresh.yml run this same call;
# tests/unit/test_eval_corpus.py fails the build on any difference.
eval-natural:
	PYTHON=$(PY) BOOST_HOME=$(EVAL_HOME) bash scripts/ensure_eval_corpus.sh
	BOOST_HOME=$(EVAL_HOME) $(PY) scripts/eval_retrieval.py --build -k 10 \
	  --golden tests/eval/golden-natural.jsonl --fail-under 0.32 \
	  --floor hit@1=0.10 --floor MRR=0.21 --floor nDCG@k=0.23

# Tier 2a: LLM rerank lift over BM25 on the same golden set. Opt-in and
# key-gated — needs the `claude` CLI on PATH or ANTHROPIC_API_KEY; skips
# cleanly otherwise. Not part of `check` (network + cost).
eval-ai:
	$(PY) scripts/eval_retrieval.py --rerank -k 10

# Tier 2b: recommendation quality — heuristic vs `_ai_picks` over golden
# stacks, with a hard grounding gate (no off-shortlist / hallucinated picks).
# Same opt-in/key-gated contract as eval-ai; the heuristic arm always runs.
eval-rec:
	$(PY) scripts/eval_recommend.py --build -k 5 --fail-hallucination

# Tier 1b: statistical-significance testing between engines (ranx paired
# t-test). Opt-in — needs the [eval] extra (`pip install -e '.[eval]'`);
# degrades cleanly if ranx is absent. Runs over the pinned corpus like `eval`.
# Informational (no gate): tells you whether a metric gap is real or noise.
eval-stats:
	PYTHON=$(PY) BOOST_HOME=$(EVAL_HOME) bash scripts/ensure_eval_corpus.sh
	BOOST_HOME=$(EVAL_HOME) $(PY) scripts/eval_retrieval.py --build -k 10 --stats

# Tier 2c: explain-faithfulness (ragas, LLM-judged). Opt-in and key-gated —
# needs the [eval] extra plus a judge key (OPENAI_API_KEY, or ANTHROPIC_API_KEY
# with langchain-anthropic) and boost AI to generate the explanations. Skips
# cleanly when any piece is missing. Over the pinned corpus; out of `check`.
eval-explain:
	PYTHON=$(PY) BOOST_HOME=$(EVAL_HOME) bash scripts/ensure_eval_corpus.sh
	BOOST_HOME=$(EVAL_HOME) $(PY) scripts/eval_explain.py --fail-under 0.80

# Tier 3: tool-call BEHAVIOUR — does an agent call boost's tools when it
# should, and stay away when it should not. Tiers 1 and 2 grade what boost
# returns once it is asked; this grades whether it is asked, which is the step
# everything downstream depends on. Two numbers, never one: a floor on the
# should-call half AND a ceiling on the should-not-call half, because scoring
# call rate alone rewards an assertive surface — the capture core/mcp.py is
# written to avoid. Drives a real host and spends real tokens, so it is opt-in
# and OUT of `check`; degrades cleanly when no host is on PATH.
eval-tools:
	$(PY) scripts/eval_tools.py --runs 3

# Scanner precision and recall: injectscan over every SKILL.md in the pinned
# corpus, each HIGH rule held under the benign-rate ceiling recorded in
# tests/eval/scan_baseline.json, and every labelled rule required to catch each
# fixture in tests/eval/scan_malicious/. Opt-in and out of `check`: it needs
# the network to build the corpus. Regenerate the baseline after a pin move
# from the checkout root with
# `BOOST_HOME="$PWD/.eval-home" python3 scripts/eval_scan.py --write-baseline`.
eval-scan:
	PYTHON=$(PY) BOOST_HOME=$(EVAL_HOME) bash scripts/ensure_eval_corpus.sh
	BOOST_HOME=$(EVAL_HOME) $(PY) scripts/eval_scan.py

# Retrieval-quality gate over the HERMETIC golden set: recall@5/@10, MRR, and
# nDCG@5/@10 with graded (3/2/1) relevance, plus a paired-bootstrap regression
# test against the committed evals/baseline.json. Part of `check` and required
# in CI. Unlike `eval` above it needs no network and no API key: it generates
# its own corpus and taps it into a disposable BOOST_HOME under the system temp
# dir, so a metric moving can only mean the ranker moved.
evals:
	$(PY) scripts/eval_gate.py --run

# Re-pin evals/baseline.json to the current scores. Deliberate: it is how you
# accept a ranking change, so it must be a separate commit that says why.
evals-baseline:
	$(PY) evals/run_evals.py --save-baseline

# Regenerate evals/golden_set.json from evals/make_golden.py after editing the
# query table (`--check` runs in `lint` and fails on drift).
evals-golden:
	$(PY) evals/make_golden.py

# The same five metrics over the pinned REAL-registry corpus `eval` uses.
# Needs the network; reported, never gated — mirrors `tests/smoke.sh --online`.
evals-online:
	$(PY) evals/run_evals.py --online --faithfulness

# Opt-in Gherkin/BDD suite (tests/bdd) — additive to tests/functional, not a
# replacement. Needs the [bdd] extra (`pip install -e '.[bdd]'`); not part of
# `make check`.
bdd:
	$(VENV)/bin/behave tests/bdd/features

# Opt-in micro-benchmarks (tests/perf) for perf-sensitive core paths. Needs
# the [perf] extra (`pip install -e '.[perf]'`); not part of `make check` — a
# timing regression is informational, not a merge gate.
bench:
	$(PYTEST) tests/perf --benchmark-only -q

# Opt-in wall-clock benchmark of the real `boost` binary via hyperfine. Not
# part of `make check`; degrades cleanly (prints a skip message, exits 0) when
# hyperfine isn't installed (`brew install hyperfine`).
bench-cli:
	@if command -v hyperfine >/dev/null 2>&1; then bash scripts/bench_cli.sh; \
	else echo "hyperfine not on PATH — install via 'brew install hyperfine', skipping"; fi

# Opt-in coverage-guided fuzzing of the hand-rolled parsers (atheris/libFuzzer).
# Not part of `make check` — a fuzzer is a search, not a pass/fail gate; the
# scheduled `fuzz` workflow owns the long runs. Each target degrades cleanly to
# a seed-corpus pass when atheris is absent (it ships manylinux wheels only), and
# the seed pass also runs in the normal unit suite so the harnesses can't rot.
# FUZZ_SECONDS=60 make fuzz   to run longer.
FUZZ_SECONDS ?= 30
fuzz:
	@for t in fuzz_frontmatter fuzz_registry; do \
		echo "== $$t"; \
		$(PY) tests/fuzz/$$t.py tests/fuzz/corpus/$${t#fuzz_} \
			-max_total_time=$(FUZZ_SECONDS) -artifact_prefix=/tmp/ || exit 1; \
	done

# Health check for the PUBLISHED docs site: every page 200, every local asset and
# internal link resolves, and (with Chrome) no console errors or failed runtime
# requests. Not part of `make check` — it needs the network and the live deploy;
# the post-deploy workflow runs it after Pages republishes.
# BOOST_SITE=http://localhost:8000/ make post-deploy   to check a local serve.
BOOST_SITE ?= https://jonnyeclectic.github.io/boost/
post-deploy:
	$(PY) scripts/post_deploy_smoke.py --base-url "$(BOOST_SITE)" -v
	@if command -v node >/dev/null 2>&1; then BOOST_SITE="$(BOOST_SITE)" node tests/visual/console_check.mjs; \
	else echo "node not on PATH — skipping the console check (CI runs it)"; fi

# regenerate generated artifacts from their source (registries + roadmap boards)
generate:
	$(PY) scripts/build_registries.py
	$(PY) scripts/build_roadmap.py
	$(PY) scripts/build_command_reference.py
	$(PY) scripts/build_vex.py

# regenerate docs/demo.gif (brew install vhs)
demo:
	vhs docs/demo.tape

# regenerate all 8 docs/carousel/gifs/*.gif, one flagship command per group
carousel:
	for t in docs/carousel/tapes/*.tape; do vhs "$$t"; done

check: lint eval evals test smoke mutation
	@echo "== all gates passed =="

clean-test:
	rm -rf mutants .coverage htmlcov .pytest_cache
