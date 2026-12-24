#!/usr/bin/env python3
# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Split the mutation gate across parallel CI shards, and merge the results back.

The gate runs ~10.5k mutants over ``boost_cli/core`` and is the single longest
job in CI — measured at a median 37.5 minutes a shard over 169 real shard jobs,
against ~9 for the next-slowest job, so it alone sets how long a PR (and
therefore a release) waits.

mutmut's ``run`` accepts fnmatch patterns over mutant names
(``boost_cli.core.lockfile.x__skeleton__mutmut_1``), and each source file owns a
separate ``mutants/<path>.meta`` results file. Sharding *by file* therefore
produces disjoint outputs that merge by picking each file from the shard that
owned it — no per-mutant reconciliation.

Splitting one file
------------------
A file heavier than an even share is the floor on the critical path all by
itself, and ``store.py`` is 18.4% of every mutant in the repo. Mutant names are
addressable per *function*, though, so such a file is split into one unit per
top-level function and those units are packed independently.

Two properties keep that safe, and ``tests/unit/test_mutation_subfile_shards.py``
asserts both rather than trusting the reading:

* **Patterns stay disjoint.** ``...x_install__mutmut_*`` must not swallow
  ``install_from_path``; anchoring on the ``__mutmut_`` suffix is what prevents
  it. A file whose partition cannot be enumerated exactly — any class with
  methods, any duplicate name — is left whole rather than guessed at.
* **The merge still fails closed.** Every shard writes a ``.meta`` listing every
  key in the file, with ``None`` against the mutants it was not asked to run, so
  the merge unions them and a key is only "unrun" when it is ``None``
  everywhere. A function no shard was assigned therefore reddens the gate, which
  matters because mutmut counts an unrun mutant inside ``total`` and
  ``export-cicd-stats`` drops a file with no ``.meta`` from ``total``
  altogether — either would quietly gate on a subset.

Balance without a chicken-and-egg
---------------------------------
Ideal packing needs each file's mutant count, which you only learn by running
mutmut. Three weights, in order of preference:

1. Recorded **milliseconds**, written by ``weights`` from mutmut's per-mutant
   durations, both per file and per function. Time is what the critical path is
   made of, and it is *not* proportional to count — a ``store.py`` mutant
   re-runs a far larger covering test set than an ``ed25519.py`` one, and a
   survivor runs its tests to completion where a kill exits early.

   Measured, not assumed. Weighting by count balanced the shards to 1.08x of
   ideal *by count* while leaving them **2.24x** apart *by time*. The same
   proxy error repeats inside a file: across ``store.py``'s functions the
   per-mutant cost spans 0.273 s to 3.900 s (14.3x), and ``install`` alone is
   36% of the file's time from 12% of its mutants — so a count-apportioned
   split sent its shard to 8.9 minutes against a 4.8-minute sibling. Both
   levels are therefore weighted on measured time.

   Every weight must share a unit, since milliseconds run to five digits where
   counts run to three and one file weighted in time among files weighted in
   counts would take a shard to itself. A file with no recorded duration is
   therefore **imputed** at the measured mean rate rather than mixed in raw —
   and rather than disabling the tier outright, which proved far too brittle:
   on the first real run exactly one file of 46 came back short.

   (Balancing on time was pointless while a file was indivisible, since the
   floor was the heaviest file either way. Sub-file units are what make it
   worth doing, and the two together are what deliver: splitting alone moved
   the bottleneck from shard 0 to shard 3 rather than removing it.)
2. ``scripts/mutation_weights.json`` — real counts, written by ``weights`` after
   any full run.
3. Non-comment, non-blank lines. Correlates with the real count at r = 0.96,
   but ``store.py`` is ~1.5x denser in mutants than average, so a purely
   line-based split reaches about 3.8x where real counts reach 5.0x.

The weights file is an **optimisation, never a correctness input**: if it is
absent, stale, or missing a file, the planner falls back to lines for whatever
it doesn't know. A stale file costs balance and nothing else, which is why it
needs no freshness gate — unlike every other generated file in this repo.

The bound worth knowing: the largest *unit* is a floor on the slowest shard.
That used to be the largest file — ``store.py``, capping the useful speedup at
about 5.4x — and is now the largest unsplittable file, which at the committed
:data:`SHARDS` still fits inside an even share and so leaves the cap at the
shard count itself. ``plan --explain`` prints the cap, which files were split,
and the resulting per-shard loads.

Ratios, and the one question they cannot answer
-----------------------------------------------
Everything above is scale-free: the packer needs only that one unit is twice
another, so the weights can be in any unit that is consistent with itself, and
they are in summed per-mutant milliseconds. That was fine until it was asked a
question in a different unit. ``ci.yml`` caps each shard at ``timeout-minutes``,
twice: on the job, and lower on the step that runs ``mutmut run``, which is
nearly the whole job, so the step's cap is the one a slow shard reaches. A
cancelled shard fails the aggregate ``mutation`` job; a ``ci`` run that is
*cancelled* rather than *failed* does not satisfy ``publish.yml``'s
``conclusion == 'success'``; so a merge to main stops shipping, quietly. That
happened on the merge of #1015, with ``plan --explain`` reporting ``7391040``
against a ceiling written in minutes and nothing anywhere converting between
them.

:func:`runner_minutes` converts: a fixed preamble every shard job pays, plus
the serial weight divided by the parallelism the runner actually delivers —
see :data:`FIXED_MINUTES`, :data:`RUNNER_EFFICIENCY` and
:data:`TAIL_MULTIPLIER`, all fitted from real job timings rather than assumed.
``plan --explain --timeout-minutes N`` then answers the question directly and
exits non-zero when the answer is no;
``tests/unit/test_mutation_shard_count.py`` asks it of the committed pack on
every run, so a pack that would be cancelled fails in the ``test`` job in
milliseconds instead of 75 minutes into the matrix.

