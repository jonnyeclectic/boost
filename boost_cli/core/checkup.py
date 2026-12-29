# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""The doctor checks `boost doctor` and the MCP `boost_doctor` share.

Each was written for the CLI doctor and lived in ``commands/quality.py``, so
the MCP tool — the one doctor an agent reads — never ran them, and answered
"healthy — no issues found" over a quarantined skill Gemini CLI still loads, a
policy.json that refuses every install, a project skill whose files are gone,
a tap whose clone lost its ``.git``, and a skill Gemini discovers twice, while
``boost doctor`` exited 1 naming each one. Five patches into the MCP handler
would have been five more copies of the CLI's sentences to drift apart, so the
checks live here once and both doctors call :func:`issues`, and
:func:`notes` and :func:`agent_notes` for the lines neither counts.

The CLI calls it a section at a time, at the position each check always held:
its prose prints as the checks run, and a check run early would move every
line a check prints on the way (a lock or a config warning) along with it.
The MCP tool asks for every section at once. A row carries the CLI's ``check``
name and ``wrap`` flag, so the CLI's report — prose and ``--json`` — is what
it was before, and ``subject`` names the tap or skill a row is about (or
the file in an agent dir's way).

Everything here reads; nothing writes. :func:`issues` is safe to call from a
read-only tool, provided the caller holds :func:`catalog.no_rescan` — the one
read below that can reach a tap catalog (a project skill's source, through
:func:`store.project_source_moved`) otherwise rebuilds a missing one.
"""
from __future__ import annotations

import json
import os
from collections.abc import Collection
from pathlib import Path
from typing import NamedTuple

from . import (
    agents,
    catalog,
    gitutil,
    integrity,
    lockfile,
    paths,
    policy,
    projectlock,
    registry,
    scopes,
    store,
    util,
)


class Issue(NamedTuple):
    """One counted doctor line, as the CLI reports it."""
    check: str          # the CLI's check name, the `--json` row's "name"
    line: str           # the sentence, its remedy included
    wrap: bool = True   # whether the CLI folds it to the pane
    # The tap or skill the line is about, or for an agent dir something is
    # in the way of, the path in the way.
    subject: str = ""


#: The sections, in the order `boost doctor` reports them.
SECTIONS = ("policy", "taps", "store", "skills", "project", "agents")


def issues(*sections: str, agents_ok: bool = True,
           refused: Collection[Path] = (), skills: dict | None = None,
           project: tuple[Path | None, dict] | None = None,
           dups: list[store.ProjectDuplicate] | None = None) -> list[Issue]:
    """The counted lines of ``sections``, or of every one when none is named.

    ``agents_ok`` is False when an agent's ``dir`` cannot resolve
    (:func:`agents.check`): the checks that resolve the agents — links, agent
    dirs, the agents a project skill was never written for — are skipped
    rather than raise. Its default is the CLI doctor's project section's,
    which has always asked that last one regardless. ``refused`` holds the dirs the
    caller's own mkdir was refused, which it names itself. ``skills`` is the
    user lock's skills and ``project`` the ``(base, skills)`` pair
    :func:`integrity.project_skills` answers; a caller that has read either
    passes it, so neither file is read — or warned about — twice. ``dups``
    is :func:`project_duplicates` of that project, which a caller that also
    asks :func:`notes` passes to both, so the check runs once.
    """
    unknown = [s for s in sections if s not in SECTIONS]
    if unknown:
        raise ValueError("no doctor section %r (one of %s)"
                         % (unknown[0], ", ".join(SECTIONS)))
    rows: list[Issue] = []
    for section in sections or SECTIONS:
        if section == "policy":
            rows.extend(_policy())
        elif section == "taps":
            rows.extend(_taps())
        elif section == "store":
            rows.extend(_store(refused))
        elif section == "skills":
            rows.extend(_skills(lockfile.installed() if skills is None
                                else skills, agents_ok))
        elif section == "project":
            base, found = (integrity.project_skills() if project is None
                           else project)
            rows.extend(_project(base, found, agents_ok,
                                 project_duplicates((base, found))
                                 if dups is None else dups))
        else:
            rows.extend(_agent_dirs(agents_ok))
    return rows


def _policy() -> list[Issue]:
    """policy.json that does not parse, or holds a value it cannot read.

    Unreadable, it reads as defaults, and every rule in it went unenforced
    while doctor said healthy; enforcement now fails closed, so each is a
    refusal of every install until it is fixed.
    """
    err = policy.check()
    if err:
        return [Issue("policy", "%s — every install is refused until it is "
                      "repaired; the next `boost policy set` moves it aside to "
                      "policy.json.corrupt" % err)]
    # Parsed, but a value unreadable at its type reads as its (permissive)
    # default for display while every install is refused.
    return [Issue("policy", "policy.json holds %s = %s, which expects %s — "
                  "every install is refused until it is fixed with `boost "
                  "policy set %s <%s>`" % (key, json.dumps(value), expected,
                                           key, policy.spec_for(key)))
            for key, value, expected in policy.invalid_values()]


def _taps() -> list[Issue]:
    """One line per tap whose clone or catalog cannot answer as it should.

    A tap with no line is synced: the CLI counts it toward "N taps cloned &
    cached", and the MCP census toward "N of M synced".
    """
    # A cache dir boost cannot write leaves every command rescanning; the
    # missing-cache line says what to fix first.
    cache_block = paths.refuses_writes(paths.cache_dir())
    # A file or dangling link at the cache path is moved, not chmodded.
    cache_moved = cache_block is not None and paths.in_the_way(cache_block)
    rows = []
    for tap in registry.list_taps():
        line = _tap_line(tap, cache_block, cache_moved)
        if line is not None:
            rows.append(Issue("tap", *line, subject=tap.name))
    return rows


def _tap_line(tap: registry.Tap, cache_block: Path | None,
              cache_moved: bool) -> tuple[str, bool] | None:
    """``(line, wrap)`` for what is wrong with ``tap``, or None when synced."""
    # A pinned clone's HEAD is read once, for both the off-pin and the
    # stale-catalog check below. Each read it for itself: 755 reads over 471
    # taps, 284 of them a pinned tap's second. `None` (unpinned) leaves
    # stale_commit to read it only when its cache records a commit.
    head = (gitutil.head_commit(tap.path) if tap.pin and tap.is_cloned
            and not tap.is_broken_clone else None)
    name = util.shell_arg(tap.name)
    if not tap.is_cloned and tap.pin:
        # Doctor reads no network, so it cannot know the pin is gone
        # upstream -- but `boost update` alone failed forever when it was.
        return ("tap %s not cloned — run `boost update %s` to clone it at its "
                "pin %s; if that commit is gone upstream, %s"
                % (tap.name, name, tap.pin[:7],
                   registry.pin_missing_remedy(tap.name)), True)
    if not tap.is_cloned:
        return "tap %s not cloned — run `boost update`" % tap.name, False
    if tap.is_broken_clone:
        return registry.broken_clone_line(tap.name), True
    moved_to = registry.off_pin(tap, head=head)
    if moved_to is not None:
        # Before the stale-catalog check: its remedy, `heal`, rescans the
        # cache to match the off-pin tree and turns that line green with the
        # clone still on the wrong commit.
        return ("tap %s is pinned at %s but its clone is at %s — run `boost "
                "update %s` to return it, or `boost update --force %s` to "
                "follow its default branch"
                % (tap.name, tap.pin[:7], moved_to[:7], name, name), True)
    locks = gitutil.stale_locks(tap.path)
    if locks:
        # A killed git's lock fails every update and install in this clone.
        return ("tap %s has %s in its clone — %s"
                % (tap.name, "git lock files" if len(locks) > 1
                   else "a git lock file",
                   gitutil.lock_hint(", ".join(paths.tilde(p) for p in locks),
                                     gitutil.TAP_CLONE)), True)
    if not tap.cache_file.exists():
        return ("tap %s has no catalog cache — run `boost update %s`%s"
                % (tap.name, name, " once %s is %s"
                   % (paths.tilde(cache_block), "moved aside" if cache_moved
                      else "writable") if cache_block else ""), True)
    moved = catalog.stale_commit(tap, head=head)
    if moved is not None:
        # load_tap serves a cache from another commit as-is, so every lookup
        # answers from the old tree until something rescans it.
        return ("tap %s catalog is stale (scanned at %s, clone at %s) — run "
                "`boost heal`" % (tap.name, moved[0][:7], moved[1][:7]), True)
    return None


def _store(refused: Collection[Path]) -> list[Issue]:
    """A canonical store that exists and refuses writes.

    Its mkdir succeeds, so the caller's ``refused`` never holds it, and
    doctor said healthy while every install exited 1 naming it
    (`store._require_writable`). One ``refused`` does hold is named there.
    """
    store_dir = paths.store_dir()
    block = paths.refuses_writes(store_dir)
    if block is None or store_dir in refused:
        return []
    return [Issue("store", "%s — every install is refused until it is fixed; "
                  "%s" % (paths.not_writable(store_dir, block),
                          paths.write_remedy(block)))]


def _skills(skills: dict, agents_ok: bool) -> list[Issue]:
    """Withheld skills an agent may still load, in name order.

    Two ways. A quarantine or sideline an older boost made left the copy in
    the store, which Gemini CLI and Codex read directly. And a quarantine that
    could not remove a link records the agent in ``refused_agents`` — a link
    still on disk is the same failure seen after a ``chmod``. The second is
    asked only of a skill whose copy is there, as the CLI's loop asks it: a
    gone copy is that loop's own line.
    """
    # Over a lock `check` cannot vouch for, the CLI never asked; the read it
    # would take is the one that warns about it.
    unheld = set(store.unheld_withheld()) if lockfile.check().ok else set()
    enabled = agents.linking_agents() if agents_ok else {}
    rows = []
    for name, entry in sorted(skills.items()):
        if name in unheld:
            rows.append(Issue(
                "skill-held", "%s skill %s is still in %s, where Gemini CLI "
                "and Codex load it — run `boost heal`"
                % ("quarantined" if entry.get("quarantined") else "sidelined",
                   name, paths.tilde(paths.store_dir())), subject=name))
        # A name that is no path component is the CLI loop's to refuse.
        if (not entry.get("quarantined") or not util.is_safe_component(name)
                or not store.copy_dir(name, entry).is_dir()):
            continue
        unsure = entry.get("refused_agents") or []
        still = [*unsure, *(a for a, d in enabled.items()
                            if a not in unsure and os.path.islink(d / name))]
        if still:
            rows.append(Issue(
                "skill-quarantine", "quarantined skill %s may still be linked "
                "for %s — run `boost quarantine %s` again"
                % (name, ", ".join(still), name), wrap=False, subject=name))
    return rows


def _moved_line(name: str, gone: list[str], base, edited: bool = False) -> str:
    """Doctor's line for a missing project skill whose tap has moved.

    ``edited`` says another copy holds a local edit, which the reinstall it
    names would discard.
    """
    tracked = bool(gone) and all(gitutil.tracks(Path(base), g) for g in gone)
    restore = ("`git -C %s checkout -- %s` restores the committed cop%s, or "
               % (util.shell_arg(str(base)),
                  " ".join(util.shell_arg(g) for g in gone),
                  "y" if len(gone) == 1 else "ies")) if tracked else ""
    return ("project skill %s is missing %s, and its tap has moved since the "
            "project lock was written, so `boost heal` restores it only if "
            "this skill's files did not change — `boost heal --dry-run` says "
            "which; otherwise %s`boost install --local %s --force` moves every "
            "copy and the lock to the tap's new version%s"
            % (name, ", ".join(gone), restore, name,
               " and discards the local edit" if edited else ""))


def _moved_past(name: str, entry: dict, base) -> bool:
    """Whether heal may decline to restore ``name``: no intact copy to
    restore from, and a tap that has left the locked commit."""
    return (store.project_intact_copy(entry, base) is None
            and store.project_source_moved(name, entry))


#: What each host does with one project skill in two of the dirs it reads,
#: as measured for :func:`store.project_duplicates`.
HOST_DOES = {
    "gemini": 'loads the .agents copy and warns "Skill conflict detected" '
              "each session",
    "codex": "lists both copies to the model",
}


def _layout_only(dup: store.ProjectDuplicate) -> bool:
    """Whether both of ``dup``'s copies are boost's, for two agents.

    Then the repo's layout is the cause (``.agents/skills`` linked to
    ``../.claude/skills``, or an agent whose ``project_dir`` is ``.agents``)
    and nothing boost runs clears it: a copy deleted by hand comes back with
    `boost heal` or `boost sync`, which an issue sent the user round. So it
    is a note (:func:`notes`), never a counted line.
    """
    return dup.other_agent not in (None, dup.agent)


def _duplicate_line(dup: store.ProjectDuplicate) -> str:
    """Doctor's line for a project skill a host reads from two dirs, when
    one of them is not boost's copy for another agent (:func:`_layout_only`
    takes those).

    No command removes one agent's copy, so the line names none: it says
    which copy to keep, and why. `boost uninstall` takes no ``--agent``, and
    uninstalling then reinstalling narrowed deletes every copy first. On a
    clone whose HOME has no tap that left the repo with no copy at all, the
    install having nothing to read. ``boost config set
    agents.<a>.project_scope false`` changes no file in the repo, and a copy
    deleted by hand comes back: `boost heal` and `boost sync` both write it
    again, and doctor reports it as missing until one does. Another
    installer's copy is that installer's to remove, never boost's. When a
    link makes the ``.agents`` path boost's copy for the host itself,
    nothing is spare and the link is the fault.
    """
    host = agents.display_name(dup.agent)
    head = ("project skill %s is in two dirs %s reads, boost's %s and %s — "
            "%s %s; " % (dup.name, host, dup.path, dup.other, host,
                         HOST_DOES[dup.agent]))
    if dup.other_agent is None:
        return head + ("no boost command removes only its %s copy, so keep "
                       "boost's and remove %s with the installer that wrote "
                       "it: that copy is the installer's, not boost's"
                       % (host, dup.other))
    return head + ("both paths are one dir through a symlink, boost's %s "
                   "copy, so neither is spare and no boost command removes "
                   "one: %s reads it twice until that symlink goes, and "
                   "deleting either path through it deletes boost's copy"
                   % (host, host))


def _layout_line(dup: store.ProjectDuplicate) -> str:
    """The note for a :func:`_layout_only` duplicate: the cause, what the
    host does, and that it is harmless to leave. Both copies are boost's
    copies of one skill, so the host reads the same skill twice; nothing
    is spare, and the line names no command."""
    host = agents.display_name(dup.agent)
    via = ("" if dup.other_row == dup.other else
           " %s, through a symlink" % dup.other_row)
    return ("project skill %s: the repo's layout makes %s read it from two "
            "dirs boost writes, %s and %s (boost's %s copy%s), so %s %s; "
            "both are boost's copies of the same skill, so it is harmless "
            "to leave" % (dup.name, host, dup.path, dup.other,
                          dup.other_agent, via, host, HOST_DOES[dup.agent]))


def project_duplicates(project: tuple[Path | None, dict] | None = None
                       ) -> list[store.ProjectDuplicate]:
    """:func:`store.project_duplicates` of ``project``, the ``(base,
    skills)`` pair :func:`issues` takes (read here when None); none
    outside a repo. A doctor asks it once and hands the answer to both
    :func:`issues` and :func:`notes`.
    """
    base, found = integrity.project_skills() if project is None else project
    return store.project_duplicates(base, found) if base is not None else []


def notes(dups: list[store.ProjectDuplicate] | None = None
          ) -> list[tuple[str, str]]:
    """``(check, message)`` for each line both doctors say and never count.

    The project section's: a project skill the repo's layout makes Gemini
    CLI or Codex read from two of boost's copies (:func:`_layout_only`). The
    agents section's are :func:`agent_notes`, which read the agent table.
    The CLI prints each as a note and the MCP tool as a ``note:`` line, as
    both print the ones :func:`usage.listing_notes` answers. ``dups`` is the
    :func:`project_duplicates` answer the caller handed :func:`issues`,
    asked here when None.
    """
    return [("project-duplicate", _layout_line(dup))
            for dup in (project_duplicates() if dups is None else dups)
            if _layout_only(dup)]


def short_copy_notes(skills: dict) -> list[tuple[str, str]]:
    """``(check, message)`` naming the skills of the user lock's ``skills``
    that an older boost copied without every file (:func:`store.is_short_copy`).

    One line, whose command names them all, so it can be run as printed.
    `boost sync` leaves such a copy as it is, and `boost update` completes it
    only once its tap moves. An edited one is left out: a reinstall would
    discard the edit, and doctor already names it.
    """
    short = [name for name, entry in sorted(skills.items())
             if store.is_short_copy(name, entry)
             and not integrity.skill_modified(name, entry)]
    if not short:
        return []
    one = len(short) == 1
    return [("short-copy", (
        "%s installed without some of %s files, because an older boost did "
        "not follow a link that leads to another link — `boost reinstall %s` "
        "adds them" % ("1 skill was" if one else "%d skills were" % len(short),
                       "its" if one else "their",
                       " ".join(util.shell_arg(n) for n in short))))]


#: How many skill names :func:`agent_notes` shows before "and N more": an
#: upgrade leaves one link per installed skill, and the note is one line.
_NOTE_NAMES = 4


def agent_notes(agents_ok: bool = True) -> list[tuple[str, str]]:
    """``(check, message)`` for the agents section's lines both doctors say
    and never count: one per agent whose skills dir holds links into the
    store it already reads, when its host settles the pair by precedence and
    warns about neither (``warns`` False, :data:`agents.PRECEDENCE_ONLY`).

    Antigravity CLI is the case. Boost linked every skill into
    ``~/.gemini/antigravity-cli/skills`` until agy began reading the store
    itself, so an upgrade leaves one such link per installed skill. They are
    harmless, both entries lead to the same copy, so counting them would
    turn every agy user's doctor to exit 1 over nothing; the note says so
    once and names the one command that removes them. Nothing is asked
    without the agents (``agents_ok`` False), whose dirs are what it reads.
    """
    if not agents_ok:
        return []
    quiet: dict[str, list[store.DuplicateDiscovery]] = {}
    for dup in store.duplicate_discovery():
        if not dup.warns:
            quiet.setdefault(dup.agent, []).append(dup)
    rows = []
    for agent, dups in quiet.items():
        host = agents.display_name(agent)
        names = [d.name for d in dups[:_NOTE_NAMES]]
        if len(dups) > _NOTE_NAMES:
            names[-1] += " and %d more" % (len(dups) - _NOTE_NAMES)
        one = len(dups) == 1
        # The counted issue's check name, as :func:`notes` shares
        # "project-duplicate" with its issue: `doctor --json` tells a note
        # from an issue by its status, not a second name.
        rows.append(("duplicate-discovery", (
            "%s reads %s directly, and %s holds %s into it (%s): %s loads one "
            "of each pair by precedence and warns about neither, and both "
            "lead to the same copy, so %s harmless — `boost heal "
            "--prune-duplicates` removes %s"
            % (host, paths.tilde(paths.store_dir()),
               paths.tilde(dups[0].path.parent),
               "1 link" if one else "%d links" % len(dups),
               ", ".join(names), host, "it is" if one else "they are",
               "it" if one else "them"))))
    return rows


def _project(base: Path | None, skills: dict, agents_ok: bool,
             dups: list[store.ProjectDuplicate]) -> list[Issue]:
    """Project-scoped skills committed into this repo, and its lock.

    They do not touch the user store, so nothing else here sees them; a
    vendored skill that drifted from its committed digest is exactly what a
    health check should surface. So is one Gemini CLI or Codex reads twice,
    because another copy sits in ``.agents/skills``: it follows the skill's
    other lines, and reads only the lock and the disk, so it is asked
    whatever ``agents_ok`` says. One whose two copies are both boost's is
    a note (:func:`notes`), not counted here. ``dups`` is
    :func:`project_duplicates` of ``base``.
    """
    rows = []
    counted: dict[str, list[store.ProjectDuplicate]] = {}
    for dup in dups:
        if not _layout_only(dup):
            counted.setdefault(dup.name, []).append(dup)
    err = projectlock.check(base) if base is not None else None
    if err:
        # It reads as no project skills, so the loop below finds nothing
        # wrong with copies nothing records any more.
        rows.append(Issue("project-lock", "%s — boost sees no project skills "
                          "here and refuses to install or uninstall any until "
                          "it is repaired; %s"
                          % (err, projectlock.remedy(base, err))))
    for name, entry in sorted(skills.items()):
        rows.extend(Issue("project-skill", line, wrap, name)
                    for line, wrap in _project_lines(name, entry, base,
                                                     agents_ok))
        rows.extend(Issue("project-duplicate", _duplicate_line(dup),
                          subject=name)
                    for dup in counted.get(name, ()))
    return rows


def _project_lines(name: str, entry: dict, base,
                   agents_ok: bool) -> list[tuple[str, bool]]:
    """``(line, wrap)`` for each fault of project skill ``name``."""
    lines: list[tuple[str, bool]] = []
    st = integrity.project_status(entry, base)
    if st == integrity.STATUS_MISSING:
        gone = integrity.project_missing_rows(entry, base)
        if _moved_past(name, entry, base):
            # heal/sync restore from an intact copy, or from a tap still at
            # the locked content; past a moved tap they may decline, and
            # naming them sent the user round doctor -> heal -> doctor.
            lines.append((_moved_line(name, gone, base), True))
        elif integrity.project_skill_dirs(entry, base):
            # Some copies stand: name the agents' copies that do not.
            lines.append(("project skill %s is missing %s — run `boost heal`"
                          % (name, ", ".join(gone)), True))
        else:
            lines.append(("project skill %s is in .boost but its files are "
                          "gone — run `boost sync`" % name, False))
    elif st == integrity.STATUS_MODIFIED:
        lines.append(("project skill %s modified since install — run `%s` %s"
                      % (name, *integrity.modified_remedy(
                          name, scope=scopes.SCOPE_PROJECT)), True))
        # An edit outranks a missing copy in `project_status`, so a deleted
        # sibling never reached the branch above. Named apart, because its
        # remedy is not the one that discards the edit.
        gone = integrity.project_missing_rows(entry, base)
        if gone and _moved_past(name, entry, base):
            lines.append((_moved_line(name, gone, base, edited=True), True))
        elif gone:
            lines.append(("project skill %s is missing %s — run `boost heal`"
                          % (name, ", ".join(gone)), True))
    # An agent enabled after the install has no row, so the status above
    # cannot see it; `boost sync` copies into it, as it does for a rule.
    # Asking which agents are enabled resolves every agent's dir.
    if agents_ok:
        lines.extend(("project skill %s was never written for %s — run "
                      "`boost sync`" % (name, agent), False)
                     for agent in store.unmaterialized_project_agents(
                         base, name, entry))
    # A redirected row reads intact, because the hash follows the symlink,
    # and is still one uninstall will leave on disk.
    lines.extend(("project skill %s: %s is reached through a symlink inside "
                  "the repo, so `boost uninstall --local` will not remove that "
                  "copy — it names the row and prints the `rm -rf` that does"
                  % (name, row), True)
                 for row in integrity.project_redirected(entry, base))
    return lines


def _agent_dirs(agents_ok: bool) -> list[Issue]:
    """Agent dirs that load a skill twice, or that boost cannot write into.

    Neither is asked without the agents: their dirs are what is measured.
    """
    if not agents_ok:
        return []
    # A native-store agent holding its own entry for a skill the store
    # already carries. Boost did not put it there, but the agent loads it
    # from two discovery tiers and says so on every session. One that says
    # nothing about the pair is :func:`agent_notes`'s, never counted.
    rows = [Issue("duplicate-discovery", "skill %s is discoverable twice by %s "
                  "— %s leads to %s, which it already reads natively; remove "
                  "the duplicate with `boost heal --prune-duplicates`"
                  % (dup.name, agents.display_name(dup.agent),
                     paths.tilde(dup.path), paths.tilde(dup.target)),
                  subject=dup.name)
            for dup in store.duplicate_discovery() if dup.warns]
    # Every dir boost writes into; not a native-store agent's skills dir,
    # which boost never writes and `boost sync` could not act on.
    skills_dirs = set(agents.linking_agents().values())
    rows.extend(Issue("agent-dir", "%s — %s, then `boost sync` %s what it "
                      "missed" % (paths.not_writable(adir, block),
                                  paths.write_remedy(block),
                                  "relinks" if adir in skills_dirs
                                  else "writes"), subject=str(block))
                for adir, block in store.blocked_agent_dirs())
    rows.extend(Issue("agent-dir", "agent dir %s — %s, then `boost sync` "
                      "writes what it missed"
                      % store.unwritable_refusal(str(adir)))
                for adir in store.unwritable_agent_dirs())
    return rows
