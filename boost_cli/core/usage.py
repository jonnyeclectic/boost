# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Which boost skills Claude Code has not used lately, and what they cost.

Every skill linked into Claude Code costs characters in its always-loaded
skill listing (:mod:`listing`) whether or not it is ever invoked. Claude Code
records each invocation in its profile's global config file, under a
``skillUsage`` key. The format is undocumented; this is the shape read from
two real files on 2026-12-06::

    {"<name>": {"usageCount": <int >= 1>, "lastUsedAt": <epoch milliseconds>}}

A plain key is a flat personal or project skill. A key with a colon is a
plugin's (``plugin:skill``) or a nested skill's (``<dir>:<name>``), and boost
links neither, so those are dropped. A skill never invoked has no key, and a
key is added only on a real dispatch, so an empty map is no evidence that
tracking ever ran: it is read as no data.

boost can link into more than one Claude Code profile — the ``claude-code``
agent row, and any other linking row whose dir is ``<p>/skills`` beside a
``<p>/.claude.json`` — and each keeps its own record. A skill is judged on
every profile it is linked into: uses add, the newest counts, and a profile
with no readable record leaves the skill out rather than calling it unused.

The file is Claude Code's ``.claude.json``, which also holds its auth state,
so only the ``skillUsage`` value is kept, and nothing read from the file is
ever logged, printed or stored. Anything unexpected in that value — one
entry of the wrong shape included — means "no usage data", never an error:
skipping a bad entry would report a skill that was used as never used.

A skill is too new to judge until it has been in a listing for the whole
window. Its lock's ``installed_at`` is not enough for that: a quarantine
release, a ``sync`` after an agent is re-enabled, and every other relink keep
it, so the later of it and the link's own mtime (``lstat``) counts. A link's
mtime is set when the link is made, and ``sync``, ``update`` and ``heal``
leave a standing one alone.
"""
from __future__ import annotations

import json
import os
import stat
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import starmap
from pathlib import Path
from typing import NamedTuple, TypeGuard

from ..errors import BoostError
from . import agents, foreign, frontmatter, listing, paths, store, util

#: The config key Claude Code records skill use under.
KEY = "skillUsage"
#: How the output names its source, once per report.
SOURCE = "Claude Code's undocumented `skillUsage` record"
#: How long a skill may go unused, and must have been listed, by default.
DEFAULT_DAYS = 30
DAY_MS = 86_400_000
#: The smallest ``lastUsedAt`` taken as milliseconds (2001-09-09). A
#: seconds-valued stamp is far below it, and read as milliseconds it would
#: date every skill's last use to January 1970.
MIN_MS = 10**12
#: The largest one that renders as a date (9999-12-31T23:59:59.999Z).
MAX_MS = 253_402_300_799_999
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
#: The largest config file read. Parsing costs about three times the file's
#: size in memory, on every ``doctor`` run; a real one is a few MB.
MAX_BYTES = 64 * 1024 * 1024

#: ``{name: (usageCount, lastUsedAt)}``.
Usage = dict[str, tuple[int, int]]

#: What to do about an unused skill. Not ``disable-model-invocation: true``:
#: that edits a boost-managed SKILL.md, which ``verify`` then reports as
#: modified and ``boost update`` may overwrite.
HINT = ("`boost uninstall NAME` removes one from every agent and from the "
        "listing")
#: The line for a report with no boost skill in any Claude Code profile.
NOT_LINKED = "no boost skill is linked into Claude Code"


def _named_by_env(home: Path) -> bool:
    """True when an absolute ``$CLAUDE_CONFIG_DIR`` resolves to ``home``."""
    env = os.environ.get("CLAUDE_CONFIG_DIR", "")
    return (Path(env).is_absolute()
            and os.path.realpath(env) == os.path.realpath(home))


def config_path() -> Path:
    """The ``.claude.json`` of the Claude Code home boost links into.

    Claude Code reads ``join(CLAUDE_CONFIG_DIR || homedir(), ".claude.json")``,
    so it is beside the default ``~/.claude``, at ``~/.claude.json``, and
    inside any other home — including ``~/.claude`` itself when an absolute
    ``$CLAUDE_CONFIG_DIR`` names it. The home is
    :func:`foreign.claude_home`, the profile that reads boost's links, not
    whichever one launched this shell.
    """
    home = foreign.claude_home()
    if home == paths.home() / ".claude" and not _named_by_env(home):
        return paths.home() / ".claude.json"
    return home / ".claude.json"


class Profile(NamedTuple):
    """A Claude Code profile boost links into: its skills dir and config."""
    skills: Path
    config: Path


def _profile_config(skills_dir: Path) -> Path | None:
    """``<p>/.claude.json`` for a ``<p>/skills`` dir beside one, else None.

    ``lexists``: a config that is there but unreadable still marks a
    profile, whose skills are then left out rather than judged without it.
    """
    cfg = skills_dir.parent / ".claude.json"
    return cfg if skills_dir.name == "skills" and os.path.lexists(cfg) else None


def profiles() -> list[Profile]:
    """Every enabled linking row that is a Claude Code profile, claude-code's
    first; one per skills dir. Empty when the agent table cannot be read."""
    try:
        rows = agents.linking_agents()
    except BoostError:
        return []
    found: dict[Path, Path] = {}
    for name in sorted(rows, key=lambda n: (n != listing.CLAUDE, n)):
        skills_dir = Path(rows[name])
        cfg = (config_path() if name == listing.CLAUDE
               else _profile_config(skills_dir))
        if cfg is not None:
            found.setdefault(skills_dir, cfg)
    return list(starmap(Profile, found.items()))


def _whole(value: object, low: int, high: int | None = None) -> TypeGuard[int]:
    """True for an int (never a bool) from ``low`` up to ``high``."""
    return (isinstance(value, int) and not isinstance(value, bool)
            and value >= low and (high is None or value <= high))


def parse(raw: object) -> Usage | None:
    """The ``skillUsage`` value as ``{name: (count, last_used_ms)}``.

    ``None`` for an empty map, and unless every entry has the verified
    shape; colon keys are checked, then dropped. Fields beyond the two are
    ignored.
    """
    if not isinstance(raw, dict) or not raw:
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

    ``None`` when the file is missing, not a regular file, over
    :data:`MAX_BYTES`, not a JSON object, or holds no usable key. Opened
    non-blocking and checked with ``fstat`` before a byte is read, so a FIFO
    or a device there is never waited on or read.
    """
    where = config_path() if path is None else path
    try:
        # Not `Path.open`: it takes no `opener`.
        with open(where, "rb", opener=_nonblocking) as f:  # noqa: FURB117
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_BYTES:
                return None
            data = json.loads(f.read())
    except (OSError, ValueError, RecursionError):
        return None
    return parse(data.get(KEY)) if isinstance(data, dict) else None


