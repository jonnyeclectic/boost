# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Registry (taps) commands: tap, untap, taps, outdated."""
from __future__ import annotations

import argparse
import itertools
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path
from typing import cast

from .. import cliparse, spin
from ..core import (
    catalog,
    commitdates,
    complete,
    config,
    gitutil,
    installedview,
    integrity,
    journal,
    lockfile,
    paths,
    registry,
    scopes,
    staleness,
    store,
    util,
)
from ..core import output as out
from ..errors import BoostError
from ._common import _s

_tilde = paths.tilde


def _tap_catalog(args, tapped: list[tuple[str, int]] | None = None) -> int:
    """Tap every registry in the filtered catalog selection."""
    selection = _catalog_selection(args)
    if not selection:
        out.warn("no catalog registries match that filter")
        miss = args.category and config.catalog_category_miss(args.category)
        if miss:
            out.info(miss, wrap=True)
        return 1
    if args.dry_run:
        plan = registry.plan_specs([str(e["url"]) for e in selection])
        todo = [e for e, row in zip(selection, plan, strict=True)
                if row.get("todo")]
        archived = config.archived_registries()
        if todo:
            rows = [(e["name"], e["type"], e.get("category", ""),
                     "~%d" % (e.get("est_items") or 0),
                     _focus_cell(e, archived)) for e in todo]
            # NAME is the owner/repo `boost tap` takes.
            out.table(rows, headers=("NAME", "TYPE", "CATEGORY", "EST",
                                     "FOCUS"), whole=("NAME",))
            print()
        rc = _print_held(plan)
        frozen = sum(1 for e in todo if e["name"] in archived)
        out.dim("%s%s · ~%d items (dry run — nothing tapped)"
                % (_dry_run_counts(plan),
                   " (%d %s)" % (frozen, config.ARCHIVED_NOTE) if frozen else "",
                   sum(e.get("est_items") or 0 for e in todo)))
        return rc
    focus = {str(e["name"]): e.get("focus", "") for e in selection}
    # The ★ follows the catalogue's own `curated` column, not the whole batch:
    # stamping every row is what made it mark 463 registries. `--curated` still
    # stars the lot, because that is the user saying so.
    return _tap_all([str(e["url"]) for e in selection], jobs=args.jobs,
                    focus=focus, tapped=tapped, curated=args.curated,
                    curated_names=frozenset(str(e["name"]) for e in selection
                                            if e.get("curated")))


def _focus_cell(entry: dict, archived: frozenset[str]) -> str:
    """The FOCUS cell, led by the archived marker when GitHub froze the repo.

    In FOCUS rather than NAME, because NAME is the cell a user pastes into
    `boost tap`; and at the front, because a narrow pane clips FOCUS from the
    end. A pane too narrow for FOCUS drops the column, so the footer counts
    the archived rows as well.
    """
    focus = out.role(entry.get("focus", ""), "muted")
    if entry["name"] not in archived:
        return focus
    return "%s · %s" % (out.role(config.ARCHIVED_NOTE, "warn"), focus)


def _print_dry_run(specs: list[str], at: str | None = None) -> int:
    """Print what `--defaults`/SPEC would tap; 1 if the run would refuse one.

    Built from :func:`registry.plan_specs`, the split the real run makes, so
    a registry already tapped is named as skipped rather than listed among
    the ones to clone. Shares the format of the `--catalog --dry-run` table
    above so the flag reads the same regardless of which branch of `cmd_tap`
    it modifies.
    """
    plan = registry.plan_specs(specs)
    if at:
        # `--at` skips only a tap already pinned at that commit; any other
        # configured tap is an error there (see cmd_tap), so the preview says
        # so instead of "already tapped". Worded by `_held_line` after the
        # name `would not tap` already says, so a tap held under another name
        # is named, as the real run names it.
        for row in plan:
            if row.get("skipped") and registry.already_pinned(
                    row["spec"], at) is not None:
                row["pinned_at"] = at
            elif row.get("skipped"):
                row.pop("skipped")
                row["error"] = "%s, and --at does not move it" % (
                    _held_line(row).removeprefix(row["name"] + " "))
    todo = [(row["name"], row["url"]) for row in plan if row.get("todo")]
    if todo:
        out.table(todo, headers=("NAME", "URL"), keep=("NAME", "URL"))
        print()
    rc = _print_held(plan)
    out.dim("%s (dry run — nothing tapped)" % _dry_run_counts(plan))
    return rc


def _print_held(plan: list[dict]) -> int:
    """Name each planned spec the run would not clone; 1 if one would fail.

    Worded as `_tap_all` words the same row, so a preview and its run read
    alike line for line.
    """
    rc = 0
    for row in plan:
        if row.get("skipped"):
            out.info(out.role(_held_line(row), "muted"))
        elif not row.get("todo"):
            out.warn("would not tap %s: %s" % (row["name"], row["error"]),
                     wrap=True)
            rc = 1
    return rc


def _dry_run_counts(plan: list[dict]) -> str:
    """"2 registries to tap, 1 already tapped" — the split the run will make."""
    todo = sum(1 for row in plan if row.get("todo"))
    held = sum(1 for row in plan if row.get("skipped"))
    bad = len(plan) - todo - held
    parts = ["%d %s to tap" % (todo, "registry" if todo == 1 else "registries")]
    if held:
        parts.append("%d already tapped" % held)
    if bad:
        parts.append("%d refused" % bad)
    return ", ".join(parts)


