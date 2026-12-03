#!/usr/bin/env python3
# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Decide, once per run, what the mutation shards will run — and write it down.

Before this, each of the 24 ``mutation-shard`` jobs re-derived its own slice
(``mutation_shards.py plan --index``) and, before its first mutant, re-ran
mutmut's whole ``Running stats`` phase: the full unit suite under trampolines,
to learn which tests cover which function. Every shard learned the same
answer from the same commit, at 5.5-8.8 minutes each. The ``mutation-plan``
job now pays for that once, uploads ``mutants/mutmut-stats.json`` as an
artifact, and writes the shard list here as one JSON plan the matrix is built
from. A shard restores the stats file before ``mutmut run``, and mutmut then
re-collects only for test ids the file does not already know — none, on the
same commit and config.

The plan
--------
::

    {"gate_set": "full" | "diff" | null,
     "reasons":  ["why this plan, in words a reviewer can check"],
     "sets":     {"<set>": {"shards": [[selector, ...], ...],
                            "mutants": <int> | null,
                            "functions": [qualified, ...],     # diff only
                            "counts": {qualified: <int>}}}}    # diff only

``sets`` is keyed by name so a run can carry more than one: ``full`` (the
committed ``SHARDS``-way pack of every mutant in ``boost_cli/core``, selected by
fnmatch patterns such as ``boost_cli.core.store.*``) and ``diff`` (the mutants
of the functions a PR changed plus their direct callers, see
``mutation_diff.py``, each named exactly --
``boost_cli.core.store.x_install__mutmut_3`` -- because mutmut picks a shard's
clean-run tests from exact names and falls back to the whole unit suite for a
``__mutmut_*`` glob). ``gate_set`` names the set the required ``mutation``
check scores. A pull request's and the merge queue's plan is ``diff`` alone,
scored by ``mutation_diff.py gate`` (the diff gate binds: plan Task 8). One
plan means "nothing to score": ``null`` (``none``: nothing mutable changed,
or -- ``diff --exempt-unmutated``, a pull request's only -- an empty scope
over paths that mutate nothing, see ``mutated_inputs``). ``diff`` never plans
an empty diff set: an empty scope plans ``none`` or ``full``
(``EMPTY_SCOPE_REASON``). A changed function with no mutants plans ``full``:
mutmut records no callers for it, so the diff scope cannot be known. A core
module whose code outside its functions changed is scoped whole (owner
decision D16, ``mutation_diff.module_level_changed``).
``matrix`` and ``patterns`` are generic over set names on purpose, so a new set
needs a planner change and nothing else.

A plan may also carry ``"advisory": ["diff"]`` -- sets that run but can never
decide ``mutation``. Only ``nightly`` writes it: a full nightly also runs the
diff set since the newest green real whole-codebase run, an ongoing check
that the binding diff gate agrees with the whole run (it was the evidence
for binding it, plan Task 7), in its own continue-on-error job so a failed diff leg
cannot turn the nightly red. ``matrix`` lists the other sets and ``matrix
--advisory`` those; an advisory list that names the gate set, a set the plan
does not have, or is not a list of names is refused, so the gate set can never
be made advisory.

Usage
-----
  mutation_plan.py full --shards 18 --out PLAN      # every mutant, committed pack
  mutation_plan.py none --reason TEXT --out PLAN    # nothing to run, and why
  mutation_plan.py base --event E --sha SHA --base-sha B --head-sha H
                                                    # the diff base, on stdout
  mutation_plan.py diff --base SHA --head SHA --stats mutants/mutmut-stats.json \
                        [--shadow] [--exempt-unmutated] --out PLAN
                                                    # the PR's functions, full, or none
  mutation_plan.py nightly --base B --head H --stats S --reason R [--base-run ID] \
                           --shards 18 --out PLAN   # full, plus the advisory diff shadow
  mutation_plan.py matrix --plan PLAN [--advisory]  # [{"set":..,"index":..}, ...]
  mutation_plan.py patterns --plan PLAN --set S --index I --out FILE
                                                    # one shard's argv, NUL-separated
