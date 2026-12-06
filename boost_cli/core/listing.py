# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""What installed skills add to Claude Code's always-loaded skill listing.

Claude Code puts a listing of every skill's name and description into context
in every session, whether or not a skill is ever used. What one skill costs
there, per code.claude.com/docs/en/skills (read 2026-12-06):

* its name: the frontmatter ``name``, else the directory name;
* its ``description``, with ``when_to_use`` appended, "truncated at 1,536
  characters in the skill listing" — the cap is on the joined text, so
  ``when_to_use`` counts toward it. A missing description is "the first
  non-empty line of the markdown content";
* nothing more for ``disable-model-invocation: true``: "Description not in
  context".

The listing as a whole has a budget of 1% of the model's context window, and
past it Claude Code drops descriptions, least-invoked skills first, keeping
every name. boost reports the sum and never a verdict against that budget:
the budget moves with the model and two settings
(``skillListingBudgetFraction``, ``SLASH_COMMAND_TOOL_CHAR_BUDGET``), and
published figures for it disagree. Per-skill cap overrides
(``skillListingMaxDescChars``, ``skillOverrides``) are not read either, so
the figure is the default-settings one.

Only the user-scope dir Claude Code reads (``~/.claude/skills``, from the
agent table) is measured, and every skill directly in it counts — boost's
links and anyone else's directories alike — because all of them load. Plugin
and project skills load too and are not in this figure, and neither are the
account skills Claude Code downloads into ``~/.claude/skills/synced/``: that
dir has no ``SKILL.md`` of its own, and this does not descend into it.

A skills dir can hold thousands of entries, so each ``SKILL.md`` is read
once, through a stat that skips anything but a regular file (a FIFO would
block the open for good) and a read of its first :data:`HEAD` bytes.
"""
from __future__ import annotations

import errno
import os
import stat
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from pathlib import Path

from ..errors import BoostError
from . import agents, frontmatter

#: Claude Code cuts each skill's joined description and ``when_to_use`` here.
CAP = 1536
#: The agent whose listing this measures.
CLAUDE = "claude-code"
#: The most of a SKILL.md that is read. Its frontmatter and first body line
#: are all a listing takes, and they sit far inside this; a fence still open
#: here counts as never closed.
HEAD = 64 * 1024
#: A stat errno that means "no file at the end of this path", not "a file
#: that will not open": missing, a non-directory on the way, a symlink cycle.
_ABSENT = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ELOOP})


@dataclass(frozen=True)
class Listing:
    """How many skills a listing holds and the characters they put in it."""
    count: int
    chars: int


def _text(value) -> str:
    """A frontmatter value as listing text; anything but a string is absent."""
    return value.strip() if isinstance(value, str) else ""


def _first_line(body: str) -> str:
    """The first non-empty line of ``body``: Claude Code's stand-in description."""
    return next((s for s in map(str.strip, body.splitlines()) if s), "")


def cost(meta: dict, body: str, dirname: str) -> int:
    """Characters one skill puts in the listing, from its parsed SKILL.md.

    Only a real YAML ``true`` turns the description off: a quoted ``"true"``
    is a string, and boost will not guess how Claude Code reads one.
    """
    name = _text(meta.get("name")) or dirname
    if meta.get("disable-model-invocation") is True:
        return len(name)
    desc = _text(meta.get("description")) or _first_line(body)
    joined = " ".join(p for p in (desc, _text(meta.get("when_to_use"))) if p)
    return len(name) + min(len(joined), CAP)


def text_cost(text: str, dirname: str) -> int:
    """:func:`cost` of a SKILL.md's text. A fence that never closes is a
    broken skill, and counts its directory name only — an assumption: the
    docs say malformed frontmatter loads "with empty metadata", not what
    the listing then shows."""
    if frontmatter.unclosed(text):
        return len(dirname)
    meta, body = frontmatter.parse(text)
    return cost(meta, body, dirname)


