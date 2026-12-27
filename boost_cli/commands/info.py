# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Skill Information commands — list, info, cat, edit, preview, explain,
log, home, deps, tag.

Read-mostly views over the lock file, the canonical store, and tap catalogs.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import webbrowser
from pathlib import Path

from .. import cliparse
from ..core import (
    agents,
    ai,
    builtin,
    capabilities,
    catalog,
    config,
    deps,
    faithfulness,
    frontmatter,
    gitutil,
    imperative,
    installedview,
    installplan,
    integrity,
    journal,
    listflags,
    lockfile,
    logs,
    mcpdecl,
    paths,
    prereq,
    projectlock,
    registry,
    rules,
    scopes,
    staleness,
    store,
    util,
)
from ..core import output as out
from ..errors import BoostError

# ---------------------------------------------------------------- helpers

_tilde = paths.tilde


def _read(p: Path) -> str:
    try:
        return Path(p).read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        # strerror, not the exception: str(OSError) repeats the absolute path.
        raise BoostError("cannot read %s: %s" % (_tilde(p), e.strerror or e)) from e


# Moved to core so the MCP tools resolve a `tap:name` exactly as these do.
_for_tap = catalog.for_tap


def _this_copy(rec: dict | None, row: dict) -> dict | None:
    """``rec`` when it records installing the catalog ``row`` itself, else None.

    Same tap, then the recorded source by :func:`catalog.select_lock_source`'s
    pairing (``source_dir`` against ``rel_dir``, ``source_file`` against
    ``skill_md``). A record that predates the source field falls back to the
    tap alone, as boost_read's does. The caller has already matched the kind.
    """
    if not rec or rec.get("tap") != row.get("tap"):
        return None
    found, moved = catalog.select_lock_source([row], rec)
    return rec if found is not None and moved is None else None


def _is_installed_copy(name: str, row: dict) -> bool:
    """True when catalog ``row`` is the copy of ``name`` that is installed.

    The kind is matched here, so a skill and a workflow sharing a name in one
    tap never stand in for each other.
    """
    found = integrity.find_installed(name)
    return (found is not None and found[0] == (row.get("kind") or "skill")
            and _this_copy(found[1], row) is not None)


def _resolve_skill_md(name: str):
    """Locate a skill's SKILL.md — installed store first, then tap clones.

    ``name`` may be tap-qualified (``owner/repo:skill``). The catalog reads that
    form directly, but the lock file and the canonical store are keyed by the
    bare name — and ``skill_store_dir`` rejects the qualified string outright,
    since it is not a safe path component.

    Returns (path, lock_entry_or_None, catalog_entry_or_None).
    """
    # User scope first, then a `--local` install in the current project:
    # the copy `boost list` shows is the one served, edits included, and it
    # stays readable after its tap is gone.
    row = integrity.resolve_skill(name)
    lock = row.entry if row is not None else None
    if row is not None:
        # The single place skill content is served from — so it is the single
        # place to refuse serving a tree that has drifted from its locked digest
        # (a no-op unless enforcement is switched on).
        integrity.enforce_row(row)
        if row.dir is not None and (row.dir / "SKILL.md").exists():
            return row.dir / "SKILL.md", lock, None
    entry = catalog.resolve_one(name)
    # Through store, as install is: a missing clone is re-cloned, a sparse
    # dir widened, and a file linking out of the clone refused.
    return store.source_file_for(entry), lock, entry


def _materialized_text(name: str, kind: str, entry: dict):
    """The content an installed rule/workflow actually serves, or None.

    The honest source is the materialized artifact the lock records — that is
    what the agent loads — not the tap copy, which may have moved on since. A
    claude-mode materialization is a managed block inside a shared context
    file, so only the block counts, never the whole file. Mirrors
    ``integrity.enforce`` for the kinds it never covered: "modified" blocks
    only with enforcement switched on, UNLOCKED never blocks. Quarantine
    always errors — the artifacts were removed on purpose, and silently
    serving the tap copy would resurrect what the user suspended.
    """
    if entry.get("quarantined"):
        raise BoostError(
            "%s %s is quarantined — its materialized content was removed"
            % (kind, name),
            hint="release it with `boost quarantine --release %s`" % name)
    if integrity.enforcement_enabled():
        st = integrity.materialized_status(name, entry, kind)
        if st == integrity.STATUS_MODIFIED:
            raise BoostError(
                "%s %s has been modified since install — its materialized "
                "content no longer matches the lock file" % (kind, name),
                hint="inspect with `boost verify %s`, then `boost reinstall "
                     "%s` to restore the locked copy" % (name, name),
                wrap=True)
        if st == integrity.STATUS_STRANDED:
            # Not MISSING's `boost sync` / `reinstall`: both would recreate
            # the deleted repo. And not a silent fall-through to the tap
            # copy, which is what an unhandled status here amounted to.
            raise BoostError(
                "%s %s was installed --local into %s, which no longer exists"
                % (kind, name, paths.tilde(Path(entry["base"]))),
                hint="`boost uninstall %s` drops the record" % name,
                wrap=True)
        if st == integrity.STATUS_MISSING:
            raise BoostError(
                "%s %s is in the lock file but its materialized artifacts "
                "are gone" % (kind, name),
                hint="`boost sync` to restore them, or `boost reinstall %s`"
                     % name)
    for m in entry.get("materializations") or []:
        try:
            text = Path(m.get("path", "")).read_text(encoding="utf-8")
        except OSError:
            continue
        if m.get("mode") == rules.MODE_CLAUDE:
            block = rules.read_block(text, name)
            if block is not None:
                return block
            continue
        return text
    return None


def _resolve_text(name: str, path: str | None = None):
    """Content for a named item of any kind -> (text, kind, lock, cat).

    Skills keep :func:`_resolve_skill_md`'s contract (store copy,
    digest-enforced, tap fallback). A rule or workflow serves its
    materialized artifact, falling back to the tap source file when no
    materialization is readable.

    ``path`` (``--path``) names one tap copy of a name its tap ships more
    than once, and that copy is served — even when another copy is
    installed, or there is no way to read the one being weighed against it
    (boost_read's rule). It filters catalog rows by ``rel_dir``, exactly as
    `install --path` does (:func:`catalog.resolve_one`); it is never joined
    onto a disk path, so a ``../`` in it matches no row and reads nothing.
    When the copy named IS the installed one, the installed route answers, so
    quarantine and digest enforcement hold under ``--path`` exactly as they
    do without it — the search footer prints this form for an agent to run.
    """
    if path:
        cat = catalog.resolve_one(name, path=path)
        if _is_installed_copy(name, cat):
            return _resolve_text("%s:%s" % (cat["tap"], cat["name"]))
        return (_read(store.source_file_for(cat)), cat.get("kind") or "skill",
                None, cat)
    qualifier, bare = catalog.split_name(name)
    found = lockfile.find_any(bare)
    if found is None or found[0] == "skill":
        skill_md, lock, cat = _resolve_skill_md(name)
        # The lock file is the authority for an INSTALLED item, and for one
        # that is not installed it has no opinion at all — so a rule or
        # workflow that is only in a tap arrived here and was reported as a
        # skill, contradicting this function's own "any kind" contract. The
        # catalog entry knows, and `_resolve_skill_md` has already resolved it:
        # it returns a catalog entry on exactly the branch where `lock` is
        # None, so no second lookup is needed (and a fallback for `cat is None`
        # here would guard a state that function cannot produce).
        #
        # Every caller before `boost_read` discarded this value (`_kind`), so
        # the wrong answer was invisible: the resolution and the text were
        # always right, only the label was not.
        kind = ((cat.get("kind") or "skill")
                if lock is None and cat else "skill")
        return _read(skill_md), kind, lock, cat
    kind, entry = found
    lock = _for_tap(entry, qualifier)
    if lock is not None:
        text = _materialized_text(bare, kind, lock)
        if text is not None:
            return text, kind, lock, None
    cat = catalog.resolve_one(name)
    return _read(store.source_file_for(cat)), kind, lock, cat


def _add_path_flag(ap, verb: str) -> None:
    """`--path P`, worded as `install --path` is: the readers take it so a
    name one tap ships twice can be read before choosing which to install."""
    ap.add_argument("--path", type=util.nonempty_str, metavar="P", default=None,
                    help="pick which copy to %s when one registry ships the "
                         "name more than once (see the paths that error "
                         "lists); may be a trailing path segment" % verb)


def _as_list(v) -> list:
    """Normalize a frontmatter value to a list of non-empty strings."""
    if v in (None, "", False) or isinstance(v, dict):
        return []
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    return [s.strip() for s in str(v).split(",") if s.strip()]


def _skill_meta(name: str, project: dict | None = None, pbase=None,
                declaring_tap: str | None = None):
    """Frontmatter for a named skill — installed copy preferred, else tap.

    ``project``/``pbase`` are the current repo's lock and base: a project-only
    skill has no store dir, so its copy in the repo is the installed one.
    ``name`` may be a ``tap:name`` requirement as written: the store and the
    project lock are keyed by the bare name, and handing the qualified token
    to ``skill_store_dir`` raised "invalid skill name". ``declaring_tap``
    picks the catalog copy the same way the install resolver does (same tap
    first).
    """
    _qualifier, bare = catalog.split_name(name)
    try:
        p = store.skill_store_dir(bare) / "SKILL.md"
    except BoostError:
        return None
    if not p.exists() and project and bare in project:
        pdir = integrity.project_skill_dir(project[bare], pbase)
        if pdir is not None:
            p = pdir / "SKILL.md"
    if not p.exists():
        entry = (installplan.pick_dependency(name, declaring_tap)
                 or next(iter(catalog.find(name)), None))
        if entry is None:
            return None
        # boost's own items are described from the wheel until something is
        # installed from them, so their frontmatter is there too.
        wheel = builtin.wheel_source(entry["tap"], entry["skill_md"])
        if wheel is not None:
            return frontmatter.parse(_read(wheel))[0] if wheel.is_file() \
                else None
        try:
            root = registry.get(entry["tap"]).path
        except BoostError:
            return None
        p = root / entry["skill_md"]
        # Metadata only, so no clone is worth paying for — but a file that
        # links out of the clone is not this tap's to describe.
        if not p.exists() or catalog.escapes(root, p):
            return None
    return frontmatter.parse(_read(p))[0]


def _deps_walk(project: dict) -> dict[str, tuple[str, dict]]:
    """``{name: (kind, lock entry)}`` for every installed item `deps` checks.

    All three user-lock sections plus the current project's skills. A name in
    more than one section is walked once, as the kind `find_any` resolves it
    to (skill first), which is also the one `deps NAME` would read.
    """
    walk: dict[str, tuple[str, dict]] = {}
    for kind, section in lockfile.all_installed().items():
        for name, entry in section.items():
            walk.setdefault(name, (kind, entry if isinstance(entry, dict) else {}))
    for name, entry in project.items():
        walk.setdefault(name, ("skill", entry if isinstance(entry, dict) else {}))
    return walk


