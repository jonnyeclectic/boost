# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Shared fixtures for the boost test suite.

Every test runs against a throwaway $HOME so nothing can touch the real
environment. Functional tests drive the CLI IN-PROCESS via boost_cli.cli.main
so the command modules count toward coverage.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import _tapped_support
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# The directory pytest was started from, captured before any fixture can chdir.
# Under the mutation gate that is `mutants/`, not the checkout — see
# :func:`watched_roots`.
_START_DIR = Path.cwd()

# The real home directory, captured now: `checkout_root` stops there the way
# `scopes.project_root` does, and by the time the guard first runs the `sandbox`
# fixture has already pointed `$HOME` at a tempdir.
_REAL_HOME = Path(os.environ.get("HOME") or Path.home())

# Whether this Python's sqlite3 can load extensions at all; see `sandbox`.
SQLITE_LOADS_EXTENSIONS = hasattr(sqlite3.Connection, "enable_load_extension")

# A name joined into probe paths that are never read, only stat-ed. It has to
# satisfy `util.is_safe_component` and the skill-name rule, so it cannot be a
# marker like "<probe>".
_PROBE_NAME = "boost-repo-guard-probe"

# What `scopes.PROJECT_MARKERS` looks for, duplicated rather than imported so
# the guard keeps working if a mutant deletes that constant. `.git` is a *file*
# in a worktree and a directory in a plain clone, so this is `exists`, not
# `is_dir`.
_VCS_MARKERS = (".git", ".hg", ".svn")


def checkout_root(start, home=None):
    """The working tree ``start`` sits in — the same answer `scopes` computes.

    `scopes.resolve_base` walks *up* from the cwd for a VCS marker, so this has
    to as well or the guard watches a directory nothing writes to. It matters
    because `ROOT` cannot be trusted for this: mutmut copies `tests/` into
    `mutants/` and runs the suite from there, so under the mutation gate
    ``Path(__file__).parent.parent`` is ``<checkout>/mutants`` — the one run
    where a stray project install is most likely, and the one where deriving
    the checkout from `__file__` silently stops naming the checkout.

    **The walk stops at ``$HOME``**, exactly where `scopes.project_root` stops
    and for the same reason: dotfile setups make ``~/.git`` common, and no
    scope-resolved writer can put a project install at ``$HOME`` — that is what
    that stop guarantees. Without it, running `pytest` from a directory under a
    dotfiles repo makes the guard fingerprint the live ``~/.claude``,
    ``~/.codex`` and ``~/.boost`` trees, so a `boost install` in another
    terminal, or Claude Code rewriting its own ``settings.json``, fails
    whichever test happened to be running — an accusation against an innocent
    test, in exchange for watching a tree nothing under test can write to.

    Falls back to ``start`` when there is no marker above it, which is what a
    `pytest` run from an unpacked sdist looks like.
    """
    start = Path(start)
    home = Path(home) if home is not None else _REAL_HOME
    for d in (start, *start.parents):
        if d == home:
            break
        if any((d / m).exists() for m in _VCS_MARKERS):
            return d
    return start


def watched_roots(*candidates) -> list[Path]:
    """The working trees a stray project-scope write could land in.

    More than one, because the writers disagree about what "the project" is.
    `scopes.resolve_base` walks *up* for a VCS marker, so under the mutation
    gate — which runs the suite from `mutants/` inside the checkout — a project
    install lands at the **repo** root. A cwd-relative writer such as
    `claude_settings.settings_path("project")` — whose ``project_dir`` defaults
    to ``Path.cwd()`` (`boost_cli/core/claude_settings.py`) — lands in
    `mutants/` itself. Both are therefore reachable from one run, and watching
    only the one `__file__` names would miss whichever the escape used.

    Deduplicated in the order given, so the caller decides which is reported
    first and a `mutants/`-shaped run costs one extra root rather than two
    copies of the same one.
    """
    seen, out = set(), []
    for c in candidates:
        p = Path(c)
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def agent_specs() -> dict:
    """The agent table the guard probes: ``DEFAULTS`` plus whatever is live.

    ``DEFAULTS`` is the floor, so the guard means the same thing on every
    machine and an agent someone disabled locally is still one the suite can
    write to. The developer's own ``config.json`` is merged **over** it,
    because `store.install` iterates the live table: an agent added by hand is
    one boost writes to under project scope and would otherwise be the one
    place the guard is blind.

    Best-effort and never raises. `config.load` reads a user-editable file and
    `paths.expand` raises `BoostError` for an unresolvable ``${VAR}`` — a state
    CLAUDE.md says boost deliberately tolerates. Letting either propagate out
    of an autouse fixture would turn one developer's config into a setup error
    on every test in the suite. Raw rows are used rather than
    `agents.known_agents`, so nothing is expanded and no environment is read.
    """
    from boost_cli.core import config
    specs = dict(config.DEFAULTS["agents"])
    try:
        live = config.load().get("agents")
        if isinstance(live, dict):
            specs.update({n: s for n, s in live.items()
                          if isinstance(s, dict) and s.get("dir")})
    except Exception:
        # Bare, and deliberately: this runs in an autouse fixture, so any
        # exception here is a setup error on every test in the suite.
        pass
    return specs


def _probe_dotdir(spec) -> str:
    """`agents.project_dotdir`, off a raw spec row and without reading config.

    Pinned against the real one by `test_repo_root_guard.py`. Inlined because
    the real one calls `known_agents()`, which calls `paths.expand` on every
    agent's dir — see :func:`agent_specs` for why that cannot happen here.
    """
    declared = spec.get("project_dir") or ""
    if declared in ("", ".", "..") or "/" in declared or "\\" in declared:
        return Path(str(spec["dir"])).parent.name
    return declared


def project_scope_probes(root, specs=None) -> list[Path]:
    """Paths under ``root`` that a project-scope write materializes.

    Every entry is produced by *calling the writer's own path function* with
    ``base=root`` rather than by spelling the layout out here. A hardcoded list
    would be wrong the first time an agent, a hook host or a workflow slot is
    added — and wrong silently, since what it guards is an absence.

    The agent set is :func:`agent_specs` — ``DEFAULTS`` merged under the live
    config — and ``specs`` overrides it so a test can pin the derivation
    against a table that does not vary by machine.

    What this covers is project *scope*, not every cwd-relative write. A few
    commands join straight onto ``Path.cwd()`` (`boost distill` writes
    ``<cwd>/<name>.SKILL.md`, `boost bmad` takes the cwd as its project base),
    and those land outside every probe here. The `sandbox` fixture's chdir is
    what contains them; this is the backstop for the scope-resolved writers,
    which are the ones that reach a checkout the cwd is not even inside.
    """
    from boost_cli.core import (
        claude_settings,
        hookhost,
        projectlock,
        rules,
        scopes,
        store,
        workflows,
    )
    root = Path(root)
    if specs is None:
        specs = agent_specs()
    # The lock file, and the directory holding it: a test that writes the lock
    # and removes the file in its own cleanup leaves `<root>/.boost/` behind,
    # gitignored, with before == after == absent. The directory also covers
    # `projectlock`'s corrupt-file quarantine sibling.
    probes: list[Path] = [projectlock.lock_path(root),
                          projectlock.lock_path(root).parent]

    for name, spec in specs.items():
        if not spec.get("project_scope", True):
            continue          # antigravity: no repo-local path to watch
        skills_dir = Path(str(spec["dir"]))
        dotdir = _probe_dotdir(spec)
        probes.append(scopes.agent_root(skills_dir, root, dotdir)
                      / skills_dir.name)
        mode, target = rules.rule_target(name, skills_dir, _PROBE_NAME,
                                         base=root, dotdir=dotdir)
        # A context-file rule edits a file that already exists and that every
        # agent working this repo loads as instructions, so that one is watched
        # by content; a rules-dir rule creates a file, so watch the directory.
        probes.append(target if mode == rules.MODE_CLAUDE else target.parent)
        probes.extend(
            workflows.workflow_target(skills_dir, slot, _PROBE_NAME,
                                      base=root, agent=name,
                                      dotdir=dotdir).parent
            for slot in (workflows.SLOT_COMMANDS, workflows.SLOT_AGENTS))

    probes.extend(
        claude_settings.settings_path("project", project_dir=root, host=host)
        for host in hookhost.hosts())
    # `<root>/.mcp.json`, named rather than derived, and the standing exception
    # to "a new target is covered by adding it to a table": `store.
    # project_mcp_sidecar` is joined straight onto the base by
    # `register_project_mcp`/`unregister_project_mcp`, so no table mentions it.
    # A stray project install is still *detected* without it — both writers sit
    # beside a `projectlock` write, which is probed — but this is the artifact
    # that is committable and shows up in `git status`, so leaving it out of
    # the report means the developer cleans up everything the guard names and
    # still commits one file.
    probes.append(store.project_mcp_sidecar(root))

    seen, unique = set(), []
    for p in probes:
        if p not in seen:
            seen.add(p)
            unique.append(p)
    return unique


