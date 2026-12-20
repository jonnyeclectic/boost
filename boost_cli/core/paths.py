# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""All filesystem locations boost touches.

Everything derives from $HOME (or explicit env overrides) at call time so
tests can sandbox the whole tool by exporting HOME=/tmp/somewhere.

Layout:
  ~/.boost/repos/           shallow git clones of tap registries
  ~/.boost/cache/           JSON catalogs built from SKILL.md frontmatter
  ~/.boost/logs/            command logs
  ~/.boost/state/           pins, tags, policy, profiles, pulse feed, snapshots
  ~/.boost/config.json      configuration
  ~/.agents/skills/        canonical store — single source of truth
  ~/.agents/skills/.skill-lock.json   v3 lock file
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from boost_cli.errors import BoostError


def home() -> Path:
    """Resolve the user's home directory, preferring the ``HOME`` env var."""
    return Path(os.environ.get("HOME") or str(Path.home()))


_LEADING_ENV = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def expand(p: str) -> Path:
    """Expand a leading ``${VAR}`` / ``${VAR:-fallback}``, then a leading ``~``.

    The ``~`` half resolves against home() (which respects the HOME env var), so
    sandboxed tests keep working. The environment half exists because one agent
    dir is not a fixed path: Codex reads ``$CODEX_HOME`` and only defaults it to
    ``~/.codex``, so a user who relocated it would otherwise get boost's
    ``AGENTS.md`` written to a directory Codex never opens — and reported as a
    success. Only a *leading* reference is expanded, and only this one syntax:
    the point is to make one config default honest, not to turn every stored
    path into a template. An unset or empty var falls back, as in the shell.

    ``${VAR}`` with no fallback and nothing in the environment **raises**,
    because neither of the two answers that do not raise is safe and both were
    measured. The shell's answer is the empty string, which turns
    ``${NOPE}/skills`` into ``/skills``: an absolute path at the filesystem
    root, refused with ``PermissionError`` on a normal POSIX box and created
    for real in a container running as root. Leaving the reference literal
    gives a *relative* ``${NOPE}/skills``, and that one was worse — measured,
    boost created ``./${NOPE}/skills/brainstorming`` under the working
    directory, wrote the agent into the lock and printed ``Installed 1 new
    skill``, so a second working directory got a second copy and nothing ever
    said why. A reference boost cannot resolve is a broken config value, so it
    is named as one. An explicitly empty fallback (``${NOPE:-}``) is the user
    asking for the shell behaviour and still gets it; nesting is not supported,
    the fallback stopping at the first ``}``.
    """
    m = _LEADING_ENV.match(p)
    if m:
        value = os.environ.get(m.group(1)) or m.group(2)
        if value is None:
            raise BoostError(
                "%s is not set and %r gives it no fallback" % (m.group(1), p),
                hint="write ${%s:-<default>} so the path resolves without it"
                     % m.group(1), wrap=True)
        p = value + p[m.end():]
    if p == "~":
        return home()
    if p.startswith("~/"):
        return home() / p[2:]
    return Path(p)


def tilde(p) -> str:
    """Contract $HOME to ``~`` in a path-ish string for display.

    Only contracts a real path boundary: the string must equal home() or sit
    directly beneath it (``home + os.sep``). A bare ``startswith(home)`` would
    wrongly turn a sibling like ``/Users/bob-backup`` into ``~-backup``. Both
    the raw and resolved forms of home() are tried so symlinked homes contract.

    Always returns ``/``-separated output (even for a path outside $HOME) so
    boost's display text is stable across platforms — Windows accepts forward
    slashes natively, so nothing is lost for a Windows reader either.
    """
    s = str(p)
    for h in (str(home()), str(home().resolve())):
        if s == h:
            return "~"
        if s.startswith(h + os.sep):
            return ("~" + s[len(h):]).replace(os.sep, "/")
    return s.replace(os.sep, "/")