def _pinned_line(name: str, at: str) -> str:
    """The muted line for `tap --at SHA` on a tap already pinned at SHA."""
    return "%s already pinned at %s" % (name, at[:7])


def _held_line(row: dict) -> str:
    """The muted line for a planned spec :func:`registry.plan_specs` skipped."""
    if row.get("pinned_at"):
        return _pinned_line(row.get("tapped_as", row["name"]),
                            row["pinned_at"])
    return registry.already_tapped(row["name"],
                                   row.get("tapped_as", row["name"]),
                                   renamed=bool(row.get("renamed")))


def _skip_if_already_tapped(spec: str) -> bool:
    """Print the multi-SPEC skip line and return True if `spec` is tapped.

    The single-SPEC counterpart to the skip branch inside `_tap_all` below —
    without this, `boost tap already/tapped` and `boost tap already/tapped
    other/thing` answered the same question two different ways: the first
    errored (exit 1), the second printed this muted line and exited 0. A
    spec that fails to parse is not "already tapped" — it falls through so
    the ordinary `registry.add` call raises its usual, more specific error.
    Nor is a *different* repository under the same name: it falls through
    too, and `registry.add` refuses it naming the URL that holds the name.
    Asked of the same plan the multi-SPEC run reads, so a catalogue row tapped
    under its former name is skipped here too rather than cloned again.
    """
    [row] = registry.plan_specs([spec])
    if not row.get("skipped"):
        return False
    out.info(out.role(_held_line(row), "muted"))
    return True


def _tap_all(urls: list[str], jobs: int | None,
             focus: dict[str, str] | None = None,
             pins: dict[str, str] | None = None,
             curated: bool = True,
             tapped: list[tuple[str, int]] | None = None,
             curated_names: frozenset[str] = frozenset()) -> int:
    """Clone many registries at once, then scan each one that arrived.

    The split is the whole optimisation. Cloning is network latency — 1.6 s per
    registry whether one runs or twelve — so it goes wide; scanning is 3 ms per
    registry and writes a per-tap cache file, so it stays on this thread where
    its output can be printed in order and its errors belong to one tap.
    """
    focus = focus or {}
    results = registry.add_many(urls, curated=curated, pins=pins, jobs=jobs,
                                curated_names=curated_names)
    rc = 0
    for res in results:
        name = res["name"]
        if res.get("skipped"):
            out.info(out.role(_held_line(res), "muted"))
            continue
        if not res.get("ok"):
            out.warn("could not tap %s: %s" % (name, res.get("error", "")),
                     stream=sys.stderr)
            rc = 1
            continue
        tap = res["tap"]
        try:
            entries = catalog.rebuild_tap(tap)
        except BoostError as err:
            out.warn("could not index %s: %s" % (name, err.message),
                     stream=sys.stderr)
            rc = 1
            continue
        journal.log("tap", tap.name)
        note = focus.get(name) or ""
        if tapped is not None:
            tapped.append((tap.name, len(entries)))
        out.ok("tapped %s (%d items)%s"
               % (tap.name, len(entries), " — %s" % note if note else ""))
    return rc


def _catalog_selection(args) -> list:
    """Filter the bundled registry catalog by --type/--category/--limit."""
    entries = config.load_registry_catalog()
    if args.type:
        entries = [e for e in entries
                   if e.get("type") == args.type or args.type in e.get("also_types", [])]
    if args.category:
        entries = [e for e in entries if e.get("category") == args.category]
    if not args.include_lists:
        entries = [e for e in entries if not e.get("list_only")]
    entries.sort(key=lambda e: (-int(e.get("est_items") or 0), e["name"].lower()))
    if args.limit:
        entries = entries[:args.limit]
    return entries