def _dir_entries(d):
    """``name|kind[|target|size|mtime_ns]`` for each immediate entry of ``d``.

    A symlink carries its *target*, not just its name, for the same reason a
    file carries its size: `store.install` under project scope links
    ``<root>/.claude/skills/<name>`` into the canonical store, so a reinstall
    that re-points an existing link changes nothing a name-only listing can
    see. It is read with `os.readlink` rather than `resolve()` — one syscall,
    no walk, and a broken link answers instead of vanishing.
    """
    out = []
    with os.scandir(d) as it:
        for e in it:
            if e.is_symlink():
                out.append("%s|l|%s" % (e.name, os.readlink(e.path)))
            elif e.is_dir():
                out.append("%s|d" % e.name)
            else:
                st = e.stat()
                out.append("%s|f|%d|%d" % (e.name, st.st_size, st.st_mtime_ns))
    return out


_CONTEXT_FILES: dict[str, object] = {}


def context_file_facts() -> tuple[frozenset[str], str]:
    """``(filenames, marker prefix)`` for the agents' shared context files.

    Both derived from `rules`, never spelled out, so a new context-file agent
    is covered the moment its row lands in `rules.CONTEXT_FILES` — and cached,
    because this is on the teardown path of every test.
    """
    if not _CONTEXT_FILES:
        from boost_cli.core import rules
        _CONTEXT_FILES["names"] = frozenset(
            n for pair in rules.CONTEXT_FILES.values() for n in pair)
        _CONTEXT_FILES["marker"] = rules.BLOCK_START.split("%s")[0]
    return _CONTEXT_FILES["names"], _CONTEXT_FILES["marker"]


def managed_blocks(path, marker) -> str:
    """The ``marker`` lines of ``path``, in order — boost's footprint in it.

    A context file (``CLAUDE.local.md``, ``GEMINI.md``, ``AGENTS.md``) is the
    one probe that is *prose a human edits*, and hashing the whole file makes
    every concurrent edit to it a test failure: `make check` runs for tens of
    minutes, so appending a line to `AGENTS.md` meanwhile fails one arbitrary
    test with "wrote project-scope state into a real working tree" and passes
    on the re-run, which is a flake in a required gate.

    `rules` brackets every block it writes in ``<!-- boost:rule:<name> ... -->``
    comments and strips exactly those on uninstall, so the marker lines are a
    complete record of what an install or uninstall did to the file, and
    nothing else in it can move them.
    """
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    return "\n".join(ln for ln in text.splitlines() if marker in ln)


def fingerprint_paths(paths) -> dict[str, str]:
    """``{path: fingerprint}`` for the ones that exist — absent means absent.

    A missing path is left out rather than mapped to ``""``, so it can never
    compare equal to a present-but-empty directory: a test that removed the
    last entry from a real ``.claude/skills`` has to read as a change.

    A probed **file** is fingerprinted by content — rather than mtime, because
    an idempotent rewrite is not a change and a guard that fires on one gets
    switched off. The exception is an agent **context file**, which is prose a
    human also edits: those are fingerprinted by their boost markers alone, see
    :func:`managed_blocks`.

    A probed **directory** is fingerprinted by its immediate entries, each as
    ``name|kind`` plus, for a regular file, its size and ``mtime_ns``, and for
    a symlink, its target. Not by name alone: `boost install <workflow>
    --local` writes
    ``<root>/.claude/commands/<name>.md``, and the probe is the ``commands``
    directory, so a *replacement* of a slash command the developer wrote by
    hand left the listing identical and the guard silent — the destructive
    case, which is the worse one. Size and mtime rather than content because
    this runs twice per test: it costs one `scandir` and no reads.

    Immediate entries rather than a walk, for the same reason — and because
    ``.claude/`` in a real checkout holds ``worktrees/``. The residual gap is a
    write *below* an entry that already exists (a ``--force`` reinstall over
    ``.claude/skills/<name>/``); catching that means hashing subtrees on every
    teardown, which is the cost this design exists to avoid.

    Never raises. It runs in teardown for every test, so one unreadable
    directory must not turn into three thousand errors.
    """
    import hashlib
    out: dict[str, str] = {}
    for p in paths:
        p = Path(p)
        try:
            if p.is_dir():
                out[str(p)] = "d:" + ",".join(sorted(_dir_entries(p)))
            elif p.exists():
                names, marker = context_file_facts()
                if p.name in names:
                    out[str(p)] = "m:" + managed_blocks(p, marker)
                else:
                    out[str(p)] = "f:" + hashlib.sha256(
                        p.read_bytes()).hexdigest()[:16]
            elif p.is_symlink():
                # Present, but neither `is_dir` nor `exists` says so: both
                # follow the link. A broken symlink planted at a probe path
                # would otherwise read as absent, which is the state the guard
                # compares against.
                out[str(p)] = "l:" + os.readlink(p)
        except OSError as exc:
            # Unreadable is still *present*, and the reason is stable across
            # the two calls, so it cancels out of the diff rather than
            # masquerading as a change.
            out[str(p)] = "e:%s" % exc.errno
    return out


_GUARD_PROBES: list[Path] = []


def guard_roots() -> list[Path]:
    """Every working tree the guard watches, checkout-first.

    Four candidates collapse to one or two in practice. `ROOT` is where this
    file sits; `checkout_root` of it is the tree that `scopes.resolve_base`
    would pick from there. Both again for `_START_DIR`, which is `ROOT` in an
    ordinary run and ``<checkout>/mutants`` under the mutation gate — where
    `ROOT` is *also* ``mutants``, because mutmut copies `tests/` in, so
    deriving the checkout from `__file__` alone watches neither the tree the
    install lands in nor, by coincidence, anything else that matters.
    """
    return watched_roots(checkout_root(ROOT), ROOT,
                         checkout_root(_START_DIR), _START_DIR)


def _guard_probes() -> list[Path]:
    """:func:`project_scope_probes` over :func:`guard_roots`, computed once."""
    if not _GUARD_PROBES:
        _GUARD_PROBES.extend(p for root in guard_roots()
                             for p in project_scope_probes(root))
    return _GUARD_PROBES


def repo_root_intruders(before: dict, after: dict) -> list[str]:
    """Paths whose fingerprint differs between two snapshots, sorted.

    Symmetric: a test that *deletes* the developer's ``.claude/settings.json``
    is the same class of bug and strictly worse than one that adds a file.
    """
    return sorted({k for k in set(before) | set(after)
                   if before.get(k) != after.get(k)})


