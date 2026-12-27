# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost list`'s FLAGS cell: spelled out, and in letters for a narrow pane.

With the six default agents the AGENTS cell is 48 characters, and the table
fitter used to drop FLAGS first whenever a row did not fit — below about 107
columns, so at 80 a modified, pinned, quarantined or tagged skill looked
exactly like a healthy one (in colour at 96-100 the column survived clipped,
``modified pinn…``). A flag is state, not chrome. :func:`full_cell` is the
cell as it always read; :func:`compact_cell` is one letter per state and one
``#`` for any tags, which ``output.table(compact=...)`` swaps in rather than
drop the column, and :func:`legend` is the line that says what the letters
mean. Tag names are the one thing the letters do not carry: a wider pane,
``boost list --tag``, ``boost info`` and ``--json`` all still name them.

The rule and workflow tables carry the same column (:func:`kind_flags`), and
where even the letters have no room beside the columns the table shows —
``output.table`` reports the column *folded* — :func:`flagged` says them
under the table, one ``name LETTERS`` pair per flagged row.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable

from . import output, scopes

#: A flag as ``(state, word)``: ``state`` picks its letter and colour, and
#: ``word`` is what the full cell prints (``sidelined:<by>``, ``#<tag>``).
Flag = tuple[str, str]

#: Each state's letter, in the order cells and the legend list them.
CODES: dict[str, str] = {"missing": "!", "modified": "M", "pinned": "P",
                         "quarantined": "Q", "sidelined": "S",
                         "project": "L", "stranded": "X", "tagged": "#"}

_PAINT: dict[str, Callable[[str], str]] = {
    "missing": lambda t: output.role(t, "danger"),
    "modified": lambda t: output.role(t, "warn"),
    "pinned": lambda t: output.aurora(t, "yellow"),
    "quarantined": lambda t: output.aurora(t, "pink"),
    "sidelined": lambda t: output.role(t, "muted"),
    "project": lambda t: output.role(t, "muted"),
    "stranded": lambda t: output.role(t, "danger"),
    "tagged": lambda t: output.role(t, "muted"),
}


def skill_flags(entry: dict, *, missing: bool = False,
                modified: bool = False) -> list[Flag]:
    """An installed skill's flags, in display order.

    ``missing`` (its store dir is gone) and ``modified`` (edited since
    install) are facts the caller measured; the rest are the lock row's.
    """
    flags: list[Flag] = []
    if missing:
        flags.append(("missing", "missing"))
    if modified:
        flags.append(("modified", "modified"))
    if entry.get("pinned"):
        flags.append(("pinned", "pinned"))
    if entry.get("quarantined"):
        flags.append(("quarantined", "quarantined"))
    if entry.get("sidelined_by"):
        flags.append(("sidelined", "sidelined:%s" % entry["sidelined_by"]))
    flags.extend(("tagged", "#%s" % t) for t in entry.get("tags") or [])
    return flags


def project_flags(entry: dict, *, modified: bool = False) -> list[Flag]:
    """A project skill's flags: edited since install, and `pin --local`."""
    return ([("modified", "modified")] if modified else []) + (
        [("pinned", "pinned")] if entry.get("pinned") else [])


def kind_flags(entry: dict) -> list[Flag]:
    """An installed rule's or workflow's flags: pinned, quarantined, and
    where it was installed ``--local`` (:func:`scopes.project_label`).

    ``project:<base>`` reads as ``L``; a project directory that no longer
    exists, ``project:<base> (gone)``, reads as ``X`` — `stranded`, as every
    other surface calls it — so the two never share a letter.
    """
    flags: list[Flag] = []
    if entry.get("pinned"):
        flags.append(("pinned", "pinned"))
    if entry.get("quarantined"):
        flags.append(("quarantined", "quarantined"))
    where = scopes.project_label(entry)
    if where is not None:
        flags.append(("stranded" if scopes.stranded(entry) else "project",
                      "project:" + where))
    return flags


def full_cell(flags: list[Flag]) -> str:
    """Every flag spelled out, coloured, space-separated."""
    return " ".join(_PAINT[state](word) for state, word in flags)


def compact_cell(flags: list[Flag]) -> str:
    """One coloured letter per state, and one ``#`` however many tags."""
    states = dict.fromkeys(state for state, _word in flags)
    return "".join(_PAINT[state](CODES[state]) for state in states)


def _pack(head: str, parts: list[str], width: int | None) -> list[str]:
    """``parts`` after ``head``, joined by `` · `` into lines no wider than
    ``width`` (one line when None), never splitting a part."""
    lines = [head + parts[0]]
    for part in parts[1:]:
        joined = lines[-1] + " · " + part
        if width is None or output.visible_len(joined) <= width:
            lines[-1] = joined
        else:
            lines.append(" " * len(head) + part)
    return lines


def flagged(names: Iterable[str], rows: Iterable[list[Flag]],
            width: int | None = None) -> list[str]:
    """``flagged: brainstorming Q# · …``: each flagged row's letters, by name.

    For a table whose FLAGS column was folded: one pair per row with a flag,
    in row order, packed into ``width`` like :func:`legend`. Empty when no
    row has one.
    """
    parts = ["%s %s" % (name, compact_cell(flags))
             for name, flags in zip(names, rows, strict=True) if flags]
    return _pack("flagged: ", parts, width) if parts else []


def legend(rows: Iterable[list[Flag]], width: int | None = None) -> list[str]:
    """``flags: M modified · …`` for the letters these rows show, as lines.

    In :data:`CODES` order whatever order the rows hold them in, so it reads
    the same from one run to the next. Packed into lines no wider than
    ``width`` (one line when None), and never between a letter and its word:
    `out.wrap` splits on any space, and at 40 columns it left a bare ``Q`` at
    the end of one line and ``quarantined`` at the start of the next. Empty
    when no row has a flag.
    """
    shown = {state for flags in rows for state, _word in flags}
    parts = ["%s %s" % (code, state) for state, code in CODES.items()
             if state in shown]
    return _pack("flags: ", parts, width) if parts else []