def cmd_tap(argv) -> int:
    """boost tap [SPEC] [--defaults] [--catalog] [--curated]"""
    p = cliparse.parser(
        prog="boost tap",
        description="Add a git URL, GitHub repo, or local directory as a skill registry")
    p.add_argument("spec", type=util.nonempty_str, nargs="*",
                   help="owner/repo, a git URL, or a local directory — several "
                        "at once clone in parallel")
    p.add_argument("--defaults", action="store_true",
                   help="tap the recommended public registries")
    p.add_argument("--catalog", action="store_true",
                   help="tap from the bundled curated registry catalog")
    p.add_argument("--type", choices=("skill", "rule", "workflow"),
                   help="with --catalog: restrict to one item type")
    p.add_argument("--category", type=util.nonempty_str, help="with --catalog: restrict to one category")
    p.add_argument("--limit", type=util.positive_int, metavar="N",
                   help="with --catalog: only the top N registries by est. size")
    p.add_argument("--include-lists", action="store_true",
                   help="with --catalog: also tap awesome-list/index repos")
    p.add_argument("--dry-run", action="store_true",
                   help="print what would be tapped, tap nothing")
    p.add_argument("--curated", action="store_true",
                   help="mark the tap as curated (★ in listings)")
    p.add_argument("--at", type=util.nonempty_str, metavar="SHA",
                   help="pin the clone to one 40-character commit, as a "
                        "published vector shard requires")
    p.add_argument("--jobs", type=util.positive_int, metavar="N",
                   help="clone this many registries at once (default %d, max "
                        "%d)" % (registry.DEFAULT_TAP_JOBS,
                                 registry.MAX_TAP_JOBS))
    args = p.parse_args(argv)
    # `tap A A` is one registry, not two: the same spec twice printed
    # "already tapped" twice. Order kept, so output follows the command line.
    args.spec = list(dict.fromkeys(args.spec))
    if not args.catalog:
        # Each of these only narrows --catalog. Ignoring them elsewhere let
        # `tap --limit 2 --defaults` clone every default registry.
        stray = [flag for flag, val in (("--type", args.type),
                                        ("--category", args.category),
                                        ("--limit", args.limit),
                                        ("--include-lists", args.include_lists))
                 if val]
        if stray:
            p.error("%s only filter%s --catalog; pass --catalog or drop %s"
                    % ("/".join(stray), "" if len(stray) > 1 else "s",
                       "them" if len(stray) > 1 else "it"))
    if args.at and len(args.spec) != 1:
        p.error("--at pins one registry, so it needs exactly one SPEC")
    if not args.spec and not args.defaults and not args.catalog:
        p.error("provide a SPEC, --defaults, or --catalog")

    rc = 0
    # What actually landed, so the run can close with a summary and a next
    # step the way `install` does. Collected rather than recounted: the taps
    # are already known here, and re-reading every cache to say "512 items"
    # would cost more than the line is worth.
    tapped: list[tuple[str, int]] = []
    if args.catalog:
        rc |= _tap_catalog(args, tapped)
    if args.defaults:
        if args.dry_run:
            rc |= _print_dry_run([str(d["url"]) for d in config.DEFAULT_TAPS])
        else:
            # "items", not "skills": the defaults now carry rules and
            # workflows, so a pure rules registry reported "257 skills"
            # immediately after the README promised three kinds. `_tap_all`
            # says items.
            rc |= _tap_all([str(d["url"]) for d in config.DEFAULT_TAPS],
                           jobs=args.jobs,
                           focus={str(d["name"]): str(d.get("focus", ""))
                                  for d in config.DEFAULT_TAPS},
                           tapped=tapped)
    if args.spec and args.dry_run:
        rc |= _print_dry_run(list(args.spec), at=args.at)
    elif args.spec and args.at and (held := registry.already_pinned(
            args.spec[0], args.at)) is not None:
        # The commit it is already pinned at, with its clone there: nothing
        # to move, so a scripted re-run succeeds rather than sending the user
        # to untap and re-clone the same commit.
        out.info(out.role(_pinned_line(held.name, args.at), "muted"))
    elif args.spec and args.at:
        # --at pins one commit, which cannot describe "skip, already tapped"
        # — a tap already sitting on a different commit must fail loudly, not
        # silently keep whatever tree it happened to have (earlier validation
        # already rejected --at with more than one SPEC).
        with spin.Spinner("cloning %s" % args.spec[0]):
            tap = registry.add(args.spec[0], curated=args.curated, at=args.at)
            entries = catalog.rebuild_tap(tap)
        journal.log("tap", tap.name)
        tapped.append((tap.name, len(entries)))
        out.ok("Tapped %s (%d items) @ %s" % (tap.name, len(entries),
                                              args.at[:7]))
    elif len(args.spec) == 1 and _skip_if_already_tapped(args.spec[0]):
        pass
    elif len(args.spec) == 1:
        with spin.Spinner("cloning %s" % args.spec[0]):
            tap = registry.add(args.spec[0], curated=args.curated)
            entries = catalog.rebuild_tap(tap)
        journal.log("tap", tap.name)
        tapped.append((tap.name, len(entries)))
        out.ok("tapped %s (%d items)" % (tap.name, len(entries)))
    elif args.spec:
        # Several specs clone through the same pool as --defaults/--catalog.
        # This is not only a convenience: `xargs boost_cli tap < list` hands
        # every line to ONE invocation, and rejecting the extras is how the
        # shards workflow tapped nothing — argparse errored, `|| true`
        # swallowed it, and the job died three steps later on "no taps
        # configured". A multi-spec surface makes the natural script correct.
        rc |= _tap_all(list(args.spec), jobs=args.jobs, curated=args.curated,
                       tapped=tapped)
    _print_tap_next_step(tapped)
    # Refresh the TAB-completion name cache so `boost install <TAB>` sees
    # whatever this call just tapped instead of the pre-tap snapshot.
    complete.refresh_names()
    return rc


def _print_tap_next_step(tapped: list[tuple[str, int]]) -> None:
    """Close a successful tap the way `install` closes: a summary and one step.

    `boost tap --defaults` ended on its last `✓ tapped …` row and said nothing
    else, so the command every newcomer-facing hint routes to was the one
    command that never named what to do next — while `install`, which a user
    only reaches after finding their way here, closes with a framed box.

    Only what actually landed is summarised, and a run that added nothing to
    search prints nothing: when every clone failed the per-tap warnings above
    stay the report of what went wrong, and when the registries held no items
    "next: boost search <topic>" would send the user to an empty catalog.
    """
    if not sum(n for _name, n in tapped):
        return
    print(out.panel([registry.tap_summary(tapped),
                     out.role("next: boost search <topic>", "muted")],
                    title="tapped", hue="green"))


