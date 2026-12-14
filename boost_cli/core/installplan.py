# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""What an install means beyond the item named: its look-alikes, its
``requires:`` closure, and the prerequisites it declares but boost will not
install.

Every line here is a plain string, so two surfaces print the same words.
``boost install`` (``commands/pkg``) and the MCP ``boost_install`` tool used
to hold two separate opinions about what installing a name does: the CLI
pulled in ``requires:`` dependencies and warned about a typosquat, while the
MCP path, where an agent picks and installs with nobody watching a terminal,
did neither. Keeping the logic in ``core`` and the presentation in the
callers is what stops that drifting again.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from typing import NamedTuple

from ..errors import BoostError
from . import (
    catalog,
    deps,
    lockfile,
    prereq,
    projectlock,
    registry,
    resolve,
    scopes,
    store,
    typosquat,
    util,
)


def _plural(n: int, word: str) -> str:
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def confusion_lines(entries: list[dict]) -> list[str]:
    """One warning per look-alike from a *different* tap (core.typosquat).

    Quiet by default: it only speaks up when a near-identical name resolves to
    another owner, which is exactly the fat-finger-into-a-look-alike case. An
    empty request never touches the catalog.
    """
    if not entries:
        return []
    corpus = catalog.all_entries()
    # One target scans the catalogue once (~60 ms at 63k entries), which is
    # cheaper than indexing it (~0.5 s); from two on, index once and look up.
    index = typosquat.build_index(corpus) if len(entries) > 1 else None
    return ["%s (%s) closely resembles %s (%s) — double-check you meant this "
            "one" % (e["name"], e["tap"], other["name"], other["tap"])
            for e in entries
            for other in typosquat.find_confusions(e, corpus,
                                                   index=index)[:3]]


def rel_list(meta: dict, key: str) -> list[str]:
    """A skill's `requires:`/`conflicts:` frontmatter as a clean name list."""
    val = meta.get(key)
    if val in (None, "", False) or isinstance(val, dict):
        return []
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    return [s.strip() for s in str(val).split(",") if s.strip()]


def skill_relations(name: str, key: str) -> list[str]:
    """`requires:`/`conflicts:` for a skill by name, from its catalog entry.

    ``requires:`` goes through :func:`deps.requirement_names`, the same
    filter ``boost deps`` applies, so the two cannot disagree about what a
    requirement *is*. Without it this path still fed prose and package
    coordinates to the resolver: `requires: ["gh (GitHub CLI)", "python3"]`
    printed "required skill 'gh (GitHub CLI)' is in no tap — skipped" while
    `boost deps` on the same skill, post-filter, listed nothing. A qualified
    `tap:name` survives the filter verbatim, because this feeds
    ``catalog.find``.
    """
    matches = catalog.find(name)
    if not matches:
        return []
    return entry_relations(matches[0], key)


def entry_relations(entry: dict, key: str) -> list[str]:
    """`requires:`/`conflicts:` read off one catalog entry's own frontmatter.

    Keyed by entry rather than by name because a name is not an item: with
    `jira-integration` in two taps, ``install beta:jira-integration`` planned
    alpha's `requires:` (the first ``find`` row) and skipped beta's.
    """
    meta = entry.get("meta") or {}
    if key == "requires":
        return deps.requirement_names(meta)
    return rel_list(meta, key)


def pick_dependency(token: str, declaring_tap: str | None = None
                    ) -> dict | None:
    """The catalog entry a ``requires:`` token names, or ``None``.

    **Same tap first**, as :func:`deps.unmet_prerequisites` already resolves
    for the prerequisite line: a bare ``newdep`` declared by a skill in
    ``alpha`` is alpha's ``newdep`` when alpha ships exactly one, even if
    ``beta`` ships another. Without that the resolver announced "pulling in
    newdep", skipped it as ambiguous, and the prerequisite line a few lines
    below named ``alpha:newdep`` — the same output disagreeing with itself.
    Two differing copies inside the declaring tap stay unresolved, as they do
    there. Otherwise the token goes to :func:`catalog.resolve_one`, which
    honours a ``tap:`` qualifier and refuses a cross-tap guess.
    """
    if declaring_tap:
        own = catalog.distinct_candidates(
            catalog.find(token, tap=declaring_tap))
        if len(own) == 1:
            return own[0]
        if own:
            return None
    try:
        return catalog.resolve_one(token)
    except BoostError:
        return None


