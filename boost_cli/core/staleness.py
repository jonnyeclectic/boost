# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Single source of truth for "is an installed skill stale vs its tap?".

``cmd_update`` (pkg.py), ``cmd_outdated`` (taps.py) and ``_drift_status``
(quality.py) each re-derived this from the same three signals — the catalog
version, the tap's HEAD commit and the source tree's ``sha256`` — so the logic
lived in three places that would inevitably drift apart. These two pure
(I/O-free) functions are now the one decision the commands render.

Keeping them free of any filesystem/subprocess access is deliberate: the
commands gather the raw signals (``head_commit``, ``source_dir_for``,
``sha256_dir``) and pass them in, so the *decision* stays trivially testable.
"""
from __future__ import annotations

from collections.abc import Iterable

from . import util

# ── upstream_reason: why a tap's copy is newer than the installed one ──────
VERSION = "version"  # the catalog advertises a higher semver
CONTENT = "content"  # the tap HEAD moved AND the source tree's bytes changed


def upstream_reason(installed_version: str, latest_version: str,
                    installed_commit: str, tap_head: str,
                    installed_sha: str, source_sha: str | None,
                    exec_changed: bool = False) -> str | None:
    """Why the tap's copy is newer than the installed one, else ``None``.

    Mirrors the historical order exactly: a higher advertised semver wins
    immediately; otherwise a *moved* tap HEAD **plus** a changed source tree
    counts as content drift. ``source_sha`` is ``None`` when the source tree
    could not be hashed (missing checkout) — treated as "no content signal",
    i.e. not stale on that axis. ``exec_changed`` says the source's exec bits
    differ from the installed copy's (:func:`store.source_exec_changed`): a
    mode-only commit is content drift too.
    """
    if util.semver_gt(latest_version, installed_version):
        return VERSION
    if (tap_head and tap_head != installed_commit and source_sha is not None
            and (source_sha != installed_sha or exec_changed)):
        return CONTENT
    return None


# ── catalog_relation: installed version against the catalog's ─────────────
BEHIND = "behind"  # the catalog advertises a newer version: an update exists
AHEAD = "ahead"    # the installed copy is newer, as after `evolve --apply`


def catalog_relation(installed_version: str, latest_version: str
                     ) -> str | None:
    """Where the installed version sits against the catalog's, else ``None``.

    Compared as versions, never as strings: ``1.4.1`` against a tap still at
    ``1.4.0`` differs as a string, and `boost info` used to call that an
    "update available" to a lower version while `boost outdated` (which uses
    ``semver_gt``) said up to date. An empty ``latest_version`` means the
    catalog declares none, so there is nothing to compare.
    """
    if not latest_version:
        return None
    if util.semver_gt(latest_version, installed_version):
        return BEHIND
    if util.semver_gt(installed_version, latest_version):
        return AHEAD
    return None


# ── update_hold: why `boost update` must leave an installed copy alone ────
HOLD_LOCAL_EDITS = "local-edits"  # the installed copy was edited after install
HOLD_DOWNGRADE = "downgrade"      # the tap now advertises an older version


def update_hold(locally_modified: bool, installed_version: str,
                latest_version: str, discard_edits: bool,
                allow_downgrade: bool) -> str | None:
    """Why an otherwise-due refresh must be skipped, else ``None``.

    Both holds guard something an overwrite cannot give back. A local edit is
    the one copy of the user's change -- `boost drift` already calls it
    local-edits and update used to overwrite it anyway, unseen. A tap rewound
    to an older release reads as "source changed" to `upstream_reason`, so it
    was followed silently, version and all. Edits outrank the downgrade
    because they are the part that is unrecoverable. An empty
    ``latest_version`` declares nothing and is not a downgrade
    (`catalog_relation`). Each hold has its own release -- ``discard_edits``
    and ``allow_downgrade`` -- because consenting to lose an edit is not
    consenting to walk a version back, and neither is what `--force` (move
    pinned taps) asked for. The caller then says what it did.
    """
    if locally_modified and not discard_edits:
        return HOLD_LOCAL_EDITS
    if (not allow_downgrade
            and catalog_relation(installed_version, latest_version) == AHEAD):
        return HOLD_DOWNGRADE
    return None


#: The `boost outdated` reason and the `boost drift` status for an item whose
#: tap moved *back*: its source changed and now advertises a lower version
#: than the installed one. `boost update` holds these (:data:`HOLD_DOWNGRADE`),
#: so neither command may count one as something plain `boost update` takes.
DOWNGRADE = HOLD_DOWNGRADE
UPSTREAM_REWOUND = "upstream-rewound"
#: The one command that follows a rewound tap, for every surface that names it.
DOWNGRADE_REMEDY = "boost update --allow-downgrade"


def rewound(reason: str | None, installed_version: str,
            latest_version: str | None, pinned: bool = False) -> str | None:
    """``reason``, or :data:`DOWNGRADE` when it is a content change to a
    version older than the installed one.

    `upstream_reason` stays as `boost update` reads it -- a rewind *is* a
    source change, and update's own hold (`update_hold`) is what refuses it.
    `outdated` and `drift` ask this instead, so they stop sending the user to
    an update that answers "update skipped" every time. A ``pinned`` item
    is left as it was: `boost update` skips it for the pin before the
    downgrade hold is asked, so ``--allow-downgrade`` would not move it
    either (an `evolve --apply` revision is pinned *and* ahead of its tap).
    """
    if (reason == CONTENT and not pinned
            and catalog_relation(installed_version, latest_version or "")
            == AHEAD):
        return DOWNGRADE
    return reason


# ── drift_state: how an installed skill's store copy relates to lock+tap ───
IN_SYNC = "in-sync"
LOCAL_EDITS = "local-edits"
UPSTREAM_MOVED = "upstream-moved"
SOURCE_MISSING = "source-missing"
#: The tap's name now resolves to another repository than the lock's
#: ``tap_url`` — an outdated reason and a drift state, never an upgrade.
SOURCE_CHANGED = "source-changed"
#: The tap is configured but has no clone: `boost update` clones it.
NOT_CLONED = "not-cloned"
STORE_MISSING = "store-missing"
NA = "n/a"


def drift_state(store_sha: str | None, lock_sha: str,
                is_local: bool, source_sha: str | None,
                source_changed: bool = False,
                exec_changed: bool = False) -> str:
    """Drift of an installed skill's store copy vs its lock entry and tap.

    Signals (all pre-computed by the caller):

    * ``store_sha``  — ``sha256`` of the on-disk store dir, or ``None`` if the
      store dir is missing.
    * ``lock_sha``   — the ``sha256`` recorded in the lock entry.
    * ``is_local``   — ``True`` for local imports (no tap source to compare).
    * ``source_sha`` — ``sha256`` of the tap source dir, or ``None`` if it is
      unavailable (only consulted once the store copy matches the lock and the
      skill has a tap).
    * ``source_changed`` — the configured tap is no longer the repository the
      lock recorded (:func:`registry.source_changed`), so its copy is not
      this skill's upstream at all.
    * ``exec_changed`` — the source's exec bits differ from the copy's, which
      the content hash cannot see.

    The ordering is significant and matches the historical ``_drift_status``:
    a missing store beats local edits, which beat the local/upstream split.
    """
    if store_sha is None:
        return STORE_MISSING
    if store_sha != lock_sha:
        return LOCAL_EDITS
    if is_local:
        return NA
    if source_changed:
        return SOURCE_CHANGED
    if source_sha is None:
        return SOURCE_MISSING
    return (IN_SYNC if source_sha == lock_sha and not exec_changed
            else UPSTREAM_MOVED)


# ── outdated_footer: the one-line summary `cmd_outdated` prints ────────────

#: The exact "latest" value `cmd_outdated` uses for a row whose tap source is
#: gone (untapped, or the file/entry vanished upstream). Shared by both the
#: skill loop and the rule/workflow loop so a row is identified consistently
#: rather than by kind-specific logic, and reused here to count them.
OUTDATED_SOURCE_MISSING = "source missing"
#: The LATEST cell for a missing row whose tap is still configured: the
#: footer's own words, so the row and the summary name one state.
OUTDATED_REMOVED_UPSTREAM = "removed upstream"
#: The LATEST cell for a row whose tap name now points at another repository.
OUTDATED_SOURCE_CHANGED = "source changed"
#: The LATEST cell for a row whose tap is configured but not cloned.
OUTDATED_NOT_CLONED = "not cloned"


#: The command that removes what a tap stopped shipping, once it has checked
#: every copy is still what boost wrote.
PRUNE_COMMAND = "boost update --prune"


def prune_offer(prunable: int, removed: int = 1, quote: bool = False) -> str:
    """The clause offering :data:`PRUNE_COMMAND` for ``prunable`` of
    ``removed`` items their taps dropped, or ``""`` when it may take none.

    "If unmodified" is the check the hint cannot make itself: the hint
    hashes no copy, and `--prune` keeps an edited one and says why.
    """
    if not prunable:
        return ""
    what = ("it" if removed == 1 else "them" if prunable >= removed
            else "%d of them" % prunable)
    return "%s removes %s if unmodified" % (
        "`%s`" % PRUNE_COMMAND if quote else PRUNE_COMMAND, what)


def prune_offered(entry: dict, *, project: bool) -> bool:
    """Whether a hint about lock row ``entry``, dropped by its tap, may
    offer :data:`PRUNE_COMMAND`.

    The holds :func:`prunable` reads off the row itself — a repo install
    (``project``), a pin, a quarantine — keep the item whatever its bytes,
    so offering the command there names one that will refuse it.
    """
    return not (project or entry.get("pinned") or entry.get("quarantined"))


def removed_upstream_remedy(name: str = "", quote: bool = False, *,
                            prunable: int = 0, removed: int = 1) -> str:
    """What to do about an item its still-configured tap no longer ships.

    One source for the words, so `outdated`'s footer and `drift`'s hint
    cannot drift apart. Plain `boost update` restores nothing here (it
    answers "no longer in tap — leaving as-is"), so neither may suggest it;
    `boost update --prune` does act, so it leads whenever ``prunable`` of
    the ``removed`` rows are ones it may remove (:func:`prune_offered`).
    `boost uninstall` stays as the per-item alternative.
    """
    cmd = "boost uninstall %s" % name if name else "boost uninstall"
    rest = "%s, or keep as-is" % ("`%s`" % cmd if quote else cmd)
    offer = prune_offer(prunable, removed, quote)
    return "%s; %s" % (offer, rest) if offer else rest


def removed_upstream_message(label: str, tap: str, name: str, *,
                             prune: bool) -> str:
    """`boost update`'s line for ``label``, which tap ``tap`` stopped shipping.

    Plain `update` leaves the item where it is. When ``prune`` (see
    :func:`prune_offered`) the line names `boost update --prune`, which
    removes it after checking the copy, then `boost uninstall <name>` as the
    per-item way; otherwise it stays the bare line it always was, rather
    than point at a command that would keep the item and say why.
    """
    said = "%s is no longer in tap %s — leaving as-is" % (label, tap)
    if not prune:
        return said
    return "%s; %s, or `boost uninstall %s`" % (
        said, prune_offer(1, quote=True), name)


# ── prunable: which removed-upstream items `boost update --prune` removes ──

#: What :func:`integrity.prune_copy_state` found: every copy hashes to what
#: boost recorded, one differs, or nothing proves either way.
COPY_UNMODIFIED = "unmodified"
COPY_MODIFIED = "modified"
COPY_UNVERIFIABLE = "unverifiable"

#: Why :func:`prunable` keeps an item, one constant per failed condition.
PRUNE_NOT_CONFIGURED = "tap not configured"
PRUNE_NOT_CLONED = "tap not cloned"
PRUNE_BEHIND = "tap behind its install"
PRUNE_SHIPPED = "still shipped"
PRUNE_RENAMED = "renamed upstream"
PRUNE_PROJECT = "installed in a repo"
PRUNE_PINNED = "pinned"
PRUNE_QUARANTINED = "quarantined"
PRUNE_EDITED = "local edits"
PRUNE_UNVERIFIED = "copy unverified"


def prunable(entry: dict, *, configured: bool, cloned: bool, behind: bool,
             shipped: bool, renamed: bool, project: bool,
             copy: str) -> tuple[bool, str]:
    """Whether `boost update --prune` may uninstall lock row ``entry``, and why.

    ``(True, OUTDATED_REMOVED_UPSTREAM)`` only when every condition holds:
    the tap is ``configured`` and ``cloned``, so its absence is read off a
    real tree, and not ``behind`` the commit the item was installed from
    (:func:`registry.behind_install`), so that tree can speak for upstream;
    it no longer ships the item (``shipped`` also covers the file
    the row came from still being in the clone) and it was not ``renamed``;
    the row is user scope (``project`` rows live in a repo the user shares),
    neither pinned nor quarantined; and ``copy`` is :data:`COPY_UNMODIFIED`,
    so nothing the user wrote is lost. Otherwise ``(False, reason)`` with the
    first condition that failed, in that order: the tap, then upstream, then
    the user's own holds, then the bytes.
    """
    checks = ((not configured, PRUNE_NOT_CONFIGURED),
              (not cloned, PRUNE_NOT_CLONED),
              (behind, PRUNE_BEHIND),
              (shipped, PRUNE_SHIPPED),
              (renamed, PRUNE_RENAMED),
              (project, PRUNE_PROJECT),
              (bool(entry.get("pinned")), PRUNE_PINNED),
              (bool(entry.get("quarantined")), PRUNE_QUARANTINED),
              (copy == COPY_MODIFIED, PRUNE_EDITED),
              (copy != COPY_UNMODIFIED, PRUNE_UNVERIFIED))
    for failed, reason in checks:
        if failed:
            return False, reason
    return True, OUTDATED_REMOVED_UPSTREAM


def prune_hold_message(kind: str, label: str, name: str, tap: str,
                       reason: str, *, pin: str = "", commit: str = "",
                       successor: tuple[str, str] | None = None,
                       local: bool = False) -> str:
    """Why `boost update --prune` left ``label`` alone, with the way past it.

    ``reason`` is one of :func:`prunable`'s. Each remedy is the one command
    that acts on that reason; for a repo skill that is ``uninstall --local``,
    which refuses a rule or workflow, whose rows the user lock holds. An
    edited skill's copy goes with ``uninstall``, but an edited rule or
    workflow file (or CLAUDE.md block) is left in place, so its message says
    that rather than promise a removal.

    ``pin`` (the tap's) and ``commit`` (the row's) word
    :data:`PRUNE_BEHIND`. "Cannot show descends from" because a shallow
    clone cannot show it even when true. A pinned tap's way past is
    `update --force`, which moves it and drops the pin; an unpinned one
    whose history lost the commit has nothing to move, so it gets the
    removal.

    ``successor``, ``(kind, name)`` of what the tap ships the item as now
    (:func:`catalog.rename_successor`), words :data:`PRUNE_RENAMED` as the
    switch, as :func:`renamed_message` does; under the same name it is
    another kind, so the old one is named by ``--kind``. A ``local`` (repo)
    row switches in its repo: a plain install would land in user scope.
    """
    remove = "`boost uninstall %s` removes it" % name
    renamed = "the tap catalogues its file under another name; %s" % remove
    if successor is not None:
        now_kind, now = successor
        renamed = ("the tap ships it as %s %s now; %s`boost uninstall %s%s%s`,"
                   " then `boost install %s:%s%s`, switches to it"
                   % (now_kind, now, "in its repo, " if local else "",
                      "--local " if local and kind == "skill" else "", name,
                      " --kind %s" % kind if now_kind != kind else "",
                      tap, now, " --local" if local else ""))
    behind = ("tap %s is pinned at %s, which its clone cannot show descends "
              "from %s, the commit it was installed from; `boost update "
              "--force %s` moves the tap to its latest commit and drops the "
              "pin" % (tap, pin[:7], commit[:7], tap) if pin else
              "the history in tap %s's clone does not include %s, the commit "
              "it was installed from; %s" % (tap, commit[:7], remove))
    why = {
        PRUNE_NOT_CONFIGURED: "tap %s is not configured; %s" % (tap, remove),
        PRUNE_NOT_CLONED: "tap %s has no clone to confirm it is gone; "
                          "`boost update %s` clones it" % (tap, tap),
        PRUNE_BEHIND: behind,
        PRUNE_SHIPPED: "the file it was installed from is still in the tap, "
                       "so it may only have been renamed; %s" % remove,
        PRUNE_RENAMED: renamed,
        PRUNE_PROJECT: ("it is installed in a repo; `boost uninstall --local "
                        "%s` there removes it" % name if kind == "skill"
                        else "it is installed in a repo; %s" % remove),
        PRUNE_PINNED: "it is pinned; `boost unpin %s` lets `boost update "
                      "--prune` remove it" % name,
        PRUNE_QUARANTINED: "it is quarantined; %s" % remove,
        PRUNE_EDITED: ("its copy has local edits; %s anyway" % remove
                       if kind == "skill" else
                       "its copy has local edits; `boost uninstall %s` "
                       "removes the unedited copies and leaves the edited "
                       "ones in place" % name),
    }.get(reason, "boost cannot confirm its copy is unmodified; %s" % remove)
    return "%s is no longer in tap %s — not pruned: %s" % (label, tap, why)


def kind_changed_message(label: str, name: str, tap: str,
                         kinds: Iterable[str]) -> str:
    """Why an installed skill is left alone: its tap now ships ``name`` only
    as another kind (``kinds``, e.g. a workflow).

    The skill paths used to match the name across every kind, so a skill that
    became a same-named workflow upstream had the *workflow* installed beside
    it and "upgraded" reported for a skill nobody touched — on every run. The
    switch is the user's to make, so this names it rather than doing it.
    """
    now = " or ".join(sorted(set(kinds)))
    return ("%s is no longer shipped as a skill by tap %s (it is now a %s) — "
            "leaving as-is; `boost uninstall %s --kind skill`, then `boost "
            "install %s:%s`, switches to it" % (label, tap, now, name, tap, name))


def renamed_message(kind: str, name: str, tap: str, now: str) -> str:
    """Why an installed rule or workflow is left alone: tap ``tap`` still
    ships the file it was installed from, catalogued as ``now``.

    A scanner change renames rows with nothing changed upstream: dropping
    `.agent` from `qa.agent.md`, or naming a subagent outside `agents/` by
    its frontmatter rather than its file. "No longer in tap" was false for
    each of them. The switch is the user's, as in
    :func:`kind_changed_message`, so this names it rather than making it.
    """
    return ("%s %s is catalogued as %s by tap %s now — leaving as-is; `boost "
            "uninstall %s`, then `boost install %s:%s`, switches to it"
            % (kind, name, now, tap, name, tap, now))


def outdated_footer(total: int, source_missing: int, removed: int = 0,
                    source_changed: int = 0, not_cloned: int = 0,
                    downgrade: int = 0, quarantined: int = 0,
                    local_edits: int = 0, prunable: int = 0) -> str:
    """Summary line for `boost outdated`, worded so it never promises
    `boost update` can fix a row whose source is gone.

    ``source_missing`` counts rows carrying ``OUTDATED_SOURCE_MISSING`` as
    their "latest" value. ``removed`` is the subset of those whose tap is
    still configured — the item was dropped upstream — and re-tapping would
    restore nothing, so only the rest are told to re-tap. Every such row used
    to read as a deleted tap, while `boost taps` showed it present.

    ``source_changed`` and ``not_cloned`` count rows `boost update` will not
    upgrade either: one names another repository than the install came from,
    the other has no clone to compare against (`boost update` clones it).
    ``downgrade`` counts rows whose tap rewound to an older version, which
    `boost update` holds back unless given ``--allow-downgrade``.
    ``quarantined`` and ``local_edits`` count upgradable rows `boost update`
    skips all the same: one until it is released, the other until its edits
    are discarded (it prints "has local edits — update skipped").
    ``prunable`` counts the ``removed`` rows `boost update --prune` may
    remove (:func:`prune_offered`); the footer offers it when one may go.
    """
    held = (source_changed + not_cloned + downgrade + quarantined
            + local_edits)
    if source_missing == held == 0:
        return ("%d outdated · `boost update` upgrades "
                "(pinned and quarantined items stay put)" % total)
    updatable = total - source_missing - held
    untapped = source_missing - removed
    if held == 0 and updatable == removed == 0:
        return ("%d outdated · source missing — `boost update` can't "
                "restore a deleted tap; re-tap or `boost uninstall`" % total)
    if held == 0 and updatable == untapped == 0:
        them, copies = (("them", "these copies") if total > 1
                        else ("it", "this copy"))
        offer = prune_offer(prunable, removed, quote=True)
        return ("%d outdated · %s — `boost update` can't bring %s back; "
                "%s`boost uninstall` %s, or keep %s as-is"
                % (total, OUTDATED_REMOVED_UPSTREAM, them,
                   offer + "; " if offer else "", them, copies))
    parts = ["%d outdated" % total]
    if updatable:
        parts.append("%d upstream (`boost update` upgrades, pinned and "
                     "quarantined items stay put)" % updatable)
    if untapped:
        parts.append("%d source missing (re-tap or `boost uninstall`)"
                     % untapped)
    if removed:
        parts.append("%d removed upstream (%s)"
                     % (removed, removed_upstream_remedy(
                         quote=True, prunable=prunable, removed=removed)))
    if source_changed:
        parts.append("%d source changed (the tap now points at another "
                     "repo; `boost reinstall` takes its copy)" % source_changed)
    if not_cloned:
        parts.append("%d not cloned (`boost update` clones the tap)"
                     % not_cloned)
    if downgrade:
        parts.append("%d rewound upstream (older than installed; `%s` "
                     "follows it)" % (downgrade, DOWNGRADE_REMEDY))
    if quarantined:
        parts.append("%d quarantined (`boost quarantine --release <name>` "
                     "lets one update)" % quarantined)
    if local_edits:
        parts.append("%d with local edits (`boost update` skips them; "
                     "`boost update --discard-edits` takes the update)"
                     % local_edits)
    return " · ".join(parts)