def _untap_one(name: str, force: bool) -> int:
    """Remove one tap, warning on and confirming past live dependents.

    One tap's failure (unknown name, declined confirmation) never costs the
    rest of a multi-name `untap` its removal, matching `tap`'s own multi-SPEC
    guarantee that one registry's failure never costs another its clone.
    """
    try:
        tap = registry.get(name)
    except BoostError as exc:
        out.warn("could not untap %s: %s" % (name, exc.message),
                 stream=sys.stderr)
        return 1
    labels = [n if kind == "skill" else "%s (%s)" % (n, kind)
              for kind, n in registry.dependents(tap.name)]
    labels += ["%s (project)" % n
               for n in registry.project_dependents(tap.name)]
    if labels:
        out.warn("%d installed item(s) from %s: %s"
                 % (len(labels), tap.name, ", ".join(labels)))
        out.warn("installed items keep working but lose their update source")
        if not force and not out.confirm("untap %s anyway?" % tap.name):
            out.info("cancelled")
            return 1
    if labels:
        # The last moment its URL is known: recorded on the rows that came
        # from it, a later tap of another repo under this name reads as the
        # source change it is, and `boost drift` can re-tap from it.
        store.backfill_tap_urls()
    registry.remove(tap.name)
    complete.refresh_names()
    journal.log("untap", tap.name)
    out.ok("untapped %s" % tap.name)
    return 0


def cmd_untap(argv) -> int:
    """boost untap NAME... [--force]"""
    p = cliparse.parser(
        prog="boost untap",
        description="Remove a registry tap")
    p.add_argument("name", type=util.nonempty_str, nargs="+",
                   help="tap name(s) (owner/repo or short alias) — several "
                        "at once remove one invocation per tap")
    p.add_argument("-f", "--force", action="store_true",
                   help="skip the confirmation prompt (only shown when "
                        "other installed items depend on this tap)")
    p.add_argument("-y", "--yes", action="store_true", help=argparse.SUPPRESS)
    args = p.parse_args(argv)

    force = args.force or args.yes
    # A name given twice is one tap: removing it twice warned "no such tap"
    # about the tap the first pass had just removed.
    names = list(dict.fromkeys(args.name))
    # Every name unknown is a failed command, reported the way `update
    # nonesuch` reports it; a partial failure keeps the per-name warning so
    # the taps that did resolve still get removed.
    failures: list[BoostError] = []
    for name in names:
        try:
            registry.get(name)
        except BoostError as exc:
            failures.append(exc)
    if failures and len(failures) == len(names):
        if len(failures) == 1:
            raise failures[0]
        raise _untap_failures(failures)
    rc = 0
    for name in names:
        rc |= _untap_one(name, force)
    return rc


def _untap_failures(failures: list[BoostError]) -> BoostError:
    """One error for several names that all failed, each in its own words.

    ``registry.get`` refuses an ambiguous name too, and a summary that called
    every failure "no such tap" said that about ``skills`` while two taps
    answered to it, and dropped each name's did-you-mean. The unknown names
    still share one "no such tap:" clause; every hint is kept, once.
    """
    prefix = "no such tap: "
    parts: list[str] = []
    missing: list[str] = []
    for exc in failures:
        if exc.message.startswith(prefix):
            if not missing:
                parts.append("")            # the clause's place, filled below
            missing.append(exc.message.removeprefix(prefix))
        else:
            parts.append(exc.message)
    message = "; ".join(p or prefix + ", ".join(missing) for p in parts)
    hint = "; ".join(dict.fromkeys(e.hint for e in failures if e.hint))
    return BoostError(message, hint=hint or None)


def _tap_updated(tap: registry.Tap,
                 days: commitdates.CommitDays) -> str | None:
    """ISO date/timestamp a tap was last known to change, else ``None``.

    Full precision, unnarrowed: a clone answers with git's `--date=short`
    day (from ``days``, which remembers it by commit), a cache-only tap with
    the ISO timestamp it actually recorded, and an unreadable one with
    ``None`` rather than the ``"?"`` the table prints. All three are the
    machine values `boost taps --json` publishes — narrowing or humanizing
    them here would discard information the JSON caller asked for.
    `_tap_updated_display` does both for the table.
    """
    if tap.is_cloned:
        with suppress(BoostError):
            day = days.day(tap.path)
            if day:
                return day
    try:
        data = json.loads(tap.cache_file.read_text(encoding="utf-8"))
        return data.get("generated") or None
    except (OSError, ValueError):
        return None


def _tap_updated_display(raw: str | None) -> str:
    """Table rendering of :func:`_tap_updated`'s machine value.

    Narrows a cache timestamp to the same `YYYY-MM-DD` a clone's git date
    already is (`util.iso_date` mirrors `--date=short`). Not `rel_time`: a
    relative "3h ago" beside git dates in one column is exactly the two-format
    UPDATED mix this pair exists to avoid — and the narrowing happens here,
    not in `_tap_updated`, so `--json` keeps the timestamp's full precision.
    """
    return util.iso_date(raw) if raw else "?"


# The UPDATED cell of a tap whose clone directory is gone. Same width as the
# YYYY-MM-DD it replaces, so the column does not move.
NOT_CLONED = "not cloned"

#: How many `git log -1` children `boost taps` keeps running at once. One per
#: tap, serially, was ~6 s of the command on a 471-tap install (measured
#: inside the macOS sandbox, which inflates spawns): 5.91 s serial, 0.95 s at
#: eight, 0.80 s at sixteen, identical output. Local and short, so not
#: `registry.tap_jobs`, which is a politeness bound on someone else's server.
DATE_JOBS = 8