def dependency_label(entry: dict) -> str:
    """How to name ``entry`` in a line the user may copy into `boost install`.

    Bare when the name is unambiguous, ``tap:name`` when several taps ship
    distinct copies — the bare name would be refused there.
    """
    name = str(entry.get("name") or "")
    cands = catalog.distinct_candidates(catalog.find(name))
    if len({e.get("tap") for e in cands}) > 1:
        return "%s:%s" % (entry.get("tap"), name)
    return name


def install_spec(token: str, declaring_tap: str | None = None) -> str:
    """A ``boost install`` argument that installs what ``token`` requires.

    :func:`pick_dependency` then :func:`dependency_label`, falling back to the
    token as written when nothing resolves (the command then fails with the
    resolver's own explanation rather than a different one).
    """
    entry = pick_dependency(token, declaring_tap)
    return dependency_label(entry) if entry is not None else token


def expand_dependencies(entries: list[dict], pbase=None, *,
                        also_installed: Iterable[str] = (),
                        ) -> tuple[list[dict], resolve.Resolution]:
    """Grow the requested entries into their full `requires:` closure.

    Returns ``(ordered_entries, resolution)`` — the entries to install in
    dependency-first order (roots plus any pulled-in dependencies that are not
    already installed), and the :class:`resolve.Resolution` carrying what was
    added, any advisory conflicts, and unresolved (dangling) requirements.
    ``resolution.added`` names only entries in ``ordered_entries``, labelled
    by :func:`dependency_label`, so "pulling in" never names an item the plan
    then skips.

    ``pbase`` is the project a ``--local`` install targets. Its lock counts as
    installed too: without it, ``install --local needy`` re-planned a ``helper``
    already in the repo, the forced-off reinstall refused it, and the command
    exited 1 over a requirement that was met. ``also_installed`` names items
    to treat as present that the lock does not hold yet.
    """
    # All three lock sections, not just skills: a rule or workflow already
    # installed under a required name must not be re-added to the plan. Tap
    # aware, so a met `requires: [alpha:base]` is not re-planned.
    installed = prereq.installed_set(pbase, also=also_installed)
    # One entry per token in the plan — the roots as the caller chose them, a
    # dependency as `pick_dependency` picks it — and every relation is read
    # off that entry, so the item whose `requires:` was walked is the item
    # that gets installed.
    picked: dict[str, dict | None] = {e["name"]: e for e in entries}
    # The tap of the first entry that declared each token: the resolver asks
    # for a parent's requirements before it visits them, so this is set by the
    # time `entry_for` needs it.
    declared_in: dict[str, str] = {}

    def entry_for(name: str) -> dict | None:
        if name not in picked:
            picked[name] = pick_dependency(name, declared_in.get(name))
        return picked[name]

    def relations(name: str, key: str) -> list[str]:
        entry = entry_for(name)
        if entry is None:
            return []
        found = entry_relations(entry, key)
        if key == "requires":
            for dep in found:
                declared_in.setdefault(dep, str(entry.get("tap") or ""))
        return found

    held: dict[str, list[str]] | None = None
    rowed: set[str] = set()

    def installed_conflicts(name: str) -> list[str]:
        """An installed item's `conflicts:`, off the copy its lock row names.

        Not through `entry_for`: `resolve_one` refuses a name two taps ship,
        which silenced the warning, and for a name in no tap (a local skill)
        scores the whole catalogue for a hint nobody sees — per installed
        item, on every install. The exception is a name with no lock row,
        which only ``also_installed`` adds: a dry run's earlier "would
        install" has no row to read, and returning nothing for it kept the
        dry run quiet about a conflict the real run warns about.
        """
        nonlocal held
        if held is None:
            held = {}
            corpus = catalog.all_entries()
            sections = [lockfile.all_installed()]
            if pbase is not None:
                sections.append({"skill": projectlock.installed(pbase)})
            for section in sections:
                for rows in section.values():
                    rowed.update(rows)
                for (_kind, n), e in prereq.installed_entries(
                        section, corpus).items():
                    held.setdefault(n, []).extend(
                        entry_relations(e, "conflicts"))
        if name not in rowed:
            return relations(name, "conflicts")
        return held.get(name, [])

    res = resolve.resolve(
        [e["name"] for e in entries],
        lambda n: relations(n, "requires"),
        # Everything the plan holds has been picked by the time conflicts
        # are read; any other name the resolver asks about is installed.
        lambda n: (relations(n, "conflicts") if n in picked
                   else installed_conflicts(n)),
        installed=installed,
        # Installed counts as known: a met requirement whose tap has since
        # been removed is met, not "in no tap".
        known=lambda n: n in installed or entry_for(n) is not None,
    )
    ordered: list[dict] = []
    seen: set[tuple] = set()
    for name in res.order:
        entry = entry_for(name)
        # `base` (a root) and `alpha:base` (a dependency) are two tokens and
        # one item: install it once.
        if entry is not None and _item_key(entry) not in seen:
            seen.add(_item_key(entry))
            ordered.append(entry)
    roots = {_item_key(e) for e in entries}
    res.added = [dependency_label(e) for e in ordered
                 if _item_key(e) not in roots]
    return ordered, res


