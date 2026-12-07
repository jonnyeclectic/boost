# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unmet prerequisites — :mod:`.deps`' pure rules, composed against this machine.

:mod:`.deps` answers "what does this frontmatter declare, and which of those
values could be an item name". This module is the half that needs the catalog
and the lock file to answer "and is it here?", so the two stay separately
testable: every rule below is exercised through an injected ``index``/
``installed`` rather than through ``$HOME``.

Why it exists at all: ``boost install`` has followed ``requires:`` since the
resolver landed, and a census of 461 tapped registries (62,310 entries) says
``requires:`` is the *narrowest* real spelling in use — 101 declared values
across 6 taps. The two that carry the signal were invisible to boost:
``skills:`` (1,323 values, 18 taps) and ``dependencies:`` (1,065 values, 17
taps). A user installing ``athola/claude-night-market``'s
``architecture-paradigms`` got no hint that it names five siblings it cannot
run without, because it spells them under ``dependencies:``.

**Report, never install.** The widened keys are surfaced as a line, and the
``requires:`` closure ``boost install`` already resolves stays the only thing
that auto-installs. Three measurements decide that:

* fan-out reaches 19 direct prerequisites (``nWave-ai/nWave``'s
  ``nw-functional-software-crafter``) and the transitive closure reaches 35
  items, so "install what it needs" can quietly become a 35-item install;
* the graph has cycles — ``pr-review`` ⇄ ``review-chamber`` and
  ``code-refinement`` ⇄ ``safety-critical-patterns`` — so any traversal needs
  the seen-set a report does not;
* ``sparesparrow/cursor-rules`` lists **rules** under ``dependencies:``, and
  installing a rule edits a file the user reads every session (see the
  CLAUDE.md note on ``rules.CONTEXT_FILES``). Auto-installing those on the
  back of someone else's frontmatter is the most invasive thing boost can do
  from the least reliable input it has.

The floor this has to clear is silence, and that is why
:func:`deps.unmet_prerequisites` drops anything it cannot resolve without
comment rather than warning about it.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
from itertools import chain
from typing import NamedTuple

from . import catalog, deps, lockfile, projectlock, scopes


class ItemPrereqs(NamedTuple):
    """One installed/requested item and the prerequisites it is missing."""

    name: str
    tap: str
    kind: str
    unmet: list[deps.Unmet]


def name_index(entries: Iterable[Mapping] | None = None,
               names: Iterable[str] | None = None) -> dict[str, list[str]]:
    """``{item name: [one tap per installable candidate]}``, in one pass.

    Built once and handed to every lookup rather than calling
    ``catalog.find`` per prerequisite: ``find`` is a scan of the whole corpus,
    which is ~62k rows on a real machine, and a single install can declare 19
    of them.

    The default corpus is :func:`catalog.cached_entries`, not
    ``all_entries()``: this is an advisory read bolted onto ``install`` and
    ``doctor``, and it must not rebuild a tap cache as a side effect of
    printing a hint (see that function). A tap whose cache is missing is
    invisible here, which usually costs an advisory line and nothing else.

    It can cost a *wrong* one, and the honest statement of the limit is that
    this index and ``catalog.resolve_one`` can read different corpora. A
    cache that is stale rather than absent — after a ``CACHE_FORMAT`` bump,
    or when ``~/.boost/cache`` is not writable — is served as-is here while
    the install path rescans. A name the stale rows show in one tap and the
    fresh scan shows in two then yields an unqualified ``spec`` that
    ``resolve_one`` refuses as ambiguous. The hint is wrong; the install it
    is printed beside is not, which is the trade this corpus is chosen for.

    The taps are **not** de-duplicated: the list has one entry per candidate
    ``catalog.distinct_candidates`` says a resolver would still have to
    choose between, so a name one registry ships twice under differing
    content appears twice and :func:`deps.unmet_prerequisites` can tell that
    ``boost install <name>`` would refuse it. Collapsing to a set of taps
    reported a one-command fix for exactly the case that has none.
    """
    wanted = None if names is None else frozenset(names)
    rows: dict[str, list] = defaultdict(list)
    for entry in (catalog.cached_entries() if entries is None else entries):
        name = entry.get("name")
        if name and (wanted is None or name in wanted):
            rows[name].append(entry)
    # The entries go through uncopied: `distinct_candidates` only reads them
    # (`test_it_does_not_mutate_what_it_is_handed`), and a `dict(entry)` per
    # row was 62k shallow copies on a real corpus for one `.get("tap")`.
    return {name: sorted(str(e.get("tap") or "")
                         for e in catalog.distinct_candidates(matches))
            for name, matches in rows.items()}


