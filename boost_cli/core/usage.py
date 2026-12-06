# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Which boost skills Claude Code has not used lately, and what they cost.

Every skill linked into Claude Code costs characters in its always-loaded
skill listing (:mod:`listing`) whether or not it is ever invoked. Claude Code
records each invocation in its global config file, under a ``skillUsage``
key. The format is undocumented; this is the shape read from two real files
on 2026-12-06::

    {"<name>": {"usageCount": <int >= 1>, "lastUsedAt": <epoch milliseconds>}}

A plain key is a personal or project skill and a ``plugin:skill`` key a
plugin's, which boost does not manage; a skill never invoked has no key.

The file is Claude Code's ``.claude.json``, which also holds its auth state,
so only the ``skillUsage`` value is kept, and nothing read from the file is
ever logged, printed or stored. Anything unexpected in that value — one
entry of the wrong shape included — means "no usage data", never an error:
skipping a bad entry would report a skill that was used as never used.
"""
from __future__ import annotations

import json
import os
import stat
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, TypeGuard

from . import foreign, frontmatter, listing, paths, store, util

#: The config key Claude Code records skill use under.
KEY = "skillUsage"
#: How long a skill may go unused, and must have been installed, by default.
DEFAULT_DAYS = 30
DAY_MS = 86_400_000
#: The smallest ``lastUsedAt`` taken as milliseconds (2001-09-09). A
#: seconds-valued stamp is far below it, and read as milliseconds it would
#: date every skill's last use to January 1970.
MIN_MS = 10**12
#: The largest one that renders as a date (9999-12-31T23:59:59.999Z).
MAX_MS = 253_402_300_799_999

#: ``{name: (usageCount, lastUsedAt)}``.
Usage = dict[str, tuple[int, int]]

#: What to do about an unused skill. Not ``disable-model-invocation: true``:
#: that edits a boost-managed SKILL.md, which ``verify`` then reports as
#: modified and ``boost update`` may overwrite.
HINT = ("`boost uninstall NAME` removes one from every agent and from the "
        "listing")


def config_path() -> Path:
    """The ``.claude.json`` of the Claude Code home boost links into.

    Claude Code keeps it beside its config dir, at ``~/.claude.json``, when
    that dir is the default ``~/.claude``, and inside it otherwise
    (``$CLAUDE_CONFIG_DIR/.claude.json``). The home is
    :func:`foreign.claude_home`, the profile that reads boost's links, not
    the one that launched this shell.
    """
    home = foreign.claude_home()
    if home == paths.home() / ".claude":
        return paths.home() / ".claude.json"
    return home / ".claude.json"


def _whole(value: object, low: int, high: int | None = None) -> TypeGuard[int]:
    """True for an int (never a bool) from ``low`` up to ``high``."""
    return (isinstance(value, int) and not isinstance(value, bool)
            and value >= low and (high is None or value <= high))


def parse(raw: object) -> Usage | None:
    """The ``skillUsage`` value as ``{name: (count, last_used_ms)}``.

    ``None`` unless every entry has the verified shape; plugin keys are
    checked, then dropped. Fields beyond the two are ignored.
    """
    if not isinstance(raw, dict):
        return None
    found: Usage = {}
    for name, rec in raw.items():
        if not isinstance(rec, dict):
            return None
        count, last = rec.get("usageCount"), rec.get("lastUsedAt")
        if not (_whole(count, 1) and _whole(last, MIN_MS, MAX_MS)):
            return None
        if ":" not in name:
            found[name] = (count, last)
    return found


def _nonblocking(path: str, flags: int) -> int:
    """``open``'s opener with ``O_NONBLOCK`` added where the OS has one."""
    return os.open(path, flags | getattr(os, "O_NONBLOCK", 0))


def read(path: Path | None = None) -> Usage | None:
    """:func:`parse` of the ``skillUsage`` in ``path`` (:func:`config_path`).

    ``None`` when the file is missing, not a regular file, not a JSON
    object, or holds no usable key. Opened non-blocking and checked with
    ``fstat``, so a FIFO or a device there is never waited on or read.
    """
    where = config_path() if path is None else path
    try:
        # Not `Path.open`: it takes no `opener`.
        with open(where, "rb", opener=_nonblocking) as f:  # noqa: FURB117
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return None
            data = json.loads(f.read())
    except (OSError, ValueError, RecursionError):
        return None
    return parse(data.get(KEY)) if isinstance(data, dict) else None