def _item_key(entry: dict) -> tuple:
    """Which catalogued file an entry is — two lookups can return two dicts."""
    return (entry.get("tap"), entry.get("name"), entry.get("skill_md"))


def missing_dependencies(entries: list[dict], pbase=None, *,
                         also_installed: Iterable[str] = (),
                         ) -> tuple[list[dict], resolve.Resolution]:
    """Only the dependencies :func:`expand_dependencies` would add.

    For a caller that installs ``entries`` itself (``boost update`` after an
    upgrade, a Boostfile line, the browse TUI) and needs the rest of the
    closure, in install order, without the roots it already handles.
    """
    ordered, res = expand_dependencies(entries, pbase,
                                       also_installed=also_installed)
    roots = {_item_key(e) for e in entries}
    return [e for e in ordered if _item_key(e) not in roots], res


def added_line(res: resolve.Resolution) -> str | None:
    """The line naming dependencies pulled in on the caller's behalf."""
    if not res.added:
        return None
    n = len(res.added)
    return ("pulling in %d %s required by your selection: %s"
            % (n, "dependency" if n == 1 else "dependencies",
               ", ".join(res.added)))


def dependency_warnings(res: resolve.Resolution) -> list[str]:
    """Warnings for requirements left out of the plan, then declared clashes."""
    lines: list[str] = []
    for name in res.unresolved:
        # "in no tap" is only true when the catalog has no row for it.
        # `expand_dependencies` also lands here when `resolve_one` refuses a
        # name *several* taps carry, and calling that absent contradicted the
        # prerequisite line printed a few lines below, which names a tap and
        # gives a command that works. 77% of the ambiguous values in the
        # census resolve this way, so the contradiction was the common case,
        # not the corner.
        cands = catalog.distinct_candidates(catalog.find(name))
        if not cands:
            lines.append("required skill %r is in no tap — skipped (install it "
                         "manually or `boost tap` its source)" % name)
            continue
        taps = sorted({str(e.get("tap") or "") for e in cands})
        # Only offer `tap:name` when that would actually disambiguate: one tap
        # vendoring the same name twice is ambiguous too, and there `tap:name`
        # is as unresolvable as the bare name.
        fix = ("name one of %s" % ", ".join("%s:%s" % (t, name) for t in taps)
               if len(taps) == len(cands)
               else "`boost search %s` and install the one you want" % name)
        lines.append("required skill %r matches %d catalog entries — skipped "
                     "(%s)" % (name, len(cands), fix))
    lines.extend("%s declares a conflict with %s (also present)" % pair
                 for pair in res.conflicts)
    return lines


class InstallPlan(NamedTuple):
    """What installing ``roots`` means, before anything is written.

    ``entries`` is the dependency-first install order; the rest are the words
    every front end says about it, in the order ``boost install`` says them.
    """
    entries: list[dict]
    confusions: list[str]
    added: str | None
    dep_warnings: list[str]

    def notes(self) -> list[tuple[str, str]]:
        """``(role, text)`` pairs — ``warn`` or ``info`` — in print order, for
        a surface that renders them itself (the browse pane, an MCP reply)."""
        return ([("warn", line) for line in self.confusions]
                + ([("info", self.added)] if self.added else [])
                + [("warn", line) for line in self.dep_warnings])