Usage
-----
  mutation_shards.py plan --shards N --index I   # patterns for one shard
  mutation_shards.py plan --shards N --explain   # the whole split + speedup cap
  mutation_shards.py plan --shards N --explain --timeout-minutes M
                                                 # ...and does it fit in M minutes?
  mutation_shards.py merge --shards N --into mutants results/*  # rebuild results
  mutation_shards.py merge --shards N --plan PLAN ...           # ownership from the plan
  mutation_shards.py weights --source mutants    # refresh the balance hints
  mutation_shards.py drift --candidate new.json # is a refresh worth a PR?
"""
from __future__ import annotations

import argparse
import ast
import contextlib
import json
import math
import re
import sys
from pathlib import Path
from typing import NamedTuple, cast

ROOT = Path(__file__).resolve().parent.parent
SOURCE = Path("boost_cli/core")
WEIGHTS = Path("scripts/mutation_weights.json")

#: How many shards the CI matrix runs. Python's copy of a number that is also
#: spelled in two workflows, pinned against them by
#: ``tests/unit/test_mutation_shard_count.py`` — ``timeout-minutes`` cannot be
#: read through ``${{ }}``, so the agreement is asserted rather than derived.
#: 18 since 2026-12-01 (owner decision): the free runner slots on GitHub Free,
#: so the full set runs in one wave instead of 26 in two. Its slowest tail
#: needed the mutate step's cap raised from 190 to 265 to keep 20% headroom
#: through the weight swing one refresh can bring, to 300 on 2026-12-02,
#: when the next re-pack's tail grew 10%, and to 330 on 2026-12-24, when the
#: mutant count had grown 22% since (#1510).
SHARDS = 18

#: ``mutmut``'s worker count on the runner. It defaults to ``os.cpu_count()``
#: and ``setup.cfg`` sets no ``max_children``, so on ``ubuntu-latest`` — 4 vCPU
#: — the mutant set runs four at a time.
RUNNER_WORKERS = 4

#: The fraction of those four workers the mutation phase actually keeps busy.
#:
#: **Fitted on the mutation phase alone, which is what made it a constant.**
#: A shard job is two things laid end to end: a fixed preamble every shard
#: pays whatever it was given (:data:`FIXED_MINUTES`), and ``Running mutation
#: testing``, which is the part that divides. The job log timestamps both, so
#: on 2026-10-09 every one of the 216 successful ``mutation-shard`` jobs whose
#: run still had its ``mutation-weights`` artifact (19 runs, 2026-10-02 to
#: 10-06) was graded on *its own run's* measured durations, summed over the
#: units that commit's pack gave it. Mutation-phase minutes over weight-minutes
#: has a median of **0.2550** -- **0.2528** over the 24 eight-shard jobs and
#: **0.2555** over the 192 twelve-shard ones, a 1% difference across a 1.5x
#: change of width. A free intercept comes back at 0.19 min (r^2 0.93), so the
#: phase really is linear through the origin. 0.2550 inverts to 3.92 busy
#: workers of 4, hence 0.98: mutmut's per-mutant durations are wall time
#: measured four at a time, so they already carry the contention, and the
#: phase has almost nothing left to lose.
#:
#: **The 0.814 this replaced was the fixed cost, folded into a ratio.** It was
#: fitted on whole jobs, so it charged the preamble to the weight, and a
#: preamble charged per weight-minute shrinks when a width spreads the weight
#: thinner -- which is exactly the error the twelve-shard re-check found
#: (eight implied 0.832, twelve 0.593). With the preamble taken out, both
#: widths agree to 1%.
RUNNER_EFFICIENCY = 0.98

#: Minutes every shard job pays before its first mutant, however few it holds.
#:
#: Measured, from the same job logs: the job's duration minus its ``Running
#: mutation testing`` phase -- checkout, setup, ``pip install``, ``Generating
#: mutants`` (~0.9 min, every shard mutates all 67 files), ``Running stats``,
#: the clean and forced-fail runs. ``Running stats`` is mutmut's own run of
#: ``tests/unit`` under its tracing trampolines, and it is the term that moves.
#: Over 861 successful jobs since 2026-09-26 the preamble's median was **5.1
#: min at six shards** (552 jobs), **10.0 at eight** (80) and **12.9 at
#: twelve** (229), and the step to eight happened within the hour the width
#: changed, with stats going 2.6 -> 6.9 min (medians) across consecutive main commits
#: ``8995f246`` (six shards) and ``e9718617`` (eight).
#:
#: **That growth was a bug in the suite, not a cost of width.** #1023 (the
#: eight-shard change) added ``tests/unit/test_mutation_shard_count.py``, whose
#: real-tree tests pack ``ROOT`` -- and inside ``mutants/`` ``ROOT`` is mutmut's
#: rewritten copy, where ``store.py`` alone is 16 MB of mutant variants against
#: 164 KB of source. Measured locally on that copy, the file takes **246 s**,
#: 245 of them in its five real-tree tests, where the whole file takes 8 s on
#: the checkout -- and 1 s in ``mutants/`` once they skip. Why it grew
#: from eight shards to twelve is not measured: the fifth real-tree test
#: arrived in the same commit as the twelve-shard change (58ace415) and alone
#: took 99 s there, so width and that test are confounded. Those tests read
#: ``scripts/`` only, which is never
#: mutated, so they kill nothing in the gate. They now skip inside
#: ``mutants/`` exactly as ``test_mutation_subfile_shards.py``'s already did.
#:
#: **So the committed value is the preamble without them**: 5.5 min, the
#: median over the 124 six-shard jobs of 2026-10-01/02, the last runs before
#: those tests reached the baseline (all 552 six-shard jobs: 5.1). It is the
#: one figure here that describes a tree no CI run has executed yet -- the
#: suite has grown a little since -- so re-measure it from the first runs after
#: this lands (job minus ``Running mutation testing``, from the log
#: timestamps) and raise it if the preamble came back above it.
#:
#: **A fixed term is what makes widening honest.** Through the origin, every
#: added shard divided the whole job; now it divides only the part that
#: divides, so the predicted tail approaches ``FIXED_MINUTES x
#: TAIL_MULTIPLIER`` instead of zero however many shards are added.
#: ``tests/unit/test_mutation_shard_count.py`` carries the figures.
#:
#: **Re-measured cold, 2026-10-20: 7.1.** CI run 39357937728 (head
#: ``525611de``, sixteen shards, a cold cache -- the key hashes ``tests/``, so
#: every release-train push is cold) logged the preamble, job start to
#: ``Running mutation testing``, at a median **7.09 min** over its fifteen
#: successful shards, range 4.36-8.65. That is above 5.5, so it is raised as
#: the paragraph above asks. The same run confirms the divided term: each
#: shard's own summed mutmut durations / 4 match its mutation phase at a
#: median 0.970 of the four workers (0.939-0.989), against the 0.98 committed.
#:
#: **Re-measured again, 2026-10-22: 10.0.** The 25 successful shard jobs of
#: main run 39729763526 (head ``c45107e8``) and PR #1225's run 39750022044
#: (head ``553b69ae``), both sixteen shards and cold, logged the preamble at a
#: median **9.98 min**, range 6.60-15.57, so it is raised again. The divided
#: term held once more: mutant time / 4 against the mutation phase, median
#: 0.973 (0.922-0.990). Most of the preamble is mutmut's ``Running stats``
#: pass, a median 6.2 min in those logs. The rest is generation, about 2.1,
#: and the clean and forced-fail runs, about 1.7. Why stats grew back toward
#: the 6.9 it reached with the planner tests in it has not been measured. The
#: ci.yml block above ``timeout-minutes`` has the rest of that re-pack.
#:
#: **Kept at 10.0 on 2026-11-04, though the median fell, because the floor
#: shard pays more.** Over 168 successful full-shard jobs of seven runs
#: (2026-11-02..04, listed in ci.yml) the preamble's median was 4.80 min. It
#: depends on what the shard holds. The 154 jobs whose shard held a
#: whole-file unit paid a median 4.54 (2.30-12.16). The 14 whose shard held
#: only per-function units paid 11.30 (7.68-12.00). Nearly all of the
#: difference is in mutmut's ``Running clean tests``, a median 7.88 min
#: against 1.72. That run is the whole unit suite, because no pattern of such
#: a shard matched a stats key (see :func:`sentinel_for`, which now gives it
#: one). This constant has not been re-fitted since; that needs the preamble
#: measured from a run with the sentinels. On the 2026-11-03 weights the
#: floor shard is ``store.install`` alone, one of those, so 10.0 is 1.3 min
#: under what that shard pays. At 11.3 its tail would be 136.9 min, 72% of
#: the mutate step's 190 against 71% at 10.0, so the verdict does not move.
#: Lowering this to the overall median would score the floor shard 6.5 min
#: short of its own preamble.
FIXED_MINUTES = 10.0

#: How much worse the *worst* run of a shard is than that shard's median.
#:
#: The mean is not what fails. Per-run totals vary by only 1.34x, but an
#: individual shard against its own median ranges 1.10x (shard 3) to **1.91x**
#: (shard 2: median 38.0 min, worst 72.5) — one slow runner inside an otherwise
#: ordinary run. The cap is reached by that tail, so the headroom check is
#: scored against it and not against the median.
#:
#: It is a *measured* multiplier, and under the fixed-cost model it comes
#: **2.7 min short** of the observed worst case, on the unsafe side: six
#: shards' median is 5.1 + 31.4 = 36.5 min (the preamble six-shard jobs
#: measured, plus the divided phase; observed 37.5), and x 1.91 is 69.8,
#: against a real worst job of 72.5 — which is 97% of
#: ``timeout-minutes: 75``. The through-origin model this replaced predicted
#: 72.2 there, because its ratio had been fitted at six. The miss is the 1.0
#: min the median comes in low, carried by the multiplier; what absorbs it is
#: :data:`HEADROOM`, not this constant — 69.8 is still far over the 60-minute
#: budget, so that pack is called TOO TIGHT either way. That is the
#: cancellation this constant exists to predict, and at the time it was
#: observed nothing printed a number anyone could have compared to the cap.
#:
#: It multiplies the whole job, preamble included, and that is measured too:
#: the preamble is not steadier than the phase it precedes. Within a run its
#: worst/median is a median 1.34 at six and 1.82 at twelve, against 1.26 and
#: 1.33 for the mutation phase.
#:
#: **Still conservative at twelve, and that is now load-bearing.** The
#: worst-in-run ratio of whole jobs is a median 1.51 and at most 1.64 over
#: the sixteen complete twelve-shard runs on record, against 1.49 at eight
#: and the 1.91 committed.
#:
#: **Exceedance is routine, and it is not this multiplier's doing.** Replay
#: each run's gate as it actually stood — that commit's own script and its
#: own ``mutation_weights.json`` — and the predicted tail has been beaten at
#: four of the six runs on record::
#:
#:     e9718617  8 shards   54.2 predicted   55.3 worst   +1.1
#:     6aef52c4  8 shards   54.2 predicted   54.6 worst   +0.4
#:     dd416340  8 shards   54.2 predicted   63.1 worst   +8.9
#:     f3f87c5b  8 shards   54.2 predicted   52.8 worst   -1.4
#:     58ace415  12 shards  54.4 predicted   55.8 worst   +1.4
#:     d7027cf8  12 shards  54.4 predicted   52.5 worst   -1.9
#:
#: The largest miss on record is **8.9 min, at eight shards**, not anything
#: twelve did. That is worth stating because the tempting reading of the
#: twelve-shard data is that twelve is where the tail estimate first broke,
#: and it is not — the figures are only striking at twelve because that is
#: the width someone went and looked at. (Six was beaten too, 72.2 against
#: 72.5, by 0.3 min at its own fit point under the old model, and by 2.7
#: under this one -- see above.) Two separate things are going on and they
#: must not be run together: every run in that table was scored on weights
#: measured at the *previous* width, which is a lag, and the median under the
#: multiplier did not divide the way a model through the origin said, which
#: was a shape problem — :data:`FIXED_MINUTES` is the fix for the second.
#: Neither is this constant.
#:
#: **Not re-fitted on the 2026-10-20 cancellations, deliberately.** Run
#: 39357937728 spread 21.8 to 73.4 min (shard 14 cancelled at 75) on a pack
#: whose weights all agreed to 0.01%. That 3.4x was imbalance, not runner
#: noise: shard 12's mutation phase was 66.7 min against 65.7 of its own
#: measured mutant time / 4, while ``plan`` had given it ~24. The weights
#: had lost ``store.py``'s timing (see :data:`NO_TESTS_EXIT`). Re-fitting
#: the multiplier on that run would launder a weights bug into this constant.
#: Being over-estimated is what kept the gate as honest as it
#: stayed while the median came apart, so do not re-fit it downward on the
#: 1.60-1.63 evidence: two runs is not the 28 samples a shard it was fitted
#: over, and the margin is currently doing real work.
TAIL_MULTIPLIER = 1.91

#: Fraction of the mutate step's ``timeout-minutes`` the predicted tail may
#: reach before ``plan --timeout-minutes`` calls the pack unsafe. 0.80 leaves
#: the slowest shard a fifth of the cap in hand; the pack that was cancelled
#: scored 0.97.
HEADROOM = 0.80

#: "No override is in force", which is a different state from "the override is
#: no file at all" — ``None`` has to stay available as a value, because that is
#: how ``drift`` compares against a checkout with no committed hints.
_UNSET = object()

#: Read the weights from here instead of ``root / WEIGHTS``, while set.
#:
#: ``drift`` has to pack the same source tree twice — once on the committed
#: hints and once on a freshly measured candidate — and score both packs
#: against the candidate. Every loader below resolves the file from ``root``,
#: so without this the only way to ask the second question would be to
#: overwrite the committed file mid-comparison: destructive in a checkout, and
#: in a test a global side effect that leaks into whatever runs next.
_WEIGHTS_OVERRIDE: Path | object | None = _UNSET


@contextlib.contextmanager
def using_weights(path: Path | None):
    """Resolve weights from ``path`` for the duration of the block.

    ``None`` means "no weights file at all", which is how the fallback tiers
    are exercised without deleting anything.

    Restores its predecessor rather than clearing, which is what a context
    manager owes its caller and not an observation about ``drift`` — measured,
    ``drift`` never reaches a depth above one. Resetting to the unset state
    would make the manager safe only at the outermost level, which is the kind
    of contract that holds until the first caller wraps it.
    """
    global _WEIGHTS_OVERRIDE
    previous = _WEIGHTS_OVERRIDE
    _WEIGHTS_OVERRIDE = path
    try:
        yield
    finally:
        _WEIGHTS_OVERRIDE = previous


def weights_path(root: Path) -> Path | None:
    """The weights file in play, or ``None`` for "there is no weights file".

    ``None`` is a value the callers already handle: a missing hints file is the
    ordinary state of a fresh checkout, so every loader below returns empty for
    it rather than raising.
    """
    if _WEIGHTS_OVERRIDE is _UNSET:
        return root / WEIGHTS
    return cast("Path | None", _WEIGHTS_OVERRIDE)


def line_weight(path: Path) -> int:
    """Non-comment, non-blank lines — the fallback stand-in for a mutant count.

    Never returns 0: a file with no code still costs a process spawn, and a
    0-weight file would make the packing order ambiguous between runs.
    """
    n = 0
    with open(_as_path(path), encoding="utf-8") as fh:
        for line in fh:
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                n += 1
    return max(n, 1)


def _mapping(data: dict, key: str) -> dict:
    """``data[key]`` when it is a mapping, else ``{}``.

    The top-level ``isinstance(data, dict)`` check is not enough on its own:
    ``{"millis_by_file": []}`` parses, is an object, and then raises
    ``AttributeError: 'list' object has no attribute 'items'`` from inside the
    planner. ``.get(k, {})`` does not cover it either, and ``.get(k) or {}``
    covers only the falsy cases — an explicit ``null`` and an empty list, but
    not ``[1]`` or ``"x"``. Every loader goes through here so the four of them
    cannot drift apart again.
    """
    value = data.get(key)
    return value if isinstance(value, dict) else {}


def load_weights(root: Path) -> dict[str, int]:
    """Real mutant counts, if a previous run left any. Missing file is normal."""
    path = weights_path(root)
    if path is None or not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        # A valid JSON document that is not an object — `[]`, `null`, a bare
        # number. Only a *parse* failure was caught above, and `data.get(...)`
        # on a list raises AttributeError straight out of the planner: a crash
        # in a tier whose whole contract is that a corrupt file is survivable.
        # `_mapping` covers the same hazard one level down.
        return {}
    counts = _mapping(data, "mutants_by_file")
    return {k: int(v) for k, v in counts.items() if isinstance(v, int) and v > 0}


def load_symbol_weights(root: Path) -> dict[str, dict[str, int]]:
    """Recorded per-function mutant counts, if a previous run left any.

    Same contract as ``load_weights``: advisory, and a missing or corrupt file
    is normal rather than fatal — a stale hint costs balance, never correctness.
    """
    path = weights_path(root)
    if path is None or not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        # A valid JSON document that is not an object — `[]`, `null`, a bare
        # number. Only a *parse* failure was caught above, and `data.get(...)`
        # on a list raises AttributeError straight out of the planner: a crash
        # in a tier whose whole contract is that a corrupt file is survivable.
        # `_mapping` covers the same hazard one level down.
        return {}
    out: dict[str, dict[str, int]] = {}
    for name, syms in _mapping(data, "mutants_by_symbol").items():
        if isinstance(syms, dict):
            out[name] = {s: int(v) for s, v in syms.items()
                         if isinstance(v, int) and v > 0}
    return out


def load_symbol_durations(root: Path) -> dict[str, dict[str, int]]:
    """Recorded per-FUNCTION run time in milliseconds, if a previous run left any.

    The share basis that matters inside a split file. Mutant count is a poor
    proxy for time *within* a file as much as across the repo: measured over
    ``store.py``, per-mutant cost ranges 0.273 s to 3.900 s across its functions
    — a 14.3x spread — and ``install`` alone is 36% of the file's time from 12%
    of its mutants. Apportioning by count therefore under-weights it badly, and
    a shard that drew it ran 8.9 minutes against a 4.8-minute sibling.
    """
    path = weights_path(root)
    if path is None or not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        # A valid JSON document that is not an object — `[]`, `null`, a bare
        # number. Only a *parse* failure was caught above, and `data.get(...)`
        # on a list raises AttributeError straight out of the planner: a crash
        # in a tier whose whole contract is that a corrupt file is survivable.
        # `_mapping` covers the same hazard one level down.
        return {}
    out: dict[str, dict[str, int]] = {}
    for name, syms in _mapping(data, "millis_by_symbol").items():
        if isinstance(syms, dict):
            # `v > 0` is False for NaN but True for Infinity, which json
            # reads and int() refuses: a float must be finite (isfinite itself
            # overflows on a huge int, so ints skip it), or a hint crashes the plan.
            out[name] = {s: int(v) for s, v in syms.items()
                         if (isinstance(v, int) or (isinstance(v, float) and math.isfinite(v)))
                         and v > 0}
    return out


def load_durations(root: Path) -> dict[str, int]:
    """Recorded per-file RUN TIME in milliseconds, if a previous run left any.

    Time is the quantity the critical path is actually made of, and it is not
    proportional to mutant count: measured throughput across this repo spans
    3.39 to 14.19 mutants/second, because a ``store.py`` mutant re-runs a far
    larger covering test set than an ``ed25519.py`` one, and a survivor runs its
    tests to completion where a kill exits early.

    Balancing on seconds was pointless while a file was indivisible — the floor
    was the heaviest single file either way, which is why the planner shipped
    counting mutants. Sub-file units remove that floor, so time-weighting now
    changes the answer.
    """
    path = weights_path(root)
    if path is None or not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        # A valid JSON document that is not an object — `[]`, `null`, a bare
        # number. Only a *parse* failure was caught above, and `data.get(...)`
        # on a list raises AttributeError straight out of the planner: a crash
        # in a tier whose whole contract is that a corrupt file is survivable.
        # `_mapping` covers the same hazard one level down.
        return {}
    out = {}
    for name, ms in _mapping(data, "millis_by_file").items():
        if isinstance(ms, (int, float)) and ms > 0:
            out[name] = int(ms)
    return out


def weight_fn(root: Path):
    """Weight one file, preferring the most faithful signal available.

    Milliseconds are used only when EVERY mutatable file has a recorded
    duration, and otherwise not at all. That is not caution for its own sake:
    milliseconds run to five digits where counts and line totals run to three,
    so one file weighted in milliseconds among files weighted in counts would
    outweigh the whole rest of the repo and take a shard to itself. Counts and
    lines are interchangeable per-file because they share a scale; time is not,
    so it is all-or-nothing.
    """
    millis, imputed, use_millis = _millis_basis(root)
    recorded = load_weights(root)

    def weight(root_: Path, path: Path) -> int:
        name = rel_name(root_, path)
        if use_millis:
            return millis.get(name) or imputed.get(name) or line_weight(path)
        return recorded.get(name) or line_weight(path)

    return weight


def weight_unit(root: Path) -> str:
    """``"ms"`` when :func:`weight_fn` is weighting in milliseconds, else ``""``.

    It exists so a *caller* can label a number it did not compute. `drift`
    printed every load as minutes, but a weight is only milliseconds when
    every mutatable file is covered — a candidate carrying `millis_by_file`
    and no `mutants_by_file` falls back to line counts, and the table then
    read "0 min" directly above a paragraph reporting 660. The decision lives
    in `_millis_basis` and both functions ask it, rather than being written
    out twice and drifting.
    """
    return "ms" if _millis_basis(root)[2] else ""


def _millis_basis(root: Path) -> tuple[dict[str, int], dict[str, int], bool]:
    """``(measured, imputed, use_millis)`` — the time-weighting decision."""
    millis = load_durations(root)
    files = [f for f in source_files(root) if not is_init(f)]
    recorded = load_weights(root)

    # A file with no recorded duration is IMPUTED from the measured mean rate
    # (milliseconds per mutant across everything that was measured) rather than
    # disabling time-weighting for the whole repo. Requiring a complete record
    # was too brittle to be useful: on the first real run exactly one file of 46
    # came back short, which under an all-or-nothing rule would have silently
    # dropped the planner back to counting mutants. Imputing keeps every weight
    # in the same unit, which is the property that actually matters.
    imputed: dict[str, int] = {}
    if millis:
        measured_ms = sum(millis[n] for n in millis if n in recorded)
        measured_mutants = sum(recorded[n] for n in millis if n in recorded)
        rate = (measured_ms / measured_mutants) if measured_mutants else 0
        for f in files:
            name = rel_name(root, f)
            if name in millis:
                continue
            # Prefer its mutant count at the measured rate; fall back to lines
            # scaled the same way when even the count is unknown.
            basis = recorded.get(name) or line_weight(f)
            imputed[name] = max(round(basis * rate), 1) if rate else 0
    use_millis = bool(millis) and all(
        rel_name(root, f) in millis or imputed.get(rel_name(root, f))
        for f in files)
    return millis, imputed, use_millis


def source_files(root: Path) -> list[Path]:
    """Every mutatable file, RECURSIVELY.

    mutmut walks ``source_paths`` with ``os.walk``, so a subpackage
    (``boost_cli/core/rag/bm25.py``) is mutated even though it is not a direct
    child. A non-recursive glob here would be worse than it sounds: those
    mutants would be assigned to no shard, merge would not notice them missing,
    and ``mutmut export-cicd-stats`` drops a file with no .meta from ``total``
    altogether — so the score would be computed over a subset and the required
    check would report PASS. That is fail-OPEN, the exact opposite of what the
    rest of this file guarantees, which is why the layout is asserted at merge.
    """
    return sorted((root / SOURCE).rglob("*.py"))


def rel_name(root: Path, path: Path | Unit) -> str:
    """Key files by their path under the source root, not by basename.

    ``core/util.py`` and ``core/rag/util.py`` are different files with the same
    name; keying on ``path.name`` would silently conflate them.
    """
    return _as_path(path).relative_to(root / SOURCE).as_posix()


def is_init(path: Path) -> bool:
    return _as_path(path).name == "__init__.py"


class Unit(NamedTuple):
    """One schedulable slice of work: a whole file, or one function in it.

    ``symbol is None`` means the whole file, which is what every file was before
    sub-file splitting existed and what all but the largest still are.
    """

    path: Path
    symbol: str | None = None

    @property
    def name(self) -> str:
        """The file's basename, so a Unit reads like the Path it replaced."""
        return self.path.name


def _as_path(path: Path | Unit) -> Path:
    """Accept a Unit wherever a Path is expected.

    ``pack`` returns Units now, but the identity helpers below are about the
    *file* and are called with both. Unwrapping in one place keeps every caller
    from having to know which it is holding.
    """
    return path.path if isinstance(path, Unit) else path


def top_level_symbols(path: Path) -> list[str]:
    """The function names a file's mutants can be addressed by, or [].

    mutmut generates one ``x_<name>__mutmut_<n>`` per *function*, so the set of
    top-level functions is the complete partition of a module's mutants — but
    only when nothing else in the module can carry one. Returning [] disables
    splitting for that file, which is always safe: it just stays whole.

    Bails out on any class with a method body. mutmut mangles a method's name
    differently from a plain function, and guessing wrong would produce a
    pattern that matches nothing — leaving those mutants unrun, which merge
    would then (correctly, but unhelpfully) turn into a red build. A file we
    cannot partition provably is a file we do not split.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return []
    names = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.append(node.name)
        elif isinstance(node, ast.ClassDef) and any(
                isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
                for m in node.body):
            return []
    # Duplicate names (a conditional redefinition) would make two units share
    # one pattern, so both shards would run the same mutants and one would
    # overwrite the other's results.
    if len(names) != len(set(names)):
        return []
    return names


def symbol_weight(path: Path, symbols: list[str]) -> dict[str, int]:
    """Per-function weight, by body size — the same stand-in ``line_weight`` uses.

    Recorded per-symbol mutant counts are preferred when a previous run left
    them (see ``cmd_weights``); this is the bootstrap, so the first split is
    already roughly balanced rather than waiting on a measured run.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return {}
    out = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.name in symbols:
            out[node.name] = max((node.end_lineno or node.lineno) - node.lineno, 1)
    return out


def units_for(root: Path, path: Path, ceiling: int) -> list[Unit]:
    """Split `path` into per-function units when it alone exceeds `ceiling`.

    ``ceiling`` is the ideal per-shard load. A file lighter than that can never
    be the critical path on its own, so splitting it only adds scheduling noise;
    a file heavier than it *is* the floor until it is split. That is the whole
    finding this implements — store.py is 18.4% of all mutants, so with six
    shards no packing of whole files can beat it.
    """
    weight = weight_fn(root)(root, path)
    if weight <= ceiling:
        return [Unit(path)]
    symbols = top_level_symbols(path) or measured_partition(root, path)
    if len(symbols) < 2:
        return [Unit(path)]        # nothing to split it into
    return [Unit(path, s) for s in symbols]


def measured_partition(root: Path, path: Path) -> list[str]:
    """``top_level_symbols`` again, for a module a *measured run* has cleared.

    That function refuses any module holding a class with methods, because
    mutmut mangles a method's name differently and a wrong guess leaves
    mutants unrun. The refusal is right when the AST is all we have. It is too
    strong once a run has recorded which symbols actually carried mutants:
    ``cmd_weights`` writes ``millis_by_symbol[file]`` **only when every mutant
    of the file was timed**, and it derives each key by the exact inverse of
    the mangling ``pattern_for`` applies — strip ``__mutmut_<n>``, take the
    last dotted component, require and strip ``x_``. So the recorded names
    both cover every mutant and address it.

    The guard that remains is the one that bites. A name from *inside* a class
    round-trips to ``<module>.x_<method>__mutmut_*``, which never matches
    mutmut's ``<module>.<Class>.x_<method>__mutmut_*``; that pattern would run
    nothing. So every recorded name must be a top-level ``def`` of this
    module, and this returns [] if one is not.

    Measured before relying on it: over both committed weight generations and
    all eleven class-bearing files in ``boost_cli/core``, no recorded name has
    ever come from inside a class. What it costs when that stops being true is
    bounded too -- ``cmd_merge`` fails closed, naming the file and the count
    ("N/M mutants unrun"), so the failure is a loud red build and not a score
    computed over a short set.

    The split is still over the **AST's** functions, not the recorded ones: a
    function added since the weights were measured has no record, and
    splitting on the record alone would leave its mutants unaddressed. The
    record is the proof, not the partition.
    """
    recorded = load_symbol_durations(root).get(rel_name(root, path))
    if not recorded:
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return []
    names = [node.name for node in tree.body
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    # The duplicate-name bail is NOT relaxed by measurement: two units sharing
    # one pattern run the same mutants twice and one overwrites the other's
    # results, which no amount of recorded timing makes safe.
    if len(names) != len(set(names)):
        return []
    if not set(recorded) <= set(names):
        return []
    # Methods are the mutants the per-function patterns cannot reach: mutmut
    # names them `<module>.xǁ<Class>ǁ<method>__mutmut_<n>`, so a module split
    # into `x_<fn>` units with a class that has methods left those unrun — and
    # the merge, correctly, refused to gate (catalog.py: "6/1403 mutants
    # unrun", the first method there to carry any). One more unit addresses
    # every method at once; `ǁ` can never follow `x_`, so it stays disjoint.
    if _has_methods(tree):
        names.append(METHODS)
    return names


#: The ``Unit.symbol`` that stands for every method of every class in a file.
METHODS = "ǁ"


def _has_methods(tree: ast.Module) -> bool:
    """Whether any top-level class in ``tree`` defines a method."""
    return any(isinstance(node, ast.ClassDef) and any(
        isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))
        for m in node.body) for node in tree.body)


def unit_weight(root: Path, unit: Unit) -> int:
    """Weight of one unit: the file's whole weight, or this function's share.

    A share, deliberately, rather than an independently-recorded figure: the
    file's weight already carries whichever unit ``weight_fn`` chose
    (milliseconds, mutant counts or lines), so apportioning it keeps every unit
    in the bin-packer commensurable no matter which tier is in play. Recording
    per-symbol times directly would reintroduce exactly the scale-mixing that
    ``weight_fn`` refuses.

    The share itself is taken from the best measurement available, in the same
    order of preference the file-level weights use: recorded per-function
    milliseconds, then recorded per-function mutant counts, then function body
    size to bootstrap a sensible first split before anything has been measured.

    Time first is not a refinement, it is the point. Count is as poor a proxy
    for time *within* a file as across the repo — 14.3x between the cheapest and
    dearest function of ``store.py`` — so a count-apportioned split leaves the
    shard holding ``install`` running nearly twice its siblings.
    """
    file_weight = weight_fn(root)(root, unit.path)
    if unit.symbol is None:
        return file_weight
    name = rel_name(root, unit.path)
    recorded = (load_symbol_durations(root).get(name)
                or load_symbol_weights(root).get(name, {}))
    shares = recorded or symbol_weight(unit.path, top_level_symbols(unit.path))
    total = sum(shares.values())
    if not total:
        return max(file_weight, 1)
    # Ceiling, not floor: flooring every share drops up to 1 ms per function,
    # so once every function of a file is timed the units sum to less than the
    # file they were cut from (store.py: 178 ms short of its 53,114,371) and
    # the planner under-counts the very file that sets the slowest shard.
    share = shares.get(unit.symbol) or unmeasured_share(unit, recorded, total)
    return max(-(-file_weight * share // total), 1)


def unmeasured_share(unit: Unit, recorded: dict[str, int], total: int) -> int:
    """A share for a function the measured run never saw: its lines, priced
    at the rate per line of the functions it did see.

    A function added since the weights were written has no record, and it
    used to get a share of 1 -- one millisecond out of ``store.py``'s 53
    million. So a PR that adds functions to a split file put every one of them
    in whichever shard was lightest by a hair: 23 of them all landed in shard
    9 of run 41251356192, which then ran 4,289 mutants against main's 3,828:
    its first attempt lost its runner at 143.2 minutes, and its second hit the
    145-minute step timeout (job 124732016551). Priced by size
    at the file's own measured rate, they spread like any other unit until the
    next measured run records them.
    """
    if not recorded or unit.symbol is None:
        return 1
    lines = symbol_weight(unit.path, [*recorded, unit.symbol])
    measured = sum(lines.get(s, 0) for s in recorded)
    if not measured or unit.symbol not in lines:
        return 1
    return max(-(-total * lines[unit.symbol] // measured), 1)


def pack(root: Path, shards: int) -> list[list[Unit]]:
    """Longest-processing-time-first bin packing.

    Deterministic: every shard runs this and selects its own index, so they all
    have to agree. Ties break on the relative path, never on dict or glob order.

    ``__init__.py`` files are excluded — see ``pattern_for``: mutmut rewrites
    their mutant names so no pattern can address them. They are checked
    separately at merge instead of being silently ignored.
    """
    files = [f for f in source_files(root) if not is_init(f)]
    if not files:
        raise SystemExit("mutation_shards: no source files under %s" % SOURCE)
    weight = weight_fn(root)

    # One file heavier than an even share is the floor on the critical path, so
    # the ceiling for "worth splitting" is that even share. Computed from whole
    # files first, which is the quantity the floor is measured against.
    total = sum(weight(root, f) for f in files)
    ceiling = max(total // max(shards, 1), 1)

    work: list[Unit] = []
    for f in files:
        work.extend(units_for(root, f, ceiling))

    weighted = sorted(((unit_weight(root, u), rel_name(root, u.path),
                        u.symbol or "", u) for u in work),
                      key=lambda t: (-t[0], t[1], t[2]))

    bins: list[list[Unit]] = [[] for _ in range(shards)]
    load = [0] * shards
    for w, _name, _sym, u in weighted:
        i = load.index(min(load))
        bins[i].append(u)
        load[i] += w
    return bins


def pattern_for(root: Path, path: Path):
    """`boost_cli/core/rag/bm25.py` -> `boost_cli.core.rag.bm25.*`

    Returns None for ``__init__.py``. mutmut's ``get_mutant_name`` does
    ``mutant_name.replace(".__init__.", ".")``, so a mutant of
    ``boost_cli/core/__init__.py`` is named ``boost_cli.core.<fn>__mutmut_1`` —
    a pattern of ``boost_cli.core.__init__.*`` can never match it, and the only
    pattern that would (``boost_cli.core.*``) would swallow every other module
    in the package. There is no correct pattern, so these are excluded and
    verified to contribute nothing instead.
    """
    unit = path if isinstance(path, Unit) else Unit(path)
    if is_init(unit.path):
        return None
    rel = unit.path.relative_to(root / SOURCE).with_suffix("").as_posix()
    # as_posix(), not str(): on Windows str(Path("boost_cli/core")) is
    # "boost_cli\\core", so replacing "/" would be a no-op and the pattern
    # would come out as "boost_cli\\core.lockfile.*" — matching nothing.
    dotted = "%s.%s" % (SOURCE.as_posix().replace("/", "."), rel.replace("/", "."))
    if unit.symbol is None:
        return "%s.*" % dotted
    if unit.symbol == METHODS:
        return "%s.x%s*" % (dotted, METHODS)
    # mutmut mangles `install` to `x_install` and `_install_rule` to
    # `x__install_rule`, then appends `__mutmut_<n>`. Anchoring on that suffix
    # rather than trailing straight off the name is what keeps `install` from
    # swallowing `install_from_path`: the next characters after the name must be
    # `__mutmut_`, which `_from_path...` is not.
    return "%s.x_%s__mutmut_*" % (dotted, unit.symbol)


def parallel_minutes(weight_ms: float) -> float:
    """The part of a shard job that divides: its mutation phase, in minutes.

    A shard's weight is summed per-mutant durations — the work it holds laid
    end to end — and mutmut runs that work ``RUNNER_WORKERS``-way parallel at
    ``RUNNER_EFFICIENCY``. Fitted against the ``Running mutation testing``
    phase alone, where it holds through the origin; see
    :data:`RUNNER_EFFICIENCY`.
    """
    return weight_ms / 60000.0 / (RUNNER_WORKERS * RUNNER_EFFICIENCY)


def runner_minutes(weight_ms: float, fixed: float = FIXED_MINUTES) -> float:
    """Weight-milliseconds as the median wall-clock minutes of a CI shard job.

    The preamble every job pays (``fixed``, :data:`FIXED_MINUTES` unless a
    caller is replaying an era that paid a different one) plus the phase that
    divides (:func:`parallel_minutes`). A model without the first term
    divided the whole job by every shard added and so approved every width
    above the one it was fitted at; with it, widening buys only the second.

    It is the *only* thing that lets the plan be compared to anything. Weights
    are self-consistent ratios, which is all the packer needs, so the packer
    was right to ignore this; but a ratio cannot be held against
    ``timeout-minutes``, and the question "will this shard be cancelled?" is
    asked in minutes or not at all.
    """
    return fixed + parallel_minutes(weight_ms)


def tail_minutes(weight_ms: float, fixed: float = FIXED_MINUTES) -> float:
    """The slow-runner case for a shard of this weight — what the cap must clear.

    :func:`runner_minutes` gives the median run. Scoring the cap against that
    would have passed the pack that was cancelled: its median shard was 37.8
    minutes against a 75-minute cap, a comfortable-looking 50%, while the job
    that actually died ran 72.5. See :data:`TAIL_MULTIPLIER`.
    """
    return runner_minutes(weight_ms, fixed) * TAIL_MULTIPLIER


def headroom_report(loads: list[int], cap: int) -> tuple[bool, list[str]]:
    """Does the heaviest shard fit inside ``cap`` minutes, with margin?

    Returns ``(safe, lines)``. The caller decides what a false means, because
    the two callers want different things: ``plan --explain`` prints the lines
    and exits non-zero, and the lockstep test asserts on the bool.

    The budget is ``cap * HEADROOM`` rather than ``cap`` itself, and **not**
    because the prediction is a median — :func:`tail_minutes` has already
    applied the slow-runner multiplier, so the number being compared is the
    tail, not the middle. The margin is for the two things the tail estimate
    does not contain: :data:`TAIL_MULTIPLIER` is a *max over 28 samples per
    shard*, which is an estimate that only grows as runs accumulate, and the
    weights it scales drift between refreshes. Twenty percent is what keeps a
    pack that is merely near the line from being called fine until the day a
    worse runner than any yet seen turns up.
    """
    worst = max(loads)
    tail = tail_minutes(worst)
    budget = cap * HEADROOM
    safe = tail <= budget
    lines = [
        "timeout     : %d min (ci.yml's mutate step), budget %.1f min at"
        " %.0f%% headroom"
        % (cap, budget, HEADROOM * 100),
        "slowest tail: %.1f min  (%.1f min median = %.1f fixed + %.1f"
        " mutating, x %.2f slow-runner)"
        % (tail, runner_minutes(worst), FIXED_MINUTES,
           parallel_minutes(worst), TAIL_MULTIPLIER),
        "headroom    : %s — slowest shard reaches %.0f%% of the cap"
        % ("OK" if safe else "TOO TIGHT", 100.0 * tail / cap),
    ]
    return safe, lines


def cmd_plan(args: argparse.Namespace) -> int:
    root = Path(args.root)
    bins = pack(root, args.shards)

    if args.explain:
        loads = [sum(unit_weight(root, u) for u in b) for b in bins]
        total = sum(loads)
        recorded = load_weights(root)
        split = sorted({rel_name(root, u.path) for b in bins for u in b
                        if u.symbol is not None})
        if split:
            print("split files : %s" % ", ".join(split))
        print("files       : %d" % len(source_files(root)))
        # Name the tier actually in play. Reporting "mutant counts" while
        # packing on milliseconds sends anyone reading this to the wrong file.
        durations = load_durations(root)
        if durations:
            unit = "ms"
            print("weights     : measured run time — %d files timed, %d imputed"
                  % (len(durations),
                     len([f for f in source_files(root) if not is_init(f)])
                     - len(durations)))
        elif recorded:
            unit = "mutants"
            print("weights     : %d real mutant counts from %s"
                  % (len(recorded), WEIGHTS))
        else:
            unit = "lines"
            print("weights     : lines of code (no %s yet)" % WEIGHTS)
        # Minutes only where the weights ARE time. On the count and line tiers
        # the number is a ratio with no runner behind it, and printing "min"
        # against it would be the same category error this whole calibration
        # exists to remove — one unit further along.
        def also_minutes(value: float) -> str:
            return " (~%.1f min)" % runner_minutes(value) if unit == "ms" else ""

        print("total weight: %d %s" % (total, unit))
        print("ideal shard : %d %s%s"
              % (total // args.shards, unit, also_minutes(total / args.shards)))
        heaviest = max(unit_weight(root, u) for b in bins for u in b)
        print("largest unit: %d  (floor on the slowest shard)" % heaviest)
        print("speedup cap : %.2fx" % (total / max(loads)))
        for i, (b, ld) in enumerate(zip(bins, loads, strict=True)):
            print("  shard %d: weight %5d, %2d units%s"
                  % (i, ld, len(b), also_minutes(ld)))

        if args.timeout_minutes is None:
            return 0
        if unit != "ms":
            # Refuse rather than answer. A headroom verdict computed off line
            # counts would read exactly like one computed off measured time,
            # and the whole point of the check is that it can be trusted
            # against the cap.
            print("headroom    : not checked — weights are %s, not measured time"
                  % unit)
            return 0
        safe, lines = headroom_report(loads, args.timeout_minutes)
        for line in lines:
            print(line)
        return 0 if safe else 1

    if args.timeout_minutes is not None:
        # Not merely unsupported — actively refused. ci.yml does
        # PATTERNS="$(plan --shards N --index $SHARD)", so every word this
        # prints on the --index path becomes an argument to `mutmut run`.
        #
        # Checked against mutmut rather than assumed, because the obvious
        # guess is wrong: it does NOT quietly run an empty set. A filter that
        # matches nothing trips `assert filtered_mutants, "Filtered for
        # specific mutants, but nothing matches"`, and a stray word with no
        # `*` in it goes to `tests_by_mangled_function_name[...]` and raises
        # KeyError. Both are loud. What is NOT loud is the mixed case — a
        # stray word alongside real patterns leaves the assert satisfied, and
        # the word is silently ignored. So the cost is a confusing crash or
        # nothing at all, and neither is a reason to let prose onto that
        # stdout. ci.yml's own `[ -z "$PATTERNS" ]` guard catches only the
        # empty case and would not see any of this.
        raise SystemExit("mutation_shards plan: --timeout-minutes needs --explain")
    if args.index is None:
        raise SystemExit("mutation_shards plan: --index is required without --explain")
    if not 0 <= args.index < args.shards:
        raise SystemExit("mutation_shards plan: --index %d out of range for %d shards"
                         % (args.index, args.shards))
    print(" ".join(patterns_for_bin(root, bins[args.index])))
    return 0


def patterns_for_bin(root: Path, units: list[Unit]) -> list[str]:
    """One packed bin's mutmut patterns, with ``__init__.py``'s ``None`` dropped.

    The single spelling of "what does this shard run", shared by ``plan
    --index`` and ``mutation_plan.py full`` so the two cannot drift apart --
    ``merge --plan`` reads ownership back from these selectors and checks that
    a plain plan is the committed pack (:func:`selector_module` reads a
    sentinel as its function's own pattern).

    A bin of per-function units alone also gets each unit's
    :func:`sentinel_for`, so its clean run is those functions' tests rather
    than the whole suite. Only that bin: one whole-file or methods pattern
    already matches a stats key, so mutmut's clean run is restricted, and
    adding sentinels there would *grow* it. Replayed over run 45263898738's
    plan and stats, sentinels on every bin cut shards 20 and 25 from 19,054
    tests (302 s of call time) to ~2,500 (~85 s) but added 476 s across the
    24 mixed shards, more than the two saved.

    So a mixed bin's clean run leaves out its per-function units' tests,
    and is not the per-runner check of every test its mutants are judged by
    (shard 0 of the committed pack: 472 of 3,390). That gap predates the
    sentinels, and this rule leaves it as it was. Closing it would give back
    what the sentinels save: over the committed pack and one local stats
    pass (``logs.reset`` credited to every test, as the autouse reset
    fixture does), the clean runs total 63,113 test executions with this rule,
    95,307 with a sentinel for every per-function unit, and 96,245 with
    none. It would also grow the clean run's ``tmp_path`` tree, and pytest
    9's session-end cleanup (``tmpdir.py``'s ``pytest_sessionfinish``) has
    an early mutant's child delete that tree inside the mutant's timeout.
    """
    addressed = [(u, p) for u in units if (p := pattern_for(root, u))]
    patterns = [p for _, p in addressed]
    if addressed and all(u.symbol not in (None, METHODS) for u, _ in addressed):
        patterns += [s for u, _ in addressed if (s := sentinel_for(root, u))]
    return patterns


def sentinel_for(root: Path, path: Path | Unit) -> str | None:
    """A glob matching a per-function unit's *stats* key and no mutant at all.

    mutmut 3.8.1's ``tests_for_mutant_names`` picks the clean run's tests by
    fnmatching each globbed name against ``tests_by_mangled_function_name``,
    whose keys are ``<module>.x_<fn>`` with no ``__mutmut_`` suffix. So
    :func:`pattern_for`'s ``<module>.x_<fn>__mutmut_*`` matches none of them,
    and a shard whose every pattern is one of those selects no test and falls
    back to the whole unit suite (upstream boxed/mutmut#594). That is the
    7.88-minute clean run :data:`FIXED_MINUTES` records for such a shard,
    against 1.72 for the rest.

    ``boost_cli.core.store.x_instal[l*]`` is the fix, and each part is
    load-bearing:

    * **It contains a ``*``.** mutmut sends a name without one down its
      exact-name branch, which asserts ``__mutmut_`` is in it, and crashes.
    * **The ``*`` sits inside a character class.** ``[l*]`` matches one
      character, ``l`` or a literal ``*``, so the glob matches the key
      ``...x_install`` exactly. It cannot match ``...x_install__mutmut_3``
      or ``...x_install_from_path``, which run on past it, and no Python
      name ends in ``*``.
    * **It matches no mutant**, so mutmut's run filter, which fnmatches every
      mutant key against every name it was given, selects exactly what the
      shard's real patterns select. That filter asserts only that the
      combined list matched something, and those patterns still do.

    ``None`` for a whole-file or methods unit, whose pattern already ends in
    a bare ``*`` that matches the stats keys too, and for ``__init__.py``,
    which has no pattern at all.

    A sentinel matches a stats key only if mutmut trampolines the function
    and some test reaches it. mutmut leaves a decorated function alone
    (``file_mutation.py``: any decorator but a lone ``staticmethod`` or
    ``classmethod``), so ``store.cloned_source``, a
    ``contextlib.contextmanager``, has a unit and a sentinel but no key. A
    bin of only such units would still clean-run the whole suite. That costs
    time only: the same bin has no mutant to judge.
    """
    unit = path if isinstance(path, Unit) else Unit(path)
    if unit.symbol is None or unit.symbol == METHODS:
        return None
    pattern = pattern_for(root, unit)
    if not pattern:
        return None
    key = pattern[: -len("__mutmut_*")]
    return "%s[%s*]" % (key[:-1], key[-1])


def shard_meta(parent: Path, prefix: str, shard: int, name: str):
    """Locate one file's .meta inside shard `shard`'s downloaded artifact.

    Shards are addressed by name (``<parent>/<prefix><index>/``) rather than by
    argument position, so a mis-ordered download can't silently attribute one
    shard's results to another file. Both artifact layouts are accepted: whether
    the upload kept ``boost_cli/core/`` or flattened to the .meta files alone
    depends on the glob used, and that is not worth a build failure.
    """
    base = parent / ("%s%d" % (prefix, shard))
    for candidate in (base / SOURCE / (name + ".meta"), base / (name + ".meta")):
        if candidate.exists():
            return candidate
    return None


#: The exit code a carried survivor is merged in with (see
#: docs/superpowers/specs/2026-11-24-mutation-survivor-ledger.md). A constant,
#: never a value read from a file: whatever a ledger holds, the merge writes
#: this. mutmut's own table reads 0 as ``survived`` (``stats.status_by_exit_code``),
#: so a carried row adds nothing to ``killed`` and one to the denominator;
#: ``tests/unit/test_mutation_ledger.py`` pins that against the installed
#: mutmut, and ``mutation_gate.py --plan`` re-reads every carried row. This
#: module runs on the runner's plain ``python3``, which has no mutmut, which is
#: why the meaning is pinned elsewhere and not looked up here.
CARRIED_EXIT = 0

#: Written by ``merge`` beside the merged results whenever it carried a row,
#: before any ``.meta``. ``weights`` refuses a tree that holds it: a carried
#: row has no duration, so the tree's times are this run's killed-only work,
#: not the whole workload the balance hints describe.
CARRIED_RECORD = "mutation-carried.json"

#: The suffix mutmut appends to a mangled function name to name a mutant.
_MUTANT_SEP = "__mutmut_"
_EXACT = re.compile(r"(?P<q>[^\s*?\[\]]+)%s[1-9][0-9]*" % _MUTANT_SEP)
_GLOB = re.compile(r"[*?\[\]]")
#: :func:`sentinel_for`'s shape: a literal, then its last character as ``[<d>*]``.
_SENTINEL = re.compile(r"(?P<head>[^\s*?\[\]]+)\[(?P<last>[^\s*?\[\]])\*\]")


def selector_module(selector: str) -> str | None:
    """The dotted module one full-set selector addresses, or None.

    A full shard's argv holds five shapes, and each addresses exactly one
    module: ``<module>.*`` (a whole file, ``pattern_for``),
    ``<module>.xǁ*`` (every method of the file), ``<module>.<mangled>__mutmut_*``
    (one function), ``<module>.<mangled>__mutmut_<n>`` (one mutant) and
    :func:`sentinel_for`'s ``<module>.<mangle>[<d>*]``, the bare stats key of
    a function whose ``<mangled>`` is ``<mangle><d>``. A sentinel matches no
    mutant key, so it is read as its function's own pattern, which a plain
    plan always lists in the same shard. A mangled method name may itself
    hold a dot (``xǁA.Bǁm``, a nested class), so a function's module is cut at
    its ``.xǁ`` when it has one, as ``mutation_diff.split_qualified`` does.
    Anything else -- another glob, an empty module -- is None, and the merge
    refuses the plan rather than guess which file it meant.
    """
    if not isinstance(selector, str) or not selector:
        return None
    sentinel = _SENTINEL.fullmatch(selector)
    if sentinel is not None:
        selector = sentinel["head"] + sentinel["last"] + _MUTANT_SEP + "*"
    methods = ".x%s*" % METHODS
    if selector.endswith(methods):
        module = selector[: -len(methods)]
    elif selector.endswith(".*"):
        module = selector[:-2]
    else:
        if selector.endswith(_MUTANT_SEP + "*"):
            qualified = selector[: -len(_MUTANT_SEP) - 1]
            if _GLOB.search(qualified):
                return None
        else:
            exact = _EXACT.fullmatch(selector)
            if exact is None:
                return None
            qualified = exact["q"]
        i = qualified.find(".x" + METHODS)
        module = qualified[:i] if i >= 0 else qualified.rpartition(".")[0]
    if not module or _GLOB.search(module) or module.startswith(".") or ".." in module:
        return None
    return module


def selector_file(selector: str) -> str | None:
    """The file (as ``rel_name`` spells it) a full-set selector addresses, or None.

    Textual, like ``pattern_for`` in reverse: ``boost_cli.core.rag.bm25.*`` is
    ``rag/bm25.py``. A selector outside ``boost_cli.core`` is None. Which keys
    it actually matched is never decided here: a selector that maps to the
    wrong file leaves its own file's keys ``None`` everywhere, and the merge's
    unrun check refuses that.
    """
    module = selector_module(selector)
    package = SOURCE.as_posix().replace("/", ".") + "."
    if module is None or not module.startswith(package):
        return None
    return module[len(package):].replace(".", "/") + ".py"


def pack_ownership(root: Path, shards: int) -> dict[str, set[int]]:
    """file -> the shards ``pack`` gives a unit of it: the committed pack's owners."""
    owner: dict[str, set[int]] = {}
    for i, b in enumerate(pack(root, shards)):
        for u in b:
            owner.setdefault(rel_name(root, u), set()).add(i)
    return owner


def plan_ownership(shards: list) -> dict[str, set[int]]:
    """file -> the shards whose selectors address it, read from a plan's set.

    Raises ValueError for a shard that is not a list of selectors this module
    can map to a file.
    """
    if not isinstance(shards, list):
        raise ValueError("the plan's shards are %r, not a list" % (shards,))
    owner: dict[str, set[int]] = {}
    for i, shard in enumerate(shards):
        if not isinstance(shard, list):
            raise ValueError("shard %d is %r, not a list of selectors" % (i, shard))
        for selector in shard:
            name = selector_file(selector)
            if name is None:
                raise ValueError("shard %d: %r is not a full-set selector" % (i, selector))
            owner.setdefault(name, set()).add(i)
    return owner


def _plan_set(path: str, name: str, shards: int) -> tuple[dict[str, set[int]], dict[str, list[str]], str]:
    """Ownership, carried names by file, and provenance, from the plan's set ``name``.

    A set that carries nothing (no ``carried`` key) must be exactly the
    committed pack -- the same agreement the merge has always relied on, now
    checked rather than assumed. A set that carries rows may be packed any way
    it likes: its own selectors say who ran what, and the unrun check below
    still refuses every row no selector reached. Raises ValueError for any plan
    this cannot read that way.
    """
    plan = json.loads(Path(path).read_text(encoding="utf-8"))
    spec = (plan.get("sets") or {}).get(name) if isinstance(plan, dict) else None
    if not isinstance(spec, dict):
        raise ValueError("the plan has no set %r" % name)
    selectors = spec.get("shards")
    if not isinstance(selectors, list) or len(selectors) != shards:
        raise ValueError("set %r plans %s shards, not --shards %d"
                         % (name, len(selectors) if isinstance(selectors, list) else "no",
                            shards))
    owner = plan_ownership(selectors)
    carried: dict[str, list[str]] = {}
    if "carried" not in spec:
        return owner, carried, ""
    names = spec["carried"]
    if (not isinstance(names, list) or not names
            or len(set(map(str, names))) != len(names)):
        raise ValueError("set %r's `carried` is not a non-empty list of distinct names" % name)
    for carried_name in names:
        if not isinstance(carried_name, str) or _EXACT.fullmatch(carried_name) is None:
            raise ValueError("carried %r is not an exact mutant name" % (carried_name,))
        file = selector_file(carried_name)
        if file is None:
            raise ValueError("carried %r is not a boost_cli.core mutant" % carried_name)
        carried.setdefault(file, []).append(carried_name)
    ledger = spec.get("ledger")
    run = ledger.get("run_id") if isinstance(ledger, dict) else None
    source = "ledger run %s" % (run if isinstance(run, int) and not isinstance(run, bool) else "?")
    return owner, carried, source


def cmd_merge(args: argparse.Namespace) -> int:
    """Collect each file's .meta from the shard that owned it.

    Fails closed on purpose. A missing or still-unrun file is NOT silently
    dropped: mutmut counts a ``None`` exit code as "not checked" and
    mutation_gate.py divides by ``total - skipped``, so a partial merge would
    quietly lower the score rather than error. We would rather say which shard
    is missing than let the gate pass or fail for the wrong reason.

    With ``--plan``, who owned what is read from the plan's selectors instead
    of re-derived from ``pack``. A plan that carries nothing must still be the
    committed pack. A plan that carries ledgered survivors may be packed
    differently, and each carried row is merged in as ``CARRIED_EXIT`` -- only
    into a key every shard left ``None``, and only into a key the shards'
    ``.meta`` list (mutmut generated it at this commit). A carried key some
    shard ran is refused rather than reconciled: the plan and the shards then
    disagree about what ran. Every other ``None`` still fails closed.
    """
    root = Path(args.root)
    plan_path = getattr(args, "plan", None)
    carried: dict[str, list[str]] = {}
    source_run = ""
    if plan_path:
        try:
            owner, carried, source_run = _plan_set(plan_path, getattr(args, "set", "full"),
                                                   args.shards)
        except (OSError, ValueError) as exc:
            print("\nmutation_shards: INCOMPLETE — refusing to gate on a plan it cannot read:")
            print("  - %s" % exc)
            return 1
        if not carried and owner != pack_ownership(root, args.shards):
            print("\nmutation_shards: INCOMPLETE — refusing to gate on partial results:")
            print("  - the plan carries nothing, but its shards are not the committed "
                  "%d-way pack; merge would read moved mutants as unrun" % args.shards)
            return 1
        # A file whose every mutant is carried has no selector, so no shard
        # owns it; every shard still writes its .meta (each mutates the whole
        # tree), all `None`, so shard 0's copy is the one to inject into.
        for name in carried:
            owner.setdefault(name, {0})
    else:
        # A file may now be owned by SEVERAL shards, one per function, so the
        # owner map is file -> {shards}. For a whole-file unit that set has one
        # member and the logic below reduces to what it always did.
        owner = pack_ownership(root, args.shards)

    into = Path(args.into)
    dest_dir = into / SOURCE
    dest_dir.mkdir(parents=True, exist_ok=True)
    record = into / CARRIED_RECORD
    if carried:
        record.write_text(json.dumps({"source": source_run, "carried": sorted(
            n for names in carried.values() for n in names)}) + "\n", encoding="utf-8",
            newline="\n")
    else:
        record.unlink(missing_ok=True)

    problems: list[str] = []
    merged: list[tuple[str, int, int]] = []
    for name, shards in sorted(owner.items()):
        # Union every owning shard's results for this file. Each shard writes a
        # .meta containing EVERY key in the file — with `None` against the
        # mutants it was not asked to run — so a key is only genuinely unrun
        # when it is None in all of them. That is what makes this fail closed:
        # a function that no shard was assigned stays None everywhere and is
        # reported below, exactly as a dropped whole file already was.
        codes: dict[str, object] = {}
        ran_by: dict[str, int] = {}
        extras: dict[str, dict[str, object]] = {}
        hashes: dict[str, object] = {}
        disagree = False
        missing = []
        for shard in sorted(shards):
            src = shard_meta(Path(args.source), args.prefix, shard, name)
            if src is None:
                missing.append(shard)
                continue
            data = json.loads(src.read_text(encoding="utf-8"))
            for key, value in (data.get("exit_code_by_key") or {}).items():
                if codes.get(key) is None:
                    codes[key] = value
                    if value is not None:
                        ran_by[key] = shard
            # hash_by_function_name is what a later diff-scoped run compares
            # against the merge base to find changed functions. Every shard
            # mutates the whole tree, so the same function legitimately shows up
            # in several shards with the SAME hash; a different hash means the
            # shards ran different sources, and merging them would hide that.
            for key, value in (data.get("hash_by_function_name") or {}).items():
                if hashes.setdefault(key, value) != value:
                    disagree = True
            # Carry the parallel per-key maps mutmut writes, so a merged .meta
            # is shaped exactly like an unsharded one.
            for field in ("type_check_error_by_key", "durations_by_key",
                          "estimated_durations_by_key"):
                bucket = extras.setdefault(field, {})
                for key, value in (data.get(field) or {}).items():
                    if bucket.get(key) is None:
                        bucket[key] = value
        if disagree:
            problems.append("%s: shards disagree on function hashes" % name)
            continue
        if missing:
            problems.append("%s: no results from shard%s %s under %s/%s*"
                            % (name, "" if len(missing) == 1 else "s",
                               ", ".join(str(s) for s in missing),
                               args.source, args.prefix))
            continue
        bad = []
        for key in carried.get(name, ()):
            if key not in codes:
                bad.append("carried mutant %s is not generated at this commit" % key)
            elif codes[key] is not None:
                bad.append("carried mutant %s was also run by shard %d" % (key, ran_by[key]))
            else:
                codes[key] = CARRIED_EXIT
        if bad:
            problems.append("%s: %s%s" % (name, bad[0], "" if len(bad) == 1
                                          else " (and %d more)" % (len(bad) - 1)))
            continue
        unrun = sorted(k for k, v in codes.items() if v is None)
        if unrun:
            problems.append(
                "%s: %d/%d mutants unrun across shard(s) %s — first: %s"
                % (name, len(unrun), len(codes),
                   ", ".join(str(s) for s in sorted(shards)), unrun[0]))
            continue
        dest = dest_dir / (name + ".meta")
        dest.parent.mkdir(parents=True, exist_ok=True)
        payload = {"exit_code_by_key": codes,
                   "hash_by_function_name": hashes}
        for field in ("type_check_error_by_key", "durations_by_key",
                      "estimated_durations_by_key"):
            payload[field] = extras.get(field, {})
        dest.write_text(json.dumps(payload), encoding="utf-8",
                        newline="\n")
        merged.append((name, len(codes), min(shards)))

    # Every mutatable file must be accounted for. Without this, a file the
    # planner failed to enumerate is not merely unmerged — mutmut's
    # export-cicd-stats skips a path with no .meta, dropping it from `total`
    # rather than counting it unkilled, so the gate would pass on a subset.
    # This is the backstop for any future layout drift (a new subpackage, a
    # widened source_paths) that this file's own globbing might miss.
    planned = set(owner)
    for f in source_files(root):
        name = rel_name(root, f)
        if name in planned:
            continue
        if not is_init(f):
            problems.append("%s: mutatable but assigned to no shard (planner missed it)"
                            % name)
            continue
        # __init__.py has no addressable pattern (see pattern_for). That is only
        # safe while it generates nothing; if it ever does, say so loudly rather
        # than quietly leaving those mutants untested.
        found = None
        for shard in range(args.shards):
            found = shard_meta(Path(args.source), args.prefix, shard, name)
            if found is not None:
                break
        if found is not None and json.loads(found.read_text(encoding="utf-8")).get("exit_code_by_key"):
            problems.append(
                "%s now generates mutants, but mutmut rewrites its mutant names so no "
                "shard pattern can address them. Move the code out of __init__.py, or "
                "run the gate unsharded." % name)

    total = sum(n for _, n, _ in merged)
    count = sum(len(v) for v in carried.values())
    print("merged %d files, %d mutants%s, from %d shards"
          % (len(merged), total,
             " (%d carried from %s)" % (count, source_run) if carried else "", args.shards))
    if problems:
        print("\nmutation_shards: INCOMPLETE — refusing to gate on partial results:")
        for p in problems:
            print("  - %s" % p)
        return 1
    return 0


# Anything that can change what the unit suite does to a mutant in
# boost_cli/core. Deliberately wider than "boost_cli/core/" alone:
#
#   boost_cli/**   setup.cfg's `also_copy` copies the whole package into
#                  mutants/, and the tests import it — a change in commands/
#                  or cli.py can flip a core mutant from survived to killed.
#   tests/**       a new assertion kills a survivor without touching source.
#                  Except tests/visual/, the puppeteer harnesses: Node scripts
#                  and their npm lock, which mutmut never runs (it selects
#                  tests/unit/). Unit tests read those files as text
#                  (test_visual_harness_*, test_sdist_contents) and import no
#                  boost_cli code to do it, so they cannot change whether a core
#                  mutant is killed. A .py file there still counts: the
#                  exclusion is by what the files are, not where.
#   setup.cfg      mutmut's own config: source_paths, test selection, also_copy.
#   pyproject.toml pytest configuration and the packaging metadata under it.
#   pytest.ini, .pytest.ini, pytest.toml, .pytest.toml
#                  anywhere: pytest's rootdir search reads each before
#                  pyproject.toml.
#   requirements/mutation-tools.txt  pins pytest+mutmut; the kill count is
#                  defined relative to those versions.
#   scripts/mutation_*.py, .github/workflows/ci.yml  the gate itself.
#
# Everything else — docs, the roadmap boards, other workflows, README — cannot
# move the score, and those are 38% of this repo's merged pull requests.
RELEVANT_PREFIXES = (
    "boost_cli/",
    "tests/",
    "requirements/mutation-tools.txt",
    ".github/workflows/ci.yml",
)
RELEVANT_EXACT = ("setup.cfg", "pyproject.toml")
#: pytest config files, by base name, wherever they sit (mutation_diff's
#: PYTEST_FILES less conftest.py, which `is_relevant` matches by suffix).
PYTEST_CONFIG_NAMES = ("pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml")

#: Every gate script, by shape rather than by name, so the next one
#: (`mutation_plan.py` was the third) is covered the day it lands. Only
#: `.py`: `scripts/mutation_weights.json` sits under the same prefix and is a
#: packing hint, never a correctness input -- a refresh moves which shard runs
#: a mutant, not whether it is killed, so it must not buy a full run.
GATE_SCRIPT_PREFIX = "scripts/mutation_"
GATE_SCRIPT_SUFFIX = ".py"

#: The browser harnesses' tree; see the RELEVANT_PREFIXES comment.
VISUAL_HARNESS_PREFIX = "tests/visual/"


def is_relevant(changed: list[str]) -> bool:
    """True when the mutation score could differ from the base commit's."""
    for name in changed:
        name = name.strip()
        if not name:
            continue
        if name in RELEVANT_EXACT:
            return True
        if name.endswith("conftest.py"):
            return True
        # Read before pyproject.toml's ini options, wherever they sit; a
        # full-run trigger in mutation_diff, reachable only from here.
        if name.rpartition("/")[2] in PYTEST_CONFIG_NAMES:
            return True
        if name.startswith(GATE_SCRIPT_PREFIX) and name.endswith(GATE_SCRIPT_SUFFIX):
            return True
        if name.startswith(VISUAL_HARNESS_PREFIX) and not name.endswith(".py"):
            continue
        for prefix in RELEVANT_PREFIXES:
            if name.startswith(prefix):
                return True
    return False


def cmd_scope(args: argparse.Namespace) -> int:
    """Print `true`/`false`: can the mutation score have changed?

    Fails SAFE. An empty or unreadable file list means we could not prove the
    score is unchanged, so we say `true` and do the work. The expensive outcome
    is one wasted shard — ~28 minutes at the committed :data:`SHARDS` — and the
    cheap-looking one is a gate that silently stops gating.
    """
    if args.changed == "-":
        changed = sys.stdin.read().splitlines()
    else:
        path = Path(args.changed)
        if not path.exists():
            print("true")
            return 0
        changed = path.read_text(encoding="utf-8").splitlines()

    if not changed:
        print("true")
        return 0
    print("true" if is_relevant(changed) else "false")
    return 0


#: How much worse the committed plan may be, measured against the candidate,
#: before a refresh is worth a pull request. 1.05 is a slowest-shard 5% over
#: the best those same measurements admit — under that, the diff is churn in a
#: 60 KB generated file for a balance nobody would notice.
DRIFT_THRESHOLD = 1.05


def score(root: Path, bins: list[list[Unit]], weights: Path | None) -> list[int]:
    """What ``weights`` says each of these bins costs.

    Separating *which units a shard holds* from *what they cost* is the whole
    point of the comparison: a weights file always reports its own plan as the
    best one going, because that is what the packer optimised it for. The
    number that means anything is the stale plan scored against the measured
    truth.
    """
    with using_weights(weights):
        return [sum(unit_weight(root, u) for u in b) for b in bins]


def _spread(loads: list[int]) -> tuple[float, float]:
    """``(slowest / ideal, slowest / fastest)`` for one scored pack.

    Both are descriptive only. Neither is a verdict on staleness, because a
    current weights file still reports a makespan above the ideal whenever
    some indivisible unit outweighs an even share — which is the ordinary
    state of this repo, not a defect in the hints.

    A shard that drew no work makes the second ratio meaningless rather than
    enormous, so it is reported as infinite and the caller prints ``n/a``.
    Clamping the divisor to 1 instead turned "more shards than units" into a
    measured 300000.00x, a number that reads as a catastrophic imbalance and
    describes an empty bin.
    """
    ideal = sum(loads) / len(loads)
    low = min(loads)
    return max(loads) / ideal, (max(loads) / low) if low else math.inf


def _ratio(value: float) -> str:
    """A slowest/fastest ratio for the report, or ``n/a`` when a shard is empty."""
    return "%.2fx" % value if math.isfinite(value) else "n/a"


def _unusable(candidate: Path, was: dict[str, int], now: dict[str, int],
              present: set[str] | None = None) -> str:
    """Why this candidate must not replace the committed hints, or ``""``.

    The three tiers below are ordered by how badly they fail, and all three
    were reachable: every loader in this file treats an unreadable or
    schema-less weights file as "no weights" and returns ``{}``, which is the
    right answer for a fresh checkout and the wrong one for a file that was
    supposed to be a measurement. With both sides falling back to line counts
    the committed pack looks lopsided — it was optimised for milliseconds —
    and the comparison recommends replacing a good file with an empty one.
    """
    try:
        # JSON is UTF-8 by spec and `cmd_weights` writes it as such, so the
        # encoding is named rather than left to the locale: on a Windows
        # runner the default is cp1252, which raises UnicodeDecodeError — a
        # ValueError, so it would be caught here and reported as "not
        # readable JSON" for a file that is perfectly readable.
        data = json.loads(candidate.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return "candidate %s is not readable JSON (%s)" % (candidate, exc)
    if not isinstance(data, dict):
        return "candidate %s is not an object" % candidate
    if not now:
        return ("candidate %s records no per-file durations, so it cannot be "
                "weighed against the committed hints" % candidate)
    # Coverage must not go backwards. A run that timed fewer files than the
    # committed file did is not a newer measurement of the same thing — it is
    # a partial one, and it still packs to something the comparison scores as
    # an improvement: dropping one shard's worth of durations (63 files to 55)
    # measured 1.235 and reported `moved=true`.
    #
    # Counted over the files that STILL EXIST, which is the whole reason
    # `present` is threaded in. A plain len() comparison makes deleting a
    # module from boost_cli/core a one-way door: every later candidate
    # legitimately times one file fewer, so every later candidate is refused,
    # and the only writer that could clear the condition is the refresh this
    # guard is blocking. Latched off, permanently, with no way back but a
    # hand edit.
    if present is not None:
        was = {k: v for k, v in was.items() if k in present}
        now = {k: v for k, v in now.items() if k in present}
    if len(now) < len(was):
        return ("candidate %s times %d files where the committed hints time "
                "%d — a partial measurement, not a fresher one"
                % (candidate, len(now), len(was)))
    return ""


def _emit_drift(args: argparse.Namespace, report: str,
                moved: bool, cost: float | None) -> int:
    """Write the report everywhere it was asked for. Always returns 0.

    EVERY return path of ``cmd_drift`` goes through here, and that is the
    point. The three guard paths used to print to stdout and return, leaving
    ``--summary-md`` unwritten — while the workflow step's next command was an
    unguarded ``cat "$RUNNER_TEMP/drift.md" >> "$GITHUB_STEP_SUMMARY"``. As the
    last command in the step, its exit status IS the step's: a missing file
    turned "keeping the committed hints", a *designed* outcome, into a red job
    on `main`. The same change had just added this workflow to
    ci-failure-issue.yml's watch list, so it would also have filed an issue —
    for a workflow whose header says "A FAILURE HERE BLOCKS NOTHING".

    Writing the reason into the step summary is the other half: it is what a
    maintainer reads to find out why no PR appeared, and stdout alone is
    buried in a collapsed log group.
    """
    # `newline="\n"` as well as the encoding, and for the same class of
    # reason: text mode translates "\n" to the platform separator on write, so
    # on a Windows runner the file would hold CRLF while `sys.stdout.write`
    # below emits LF, and the artifact a maintainer reads would differ byte for
    # byte from the log beside it. These two are one report written twice, so
    # they must agree; `$GITHUB_OUTPUT` is parsed line by line and has no
    # reason to carry a carriage return either.
    if args.summary_md:
        Path(args.summary_md).write_text(report, encoding="utf-8", newline="\n")
    sys.stdout.write(report)
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8", newline="\n") as fh:
            fh.write("moved=%s\n" % ("true" if moved else "false"))
            if cost is not None:
                fh.write("makespan=%.3f\n" % cost)
    return 0


def cmd_drift(args: argparse.Namespace) -> int:
    """Has the committed balance hint decayed enough to be worth replacing?

    Advisory like everything else in this file, so it never fails: it answers
    the question and leaves the decision to whoever reads it.

    The comparison is deliberately asymmetric. Both packs are scored against
    the CANDIDATE's weights, because the candidate is the measurement and the
    committed file is the belief being tested. Scoring each plan against its
    own weights would compare two self-reports and always find them equal.
    """
    root = Path(args.root)
    candidate = Path(args.candidate)
    if not candidate.exists():
        return _emit_drift(
            args,
            "mutation_shards: no candidate at %s — nothing to compare\n"
            % candidate, moved=False, cost=None)

    committed = weights_path(root)
    with using_weights(committed):
        old_bins = pack(root, args.shards)
        was = load_durations(root)
    with using_weights(candidate):
        new_bins = pack(root, args.shards)
        now = load_durations(root)

    # Refuse before comparing, because every loader here treats an unreadable
    # or schema-less file as "no weights" and returns {} — so a corrupt
    # candidate scores BOTH packs on line counts, the committed pack is
    # genuinely lopsided in that unit, and `moved` comes back true. Measured
    # on the real 66-file tree: `{not json`, `{}` and `[]` each reported a
    # refresh "worth it" at 1.438, and a file carrying only `mutants_by_file`
    # at 1.588 — which the workflow would then commit over the real
    # measurements. A
    # balance hint is advisory, but replacing a good one with an empty one is
    # not an advisory outcome.
    present = {rel_name(root, f) for f in source_files(root) if not is_init(f)}
    why = _unusable(candidate, was, now, present)
    if why:
        return _emit_drift(
            args,
            "mutation_shards: %s — keeping the committed hints\n" % why,
            moved=False, cost=None)

    old = score(root, old_bins, candidate)
    new = score(root, new_bins, candidate)
    old_makespan, old_ratio = _spread(old)
    new_makespan, new_ratio = _spread(new)

    # The verdict is the two plans against EACH OTHER, not either against a
    # flat ideal. A perfectly current weights file still scores above 1.0
    # whenever an indivisible unit is heavier than an even share, so flooring
    # the absolute number declared a refresh "worth it" on weights that had
    # not drifted at all. `test_identical_weights_do_not_move` is that case:
    # its two weights files are byte-identical and the best pack its own
    # measurements admit still reads 1.200 against a flat ideal, comfortably
    # over the 1.05 floor. The stale plan beside it reads 1.800, and the
    # ratio between the two — 1.5 — is what actually separates them.
    cost = max(old) / max(max(new), 1)
    moved = cost >= args.threshold

    added = sorted(set(now) - set(was))
    gone = sorted(set(was) - set(now))

    # A load is only minutes when the candidate's weights put EVERY mutatable
    # file in milliseconds; otherwise `weight_fn` is counting mutants or lines
    # and "min" is a lie. The table read "0 min" above a paragraph reporting
    # 660 min for a candidate carrying `millis_by_file` and no
    # `mutants_by_file`, because the imputation rate needs both.
    with using_weights(candidate):
        in_millis = weight_unit(root) == "ms"

    def load(value: int) -> str:
        return "%.0f min" % (value / 60000.0) if in_millis else "%d units" % value

    def minutes(ms: int) -> float:
        return ms / 60000.0

    lines = [
        "| plan built from | slowest shard | fastest shard | slowest/fastest | slowest/ideal |",
        "| --- | --- | --- | --- | --- |",
        "| committed `%s` | %s | %s | %s | %.3f |"
        % (WEIGHTS.as_posix(), load(max(old)), load(min(old)),
           _ratio(old_ratio), old_makespan),
        "| the candidate | %s | %s | %s | %.3f |"
        % (load(max(new)), load(min(new)), _ratio(new_ratio), new_makespan),
        "",
        "Both rows are scored against the **candidate's** measured times. The "
        "second is the best split those measurements admit — not necessarily "
        "1.000, because a unit heavier than an even share is a floor on the "
        "slowest shard no packer can get under. The number that decides is the "
        "ratio between them: the committed plan costs **%.3fx** the measured "
        "best." % cost,
        "",
        "Recorded total: %.0f min committed, %.0f min measured (%s), over "
        "%d timed files against %d."
        % (minutes(sum(was.values())), minutes(sum(now.values())),
           ("%+.0f%%" % (100.0 * (sum(now.values()) / sum(was.values()) - 1.0))
            if sum(was.values()) else "no committed total to compare"),
           len(was), len(now)),
    ]
    if added:
        lines.append("")
        lines.append("Files measured for the first time: %s." % ", ".join(
            "`%s`" % f for f in added))
    if gone:
        lines.append("")
        lines.append("Files no longer measured: %s." % ", ".join(
            "`%s`" % f for f in gone))

    lines.append("")
    lines.append("verdict: %s (threshold %.2f)"
                 % ("refresh is worth it" if moved else "close enough, no PR",
                    args.threshold))
    return _emit_drift(args, "\n".join(lines) + "\n", moved=moved, cost=cost)


#: mutmut's exit code for a mutant no test covers. It is assigned without
#: running anything (``if not tests: exit_code_by_key[...] = 33`` in mutmut's
#: ``__main__``), so such a mutant never has a duration and costs no time.
NO_TESTS_EXIT = 33


def cmd_weights(args: argparse.Namespace) -> int:
    """Record real mutant counts so the next split balances better.

    Purely advisory (see the module docstring), so this never fails a build:
    it writes what it can find and reports what it found.
    """
    root = Path(args.root)
    if (Path(args.source) / CARRIED_RECORD).exists():
        # A merge that carried ledgered survivors: they have no durations, so
        # every time below would be killed-only work, and the balance hints
        # would describe a workload no nightly runs.
        print("mutation_shards: %s holds %s — a ledgered merge's times are not the "
              "whole workload; refusing to record them" % (args.source, CARRIED_RECORD))
        return 1
    src = Path(args.source) / SOURCE
    counts = {}
    millis: dict[str, int] = {}
    by_symbol: dict[str, dict[str, int]] = {}
    millis_by_symbol: dict[str, dict[str, int]] = {}
    for meta in sorted(src.rglob("*.py.meta")):
        data = json.loads(meta.read_text(encoding="utf-8"))
        codes = data.get("exit_code_by_key", {})
        if codes:
            rel = meta.relative_to(src).as_posix()
            name = rel[: -len(".meta")]
            counts[name] = len(codes)
            # Real time spent on this file, which is what the critical path is
            # made of. mutmut records per-mutant durations in SECONDS as floats
            # (measured range here: 0.24 to 7.93 per mutant); milliseconds are
            # stored so the figure survives as an int without losing the small
            # ones. A file is only time-weighted when every one of its mutants
            # has a duration, so a partial record cannot understate a file and
            # win itself extra work.
            #
            # "Every" means every mutant mutmut RAN. Exit code 33 is "no
            # tests": mutmut never runs that mutant, so it never gets a
            # duration, and it costs nothing. Counting it as missing data
            # threw away the measured time for any file with one untested
            # mutant. That happened to store.py on the 2026-10-19 refresh
            # (a3092119): 6,592 mutants fell back to the 2.6 s/mutant repo
            # mean, and a new `_copy_tree` that really costs 63 s/mutant
            # (7,563 s over 120 mutants, CI run 39357937728, shard 12) went
            # unweighted. Shard 12 ran 73.4 min and shard 14 was cancelled
            # at 75 on a pack that `plan` put at a 56-minute tail. A `None`
            # code (a mutant that never ran because its shard died) still
            # blocks.
            durations = data.get("durations_by_key") or {}
            due = {k for k, c in codes.items() if c != NO_TESTS_EXIT}
            values = [durations[k] for k in due
                      if isinstance(durations.get(k), (int, float))
                      and durations[k] >= 0]
            if len(values) == len(due) and values:
                millis[name] = max(round(sum(values) * 1000), 1)
            # Attribute each mutant to the function it belongs to, so a split
            # file balances on measured counts rather than on body size. Keys
            # look like `boost_cli.core.store.x_install__mutmut_3`.
            tally: dict[str, int] = {}
            times: dict[str, float] = {}
            for key in codes:
                head, sep, _n = key.rpartition("__mutmut_")
                if not sep:
                    continue
                symbol = head.rsplit(".", 1)[-1]
                if not symbol.startswith("x_"):
                    continue
                symbol = symbol[2:]
                tally[symbol] = tally.get(symbol, 0) + 1
                spent = durations.get(key)
                if isinstance(spent, (int, float)) and spent >= 0:
                    times[symbol] = times.get(symbol, 0.0) + spent
            if tally:
                by_symbol[name] = tally
            # Only when every mutant of the file was timed, for the same reason
            # the file-level figure is: a partial record understates a function
            # and wins its shard extra work.
            if times and name in millis:
                millis_by_symbol[name] = {s: max(round(v * 1000), 1)
                                          for s, v in times.items()}
    if not counts:
        print("mutation_shards: no .meta results under %s — nothing to record" % src)
        return 1
    # `--out` exists because the obvious way to get the data somewhere else is
    # a trap: this subcommand writes the file IN PLACE and prints only a
    # summary, so `weights --source mutants > new.json` overwrites the
    # committed hints and puts the summary line — not the data — in new.json.
    #
    # An empty `--out` is refused rather than treated as absent. `--out ""` is
    # what an unset shell variable expands to (`--out "$OUT"`), and falling
    # back to the default there overwrites the committed hints — precisely the
    # accident the flag was added to prevent, now with the user believing they
    # had redirected it.
    if args.out is not None and not args.out.strip():
        print("mutation_shards: --out was given an empty path; refusing to "
              "fall back to %s" % (root / WEIGHTS))
        return 1
    out = Path(args.out) if args.out else root / WEIGHTS
    out.write_text(json.dumps(
        {"_comment": "Advisory shard-balance hints; see scripts/mutation_shards.py. "
                     "Stale entries cost balance, never correctness.",
         "mutants_by_file": counts,
         "mutants_by_symbol": by_symbol,
         "millis_by_file": millis,
         "millis_by_symbol": millis_by_symbol},
        indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    print("wrote %s: %d files, %d mutants, %d with per-symbol counts, "
          "%d timed, %d with per-symbol times"
          % (out, len(counts), sum(counts.values()), len(by_symbol),
             len(millis), len(millis_by_symbol)))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(ROOT), help="repo root (default: this checkout)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("plan", help="print the fnmatch patterns for one shard")
    p.add_argument("--shards", type=int, required=True)
    p.add_argument("--index", type=int)
    p.add_argument("--explain", action="store_true", help="print the whole split instead")
    p.add_argument("--timeout-minutes", type=int,
                   help="ci.yml's per-shard ceiling: the mutate step's "
                        "timeout-minutes, which fires before the job's; "
                        "with --explain, exit 1 "
                        "when the slowest shard's predicted tail reaches it "
                        "(requires --explain — the --index path's stdout is "
                        "captured into mutmut's argv and must stay patterns)")
    p.set_defaults(func=cmd_plan)

    m = sub.add_parser("merge", help="merge per-shard .meta results for the gate")
    m.add_argument("--shards", type=int, required=True)
    m.add_argument("--into", default="mutants")
    m.add_argument("--source", default="shard-results",
                   help="parent dir holding one downloaded artifact per shard")
    m.add_argument("--prefix", default="mutation-shard-",
                   help="artifact name prefix; the shard index is appended")
    m.add_argument("--plan", help="the run's plan: ownership from its selectors, and "
                                  "its carried survivors merged in (see CARRIED_EXIT)")
    m.add_argument("--set", default="full", help="the plan's set to merge (default: full)")
    m.set_defaults(func=cmd_merge)

    s = sub.add_parser("scope", help="can the mutation score have changed?")
    s.add_argument("--changed", default="-",
                   help="file of changed paths, one per line ('-' for stdin)")
    s.set_defaults(func=cmd_scope)

    w = sub.add_parser("weights", help="record real mutant counts to improve balance")
    w.add_argument("--source", default="mutants", help="a mutants/ tree from a full run")
    w.add_argument("--out", help="write the hints here instead of in place "
                                 "(a plain `> file` captures the summary, not the data)")
    w.set_defaults(func=cmd_weights)

    d = sub.add_parser("drift", help="is the committed balance hint worth replacing?")
    d.add_argument("--candidate", required=True,
                   help="a freshly measured mutation_weights.json to compare against")
    d.add_argument("--shards", type=int, default=SHARDS)
    d.add_argument("--threshold", type=float, default=DRIFT_THRESHOLD,
                   help="slowest-shard cost over the measured best, above which "
                        "a refresh is worth a pull request (default: %(default)s)")
    d.add_argument("--summary-md", help="also write the Markdown report here")
    d.add_argument("--github-output",
                   help="append `moved=` and `makespan=` to this file ($GITHUB_OUTPUT)")
    d.set_defaults(func=cmd_drift)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