def _nonblocking(path: str, flags: int) -> int:
    """``open``'s opener with ``O_NONBLOCK`` added where the OS has one."""
    return os.open(path, flags | getattr(os, "O_NONBLOCK", 0))


def read_head(path: Path) -> str:
    """The first :data:`HEAD` bytes of ``path``, decoded; raises ``OSError``.

    One bounded read, so a huge file, or a link to ``/dev/zero``, costs what
    a small one does. Opened non-blocking: a FIFO swapped in after the
    caller's stat reads as empty rather than waiting for a writer.
    """
    # Not `path.open`: it takes no `opener`.
    with open(path, "rb", opener=_nonblocking) as f:  # noqa: FURB117
        # None, not b"": a non-blocking pipe whose writer sent nothing.
        head = f.read(HEAD) or b""  # noqa: FURB143
    return head.decode("utf-8", errors="replace")


def file_cost(skill_md: Path, dirname: str) -> int | None:
    """:func:`text_cost` of the file ``skill_md``; ``None`` when there is none.

    Never raises or blocks. Only a regular file is a skill: a directory, a
    FIFO or a device named SKILL.md is not opened at all, and neither is the
    end of a symlink cycle. A file that is there but cannot be read counts
    ``dirname`` alone, assuming Claude Code still lists the directory.
    """
    try:
        mode = skill_md.stat().st_mode
    except OSError as err:
        # EACCES on a dir with no search bit: something is there.
        return None if err.errno in _ABSENT else len(dirname)
    if not stat.S_ISREG(mode):
        return None
    try:
        text = read_head(skill_md)
    except OSError:
        return len(dirname)
    return text_cost(text, dirname)


def skill_cost(skill_dir: Path) -> int | None:
    """:func:`file_cost` of ``skill_dir/SKILL.md``, named for the directory."""
    return file_cost(skill_dir / "SKILL.md", skill_dir.name)


def _listed(skills_dir: Path, name: str) -> int | None:
    """:func:`skill_cost` of entry ``name``; ``None`` for a dot entry
    (``.trash``), which Claude Code skips."""
    return None if name.startswith(".") else skill_cost(skills_dir / name)


def entry_cost(entry: dict, skill_md: Path | None) -> int:
    """What a catalog ``entry`` would cost once linked, before it is installed.

    ``skill_md`` is its defining file in the tap's clone; the link takes the
    entry's name, so that is the fallback name. With no readable file, the
    catalog row's own name and description stand in.
    """
    name = str(entry.get("name", ""))
    found = None if skill_md is None else file_cost(skill_md, name)
    if found is not None:
        return found
    return cost({"description": entry.get("description")}, "", name)


def measure(skills_dir: Path) -> dict[str, int]:
    """``{entry name: cost}`` for each skill directly inside ``skills_dir``.

    Dot entries (``.trash``) are skipped, as Claude Code skips them; a
    dangling link has no SKILL.md and is not a skill. A missing or
    unreadable dir holds nothing.
    """
    try:
        names = sorted(os.listdir(skills_dir))
    except OSError:
        return {}
    found = {}
    for name in names:
        c = _listed(skills_dir, name)
        if c is not None:
            found[name] = c
    return found


def total(costs: dict[str, int]) -> Listing:
    """The :class:`Listing` a :func:`measure` result adds up to."""
    return Listing(len(costs), sum(costs.values()))


def projected(current: dict[str, int], incoming: dict[str, int]
              ) -> tuple[int, Listing]:
    """``(change in chars, listing after)`` once ``incoming`` is linked in.

    A name already listed is replaced rather than added: the link takes the
    entry's name, so a reinstall changes the figure by the difference.
    """
    after = total(current | incoming)
    return after.chars - total(current).chars, after


def _skills(n: int) -> str:
    return "%s skill%s" % (format(n, ","), "" if n == 1 else "s")


