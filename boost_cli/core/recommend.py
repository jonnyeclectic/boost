# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Rank catalogue entries for a detected stack: the engine behind `boost recommend`.

:func:`rank` scores each distinct skill once. It used to add a name's score up
once per catalogue *row*, and registries vendor one skill into several
directories — `skills/x` plus a `plugins/<bundle>/skills/x` per bundle — so a
skill scored once per copy. On the 20-repo eval corpus that ranked
``fastapi-pro`` at 840 for a FastAPI project: five identical copies of a
168-point match.

Copies of one skill share a content digest (``entry["content"]``, see
CLAUDE.md "two identities"), and count once per keyword. A row with no digest
is only ever itself — two absences never match. Nothing else changed: one row
per name, scored as the sum of the distinct skills under that name, shown as
the first row search returned for it, ``because`` every keyword any of its
rows matched.
"""
from __future__ import annotations

from collections.abc import Iterable

from . import catalog
from .util import shell_arg

#: Added once to a name whose shown row comes from a curated tap.
CURATED_BONUS = 10


def _row_key(entry: dict) -> tuple:
    """Which file in which tap: a row's identity, ``rag.entry_key``'s
    ``(tap, skill_md)``, read with ``.get`` so a synthesised row cannot raise
    out of a ranking."""
    return (entry.get("tap"), entry.get("skill_md"))


def _unit_key(entry: dict) -> tuple:
    """What counts as one skill: its kind and content digest, else the row.

    Kind too, because a skill and a workflow saying the same thing install as
    two items in two places (:func:`catalog.one_content`). The two shapes
    cannot meet: a digest is hex, a ``skill_md`` a path to a Markdown file.
    """
    digest = entry.get("content")
    if digest:
        return (entry.get("kind") or catalog.KIND_SKILL, digest)
    return _row_key(entry)


def rank(keywords: Iterable[str], entries: list[dict],
         exclude: frozenset[str] = frozenset()) -> list[dict]:
    """Score ``entries`` against the stack ``keywords``, best first.

    Each result is ``{"entry", "score", "because"}``, one per name: ``entry``
    is the first row :func:`catalog.search` returned for that name,
    ``because`` every keyword any of its rows matched, and ``score`` the sum
    of each match — except that a copy of a skill (:func:`_unit_key`) already
    counted for a keyword adds nothing for it. Search returns its best rows
    first, so the copy that counted scored highest. A curated shown row adds
    :data:`CURATED_BONUS`. Names in ``exclude`` (already installed) are left
    out; ties sort by name.

    A keyword counts only where :func:`catalog.mentions_keyword` agrees the
    row is about it: `catalog.search` ranks substrings, which is right for a
    search box and wrong for a `because:` column (`ci` in re*ci*pes).
    """
    agg: dict[str, dict] = {}
    counted: set[tuple] = set()
    for kw in keywords:
        for e, s in catalog.search(kw, entries):
            if not catalog.mentions_keyword(catalog.entry_text(e), kw):
                continue
            rec = agg.setdefault(e["name"], {"entry": e, "score": 0,
                                             "because": set()})
            rec["because"].add(kw)
            unit = (kw, _unit_key(e))
            if unit not in counted:
                counted.add(unit)
                rec["score"] += s
    for rec in agg.values():
        if rec["entry"].get("curated"):
            rec["score"] += CURATED_BONUS
    return sorted((r for r in agg.values()
                   if r["entry"]["name"] not in exclude),
                  key=lambda r: (-r["score"], r["entry"]["name"]))


def _picks(rows: list[dict], entry: dict) -> bool:
    """Whether :func:`catalog.resolve_one` over ``rows`` returns ``entry``.

    :func:`catalog.distinct_candidates` makes resolve_one's two collapses
    without raising: one candidate left is the row it would return, more is
    its refusal.
    """
    cands = catalog.distinct_candidates(rows)
    return len(cands) == 1 and _row_key(cands[0]) == _row_key(entry)


def install_args(entry: dict, pool: Iterable[dict]) -> str:
    """The arguments to `boost install` that install exactly ``entry``.

    The bare name when install resolves it to this row; ``tap:name`` when the
    bare name is ambiguous (several taps ship different skills under it) or
    resolves to another tap's copy; and ``--path`` too when the tap itself
    ships the name as more than one item, which ``tap:name`` alone answers
    with "matches N different skills" — the rule `boost search` applies to
    its next step (:func:`catalog.same_tap_path`). Shell-quoted, because the
    line is pasted into a shell.

    ``pool`` is the whole catalogue, never a ``--category`` slice of it:
    install resolves the name against everything. Of the eight rows a FastAPI
    project got on the 20-repo eval corpus, install refused seven by name.
    """
    name, tap = str(entry["name"]), str(entry["tap"])
    named = [e for e in pool if e.get("name") == name]
    if _picks(named, entry):
        return shell_arg(name)
    ref = shell_arg("%s:%s" % (tap, name))
    if _picks([e for e in named if e.get("tap") == tap], entry):
        return ref
    return "%s --path %s" % (ref, shell_arg(str(entry.get("rel_dir") or ".")))