def absolutize_source_paths(config) -> list:
    """Rewrite ``config.source_paths`` in place to absolute paths.

    Takes the config object rather than fetching it so the behaviour can be
    tested without mutmut installed. Returns the new list.
    """
    config.source_paths = [Path(p).resolve() for p in config.source_paths]
    return config.source_paths


#: Address space a mutant's test run may add on top of what it forked with.
#: A worker forks from mutmut's ~2.3 GB parent (VmHWM, measured in a
#: python:3.13-bookworm container) and ran at ~140 MB RSS on a local shard-5
#: run, so 3 GiB is ample -- and four workers each capped at it still fit a
#: 16 GB ubuntu-latest runner beside that parent.
MUTANT_HEADROOM = 3 << 30


def mutant_address_cap(mutant: str | None, mapped: int | None,
                       headroom: int = MUTANT_HEADROOM) -> int | None:
    """The ``RLIMIT_AS`` to set in a mutmut worker, or ``None`` for no cap.

    mutmut bounds a mutant by CPU and wall time only. A mutant that turns a
    loop's step into an assignment (``i += 1`` -> ``i = 1``) and appends as it
    spins grows ~0.45 GB/s, which fills a 16 GB runner well inside the ~70 s
    wall timeout its tests earn; GitHub then kills the whole job ("The runner
    has received a shutdown signal") and the shard reports nothing. Capped, the
    allocation raises ``MemoryError``, the test fails, and the mutant is
    recorded killed like any other.

    Only a run with a *mutant* active is capped -- mutmut's ``stats`` and
    clean-test passes and an ordinary ``pytest`` are not -- and the cap is
    relative to ``mapped``, the address space the worker already holds, since
    a fork inherits the parent's whole mapping. ``mapped`` is ``None`` where it
    cannot be read (no ``/proc``: macOS, which does not enforce
    ``RLIMIT_AS`` anyway).
    """
    if not mutant or "__mutmut_" not in mutant or mapped is None:
        return None
    return mapped + headroom


def _mapped_bytes() -> int | None:
    """This process's virtual size from ``/proc/self/statm``, or ``None``."""
    try:
        pages = int(Path("/proc/self/statm").read_text(encoding="ascii").split()[0])
    except (OSError, ValueError, IndexError):
        return None
    return pages * os.sysconf("SC_PAGE_SIZE")


def _cap_mutant_memory() -> None:
    cap = mutant_address_cap(os.environ.get("MUTANT_UNDER_TEST"),
                             _mapped_bytes())
    if cap is None:
        return
    import resource
    _soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    if hard != resource.RLIM_INFINITY:
        cap = min(cap, hard)
    resource.setrlimit(resource.RLIMIT_AS, (cap, hard))


#: Resident memory a mutant's test run may add on top of what it forked with.
#: :data:`MUTANT_HEADROOM` alone did not keep the runner up. mutmut runs four
#: workers, and a function's mutants sit next to each other in its run order,
#: so the ones that make one loop endless run *together*: ``rules.block_spans``
#: has four (its ``find`` stops advancing, or ``pos`` steps backwards) and each
#: appends at ~0.87 GB/s. Four workers at the 3 GiB cap are 12 GiB on a 16 GB
#: runner already holding mutmut's ~2.3 GB parent: shard 18 lost its runner as
#: those mutants came up, on both attempts of run 41251356192, and main's run
#: 41148140704 lost the same shard. A worker runs at ~140 MB, so 1 GiB is
#: ample, and four of them add 4 GiB. It is a *resident* bound, not a second
#: address-space one: a thread's malloc arena reserves 64 MB it never touches,
#: which is why the address-space cap had to stay loose.
MUTANT_RSS_HEADROOM = 1 << 30

#: Seconds between the watchdog's reads. At 0.87 GB/s a runaway overshoots
#: the limit by ~90 MB at most.
MUTANT_RSS_INTERVAL = 0.1

_RSS_WATCH: list[threading.Event] = []


def mutant_rss_limit(mutant: str | None, resident: int | None,
                     headroom: int = MUTANT_RSS_HEADROOM) -> int | None:
    """The resident size past which a mutmut worker stops, or ``None``.

    Gated exactly as :func:`mutant_address_cap` is: only a run with a mutant
    active, never mutmut's ``stats``/clean/forced-fail passes or a plain
    ``pytest``, and nothing where ``/proc`` cannot be read.
    """
    if not mutant or "__mutmut_" not in mutant or resident is None:
        return None
    return resident + headroom