def plan(roots: list[dict], *, pbase=None, deps: bool = True) -> InstallPlan:
    """The one install plan: look-alike warnings, then the ``requires:``
    closure (unless ``deps`` is off), then what the closure left out.

    ``boost install``, the MCP ``boost_install`` tool and the browse TUI all
    call this. The TUI used to call ``store.install`` on the highlighted row
    alone, so a skill whose `requires:` the CLI pulled in installed without
    its prerequisite, and no look-alike warning was ever shown.
    """
    confusions = confusion_lines(roots)
    if not deps or not roots:
        return InstallPlan(roots.copy(), confusions, None, [])
    entries, res = expand_dependencies(roots, pbase=pbase)
    return InstallPlan(entries, confusions, added_line(res),
                       dependency_warnings(res))


def prerequisite_lines(entries: list[dict], *, pbase=None,
                       would: bool = False) -> tuple[list[str], str | None]:
    """``(warnings, hint)`` for the prerequisites an install declares.

    Advisory and after the fact: the ``requires:`` closure is installed for
    you, and everything the wider spellings declare — ``skills:``,
    ``dependencies:``, ``prerequisites:``, … — is reported instead. See
    :mod:`boost_cli.core.prereq` for why reporting rather than installing is
    the answer.

    ``pbase`` is the project base for a ``--local`` install, so a sibling
    installed into *this repo* counts as present.
    """
    try:
        rows = prereq.for_entries(entries, pbase=pbase)
    except BoostError:
        # A missing or unreadable catalog must not fail an install that has
        # already happened; the prerequisite line is advice, not a step.
        return [], None
    if not rows:
        return [], None
    warnings = ["%s declares %s boost cannot see installed: %s"
                % (row.name, _plural(len(row.unmet), "prerequisite"),
                   ", ".join("%s (%s)" % (m.name, m.tap) for m in row.unmet))
                for row in rows]
    hint = (("would meet them with: %s" if would else "meet them with: %s")
            % prereq.install_hint(rows))
    return warnings, hint


class TapExpansion(NamedTuple):
    """What ``boost install <tap>`` means: every skill the tap ships, split
    into the ones an install will write and the ones it will not.

    ``entries`` are catalog rows ready for :func:`plan`, sorted by name;
    ``installed`` are names already installed from this tap (not a failure —
    re-running the command after the tap grows installs only what is new);
    ``skipped`` are ``(name, reason)`` for a skill the run would refuse;
    ``other_kinds`` counts the rules and workflows the tap also ships, which
    a tap install leaves out — a rule edits a context file the user reads
    every session, so it is installed by name or not at all.
    """
    tap: str
    entries: list[dict]
    installed: list[str]
    skipped: list[tuple[str, str]]
    other_kinds: dict[str, int]


def tap_target(name: str) -> registry.Tap | None:
    """The tap an install NAME names, or None when it names an item.

    An item always wins: a namespaced workflow is spelled ``frontend/test``,
    which is also the shape of a tap name, and what installed before must
    install the same way after. A ``tap:skill`` qualifier is never a tap.
    Only a configured tap's whole name counts (:func:`registry.named`).
    """
    if ":" in name or catalog.find(name):
        return None
    return registry.named(name)


_REPO_SHAPE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


#: ``owner/repo@skill``: the spelling `npx skills add` takes. GitHub's own
#: owner and repo grammar on the left, an item name on the right.
_NPX_SPEC = re.compile(r"([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+)@"
                       r"([A-Za-z0-9][A-Za-z0-9._-]*)")


def normalize_spec(name: str) -> str:
    """``owner/repo@skill`` -> ``owner/repo:skill``; anything else unchanged.

    The vercel-labs/skills CLI and the skills.sh pages write an install as
    ``owner/repo@skill``, so that is what gets pasted. boost's grammar is
    ``tap:skill``. Only a whole match converts: an ``@`` elsewhere (a scoped
    npm-like name, an email) is left for the resolver to refuse as before.
    """
    m = _NPX_SPEC.fullmatch(name)
    return "%s:%s" % (m.group(1), m.group(2)) if m else name