def installed_names(pbase=None) -> frozenset[str]:
    """Every installed skill, rule and workflow name, from one lock read.

    All three sections, matching ``pkg._expand_dependencies``: a prerequisite
    satisfied by an installed *rule* is satisfied.

    ``pbase`` adds a project's own lock (``projectlock.installed``). It is not
    optional polish: a ``--local`` install records nothing in the user lock,
    so ``boost install needy --local`` after ``boost install helper --local``
    named ``helper`` as missing when it was sitting in the same repo. A
    project install can also be satisfied by a user-scope one, so the two are
    unioned rather than switched between.
    """
    names = set(chain.from_iterable(lockfile.all_installed().values()))
    if pbase is not None:
        names |= set(projectlock.installed(pbase))
    return frozenset(names)


class InstalledSet(Set[str]):
    """The installed item names, answering ``tap:name`` as well as ``name``.

    Iterating yields bare names, like :func:`installed_names`. Membership is
    what differs: a ``requires: [alpha:base]`` is met when ``base`` is
    installed *from alpha* (or from a row that recorded no tap). Testing the
    qualified token against a set of bare names never matched, so ``boost
    install qual`` re-planned an installed ``base``, the reinstall refused, and
    the command exited 1 after succeeding — while ``boost deps`` reported the
    requirement unmet forever.
    """

    def __init__(self, taps: Mapping[str, Iterable[str]]):
        self._taps = {name: frozenset(t) for name, t in taps.items()}

    def __contains__(self, token: object) -> bool:
        if not isinstance(token, str):
            return False
        qualifier, bare = catalog.split_name(token)
        recorded = self._taps.get(bare)
        if recorded is None:
            return False
        if qualifier is None:
            return True
        return any(not t or catalog.tap_matches(t, qualifier)
                   for t in recorded)

    def __iter__(self) -> Iterator[str]:
        return iter(self._taps)

    def __len__(self) -> int:
        return len(self._taps)


def installed_set(pbase=None, also: Iterable[str] = ()) -> InstalledSet:
    """:func:`installed_names` with each row's recorded tap kept.

    ``also`` adds names to treat as present whatever their tap — a dry run's
    earlier "would install" lines, which never reach the lock.
    """
    taps: dict[str, set[str]] = defaultdict(set)
    sections: list[Mapping] = list(lockfile.all_installed().values())
    if pbase is not None:
        sections.append(projectlock.installed(pbase))
    for section in sections:
        for name, rec in section.items():
            taps[name].add(str((rec if isinstance(rec, dict) else {})
                               .get("tap") or ""))
    for name in also:
        taps[name].add("")
    return InstalledSet(taps)


def for_entries(entries: Sequence[Mapping], *, installed=None, pbase=None,
                index: Mapping[str, Sequence[str]] | None = None,
                corpus: Iterable[Mapping] | None = None,
                ) -> list[ItemPrereqs]:
    """Unmet prerequisites for each catalog entry that has any.

    Entries with nothing missing are left out rather than returned empty, the
    same way :func:`installscan.scan` expresses a clean result. An item in
    ``entries`` counts as present for its siblings — installing three skills
    in one command must not report them as each other's missing prerequisite.

    ``corpus`` is the catalog to index against when ``index`` is not supplied,
    so a caller that has already read every entry does not pay for a second
    read; without it, every tap's cache is read, and only when something
    declares a prerequisite.
    """
    if not entries:
        return []
    # Read the frontmatter before touching the catalog or the lock. Most
    # installs declare nothing at all, and `name_index()` over a real 62k-row
    # corpus is pure CPU paid by the two commands run most often — so the
    # index is built only for names something actually asked for, and not at
    # all when nothing did.
    asked = [(e, deps.declared_prerequisites(e.get("meta"), e.get("name") or ""))
             for e in entries]
    asked = [(e, d) for e, d in asked if d]
    if not asked:
        return []
    if index is None:
        index = name_index(corpus,
                           names={p.name for _, ds in asked for p in ds})
    if installed is None:
        installed = installed_names(pbase)
    have = set(installed) | {e["name"] for e in entries if e.get("name")}
    rows: list[ItemPrereqs] = []
    for entry, declared in asked:
        name = entry.get("name") or ""
        tap = entry.get("tap") or ""
        unmet = deps.unmet_prerequisites(
            declared, tap=tap, installed=have,
            taps_for=lambda n: index.get(n, ()))
        if unmet:
            rows.append(ItemPrereqs(name, tap, entry.get("kind") or "skill",
                                    unmet))
    return rows