def env_dir(name: str) -> Path | None:
    """The directory an environment override names, or None when it is unset.

    ``BOOST_HOME`` and ``BOOST_AGENTS_STORE`` were taken as ``Path(value)``,
    so a quoted ``'~/store'`` (the shell expands no tilde inside quotes) or a
    relative ``store`` resolved against the working directory: measured, an
    install from ``w1/`` created ``w1/~/store/brainstorming``, linked
    ``~/.claude/skills`` at it with a relative symlink that dangled, and from
    ``w2/`` `boost list` said nothing was installed. State that moves with
    ``cd`` is no state at all, so the value goes through :func:`expand` (a
    leading ``~`` or ``${VAR}``) and a value still relative after that is a
    :class:`BoostError` naming the variable — the same answer
    ``agents.check_dir`` gives a relative ``agents.<name>.dir``. An empty
    value is unset, as before.
    """
    raw = os.environ.get(name)
    if not raw:
        return None
    p = expand(raw)
    if not p.is_absolute():
        raise BoostError(
            "%s=%r is a relative path, so it would resolve against the "
            "working directory" % (name, raw),
            hint="export %s=/an/absolute/path (or ~/path)" % name,
            wrap=True)
    return p


def env_source(p: str) -> str | None:
    """The variable a leading ``${VAR}`` in `p` takes its value from.

    None when `p` has no leading reference, or when the variable is unset and
    the fallback supplies the value — so a caller can name the variable when
    the user's environment, not the config, is what made a path unusable.
    """
    m = _LEADING_ENV.match(p)
    if m and os.environ.get(m.group(1)):
        return m.group(1)
    return None


def override_env() -> dict[str, str]:
    """``BOOST_HOME`` / ``BOOST_AGENTS_STORE`` as absolute paths, each only
    when it is set.

    Everything boost hands to another process to run later — an MCP host's
    server entry, the ``boost://`` handler script, the scheduled update —
    starts with that process's environment, not this one. Without these the
    child read ``~/.boost`` and ``~/.agents/skills`` while the user's state
    lived where they had relocated it. Resolved through :func:`env_dir`, so a
    ``~`` or ``${VAR}`` the child might expand differently is already gone.
    """
    out = {}
    for name in ("BOOST_HOME", "BOOST_AGENTS_STORE"):
        p = env_dir(name)
        if p is not None:
            out[name] = str(p)
    return out


def check_env() -> None:
    """Raise :class:`BoostError` if a path override in the environment is unusable.

    `cli.main` calls this before anything opens the log or the config, both of
    which sit under :func:`boost_home` and run outside the command's own
    error handler.

    A relative ``HOME`` is refused like a relative ``BOOST_HOME``: every
    default path hangs off it, so ``HOME=rh`` wrote ``./rh/.boost`` under the
    working directory and then failed install blaming ``~/.claude/skills``.
    A ``BOOST_HOME`` that is a file is refused here too, naming the variable,
    rather than surfacing as a ``FileExistsError`` from the first mkdir.
    """
    raw = os.environ.get("HOME")
    if raw and not Path(raw).is_absolute():
        raise BoostError(
            "HOME=%r is a relative path, so it would resolve against the "
            "working directory" % raw,
            hint="export HOME=/an/absolute/path", wrap=True)
    root = boost_home()
    if os.environ.get("BOOST_HOME") and in_the_way(root):
        raise BoostError(
            "BOOST_HOME=%r is not a directory" % os.environ["BOOST_HOME"],
            hint="move %s aside, or export BOOST_HOME=/a/directory"
                 % tilde(root), wrap=True)
    store_dir()


def boost_home() -> Path:
    """Resolve boost's state root: ``$BOOST_HOME`` if set, else ``~/.boost``."""
    return env_dir("BOOST_HOME") or home() / ".boost"


def repos_dir() -> Path:
    """Return the directory holding shallow clones of tapped registries."""
    return boost_home() / "repos"


def cache_dir() -> Path:
    """Return the directory holding JSON catalogs built from tapped repos."""
    return boost_home() / "cache"