def _undated_cell(cloned: bool, pin: str | None) -> str | None:
    """The UPDATED cell of a row that does not print a date, else ``None``.

    A pinned tap reads as its commit rather than its date: the date of a
    clone held still is not what the user needs to know about it, and a tap
    that `boost update` deliberately skips should say why on the line the
    user is already reading. A tap with no clone at all outranks both: its
    row is served from the cached catalogue (`catalog.load_tap` keeps a
    stale cache on purpose), and a date there vouched for a clone that
    `boost doctor` was simultaneously reporting missing.

    `cmd_taps` asks this before reading a date as well as when it prints the
    cell, so the two cannot drift: a date read for a row that prints
    something else is thrown away -- for a pinned clone, a `git log` spawned
    for nothing, 285 of 471 on a real install.
    """
    if not cloned:
        return NOT_CLONED
    if pin:
        return "@%s" % pin[:7]
    return None


def _tap_dates(taps: list[registry.Tap],
               clones: list[Path]) -> list[str | None]:
    """:func:`_tap_updated` for each tap, in order, :data:`DATE_JOBS` at once.

    `pool.map` yields in call order whatever the completion order (the
    guarantee `registry.add_many` relies on), so a date lands on its own row.
    The commit-day memo is read once before the pool starts and written once
    after it finishes, on this thread; ``clones`` is every clone the memo may
    keep an entry for, including the pinned ones the table does not date.
    """
    if not taps:
        return []
    days = commitdates.CommitDays.load()
    with ThreadPoolExecutor(max_workers=min(DATE_JOBS, len(taps))) as pool:
        dates = list(pool.map(_tap_updated, taps,
                              itertools.repeat(days, len(taps))))
    days.save(clones)
    return dates


def cmd_taps(argv) -> int:
    """boost taps [--json]"""
    p = cliparse.parser(
        prog="boost taps",
        description="List all configured registry taps")
    p.add_argument("--json", action="store_true",
                   help="machine-readable output")
    args = p.parse_args(argv)

    # Every catalogue is loaded before any date is read, as the serial loop
    # did tap by tap: a rescan rewrites the cache file `_tap_updated` falls
    # back to when git has no answer.
    loaded = [(tap, len(catalog.load_tap(tap)), tap.is_cloned)
              for tap in registry.list_taps()]
    # A date is read only where the output prints one: every row of --json,
    # and the table's rows that `_undated_cell` leaves to a date.
    wanted = [i for i, (tap, _n, cloned) in enumerate(loaded)
              if args.json or _undated_cell(cloned, tap.pin or None) is None]
    clones = [tap.path for tap, _n, cloned in loaded if cloned]
    dates = dict(zip(wanted, _tap_dates([loaded[i][0] for i in wanted],
                                        clones),
                     strict=True))
    taps = []
    total = 0
    for i, (tap, n, cloned) in enumerate(loaded):
        total += n
        taps.append({"name": tap.name, "url": tap.url, "curated": tap.curated,
                     # "items", not "skills": a tap can carry rules and
                     # workflows too (see `cmd_tap`, which already prints
                     # "items" for the same count). "skills" stays as a
                     # deprecated alias so an existing JSON consumer of
                     # `boost taps --json` does not break.
                     "items": n, "skills": n,
                     "updated": dates.get(i), "pin": tap.pin or None,
                     "cloned": cloned})
    if args.json:
        print(json.dumps(taps, indent=2))
        return 0
    if not taps:
        print(out.empty_state(
            "no taps configured",
            hint=registry.empty_state_hint(),
            wrap=True))
        return 0
    # A pinned clone reads as its commit and a missing one as NOT_CLONED
    # (`_undated_cell` says why); every other row reads as its date.
    rows = [(t["name"], str(t["items"]),
             _undated_cell(cast(bool, t["cloned"]),
                           cast("str | None", t["pin"]))
             or _tap_updated_display(cast("str | None", t["updated"])),
             "★" if t["curated"] else "", out.role(_tilde(t["url"]), "muted"))
            for t in taps]
    # NAME is the argument `untap`/`update` take; the URL beside it is chrome
    # that every row repeats, so it is what a narrow pane should spend.
    out.table(rows, headers=("NAME", "ITEMS", "UPDATED", "", "URL"),
              keep=("NAME",))
    print()
    uncloned = sum(1 for t in taps if not t["cloned"])
    out.dim("%d tap%s · %d item%s%s"
            % (len(taps), _s(len(taps)), total, _s(total),
               " · %d %s" % (uncloned, NOT_CLONED) if uncloned else ""))
    if any(t["pin"] and t["cloned"] for t in taps):
        out.dim("@sha = pinned; `boost update` skips it")
    if uncloned:
        out.dim("%s = listed from its cached catalogue; `boost update` "
                "clones it" % NOT_CLONED)
    return 0


def _outdated_display(r: dict, configured: frozenset[str] = frozenset()) -> str:
    """Table rendering of one `cmd_outdated` row's machine fields.

    ``reason``/``latest``/``latest_commit`` are the JSON-facing values;
    everything a human reads (the "(content changed)" wording, the short
    commit) is derived here so the two representations can't drift apart.
    ``configured`` names the taps still configured: a missing row from one of
    them was removed upstream, which is what the footer calls it too.
    """
    if r["reason"] == staleness.SOURCE_MISSING:
        return (staleness.OUTDATED_REMOVED_UPSTREAM if r["tap"] in configured
                else staleness.OUTDATED_SOURCE_MISSING)
    if r["reason"] == staleness.SOURCE_CHANGED:
        return staleness.OUTDATED_SOURCE_CHANGED
    if r["reason"] == staleness.NOT_CLONED:
        return staleness.OUTDATED_NOT_CLONED
    latest = r["latest"] or "?"
    if r["reason"] == staleness.DOWNGRADE:
        return "%s (older than installed)" % latest
    if r["reason"] == staleness.CONTENT:
        return ("%s (%s)" % (latest, r["latest_commit"])
                if r["latest_commit"] else "%s (content changed)" % latest)
    return latest