def for_installed() -> list[ItemPrereqs]:
    """Unmet prerequisites across everything currently installed.

    The catalog entry is looked up by name, preferring the tap the lock
    recorded, so the declaration read is the one the installed copy came
    from. An installed item whose tap is gone is skipped — there is no
    frontmatter left to read, and guessing from a same-named entry in another
    registry would report a prerequisite the user never declared.

    Only the lock taps' caches are read to find those entries
    (:func:`installed_entries`). The whole catalogue is read only when one of
    them declares a prerequisite, whose candidates may live in any tap: that
    is :func:`for_entries`' own read, not this one's.
    """
    installed = lockfile.all_installed()
    have = frozenset(chain.from_iterable(installed.values()))
    picked = installed_entries(installed)
    return for_entries(list(picked.values()), installed=have)


def _going(name: str, user: Mapping[str, Mapping], project: Mapping,
           scope: str | None, kind: str | None) -> tuple[str, str] | None:
    """The row ``boost uninstall`` takes out for ``name``: ``("user", kind)``,
    ``("project", "skill")``, or None when the uninstall would refuse.

    The resolution ``store.uninstall`` and ``store.uninstall_project`` make:
    ``--local`` takes the repo's copy; otherwise the user lock answers, and a
    bare uninstall falls back to the repo for a skill the user lock lacks. A
    name held as more than one kind needs ``kind``, and a ``kind`` the name is
    not held as removes nothing.
    """
    if scope == scopes.SCOPE_PROJECT:
        return ("project", "skill") if name in project else None
    held = [k for k, section in user.items() if name in section]
    repo = scope is None and "skill" not in held and name in project
    if repo:
        held = ["skill", *held]
    if kind is None:
        if len(held) != 1:
            return None
        kind = held[0]
    elif kind not in held:
        return None
    return ("project", "skill") if repo and kind == "skill" else ("user", kind)


def required_by(names: Iterable[str], *, scope: str | None = None,
                pbase=None, kind: str | None = None) -> dict[str, list[str]]:
    """``{name: [installed items whose requires: lists it]}``, for each of
    ``names`` whose removal leaves something installed without it.

    What ``boost uninstall`` names before it removes an item, read the way
    :func:`for_installed` reads a declaration. Only ``requires:``, the key
    ``boost install`` acts on — removing an item boost pulled in for another
    printed nothing, and doctor stayed green. An item in ``names`` is not
    counted as a dependent: removing two together leaves neither waiting on
    the other. A qualified ``tap:name`` counts only when the target was
    installed from that tap, as :class:`InstalledSet` decides it.

    ``scope`` and ``kind`` are the uninstall's own (see :func:`_going`), and
    ``pbase`` is the repo whose project lock counts. A requirement is broken
    only when it was met before and is not after, so a same-named item of
    another kind, or a copy in the other scope, that stays still meets it.
    Reading the user lock alone, ``uninstall --local`` warned about nothing,
    and ``uninstall x --kind rule`` warned while a skill named x stayed. A
    user-scope dependent counts user rows only, as doctor does; a project
    one counts both locks, as ``install --local`` does.
    """
    targets = set(names)
    if not targets:
        return {}
    user = lockfile.all_installed()
    project = projectlock.installed(pbase) if pbase is not None else {}
    going = {n: _going(n, user, project, scope, kind) for n in targets}
    held = [("user", k, section) for k, section in user.items()]
    held.append(("project", "skill", project))

    def present(where: tuple[str, ...], removed: bool) -> InstalledSet:
        taps: dict[str, set[str]] = defaultdict(set)
        for at, k, section in held:
            if at not in where:
                continue
            for name in targets & section.keys():
                if removed and going[name] == (at, k):
                    continue
                rec = section[name]
                taps[name].add(str((rec if isinstance(rec, dict) else {})
                                   .get("tap") or ""))
        return InstalledSet(taps)

    found: dict[str, set[str]] = defaultdict(set)
    for lock, where in ((user, ("user",)),
                        ({"skill": project}, ("user", "project"))):
        before, after = present(where, False), present(where, True)
        for (_kind, dependent), entry in installed_entries(lock).items():
            if dependent in targets:
                continue
            for token in deps.requirement_names(entry.get("meta")):
                if token in before and token not in after:
                    found[catalog.split_name(token)[1]].add(dependent)
    return {name: sorted(who) for name, who in found.items()}