# Files under `cache/` that are boost's own derived artifacts, not a tap's
# catalog. `boost clean` sweeps `cache/*.json` whose stem is not a configured
# tap; `rag_index.json` and `discovery.json` match that shape and no tap can
# ever be named after them, so both were deleted on every run. Losing the BM25
# index is not a cheap self-repair — the next search re-parses every tap catalog
# on the machine (~71k items on a full install).
#
# The .sqlite and .txt entries are outside today's `*.json` glob and are listed
# so a future sweep that widens the glob inherits the guard rather than
# rediscovering the bug. `tests/unit/test_clean_internal_cache.py` fails the
# build when a module writes a cache artifact without registering it here.
INTERNAL_CACHE_FILES = frozenset({
    "rag_index.json",       # rag.index_path()       — BM25 index
    "rag_postings.sqlite",  # rag.postings_path()    — BM25 postings
    "rag_vectors.sqlite",   # dense.db_path()        — dense vectors
    "rerank_cache.json",    # rag.rerank_cache_path() — LLM rerank orders
    "discovery.json",       # discovery._discovery_path()
    "_names.txt",           # complete.names_file()  — shell completion
    "commit_dates.json",    # commitdates.memo_path() — tap HEAD days by SHA
})


def logs_dir() -> Path:
    """Return the directory holding diagnostic logs and crash reports."""
    return boost_home() / "logs"


def state_dir() -> Path:
    """Return the state directory (pins, tags, policy, profiles, pulse)."""
    return boost_home() / "state"


def held_skills_dir() -> Path:
    """Where a quarantined or sidelined skill's store copy is held aside.

    Outside :func:`store_dir` on purpose: Gemini CLI and Codex read the
    canonical store directly, so a copy left there stays loaded whatever
    links boost removes.
    """
    return state_dir() / "held"


def quarantine_dir() -> Path:
    """Where `boost sync --prune` moves the store dirs it takes out.

    Beside the store, not in it: Codex and Gemini CLI read the store
    directly, and sync would see a dir left inside as unrecorded. Not under
    :func:`held_skills_dir` either, whose children are keyed by skill name —
    a skill called ``pruned`` would collide with a fixed subdir there.
    """
    return store_dir().parent / ".quarantine"


def tap_refresh_marker() -> Path:
    """File whose mtime records when the taps were last refreshed.

    An mtime rather than a JSON field: the only question asked of it is "how
    long ago", on the search path, where one `stat` is affordable and parsing
    anything is not.
    """
    return state_dir() / "last-tap-refresh"


def shard_sync_marker() -> Path:
    """File whose mtime records when published vectors were last ingested.

    Deliberately beside the tap marker and NOT under ``cache/``: `boost clean`
    sweeps `cache/*.json` whose stem is not a tap, and a marker there would be
    deleted on every clean — after which search would nag about vectors that
    were refreshed this morning. Same one-`stat` contract as the tap marker,
    for the same reason: search reads it, and search does no network.
    """
    return state_dir() / "last-shard-sync"


def snapshots_dir() -> Path:
    """Return the directory for ``snap-*`` store snapshot tarballs."""
    return state_dir() / "snapshots"


def lock_history_dir() -> Path:
    """Return the directory of timestamped ``lock-*.json`` lockfile copies."""
    return state_dir() / "lock-history"


def profiles_dir() -> Path:
    """Return the directory holding saved team profiles as JSON."""
    return state_dir() / "profiles"


def config_path() -> Path:
    """Return the path of boost's ``config.json``."""
    return boost_home() / "config.json"


def store_dir() -> Path:
    """Canonical store for installed skills."""
    return env_dir("BOOST_AGENTS_STORE") or home() / ".agents" / "skills"


def lockfile_path() -> Path:
    """Return the path of the v3 lock file inside the canonical store."""
    return store_dir() / ".skill-lock.json"


def pulse_path() -> Path:
    """Return the path of the append-only pulse event feed (JSONL)."""
    return state_dir() / "pulse.jsonl"


def policy_path() -> Path:
    """Return the path of the policy rules file, ``policy.json``."""
    return state_dir() / "policy.json"


