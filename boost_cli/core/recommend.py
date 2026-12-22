# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Rank catalogue entries for a detected stack: the engine behind `boost recommend`.

:func:`rank` scores each distinct skill once. It used to add a name's score up
once per catalogue *row*, and registries vendor one skill into several
directories — `skills/x` plus a `plugins/<bundle>/skills/x` per bundle — so a
skill scored once per copy. On the 20-repo eval corpus that ranked
``fastapi-pro`` at 840 for a FastAPI project (five identical copies of a
168-point match) and put ``python-patterns`` first on 12 rows of a match it
makes only on "python", while the purpose-built ``python-fastapi-ddd-*`` skills
sat at ranks 27-31: outside the eight rows shown and the AI shortlist alike.

Two collapses, for two different kinds of repetition:

- **Copies of one skill** share a content digest (``entry["content"]``, see
  CLAUDE.md "two identities"): they are one unit, scored once per keyword. A
  row with no digest is only ever itself — two absences never match.
- **Different skills sharing a name** (a registry's translations, two taps'
  homonyms) have different digests, and recommend shows one row per name: that
  row is the name's best skill, never the sum of all of them. Summing would put
  a name's rank back in the hands of how many variants it has.
"""
from __future__ import annotations

from collections.abc import Iterable

from . import catalog

#: Added once to a skill whose shown copy comes from a curated tap.
CURATED_BONUS = 10


def _row_key(entry: dict) -> tuple:
    """Which file in which tap: a row's identity (``rag.entry_key``'s fields,
    read with ``.get`` so a synthesised row cannot raise out of a ranking)."""
    return (entry.get("tap"), entry.get("skill_md"), entry.get("rel_dir"),
            entry.get("name"))


def _unit_key(entry: dict) -> tuple:
    """What counts as one skill: its kind and content digest, else the row.

    Kind too, because a skill and a workflow saying the same thing install as
    two items in two places (:func:`catalog.one_content`).
    """
    digest = entry.get("content")
    if digest:
        return ("content", entry.get("kind") or catalog.KIND_SKILL, digest)
    return ("row", *_row_key(entry))


def _source_order(entry: dict) -> tuple:
    """Which copy of one skill to show: the user's curated tap first, then the
    registry's shipped confidence (``rag.source_rank``, the order
    :func:`catalog._same_thing` installs by), then the tap's name, then the
    shallowest path in it (:func:`catalog._canonical`: `skills/x` is the
    original and `plugins/pack/skills/x` the vendored copy)."""
    # Deferred, as catalog defers it: `rag` imports catalog at module level.
    from . import rag
    return (rag.source_rank(entry), str(entry.get("tap", "")),
            catalog._shallow_first(entry))


def rank(keywords: Iterable[str], entries: list[dict],
         exclude: frozenset[str] = frozenset()) -> list[dict]:
    """Score ``entries`` against the stack ``keywords``, best first.

    Each result is ``{"entry", "score", "because"}``: ``entry`` is the copy
    shown (:func:`_source_order`), ``score`` the sum over keywords of the
    best score any copy of that skill got for it (plus
    :data:`CURATED_BONUS` when the shown copy is curated), and ``because`` the
    set of keywords that skill matched. One result per name — the best skill
    of that name; names in ``exclude`` (already installed) are left out.
    Ties sort by name.

    A keyword counts only where :func:`catalog.mentions_keyword` agrees the
    row is about it: `catalog.search` ranks substrings, which is right for a
    search box and wrong for a `because:` column (`ci` in re*ci*pes).
    """
    units: dict[tuple, dict] = {}
    for kw in keywords:
        for e, s in catalog.search(kw, entries):
            if not catalog.mentions_keyword(catalog.entry_text(e), kw):
                continue
            unit = units.setdefault(_unit_key(e), {"rows": {}, "kw": {}})
            unit["rows"].setdefault(_row_key(e), e)
            unit["kw"][kw] = max(unit["kw"].get(kw, 0), s)
    best: dict[str, dict] = {}
    for unit in units.values():
        shown = min(unit["rows"].values(), key=_source_order)
        name = shown["name"]
        if name in exclude:
            continue
        rec = {"entry": shown,
               "score": sum(unit["kw"].values())
               + (CURATED_BONUS if shown.get("curated") else 0),
               "because": set(unit["kw"])}
        held = best.get(name)
        if held is None or (-rec["score"], _source_order(shown)) < (
                -held["score"], _source_order(held["entry"])):
            best[name] = rec
    return sorted(best.values(), key=lambda r: (-r["score"], r["entry"]["name"]))

