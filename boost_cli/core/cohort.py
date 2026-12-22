# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Pure logic behind ``boost cohort apply``'s reporting and ``--skills`` parsing.

Kept out of ``commands/team.py`` so the counting/exit-code decision that
audit-cohort-findings found broken is covered by the mutation gate — it
targets ``boost_cli/core``, not ``boost_cli/commands``.
"""
from __future__ import annotations

from pathlib import Path

from . import jsonstate


def parse_skills(values: list[str]) -> list[str]:
    """Merge one or more ``--skills`` flag values into one skill-name list.

    Each value may itself be a comma list, so ``--skills a,b --skills c`` and
    ``--skills a --skills b --skills c`` both produce ``["a", "b", "c"]``.
    Without this, argparse's plain default (one string, last flag wins) makes
    a repeated ``--skills`` silently discard every earlier occurrence instead
    of appending to it.
    """
    return [s.strip() for v in values for s in v.split(",") if s.strip()]


def create_warning(name: str, shipped: bool, why: str | None) -> str | None:
    """What ``cohort create`` warns about a member ``apply`` will skip, or None.

    ``shipped`` is whether any tap answers to ``name`` as written; ``why`` is
    the reason it still resolves to no one copy, which with ``shipped`` can
    only be ambiguity. Before this, ``create`` asked only whether some tap
    shipped the name, so a name several taps ship was accepted in silence and
    every ``apply`` after it skipped the member.
    """
    if not shipped:
        return "skill %r not found in any tap (kept anyway)" % name
    if why:
        return "skill %r is ambiguous — %s (kept anyway)" % (name, why)
    return None


def apply_summary(installed: int, present: int, missing: int,
                  failed: int = 0) -> str:
    """The one-line summary ``cohort apply`` prints after a rollout pass.

    ``missing`` (a cohort member not found in any tap) is reported alongside
    the other two counts rather than silently dropped — a cohort whose only
    member is missing used to report "0 installed, 0 already present" with
    the member accounted for nowhere. Suppressed when zero so an unaffected
    rollout keeps the original two-clause wording. ``failed`` (a member the
    install refused, e.g. by policy) is counted the same way.
    """
    bits = ["%d installed" % installed, "%d already present" % present]
    if missing:
        bits.append("%d not found" % missing)
    if failed:
        bits.append("%d failed" % failed)
    return "applied: " + ", ".join(bits)


def apply_exit_code(installed: int, present: int, missing: int,
                    failed: int = 0) -> int:
    """1 when any member failed to install, or when a rollout pass found
    missing members and did nothing else.

    ``apply`` used to return 0 unconditionally, even when every member of
    the only cohort applied was missing from every tap — a rollout that
    silently did nothing looked identical to a clean, uneventful pass. A
    member the install refused is a failure whatever else landed, as it is
    for ``bundle install``: the rollout did not reach the state it names.
    """
    if failed:
        return 1
    return 1 if missing and not installed and not present else 0


def created_stamp(existing: dict | None, now: str) -> object:
    """The ``created`` that ``cohort create`` writes for cohort ``existing``.

    A cohort named again is replaced, not started over, so its ``created`` is
    kept; a new one is stamped ``now``. So is one with no ``created`` at all:
    :func:`shape_error` requires only ``skills`` and ``percent``, so a
    hand-written cohort without it lists and applies, and ``create`` over it
    indexed the missing key and crashed with a KeyError (exit 70). A
    ``created`` that is present is kept as written, whatever it holds.
    """
    return (existing or {}).get("created", now)


def shape_error(cohorts: dict) -> str | None:
    """Why a parsed ``cohorts.json`` can't be walked, or ``None`` if it can.

    Every action indexes ``spec["percent"]`` and iterates ``spec["skills"]``,
    so a cohort that is not an object, or that lacks either field in the
    right type, crashed ``list``/``status``/``apply`` with a TypeError (exit
    70). ``bool`` is refused as a percent even though it is an ``int``: a
    ``true`` rollout is a hand-edit, not a 1% one.
    """
    for name, spec in cohorts.items():
        if not isinstance(spec, dict):
            return "cohort %r is a %s, not an object" % (
                name, type(spec).__name__)
        skills = spec.get("skills")
        if not isinstance(skills, list) or not all(
                isinstance(s, str) for s in skills):
            return "cohort %r has no list of skill names" % name
        percent = spec.get("percent")
        if isinstance(percent, bool) or not isinstance(percent, int):
            return "cohort %r has no integer percent" % name
    return None


def load(path: Path) -> tuple[dict, str | None]:
    """``(cohorts, None)``, or ``({}, message)`` when ``path`` is unusable.

    A missing file is ``({}, None)`` — no cohorts yet. Anything else that is
    not a well-formed cohort map is an error naming the file, so a reader can
    refuse cleanly and a writer can quarantine rather than overwrite.
    """
    data, err = jsonstate.read_object(path)
    if err is not None:
        return {}, err
    if data is None:
        return {}, None
    bad = shape_error(data)
    if bad is not None:
        return {}, "%s: %s" % (path, bad)
    return data, None