def trusted_keys_path() -> Path:
    """Return the path of the trusted signing-keys store, ``trusted_keys.json``."""
    return state_dir() / "trusted_keys.json"


def package_root() -> Path:
    """The installed boost_cli package directory (holds bundled data/)."""
    return Path(__file__).resolve().parent.parent


def repo_root() -> Path:
    """The boost source checkout this module runs from."""
    return Path(__file__).resolve().parent.parent.parent


def launcher() -> Path:
    """Absolute path other processes should use to invoke boost.

    A pip/pipx install has no `boost` shim next to the package (repo_root()
    lands inside site-packages), so prefer the console script on PATH and
    fall back to the source-checkout shim.
    """
    found = shutil.which("boost")
    return Path(found) if found else repo_root() / "boost"


def boost_dirs() -> tuple[Path, ...]:
    """Every directory boost writes into — what :func:`ensure_dirs` creates.

    One list, so `boost heal --dry-run` names exactly the directories the real
    run's :func:`create_dirs` call makes rather than a hand-kept copy of them.
    """
    return (boost_home(), repos_dir(), cache_dir(), logs_dir(), state_dir(),
            snapshots_dir(), lock_history_dir(), profiles_dir(), store_dir())


def ensure_dirs() -> None:
    """Create every directory boost writes into (idempotent).

    Raises the ``OSError`` of the first refusal: callers that degrade (a tap
    cache, the rerank cache, the refresh marker) catch exactly that. A caller
    about to fail anyway wants :func:`require_dirs`.
    """
    for d in boost_dirs():
        d.mkdir(parents=True, exist_ok=True)


def require_dirs() -> None:
    """:func:`ensure_dirs` for a caller that cannot go on without them.

    Raises :class:`BoostError` naming the directory that refused and the one
    step that clears it: under a ``BOOST_HOME`` that was read-only, `boost
    tap` — the next step doctor recommends — exited 70 with a raw
    ``PermissionError``.
    """
    for d in boost_dirs():
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise dirs_refused(d, e) from e


def dirs_refused(d: Path, e: OSError) -> BoostError:
    """The error for a mkdir of `d` that raised `e` (see :func:`require_dirs`)."""
    block = refuses_writes(d)
    steps = [write_remedy(block)] if block else []
    if os.environ.get("BOOST_HOME"):
        steps.append("export BOOST_HOME=<a writable directory>")
    return BoostError(
        "could not create %s (%s)%s"
        % (tilde(d), e.strerror or e,
           ": " + not_writable(d, block) if block else ""),
        hint="%s, then re-run" % ", or ".join(steps) if steps else None,
        wrap=True)


def create_dirs(dirs) -> list[Path]:
    """Create each of `dirs` that can be created; return the ones that could not.

    :func:`ensure_dirs` stops at the first refusal, which is right for a
    caller about to write into the dir it failed on. It is wrong for one that
    is not: under a read-only ``~/.boost`` with no cache dir, doctor, heal and
    every journal write exited 70 creating a cache dir none of them needed.
    """
    refused = []
    for d in dirs:
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError:
            refused.append(d)
    return refused


def nearest_existing(p: Path) -> Path:
    """`p` itself if it exists, else its closest ancestor that does.

    ``os.path.lexists``, not ``Path.exists``: under a parent without search
    permission the stat raises, and that parent is the answer, not a crash.
    And a dangling symlink exists: no mkdir gets past one, so it is the answer
    too. Following it called ``~/.claude/skills -> /nonexistent`` creatable,
    and `boost heal --dry-run` promised a mkdir its run then failed.
    """
    while not os.path.lexists(p) and p != p.parent:
        p = p.parent
    return p