class Linked(NamedTuple):
    """A boost skill in Claude Code's listing.

    ``since`` is epoch ms, the later of its lock stamp and its newest link,
    or ``None`` when neither reads; ``dirs`` are the profiles' skills dirs
    holding its link, in :func:`profiles` order.
    """
    name: str
    installed_at: str | None
    since: int | None
    chars: int
    dirs: tuple[Path, ...]


def _ms(stamp: str | None) -> int | None:
    """A lock stamp as epoch milliseconds; ``None`` when it does not parse."""
    secs = util.epoch_from_iso(stamp)
    return None if secs is None else int(secs * 1000)


def _link_ms(link: Path) -> int | None:
    """When the link itself was made, in epoch ms; ``None`` if it is gone."""
    try:
        return os.lstat(link).st_mtime_ns // 1_000_000
    except OSError:
        return None


def _cost_in(skills_dir: Path, name: str,
             costs: Mapping[Path, Mapping[str, int]] | None) -> int | None:
    """``name``'s listing cost in ``skills_dir``: from ``costs`` when they
    cover that dir, else measured."""
    measured = None if costs is None else costs.get(skills_dir)
    if measured is None:
        return listing.skill_cost(skills_dir / name)
    return measured.get(name)


def _linked_one(name: str, entry: object, dirs: Sequence[Path],
                costs: Mapping[Path, Mapping[str, int]] | None
                ) -> Linked | None:
    """:class:`Linked` for one lock row, or ``None`` when no dir lists it."""
    held: list[Path] = []
    chars: int | None = None
    times: list[int | None] = []
    for d in dirs:
        if not store.is_boost_link(d / name):
            continue
        c = _cost_in(d, name, costs)
        if c is None:
            continue
        held.append(d)
        chars = c if chars is None else chars
        times.append(_link_ms(d / name))
    if chars is None:
        return None
    stamp = entry.get("installed_at") if isinstance(entry, dict) else None
    stamp = stamp if isinstance(stamp, str) else None
    known = [t for t in (_ms(stamp), *times) if t is not None]
    return Linked(name, stamp, max(known, default=None), chars, tuple(held))