def install_line(delta: int, now: Listing) -> str:
    """The install summary's one line about the listing."""
    return ("%s chars to Claude Code's always-loaded skill listing "
            "(now %s across %s)" % (format(delta, "+,"), format(now.chars, ","),
                                    _skills(now.count)))


def prompt_line(delta: int, after: Listing) -> str:
    """:func:`install_line` as a projection, for a question not yet answered."""
    return ("%s chars to Claude Code's always-loaded skill listing if "
            "installed (then %s across %s)"
            % (format(delta, "+,"), format(after.chars, ","),
               _skills(after.count)))


def install_report(before: dict[str, int] | None, after: dict[str, int] | None,
                   reached: bool) -> str | None:
    """:func:`install_line` for an install, or ``None`` when it has nothing to say.

    ``before`` and ``after`` are :func:`current` either side of the install,
    so the change is what Claude Code will actually read, whatever the
    install linked or was refused. ``reached`` says a link went into Claude
    Code's dir: an unchanged figure is still worth a line then (a reinstall),
    and is noise when the install never touched it (``--agent cursor``).
    """
    if before is None or after is None:
        return None
    delta, now = total(after).chars - total(before).chars, total(after)
    if not delta and not reached:
        return None
    return install_line(delta, now)


def report_after(before: dict[str, int] | None, names: Iterable[str],
                 reached: bool) -> str | None:
    """:func:`install_report` for an install that linked ``names``: the
    listing ``before`` it, re-read for those names alone (:func:`remeasure`).

    The one sequence CLI ``boost install`` and MCP ``boost_install`` share.
    """
    if before is None:
        return None
    return install_report(before, remeasure(before, names), reached)


def doctor_line(now: Listing, where: str) -> str:
    """``boost doctor``'s note: the figure, and what Claude Code does past it."""
    return ("Claude Code's always-loaded skill listing: %s chars across %s in "
            "%s. Claude Code keeps the listing within 1%% of the model's "
            "context window and drops the least-used skills' descriptions "
            "past it" % (format(now.chars, ","), _skills(now.count), where))


def claude_skills_dir() -> Path | None:
    """The skills dir Claude Code reads, when it is an enabled linking agent.

    ``None`` otherwise — disabled, absent from the table, or a table that
    cannot be read — since boost writes nothing there that it could measure.
    """
    try:
        found = agents.linking_agents().get(CLAUDE)
    except BoostError:
        return None
    return Path(found) if found else None


def current() -> dict[str, int] | None:
    """:func:`measure` of :func:`claude_skills_dir`, or ``None`` without one."""
    where = claude_skills_dir()
    return None if where is None else measure(where)


def snapshot(only: Collection[str] | None,
             kinds: Collection[str]) -> dict[str, int] | None:
    """:func:`current` before an install that can change it, else ``None``.

    ``only`` is the install's ``--agent`` list and ``kinds`` the item kinds
    it holds. Only a skill's link lands in Claude Code's dir — a rule or a
    workflow, even one written for claude-code, never does — so an install
    with no skill, or with an agent list that leaves claude-code out, does
    not read the dir at all.
    """
    if (only and CLAUDE not in only) or "skill" not in kinds:
        return None
    return current()


def remeasure(before: dict[str, int],
              names: Iterable[str]) -> dict[str, int] | None:
    """``before`` with each of ``names`` read again: the listing after an
    install that linked only those, or ``None`` without Claude Code's dir.

    Reads the real entry rather than assuming the link, so one that was
    refused adds nothing and one now gone drops out, while every entry the
    install did not touch keeps its figure unread: one read per name, not
    one per skill in the dir.
    """
    where = claude_skills_dir()
    if where is None:
        return None
    touched = set(names)
    after = {n: c for n, c in before.items() if n not in touched}
    for name in touched:
        c = _listed(where, name)
        if c is not None:
            after[name] = c
    return after