def untapped_repo(name: str) -> str | None:
    """The ``owner/repo`` an ``owner/repo:skill`` names when it is not tapped.

    None for an unqualified name, a qualifier that is not repo-shaped, or one
    a configured tap already answers to (any of :func:`catalog.tap_matches`'
    tiers, so ``Owner/Repo`` and a bare repo tail count as tapped). Only the
    qualified form is offered a tap: ``owner/repo:skill`` can only mean a
    repository, where a bare ``owner/repo`` is also how a namespaced workflow
    is spelled, so that one keeps :func:`untapped_hint`.
    """
    qualifier, bare = catalog.split_name(name)
    if qualifier is None or not bare or not _REPO_SHAPE.fullmatch(qualifier) \
            or qualifier.split("/")[0] in (".", ".."):
        return None
    if any(catalog.tap_matches(t.name, qualifier)
           for t in registry.list_taps()):
        return None
    return qualifier


def untapped_hint(name: str) -> str | None:
    """What to do about a NAME shaped like ``owner/repo`` that nothing knows.

    None unless ``name`` is neither an item nor a configured tap: the person
    typing `boost install obra/superpowers` before tapping it most likely
    means the repository, and "no skill named" alone does not say that the
    tap is the missing step. Worded as a condition, because a mistyped
    namespaced workflow (`frontend/tset`) has the same shape.
    """
    if (not _REPO_SHAPE.fullmatch(name) or name.split("/")[0] in (".", "..")
            or catalog.find(name) or registry.named(name) is not None):
        return None
    return ("if %s is a repository, `boost tap %s` first — then `boost "
            "install %s` lists its skills and asks before installing them"
            % (name, util.shell_arg(name), util.shell_arg(name)))


def _skill_lock(scope: str, base) -> dict:
    """The skills an install at ``scope`` adds to, read once.

    A project install with no base has no lock to read; every skill in it is
    refused by :func:`store.check_existing` anyway.
    """
    if scope == scopes.SCOPE_PROJECT:
        return projectlock.installed(base) if base is not None else {}
    return lockfile.installed()


def _refusal(entry: dict, counted: dict, *, force: bool, scope: str,
             base) -> str | None:
    """Why the run would refuse ``entry``, or None.

    :func:`store.check_existing`'s refusal, then the install policy weighed
    against ``counted`` — the lock *plus* every skill this install has
    already taken. Weighing each skill against the lock alone passed all of
    them under ``max_skills: 2`` and refused three after the user agreed.
    Then :func:`store.capability_refusal`: the run refused a skill that
    declares a denied capability midway through a list the user agreed to.
    """
    try:
        store.check_existing(entry, force=force, scope=scope, base=base)
    except BoostError as err:
        return err.message
    return (store.policy_refusal(entry, counted)
            or store.capability_refusal(entry))


def expand_tap(tap: registry.Tap, *, force: bool = False,
               scope: str = scopes.SCOPE_USER, base=None) -> TapExpansion:
    """Every skill ``tap`` ships, classified the way the install would.

    One row per name. A registry that vendors a skill per agent ships the
    same name several times, and the copies that render identically are one
    skill (:func:`catalog.distinct_candidates`, the collapse ``resolve_one``
    makes); copies that differ are skipped with the paths to choose from,
    since nobody can answer a per-name prompt for a whole tap.

    The refusals are the run's own (:func:`_refusal`), asked up front so the
    list a user confirms is the list that installs. A skill already installed
    from this tap is reported apart from those refusals: it is the expected
    state on a second run, and calling it a failure would make that run
    exit 1.
    """
    rows = [e for e in catalog.all_entries() if e.get("tap") == tap.name]
    by_kind: dict[str, dict[str, list[dict]]] = {}
    for e in rows:
        kind = str(e.get("kind") or "skill")
        by_kind.setdefault(kind, {}).setdefault(str(e["name"]), []).append(e)
    held = _skill_lock(scope, base)
    counted = held.copy()
    entries: list[dict] = []
    installed: list[str] = []
    skipped: list[tuple[str, str]] = []
    for name, copies in sorted(by_kind.get("skill", {}).items()):
        cands = catalog.distinct_candidates(copies)
        if len(cands) != 1:
            skipped.append((name, "ships %d different copies (%s) — pick one "
                            "with `boost install %s --path <dir>`"
                            % (len(cands), ", ".join(sorted(
                                str(c.get("rel_dir", "?")) for c in cands)),
                               util.shell_arg("%s:%s" % (tap.name, name)))))
            continue
        entry = cands[0]
        mine = held.get(name)
        if mine and not force and str(mine.get("tap") or "") == tap.name:
            installed.append(name)
            continue
        why = _refusal(entry, counted, force=force, scope=scope, base=base)
        if why:
            skipped.append((name, why))
            continue
        counted[name] = entry
        entries.append(entry)
    return TapExpansion(tap.name, entries, installed, skipped,
                        {k: len(v) for k, v in sorted(by_kind.items())
                         if k != "skill"})