class Linked(NamedTuple):
    """A boost skill in Claude Code's dir: its name, lock stamp and cost."""
    name: str
    installed_at: str | None
    chars: int


def linked(skills: Mapping[str, object], where: Path | None,
           costs: Mapping[str, int] | None = None) -> list[Linked]:
    """The lock's ``skills`` that Claude Code lists from ``where``, by name.

    One counts when its entry in ``where`` is boost's link into the store
    (:func:`store.is_boost_link`, the test that records the lock's
    ``agents``) and holds a SKILL.md, so a sidelined, quarantined or
    ``--agent cursor`` install is not one. ``costs`` is a
    :func:`listing.measure` of ``where`` already in hand; without it each
    skill is measured here.
    """
    if where is None:
        return []
    found = []
    for name in sorted(skills):
        link = where / name
        if not store.is_boost_link(link):
            continue
        chars = listing.skill_cost(link) if costs is None else costs.get(name)
        if chars is None:
            continue
        entry = skills[name]
        stamp = entry.get("installed_at") if isinstance(entry, dict) else None
        found.append(Linked(name, stamp if isinstance(stamp, str) else None,
                            chars))
    return found


def declared_name(skill_dir: Path) -> str:
    """The frontmatter ``name`` of ``skill_dir``'s SKILL.md, or ``""``.

    A fence that never closes parses as no frontmatter, so it has none.
    """
    try:
        text = listing.read_head(skill_dir / "SKILL.md")
    except OSError:
        return ""
    name = frontmatter.parse(text)[0].get("name")
    return name.strip() if isinstance(name, str) else ""


def name_reader(where: Path | None) -> Callable[[str], str]:
    """:func:`report`'s ``name_of``: :func:`declared_name` in ``where``."""
    return lambda name: "" if where is None else declared_name(where / name)


def now_ms() -> int:
    """The current time in epoch milliseconds, as ``lastUsedAt`` counts."""
    return int(time.time() * 1000)


def cutoff(days: int, now: int) -> int:
    """The epoch millisecond ``days`` days before ``now``."""
    return now - days * DAY_MS


def _ms(stamp: str | None) -> int | None:
    """A lock stamp as epoch milliseconds; ``None`` when it does not parse."""
    secs = util.epoch_from_iso(stamp)
    return None if secs is None else int(secs * 1000)


def is_new(skill: Linked, cut: int) -> bool:
    """True when ``skill`` was installed after ``cut``: too new to judge.

    A stamp that does not parse is judged, as an install of unknown age.
    """
    at = _ms(skill.installed_at)
    return at is not None and at > cut


def age_days(stamp: str | None, now: int) -> int | None:
    """Whole days from ``stamp`` to ``now``; ``None`` when it does not parse."""
    at = _ms(stamp)
    return None if at is None else (now - at) // DAY_MS


class Row(NamedTuple):
    """An unused skill: ``last_used`` is epoch ms, ``None`` with no record."""
    name: str
    installed_at: str | None
    last_used: int | None
    uses: int
    chars: int


@dataclass(frozen=True)
class Report:
    """Unused skills, costliest first, and how many were too new to judge."""
    rows: list[Row]
    too_new: int

    @property
    def chars(self) -> int:
        """What the unused skills cost the listing, together."""
        return sum(r.chars for r in self.rows)


def _record(found: Usage, names: list[str]) -> tuple[int, int | None]:
    """``(uses, last use)`` across each distinct, non-empty one of ``names``."""
    hits = [found[n] for n in dict.fromkeys(names) if n and n in found]
    if not hits:
        return 0, None
    return sum(c for c, _ in hits), max(t for _, t in hits)