def _outdated_qualifier(r: dict) -> str:
    """NAME-column suffix for a non-skill kind and for a project install.

    The project mark is what tells two rows of one name apart when a skill is
    installed in both scopes, and it says which command refreshes it.
    """
    tags = [r["kind"]] if r["kind"] != "skill" else []
    if r.get("scope") == scopes.SCOPE_PROJECT:
        tags.append(scopes.SCOPE_PROJECT)
    return " (%s)" % ", ".join(tags) if tags else ""


def _outdated_holds(r: dict) -> str:
    """INSTALLED-column suffix naming what holds the row where it is.

    `boost update` skips a pinned or quarantined item and an item with local
    edits ("has local edits — update skipped"), so a row showing none of the
    three read as a plain upgrade that the next run would take.
    """
    tags = [tag for tag, on in (("pinned", r["pinned"]),
                                ("quarantined", r["quarantined"]),
                                ("local edits", r["local_edits"])) if on]
    return " (%s)" % ", ".join(tags) if tags else ""


def _held_by_edits(reason: str | None, kind: str, name: str, lk: dict,
                   base=None) -> bool:
    """Whether `boost update` would hold this row back for its local edits.

    Asked only of a row with an upgrade to take, so `outdated` hashes no copy
    it has nothing to say about -- and the question is `boost update`'s own
    (:func:`integrity.locally_edited`), so the two cannot disagree. Update
    checks quarantine, then the pin, then the edits: a quarantined or pinned
    row is held by that first (an `evolve --apply` revision is pinned *and*
    reads as edited), so it is not reported as held by its edits.
    """
    if (reason not in (staleness.VERSION, staleness.CONTENT,
                       staleness.DOWNGRADE)
            or lk.get("quarantined") or lk.get("pinned")):
        return False
    return integrity.locally_edited(kind, name, lk, base=base)


def _held_tap_reason(tap_name: str, lk: dict,
                     memo: dict[str, registry.Tap | None]) -> str | None:
    """Why a row of a *configured* tap cannot be compared at all, else None.

    The tap now naming another repository than the lock recorded is
    source-changed — its same-named item is not this one's upstream, and
    calling it an update is how `boost update` replaced a skill with an
    unrelated one. A configured tap with no clone is not-cloned: `boost
    update` clones it, which "removed upstream" told the user it could not.
    Source-changed is checked first, because cloning would fetch the other
    repository. An unconfigured tap returns None and is reported by the
    caller's own source-missing path. ``memo`` caches one lookup per tap.
    """
    if tap_name not in memo:
        try:
            memo[tap_name] = registry.get(tap_name)
        except BoostError:
            memo[tap_name] = None
    tap = memo[tap_name]
    if tap is None:
        return None
    if registry.source_changed(lk, tap):
        return staleness.SOURCE_CHANGED
    if not tap.is_cloned:
        return staleness.NOT_CLONED
    return None