def _is_skill(entry: dict) -> bool:
    return (entry.get("kind") or "skill") == "skill"


def _owners(entries: list[dict], keep_keys: set) -> dict[str, str]:
    """Skill name -> tap, for the entries the user named one by one."""
    owner: dict[str, str] = {}
    for e in entries:
        if _item_key(e) in keep_keys and _is_skill(e):
            owner.setdefault(str(e["name"]), str(e.get("tap") or ""))
    return owner


def _clash(owner: dict[str, str], entry: dict) -> str | None:
    """Why ``entry`` cannot join an install that already took its name."""
    name, tap = str(entry["name"]), str(entry.get("tap") or "")
    first = owner.get(name)
    if first is None or first == tap:
        return None
    return ("%s's copy is already part of this install — `boost install %s "
            "--force` afterwards takes this one instead"
            % (first, util.shell_arg("%s:%s" % (tap, name))))


def claim_names(entries: list[dict], *, keep: Iterable[dict] = ()
                ) -> tuple[list[dict], list[tuple[str, str]]]:
    """One tap per skill name, settled before :func:`plan` sees the list.

    Two taps named on one command line can ship the same name, and the store
    holds one skill per name. ``plan`` keys its closure by name, so it kept
    whichever copy came *last* and dropped the other without a word — the
    listing promised both. The first claim wins instead, in the order the
    taps were named, and the loser is reported. ``keep`` (the items named one
    by one) claim their names before any tap does.
    """
    keep_keys = {_item_key(e) for e in keep}
    owner = _owners(entries, keep_keys)
    kept: list[dict] = []
    skipped: list[tuple[str, str]] = []
    for e in entries:
        if _item_key(e) in keep_keys or not _is_skill(e):
            kept.append(e)
            continue
        why = _clash(owner, e)
        if why:
            skipped.append((str(e["name"]), why))
            continue
        owner[str(e["name"])] = str(e.get("tap") or "")
        kept.append(e)
    return kept, skipped


def weigh(entries: list[dict], *, checked: Iterable[dict] = (),
          keep: Iterable[dict] = (), force: bool = False,
          scope: str = scopes.SCOPE_USER,
          base=None) -> tuple[list[dict], list[tuple[str, str]]]:
    """A planned install that came partly from taps, less what would fail.

    ``entries`` is the plan in install order, ``requires:`` closure and all.
    Expanding a tap asks its own skills the run's questions, but the plan
    adds what no expansion saw: a dependency the policy blocks or the store
    refuses, or one from another tap under a name the install already took.
    Each is dropped here, with a reason, before the count a user is asked to
    confirm.

    ``keep`` are entries the user named one by one: passed through, as they
    always were, and the first claim on their names. ``checked`` are entries
    :func:`expand_tap` already put through :func:`store.check_existing`; only
    the policy is weighed again, now against the whole install. Rules and
    workflows pass through — a tap expands to skills only.
    """
    keep_keys = {_item_key(e) for e in keep}
    checked_keys = {_item_key(e) for e in checked}
    counted = _skill_lock(scope, base).copy()
    owner = _owners(entries, keep_keys)
    for e in entries:
        if _item_key(e) in keep_keys and _is_skill(e):
            counted[str(e["name"])] = e
    kept: list[dict] = []
    skipped: list[tuple[str, str]] = []
    for e in entries:
        key = _item_key(e)
        if key in keep_keys or not _is_skill(e):
            kept.append(e)
            continue
        name = str(e["name"])
        why = _clash(owner, e) or (
            store.policy_refusal(e, counted) if key in checked_keys
            else _refusal(e, counted, force=force, scope=scope, base=base))
        if why:
            skipped.append((name, why))
            continue
        owner[name] = str(e.get("tap") or "")
        counted[name] = e
        kept.append(e)
    return kept, skipped