def refuses_writes(d: Path) -> Path | None:
    """The directory that stops boost writing into `d`, or None if nothing does.

    An existing `d` answers for itself. A missing one is created from its
    nearest existing ancestor, so that is the directory that refuses: a
    missing cache dir under a read-only ``~/.boost`` is blocked by
    ``~/.boost``, which no check of the cache dir alone can see. Doctor and
    heal both ask this, so a preview and the run it previews agree. A file or
    a dangling symlink where a directory belongs refuses too, since no mkdir
    gets past it.
    """
    here = nearest_existing(d)
    if here.is_dir() and os.access(here, os.W_OK | os.X_OK):
        return None
    return here


def in_the_way(block: Path) -> bool:
    """Something that is not a directory sits where a directory belongs:
    a file, or a symlink that leads nowhere or to a file."""
    return os.path.lexists(block) and not block.is_dir()


def not_writable(d: Path, block: Path) -> str:
    """Say why `d` cannot be written, given ``block = refuses_writes(d)``.

    The block is `d` itself or the ancestor that would not let it be created,
    and a directory that refuses or something that is not a directory at all.
    Doctor, heal and install share the wording.
    """
    unsearchable = not in_the_way(block) and not_searchable(block)
    why = "%s is %s" % (tilde(block), "not a directory" if in_the_way(block)
                        else "not searchable" if unsearchable
                        else "not writable")
    if block == d:
        return why
    # Under a dir with no search bit `d` may well exist; nothing can tell, so
    # "cannot be created" would be a guess, and on a real `~/.cursor/skills`
    # a wrong one.
    return "%s cannot be %s: %s" % (tilde(d), "reached" if unsearchable
                                    else "created", why)


def not_searchable(d: Path) -> bool:
    """A directory that is there and may not be searched: ``0o600``, say.

    Writable or not, nothing under it can be created, opened or even looked
    at, and ``chmod u+w`` leaves it exactly as stuck. A path that is not there
    is not unsearchable, so the remedy for one stays the plain ``u+w``.
    """
    return os.path.isdir(d) and not os.access(d, os.X_OK)  # noqa: FURB146


def write_remedy(block: Path) -> str:
    """The one step that clears `block`, from :func:`refuses_writes`.

    A directory needs its mode changed. A file or a dangling symlink where a
    directory belongs needs moving: ``chmod`` on a dangling link follows it
    and fails, so advising that was advice that could not work.
    """
    if in_the_way(block):
        return "move %s aside" % tilde(block)
    return "run `%s`" % chmod_command(block)


def save_refused(p: Path, e: OSError) -> BoostError:
    """The error for a write of `p` that raised `e`: names `p` and, when a
    directory is what refused, that directory and the one step that clears it.

    ``config.save`` and every state-file writer raise this, so a read-only
    ``~/.boost/state`` reads as one sentence with a remedy instead of an
    exit-70 crash report naming a ``PermissionError``.
    """
    block = refuses_writes(p.parent)
    return BoostError(
        "could not save %s (%s)%s"
        % (tilde(p), e.strerror or e,
           ": " + not_writable(p.parent, block) if block else ""),
        hint="%s, then re-run" % write_remedy(block) if block else None)


def chmod_command(block: Path) -> str:
    """The ``chmod`` that makes `block` writable *and* enterable.

    ``u+w`` alone was the advice for every refusing dir, and on a dir at
    ``0o600`` it changes nothing: the missing bit is search, not write.

    The path is shell-quoted, because the hint is a command to paste: an
    unquoted ``my proj/.boost`` handed chmod two arguments and failed. A
    leading ``~/`` stays outside the quotes, where the shell still expands it.
    """
    return "chmod u+%s %s" % ("wx" if not_searchable(block) else "w",
                              shell_path(block))


def shell_path(p) -> str:
    """`p` for display as one pasteable shell word, ``~`` still expandable.

    :func:`tilde` contracts $HOME, then the remainder is quoted by
    :func:`util.shell_arg` — ``'~/x'`` would not expand, so the ``~/`` is
    left bare in front of the quoted rest.
    """
    from . import util  # util imports paths at module level
    s = tilde(p)
    if s == "~":
        return s
    if s.startswith("~/"):
        return "~/" + util.shell_arg(s[2:])
    return util.shell_arg(s)