def _resident_bytes() -> int | None:
    """This process's resident size from ``/proc/self/statm``, or ``None``."""
    try:
        pages = int(Path("/proc/self/statm").read_text(encoding="ascii").split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return pages * os.sysconf("SC_PAGE_SIZE")


def watch_resident(limit: int, stop: threading.Event, mutant: str, *,
                   read=_resident_bytes, interval: float = MUTANT_RSS_INTERVAL,
                   end=os._exit) -> None:
    """Poll ``read()`` until ``stop`` is set; past ``limit``, end with exit 1.

    Exit 1 is what pytest returns for a failed test, so mutmut records the
    mutant *killed* -- a mutant that cannot finish its tests without eating
    the runner is one the tests caught. The OOM killer's SIGKILL would read as
    ``segfault`` instead, which the mutation score does not count as killed.
    ``os._exit`` because the main thread is the one spinning: nothing can be
    raised into it, and the process is a throwaway fork either way.
    """
    while not stop.wait(interval):
        resident = read()
        if resident is not None and resident > limit:
            os.write(2, ("mutant %s: resident memory %d MiB passed its %d MiB"
                         " limit; stopping it as killed\n"
                         % (mutant, resident >> 20, limit >> 20)).encode())
            end(1)
            return


def _watch_mutant_memory() -> None:
    mutant = os.environ.get("MUTANT_UNDER_TEST")
    limit = mutant_rss_limit(mutant, _resident_bytes())
    if limit is None or mutant is None:
        return
    stop = threading.Event()
    _RSS_WATCH.append(stop)
    threading.Thread(target=watch_resident, args=(limit, stop, mutant),
                     name="mutant-rss-watch", daemon=True).start()


# Variables that move boost's state, or an agent's, somewhere other than
# under ``$HOME``. The `sandbox` fixture drops them per test; the session
# backstop below drops them for the tests that never ask for it.
_RELOCATING_ENV = ("BOOST_HOME", "BOOST_AGENTS_STORE", "CODEX_HOME",
                   "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_PLUGIN_CACHE_DIR")

# Terminal geometry a test never chose. pytest imports `readline` before any
# conftest loads (`_pytest.capture._readline_workaround`), and GNU readline,
# which is what Linux builds link, `setenv`s LINES and COLUMNS as it starts --
# 80x24 when there is no terminal at all. The controller's `os.environ` was
# copied at interpreter start and never sees that, so a serial run is clean;
# every pytest-xdist worker it spawns inherits the C environment and starts
# with COLUMNS=80. `out.pane_width` honours an exported COLUMNS by design, so
# each worker fitted every table to 80 columns: `list` clipped a `project:`
# path to "project:/tmp/pytest-of…", `drift` dropped NAME, and five
# functional tests failed on ubuntu only (macOS links libedit, which leaves
# the environment alone). A test that wants a width sets one.
_GEOMETRY_ENV = ("COLUMNS", "LINES")


def _drop_inherited_geometry() -> None:
    """Remove the :data:`_GEOMETRY_ENV` variables, from the C environment too.

    ``os.environ.pop`` alone is not enough in the process readline ran in:
    the variables were set below ``os.environ``, which never held them, so
    the pop is a no-op and every child process still inherited LINES=24
    (seen in the serial free-threaded canary).
    """
    for name in _GEOMETRY_ENV:
        os.environ.pop(name, None)
        os.unsetenv(name)


_SESSION_HOME: list[Path] = []

#: ``os.environ`` as ``pytest_configure`` leaves it -- the session HOME in, the
#: git auto-maintenance setting in, no test run yet. Filled there, once per
#: process (an xdist worker configures for itself).
_SESSION_ENV: dict[str, str] = {}


def _isolate_home() -> Path:
    """Point ``$HOME`` at a throwaway directory for the whole session.

    The `sandbox` fixture gives each test that asks for it a fresh home, and
    nothing gave one to a test that does not ask. Such a test ran against the
    developer's real ``~/.boost``: a restore test with no `sandbox` that
    reached `lockfile` history wrote 33 throwaway snapshots into the real
    ``~/.boost/state/lock-history``, and `_prune_history`, which keeps 50,
    deleted as many of the oldest real ones to make room. Nothing failed, because the damage
    landed somewhere no assertion looks.

    So the floor is now a home that belongs to the run. `sandbox` still
    replaces it per test; this only decides what a test that forgot gets. It
    runs from `pytest_configure`, before collection imports anything, so
    every child process inherits it too. ``USERPROFILE`` is set as well,
    because that is what `Path.home` reads on Windows. `_REAL_HOME` was
    captured at import, so `checkout_root` still stops at the real home.
    """
    if _SESSION_HOME:
        return _SESSION_HOME[0]
    home = Path(tempfile.mkdtemp(prefix="boost-test-home-"))
    os.environ["HOME"] = str(home)
    if sys.platform == "win32":
        os.environ["USERPROFILE"] = str(home)
    for name in _RELOCATING_ENV:
        os.environ.pop(name, None)
    _SESSION_HOME.append(home)
    return home


def pytest_unconfigure(config):
    """Remove the session home `_isolate_home` made, if it made one."""
    del config
    for stop in _RSS_WATCH:
        stop.set()
    _RSS_WATCH.clear()
    for home in _SESSION_HOME:
        shutil.rmtree(home, ignore_errors=True)


def pytest_configure(config):
    """Make mutmut's ``source_paths`` absolute before any test can chdir.

    mutmut's ``record_trampoline_hit`` runs on every call into mutated code
    during stats collection, and opens with::

        source_paths = [p.resolve(strict=True) for p in Config.get().source_paths]

    Those paths come from ``setup.cfg`` and are *relative*, so ``resolve()``
    consults the current working directory — and this suite's functional tests
    chdir into throwaway project dirs, where ``boost_cli/`` does not exist. The
    result is ``FileNotFoundError: <tmpdir>/boost_cli`` raised from inside the
    trampoline. It surfaces as a failed test and takes the whole stats phase
    with it ("failed to collect stats"), so no mutation run that selects
    ``tests/functional/`` can start at all.

    That is what pins the mutation gate to ``tests/unit/``, and unit tests
    alone leave ``boost_cli/commands/`` at ~18% line coverage (91.5% with
    functional included). Since "no tests" mutants count against the score, the
    gate cannot be extended past ``core/`` while this stands.

    Resolving once here, while the cwd is still the tree root, is enough:
    ``resolve()`` on an already-absolute path never consults the cwd. No mutmut
    behaviour changes — the list is only ever compared against stack-frame
    filenames, which are absolute already.

    Upstream the offending line is dead code in the default configuration: its
    only consumer sits behind ``if max_stack_depth != -1``, and -1 is the
    default, so it computes a value nothing reads and raises while doing it.

    mutmut 3.8.0 both moved the accessor and fixed the line, which is why the
    config is fetched through :func:`_mutmut_config` rather than named here —
    see its docstring.
    """
    del config
    _isolate_home()
    _drop_inherited_geometry()
    _tapped_support.disable_git_auto_maintenance()
    # What a test starts from, before any test has patched anything: the child
    # that builds the tapped-HOME template is given this, not the live environ.
    _SESSION_ENV.update(os.environ)
    _cap_mutant_memory()
    _watch_mutant_memory()
    if not os.environ.get("MUTANT_UNDER_TEST"):
        return          # not a mutmut run — nothing to normalize
    cfg = _mutmut_config()
    if cfg is None:
        return
    absolutize_source_paths(cfg)


def _mutmut_config():
    """mutmut's live config object, or ``None`` — across the 3.8 rename.

    mutmut 3.7.0 exposes it as the staticmethod ``Config.get()``; 3.8.0 moved
    it to a module-level ``config()`` and left the ``Config`` dataclass in
    place without a ``get``. The old call therefore did not fail to *import* —
    the class is still there — it failed at the call, outside the ``try`` that
    was written for exactly this ("mutmut absent, or its internals moved").
    An ``AttributeError`` out of ``pytest_configure`` is an ``INTERNALERROR``
    rather than a test failure, so it takes the whole session: on the branch
    that bumped 3.7.0 → 3.8.0, ``mutation-shard (0)`` reported "failed to
    collect stats" and exited 1 in 88 seconds, before a single mutant ran.

    Both names are tried, newest first, and neither being present returns
    ``None`` instead of raising. The cost of a no-op is one upstream bug
    coming back as a visible ``FileNotFoundError``; the cost of raising is a
    green suite reporting nothing at all.

    **On 3.8.0 the normalization has nothing to fix, and is kept anyway.**
    ``record_trampoline_hit`` now reads ``resolved_mutated_source_paths``,
    which ``_load_config`` builds from ``Path.cwd()`` once, so the hot path no
    longer resolves a relative path per call. Making ``source_paths``
    absolute is then idempotent and free, and it is still the field
    ``__main__`` iterates — a version test here would encode which upstream
    lines are buggy today, which is a worse thing to be wrong about.
    """
    try:
        from mutmut import configuration
    except Exception:   # mutmut absent
        return None
    getter = getattr(configuration, "config", None)             # 3.8.0+
    if getter is None:
        getter = getattr(getattr(configuration, "Config", None), "get", None)
    if getter is None:  # renamed again — a no-op beats an INTERNALERROR
        return None
    return getter()


@pytest.fixture(autouse=True)
def _repo_root_guard(request):
    """Fail the test that writes project-scope state into a real working tree.

    The `sandbox` fixture chdirs, so nothing *should* reach here. This is the
    backstop for what does anyway: a test that forgets `sandbox`, a `base=`
    built from the wrong root, or — the case this was written for — a mutant
    that weakens a scope guard while the mutation stage runs the suite against
    `boost_cli/core`.

    What it adds is attribution, not detection. The damage was always visible;
    it just never named its cause. A killed run left a project-scope
    `brainstorming` at the repo root, and the next full suite failed twelve
    tests across four files that assert an empty install state — none of them
    the test that wrote it, and `git status` shows nothing because `.boost/`
    is gitignored.

    Autouse and unconditional, including under mutmut. Parallel mutant
    processes share `mutants/`, so in principle one process's escape can be
    attributed to another's test and kill a mutant that should have survived.
    That is accepted deliberately: the alternative is a silently poisoned
    checkout, one mutant out of ~26,500 is noise against an 80% floor, and it
    can only happen when something genuinely escaped. The same caveat applies
    to `pytest-xdist`, for the same reason and with the same answer.

    The probe list is cached per process: it is a pure function of the roots,
    computing it reads the developer's `config.json`, and this fixture runs
    thousands of times.
    """
    probes = _guard_probes()
    before = fingerprint_paths(probes)
    yield
    hits = repo_root_intruders(before, fingerprint_paths(probes))
    if hits:
        pytest.fail(
            "%s wrote project-scope state into a real working tree.\n"
            "Changed:\n  %s\n"
            "A project install resolves against os.getcwd(); pass an explicit"
            " `base=` or use the `sandbox` fixture, which chdirs into tmp_path."
            % (request.node.nodeid, "\n  ".join(hits)), pytrace=False)


@pytest.fixture(autouse=True)
def _no_dumb_term():
    """TERM=dumb turns color and the spinner off (output.use_color), so a
    developer running the suite from an Emacs buffer would see every
    fake-TTY color test fail. A test about TERM sets it itself.

    Its own `MonkeyPatch`, not the `monkeypatch` fixture: requesting that
    here moves its setup ahead of the test's, so a test's patched
    `Path.stat` is still live when `_repo_root_guard` fingerprints in
    teardown, and the guard crashes on it."""
    with pytest.MonkeyPatch.context() as mp:
        if os.environ.get("TERM") == "dumb":
            mp.delenv("TERM")
        yield


@pytest.fixture(autouse=True)
def _reset_logging():
    """Rebind the diagnostic logger to each test's sandbox HOME."""
    from boost_cli.core import logs
    logs.reset()
    yield
    logs.reset()


@pytest.fixture(autouse=True)
def _reset_ai_last_failure():
    """Clear `ai._last_failure` so one test's AI failure can't leak into the
    next. Most tests never touch it (`sandbox` sets BOOST_NO_AI=1, which
    `unavailable_reason()` checks before ever reading it), but any test using
    `ai_on` that exercises a failing `ai.ask()` sets this module global with
    nothing to unset it afterward. `ai._last_route` leaks the same way, and
    would name a route in a ranking label no stubbed reply came from.
    """
    from boost_cli.core import ai
    ai._last_failure = None
    ai._last_route = None
    yield
    ai._last_failure = None
    ai._last_route = None


@pytest.fixture(autouse=True)
def _reset_localembed_failure():
    """Clear the local model's in-process failure record between tests.

    Same leak as `ai._last_failure` above: the marker file lives under each
    test's sandbox HOME and goes with it, but the in-process copy is a module
    global, and `dense.status()` reads it first — one test's failed fetch would
    turn the next test's healthy local store into `model-unavailable`.
    """
    from boost_cli.core import localembed
    localembed._failure = None
    localembed._fetch_error = ""
    yield
    localembed._failure = None
    localembed._fetch_error = ""


@pytest.fixture(autouse=True)
def _reset_stalled_clones():
    """Forget the clones whose `gitutil.unshallow` fetch timed out.

    A module global like the two above: one test's stubbed timeout would make
    every later test's `unshallow` of a clone at the same path skip its fetch.
    """
    from boost_cli.core import gitutil
    gitutil.forget_stalled()
    yield
    gitutil.forget_stalled()


@pytest.fixture(autouse=True)
def _no_interpreter_ceiling():
    """Make every interpreter one onnxruntime has a wheel for, by default.

    `dense.status()` reports `no-local-wheel` instead of `no-key` on a Python
    at or past `localembed.ONNX_WHEEL_CEILING` that lacks onnxruntime — which
    is every leg of CI's 3.15 cell. Without this, the tests that pin the
    `no-key` ladder and the `install_extra` wording would pass on 3.14 and
    fail on 3.15 for the same code, turning the runner's version into an
    input. The ceiling's own behaviour is tested by patching it back
    (`tests/unit/test_rag_python_ceiling.py`), which is the one place the
    interpreter is meant to matter.

    Set and restored by hand, not through ``monkeypatch``: an autouse fixture
    that requests it instantiates it ahead of the test's own patches, so its
    undo then runs after `_repo_root_guard`'s teardown — and a test that
    patches ``Path.stat`` has the guard fingerprinting through the patch.
    """
    from boost_cli.core import localembed
    shipped = localembed.ONNX_WHEEL_CEILING
    localembed.ONNX_WHEEL_CEILING = (99, 0)
    yield
    localembed.ONNX_WHEEL_CEILING = shipped


@pytest.fixture()
def sandbox(tmp_path, monkeypatch):
    """A fresh fake $HOME; returns its Path."""
    return _sandbox_home(tmp_path, monkeypatch)


def _sandbox_home(tmp_path, monkeypatch):
    """Everything `sandbox` does, for a caller that holds its own MonkeyPatch.

    A function rather than the fixture body so `sandbox_env_delta` can run it
    and record exactly what it changes. `tapped_template` builds its HOME in a
    child process from a hand-kept second copy of that list
    (`_tapped_support.SANDBOX_ENV` / `SANDBOX_UNSET`), and that copy is the
    thing that would drift: a template tapped under a looser environment than
    the tests would hand every one of them a HOME no test-time `boost tap`
    could produce. So `test_tapped_template.py`'s
    `test_the_child_environment_is_what_the_sandbox_gives_a_test` compares the
    copy with `sandbox_env_delta`, the ground truth taken from this function.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    # The working directory is sandboxed too, and it is the one input project
    # scope resolves against: `scopes.resolve_base` walks up from `os.getcwd()`
    # for a `.git` marker, so a test installing with `scope="project"` and no
    # explicit `base` — or driving `boost install --local` without its own
    # chdir — wrote a full agent fan-out into the developer's own checkout.
    #
    # A sibling of `home`, never `home` itself: `scopes.project_root` refuses
    # to call `$HOME` a project, so a cwd equal to the fake HOME would make
    # `resolve_base` return None and change what every project-scope test
    # means. tmp_path carries no `.git`, so the walk up finds nothing and the
    # fallback is this directory — a test that needs a real project root
    # plants its own marker and chdirs into it.
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    # ...and the "carries no `.git`" half is an assumption about where pytest
    # puts tmp_path, not something this fixture controls. `--basetemp` or a
    # `TMPDIR` inside a checkout inverts the whole fix — every project-scope
    # test would resolve to that checkout and the guard would fail all of them
    # with the wrong story. Cheaper to say so here than to debug there.
    # Every marker `scopes.PROJECT_MARKERS` accepts, not just `.git`: a
    # `TMPDIR` inside a Mercurial or Subversion working copy resolves exactly
    # the same way, and checking one of the three would let the inversion this
    # assertion exists to announce pass silently.
    #
    # ...and a VCS marker is no longer the only thing worth refusing, for a
    # weaker reason that still breaks tests. An existing
    # `.boost/skill-lock.json` above `cwd` moves no destination —
    # `scopes.project_base` resolves on markers alone — but
    # `scopes.project_lock_root` does walk up to it advisorily, which flips
    # which of `install --local`'s two warnings fires and so rewrites what the
    # functional tests here assert. The home stop cannot save us either: this
    # fixture's fake `$HOME` is a *sibling* of `cwd`, never an ancestor, so
    # that walk runs clean past it to `/`. Leaving it out of the guard made
    # the one directory nothing cleans up the one directory nothing checks.
    _captures = [d for d in (cwd, *cwd.parents)
                 if any((d / m).exists() for m in _VCS_MARKERS)
                 or (d / ".boost" / "skill-lock.json").is_file()]
    assert not _captures, (
        "pytest's tmp_path is inside a working tree or an existing boost"
        " project (%s) — set TMPDIR or --basetemp somewhere else. A VCS"
        " marker makes every project-scope test write into it; a stray lock"
        " changes which warning they see" % _captures[0])
    monkeypatch.delenv("BOOST_HOME", raising=False)
    monkeypatch.delenv("BOOST_AGENTS_STORE", raising=False)
    monkeypatch.delenv("BOOST_DEBUG", raising=False)
    monkeypatch.delenv("BOOST_LOG_LEVEL", raising=False)
    monkeypatch.delenv("BOOST_NO_LOG", raising=False)
    # Which MCP era `boost mcp --stdio` speaks (core/mcpera.py). Exported by
    # a developer dogfooding `dual`, it would move every server test off the
    # legacy wire the default promises; tests that mean dual set it.
    monkeypatch.delenv("BOOST_MCP_PROTOCOL", raising=False)
    # The codex agent dir is `${CODEX_HOME:-~/.codex}/skills`, so a developer
    # (or runner) with CODEX_HOME exported would move it out of the sandbox and
    # fail agent/store assertions for reasons nothing in the test says. It is
    # also codex's *MCP* config home, so it is the CLAUDE_CONFIG_DIR case below
    # as well, in one variable. Tests that mean to exercise either relocation
    # set it themselves.
    monkeypatch.delenv("CODEX_HOME", raising=False)
    # Same shape, and it is the bug `boost mcp`'s sandbox guard exists for: an
    # agent CLI resolves its config home from the ambient environment, so a
    # developer with CLAUDE_CONFIG_DIR exported would have every mcp test
    # judged against their real config dir — refused locally, fine in CI.
    # Tests that mean to exercise the escape set it themselves.
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    # The third of the kind: `sync` and `doctor` read Claude Code's plugin
    # records from here when it is set (core/foreign.py), so an exported one
    # would judge every sync test against the developer's real plugins.
    monkeypatch.delenv("CLAUDE_CODE_PLUGIN_CACHE_DIR", raising=False)
    # zsh reads its rc files from $ZDOTDIR when it is set, and so does
    # `boost completions zsh --install` — a developer who exports it would
    # have every completions test rewrite their real `.zshrc`.
    monkeypatch.delenv("ZDOTDIR", raising=False)
    # ...and the one input there that no variable moves: managed settings sit
    # at a system path, so a machine whose organization blocks or forces a
    # plugin would judge every plugin test against that policy. A dir that
    # does not exist reads as no policy; a test that means to exercise one
    # points this at its own.
    from boost_cli.core import foreign
    monkeypatch.setattr(foreign, "managed_settings_dir",
                        lambda: tmp_path / "no-managed-settings")
    monkeypatch.setenv("BOOST_NO_AI", "1")       # deterministic: no AI calls
    # `boost mcp` seeds the default registries on an empty machine. That is
    # seven network clones, which no test may perform as a side effect of
    # checking what registration prints — same contract as BOOST_NO_AI above:
    # a test that means to exercise the seed unsets this explicitly.
    monkeypatch.setenv("BOOST_NO_SEED", "1")
    # `boost mcp register` offers to install boost's own rule into the
    # agent context files. out.confirm returns True under BOOST_ASSUME_YES,
    # which this fixture also sets, so without this guard every register
    # test would silently write a standing block into its sandbox HOME.
    monkeypatch.setenv("BOOST_NO_RULE", "1")
    # ...and its own skill, an offer that defaults to yes: the same guard, or
    # every register test installs it.
    monkeypatch.setenv("BOOST_NO_SKILL", "1")
    # `self-update` asks PyPI which version is newest before it will claim to
    # be up to date. Same contract again: no test reaches the network as a side
    # effect of checking what a command prints.
    monkeypatch.setenv("BOOST_NO_NET", "1")
    # `boost quickstart` reads the shard manifest for its pins whether or not
    # the `[rag]` extra is here, so without this every quickstart test would
    # fetch the real one from GitHub. A file that does not exist fails fast
    # and offline; a test that means to read a manifest serves its own.
    monkeypatch.setenv("BOOST_SHARD_MANIFEST",
                       (tmp_path / "no-manifest.json").as_uri())
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)   # no real embed calls
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("BOOST_NO_EMBED", raising=False)
    monkeypatch.setenv("NO_COLOR", "1")         # plain output for assertions
    monkeypatch.setenv("BOOST_ASSUME_YES", "1")  # never block on confirm()
    # Once-per-process warnings for a cache boost could not save. A flag one
    # test left set would silence the warning in the next, so an assertion
    # that it is absent would pass for the wrong reason.
    from boost_cli.core import (
        catalog,
        claude_settings,
        complete,
        journal,
        lockfile,
        policy,
        projectlock,
    )
    monkeypatch.setattr(claude_settings, "_WARNED_UNREADABLE", set())
    monkeypatch.setattr(complete, "_WARNED_UNSAVED", False)
    monkeypatch.setattr(journal, "_WARNED_UNSAVED", False)
    monkeypatch.setattr(journal, "_WARNED_UNREADABLE", False)
    monkeypatch.setattr(lockfile, "_WARNED_CORRUPT", False)
    monkeypatch.setattr(lockfile, "_WARNED_UNREADABLE", False)
    monkeypatch.setattr(policy, "_WARNED_CORRUPT", False)
    monkeypatch.setattr(projectlock, "_WARNED_CORRUPT", set())
    monkeypatch.setattr(catalog, "_UNSAVED", set())
    # The suite describes a machine whose sqlite3 can load extensions. A
    # runner's Python that cannot (the macOS one) would otherwise answer
    # every dense status with `no-extension-load` and every hint after it
    # with that rung's, so tests that fake a backend would be judging the
    # runner rather than the code. The probe's own tests restore it.
    if not SQLITE_LOADS_EXTENSIONS:
        from boost_cli.core import dense
        monkeypatch.setattr(dense, "extension_error", lambda: None)
    return home


@pytest.fixture()
def vector_store(sandbox, monkeypatch):
    """Write a dense store into the sandbox, as `dense.status` reads it.

    Plain sqlite, `meta` plus one `chunks` row and no vec0: `status` reads
    `meta` without the extra, so to every question short of a query this is
    the real store — no stubbed status dict whose keys could drift from the
    ones the code under test reads. `have_backend` is stubbed present so the
    ladder reaches the store at all; without it a runner with no `[rag]`
    extra stops at `no-backend` and one with it does not, and the test means
    different things on each. Returns a writer taking the space to stamp,
    voyage-4 by default: the store a user with VOYAGE_API_KEY has paid for.
    ``provider=None`` stamps a store with no recorded space.
    """
    import json
    import sqlite3

    from boost_cli.core import dense
    monkeypatch.setattr(dense, "have_backend", lambda: True)

    def write(provider="voyage", model="voyage-4", dim=1024,
              version=dense.INDEX_VERSION):
        meta = {"version": version, "provider": provider, "model": model,
                "dim": dim, "chunks": 1}
        dense.db_path().parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(dense.db_path()))
        try:
            con.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
            con.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY,"
                        " name TEXT)")
            con.execute("INSERT INTO chunks (name) VALUES ('x')")
            con.executemany("INSERT INTO meta (k, v) VALUES (?, ?)",
                            [(k, json.dumps(v)) for k, v in meta.items()
                             if v is not None])
            con.commit()
        finally:
            con.close()
        return dense.status()

    return write


class CliResult:
    def __init__(self, rc: int, out: str, err: str):
        self.rc, self.out, self.err = rc, out, err

    def __repr__(self):
        return "CliResult(rc=%r, out=%r, err=%r)" % (self.rc, self.out, self.err)


@pytest.fixture()
def boost(sandbox, capsys):
    """In-process CLI runner: boost('install', 'x') -> CliResult.

    Asserts the exit code (default 0); pass expect=None to skip the assert,
    or expect=<n> for error-path tests.
    """
    from boost_cli.cli import main

    def run(*argv, expect=0):
        argv = [str(a) for a in argv]
        try:
            rc = main(argv)
        except SystemExit as e:  # argparse --help / usage errors
            rc = e.code if isinstance(e.code, int) else 0
        cap = capsys.readouterr()
        res = CliResult(int(rc or 0), cap.out, cap.err)
        if expect is not None:
            assert res.rc == expect, (
                "boost %s -> rc=%d (want %d)\n--- stdout ---\n%s--- stderr ---\n%s"
                % (" ".join(argv), res.rc, expect, cap.out, cap.err))
        return res

    return run


@pytest.fixture(scope="session")
def fixture_tap_src(tmp_path_factory):
    """The sample-skill git repo, built once per session (read-only)."""
    dest = tmp_path_factory.mktemp("fixture") / "fixture-tap"
    subprocess.run(
        [sys.executable, str(ROOT / "tests" / "make_fixture.py"), str(dest)],
        check=True, capture_output=True)
    _make_objects_writable(dest)
    return dest


def _make_objects_writable(repo: Path) -> None:
    """Clear the read-only bit git puts on every file under ``.git/objects``.

    `boost tap` of this repo is a local `git clone`, which hardlinks those
    files, so every clone in the session shares their read-only inodes, and a
    `copytree` of the repo copies the mode. Windows will not unlink a
    read-only file, so a test's `shutil.rmtree(tap.path)` (an upstream or clone
    "deleted out from under us") raised PermissionError. Run serially, test
    order hid it: the first test whose clone went through `util.rmtree`
    (`untap`, `update`'s cleanup) had its read-only retry chmod the shared
    inodes, and every clone after that in the process could be deleted. Under
    pytest-xdist each worker has its own fixture repo and its own order, and
    seventeen tests failed across the Windows cells. Clearing the bit once here
    gives every clone the state those tests used to inherit by luck.
    """
    for path in (repo / ".git" / "objects").rglob("*"):
        if path.is_file():
            path.chmod(path.stat().st_mode | stat.S_IWRITE)


class _MinisignSigner:
    """A deterministic minisign signer for tests, built on boost's own Ed25519.

    boost ships verify-only (:mod:`boost_cli.core.ed25519`); tests need to *make*
    signatures, so this reconstructs the signing half from the same primitives.
    Its correctness is not assumed — the RFC 8032 vectors in ``test_ed25519``
    prove verify, and a signer whose output that proven verifier accepts is by
    definition producing valid signatures. Seeded, so every run is identical.
    """

    def __init__(self, seed: bytes = b"\x07" * 32,
                 key_id: bytes = bytes.fromhex("1122334455667788")):
        from boost_cli.core import ed25519 as e
        self._e = e
        self.seed = seed
        self.key_id = key_id
        a, self._prefix = self._expand(seed)
        self._a = a
        self.public = self._compress(e._point_mul(a, e._B))

    def _expand(self, seed):
        h = self._e._sha512(seed)
        a = int.from_bytes(h[:32], "little")
        a &= (1 << 254) - 8
        a |= (1 << 254)
        return a, h[32:]

    def _compress(self, point):
        e = self._e
        x, y, z, _ = point
        zi = pow(z, e._P - 2, e._P)
        x = (x * zi) % e._P
        y = (y * zi) % e._P
        return (y | ((x & 1) << 255)).to_bytes(32, "little")

    def sign_raw(self, message: bytes) -> bytes:
        """A 64-byte Ed25519 signature of ``message`` under the fixture key."""
        e = self._e
        cap_a = self._compress(e._point_mul(self._a, e._B))
        r = e._sha512_modl(self._prefix + message)
        cap_r = self._compress(e._point_mul(r, e._B))
        h = e._sha512_modl(cap_r + cap_a + message)
        s = (r + h * self._a) % e._L
        return cap_r + s.to_bytes(32, "little")

    def public_key_text(self, comment: str = "test key") -> str:
        import base64
        line = base64.b64encode(b"Ed" + self.key_id + self.public).decode()
        return "untrusted comment: %s\n%s\n" % (comment, line)

    def signature_text(self, content: bytes, prehash: bool = False,
                       trusted_comment: str = "timestamp:1\tfile:tap.manifest") -> str:
        import base64
        import hashlib
        algorithm = b"ED" if prehash else b"Ed"
        signed = (hashlib.blake2b(content, digest_size=64).digest()
                  if prehash else content)
        blob = algorithm + self.key_id + self.sign_raw(signed)
        global_sig = self.sign_raw(self.sign_raw(signed) + trusted_comment.encode())
        return ("untrusted comment: signature\n%s\ntrusted comment: %s\n%s\n"
                % (base64.b64encode(blob).decode(), trusted_comment,
                   base64.b64encode(global_sig).decode()))

    def write_signed(self, clone, manifest: bytes = b"boost-tap v1\n",
                     prehash: bool = False) -> None:
        """Write ``.boost/tap.manifest`` + ``.minisig`` under ``clone``."""
        from boost_cli.core import provenance
        (clone / ".boost").mkdir(parents=True, exist_ok=True)
        (clone / provenance.SIGNED_FILE).write_bytes(manifest)
        (clone / provenance.SIGNATURE_FILE).write_text(
            self.signature_text(manifest, prehash=prehash), encoding="utf-8")


@pytest.fixture()
def signer():
    """A deterministic minisign signer (see :class:`_MinisignSigner`)."""
    return _MinisignSigner()


@pytest.fixture(scope="session")
def pristine_env():
    """A copy of the environment the session started from (see ``_SESSION_ENV``)."""
    return dict(_SESSION_ENV)


@pytest.fixture()
def sandbox_env_delta(tmp_path, monkeypatch):
    """What `_sandbox_home` changes in ``os.environ``: ``{name: new value or None}``.

    The template's build environment (:data:`_tapped_support.SANDBOX_ENV`) is a
    second copy of what `sandbox` sets; this is the ground truth it is compared
    with, taken by running `_sandbox_home` itself.
    """
    before = dict(os.environ)
    _sandbox_home(tmp_path, monkeypatch)
    return {k: os.environ.get(k) for k in {*before, *os.environ}
            if before.get(k) != os.environ.get(k)}


@pytest.fixture(scope="session")
def tapped_template(tmp_path_factory, fixture_tap_src, pristine_env):
    """A HOME as ``boost tap fixture_tap_src`` leaves it, built once per worker.

    ``tapped`` ran that command for every test that asked: a ``git clone``, a
    catalog scan and a config write. Over the 1,474 tests that use it (setup
    only, serial, two interleaved before/after pairs) the fixture body went
    from 0.12-0.15 s to 0.032 s, and a test's whole setup, for the 882 that do
    not also ``install``, from a 0.124 s median (0.161 mean) to 0.035 s (0.05
    mean). The result is the same every time -- the source is a session-scoped
    repo no test edits -- so it is built once and each test copies it
    (:func:`restore_tapped_home`). ``installed`` still runs its ``install`` per
    test: that is a write the test may then change, not a shared starting point.

    The HOME is made by the real command in a **child process** with an
    environment spelled out in :mod:`_tapped_support` (the sandbox's variables
    over the session's starting environment), not in this process. This fixture
    is first requested from inside whichever test reaches ``tapped`` first
    (``tapped`` asks for it lazily, so mutmut never builds one), and it is then
    cached for the worker: built in-process it saw that test's live patches --
    a fixture stubbing ``catalog.scan_dir`` ahead of ``tapped`` cached an empty
    catalog, and an unrelated later test failed ``0 > 0`` depending on which
    test the scheduler dealt a worker first. A child process cannot see them.
    There is no mutmut reason left for building in-process: mutmut never uses
    this fixture (``tapped`` taps per test while it drives), and the clean pass
    that does records nothing.

    The result is checked before it is returned -- the tap row in
    ``config.json``, a non-empty catalog cache, a clone whose HEAD is the commit
    the cache describes -- and a fixture that raises is not cached as a value, so
    a bad template fails loudly everywhere it is asked for.

    Nothing in the HOME names its own location. Checked against a real tap:
    ``config.json`` and the catalog cache carry the *source* repo's path (this
    worker's ``fixture_tap_src``, which is why the template must be per worker),
    and the clone's ``.git/config`` its origin URL -- no alternates, no
    worktree paths, no symlinks, no reference to the HOME it was cloned into.
    A change that makes the HOME self-referential fails
    ``tests/unit/test_tapped_template.py``, not a distant test.

    ``tmp_path_factory`` is per xdist worker (``.../popen-gwN``), so workers
    never share or race on a template; each builds its own on first use.
    """
    return _tapped_support.build_tapped_home(
        tmp_path_factory.mktemp("tapped-template"), fixture_tap_src,
        pristine_env, ROOT)


@pytest.fixture()
def restore_tapped_home(tapped_template):
    """A function copying the tapped template into a directory; returns it.

    See :func:`_tapped_support.copy_template` for what the copy keeps (links,
    file times) and what it cannot (git's index stat data).
    """
    def restore(dest):
        return _tapped_support.copy_template(tapped_template, dest)
    return restore


@pytest.fixture()
def tapped(request, boost, sandbox, fixture_tap_src):
    """Sandbox with the fixture tap added. Returns the tap's source path.

    A copy of ``tapped_template`` rather than a ``boost tap`` per test -- except
    in two cases that run the real command, as this fixture did before the
    template existed:

    * **mutmut is driving the run** (:func:`_tapped_support.under_mutmut`).
      mutmut maps a mutant to the tests that reached its function in the stats
      pass, and hands a pass's hits to the one test whose teardown comes next.
      A copy reaches none of ``registry.add``, ``catalog.rebuild_tap`` or
      ``gitutil.clone_shallow``, so behind the template those mutants would
      keep one ``tapped`` test instead of ~117 unit ones, and any a downstream
      reader (search, list, info) alone caught could survive. The mutation gate
      is a kill-count floor, so the speed-up stays out of its way.
    * **the HOME already holds something.** ``boost tap`` *adds a row* to
      whatever ``config.json`` is there, and a copy would overwrite it, so a
      test that seeds the HOME before asking for ``tapped`` keeps the old
      behaviour.

    The template is requested from inside the branch that uses it, not named in
    the signature: a fixture in the signature is built whether or not the body
    reaches for it, and under mutmut that would tap a template nothing reads,
    in a run where the tap is the code under mutation.
    """
    if _tapped_support.under_mutmut() or any(sandbox.iterdir()):
        boost("tap", fixture_tap_src)
        return fixture_tap_src
    from boost_cli.core import paths
    # Only the copy lands files at a place it chose, so only it can miss: the
    # real tap goes wherever boost resolves, as it always did.
    assert paths.boost_home() == sandbox / ".boost", (
        "a copied tap lands under the sandbox HOME, but boost state resolves"
        " to %s -- BOOST_HOME was set before `tapped` ran" % paths.boost_home())
    request.getfixturevalue("restore_tapped_home")(sandbox)
    return fixture_tap_src


@pytest.fixture()
def installed(boost, tapped):
    """Sandbox with brainstorming installed. Returns the skill name."""
    boost("install", "brainstorming")
    return "brainstorming"


@pytest.fixture()
def rival_tap(boost, tapped, tmp_path):
    """A second real tap that also ships `brainstorming`, at a louder version.

    Two taps carrying one name is the only way to reach the ambiguity error —
    and its hint — so the qualified-name path needs a genuine second clone
    rather than a hand-written cache. Shared across command test files (info,
    adapt, run, discovery, pkg) that each exercise the `tap:name` qualifier.
    """
    root = tmp_path / "rival-tap"
    (root / "skills" / "brainstorming").mkdir(parents=True)
    (root / "skills" / "brainstorming" / "SKILL.md").write_text(
        "---\nname: brainstorming\ndescription: A rival ideation skill\n"
        "version: 9.9.9\n---\n\n# Brainstorming\n\nThe other tap's copy.\n",
        encoding="utf-8")
    run = lambda *a: subprocess.run(a, cwd=root, check=True, capture_output=True)
    run("git", "init", "-q")
    run("git", "config", "user.email", "rival@boost.test")
    run("git", "config", "user.name", "Rival Tap")
    run("git", "add", "-A")
    run("git", "commit", "-qm", "rival skills")
    boost("tap", root)
    return "rival-tap"


@pytest.fixture()
def claude_plugin(sandbox):
    """Make an enabled Claude Code plugin ship a skill: ``claude_plugin(name)``.

    A copy of the store's ``name`` unless ``body`` is given, laid out the way
    Claude Code installs a user-scope plugin: enabled in ``settings.json``,
    listed in ``installed_plugins.json`` (v2), and with no ``plugin.json``, so
    the default ``skills/`` scan applies. Returns the plugin's skill dir.
    Calls with different plugin ids install the plugins side by side.
    """
    import json
    import shutil

    from boost_cli.core import paths

    def make(skill="brainstorming", body=None, pid="eight-backend@eight"):
        name, market = pid.split("@")
        claude = paths.home() / ".claude"
        inst = claude / "plugins" / "cache" / market / name / "abc"
        where = inst / "skills" / skill
        if body is None:
            shutil.copytree(paths.store_dir() / skill, where)
        else:
            where.mkdir(parents=True)
            (where / "SKILL.md").write_text(body, encoding="utf-8")
        for f, key, value, empty in (
                (claude / "settings.json", "enabledPlugins", True, {}),
                (claude / "plugins" / "installed_plugins.json", "plugins",
                 [{"scope": "user", "installPath": str(inst)}], {"version": 2})):
            data = json.loads(f.read_text(encoding="utf-8")) if f.exists() else empty
            data.setdefault(key, {})[pid] = value
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(data), encoding="utf-8")
        return where
    return make


@pytest.fixture()
def sibling_rules_tap(boost, tmp_path):
    """A real tap whose rules share a directory and whose workflow name repeats.

    Two commits: the first adds ``rules/ci-cd/dotnet-build.mdc`` and three
    differently-worded ``csharp-reviewer`` workflows. The second adds only
    the sibling ``rules/ci-cd/dotnet-test.mdc``. The second commit is not
    part of ``dotnet-build``'s history, so a log over the shared directory
    shows the mistake. The three reviewers make the catalog refuse the bare
    name, so only the lock can tell which one was installed.
    Returns the source repo path.
    """
    root = tmp_path / "sibling-tap"
    files = {
        "rules/ci-cd/dotnet-build.mdc":
            "---\nname: dotnet-build\ndescription: Build dotnet projects\n---\n"
            "Use dotnet build.\n",
        "agents/csharp-reviewer.md":
            "---\nname: csharp-reviewer\ndescription: Reviews C# (top)\n---\n"
            "Review it.\n",
        "plugins/a/agents/csharp-reviewer.md":
            "---\nname: csharp-reviewer\ndescription: Reviews C# (plugin a)\n"
            "---\nReview it, A.\n",
        "plugins/b/agents/csharp-reviewer.md":
            "---\nname: csharp-reviewer\ndescription: Reviews C# (plugin b)\n"
            "---\nReview it, B.\n",
    }
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    run = lambda *a: subprocess.run(a, cwd=root, check=True, capture_output=True)
    run("git", "init", "-q")
    run("git", "config", "user.email", "sib@boost.test")
    run("git", "config", "user.name", "Sibling Tap")
    run("git", "add", "-A")
    run("git", "commit", "-qm", "add dotnet-build and reviewers")
    (root / "rules" / "ci-cd" / "dotnet-test.mdc").write_text(
        "---\nname: dotnet-test\ndescription: Test dotnet projects\n---\n"
        "Use dotnet test.\n", encoding="utf-8")
    run("git", "add", "-A")
    run("git", "commit", "-qm", "add sibling rule dotnet-test")
    boost("tap", root)
    return root