def report(found: Usage, skills: list[Linked], cut: int,
           name_of: Callable[[str], str]) -> Report:
    """The ``skills`` with no recorded use since ``cut``.

    A skill installed after ``cut`` is counted in ``too_new`` and not looked
    up. Claude Code names a skill by its frontmatter ``name``, else its
    directory, so a key under either counts; ``name_of(dirname)`` gives the
    first, and is asked only when the directory name shows no use since
    ``cut``. Two records are merged: their uses add, and the newest counts.
    """
    rows, too_new = [], 0
    for s in skills:
        if is_new(s, cut):
            too_new += 1
            continue
        uses, last = _record(found, [s.name])
        if last is None or last < cut:
            uses, last = _record(found, [s.name, name_of(s.name)])
        if last is None or last < cut:
            rows.append(Row(s.name, s.installed_at, last, uses, s.chars))
    rows.sort(key=lambda r: (-r.chars, r.name))
    return Report(rows, too_new)


def doctor_note(skills: Mapping[str, object], where: Path,
                costs: Mapping[str, int], now: int,
                load: Callable[[], Usage | None] = read) -> str | None:
    """:func:`doctor_line` over :data:`DEFAULT_DAYS`, or ``None`` when no
    skill qualifies or there is no usage data.

    ``skills`` is the user lock's and ``costs`` doctor's own
    :func:`listing.measure` of ``where``. The config file is loaded only
    once some linked skill is old enough to judge, so a machine with
    nothing to report never opens it.
    """
    cut = cutoff(DEFAULT_DAYS, now)
    judged = [s for s in linked(skills, where, costs) if not is_new(s, cut)]
    if not judged:
        return None
    found = load()
    if found is None:
        return None
    rep = report(found, judged, cut, name_reader(where))
    return doctor_line(rep, DEFAULT_DAYS) if rep.rows else None


def _iso(ms: int) -> str:
    return util.iso_from_epoch(ms / 1000)


def age_cell(stamp: str | None, now: int) -> str:
    """The table's INSTALLED cell: whole days since ``stamp``, or ``?``."""
    age = age_days(stamp, now)
    return "?" if age is None else "%dd ago" % age


def last_cell(last: int | None) -> str:
    """The table's LAST USED cell: how long ago, or ``never``."""
    return "never" if last is None else util.rel_time(_iso(last))


def _skills(n: int) -> str:
    return "%s skill%s" % (format(n, ","), "" if n == 1 else "s")


def _days(n: int) -> str:
    return "%d day%s" % (n, "" if n == 1 else "s")


def _unused(n: int, days: int) -> str:
    return "%s linked into Claude Code %s no recorded use in %s" % (
        _skills(n), "has" if n == 1 else "have", _days(days))


def summary_line(rep: Report, days: int) -> str:
    """``boost decay --unused``'s closing line: how many, and the total."""
    return "%s: %s chars of its always-loaded skill listing" % (
        _unused(len(rep.rows), days), format(rep.chars, ","))


def too_new_line(n: int, days: int) -> str:
    """The line saying how many skills were too new to judge."""
    return "%s installed in the last %s left out: too new to judge" % (
        _skills(n), _days(days))


def doctor_line(rep: Report, days: int) -> str:
    """``boost doctor``'s note, naming the command that lists them."""
    return "%s (%s chars of listing) · `boost decay --unused`" % (
        _unused(len(rep.rows), days), format(rep.chars, ","))


def no_data_line(source: str) -> str:
    """The one line for a config with no usable ``skillUsage``."""
    return ("no skill usage data: %s has no readable `skillUsage`, so no "
            "skill can be called unused" % source)


def none_line(days: int) -> str:
    """The line for usage data that shows every judged skill in use."""
    return "no boost skill linked into Claude Code has gone %s unused" % (
        _days(days))


def as_json(has_data: bool, source: str, days: int, rep: Report) -> dict:
    """``boost decay --unused --json``: one shape, with or without data."""
    return {
        "usage_data": has_data, "source": source, "days": days,
        "skills": [{"name": r.name, "installed_at": r.installed_at,
                    "last_used": (None if r.last_used is None
                                  else _iso(r.last_used)),
                    "uses": r.uses, "chars": r.chars} for r in rep.rows],
        "total_chars": rep.chars, "too_new": rep.too_new}
