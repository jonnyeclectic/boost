# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Helpers shared across the split quality/health command modules.

These were private helpers inside ``quality.py`` when it held every check
command; lifting the two that both ``quality`` and ``safety`` need into one
place lets the modules split without either importing back into the other.
"""
from __future__ import annotations

import difflib
import sys
from itertools import chain

from ..core import integrity, lockfile, rules, store
from ..core import output as out
from ..errors import BoostError


def _s(n: int) -> str:
    """Plural suffix: "" for one, "s" otherwise."""
    return "" if n == 1 else "s"


def record_claude_config_dir() -> None:
    """Record this shell's ``CLAUDE_CONFIG_DIR`` if nothing is recorded yet
    (`rules.record_claude_config_dir`), and say so on stderr, where a
    ``--json`` run's stdout stays the report. The commands that write, move,
    check or remove user-scope Claude Code rules call it first."""
    line = rules.record_claude_config_dir()
    if line:
        out.info(line, stream=sys.stderr, wrap=True)


def _not_installed_hint(missing: list[str], candidates: list[str]) -> str:
    """The "see what is with `boost list`" hint, fronted by a close-match guess.

    A typo one character off an installed name (``lint brainstormin`` with
    only ``brainstorming`` installed) used to get the same bare hint as
    genuinely nonsense input — the fixed pointer to ``boost list`` says
    nothing a fuzzy match could have said directly. Checked against every
    missing name so a multi-name call still surfaces a guess for the one that
    has one, and deduplicated in case two misses guess the same candidate.
    """
    names = sorted(set(candidates))
    close: list[str] = []
    for n in missing:
        for c in difflib.get_close_matches(n, names, n=3):
            if c not in close:
                close.append(c)
    if not close:
        return "see what is with `boost list`"
    return ("closest matches: %s — see what is with `boost list`"
            % ", ".join(close))


def _require_lock_integrity() -> None:
    """Fail loudly, before iterating, if the lock file itself is broken.

    `lockfile.read()` collapses a missing/corrupt/wrong-schema lock into an
    empty skeleton so ordinary reads degrade cleanly — but that means
    `cmd_verify`/`cmd_drift` would iterate zero entries and report "nothing
    installed" for exactly the state they exist to catch: a store with real
    skills in it and no record of them. A missing lock over an empty store is
    a fresh install, not a fault, and so is one over store entries `boost
    sync` would not record (`store.missing_lock_dirs`) — the user's link to
    their own Claude skill, a Finder duplicate — or the remedy below would
    change nothing; a dir boost cannot read is named with its own remedy.
    Corrupt or wrong-schema is always reported, store empty or not, matching
    `boost doctor`'s wording so the two commands never disagree.
    """
    integ = lockfile.check()
    if integ.ok:
        return
    if integ.problem == "missing":
        lost, unreadable = store.missing_lock_dirs(integ)
        if lost:
            raise BoostError("lock file missing — the store has skills but "
                             "nothing is recorded", hint="run `boost sync`")
        if unreadable:
            raise BoostError(store.unreadable_line(unreadable))
        return
    if integ.problem in ("corrupt", "unreadable"):
        raise BoostError("lock file %s — %s"
                         % (lockfile.fault(integ), lockfile.remedy(integ)))
    if lockfile.newer(integ):
        raise BoostError("lock file %s" % lockfile.fault(integ),
                         hint=lockfile.remedy(integ))
    raise BoostError(
        "lock file schema is %s, expected v%d"
        % ("unreadable" if integ.version is None else "v%s" % integ.version,
           lockfile.SCHEMA_VERSION),
        hint=lockfile.remedy(integ))


def _iter_installed(names: list[str] | None = None) -> list[tuple[str, dict]]:
    """[(name, lock_entry)] — all installed skills, or the given names.

    A named item that exists in another lock section is declined with the
    truth ("X is a rule — this command applies to skills") instead of the
    "not installed" every skill-only accessor used to answer — the user can
    see it in `boost list`, so denying it exists reads as data loss.
    """
    skills = lockfile.installed()
    if names is not None:
        names = list(dict.fromkeys(names))  # order-preserving dedupe
        missing, other_kind = [], []
        for n in names:
            if n in skills:
                continue
            found = lockfile.find_any(n)
            if found is not None:
                other_kind.append((n, found[0]))
            else:
                missing.append(n)
        if other_kind:
            raise BoostError(
                "; ".join("%s is a %s — this command applies to skills"
                          % (n, kind) for n, kind in other_kind),
                hint="rules and workflows are governed by pin / quarantine / "
                     "verify / update")
        if missing:
            raise BoostError(
                "not installed: %s" % ", ".join(missing),
                hint=_not_installed_hint(missing, list(skills)))
        return [(n, skills[n]) for n in names]
    return sorted(skills.items())


def _iter_installed_rows(
        names: list[str] | None = None) -> list[integrity.InstalledSkill]:
    """:func:`_iter_installed`, across both scopes, each row with its ``dir``.

    For a command that *reads* skills — lint, test, conflict — where a skill
    installed ``--local`` is read from the repo's copy rather than reported
    "not installed" beside a ``boost list`` that shows it. ``None`` is every
    row of both locks (:func:`integrity.installed_skills`); a name resolves
    user scope first, then the current project (:func:`integrity.resolve_skill`),
    and a name neither holds as a skill gets exactly :func:`_iter_installed`'s
    error, since that is the one that tells "a rule" from "not installed".
    """
    if names is None:
        return integrity.installed_skills()
    rows, rest = [], []
    for n in dict.fromkeys(names):
        row = integrity.resolve_skill(n)
        if row is None:
            rest.append(n)
        else:
            rows.append(row)
    if rest:
        _iter_installed(rest)   # raises: not a user skill, not a project one
    return rows


def row_dir(row: integrity.InstalledSkill):
    """The directory to read ``row`` from: its copy, else the store path.

    A row whose copy is gone still needs a path for a reader to report
    "missing SKILL.md" from rather than crash on None.
    """
    return row.dir if row.dir is not None else store.skill_store_dir(row.name)


def _shadowed_kinds(name: str, acted_kind: str) -> list[str]:
    """Other lock sections also holding ``name``.

    `find_any` resolves a bare name skill-first, which is right for reads but
    silently wrong for governance: acting on the skill while a same-named rule
    stays live in CLAUDE.md must at least be *said*. Callers warn with this.
    """
    return [k for k, section in lockfile.all_installed().items()
            if k != acted_kind and name in section]


def _iter_installed_all(
        names: list[str] | None = None) -> list[tuple[str, str, dict]]:
    """[(kind, name, lock_entry)] across every section, or the given names.

    ``None`` is "every section"; ``[]`` is "nothing", and the two are not the
    same question. `boost verify <project-only name>` builds the user-scope
    filter by dropping names the user lock cannot resolve, so a name that lives
    only in the repo leaves it empty — and a truthiness test read that as "grade
    everything", failing the run on items the user never named.
    """
    if names is not None:
        names = list(dict.fromkeys(names))  # order-preserving dedupe
        out, missing = [], []
        for n in names:
            found = lockfile.find_any(n)
            if found is None:
                missing.append(n)
            else:
                out.append((found[0], n, found[1]))
        if missing:
            all_names = chain.from_iterable(lockfile.all_installed().values())
            raise BoostError(
                "not installed: %s" % ", ".join(missing),
                hint=_not_installed_hint(missing, list(all_names)))
        return out
    return [(kind, n, e)
            for kind, section in lockfile.all_installed().items()
            for n, e in sorted(section.items())]