def linked(skills: Mapping[str, object], dirs: Sequence[Path],
           costs: Mapping[Path, Mapping[str, int]] | None = None
           ) -> list[Linked]:
    """The lock's ``skills`` that a Claude Code profile in ``dirs`` lists.

    One counts in a dir when its entry there is boost's link into the store
    (:func:`store.is_boost_link`, the test that records the lock's
    ``agents``) and holds a SKILL.md, so a sidelined, quarantined or
    ``--agent cursor`` install is not one. ``costs`` maps a dir to a
    :func:`listing.measure` of it already in hand; a dir it does not cover
    is measured here. The cost is the first dir's: every link leads to the
    same store copy.
    """
    found = []
    for name in sorted(skills):
        one = _linked_one(name, skills[name], dirs, costs)
        if one is not None:
            found.append(one)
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


def now_ms() -> int:
    """The current time in epoch milliseconds, as ``lastUsedAt`` counts."""
    return int(time.time() * 1000)


def cutoff(days: int, now: int) -> int:
    """The epoch millisecond ``days`` days before ``now``."""
    return now - days * DAY_MS


def is_new(skill: Linked, cut: int) -> bool:
    """True when ``skill`` entered a listing after ``cut``: too new to judge.

    With neither a stamp nor a link time it is judged, at unknown age.
    """
    return skill.since is not None and skill.since > cut


def age_days(since: int | None, now: int) -> int | None:
    """Whole days from ``since`` to ``now``; ``None`` without a time."""
    return None if since is None else (now - since) // DAY_MS


class Row(NamedTuple):
    """An unused skill: ``last_used`` is epoch ms, ``None`` with no record."""
    name: str
    installed_at: str | None
    since: int | None
    last_used: int | None
    uses: int
    chars: int


@dataclass(frozen=True)
class Report:
    """Unused skills, costliest first; how many were too new to judge, and
    how many were left out for a profile with no readable record."""
    rows: list[Row]
    too_new: int
    unknown: int = 0

    @property
    def chars(self) -> int:
        """What the unused skills cost the listing, together."""
        return sum(r.chars for r in self.rows)


def _record(maps: list[Usage], names: list[str]) -> tuple[int, int | None]:
    """``(uses, last use)`` across ``maps`` under each distinct, non-empty
    one of ``names``."""
    hits = [m[n] for m in maps for n in dict.fromkeys(names) if n and n in m]
    if not hits:
        return 0, None
    return sum(c for c, _ in hits), max(t for _, t in hits)


def report(found: Mapping[Path, Usage | None], skills: list[Linked], cut: int,
           name_of: Callable[[Path], str] = declared_name) -> Report:
    """The ``skills`` with no recorded use since ``cut``.

    ``found`` maps each profile's skills dir to its usage, ``None`` for none
    readable. A skill that entered a listing after ``cut`` is counted in
    ``too_new`` and not looked up, and one linked into a profile with no
    usage is counted in ``unknown``. Claude Code names a skill by its
    frontmatter ``name``, else its directory, so a key under either counts;
    ``name_of(link)`` gives the first, and is asked only when the directory
    name shows no use since ``cut``. Records merge across names and
    profiles: their uses add, and the newest counts.
    """
    rows, too_new, unknown = [], 0, 0
    for s in skills:
        if is_new(s, cut):
            too_new += 1
            continue
        maps = [m for m in (found.get(d) for d in s.dirs) if m is not None]
        if len(maps) < len(s.dirs):
            unknown += 1
            continue
        uses, last = _record(maps, [s.name])
        if last is None or last < cut:
            uses, last = _record(maps, [s.name, name_of(s.dirs[0] / s.name)])
        if last is None or last < cut:
            rows.append(Row(s.name, s.installed_at, s.since, last, uses,
                            s.chars))
    rows.sort(key=lambda r: (-r.chars, r.name))
    return Report(rows, too_new, unknown)


def doctor_note(skills: Mapping[str, object], profs: Sequence[Profile],
                costs: Mapping[Path, Mapping[str, int]], now: int,
                load: Callable[[Path], Usage | None] = read) -> str | None:
    """:func:`doctor_line` over :data:`DEFAULT_DAYS`, or ``None`` when no
    skill qualifies or there is no usage data.

    ``skills`` is the user lock's and ``costs`` doctor's own
    :func:`listing.measure` results. A profile's config is loaded only once
    a skill linked into it is old enough to judge, so a machine with nothing
    to report opens none.
    """
    cut = cutoff(DEFAULT_DAYS, now)
    judged = [s for s in linked(skills, [p.skills for p in profs], costs)
              if not is_new(s, cut)]
    if not judged:
        return None
    held = {d for s in judged for d in s.dirs}
    found = {p.skills: load(p.config) for p in profs if p.skills in held}
    rep = report(found, judged, cut)
    return doctor_line(rep, DEFAULT_DAYS) if rep.rows else None