def cmd_outdated(argv) -> int:
    """boost outdated [--json] [--exit-code]"""
    p = cliparse.parser(
        prog="boost outdated",
        description="Show skills, rules & workflows with available updates")
    p.add_argument("--json", action="store_true",
                   help="machine-readable output")
    # A CI step could not fail on "1 outdated" without parsing the table:
    # the report always exited 0.
    p.add_argument("--exit-code", action="store_true",
                   help="exit with 1 if any item is listed (pinned and held "
                        "ones too) and 0 if none is, like `git diff "
                        "--exit-code` — for gating CI")
    args = p.parse_args(argv)
    # A corrupt lock reads as an empty one, which answered "everything up to
    # date" at exit 0 — `--exit-code` passing a CI gate for the wrong reason.
    # The repo's own lock too: a CI runner's HOME has no user lock at all.
    integrity.require_readable_locks()

    results = []
    heads = {}  # tap name -> HEAD commit ("" when unknown)
    tap_memo: dict[str, registry.Tap | None] = {}
    # Read once and passed to every lookup: `find(name)` alone re-validates
    # every tap's cache per call, which over 308 installed skills and 460
    # taps was a third of this command. Only the taps the lock rows name:
    # every match is filtered to its row's own tap, and reading them all
    # rescanned every stale cache on the machine after an upgrade.
    entries = integrity.installed_tap_entries()
    # Both locks: a `--local` skill is recorded only in the repo's own, and
    # walking the user lock alone answered "everything up to date" in the
    # directory where `boost info` said the same skill had an update.
    for name, lk, scope, _base in integrity.installed_skill_rows():
        tap_name = lk.get("tap", "local")
        if tap_name == "local":
            continue
        held = _held_tap_reason(tap_name, lk, tap_memo)
        if held:
            results.append({"name": name, "kind": "skill",
                            "installed": str(lk.get("version") or "0.0.0"),
                            "latest": None, "reason": held,
                            "latest_commit": None,
                            "tap": tap_name, "pinned": bool(lk.get("pinned")),
                            "quarantined": bool(lk.get("quarantined")),
                            "local_edits": False, "scope": scope})
            continue
        # Skills only: a same-named workflow upstream is not this skill's
        # update, and listing it as one sent `boost update` to "upgrade" it.
        matches = [e for e in catalog.find(name, entries=entries)
                   if e["tap"] == tap_name and e.get("kind", "skill") == "skill"]
        if not matches:
            # The tap is untapped, or dropped this entry entirely — same
            # condition the rule/workflow loop below reports honestly, so a
            # skill shouldn't just vanish from the table.
            results.append({"name": name, "kind": "skill",
                            "installed": str(lk.get("version") or "0.0.0"),
                            "latest": None,
                            "reason": staleness.SOURCE_MISSING,
                            "latest_commit": None,
                            "tap": tap_name, "pinned": bool(lk.get("pinned")),
                            "quarantined": bool(lk.get("quarantined")),
                            "local_edits": False, "scope": scope})
            continue
        entry, _warning = catalog.select_lock_source(matches, lk)
        entry = cast(dict, entry)             # matches is non-empty above
        latest = str(entry.get("version") or "0.0.0")
        installed_v = str(lk.get("version") or "0.0.0")
        head, src_sha, src_missing, exec_changed = "", None, False, False
        if not util.semver_gt(latest, installed_v):
            if tap_name not in heads:
                # Configured and cloned: `_held_tap_reason` returned above
                # for every other configured tap.
                tap = tap_memo.get(tap_name)
                heads[tap_name] = (gitutil.head_commit(tap.path)
                                   if tap is not None else "")
            head = heads[tap_name]
            if head and head != lk.get("commit"):
                try:
                    src_sha = store.skill_source_sha(entry)
                except BoostError:
                    src_missing = True
                else:
                    exec_changed = store.source_exec_changed(
                        entry, lk, integrity.project_skill_dir(lk, _base)
                        if scope == scopes.SCOPE_PROJECT
                        else store.skill_store_dir(name))
        base = {"name": name, "kind": "skill", "installed": installed_v,
                "tap": tap_name, "pinned": bool(lk.get("pinned")),
                "quarantined": bool(lk.get("quarantined")),
                "local_edits": False, "scope": scope}
        if src_missing:
            results.append(base | {"latest": None,
                                   "reason": staleness.SOURCE_MISSING,
                                   "latest_commit": None})
        else:
            reason = staleness.rewound(staleness.upstream_reason(
                installed_v, latest, lk.get("commit", ""), head,
                lk.get("sha256", ""), src_sha, exec_changed),
                installed_v, latest, pinned=bool(lk.get("pinned")))
            base["local_edits"] = _held_by_edits(
                reason, "skill", name, lk,
                _base if scope == scopes.SCOPE_PROJECT else None)
            if reason == staleness.VERSION:
                results.append(base | {"latest": latest,
                                       "reason": staleness.VERSION,
                                       "latest_commit": None})
            elif reason in (staleness.CONTENT, staleness.DOWNGRADE):
                results.append(base | {"latest": latest, "reason": reason,
                                       "latest_commit": head[:7]})

    # Rules/workflows have no store dir — their staleness signal is the lock's
    # source sha256 against the tap's current source file (the comparison
    # `boost update` itself uses before re-materializing).
    for kind, section in (("rule", lockfile.installed_rules()),
                          ("workflow", lockfile.installed_workflows())):
        for name, lk in sorted(section.items()):
            tap_name = lk.get("tap", "local")
            if tap_name == "local":
                continue
            installed_v = str(lk.get("version") or "0.0.0")
            base = {"name": name, "kind": kind, "installed": installed_v,
                    "tap": tap_name, "pinned": bool(lk.get("pinned")),
                    "quarantined": bool(lk.get("quarantined")),
                    "local_edits": False,
                    "scope": lk.get("scope") or scopes.SCOPE_USER}
            held = _held_tap_reason(tap_name, lk, tap_memo)
            if held:
                results.append(base | {"latest": None, "reason": held,
                                       "latest_commit": None})
                continue
            tap = tap_memo[tap_name]
            if tap is None:
                results.append(base | {"latest": None,
                                       "reason": staleness.SOURCE_MISSING,
                                       "latest_commit": None})
                continue
            # The one comparison `boost info` makes too, so the two cannot
            # disagree about whether a rule or workflow has an update.
            reason, r_latest = installedview.update_of(
                kind, lk, tap, catalog.find(name, entries=entries))
            if reason is None:
                continue
            reason = staleness.rewound(reason, installed_v, r_latest,
                                       pinned=bool(lk.get("pinned")))
            base["local_edits"] = _held_by_edits(reason, kind, name, lk)
            # Rules/workflows carry no tap-HEAD commit here (only a source-file
            # sha comparison), so `latest_commit` stays unset — `_outdated_display`
            # falls back to the same "(content changed)" wording skills used to
            # spell out by hand, rather than a second ad-hoc string.
            results.append(base | {"latest": r_latest, "reason": reason,
                                   "latest_commit": None})

    # Every row is something the report calls outdated, a held one included.
    rc = 1 if args.exit_code and results else 0
    if args.json:
        print(json.dumps(results, indent=2))
        return rc
    if not results:
        out.ok("everything up to date")
        return rc
    # A missing row whose tap is still configured lost the item upstream;
    # re-tapping it would restore nothing, so it is worded and counted apart.
    configured = frozenset(t.name for t in registry.list_taps())
    # Both version columns are a tap's frontmatter: display copies only.
    results = out.plain_fields(results)
    rows = [(r["name"] + _outdated_qualifier(r),
             r["installed"] + _outdated_holds(r),
             _outdated_display(r, configured), r["tap"]) for r in results]
    # NAME is what `boost update`/`upgrade` take.
    out.table(rows, headers=("NAME", "INSTALLED", "LATEST", "TAP"),
              whole=("NAME",))
    print()
    missing = [r for r in results if r["reason"] == staleness.SOURCE_MISSING]
    removed = [r for r in missing if r["tap"] in configured]
    # The removed rows `boost update --prune` may take: it keeps a repo,
    # pinned or quarantined one, so the footer must not offer it for those.
    prunable = sum(1 for r in removed if staleness.prune_offered(
        r, project=r["scope"] == scopes.SCOPE_PROJECT))
    reasons = [r["reason"] for r in results]
    # Only a row `boost update` would otherwise take is held by these two: a
    # rewound or missing row is already counted under its own reason.
    upgrades = [r for r in results
                if r["reason"] in (staleness.VERSION, staleness.CONTENT)]
    out.dim(staleness.outdated_footer(
        len(results), len(missing), len(removed), prunable=prunable,
        source_changed=reasons.count(staleness.SOURCE_CHANGED),
        not_cloned=reasons.count(staleness.NOT_CLONED),
        downgrade=reasons.count(staleness.DOWNGRADE),
        quarantined=sum(1 for r in upgrades if r["quarantined"]),
        local_edits=sum(1 for r in upgrades if r["local_edits"])))
    return rc