"""
from __future__ import annotations

import argparse
import fnmatch
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
#: mutation_diff.CI_YML, spelled here so ``mutated_inputs`` needs no mutmut;
#: tests/unit/test_mutation_plan.py pins the two equal.
CI_YML = ".github/workflows/ci.yml"


def _load_shards():
    """Import ``mutation_shards`` from beside this file, as the tests do.

    ``scripts/`` is not a package, and CI invokes this as
    ``python3 scripts/mutation_plan.py`` from the repo root, so a plain import
    would depend on ``sys.path[0]`` being this directory — true for a script
    run, false for a test importing this module by path.
    """
    spec = importlib.util.spec_from_file_location(
        "mutation_shards", Path(__file__).resolve().parent / "mutation_shards.py")
    if spec is None or spec.loader is None:
        raise ImportError("cannot load mutation_shards.py beside %s" % __file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ms = _load_shards()

#: The full run's width. Python's copy of a number ``ci.yml`` also spells as
#: ``full --shards 18`` and ``merge --shards 18``;
#: ``tests/unit/test_mutation_shard_count.py`` pins them all to each other.
FULL_SHARDS: int = ms.SHARDS


def full_plan(root: Path, shards: int, reasons: list[str], *,
              ledger_eligible: bool = False) -> dict[str, Any]:
    """Every mutant, packed exactly as ``mutation_shards.py plan`` packs it.

    The same ``pack`` the gate's ``merge --shards N`` re-derives to learn which
    shard owned which file, so the two cannot disagree about ownership.

    ``ledger_eligible`` is whether ``mutation_ledger.py apply`` may carry
    survivors into this plan's full set (design: "Which functions are
    carried"). Only the caller knows why it planned full, so it says; the
    default, and an absent field, is no.
    """
    bins = ms.pack(root, shards)
    return {
        "gate_set": "full",
        "reasons": reasons,
        "ledger_eligible": ledger_eligible,
        "sets": {"full": {"shards": [ms.patterns_for_bin(root, b) for b in bins],
                          # Counting needs mutmut's generated mutants, which
                          # the planner has not made; null is "not counted",
                          # never zero.
                          "mutants": None}},
    }


def _load_diff():
    """Import ``mutation_diff`` lazily, only for the ``diff`` subcommand.

    It imports mutmut and PyYAML at module level; ``matrix`` and ``patterns``
    run in every shard and the planner tests must run where PyYAML is absent,
    so neither may pay for an import they never use.
    """
    spec = importlib.util.spec_from_file_location(
        "mutation_diff", Path(__file__).resolve().parent / "mutation_diff.py")
    if spec is None or spec.loader is None:
        raise ImportError("cannot load mutation_diff.py beside %s" % __file__)
    module = importlib.util.module_from_spec(spec)
    # Registered before it runs: `@dataclass` looks its own module up in
    # sys.modules, and an unregistered module crashes it at import.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _git(root: Path, *args: str) -> bytes:
    # An argv list, never a shell string: mangled method names (`xǁKǁm`) and
    # paths go through untouched by word-splitting or globbing. check=True:
    # a git failure fails the planner, and so the required `mutation` check.
    return subprocess.run(["git", "--literal-pathspecs", *args], cwd=root,
                          check=True, capture_output=True).stdout


def git_reader(root: Path, base: str, head: str):
    """``read(rev, path)`` over two commits: the file's text, or ``None`` if absent.

    Both revisions are verified up front. Without that, a typo'd or unfetched
    SHA makes every ``git show`` fail, every file reads as absent, the scope
    comes out empty, and an empty scope is a pass.

    For the same reason "absent" is decided from the *tree* (``ls-tree``, which
    needs no blobs), never from ``git show`` failing: in a partial clone whose
    lazy blob fetch fails, a changed core file would otherwise read as deleted.
    A path the tree lists but git cannot read is an error.
    """
    revs = {"base": base, "head": head}
    for rev in revs.values():
        _git(root, "rev-parse", "--verify", "--quiet", rev + "^{commit}")
    cache: dict[tuple[str, str], str | None] = {}

    def read(rev: str, path: str) -> str | None:
        key = (revs[rev], path)
        if key not in cache:
            listed = _git(root, "ls-tree", "--full-tree", "--name-only", "-z",
                          key[0], "--", path).split(b"\0")
            cache[key] = (_git(root, "show", "%s:%s" % key).decode("utf-8")
                          if path.encode("utf-8") in listed else None)
        return cache[key]

    return read


def changed_paths(root: Path, base: str, head: str) -> list[str]:
    """Paths changed between two commits; a rename is a delete plus an add.

    ``-z`` so ``core.quotePath`` cannot octal-escape a non-ASCII path into a
    name that matches nothing.
    """
    out = _git(root, "diff", "--name-only", "--no-renames", "-z", base, head)
    return [p for p in out.decode("utf-8").split("\0") if p]


def tracked_symlinks(root: Path, rev: str) -> list[str]:
    """Every path ``rev`` tracks as a symlink (git mode ``120000``), sorted.

    Read from the mode, never the name. A symlink defeats ``mutated_inputs``:
    mutmut and pytest follow it, so a change to its target -- a path the
    exemption calls data, ``boost_cli/data/x.txt`` or ``tests/unit/data/x`` --
    changes the module or helper it is linked from, whose own path git
    reports unchanged. The repo tracks none (2026-12-01), so ``diff_plan``
    simply gives up the exemption while any exists.
    """
    out = _git(root, "ls-tree", "-r", "-z", "--full-tree", rev)
    links = []
    for entry in out.decode("utf-8").split("\0"):
        meta, _, path = entry.partition("\t")
        if meta.split(" ")[0] == "120000":
            links.append(path)
    return sorted(links)


def diff_base(root: Path, event: str, sha: str, *, base_sha: str,
              head_sha: str) -> tuple[str, str]:
    """The commit to diff ``sha`` against, and a line saying how it was chosen.

    ``sha`` is the commit the shards check out. On a pull request that is
    GitHub's merge commit (``refs/pull/N/merge``), whose parents are the base
    it was merged onto and then the PR head: diffing against the first is the
    PR's change exactly as applied to the tree the shards test. That parent is
    taken only when the second one IS the event's head. Merged the other way
    round, the first parent would be the PR head itself, and the scope would
    silently invert to main's interim changes with the PR's own dropped -- a
    narrower gate that still binds. Anything else (not two parents, or a
    second parent that is not the head) gets the merge base of the event's
    base and head. It is wider whenever main has moved since the branch point
    (main's interim changes join the scope), which is the safe direction. A
    merge-queue entry is built on ``base_sha``, so that is its base.

    Every git failure propagates (``check=True``): an unknown or empty SHA
    must stop the diff plan, and ci.yml then plans the full run instead.
    """
    if event == "pull_request":
        line = _git(root, "rev-list", "--parents", "-n1", sha + "^{commit}")
        parents = line.decode("utf-8").split()[1:]
        # Resolved, so an abbreviated head still compares; an empty or
        # unknown one fails here rather than waving the first parent through.
        head = _git(root, "rev-parse", "--verify", head_sha + "^{commit}")
        head = head.decode("utf-8").strip()
        if len(parents) == 2 and parents[1] == head:
            return parents[0], "first parent of %s (the PR as merged)" % sha
        why = ("%s has %d parents, not 2" % (sha, len(parents)) if len(parents) != 2
               else "%s's second parent is %s, not the PR head" % (sha, parents[1]))
        base = _git(root, "merge-base", base_sha, head_sha).decode("utf-8").strip()
        return base, ("merge base of %s and %s (%s; wider than the PR alone)"
                      % (base_sha, head_sha, why))
    if event == "merge_group":
        base = _git(root, "rev-parse", "--verify", base_sha + "^{commit}")
        return base.decode("utf-8").strip(), "merge_group base_sha %s" % base_sha
    raise ValueError("no diff base for event %r" % event)


#: Config files pytest's rootdir search can read, by base name, wherever they
#: sit. It walks up from the test paths' common ancestor (``tests/unit/``), so
#: one under ``tests/`` is read before the root's; ``tox.ini`` ([pytest]) is a
#: name neither ``is_relevant`` nor ``full_run_reasons`` knows. A conftest.py
#: changes how every test below it runs.
_CONFIG_NAMES = frozenset((*ms.PYTEST_CONFIG_NAMES, "conftest.py", "pyproject.toml",
                           "setup.cfg", "tox.ini"))

#: The CLI layer ``mutated_inputs`` exempts (owner decision D17): argument
#: parsing and output around ``boost_cli/core``, which imports none of it.
CLI_COMMANDS = "boost_cli/commands/"
CLI_MODULES = frozenset(("boost_cli/cli.py", "boost_cli/cliparse.py", "boost_cli/spin.py",
                         "boost_cli/__main__.py"))

#: The second reason of an exempt plan (see ``mutated_inputs``). It names who
#: holds the 80% for the tree instead, so the `mutation` summary of a skip
#: says whose green it is.
EXEMPT_REASON = ("exempt: only test modules, test or package data, the CLI layer, or "
                 "non-mutation CI changed, which mutate nothing; the nightly whole-codebase "
                 "run scores this tree, "
                 "and while it is red or stale every push to main runs the full set")


#: The last reason of a binding plan whose diff scope is empty: it names the
#: one way such a pull request plans none, so a full run says why it is one.
EMPTY_SCOPE_REASON = ("empty diff scope, so the full set gates: only a pull request into main "
                      "whose every changed path mutates nothing plans none")


def mutated_inputs(changed: list[str]) -> list[str]:
    """The changed paths that keep a pull request with an empty diff scope on the full run.

    The approved design (docs/superpowers/specs/2026-10-31-ci-speed-design.md,
    Part 2; owner decision D12, 2026-11-30) runs nothing for a change that
    mutates no source: before the diff gate binds, a shadow plan with an empty
    scope ran all 26 full shards, about 130 min of wall time for a PR that
    changed one test file. ``diff --exempt-unmutated`` plans ``none`` for such
    a PR when this returns ``[]``, and the four guards a skip already has hold
    the score: the nightly whole-codebase run, ``base_mutation_green``, the
    nightly's 48 h freshness and the red-nightly fallback (ci_proven_tree.py,
    fact 3). A test change can still lower the score; that is the design's
    accepted gap, and the nightly is where it shows.

    An allowlist, so a path nobody thought of keeps the full run. Only these
    are exempt:

    * a path ``is_relevant`` already ignores (docs, other workflows, ...);
    * under ``tests/``, a file that is not Python (fixture data, golden sets,
      ``smoke.sh``, the visual harness's pages) or a test module ``test_*.py``;
    * under ``boost_cli/data/``, a file that is not Python (owner decision
      D13, 2026-12-01): the registry, rule and skill files the wheel ships. A
      data file adds no mutant; it can move a verdict only the way a test
      edit can, and the nightly scores that;
    * ``.github/workflows/ci.yml`` -- valid only beside ``full_run_reasons``
      finding ``jobs.mutation*`` unchanged and ``diff_plan`` finding the rest
      of the file outside the other jobs unchanged;
    * the CLI layer's Python (owner decision D17, 2026-12-03): every ``.py``
      under ``boost_cli/commands/`` and the modules in ``CLI_MODULES``. No
      core module imports one (``test_no_module_core_imports_is_exempt``
      pins it), so an edit there changes which core mutants the suite
      reaches only the way a test edit does, and the nightly scores that.
      Replayed over the 152 merges to main from 2026-09-10 to 2026-12-02,
      six ran the full set for an edit under ``commands/`` alone. Core does
      run command code at run time, in two places, and both are the
      accepted gap: ``complete._parser_for`` imports a command by name to
      read its parser, and ``mcp.Registry.call`` runs the tool handlers
      ``commands/configuration.py`` registers.

    Everything else is returned: anything else under ``boost_cli/`` (Python
    under ``boost_cli/data/`` included; ``errors.py`` and ``__init__.py``,
    which core imports, run as core code), every other ``.py`` under ``tests/`` (a helper
    such as ``tests/unit/_x.py`` or an ``__init__.py`` reaches every test that
    imports it, and ``full_run_reasons`` only knows ``tests/_*.py``), a pytest
    or mutmut config file by base name wherever it sits (``_CONFIG_NAMES``),
    and every remaining relevant path (``pyproject.toml``, ``setup.cfg``,
    ``requirements/mutation-tools.txt``, ``scripts/mutation_*.py``) whether or
    not it tripped a full-run trigger.
    """
    def exempt(path: str) -> bool:
        name = PurePosixPath(path).name
        if name in _CONFIG_NAMES:
            return False
        if path.startswith("tests/"):
            return not path.endswith(".py") or fnmatch.fnmatchcase(name, "test_*.py")
        if path.startswith("boost_cli/data/"):
            return not path.endswith(".py")
        if path.endswith(".py") and (path.startswith(CLI_COMMANDS) or path in CLI_MODULES):
            return True
        return path == CI_YML or not ms.is_relevant([path])

    return [path for path in changed if not exempt(path)]


def diff_plan(root: Path, base: str, head: str, stats: Path, *,
              shadow: bool = False, shards: int = FULL_SHARDS,
              per_shard: int | None = None,
              exempt_unmutated: bool = False,
              comparator_merged: bool = False) -> dict[str, Any]:
    """The diff-scoped plan for ``base..head``, or the full one when forced.

    A full-run trigger (``mutation_diff.full_run_reasons``) returns exactly
    the ``full`` plan with those reasons -- with ``--shadow``, plus its diff
    scope as an ungated shadow (owner decision D14, ``_forced_shadow``) --
    and so does a changed function that has no mutants (its callers cannot
    be known, see below). Otherwise every mutant of every in-scope function
    is counted with mutmut's own generator at ``head`` and packed into legs
    of predicted minutes (``mutation_diff.pack_mutants``); ``--shadow`` also
    carries the full set and gates on it, so the two can be compared on one
    SHA: the nightly's advisory shadow (``nightly_plan``). A pull request's
    plan carried one until the diff gate bound (plan Task 8). An empty scope
    plans ``none`` or ``full``, shadow or not, never an empty diff set.

    ``exempt_unmutated`` (a pull request's plan only, never a nightly's) turns
    a plan with an empty scope into ``none`` when ``mutated_inputs`` finds
    nothing that is mutated or changes how the mutants are run.

    ``comparator_merged`` says the code that will compare the shadow is
    already on ``main`` (the nightly's), so a forced shadow may cross a
    change to it; a pull request's own comparator is not (``_forced_shadow``).
    """
    md = _load_diff()
    read = git_reader(root, base, head)
    changed = changed_paths(root, base, head)
    forced = md.full_run_reasons(changed, read)
    if not forced:
        return _scoped_plan(root, base, head, stats, md, read, changed, shadow=shadow,
                            shards=shards, per_shard=per_shard,
                            exempt_unmutated=exempt_unmutated)
    if not shadow:
        return full_plan(root, shards, forced)
    return _forced_shadow(root, base, head, stats, md, read, changed, forced,
                          shards=shards, per_shard=per_shard,
                          comparator_merged=comparator_merged)


#: The last reason of a forced full run that still carries its diff scope.
D14_REASON = ("shadow (owner decision D14): the full run is forced, so the diff set "
              "runs alongside it as a comparison only")


#: The forced reasons that name the shadow comparison itself: the comparator
#: (`gate`, `compare`, `collect_diff`), the shard reader it uses, and the
#: `mutation` job that runs it.
COMPARATOR_REASONS = ("scripts/mutation_diff.py changed",
                      "scripts/mutation_shards.py changed",
                      "ci.yml jobs.mutation* changed")


def _forced_shadow(root: Path, base: str, head: str, stats: Path, md: Any, read: Any,
                   changed: list[str], forced: list[str], *, shards: int,
                   per_shard: int | None, comparator_merged: bool) -> dict[str, Any]:
    """The full run a trigger forced, plus its diff scope as a shadow (D14).

    Owner decision D14 (2026-12-01): a change that forces the full run --
    the mutation machinery, a conftest, pytest or mutmut config -- still
    runs its diff scope beside it, so the evidence the diff gate needs before
    it binds is not thrown away by every such PR and nightly. The full set
    gates, exactly as it would alone; the comparison only tells whether the
    diff legs reproduce its verdicts for the scoped functions, which a
    forced change leaves just as meaningful (both sets run the same tree).
    The ledger is never read, as for any forced run. In a gating shadow the
    diff legs sit in the gating matrix, so one that fails or is lost still
    fails ``mutation`` (fail-closed); the nightly's are advisory. Since the
    diff gate binds (plan Task 8) no workflow plans a pull request with
    ``--shadow``, so a forced pull request plans the full set alone and only
    ``nightly_plan`` reaches here in CI.

    A pull request that edits the comparison itself (``COMPARATOR_REASONS``)
    plans no shadow: its report would be written by its own unmerged
    comparator, and an AGREE from it would count. The nightly compares with
    ``main``'s merged code, so it passes ``comparator_merged`` and keeps it.

    Anything that keeps the scope from being an honest shadow -- a changed
    core source that does not parse (its functions cannot be read), a
    planner that raises, or a scope that plans no shadow of its own (empty,
    a changed function with no mutants, too wide to pack) -- returns the
    forced full plan alone and says why. Nothing here raises past
    ``full_plan``: the planner never fails on its optional half.
    """
    def alone(why: str) -> dict[str, Any]:
        return full_plan(root, shards, [*forced, "no diff shadow: " + why])

    own = [r for r in forced if r in COMPARATOR_REASONS]
    if own and not comparator_merged:
        return alone("the change edits the shadow comparison itself (%s), so this "
                     "run's report would grade its own unmerged comparator" % "; ".join(own))

    if any(r.startswith("unparsable source: ") for r in forced):
        return alone("a changed core source does not parse, so its scope cannot be read")
    try:
        got = _scoped_plan(root, base, head, stats, md, read, changed, shadow=True,
                           shards=shards, per_shard=per_shard, exempt_unmutated=False)
    except Exception as exc:  # any failure is "no shadow", never "no plan"
        return alone("the diff planner failed (%s)" % type(exc).__name__)
    if set(got.get("sets") or {}) != {"full", "diff"} or got.get("gate_set") != "full":
        return alone("; ".join(got.get("reasons") or []))
    got["reasons"] = [*forced, *got["reasons"], D14_REASON]
    got["ledger_eligible"] = False
    return got


def _scoped_plan(root: Path, base: str, head: str, stats: Path, md: Any, read: Any,
                 changed: list[str], *, shadow: bool, shards: int, per_shard: int | None,
                 exempt_unmutated: bool) -> dict[str, Any]:
    """`diff_plan` past the full-run triggers: the diff scope, counted and packed."""
    # A stats file without the key would scope no callers at all; refuse
    # rather than under-scope (a KeyError fails the planner, so `mutation`).
    deps = json.loads(Path(stats).read_text(encoding="utf-8"))["function_dependencies"]
    scope = md.diff_scope(changed, read, deps)
    edited = md.changed_scope(changed, read)
    # Owner decision D16 (2026-12-01): a module whose code outside its
    # functions changed has every one of its mutants scoped. Those functions
    # did not change, so they stay out of `edited` (the `blind` check below):
    # one with no mutants there is simply nothing to run. Their callers in
    # other modules are not added -- "every mutant of that module".
    whole = md.module_level_changed(changed, read)

    by_file: dict[str, list[tuple[str, str]]] = {}
    for q in scope:
        path, mangled = md.split_qualified(q)
        by_file.setdefault(path, []).append((q, mangled))
    for path in whole:
        by_file.setdefault(path, [])
    names: dict[str, list[str]] = {}
    with md.mutmut_config(root):
        for path, funcs in sorted(by_file.items()):
            src = read("head", path)
            if src is None:
                continue  # the file is gone at head: nothing left to mutate
            per_function = md.mutant_names(path, src)
            if path in whole:
                funcs = [*funcs, *((md.qualify(path, k), k) for k in per_function)]
            for q, mangled in funcs:
                # A deleted function, or one with nothing to mutate, gets no
                # names: mutmut asserts when its filter matches no mutant.
                if per_function.get(mangled):
                    names[q] = per_function[mangled]
    # Callers come only from mutmut's `function_dependencies`, and mutmut adds
    # an edge only when a trampolined function is called -- and trampolines
    # only a function that has mutants. A changed function with none (any
    # decorator but a lone @staticmethod/@classmethod, e.g. @property or
    # @contextmanager, or a body with nothing to mutate) is therefore never a
    # key there: its direct callers would silently drop out of the scope, and
    # a plan of "none with mutants" would pass. Owner decision D18
    # (2026-12-03): its callers are found by name instead
    # (`mutation_diff.static_callers`), and where the scan cannot follow one
    # the whole run is the scope. (`changed_functions` already leaves out a
    # function deleted at head; a caller with no mutants needs nothing.)
    blind = sorted(q for q in edited if q not in names)
    # A def a later one of its name overwrites (a property getter before its
    # setter) is hashed by nobody: its edit is in neither `edited` nor
    # `whole`, and its callers are unknown for the same reason.
    unseen = md.overwritten_changed(changed, read)
    if unseen:
        return full_plan(root, shards, [
            *("changed function has no mutants, so its callers are unknown: %s" % q
              for q in blind),
            *("changed def is overwritten by a later def of the same name, so mutmut "
              "cannot see it and its callers are unknown: %s" % q for q in unseen)],
            ledger_eligible=True)
    named: dict[str, list[str]] = {}
    if blind:
        named, hidden = _named_callers(root, head, md, read, blind)
        if hidden:
            return full_plan(root, shards, [
                "changed function has no mutants (%s), and its callers cannot all be "
                "found by name: %s" % (", ".join(blind), h) for h in _capped(hidden)],
                ledger_eligible=True)
        for q, n in named.items():
            names.setdefault(q, n)
    scope = sorted(set(scope) | set(names))
    counts = {q: len(n) for q, n in names.items()}

    # Legs of exact names, each sized to `LEG_BUDGET_MINUTES` of predicted
    # time; a heavy function's names are split across legs by stride
    # (`pack_mutants`). `matrix` keeps an empty shard on purpose (it would be
    # a slice of the full pack that nobody ran); `pack_mutants` drops its own,
    # which are only arithmetic, so `patterns` never fails one.
    ms_per = md.ms_per_mutant(root, list(names))
    fallback = md.global_ms_per_mutant(root)
    shard_names = md.pack_mutants(names, ms_per, fallback, cap=md.MAX_SHARDS,
                                  max_names=md.MAX_NAMES,
                                  per_shard=per_shard or md.PER_SHARD)
    total = sum(counts.values())
    # Each name is one argument to `mutmut run`, so a shard's argv is bounded
    # by MAX_NAMES. A scope too big to pack under it in MAX_SHARDS legs is
    # most of the core, and the full run is the plan for that.
    widest = max((len(leg) for leg in shard_names), default=0)
    if widest > md.MAX_NAMES:
        return full_plan(root, shards, [
            "diff scope: %d mutants in %d functions do not pack into %d shards of "
            "at most %d mutant names" % (total, len(counts), md.MAX_SHARDS, md.MAX_NAMES)],
            ledger_eligible=True)
    # Every changed function has mutants by now (see `blind` and `unseen`), so a scope
    # with none is one where no function changed, nor any module's code
    # outside them -- bar a module that has no mutants at all.
    d16 = ("; every function of %s, whose module-level code changed (owner decision D16)"
           % ", ".join(whole)) if whole else ""
    d18 = ("; %d found by name for %s, with no mutants (owner decision D18)"
           % (len(named), ", ".join(blind))) if blind else ""
    if total:
        why = ("diff scope: %d mutants in %d functions (changed + direct callers%s%s), "
               "%d shards; %s" % (total, len(counts), d16, d18, len(shard_names),
                                  _forecast(md, shard_names, ms_per, fallback)))
    elif whole:
        why = ("diff scope: module-level code changed in %s, which has no mutants"
               % ", ".join(whole))
    else:
        why = "diff scope: no boost_cli/core function changed"
    # An empty scope never passes on nothing, bound or not. A shadow of
    # nothing is a report of nothing: the only shadow report on record (run
    # 41387907117, artifact 13127375493) is one of these, 0/0 over 0
    # functions, and it read exactly like agreement. And a binding gate over
    # nothing would pass a change the scope cannot see -- a non-core module,
    # a test helper, a comment-only core edit -- on zero mutants. So both plan
    # what the shadow always planned: none for a pull request whose every
    # changed path mutates nothing (`--exempt-unmutated`, owner decisions D12
    # and D13), else the full set.
    if not total:
        # `changed` empty is a diff git could not describe: never exempt.
        held: list[str] = []
        if exempt_unmutated and changed and not mutated_inputs(changed) and (
                CI_YML not in changed
                or md.ci_outside_mutation_jobs(read("base", CI_YML))
                == md.ci_outside_mutation_jobs(read("head", CI_YML))):
            links = tracked_symlinks(root, head)
            if not links:
                exempt = none_plan(why)
                exempt["reasons"].append(EXEMPT_REASON)
                return exempt
            held = ["not exempt: the tree tracks a symlink, through which a change to a "
                    "path that mutates nothing can change code: %s" % ", ".join(links[:5])]
        tail = ("shadow: the diff scope is empty, nothing to compare; full only" if shadow
                else EMPTY_SCOPE_REASON)
        return full_plan(root, shards, [why, tail, *held], ledger_eligible=True)
    plan: dict[str, Any] = {
        "gate_set": "diff",
        "reasons": [why],
        # Only a shadow plan gates on a full set a ledger could carry into;
        # `apply` keeps the diff scope's functions out of what it carries.
        "ledger_eligible": shadow,
        "sets": {"diff": {"shards": shard_names, "mutants": total,
                          "functions": scope,
                          # Per-function, so the gate can tell one function's
                          # shortfall from another's surplus.
                          "counts": {q: counts[q] for q in sorted(counts)},
                          # Provenance only: which commit the scope was
                          # diffed from, so a shadow report can say so.
                          # validate_plan reads none of it.
                          "base": base}},
    }
    if shadow:
        plan["sets"]["full"] = full_plan(root, shards, [])["sets"]["full"]
        plan["gate_set"] = "full"
        plan["reasons"].append("shadow: gating on the full run; the diff set "
                               "runs alongside for comparison")
    return plan


#: The package whose Python ``mutation_diff.static_callers`` reads: callers
#: of a core function may sit anywhere in it, and are looked past outside core.
PACKAGE = "boost_cli"


def _named_callers(root: Path, head: str, md: Any, read: Any,
                   blind: list[str]) -> tuple[dict[str, list[str]], list[str]]:
    """Owner decision D18: the mutant names of every function that calls ``blind``
    by name, and why some caller cannot be found that way (``static_callers``)."""
    listed = _git(root, "ls-tree", "-r", "--full-tree", "--name-only", "-z", head,
                  "--", PACKAGE).decode("utf-8").split("\0")
    sources = {p: read("head", p) for p in listed if p.endswith(".py")}
    present = {p: src for p, src in sources.items() if src is not None}
    mutants: dict[str, list[str]] = {}
    with md.mutmut_config(root):
        for path, src in sorted(present.items()):
            if md._is_core_module(path):
                for mangled, names in md.mutant_names(path, src).items():
                    mutants[md.qualify(path, mangled)] = names
    found, hidden = md.static_callers(blind, present, mutants.__contains__)
    return {q: mutants[q] for q in found}, hidden


def _capped(reasons: list[str], limit: int = 5) -> list[str]:
    """``reasons`` up to ``limit``, then one line counting the rest."""
    if len(reasons) <= limit:
        return reasons
    return [*reasons[:limit], "... and %d more" % (len(reasons) - limit)]


def _forecast(md: Any, legs: list[list[str]], ms_per: dict[str, float],
              fallback: float | None) -> str:
    """How long the slowest leg should take, for the plan's reason line."""
    slowest = md.slowest_leg_minutes(legs, ms_per, fallback)
    if slowest is None:
        return "slowest leg not predicted (no recorded times)"
    if slowest > md.LEG_BUDGET_MINUTES and all(len(leg) == 1 for leg in legs):
        return ("slowest leg predicted %.0f min, over the %.0f-min budget: one mutant "
                "alone is predicted that long" % (slowest, md.LEG_BUDGET_MINUTES))
    if slowest > md.LEG_BUDGET_MINUTES:
        return ("slowest leg predicted %.0f min, over the %.0f-min budget at the "
                "%d-leg cap" % (slowest, md.LEG_BUDGET_MINUTES, md.MAX_SHARDS))
    return "slowest leg predicted %.0f min" % slowest


def none_plan(reason: str) -> dict[str, Any]:
    """Nothing to run. The reason is the whole point: a skip must say why."""
    return {"gate_set": None, "reasons": [reason], "sets": {}}


_COMMIT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_RUN_ID = re.compile(r"[1-9][0-9]{0,19}")


def nightly_plan(root: Path, base: str, head: str, stats: Path, *, reason: str,
                 base_run: str | None = None, shards: int = FULL_SHARDS) -> dict[str, Any]:
    """Tonight's full plan, plus the diff set since ``base`` as an advisory shadow.

    ``base`` is the commit of the newest green real whole-codebase run before
    tonight (ci_proven_tree.shadow_base). The full set is exactly
    ``full_plan``'s and still gates; the diff set is marked ``advisory``, so
    ``matrix`` hands it to a continue-on-error job and it cannot change the
    verdict. Every reason the shadow cannot be built -- a malformed or equal
    commit, a base that is not an ancestor of ``head`` (or git cannot say),
    a diff planner that raises or plans anything but the two sets gated on
    full (a scope that does not pack, an empty scope, a forced change whose
    scope has no shadow of its own) -- returns the full plan alone, saying
    why. A full-run trigger since the base no longer does by itself (owner
    decision D14): the shadow crosses it. Nothing here raises past
    ``full_plan``.
    """
    def alone(why: str) -> dict[str, Any]:
        return full_plan(root, shards, [reason, "no nightly shadow: " + why])

    if not (isinstance(base, str) and _COMMIT.fullmatch(base)
            and isinstance(head, str) and _COMMIT.fullmatch(head)):
        return alone("the base or head is not a full commit id")
    if base == head:
        return alone("the base is tonight's own commit, so there is nothing to shadow")
    try:
        rc = subprocess.run(["git", "merge-base", "--is-ancestor", base, head], cwd=root,
                            check=False, capture_output=True).returncode
    except OSError as exc:
        return alone("git could not be run (%s)" % type(exc).__name__)
    if rc != 0:
        return alone("%s is not an ancestor of %s (git said %d)" % (base[:12], head[:12], rc))
    try:
        got = diff_plan(root, base, head, stats, shadow=True, shards=shards,
                        comparator_merged=True)
    except Exception as exc:    # any failure is "no shadow", never "no plan"
        return alone("the diff planner failed (%s)" % type(exc).__name__)
    if set(got.get("sets") or {}) != {"full", "diff"} or got.get("gate_set") != "full":
        return alone("the diff since %s plans no shadow: %s"
                     % (base[:12], "; ".join(got.get("reasons") or [])))
    run = base_run if isinstance(base_run, str) and _RUN_ID.fullmatch(base_run) else "?"
    got["reasons"] = [reason, "nightly shadow against %s (run %s): %s"
                      % (base[:12], run, "; ".join(got["reasons"]))]
    got["advisory"] = ["diff"]
    # The nightly is the ledger's writer and never reads one (design: I5).
    got["ledger_eligible"] = False
    return got


def advisory_sets(plan: dict[str, Any]) -> list[str]:
    """The plan's advisory set names, checked; ``[]`` when it names none.

    Raises ValueError for anything that could take the verdict away from the
    gate set: a list that names it, names a set the plan does not carry, is
    not a list of distinct strings.
    """
    advisory = plan.get("advisory", [])
    if (not isinstance(advisory, list) or not all(isinstance(a, str) for a in advisory)
            or len(set(advisory)) != len(advisory)):
        raise ValueError("`advisory` is %r, not a list of distinct set names" % (advisory,))
    for name in advisory:
        if name not in plan["sets"]:
            raise ValueError("advisory set %r is not in the plan" % name)
        if name == plan.get("gate_set"):
            raise ValueError("the gate set %r cannot be advisory" % name)
    return advisory


def matrix(plan: dict[str, Any], *, advisory: bool = False) -> list[dict[str, Any]]:
    """One matrix entry per shard of every set, in the plan's order.

    An empty shard is still listed. Dropping it here would make its patterns
    nobody's job, and the gate's fail-closed merge is the only thing that
    would notice — 40 minutes later, naming an artifact rather than the plan.
    Listing it instead makes that shard's own ``patterns`` call fail at once.

    By default the sets that may decide the gate; with ``advisory`` the ones
    ``advisory_sets`` names instead. A plan with no ``advisory`` key -- every
    pull request's -- lists every set by default, as it always has.
    """
    shadow = set(advisory_sets(plan))
    return [{"set": name, "index": i}
            for name, spec in plan["sets"].items()
            if (name in shadow) == advisory
            for i in range(len(spec["shards"]))]


def shard_patterns(plan: dict[str, Any], name: str, index: int) -> list[str]:
    """One shard's selectors (patterns or exact names), or ``[]`` for an unknown set or index."""
    spec = plan["sets"].get(name)
    if spec is None or not 0 <= index < len(spec["shards"]):
        return []
    return list(spec["shards"][index])


def _write(path: str, plan: dict[str, Any]) -> None:
    Path(path).write_text(json.dumps(plan, indent=1) + "\n", encoding="utf-8")


def _read(path: str) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("full", help="plan every mutant on the committed pack")
    f.add_argument("--shards", type=int, default=FULL_SHARDS)
    f.add_argument("--reason", action="append", default=[],
                   help="why a full run (repeatable)")
    f.add_argument("--root", default=str(ROOT), help="repo root (default: this checkout)")
    f.add_argument("--ledger-eligible", action="store_true",
                   help="a push full plan: `mutation_ledger.py apply` may carry into it")
    f.add_argument("--out", required=True)

    n = sub.add_parser("none", help="plan nothing, and record why")
    n.add_argument("--reason", required=True)
    n.add_argument("--out", required=True)

    d = sub.add_parser("diff", help="plan the PR's changed functions (or full)")
    d.add_argument("--base", required=True, help="merge-base SHA")
    d.add_argument("--head", required=True, help="PR head SHA")
    d.add_argument("--stats", required=True, help="mutants/mutmut-stats.json")
    d.add_argument("--shadow", action="store_true",
                   help="also plan the full set, and gate on it (the nightly's shadow; "
                        "no pull request passes it since the diff gate binds)")
    d.add_argument("--exempt-unmutated", action="store_true",
                   help="pull requests only: a plan with an empty scope whose "
                        "paths mutate nothing (see mutated_inputs) plans none")
    d.add_argument("--shards", type=int, default=FULL_SHARDS,
                   help="full set's width when forced or shadowed")
    d.add_argument("--root", default=str(ROOT), help="repo root (default: this checkout)")
    d.add_argument("--out", required=True)

    b = sub.add_parser("base", help="print the commit the diff plan diffs against")
    b.add_argument("--event", required=True, help="github.event_name")
    b.add_argument("--sha", required=True, help="the commit the shards check out")
    b.add_argument("--base-sha", required=True, help="the event's base SHA")
    b.add_argument("--head-sha", required=True, help="the event's head SHA")
    b.add_argument("--root", default=str(ROOT), help="repo root (default: this checkout)")

    ni = sub.add_parser("nightly", help="the full plan, plus an advisory diff shadow")
    ni.add_argument("--base", required=True,
                    help="commit of the newest green real whole-codebase run")
    ni.add_argument("--base-run", default="", help="that run's id, for the reason only")
    ni.add_argument("--head", required=True, help="tonight's commit")
    ni.add_argument("--stats", required=True, help="mutants/mutmut-stats.json")
    ni.add_argument("--reason", required=True, help="why tonight is a full run")
    ni.add_argument("--shards", type=int, default=FULL_SHARDS)
    ni.add_argument("--root", default=str(ROOT), help="repo root (default: this checkout)")
    ni.add_argument("--out", required=True)

    m = sub.add_parser("matrix", help="print the shard matrix as compact JSON")
    m.add_argument("--plan", required=True)
    m.add_argument("--advisory", action="store_true",
                   help="the advisory sets' shards instead of the gating ones")

    p = sub.add_parser("patterns",
                       help="write one shard's `mutmut run` arguments to --out, NUL-separated")
    p.add_argument("--plan", required=True)
    p.add_argument("--set", required=True, dest="name")
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--out", required=True,
                   help="file to write the arguments to, each ended by a NUL byte")

    args = ap.parse_args(argv)

    if args.cmd == "full":
        if args.shards < 1:
            ap.error("--shards must be at least 1")
        _write(args.out, full_plan(Path(args.root), args.shards,
                                   args.reason or ["full run"],
                                   ledger_eligible=args.ledger_eligible))
        return 0
    if args.cmd == "none":
        _write(args.out, none_plan(args.reason))
        return 0
    if args.cmd == "diff":
        if args.shards < 1:
            ap.error("--shards must be at least 1")
        _write(args.out, diff_plan(Path(args.root), args.base, args.head,
                                   Path(args.stats), shadow=args.shadow,
                                   shards=args.shards,
                                   exempt_unmutated=args.exempt_unmutated))
        return 0
    if args.cmd == "base":
        # The SHA alone on stdout, because ci.yml captures it with $(...); the
        # reason on stderr, so the log says which base the plan used.
        try:
            base, why = diff_base(Path(args.root), args.event, args.sha,
                                  base_sha=args.base_sha, head_sha=args.head_sha)
        except (subprocess.CalledProcessError, ValueError) as exc:
            detail = getattr(exc, "stderr", None) or b""
            print("mutation_plan base: %s %s" % (exc, detail.decode("utf-8", "replace").strip()),
                  file=sys.stderr)
            return 1
        print("mutation_plan base: %s -- %s" % (base, why), file=sys.stderr)
        print(base)
        return 0
    if args.cmd == "nightly":
        if args.shards < 1:
            ap.error("--shards must be at least 1")
        _write(args.out, nightly_plan(Path(args.root), args.base, args.head,
                                      Path(args.stats), reason=args.reason,
                                      base_run=args.base_run, shards=args.shards))
        return 0
    if args.cmd == "matrix":
        # One line, no spaces: it is written to $GITHUB_OUTPUT as `matrix=...`
        # and read back with fromJSON, and a newline would end the value.
        try:
            entries = matrix(_read(args.plan), advisory=args.advisory)
        except ValueError as exc:
            # Exit 1 fails the planner, so `mutation` is red: a plan that
            # would make its gate set advisory is never run.
            print("mutation_plan matrix: %s" % exc, file=sys.stderr)
            return 1
        print(json.dumps(entries, separators=(",", ":")))
        return 0

    # patterns. Every entry written here becomes one argument to `mutmut run`,
    # and `mutmut run` with no argument runs EVERY mutant — so an empty answer
    # is a failure that writes no file, never an empty list the shell would
    # turn into an unfiltered 26-minute run.
    #
    # A file of NUL-terminated entries, not words on stdout: a diff shard names
    # up to MAX_NAMES mutants, and their module part comes from a file name the
    # PR chose, so it may hold a space, a glob character or a newline. The step
    # reads the file into a bash array with `read -d ''` and passes it quoted,
    # so no entry is ever word-split or globbed, and only a NUL -- which no
    # path can hold -- ends one.
    patterns = shard_patterns(_read(args.plan), args.name, args.index)
    if not patterns:
        print("mutation_plan patterns: set %r shard %d has no patterns"
              % (args.name, args.index), file=sys.stderr)
        return 1
    bad = [p for p in patterns if not isinstance(p, str) or not p or "\0" in p]
    if bad:
        # A NUL would end an entry early, splitting one argument in two.
        print("mutation_plan patterns: set %r shard %d has entries that are not "
              "one argument each: %s" % (args.name, args.index, json.dumps(bad[:3])),
              file=sys.stderr)
        return 1
    Path(args.out).write_bytes(b"".join(p.encode("utf-8") + b"\0" for p in patterns))
    # For the log: JSON, so a newline in a name stays `\n` on one line and
    # cannot start a workflow command.
    print("%d arguments: %s" % (len(patterns), json.dumps(patterns, ensure_ascii=False)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
