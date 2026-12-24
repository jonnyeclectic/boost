# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Rank catalogue entries for a detected stack: the engine behind `boost recommend`.

:func:`rank` scores each skill once, from its single strongest copy. It used
to add a name's score up once per catalogue *row*, and one name is often many
rows: registries vendor a skill into several directories (`skills/x` plus a
`plugins/<bundle>/skills/x` per bundle), ship it once per agent dotdir and
once per translation, and two taps can ship it too. On the 20-repo eval
corpus that ranked ``fastapi-pro`` at 840 for a FastAPI project — five
identical copies of a 168-point match — and ``python-patterns`` first at
1560, from twelve rows in seven translations of a match it makes only on
"python". Collapsing identical copies by content digest was not enough: a
translation has its own digest, so the translations still added up.

So one result is one (kind, name), scored as its best copy: a copy scores what
a lone row always did — the sum of its keyword matches, plus
:data:`CURATED_BONUS` when it is curated — and the name takes the highest.
That copy is the row shown, and so the one the install line names; among
equally strong copies it is the one recommend always showed, the first row
search returned. ``because`` is what that copy matched.
"""
from __future__ import annotations

from collections.abc import Iterable

from . import catalog
from .util import shell_arg

#: Added once to a copy that comes from a curated tap.
CURATED_BONUS = 10


def _row_key(entry: dict) -> tuple:
    """Which file in which tap: a row's identity, ``rag.entry_key``'s
    ``(tap, skill_md)``, read with ``.get`` so a synthesised row cannot raise
    out of a ranking."""
    return (entry.get("tap"), entry.get("skill_md"))


def _result_key(entry: dict) -> tuple[str, str]:
    """What one result stands for: ``(kind, name)``.

    Kind too, because a skill and a workflow of one name install as two
    items in two places (:func:`catalog.one_content`): neither stands in for
    the other.
    """
    return (entry.get("kind") or catalog.KIND_SKILL, entry["name"])


def rank(keywords: Iterable[str], entries: list[dict],
         exclude: frozenset[str] = frozenset()) -> list[dict]:
    """Score ``entries`` against the stack ``keywords``, best first.

    Each result is ``{"entry", "score", "because"}``, one per (kind, name):
    ``entry`` is that name's strongest copy, ``score`` that copy's score — the
    sum of what :func:`catalog.search` scored it for each keyword, plus
    :data:`CURATED_BONUS` when it is curated — and ``because`` the keywords
    it matched. Among equally strong copies the first row search returned
    wins. Names in ``exclude`` (already installed) are left out; ties sort by
    name, then kind.

    A keyword counts only where :func:`catalog.mentions_keyword` agrees the
    row is about it: `catalog.search` ranks substrings, which is right for a
    search box and wrong for a `because:` column (`ci` in re*ci*pes).
    """
    copies: dict[tuple, dict] = {}
    for kw in keywords:
        for e, s in catalog.search(kw, entries):
            if not catalog.mentions_keyword(catalog.entry_text(e), kw):
                continue
            copy = copies.setdefault(_row_key(e), {"entry": e, "score": 0,
                                                   "because": set()})
            if kw not in copy["because"]:
                copy["because"].add(kw)
                copy["score"] += s
    best: dict[tuple, dict] = {}
    # Dicts keep insertion order, so this visits copies in the order search
    # first returned them, and a later copy must beat — not tie — the best.
    for copy in copies.values():
        if copy["entry"].get("curated"):
            copy["score"] += CURATED_BONUS
        key = _result_key(copy["entry"])
        if key not in best or copy["score"] > best[key]["score"]:
            best[key] = copy
    return sorted((r for r in best.values()
                   if r["entry"]["name"] not in exclude),
                  key=lambda r: (-r["score"], r["entry"]["name"],
                                 _result_key(r["entry"])[0]))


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