def listing_notes(skills: Mapping[str, object]) -> list[tuple[str, str]]:
    """``boost doctor``'s listing notes as ``(check, message)`` pairs: the
    size of Claude Code's skill listing, then :func:`doctor_note`.

    One source for CLI ``boost doctor`` and MCP ``boost_doctor``, so the two
    cannot disagree by a note. ``skills`` is the user lock's. Both are notes,
    never issues: the budget moves with the model and the user's settings,
    and a skill unused for a month may still be wanted.
    """
    notes: list[tuple[str, str]] = []
    listed_in = listing.claude_skills_dir()
    costs: dict[Path, dict[str, int]] = {}
    if listed_in is not None:
        costs[listed_in] = listing.measure(listed_in)
        now = listing.total(costs[listed_in])
        if now.count:
            notes.append(("skill-listing",
                          listing.doctor_line(now, paths.tilde(listed_in))))
    # Every Claude Code profile boost links into is asked; claude-code's
    # costs come from the read just made.
    unused = doctor_note(skills, profiles(), costs, now_ms())
    if unused:
        notes.append(("unused-skills", unused))
    return notes


def _iso(ms: int) -> str:
    """``ms`` in :func:`util.now_iso`'s format, by arithmetic rather than
    the platform clock: Windows' ``fromtimestamp`` raises past year 3000,
    and :data:`MAX_MS` admits year 9999."""
    return (_EPOCH + timedelta(milliseconds=ms)).strftime("%Y-%m-%dT%H:%M:%SZ")


def age_cell(since: int | None, now: int) -> str:
    """The table's INSTALLED cell: whole days in the listing, or ``?``."""
    age = age_days(since, now)
    return "?" if age is None else "%dd ago" % age


def last_cell(last: int | None, now: int | None = None) -> str:
    """The table's LAST USED cell: how long ago, or ``none recorded`` — the
    record may simply not reach back to a use. ``now`` (epoch ms) is the
    clock the AGE cell beside it reads, so the two cells count from one
    instant; without it, the current time."""
    if last is None:
        return "none recorded"
    if now is None:
        return util.rel_time(_iso(last))
    return util.rel_time(_iso(last), _EPOCH + timedelta(milliseconds=now))


def _skills(n: int) -> str:
    return "%s skill%s" % (format(n, ","), "" if n == 1 else "s")


def _days(n: int) -> str:
    return "%d day%s" % (n, "" if n == 1 else "s")


def _linked_into(n: int) -> str:
    return "%s linked into Claude Code %s" % (_skills(n),
                                              "has" if n == 1 else "have")


def summary_line(rep: Report, days: int) -> str:
    """``boost decay --unused``'s closing line: how many, the source, and the
    total."""
    return ("%s no use in %s in %s: %s chars of its always-loaded skill "
            "listing" % (_linked_into(len(rep.rows)), _days(days), SOURCE,
                         format(rep.chars, ",")))


def too_new_line(n: int, days: int) -> str:
    """The line saying how many skills were too new to judge."""
    return ("%s installed or relinked in the last %s left out: too new to "
            "judge" % (_skills(n), _days(days)))


def unknown_line(n: int) -> str:
    """The line saying how many skills a profile without data left out."""
    return ("%s left out: linked into a Claude Code profile with no readable "
            "`skillUsage`" % _skills(n))


def doctor_line(rep: Report, days: int) -> str:
    """``boost doctor``'s note, naming the command that lists them."""
    return ("%s no recorded use in %s (%s chars of listing) · `boost decay "
            "--unused`" % (_linked_into(len(rep.rows)), _days(days),
                           format(rep.chars, ",")))


def no_data_line(sources: Sequence[str]) -> str:
    """The one line for profiles with no usable ``skillUsage``."""
    return ("no skill usage data: no readable `skillUsage` in %s, so no "
            "skill can be called unused" % ", ".join(sources))


def none_line(days: int) -> str:
    """The line for usage data that shows every judged skill in use."""
    return "no boost skill linked into Claude Code has gone %s unused" % (
        _days(days))


def as_json(has_data: bool, sources: Sequence[str], days: int,
            rep: Report) -> dict:
    """``boost decay --unused --json``: one shape, with or without data."""
    return {
        "usage_data": has_data, "sources": list(sources), "days": days,
        "skills": [{"name": r.name, "installed_at": r.installed_at,
                    "since": None if r.since is None else _iso(r.since),
                    "last_used": (None if r.last_used is None
                                  else _iso(r.last_used)),
                    "uses": r.uses, "chars": r.chars} for r in rep.rows],
        "total_chars": rep.chars, "too_new": rep.too_new,
        "no_usage_data": rep.unknown}