def _lock_taps(installed: Mapping[str, Mapping]) -> Callable[[str], bool] | None:
    """The configured taps :func:`installed_entries` can resolve a row in.

    Each row is looked up with its recorded tap as the qualifier — or the
    ``tap:`` inside its name, which overrides it in ``find`` — and a row with
    no tap is never looked up. ``None`` (every tap) when some qualifier is
    empty: ``find`` reads ``":x"`` as unqualified.
    """
    qualifiers = set()
    for section in installed.values():
        for name, rec in section.items():
            if isinstance(rec, dict) and rec.get("tap"):
                qualifier = catalog.split_name(name)[0]
                qualifiers.add(str(rec["tap"]) if qualifier is None
                               else qualifier)
    return None if "" in qualifiers else catalog.selects_any(qualifiers)


def installed_entries(installed: Mapping[str, Mapping],
                      entries: list[dict] | None = None,
                      ) -> dict[tuple[str, str], dict]:
    """``{(kind, name): catalog entry}`` for each installed item whose tap
    still describes it — the copy its lock row says was installed.

    ``entries`` is the corpus to search, looked up through ``find``'s shared
    index memo; ``install`` hands in ``all_entries()``, whose index it has
    usually built already. Without it, only the caches of the taps the lock
    rows can resolve in are read (never written, as
    :func:`catalog.cached_entries`), and indexed once without the memo: a
    fresh list per call took a memo slot, and ``boost doctor``/``uninstall``
    read all 471 caches on a real install to keep a handful of taps' rows.
    """
    lookup = (catalog.finder(catalog.cached_entries(_lock_taps(installed)))
              if entries is None else None)
    picked: dict[tuple[str, str], dict] = {}
    for kind, section in installed.items():
        for name, rec in section.items():
            lk = rec if isinstance(rec, dict) else {}
            if not lk.get("tap"):
                # No recorded source, so there is no frontmatter this copy
                # provably came from. `catalog.find(name)` would take
                # `matches[0]` from whichever registry sorts first and report
                # a prerequisite the user never declared.
                continue
            matches = (catalog.find(name, lk["tap"], entries) if lookup is None
                       else lookup(name, lk["tap"]))
            if not matches:
                continue
            # Not `matches[0]`: one tap can vendor a name into several
            # directories with *different* frontmatter, and scan order is not
            # what got installed. The lock says which copy it was, and
            # `select_lock_source` is the same resolution `boost sync` uses.
            # Its warning is dropped on purpose — this is a hint, and it
            # already falls back to `matches[0]` when the lock cannot say.
            chosen, _ = catalog.select_lock_source(matches, lk)
            entry = dict(chosen or matches[0])
            entry["kind"] = entry.get("kind") or kind
            # Keyed by kind as well as name: a rule and a skill may share a
            # name, and one `by_name` slot silently dropped whichever section
            # came first along with its declarations.
            picked[(kind, name)] = entry
    return picked


def install_hint(rows: Sequence[ItemPrereqs]) -> str:
    """The single ``boost install`` command that would meet every unmet row.

    De-duplicated and ordered, so two items missing the same sibling name it
    once. Each spec is already qualified when the name is ambiguous, because
    boost refuses an unqualified name carried by more than one tap.

    Nothing unmet is the empty string, not ``"boost install "``: callers
    interpolate this into a line they are already printing, and a bare
    ``boost install`` is a usage error, not a fix.
    """
    specs: list[str] = []
    for row in rows:
        for miss in row.unmet:
            if miss.spec not in specs:
                specs.append(miss.spec)
    return ("boost install %s" % " ".join(specs)) if specs else ""


def summary_line(rows: Sequence[ItemPrereqs]) -> str:
    """One line for every installed item's unmet prerequisites, or "".

    One line, truncated to five names, not one per item: the census found
    1,323 `skills:` values across 18 taps, so a line per declaring item buries
    the rest of a health report. The install hint stays whole — it is a
    command, and a truncated command does not run. CLI `boost doctor` and the
    MCP `boost_doctor` both print this, so the two cannot disagree about it.
    """
    if not rows:
        return ""
    missing = sorted({m.spec for row in rows for m in row.unmet})

    def s(n: int) -> str:
        return "" if n == 1 else "s"

    return ("%d installed item%s declare%s %d prerequisite%s not installed "
            "(%s%s) — `%s`"
            % (len(rows), s(len(rows)), "" if len(rows) > 1 else "s",
               len(missing), s(len(missing)), ", ".join(missing[:5]),
               ", …" if len(missing) > 5 else "", install_hint(rows)))