#: `--show` prints a table, not the full manifest — `--json` already carries
#: every row, so this exists to keep the table on a screen, not to hide data.
_SHOW_ROW_CAP = 20


def cmd_catalog(argv) -> int:
    """boost catalog --export FILE | --import FILE [--json]"""
    p = cliparse.parser(
        prog="boost catalog",
        description="Share the tapped catalogue so others skip the clone")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--export", type=util.nonempty_str, metavar="FILE",
                      help="write every tapped registry's catalogue to FILE")
    mode.add_argument("--import", type=util.nonempty_str, metavar="FILE", dest="import_",
                      help="merge a catalogue bundle into this machine")
    mode.add_argument("--show", type=util.nonempty_str, metavar="FILE",
                      help="describe a bundle without importing it")
    p.add_argument("--json", action="store_true", dest="as_json",
                   help="machine-readable output")
    args = p.parse_args(argv)

    from ..core import catalogbundle

    if args.show:
        manifest = catalogbundle.read_manifest(Path(args.show))
        if args.as_json:
            print(json.dumps(manifest, indent=2))
            return 0
        out.heading("catalogue bundle %s" % args.show)
        out.info("built %s · %d taps · %s entries"
                 % (manifest.get("generated", "?"),
                    len(manifest.get("taps") or []),
                    "{:,}".format(int(manifest.get("entries") or 0))))
        manifest_taps = manifest.get("taps") or []
        rows = [(t.get("name", "?"), str(t.get("entries", "?")),
                 (t.get("commit") or "")[:7])
                for t in manifest_taps[:_SHOW_ROW_CAP]]
        if rows:
            out.table(rows, headers=("TAP", "ENTRIES", "COMMIT"))
        if len(manifest_taps) > _SHOW_ROW_CAP:
            out.dim("… and %d more (use --json for the full list)"
                    % (len(manifest_taps) - _SHOW_ROW_CAP))
        return 0

    if args.export:
        stats = catalogbundle.export_bundle(Path(args.export))
        if args.as_json:
            print(json.dumps(stats, indent=2))
            return 0
        out.ok("packed %d taps · %s entries · %.1f MB → %s"
               % (stats["taps"], "{:,}".format(stats["entries"]),
                  stats["bytes"] / 1e6, stats["path"]))
        if stats["skipped"]:
            # Configured but not yet built. Named rather than counted: the
            # reader needs to know WHICH registry the receiver will not get.
            out.warn("skipped %d tap(s) with no built catalogue: %s"
                     % (len(stats["skipped"]), ", ".join(stats["skipped"][:5])))
        out.dim("the receiver runs `boost catalog --import <file>` — no clone, "
                "no re-tap")
        return 0

    stats = catalogbundle.import_bundle(Path(args.import_))
    # Skipping a catalogue is a warning while anything else came in, and a
    # failure when it leaves nothing.
    rc = 1 if stats["conflicts"] and not stats["files"] else 0
    if args.as_json:
        print(json.dumps(stats, indent=2))
        return rc
    for c in stats["conflicts"]:
        out.warn("skipped %s: the bundle has it from %s, but tap %s here is "
                 "%s — run `boost untap %s` and import again to take the "
                 "bundle's" % (c["name"], c["url"], c["held_by"],
                               c["held_url"], util.shell_arg(c["held_by"])),
                 stream=sys.stderr, wrap=True)
    if rc:
        out.warn("nothing imported", stream=sys.stderr)
        return rc
    out.ok("imported %d catalogue file(s) · %s entries · %d new tap(s)"
           % (stats["files"], "{:,}".format(stats["entries"]), stats["added"]))
    local_added = stats.get("local_added") or []
    if local_added:
        # These clone fine right now — the catalogue is already on disk — but
        # `boost update`/`--force` on one of them will fail the moment the
        # exporting machine's directory is gone, and there is nothing in a
        # local path to warn the receiver of that on its own.
        out.warn("%d tap(s) point at a directory on the exporting machine, "
                 "not a clonable URL: %s — `boost update` on these will fail "
                 "once that path is gone"
                 % (len(local_added), ", ".join(local_added[:5])))
    out.dim("`boost search` works now; `boost install` clones just the one "
            "registry it needs")
    return 0