def _item_meta(name: str, kind: str, project: dict, pbase) -> dict:
    """Frontmatter for an installed item of any kind, ``{}`` when unreadable.

    A skill reads the way :func:`_skill_meta` does. A rule or workflow reads
    its materialized artifact through :func:`_resolve_text`, as `deps NAME`
    does. Unreadable is ``{}`` rather than an error: one item whose source is
    gone must not abort the whole-environment check.
    """
    if kind == "skill":
        return _skill_meta(name, project, pbase) or {}
    try:
        return frontmatter.parse(_resolve_text(name)[0])[0]
    except BoostError:
        return {}


def _install_hint(specs) -> str:
    """The warning line naming one command that meets every unmet requirement."""
    missing = sorted(set(specs))
    return ("`boost install %s` to satisfy %d unmet requirement%s"
            % (" ".join(missing), len(missing),
               "" if len(missing) == 1 else "s"))


def _mark(installed: bool) -> str:
    return (out.role("✓ installed", "success") if installed
            else out.role("✗ not installed", "danger"))


def _print_wrapped(text: str) -> None:
    """Wrap prose to the *real* pane via out.wrap(), not a hardcoded width —
    a fixed textwrap width=76 neither shrank for a narrow terminal nor grew
    for a wide one, and did not know a backtick span must stay whole.

    Every caller hands it tap text (a description, or a model's reply to
    one), so each paragraph goes through out.plain — after the paragraph
    split, since plain folds the newlines that split reads."""
    paras = [p for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    for i, para in enumerate(paras):
        for line in out.wrap(out.plain(" ".join(para.split())),
                             out.term_width() - 2):
            out.info(line)
        if i < len(paras) - 1:
            print()


# ---------------------------------------------------------------- commands

def _materialized_agents(kind, entry, name=None, known=None):
    """Abbreviated agent column for any kind: the agents boost still writes
    for it, not every recorded row or link (`integrity.written_agent_names`),
    then ``+`` and the agents that read a user-scope skill from the store
    without one (`integrity.store_reader_names`). ``known`` is the agent
    table `cmd_list` read once for every row (`agents._table`)."""
    written = "·".join(a.split("-")[0]
                       for a in integrity.written_agent_names(kind, entry,
                                                              known=known))
    native = "·".join(integrity.store_reader_names(kind, entry, name,
                                                   known=known))
    return "%s +%s" % (written, native) if native and written else (
        written or ("+" + native if native else ""))


def _flag_notes(result, names, flags) -> None:
    """What goes under a table whose FLAGS ``out.table`` narrowed or folded:
    which row has which letters when the column had no room at all
    (:func:`listflags.flagged`), then what the letters mean."""
    width = out.term_width() - 2
    if result.folded:
        for line in listflags.flagged(names, flags, width):
            print("  " + line)
    if result.narrowed or result.folded:
        for line in listflags.legend(flags, width):
            out.dim("  " + line)


def _kind_table(heading, kind, items, extra=None, known=None):
    """Render an installed rule/workflow table. ``extra`` is an optional
    ``(column, key)`` pair for a per-kind column (e.g. a workflow's slot); the
    count line names ``kind``, which also decides which agents count as
    written — passed explicitly, so renaming a heading can't change it."""
    out.heading(heading)
    noun = kind
    # FLAGS mirrors the skills table so a quarantined or pinned rule/workflow
    # doesn't render byte-identical to a healthy one — `update`/`cat` treat
    # them differently and a reader needs to see that here, not just in --json.
    # A rule written into another checkout, or one since deleted, is
    # flagged `project:<base>` (`(gone)` when stranded): those rows sit in
    # the user lock beside the user-scope ones. In a narrow pane FLAGS turns
    # to letters, or moves under the table, exactly as for skills.
    headers: tuple = ("NAME", "VERSION", "TAP", "AGENTS", "FLAGS")
    rows: list[tuple] = []
    names = sorted(items)
    flags = [listflags.kind_flags(items[n]) for n in names]
    for name, fl in zip(names, flags, strict=True):
        e = items[name]
        quarantined = bool(e.get("quarantined"))
        agents_cell = ("—" if quarantined
                       else _materialized_agents(noun, e, name, known)
                       or "none")
        row = [name, e.get("version", "?"), e.get("tap", "?"),
               agents_cell]
        if extra:
            row.append(str(e.get(extra[1], "") or ""))
        row.append(listflags.full_cell(fl))
        rows.append(tuple(row))
    if extra:
        headers = (headers[0], headers[1], headers[2], headers[3], extra[0],
                   headers[4])
    # NAME is what `uninstall`/`update`/`cat` take: shown whole or dropped.
    result = out.table(
        rows, headers=headers, whole=("NAME",),
        compact={"FLAGS": [listflags.compact_cell(fl) for fl in flags]})
    print("  " + out.aurora("%d %s%s installed"
                            % (len(rows), noun, "" if len(rows) == 1 else "s"),
                            "cyan"))
    _flag_notes(result, names, flags)


def cmd_list(argv):
    ap = cliparse.parser(prog="boost list",
                                 description="List installed skills, rules and workflows")
    ap.add_argument("--kind", choices=("skill", "rule", "workflow"), default=None,
                    help="only show installed items of this kind")
    ap.add_argument("--tag", type=util.nonempty_str, help="only show skills carrying this tag")
    ap.add_argument("--local", action="store_true",
                    help="only what is installed into this repo")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args(argv)
    skills = lockfile.installed()
    rules = lockfile.installed_rules()
    workflows = lockfile.installed_workflows()
    # Project skills live in the repo's own lock, never the user's — read it
    # separately so a checkout's committed skills show up alongside yours.
    # `resolve_base` is what `install --local` writes with; asking
    # `project_root` here denied a repo install in an unmarked directory.
    pbase = scopes.resolve_base(scopes.SCOPE_PROJECT)
    project = projectlock.installed(pbase) if pbase is not None else {}
    if args.local:
        # Project scope holds all three kinds, so --local cannot just drop
        # rules and workflows. They materialize into the repo but are recorded
        # in the USER lock with scope+base, because a project lock has no
        # rules/workflows section (store._check_scope_conflict) — clearing
        # these two dicts threw away the only record of them and answered
        # "no rules installed" standing in the repo that has one.
        skills = {}
        rules = scopes.owned_by(rules, pbase)
        workflows = scopes.owned_by(workflows, pbase)
    if args.tag and args.kind not in (None, "skill"):
        # Refuse rather than print an empty table. Tags exist only on skills,
        # so `--kind rule --tag x` can only ever render "no rules installed" —
        # a different and false statement about the machine.
        raise BoostError(
            "--tag applies to skills, and --kind %s excludes them" % args.kind,
            hint="drop --tag, or use `boost list --kind skill --tag %s`"
                 % args.tag.lstrip("#"))
    if args.tag:
        # Tags are a skill-only concept, so --tag narrows to skills.
        want = args.tag.lstrip("#")
        skills = {n: e for n, e in skills.items() if want in (e.get("tags") or [])}
        rules, workflows, project = {}, {}, {}
    if args.kind:
        # Empty the sections not asked for. The --json envelope keeps all four
        # keys either way, so a consumer's data["skills"] never starts raising
        # just because a flag was added.
        if args.kind != "skill":
            skills, project = {}, {}
        if args.kind != "rule":
            rules = {}
        if args.kind != "workflow":
            workflows = {}
    # A row whose store dir is gone is a skill no agent can load: doctor says
    # so, and list printed it beside the healthy ones with an empty FLAGS.
    gone = {n for n, e in skills.items() if store.missing_from_store(n, e)}
    # A copy edited since install, by the check doctor and verify make
    # (`integrity.locally_edited`): without it a hand-edited skill looked
    # pristine here while both of them flagged it. It hashes each installed
    # copy, which is the cost of this command -- measured on the fixture at
    # 0.2-0.4 ms per skill, so 200 skills add well under 0.1 s; a skill
    # shipping large assets costs what reading them costs.
    edited = {n for n, e in skills.items()
              if n not in gone and integrity.locally_edited("skill", n, e)}
    pedited = {n for n, e in project.items()
               if integrity.locally_edited("skill", n, e, base=pbase)}
    if args.json:
        # Marked on a copy, and only when true, so a healthy row is still
        # the lock's row byte for byte.
        shown = {n: (e | ({"missing_from_store": True} if n in gone else {})
                     | ({"modified": True} if n in edited else {}))
                 for n, e in skills.items()}
        pshown = {n: (e | {"modified": True} if n in pedited else e)
                  for n, e in project.items()}
        print(json.dumps({"skills": shown, "rules": rules,
                          "workflows": workflows, "project": pshown},
                         indent=2, sort_keys=True))
        return 0
    # Every row below is a tap's frontmatter by way of the lock (version,
    # tags, a rule's slot): display copies, with terminal controls dropped.
    skills, rules, workflows, project = (
        out.plain_fields(skills), out.plain_fields(rules),
        out.plain_fields(workflows), out.plain_fields(project))
    if not skills and not rules and not workflows and not project:
        # Name the kind that was asked for. "no skills installed" in answer to
        # `--kind rule` sends you looking for a skill that was never the point.
        # The `boost quickstart` half of the hint is itself only useful
        # when there is nothing tapped yet — with registries already
        # configured, the fix is `search`+`install`, not tapping more of them.
        # Counted the way every other setup message counts: boost's own tap is
        # not a registry the user configured, and `registry.list_taps()` here
        # dropped the half of the hint that a builtin-only machine needs.
        print(out.empty_state(
            "no %ss installed" % (args.kind or "skill")
            + (" with tag #%s" % args.tag.lstrip("#") if args.tag else ""),
            hint=("boost search <topic>" if builtin.configured_tap_count()
                 else "%s && boost search <topic>" % config.SETUP_CMD)))
        return 0
    # One read of the agent table for every AGENTS cell below, which re-read
    # it per agent per row: 469 reads for 92 skills, ~90% of this command.
    # Read here, past --json and the empty state, which never consult it.
    known = agents.known_agents()
    if skills:
        out.heading("installed skills")
        rows: list[tuple] = []   # 5 columns, as for project skills below
        flags = [listflags.skill_flags(skills[n], missing=n in gone,
                                       modified=n in edited)
                 for n in sorted(skills)]
        for name, fl in zip(sorted(skills), flags, strict=True):
            e = skills[name]
            # Aurora-tinted flags — now that table() aligns by visible width,
            # colored cells stay in their column: pinned amber, quarantined pink,
            # tags dim.
            rows.append((name, e.get("version", "?"), e.get("tap", "?"),
                         _materialized_agents("skill", e, name, known),
                         listflags.full_cell(fl)))
        # NAME is what `uninstall`/`update`/`cat` take, and AGENTS is a list
        # of names: `brainstorm…` is neither, so both are kept whole and the
        # chrome beside them gives way (a narrow pane overflows rather than
        # clip or drop either). FLAGS is state: where its words do not fit
        # it turns to letters rather than vanish — beside the columns it
        # would have cost, or, with no room even for that, under the table.
        result = out.table(
            rows, headers=("NAME", "VERSION", "TAP", "AGENTS", "FLAGS"),
            keep=("NAME", "AGENTS"),
            compact={"FLAGS": [listflags.compact_cell(fl) for fl in flags]})
        print("  " + out.aurora("%d skill%s installed%s"
                                % (len(rows), "" if len(rows) == 1 else "s",
                                   " with tag #%s" % args.tag.lstrip("#")
                                   if args.tag else ""), "cyan"))
        _flag_notes(result, sorted(skills), flags)
        # The `+` half of AGENTS (`_materialized_agents`) says something no
        # other column does, so it is said once, under the table.
        if any(integrity.store_reader_names("skill", e, n, known=known)
               for n, e in skills.items()):
            out.dim("  +agents read %s directly, with no link"
                    % _tilde(paths.store_dir()))
        if gone:
            out.warn("%s missing from the store, so no agent can load %s "
                     "(%s) — `boost heal` restores %s"
                     % ("1 skill is" if len(gone) == 1
                        else "%d skills are" % len(gone),
                        "it" if len(gone) == 1 else "them",
                        ", ".join(sorted(gone)),
                        "it" if len(gone) == 1 else "them"), wrap=True)
    if project:
        out.heading("project skills (%s)" % paths.tilde(pbase))
        # FLAGS as in the user table: a project pin (`boost pin --local`)
        # holds `update` off this row, and a pinned row that looked like any
        # other was visible only in --json.
        pflags = [listflags.project_flags(e, modified=name in pedited)
                  for name, e in sorted(project.items())]
        rows = [(name, e.get("version", "?"), e.get("tap", "?"),
                 _materialized_agents("skill", e, known=known),
                 listflags.full_cell(fl))
                for (name, e), fl in zip(sorted(project.items()), pflags,
                                         strict=True)]
        result = out.table(
            rows, headers=("NAME", "VERSION", "TAP", "AGENTS", "FLAGS"),
            keep=("NAME", "AGENTS"),
            compact={"FLAGS": [listflags.compact_cell(fl) for fl in pflags]})
        print("  " + out.role("committed with the repo — %s/%s"
                              % (projectlock.LOCK_DIRNAME,
                                 projectlock.LOCK_FILENAME), "muted"))
        _flag_notes(result, sorted(project), pflags)
    if rules:
        _kind_table("installed rules", "rule", rules, known=known)
    if workflows:
        _kind_table("installed workflows", "workflow", workflows,
                    extra=("SLOT", "slot"), known=known)
    return 0


def _tap_row(entry: dict) -> None:
    """The ``tap`` row, marked when GitHub has archived the tap's repository.

    The tap still clones and its items still install; the marker says that
    nothing upstream will change them again. A tap held under a row's former
    name is that row (`config.archived_registries`).
    """
    tap = entry.get("tap", "?")
    if tap not in config.archived_registries():
        out.kv("tap", tap)
        return
    out.kv("tap", "%s%s" % (tap, out.role("  (%s)" % config.ARCHIVED_NOTE,
                                           "warn")))


def _tap_url_row(entry: dict) -> None:
    """The ``tap url`` row under ``tap``: where the item's repository lives.

    Not wrapped — a URL is data, and one folded across two lines is one that
    no longer pastes. A local tap's path is tilded like every other path on
    the card; a remote URL prints as it is. An import has no tap, and its
    ``source`` row already shows the URL ``--json`` reports as ``tap_url``.
    """
    if store.is_url_import(entry):
        return              # the `source` row already names the repository
    url = registry.url_for(entry)
    if url:
        out.kv("tap url", url if "://" in url else _tilde(url))


def _info_materialized(name: str, kind: str, entry: dict, as_json: bool) -> int:
    """The identity card for an installed rule/workflow — the lock facts,
    plus the catalog description when a tap still carries this entry.

    No store dir, quality score or file counts here: those describe a skill's
    directory, which these kinds do not have.
    """
    # Every reader of `matches` keeps the lock's own tap (installed_row), so
    # only the taps that tap can select are read, not every catalogue.
    matches = catalog.find_installed(name, entry)
    cat = catalog.installed_row(matches, kind, entry)
    # The comparison `boost outdated` makes, so `info` never hides the
    # update it lists. `latest` is the catalog row's version, as for a skill.
    reason, _ = installedview.installed_update(kind, entry, matches)
    update = reason in (staleness.VERSION, staleness.CONTENT)
    latest = str((cat or {}).get("version") or "")
    # The installed copy's description; the tap's HEAD only as "upstream".
    desc, upstream = installedview.materialized_description(entry, cat, reason)
    stranded = scopes.stranded(entry)
    # The agents install rendered it for and withheld it from, with the
    # reason it recorded then; `boost doctor` names the same rows.
    declined = store.live_declined_rows(entry)
    if as_json:
        print(json.dumps({"name": name, "kind": kind, "description": desc,
                          "tap": entry.get("tap"),
                          "tap_url": registry.url_for(entry),
                          "upstream_description": upstream or None,
                          "latest": latest or None,
                          "update_available": update,
                          "stranded": stranded, "declined": declined,
                          "installed": entry}, indent=2))
        return 0
    desc, upstream = out.plain(desc), out.plain(upstream)
    latest, entry = out.plain(latest), out.plain_fields(entry)
    out.heading(name)
    badges = [out.badge("installed %s" % kind, "green")]
    if entry.get("pinned"):
        badges.append(out.badge("pinned", "yellow"))
    if entry.get("quarantined"):
        badges.append(out.badge("quarantined", "pink"))
    if update:
        badges.append(out.badge("update available", "yellow"))
    if entry.get("tap"):
        badges.append(out.badge(str(entry["tap"]), "violet"))
    out.info(" ".join(badges))
    out.kv("kind", kind)
    if desc:
        out.kv("description", desc, wrap=True)
    if upstream:
        out.kv("upstream", upstream, wrap=True)
    out.kv("version", str(entry.get("version", "?")))
    if reason == staleness.VERSION:
        out.kv("latest", out.role(latest, "warn", bold=True)
               + out.role("  (update available)", "muted"))
    elif reason == staleness.CONTENT:
        out.kv("latest", (latest or "?")
               + out.role("  (content changed)", "muted"))
    _tap_row(entry)
    _tap_url_row(entry)
    if kind == "workflow" and entry.get("slot"):
        out.kv("slot", str(entry["slot"]))
    if entry.get("scope"):
        out.kv("scope", str(entry["scope"]))
    where = scopes.project_label(entry)
    if where:
        # "scope project" alone does not say which checkout -- or that it is
        # gone, which is the one fact here that changes what to do next.
        out.kv("base", where)
    if entry.get("source_file"):
        out.kv("source", str(entry["source_file"]))
    if entry.get("commit"):
        out.kv("commit", str(entry["commit"])[:9])
    if entry.get("sha256"):
        out.kv("sha256", str(entry["sha256"])[:12])
    ia, ua = entry.get("installed_at"), entry.get("updated_at")
    if ia:
        out.kv("installed", "%s (%s)" % (ia, util.rel_time(ia)))
    if ua and ua != ia:
        out.kv("updated", "%s (%s)" % (ua, util.rel_time(ua)))
    if entry.get("quarantined"):
        # `materializations` still names what quarantine stashed and would
        # restore on release — it is not what's on disk right now, which is
        # nothing. Printing the stale agent list here reads as a lie about
        # files that were just removed.
        out.kv("materialized", "(removed — quarantined)")
    elif stranded:
        # Every recorded row pointed into the deleted repo, so listing the
        # agents would describe files that went with it.
        out.kv("materialized", "(none — its repo no longer exists; "
               "`boost uninstall %s` drops the record)" % name, wrap=True)
    elif integrity.reaches_no_agent(kind, entry):
        # Every recorded row is unwritten, so the line below would print
        # "(none)" -- the same words as the harmless no-rows case. Say why
        # instead, because the two read opposite ways to a user judging risk.
        # Both halves inflect. One row is the commonest shape by far -- most
        # items record exactly one -- so a noun-only plural put the ungrammar
        # on the usual path and hid it on the rare one.
        rows = len(entry.get("materializations") or [])
        out.kv("materialized",
               "(none — %d recorded row%s name%s an agent boost no longer "
               "writes)" % (rows, "" if rows == 1 else "s",
                            "s" if rows == 1 else ""))
    else:
        out.kv("materialized",
               ", ".join(integrity.written_agent_names(kind, entry))
               or "(none)")
    for row in out.plain_fields(declined):
        out.kv("declined", "%s — %s" % (row["agent"], row.get("reason")),
               wrap=True)
    out.kv("pinned", "yes" if entry.get("pinned") else "no")
    out.kv("quarantined", "yes" if entry.get("quarantined") else "no")
    return 0


def cmd_info(argv):
    ap = cliparse.parser(prog="boost info",
                                 description="Show detailed info about a skill")
    ap.add_argument("name", type=util.nonempty_str, help="skill, rule or workflow, installed or in a "
                                 "tap (owner/repo:name picks the tap)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    _add_path_flag(ap, "describe")
    args = ap.parse_args(argv)
    # `owner/repo@skill` is how skills.sh spells it, and install takes it.
    args.name = installplan.normalize_spec(args.name)
    # The name may arrive tap-qualified (`owner/repo:skill`) — exactly what the
    # ambiguity error hints at when one name lives in several taps. Split once
    # here: the qualified form is a *catalog* lookup key, while the lock file
    # and the canonical store are keyed by the bare name (and `skill_store_dir`
    # rejects the qualified string, since `owner/repo:skill` is not a safe path
    # component). Everything below this line works from the bare name.
    qualifier, name = catalog.split_name(args.name)
    # A tap's `c++-helper` is catalogued, locked and stored as `c--helper`.
    name = catalog.addressable_name(name)
    # `--path` names one tap copy, and that row is what the card describes: an
    # installed record speaks for it only when it records installing *that*
    # copy, or `info --path b/twin` showed a/twin's install over b's text.
    picked = (catalog.resolve_one(args.name, path=args.path)
              if args.path else None)
    picked_kind = (picked.get("kind") or "skill") if picked else None
    lock = _for_tap(lockfile.get_skill(name), qualifier)
    if picked is not None:
        lock = _this_copy(lock, picked) if picked_kind == "skill" else None
    if lock is None and picked_kind != "skill":
        # An installed rule/workflow is installed — `boost list` shows it, so
        # answering from the catalog (or "unknown") here would deny it exists.
        found = lockfile.find_any(name)
        if picked is not None:
            # By the picked row's own kind: a skill namesake must not stand
            # in for the workflow the path chose.
            rec = lockfile.all_installed()[str(picked_kind)].get(name)
            found = (str(picked_kind), rec) if rec is not None else None
        if found is not None and found[0] != "skill":
            kentry = _for_tap(found[1], qualifier)
            if picked is not None:
                kentry = _this_copy(kentry, picked)
            if kentry is not None:
                return _info_materialized(name, found[0], kentry, args.json)
    # A project-scoped skill is installed — just not at user scope. Without this
    # `boost info` would call it "not installed" while it sits in the repo, and
    # the install banner's own "next: boost info <name>" would lead nowhere.
    pbase = scopes.resolve_base(scopes.SCOPE_PROJECT)
    plock = (_for_tap(projectlock.get_skill(pbase, name), qualifier)
             if pbase is not None else None)
    if picked is not None:
        plock = _this_copy(plock, picked) if picked_kind == "skill" else None
    cat: dict | None
    if picked is not None:
        cat = picked
    elif lock or plock:
        matches = catalog.find_installed(args.name, lock or plock)
        # Describe the copy that is installed: a tap can ship one name twice
        # -- two skill copies, or a skill and a workflow -- and the first
        # same-tap row showed the other item's description beside this one's
        # `source`. Only a skill row can describe an installed skill, and only
        # one from the installed tap: another tap's homonym made the card
        # report its version as "update available" and its text as upstream.
        # A lock with no tap (older format) has nothing to narrow by.
        rec = lock or plock or {}
        cat = (catalog.installed_row(matches, "skill", rec)
               or (None if rec.get("tap") else
                   next((e for e in matches
                         if (e.get("kind") or "skill") == "skill"), None)))
    else:
        cat = catalog.resolve_one(args.name)   # raises if unknown anywhere
    # `lock`/`plock` only ever hold a *skill* lock entry (they read the
    # lock's "skills" section specifically) — an installed rule or workflow
    # was already answered above via `_info_materialized`. So the only way
    # `kind` is anything but "skill" here is a not-yet-installed catalog
    # entry, and `cat["kind"]` is where that lives.
    kind = (cat or {}).get("kind") or "skill"

    # Only a name the lock holds as a skill has a store dir to ask about. A
    # not-installed workflow is often namespaced (`git/pr-review`, 1,702 of
    # 52,023 real entries), and the store's safe-name guard — which stays —
    # refused it here, so `info` failed before install and worked after.
    sdir = store.skill_store_dir(name) if lock else None
    in_store = sdir is not None and sdir.is_dir()
    skill_dir = sdir if in_store else None
    if skill_dir is None and plock:
        skill_dir = integrity.project_skill_dir(plock, pbase)
    installed_dir = skill_dir
    if skill_dir is None and cat:
        try:
            skill_dir = store.source_dir_for(cat)
        except BoostError:
            skill_dir = None
    desc = str((cat or {}).get("description") or "")
    upstream = ""
    if lock or plock:
        # The installed copy's own description. The catalog row is the tap's
        # HEAD, which `update --taps-only` moves past the installed version,
        # so its text is shown only as "upstream", and only when it differs.
        desc, upstream = installedview.skill_description(installed_dir, cat)
    meta: dict = {}
    skill_text = ""
    if skill_dir and (skill_dir / "SKILL.md").exists():
        skill_text = _read(skill_dir / "SKILL.md")
        meta, _body = frontmatter.parse(skill_text)
        if not (lock or plock):
            desc = desc or str(meta.get("description") or "")
    declared_caps = sorted(capabilities.declared(meta))
    detected_extra = sorted(capabilities.detected(meta, skill_text)
                            - set(declared_caps)) if skill_text else []
    mcp_servers = store.declared_mcp_servers(skill_dir) if skill_dir else []
    score = size = files = None
    if skill_dir:
        score, _notes = util.score_skill(skill_dir)
        # What an install will copy, not what the tap's tree occupies: links
        # dereferenced (a skill a tap ships as links arrives as their
        # targets) and IGNORED names skipped, one set for both numbers.
        copied = util.copied_files(skill_dir)
        size = sum(f.stat().st_size for f in copied)
        files = len(copied)

    # A submodule installs as an empty dir: what the install recorded, or,
    # before one, what the tap's index holds.
    submodules = [str(p) for p in ((lock or plock or {}).get("submodules")
                                   or [])]
    if not (lock or plock) and cat and kind == "skill":
        submodules = store.unfetched_submodules(cat)

    # Edited since install, by doctor's and verify's own check. Either
    # scope's copy counts: `boost update` refuses to overwrite either one.
    edited = bool((lock and integrity.locally_edited("skill", name, lock))
                  or (plock and integrity.locally_edited(
                      "skill", name, plock, base=pbase)))
    if args.json:
        print(json.dumps({
            "name": name, "kind": kind, "description": desc,
            "modified": edited,
            "submodules": submodules,
            "upstream_description": upstream or None,
            "installed": lock, "project": plock,
            "capabilities": declared_caps, "detected_capabilities": detected_extra,
            "mcp_servers": [r["name"] for r in mcp_servers],
            "latest": (cat or {}).get("version"),
            "tap": (lock or plock or cat or {}).get("tap"),
            "tap_url": registry.url_for(lock or plock or cat or {}),
            "category": (cat or {}).get("category") or None,
            "store": str(sdir) if in_store else None,
            "missing_from_store": bool(lock) and store.missing_from_store(
                name, lock),
            "quality": score, "size": size, "files": files,
        }, indent=2))
        return 0

    # Below here everything is for the terminal, and nearly every field is a
    # tap's frontmatter (by way of the catalog, the SKILL.md, or the lock row
    # install copied it into). Display copies, terminal controls dropped.
    cat, lock, plock, meta = (out.plain_fields(cat), out.plain_fields(lock),
                              out.plain_fields(plock), out.plain_fields(meta))
    desc, upstream = out.plain(desc), out.plain(upstream)
    out.heading(name)
    # The record to read the shared rows off, user scope winning — the same
    # `lock or plock` the --json payload above already uses. A project install
    # stamps version, tap, source_dir, commit, sha256, installed_at, updated_at
    # and agents exactly as a user install does, so gating those rows on `lock`
    # alone printed a card with no sign the skill was installed at all, right
    # after `install --local` told the reader to run this command.
    entry = lock or plock
    # Identity-card badges: a scannable status strip beneath the name, echoing
    # the web .badge pills. The detailed kv rows below still carry the specifics.
    badges = []
    # One decision for the badge and the "latest" row, compared as versions:
    # string inequality called a tap still at 1.4.0 an update to 1.4.1.
    relation = (staleness.catalog_relation(
        str(entry.get("version", "?")), str((cat or {}).get("version") or ""))
        if entry and cat else None)
    if lock:
        badges.append(out.badge("installed", "green"))
        if store.missing_from_store(name, lock):
            badges.append(out.badge("missing from store", "pink"))
        if edited:
            badges.append(out.badge("modified", "yellow"))
        if lock.get("pinned"):
            badges.append(out.badge("pinned", "yellow"))
        if lock.get("quarantined"):
            badges.append(out.badge("quarantined", "pink"))
        if lock.get("sidelined_by"):
            badges.append(out.badge("sidelined by %s" % lock["sidelined_by"], "cyan"))
        if plock:
            # Both scopes hold it. Saying only "installed" here hid the repo's
            # copy, which --json has always reported.
            badges.append(out.badge("also in this project", "green"))
    elif plock:
        badges.append(out.badge("installed in this project", "green"))
        if edited:
            badges.append(out.badge("modified", "yellow"))
        if plock.get("pinned"):
            badges.append(out.badge("pinned", "yellow"))
    else:
        # A not-installed rule/workflow says so in its own badge — previously
        # this printed the same bare "not installed" a not-yet-tapped skill
        # gets, with no sign anywhere that the item is not a skill at all.
        badges.append(out.badge(
            "not installed" if kind == "skill" else "not installed %s" % kind,
            "cyan"))
    # Outside the scope arms, because `relation` is read off `entry` and the
    # "latest" row below is printed for either scope: gating only the badge on
    # `lock` left a project-only install showing "latest 1.4.0 (update
    # available)" under a strip that claimed nothing was out of date.
    if relation == staleness.BEHIND:
        badges.append(out.badge("update available", "yellow"))
    elif relation == staleness.AHEAD:
        badges.append(out.badge("ahead of tap", "cyan"))
    tapname = (entry or cat or {}).get("tap")
    if tapname:
        badges.append(out.badge(str(tapname), "violet"))
    if badges:
        out.info(" ".join(badges))
    if kind != "skill":
        out.kv("kind", kind)
    if desc:
        # kv's own wrap=True already folds to the real terminal width and
        # aligns continuations under the value — the hand-rolled version this
        # replaced hardcoded width=62 (a hand copy of kv's default 16-column
        # lead against a fixed 78-column pane) and ignored COLUMNS entirely.
        out.kv("description", desc, wrap=True)
    if upstream:
        out.kv("upstream", upstream, wrap=True)
    if entry:
        inst_v = str(entry.get("version", "?"))
        out.kv("version", inst_v)
        latest = str((cat or {}).get("version") or "")
        if relation == staleness.BEHIND:
            out.kv("latest", out.role(latest, "warn", bold=True)
                   + out.role("  (update available)", "muted"))
        elif relation == staleness.AHEAD:
            # Kept short: kv does not wrap by default, and the long form ran
            # this row to 71 columns, past a 60-column pane.
            out.kv("latest", latest + out.role("  (older than installed)",
                                               "muted"))
    else:
        out.kv("latest", str((cat or {}).get("version", "?")))
    _tap_row(entry or cat or {})
    _tap_url_row(entry or cat or {})
    category = (cat or {}).get("category")
    if category:
        out.kv("category", category)
    if in_store and sdir is not None:
        out.kv("store", _tilde(sdir))
    elif lock and store.is_held(lock):
        # Away on purpose: `boost heal` leaves a held copy alone, so naming
        # it here sent the reader to a command that answered "nothing to heal".
        # Plain text, so kv can wrap it: the remedy names the skill and runs
        # past a narrow pane, and wrapping colored text splits its codes.
        out.kv("store", "held aside — %s" % store.held_reason(name, lock)[1],
               wrap=True)
    elif lock:
        # Kept short: kv does not wrap, and the path is in `boost doctor`.
        out.kv("store", out.role("missing", "danger")
               + out.role("  (`boost heal` restores it)", "muted"))
    # A skill's catalog `rel_dir` is its own directory — the right thing to
    # show as "source". A rule/workflow's `rel_dir` is the tap's whole
    # commands/rules directory shared by every item of that kind; `skill_md`
    # (despite the name, the generic per-entry relative file path) is the
    # one file this item actually is.
    src = entry.get("source_dir") if entry else (
        (cat or {}).get("skill_md") if kind != "skill" else (cat or {}).get("rel_dir"))
    if lock and lock.get("source_url"):
        # A URL import's source_dir is a path inside that repo, not on disk.
        out.kv("source", str(lock["source_url"])
               + ("" if src in (None, "", ".") else " (%s)" % src))
    elif src:
        out.kv("source", _tilde(src))
    for sub in submodules:
        out.kv("submodule", out.plain(store.submodule_note(sub)), wrap=True)
    if entry:
        if entry.get("commit"):
            out.kv("commit", str(entry["commit"])[:9])
        if entry.get("sha256"):
            out.kv("sha256", str(entry["sha256"])[:12])
        ia, ua = entry.get("installed_at"), entry.get("updated_at")
        if ia:
            out.kv("installed", "%s (%s)" % (ia, util.rel_time(ia)))
        if ua and ua != ia:
            out.kv("updated", "%s (%s)" % (ua, util.rel_time(ua)))
        # Written agents only, as for a rule: a link left in a disabled
        # agent's dir is kept for uninstall, not one boost still writes.
        # And the agents that read the store without a link, which
        # boost_install names: leaving them out told Gemini and Codex users
        # the skill had not reached them.
        out.kv("agents", integrity.reach_line("skill", entry, name,
                                              none="(none)"), wrap=True)
    if plock and not lock:
        # Which copy the rows above describe. Only worth saying when there is
        # no user-scope record to confuse it with.
        out.kv("scope", "project")
    # `store`, `pinned`, `quarantined`, `sidelined by` and the lock's own tags
    # are user-scope only: there is no canonical store in a repo, and a project
    # entry has no such keys (single writer, `store._install_project_skill`).
    # Omitting them is the honest answer; "pinned no" would assert a field that
    # cannot exist — except `pinned`, which `boost pin --local` writes there.
    if plock and not lock:
        out.kv("pinned", "yes" if plock.get("pinned") else "no")
    if lock:
        out.kv("pinned", "yes" if lock.get("pinned") else "no")
        out.kv("quarantined", "yes" if lock.get("quarantined") else "no")
        if lock.get("sidelined_by"):
            out.kv("sidelined by", str(lock["sidelined_by"]))
        if lock.get("tags"):
            out.kv("tags", " ".join("#" + t for t in lock["tags"]))
    elif _as_list(meta.get("tags")):
        out.kv("tags", " ".join("#" + t for t in _as_list(meta.get("tags"))))
    if declared_caps:
        out.kv("capabilities", ", ".join(declared_caps))
    if detected_extra:
        # What the content shows but the author didn't declare — the
        # under-declaration signal a reviewer wants to see.
        out.kv("detected", out.role(", ".join(detected_extra) + "  (not declared)",
                                    "warn"))
    if mcp_servers:
        # A skill that needs an MCP server is useless without it, so this belongs
        # next to capabilities: both answer "what does this expect of my setup?"
        out.kv("mcp servers", ", ".join(out.plain(r["name"])
                                       for r in mcp_servers))
    # All three are set together under `if skill_dir` above; naming that here
    # states the invariant instead of leaving it for a reader to reconstruct.
    if score is not None and size is not None and files is not None:
        out.kv("quality", "%d/100" % score)
        out.kv("size", util.human_size(size))
        out.kv("files", str(files))
    return 0


def cmd_cat(argv):
    ap = cliparse.parser(prog="boost cat",
                                 description="Print a skill or rule's contents")
    ap.add_argument("name", type=util.nonempty_str, help="skill, rule or workflow: the installed copy, "
                                 "else the tap's (owner/repo:name picks the tap)")
    ap.add_argument("--raw", action="store_true", help="no styling even on a TTY")
    _add_path_flag(ap, "read")
    args = ap.parse_args(argv)
    # Mapped as `boost info` maps it, so a slugged install (`c++-helper`,
    # stored as `c--helper`) is read from its installed copy, as boost_read
    # reads it, not from the tap's current file.
    text, _kind, _lock, _cat = _resolve_text(
        catalog.addressable_qualified(installplan.normalize_spec(args.name)),
        args.path)
    if args.raw or not sys.stdout.isatty():
        sys.stdout.write(text if text.endswith("\n") else text + "\n")
        return 0
    # A terminal acts on a control byte rather than showing it, so each is
    # spelled out (`\x1b[8m`) for the reader: piped or --raw, it is data.
    block, body = frontmatter.split(text)
    if block:
        print(out.role("---", "muted"))
        for line in block.splitlines():
            print(out.role(out.visible(line), "muted"))
        print(out.role("---", "muted"))
        print()
    for line in body.splitlines():
        line = out.visible(line)
        print(out.c(line, out.BOLD) if re.match(r"^#{1,6} ", line) else line)
    return 0


def cmd_edit(argv):
    ap = cliparse.parser(prog="boost edit",
                                 description="Open a skill's SKILL.md in your editor")
    ap.add_argument("name", type=util.nonempty_str, help="installed skill to open in $VISUAL or "
                                 "$EDITOR")
    args = ap.parse_args(argv)
    # `args.name` may be tap-qualified (`owner/repo:skill`); resolve to the
    # bare name the lock keys on, honoring the qualifier against the
    # installed tap rather than rejecting the string as an invalid skill name.
    name, kind, lock = store.resolve_lock_entry(args.name)
    if lock is None:
        # A project skill is one real copy per agent dir: editing one would
        # leave the others serving the old text, so say which scope it is in.
        integrity.refuse_project_only(args.name, "boost edit")
        raise BoostError("%s is not installed" % args.name,
                        hint="install it first, or `boost cat %s` to read the tap copy"
                        % args.name)
    if kind != "skill":
        # Editing opens a skill's store dir; a rule/workflow has none — it
        # materializes into shared agent files (e.g. ~/.claude/CLAUDE.md).
        raise BoostError(
            "%s is a %s — boost edit applies to skills"
            % (args.name, kind),
            hint="a %s materializes into shared agent files, not a store "
                 "dir you can open; read it with `boost cat %s`"
                 % (kind, args.name))
    held = store.held_refusal(name, lockfile.get_skill(name))
    if held is not None:
        raise held
    sdir = store.skill_store_dir(name)
    path = sdir / "SKILL.md"
    if not path.exists():
        raise BoostError("SKILL.md missing from %s" % _tilde(sdir),
                        hint="repair the store with `boost sync`")
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
    cmd = shlex.split(editor) or ["vi"]   # support EDITOR="code -w" etc.
    try:
        # Resolved, as for every other launch: `code` and most npm-installed
        # editors are `.cmd` shims on Windows, which a bare name cannot launch.
        rc = subprocess.call(util.resolve_exe([*cmd, str(path)]))
    except OSError as e:
        raise BoostError("cannot launch editor %r: %s" % (editor, e),
                        hint="set $VISUAL or $EDITOR to a valid command") from e
    if rc != 0:
        out.warn("editor exited with status %d" % rc)
        return 1
    # The row is re-read under the lock now the editor has exited, not the
    # one read before it opened: writing that back reverted a `boost pin` or
    # `tag` made meanwhile, and resurrected a skill uninstalled meanwhile as
    # a row with no store dir. Edit owns `updated_at` and nothing else.
    seen: dict[str, bool] = {}

    def stamp(row: dict) -> bool:
        if not sdir.is_dir():
            return False
        seen["present"] = True
        # Deliberately does NOT rewrite row["sha256"] to the post-edit hash:
        # that field is also what drift_state compares the store against, and
        # overwriting it here would make an edited store always match its own
        # lock, hiding the edit from `boost drift` (which would then fall
        # through to UPSTREAM_MOVED instead of LOCAL_EDITS). The journal is
        # the record of the edit; drift/attest compare honestly instead.
        if util.sha256_matches(sdir, row.get("sha256")):
            return False
        row["updated_at"] = util.now_iso()
        return True

    edited = lockfile.update_skill(name, stamp)
    if not seen:
        out.warn("%s was uninstalled while the editor was open — nothing "
                 "recorded" % name)
        return 1
    if edited:
        journal.log("edit", name)
        out.warn("local edits diverge from the tap source — boost drift will flag this")
    else:
        out.ok("no changes")
    return 0


def _inline(s: str) -> str:
    s = re.sub(r"`([^`]+)`", lambda m: out.role(m.group(1), "accent"), s)
    return re.sub(r"\*\*([^*]+)\*\*", lambda m: out.c(m.group(1), out.BOLD), s)


def _render_markdown(body: str) -> None:
    """Modest ANSI renderer: headings, fences, lists, inline code/bold.

    Each line's control characters are spelled out first (`out.visible`),
    before any markup is read or color added: the terminal must show the
    file's escapes, not obey them.
    """
    in_fence = prev_blank = False
    for raw in body.splitlines():
        line = out.visible(raw).rstrip()
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            print(out.role("    " + line, "muted"))
            prev_blank = False
            continue
        if not line:
            if not prev_blank:
                print()
            prev_blank = True
            continue
        prev_blank = False
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            level, txt = len(m.group(1)), m.group(2)
            if level == 1:
                print(out.role(txt, "warn", bold=True))
                print(out.role("─" * min(len(txt), 60), "muted"))
            elif level == 2:
                print(out.c(txt, out.BOLD))
            else:
                print(out.role(txt, "muted", bold=True))
            continue
        m = re.match(r"^(\s*)[-*]\s+(.*)$", line)
        if m:
            prefix = "%s • " % m.group(1)
            # Wrap the raw markdown first, THEN colorize each wrapped chunk —
            # coloring before wrapping (the old behavior for the plain-prose
            # branch below) would either split an inline `code` span or leave
            # line 1's color code unterminated. A backtick span is one atomic
            # token either way, via out.wrap().
            wrapped = out.wrap(m.group(2), out.term_width() - len(prefix)) or [""]
            for i, chunk in enumerate(wrapped):
                lead = prefix if i == 0 else " " * len(prefix)
                print(lead + _inline(chunk))
            continue
        for chunk in out.wrap(line, out.term_width()) or [""]:
            print(_inline(chunk))


def cmd_preview(argv):
    ap = cliparse.parser(prog="boost preview",
                                 description="Render a SKILL.md with rich formatting")
    ap.add_argument("name", type=util.nonempty_str, help="skill, rule or workflow: the installed copy, "
                                 "else the tap's (raw text when piped)")
    _add_path_flag(ap, "render")
    args = ap.parse_args(argv)
    args.name = installplan.normalize_spec(args.name)
    text, _kind, lock, cat = _resolve_text(args.name, args.path)
    meta, body = frontmatter.parse(text)
    if not sys.stdout.isatty():
        # A piped/redirected preview renders nothing — no ANSI, so the
        # per-chunk `_inline()` substitution would strip `**`/backtick
        # markers with no styled substitute, and lines with no special-cased
        # handling (a bare `---`, a wrapped `> quote` continuation) print
        # mangled rather than as either faithful Markdown or a real render.
        # `boost cat` already resolves this the same way: raw text through.
        sys.stdout.write(body if body.endswith("\n") else body + "\n")
        return 0
    version = meta.get("version") or (lock or cat or {}).get("version") or "?"
    print(out.titlebar(out.visible("%s · v%s · %s" % (
        meta.get("name") or args.name, version,
        (lock or cat or {}).get("tap", "local")), fold=True)))
    print()
    _render_markdown(body)
    return 0


_FAITHFULNESS_MIN_KEY = "ai.explain_faithfulness_min"
_FAITHFULNESS_DEFAULT = 0.5

# The heuristic explain's outline is a summary, not a reprint of the file.
# Uncapped it printed 521 lines for one catalog entry, while "Key rules:" in
# the same function stopped at 12. 25 is the line the audit measured against:
# the median entry (16 headings) prints unchanged, and the ~28% over it get a
# counted "… and N more headings" instead of a wall.
_OUTLINE_CAP = 25


def _faithfulness_threshold() -> float:
    """The minimum faithfulness score an AI explanation must clear (config-tunable).

    Clamped to [0, 1]; a malformed config value falls back to the default rather
    than disabling the guardrail with, say, a negative threshold.
    """
    raw = config.get(_FAITHFULNESS_MIN_KEY, _FAITHFULNESS_DEFAULT)
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return _FAITHFULNESS_DEFAULT
    return min(1.0, max(0.0, val))


def _explanation_is_faithful(reply: str, source: str) -> bool:
    """True if ``reply`` is grounded enough in ``source`` to show as-is."""
    return faithfulness.score(reply, source) >= _faithfulness_threshold()


def cmd_explain(argv):
    ap = cliparse.parser(prog="boost explain",
                                 description="Explain what a skill does in plain English")
    ap.add_argument("name", type=util.nonempty_str, help="skill, rule or workflow, installed or in a tap")
    args = ap.parse_args(argv)
    _qualifier, _bare = catalog.split_name(args.name)
    text, _kind, _lock, _cat = _resolve_text(args.name)
    if ai.available():
        reply = ai.ask(
            "Explain in plain English (4-6 sentences, no markdown) what this "
            "AI coding-agent skill makes the agent do differently and when it "
            "triggers:\n\n" + text,
            system="You summarize agent skills for developers. Be concrete and brief.")
        if reply and _explanation_is_faithful(reply, text):
            _print_wrapped(reply)
            return 0
        if reply:
            # The model answered, but the summary named specifics the SKILL.md
            # never does — the shape of a fabricated capability. Refuse to show
            # it and fall through to the grounded extractive summary below.
            out.warn("AI explanation looked ungrounded (%s) — showing the "
                     "extractive summary instead"
                     % out.plain(", ".join(
                         faithfulness.ungrounded_terms(reply, text)[:4])),
                     stream=sys.stderr)
        else:
            # The backend was available but the call itself produced nothing —
            # distinct from "no backend at all", so it gets the same
            # attributed note rather than silence.
            out.warn(ai.fallback_note(), wrap=True, stream=sys.stderr)
    else:
        out.warn(ai.fallback_note(), wrap=True, stream=sys.stderr)
    meta, body = frontmatter.parse(text)
    if _kind != "skill":
        # A materialized claude-mode rule/workflow's block body is the
        # synthetic "# <name>\n\n<body>" header `rules.render_claude_body`
        # writes — not a real heading from the item's own content. Strip it
        # before the outline scan below, or every installed rule's outline
        # starts at the CLAUDE.md managed-block header instead of a real one.
        body = re.sub(r"\A#[ \t]+%s[ \t]*\n+" % re.escape(_bare), "",
                      body, count=1)
    desc = str(meta.get("description") or "").strip()
    if not desc and _kind == "skill":
        # A SKILL.md with no `description:` is described by its first prose
        # line, as the scanner indexes it. This text is the installed copy, so
        # sending it on to the catalog below labelled the item's own text as
        # the tap's "upstream" version.
        desc = catalog.describe(meta, body).strip()
    # Fenced code is skipped: a shell `# comment` is not a heading, and a
    # heredoc's `1. ...` line is not a rule.
    prose = imperative.unwrapped_prose(body)
    headings = [m.groups() for line, _whole in prose
                if (m := re.match(r"(#{1,6})\s+(.*)$", line))]
    # A rule is chosen by its own line and shown as its whole sentence: skill
    # Markdown is hard-wrapped, and the line alone stopped mid-sentence.
    rules, seen = [], set()
    for line, whole in prose:
        stripped = re.sub(r"^\s*(?:[-*]|\d+\.)\s+", "", line).strip()
        rule = re.sub(r"^\s*(?:[-*]|\d+\.)\s+", "", whole).strip()
        if not stripped or rule in seen:
            continue
        is_bullet = bool(re.match(r"^\s*(?:[-*]|\d+\.)\s", line))
        if (imperative.RULE_RE.match(stripped)
                or (is_bullet and re.search(r"(?i)\b(always|never)\b", stripped))):
            seen.add(rule)
            rules.append(rule)
    if not (desc or headings or rules) and _lock is None and _cat:
        # Not installed, and nothing above to show: this text IS the tap's
        # file, so the catalogue row the scan wrote from it describes exactly
        # this copy -- what `info` and `search` show. Without it a rule with a
        # blank `description:` and no outline printed nothing at all. A row
        # whose frontmatter never parsed carries its first line ("---"),
        # which describes nothing.
        cat_desc = str(_cat.get("description") or "").strip()
        desc = cat_desc if re.search(r"\w", cat_desc) else ""
    upstream = ""
    if not desc and _lock:
        # A claude-mode block carries no frontmatter, so ask the lock row
        # install wrote, then the catalog -- but the catalog is the tap's
        # HEAD, and a summary must not put the next version's description
        # over this version's body. Unless it still describes the installed
        # copy it is shown labelled as upstream.
        matches = catalog.find(_bare)
        cat = catalog.installed_row(matches, _kind, _lock)
        reason = (installedview.installed_update(_kind, _lock, matches)[0]
                  if _kind != "skill" else staleness.SOURCE_MISSING)
        desc, upstream = installedview.materialized_description(
            _lock, cat, reason)
    if desc:
        _print_wrapped(desc)
    elif upstream:
        _print_wrapped("Upstream description (the tap's current version, "
                       "not the installed one): " + upstream)
    if headings:
        print()
        out.info(out.c("Outline:", out.BOLD))
        for hashes, title in headings[:_OUTLINE_CAP]:
            out.info("  " * len(hashes) + out.plain(title))
        if len(headings) > _OUTLINE_CAP:
            more = len(headings) - _OUTLINE_CAP
            out.info(out.role("  … and %d more heading%s"
                              % (more, "" if more == 1 else "s"), "muted"))
    if rules:
        print()
        out.info(out.c("Key rules:", out.BOLD))
        for rule in rules[:12]:
            out.info("  • " + out.plain(rule))
    if not (desc or upstream or headings or rules):
        # A fallback warning on stderr and then an empty stdout at exit 0
        # reads as a broken command; say there is nothing to summarise.
        out.info("nothing to summarise — read it with `boost cat %s`"
                 % util.shell_arg(args.name), wrap=True)
    return 0


def _diag_line(line: str) -> str:
    """Render one stored log line for display, whether it is text or JSON.

    ``BOOST_LOG_FORMAT=json`` makes the file JSONL, which is the point — but
    this command is the *human* view of that same file, and raw JSONL is not
    it. Anything that is not a boost log object passes through untouched, so a
    file whose format changed mid-life still reads end to end.
    """
    if not line.startswith("{"):
        return line
    try:
        rec = json.loads(line)
    except ValueError:
        return line
    if not isinstance(rec, dict) or "msg" not in rec:
        return line
    return "%s %-7s %s: %s" % (rec.get("ts", ""), rec.get("level", ""),
                               rec.get("logger", ""), rec["msg"])


def _show_diagnostics(limit, as_json=False):
    lp = logs.log_path()
    if not lp.exists():
        if as_json:
            print(json.dumps({"kind": "diagnostics", "path": str(lp),
                              "lines": []}, indent=2))
            return 0
        out.info("no diagnostic log yet at %s" % lp)
        return 0
    try:
        lines = lp.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as e:
        # A BoostError, not a crash: an unreadable log is the state doctor
        # tells the user to fix, and crashing here wrote a crash report about
        # the diagnostic tool itself.
        raise BoostError(
            "cannot read diagnostic log %s: %s" % (_tilde(lp), e.strerror or e),
            hint="fix its permissions (chmod u+rw %s)" % _tilde(lp)) from e
    if as_json:
        # Raw lines, not the coloured `_diag_line` rendering: the decoration
        # is display, and a consumer parsing it would be parsing our palette.
        print(json.dumps({"kind": "diagnostics", "path": str(lp),
                          "lines": lines[-limit:]}, indent=2))
        return 0
    out.heading("diagnostic log — %s" % lp)
    for line in lines[-limit:]:
        out.info(_diag_line(line))
    return 0


def _crash_summary(r):
    try:
        first = r.read_text(encoding="utf-8", errors="replace").splitlines()
        return next((ln for ln in first if ln.startswith("command:")), "")
    except OSError:
        return ""


def _show_crashes(limit, as_json=False):
    ldir = paths.logs_dir()
    reports = sorted(ldir.glob("crash-*.log"), reverse=True) if ldir.is_dir() else []
    if as_json:
        print(json.dumps({"kind": "crashes", "dir": str(ldir), "reports": [
            {"name": r.name, "path": str(r), "summary": _crash_summary(r)}
            for r in reports[:limit]]}, indent=2))
        return 0
    if not reports:
        print(out.empty_state(
            "no crash reports — nothing has blown up (that boost noticed)",
            wrap=True))
        return 0
    out.heading("crash reports in %s" % ldir)
    for r in reports[:limit]:
        summary = _crash_summary(r)
        out.info("%s  %s" % (r.name, summary))
    out.info("")
    out.dim("  view one with:  cat %s/<name>" % ldir)
    return 0


def cmd_log(argv):
    ap = cliparse.parser(prog="boost log",
                                 description="Git log for a skill, or boost's activity log")
    ap.add_argument("name", type=util.nonempty_str, nargs="?", help="skill to show upstream history for")
    ap.add_argument("-n", "--limit", type=util.positive_int, default=20, metavar="N",
                    help="max entries (default 20)")
    ap.add_argument("--diagnostics", action="store_true",
                    help="show boost's diagnostic log trail (not skill history)")
    ap.add_argument("--crashes", action="store_true",
                    help="list recent crash reports")
    ap.add_argument("--json", action="store_true", dest="as_json",
                    help="machine-readable output")
    args = ap.parse_args(argv)
    if args.name and (args.crashes or args.diagnostics):
        ap.error("NAME is not used with --diagnostics/--crashes")
    if args.crashes:
        return _show_crashes(args.limit, args.as_json)
    if args.diagnostics:
        return _show_diagnostics(args.limit, args.as_json)
    if args.name:
        _, bare = catalog.split_name(args.name)
        found = lockfile.find_any(args.name)
        if found:
            # A skill records its source dir; rules/workflows record a source
            # file — either is a path git can log for.
            lock = found[1]
            tap_name = lock.get("tap", "local")
            rel = lock.get("source_dir") or lock.get("source_file") or "."
        else:
            entry = catalog.resolve_one(args.name)
            tap_name, rel = entry["tap"], entry["rel_dir"]
        if tap_name == "local":
            if args.as_json:
                print(json.dumps({"kind": "history", "name": bare,
                                  "tap": None, "commits": []}, indent=2))
                return 0
            out.info("no upstream history (imported locally)")
            return 0
        if builtin.is_builtin(tap_name):
            # boost's own tap is package data, not a clone: it has no git
            # history, and until something is installed from it it is not
            # registered at all, which the branch below would report as
            # "no longer tapped".
            if args.as_json:
                print(json.dumps({"kind": "history", "name": bare,
                                  "tap": tap_name, "commits": []}, indent=2))
                return 0
            out.info(builtin.no_history_note(bare))
            return 0
        # Only `local` is an import. Any other failure here is a recorded tap
        # that has since been untapped, and calling that a local import hid
        # the one fact the user needs (`changelog` already says it).
        try:
            tap = registry.get(tap_name)
        except BoostError:
            raise BoostError(
                "%s comes from tap %s, which is no longer tapped"
                % (bare, tap_name),
                hint="re-tap it with `boost tap`, or see `boost taps`") from None
        if not tap.is_cloned:
            raise BoostError("tap %s is not cloned" % tap.name,
                            hint="run `boost update %s`" % util.shell_arg(tap.name))
        if args.as_json:
            # `log_entries`, not a re-split of the display format: the columns
            # there are two-space separated and an author or subject may
            # contain that run.
            history: dict[str, object] = {
                "kind": "history", "name": bare, "tap": tap.name,
                "commits": gitutil.log_entries(tap.path, rel, args.limit)}
            # Only when true: a complete clone's payload stays as it was.
            if gitutil.is_shallow(tap.path):
                history["shallow"] = True
            print(json.dumps(history, indent=2))
            return 0
        lines = gitutil.log_for_path(tap.path, rel, args.limit)
        if lines:
            out.heading("%s — history in %s" % (bare, tap.name))
            for line in lines:
                out.info(line)
        else:
            out.info("no commits touch %s in %s" % (bare, tap.name))
        # As `changelog` ends: the cut a shallow clone's log stops at is not
        # listed, so a short log there may be missing everything before it.
        note = gitutil.unshallow_note(tap.path, len(lines), args.limit)
        for line in out.wrap(note, max(out.term_width() - 2, 20)):
            print(out.role("  " + line, "muted"))
        return 0
    events = journal.events(args.limit)
    if args.as_json:
        # Verbatim, which is the point: the prose listing drops the
        # `key=value` event fields `pulse --json` shows over the same journal,
        # and this is the command a consumer reaches for first.
        print(json.dumps({"kind": "activity", "events": events}, indent=2))
        return 0
    if not events:
        print(out.empty_state("no activity yet"))
        return 0
    out.heading("activity")
    action_roles = {"install": "success", "uninstall": "danger"}
    w_time = max(len(util.rel_time(e.get("ts", ""))) for e in events)
    w_user = max(len(e.get("user", "?")) for e in events)
    for e in events:
        action = e.get("action", "?")
        out.info(("%s  %s  %s %s" % (
            util.rel_time(e.get("ts", "")).ljust(w_time),
            e.get("user", "?").ljust(w_user),
            out.role(action, action_roles.get(action, "accent")),
            e.get("subject", ""))).rstrip())
    return 0


def cmd_home(argv):
    ap = cliparse.parser(prog="boost home",
                                 description="Open an item's GitHub page in the browser")
    ap.add_argument("name", type=util.nonempty_str, help="skill, rule or workflow, installed or in a "
                                 "tap")
    ap.add_argument("--print", dest="print_only", action="store_true",
                    help="print the URL without opening a browser")
    args = ap.parse_args(argv)
    # Lock first: the catalog guesses by name, the lock knows the copy that
    # was installed. A rule or workflow is linked to its own file.
    _bare, kind, tap_name, rel = store.upstream_source(args.name)
    if builtin.is_builtin(tap_name):
        # No web page of its own: it ships in boost's package data, so that
        # file is its home. The registry lookup below printed the bare
        # relative path (unregistered, read as a local import) or the
        # sentinel URL glued to it (`builtin:boost/boost-first.mdc`).
        shipped = builtin.shipped_path(rel)
        out.info(_tilde(shipped) if shipped is not None else rel)
        return 0
    try:
        tap = registry.get(tap_name)
    except BoostError:
        lock = store.resolve_lock_entry(args.name)[2]
        home = str((lock or {}).get("source_url") or "")
        if not home and tap_name == "local":
            out.info(_tilde(rel))   # local import — only a path to show
            return 0
        if not home:
            # A tap since untapped: its recorded URL or directory, or an
            # error saying it is gone -- never `rel` alone, a path relative
            # to nothing.
            home = registry.untapped_home(_bare, lock or {}, kind, rel)
            if not home.startswith(("http://", "https://")):
                out.info(_tilde(home))
                return 0
        # A URL import's repo, or an untapped tap's page.
        out.info(home)
        if (home.startswith(("http://", "https://")) and not args.print_only
                and sys.stdout.isatty()):
            webbrowser.open(home)
        return 0
    page = registry.web_url(tap.url)
    if page is None:
        if not registry.is_url(tap.url):
            # A local tap: the directory it was tapped from.
            out.info(_tilde(Path(tap.url) if rel == "." else Path(tap.url) / rel))
            return 0
        # SSH to a host with no page boost can name (an ssh-config alias, a
        # self-hosted forge). Read as a path, the URL printed as
        # `ssh:/host/o/r.git/skills/x` — neither a URL nor a file. The
        # clone is the nearest copy, but a sparse one: it holds the item's
        # Markdown, not the scripts/ or assets/ beside it until an install
        # fetches them.
        out.info(_tilde(tap.path if rel == "." else tap.path / rel))
        # The path is the answer and the note is chrome: on stdout the note
        # made `boost home X --print` two lines for one answer.
        out.info(out.role("no web page known for %s" % tap.url, "muted",
                          stream=sys.stderr), stream=sys.stderr)
        return 0
    # GitHub serves a directory under /tree/ and a file under /blob/.
    view = "tree" if kind == "skill" else "blob"
    url = page + ("" if rel == "." else "/%s/HEAD/%s" % (view, rel))
    out.info(url)
    if not args.print_only and sys.stdout.isatty():
        webbrowser.open(url)
    return 0


def _skill_dir_for_deps(name: str, kind: str, cat: dict | None):
    """Best-effort on-disk skill directory for reading a bundled ``.mcp.json``
    sidecar — the installed store copy preferred, a materialized tap source
    otherwise. ``None`` when neither resolves (not a skill, or unknown
    everywhere) — an MCP declaration is a skill-only concept.

    ``kind`` and ``cat`` are what :func:`_resolve_text` just answered for the
    same name, so this describes the copy whose text was read: the row a
    ``--path`` or ``tap:`` qualifier picked, never a fresh bare-name lookup
    that dropped both. The store is asked only about a skill the lock holds —
    a workflow (`git/pr-review`) has no store dir, and the store's safe-name
    guard, which stays, refused it before install.
    """
    if kind != "skill":
        return None
    if cat is None:
        # Text served from an installed copy: its store dir, when the user
        # lock holds it; else (a project-only install) the tap's.
        bare = catalog.split_name(name)[1]
        if lockfile.get_skill(bare) is not None:
            sdir = store.skill_store_dir(bare)
            if sdir.is_dir():
                return sdir
        try:
            cat = catalog.resolve_one(name)
        except BoostError:
            return None
    try:
        return store.source_dir_for(cat)
    except BoostError:
        return None


def _mcp_requirement_rows(skill_dir) -> list[dict]:
    """Declared MCP servers a skill needs -> ``{name, registrable}`` rows.

    ``registrable`` is whether boost has an actual runnable spec for the
    server (a bundled ``.mcp.json`` command) — a name-only frontmatter
    declaration never is, since boost will not invent a launch command on an
    author's behalf (:func:`mcpdecl.registrable`). This is the fact
    ``requires: mcp <name> (not registered)`` reports: not a live check
    against any host's actual configuration (boost has no generic reader for
    that), only whether boost itself could wire the server up.
    """
    if skill_dir is None:
        return []
    declared = store.declared_mcp_servers(skill_dir)
    if not declared:
        return []
    registrable = {r["name"] for r in mcpdecl.registrable(declared)}
    return [{"name": r["name"], "registrable": r["name"] in registrable}
            for r in declared]


def cmd_deps(argv):
    ap = cliparse.parser(prog="boost deps",
                                 description="Show dependency & conflict relationships")
    ap.add_argument("name", type=util.nonempty_str, nargs="?", help="skill to inspect (default: check all installed)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    _add_path_flag(ap, "inspect")
    args = ap.parse_args(argv)
    if args.path and not args.name:
        ap.error("--path picks a copy of NAME; pass the name too")
    if args.name:
        args.name = installplan.normalize_spec(args.name)
    # `requires:`/`conflicts:` name an installed item, not a kind — a
    # requirement met by an installed rule or workflow is met, and denying it
    # ("✗ not installed" while `boost list` shows it) was the section-blind lie.
    # The repo's own lock counts too: a requirement installed `--local` beside
    # its dependent is met, and the old hint to `boost install` it again would
    # have added a second, user-scope copy.
    pbase, project = integrity.project_skills()
    # Tap aware, and deliberately not copied into a plain set: `requires:
    # [alpha:base]` is met by `base` installed from alpha, which a set of bare
    # names never answered — the row read "✗ not installed" forever.
    have = prereq.installed_set(pbase)

    if args.name:
        text, kind, lock, cat = _resolve_text(args.name, args.path)
        meta = frontmatter.parse(text)[0]
        requires = deps.requirement_names(meta)
        conflicts = deps.conflict_names(meta)
        own_tap = str((lock or {}).get("tap") or (cat or {}).get("tap") or "")
        # What to hand `boost install` for each unmet name: resolved the way
        # install resolves it (same tap first), qualified when ambiguous — a
        # bare `newdep` two taps ship is a hint that fails.
        specs: dict[str, str] = {}
        req_rows = []
        for req in requires:
            dep = installplan.pick_dependency(req, own_tap)
            specs.setdefault(req, installplan.dependency_label(dep)
                             if dep is not None else req)
            dep_tap = str(dep["tap"]) if dep is not None else None
            subs = deps.requirement_names(
                _skill_meta(req, project, pbase, own_tap) or {})
            for sub in subs:
                specs.setdefault(sub, installplan.install_spec(sub, dep_tap))
            req_rows.append(deps.requirement_row(req, have, subs))
        conflict_rows = [deps.conflict_row(c, have) for c in conflicts]
        mcp_rows = _mcp_requirement_rows(
            _skill_dir_for_deps(args.name, kind, cat))
        # A transitively unmet requirement used to print a "✗ not installed"
        # line the exit code never counted — `has_unmet` walks the same
        # nesting the renderer does, so the two can never disagree again.
        problems = deps.has_unmet(req_rows) or deps.active_conflicts(conflict_rows)
        if args.json:
            print(json.dumps({
                "name": args.name,
                "requires": req_rows,
                "mcp": mcp_rows,
                "conflicts": conflict_rows,
            }, indent=2))
            return 1 if problems else 0
        out.info(out.c(args.name, out.BOLD))
        if not requires and not mcp_rows:
            out.info("  requires: " + out.role("(none)", "muted"))
        for row in req_rows:
            out.info("  requires: %s %s" % (row["name"], _mark(row["installed"])))
            for sub in row["requires"]:
                out.info("      ↳ %s %s" % (sub["name"], _mark(sub["installed"])))
        for r in mcp_rows:
            note = "" if r["registrable"] else out.role(" (not registered)", "muted")
            out.info("  requires: mcp %s%s" % (r["name"], note))
        if not conflicts:
            out.info("  conflicts: " + out.role("(none)", "muted"))
        for row in conflict_rows:
            state = (out.role("✗ installed (conflict!)", "danger") if row["installed"]
                     else out.role("not installed", "muted"))
            out.info("  conflicts: %s %s" % (row["name"], state))
        if problems:
            missing = deps.unmet_names(req_rows)
            if missing:
                out.warn(_install_hint(specs.get(n, n) for n in missing))
        return 1 if problems else 0

    unmet: list[dict] = []
    pairs: list[dict] = []
    seen: set = set()
    # Every kind, as `deps NAME` accepts: walking `lockfile.installed()` alone
    # gave a clean bill of health (rc 0) over an installed workflow whose own
    # `deps NAME` reported an unmet requirement (rc 1).
    walk = _deps_walk(project)
    names = sorted(walk)
    hint_specs: list[str] = []
    for name in names:
        kind, entry = walk[name]
        meta = _item_meta(name, kind, project, pbase)
        tap = str(entry.get("tap") or "")
        for req in deps.requirement_names(meta):
            if req not in have:
                unmet.append({"skill": name,
                              "requires": deps.requirement_row(req, have)})
                hint_specs.append(installplan.install_spec(req, tap))
        for c_name in deps.conflict_names(meta):
            if c_name in have:
                key = tuple(sorted((name, c_name)))
                if key not in seen:
                    seen.add(key)
                    pairs.append({"a": key[0], "b": key[1]})
    if args.json:
        print(json.dumps({"unmet": unmet, "conflicts": pairs}, indent=2))
        return 1 if unmet or pairs else 0
    if not names:
        print(out.empty_state("no skills installed",
                              hint="boost install <skill> to start"))
        return 0
    for u in unmet:
        out.info("%s requires %s %s"
                 % (out.c(u["skill"], out.BOLD), u["requires"]["name"],
                    _mark(u["requires"]["installed"])))
    for pair in pairs:
        out.info("%s %s %s" % (out.c(pair["a"], out.BOLD),
                               out.role("conflicts with", "danger"), out.c(pair["b"], out.BOLD)))
    if not unmet and not pairs:
        noun = ("skill" if all(walk[n][0] == "skill" for n in names)
                else "item")
        out.ok("no unmet requirements or conflicts across %d %s%s"
               % (len(names), noun, "" if len(names) == 1 else "s"))
        return 0
    if unmet:
        out.warn(_install_hint(hint_specs))
    return 1


def _split_at_double_dash(argv: list[str]) -> tuple[list[str], list[str]]:
    """``(before, after)`` around the first ``--`` in ``argv``.

    ``after`` holds every token past the separator verbatim, ``--x`` included;
    the separator itself is in neither half.
    """
    if "--" not in argv:
        return argv.copy(), []
    i = argv.index("--")
    return argv[:i], argv[i + 1:]


def cmd_tag(argv):
    ap = cliparse.parser(prog="boost tag",
                                 description="Custom labels for organizing skills")
    ap.add_argument("--list", dest="list_all", action="store_true",
                    help="show every tag and the skills carrying it")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("name", type=util.nonempty_str, nargs="?", help="installed skill")
    ap.add_argument("mods", type=util.nonempty_str, nargs="*", help="+tag to add, -tag to remove")
    # A `-tag` removal looks like an option to argparse, which forced the old
    # parse_known_args + argv re-walk. Instead split the literal option strings
    # from operands ourselves: the skill name and its +tag/-tag operands keep
    # their exact argv order with no re-walk, so `-x +x` still nets differently
    # from `+x -x`.
    flag_strings = {"--list", "--json", "-h", "--help"}
    # Everything after the first `--` is an operand, the POSIX convention
    # argparse itself follows: `tag NAME -- --zz` used to drop `--zz` (and
    # the `--`) as if neither were there and exit 0 having done nothing.
    head, tail = _split_at_double_dash(argv)
    flags = [t for t in head if t in flag_strings]
    # A long option this command does not know must not silently fall through
    # as an operand: `tag brainstorming --verbose` used to read as removing
    # the tag `-verbose`, and `tag --verbose` as `--verbose is not installed`
    # — every sibling command instead rejects an unrecognized `--flag` with
    # exit 2. Handing the untouched argv to argparse here raises that same
    # "unrecognized arguments" error rather than the misleading ones above.
    unknown_long = [t for t in head if t.startswith("--") and t not in flag_strings]
    if unknown_long:
        ap.parse_args(head)
    operands = [t for t in head if t not in flag_strings and not t.startswith("--")]
    operands += tail
    args = ap.parse_args(flags)
    args.name = operands[0] if operands else None
    if args.name is not None and not args.name.strip():
        # The operands bypass argparse, so `type=util.nonempty_str` on `name`
        # never runs; this is the same refusal, worded the same way.
        ap.error("argument name: must not be empty")
    mods = operands[1:]
    if not args.list_all and not mods and integrity.listing_word(args.name):
        # `tag list` is `tag --list`, as `config list` is a listing; with
        # mods it is a skill called list, and one installed keeps its name.
        args.name, args.list_all = None, True

    if args.list_all:
        if args.name:
            # `tag brainstorming --list` used to silently drop the skill name
            # and list every tag on every skill instead.
            raise BoostError("--list does not take a skill name",
                            hint="`boost tag --list` shows every tag; drop %r"
                                 % args.name)
        mapping: dict[str, list[str]] = {}
        for name, e in sorted(lockfile.installed().items()):
            for t in e.get("tags") or []:
                mapping.setdefault(t, []).append(name)
        if args.json:
            print(json.dumps(mapping, indent=2, sort_keys=True))
            return 0
        if not mapping:
            print(out.empty_state("no tags yet",
                                  hint="boost tag <skill> +mytag"))
            return 0
        out.table([("#" + t, ", ".join(mapping[t])) for t in sorted(mapping)],
                  headers=("TAG", "SKILLS"), whole=("TAG",))  # `list --tag`
        return 0

    if not args.name:
        ap.error("skill name required",
                 hint="`boost tag NAME +tag -tag`, or `boost tag --list`")
    # `args.name` may be tap-qualified (`owner/repo:skill`); resolve to the
    # bare name the lock keys on, honoring the qualifier against the
    # installed tap rather than rejecting the string as an invalid skill name.
    name, kind, entry = store.resolve_lock_entry(args.name)
    if entry is None:
        # Tags are a personal label in the user lock; the project lock is a
        # committed file every teammate shares, so it carries none.
        integrity.refuse_project_only(args.name, "boost tag")
        raise BoostError("%s is not installed" % args.name,
                        hint="see what is with `boost list`")
    if kind != "skill":
        raise BoostError(
            "%s is a %s — boost tag applies to skills"
            % (args.name, kind),
            hint="tags are a skill-only label; rules and workflows are "
                 "governed by pin / quarantine / verify")
    # The mods apply to the row as it is under the lock, not to `entry`:
    # two `boost tag` runs overlapping each wrote back the tags they had
    # read, so one's new tag replaced the other's.
    result: dict[str, list[str]] = {}

    def retag(row: dict) -> bool:
        result["tags"], changed = lockfile.apply_tag_mods(row.get("tags") or [], mods)
        if changed:
            row["tags"] = result["tags"]
        return changed

    changed = lockfile.update_skill(name, retag)
    if "tags" not in result:
        raise BoostError("%s was uninstalled while tagging it" % args.name,
                         hint="see what is with `boost list`")
    tags = result["tags"]
    if changed:
        journal.log("tag", name, tags=tags)
    if args.json:
        print(json.dumps({"name": name, "tags": tags}, indent=2))
        return 0
    shown = " ".join(out.role("#" + t, "accent") for t in tags) or out.role("(no tags)", "muted")
    (out.ok if changed else out.info)("%s  %s" % (name, shown))
    return 0
