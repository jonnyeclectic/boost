# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Thin git wrapper (stdlib subprocess only)."""
from __future__ import annotations

import contextlib
import fnmatch
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from ..errors import BoostError
from . import paths, util


def has_git() -> bool:
    """Return True when a `git` executable is on PATH."""
    return shutil.which("git") is not None


def require_git() -> None:
    """Raise the one "install git" error when `git` is not on PATH."""
    if not has_git():
        raise BoostError("git is required but was not found on PATH",
                        hint="install git, e.g. `xcode-select --install` or `brew install git`")


class BranchState(NamedTuple):
    """cwd's git state, keeping three states separate that callers used to
    flatten into one ``None``: no git binary on PATH, cwd outside any repo,
    and cwd inside a repo with no commits yet (``in_repo`` True, ``branch``
    None)."""
    has_git: bool
    in_repo: bool
    branch: str | None


def branch_state(cwd: Path | None = None) -> BranchState:
    """Return `cwd`'s :class:`BranchState`.

    Distinct from a bare ``None`` branch: a caller that only checked "do I
    have a branch name" could not tell a missing `git` binary from a cwd
    that simply isn't a repo, and reported both the same way.
    """
    if not has_git():
        return BranchState(has_git=False, in_repo=False, branch=None)
    cwd = cwd or Path.cwd()
    wt = run(["-C", str(cwd), "rev-parse", "--is-inside-work-tree"], check=False)
    if wt.returncode != 0 or wt.stdout.strip() != "true":
        return BranchState(has_git=True, in_repo=False, branch=None)
    proc = run(["-C", str(cwd), "rev-parse", "--abbrev-ref", "HEAD"], check=False)
    if proc.returncode == 0:
        return BranchState(has_git=True, in_repo=True,
                           branch=proc.stdout.strip() or None)
    # rev-parse resolves HEAD to a COMMIT, so it also fails on an unborn HEAD —
    # a repo between `git init` and its first commit. Readers here take a
    # `None` branch inside a repo for "not a repo at all": `boost context
    # status` printed "(not in a git repository)" while standing in one, and
    # `boost context apply` declined to do anything there. `symbolic-ref` reads
    # the ref HEAD points at without requiring it to exist yet, so the branch
    # is named from the first `git init` onward.
    sym = run(["-C", str(cwd), "symbolic-ref", "--short", "HEAD"], check=False)
    branch = sym.stdout.strip() or None if sym.returncode == 0 else None
    return BranchState(has_git=True, in_repo=True, branch=branch)


#: The locale categories ``LC_ALL`` overrode, other than messages. When boost
#: drops ``LC_ALL`` it hands its value to each of these, so only the language
#: of git's messages changes — not how it decodes a non-ASCII path.
_LC_KEPT = ("LC_CTYPE", "LC_COLLATE", "LC_NUMERIC", "LC_TIME", "LC_MONETARY")


def git_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment every git child of boost runs under: ``base`` (default
    ``os.environ``) with git's messages forced into English and its prompts off.
    """
    # GIT_LFS_SKIP_SMUDGE: taps are indexed for their Markdown, and boost
    # never reads an LFS payload. Without this, tapping a repo that stores
    # large media in LFS downloads all of it on clone — heygen-com/hyperframes
    # tracks 163 files totalling 578 MB (83 .mp4 regression baselines under
    # packages/producer/tests, plus .png/.webm/.mov) beside the 31 SKILL.md
    # files boost actually wants. Pointer files still check out as text, so
    # discovery is unaffected. Only takes effect where git-lfs is installed;
    # elsewhere it is inert.
    # GIT_TERMINAL_PROMPT=0: without it, a clone/fetch against a
    # deleted or private repo falls back to an interactive
    # "Username for 'https://github.com':" prompt — on a real
    # terminal this blocks tap/import/update forever, and in a
    # sandbox with no tty it dies as "Device not configured", an
    # unrelated-looking crash for what is really a 404. With the
    # flag set git fails fast instead, with wording clone_shallow
    # and pull() translate into the actual cause.
    # Messages in English: boost reads git's stderr for its meaning —
    # `_git_error`'s `fatal:` line, the credential-prompt and transport
    # markers, `_LEFT_BEHIND` — and git translates all of it. Under
    # LC_ALL=de_DE.UTF-8, `fatal:` is `Schwerwiegend:`, so a failed fetch was
    # reported as the tail of git's hint ("und das Repository existiert."),
    # and `compact` missed the heading over the files git kept and reported
    # "compacted" with them still on disk. LC_ALL outranks LC_MESSAGES, so it
    # is dropped and its value handed to the other categories: the character
    # set stays UTF-8 and a path with an é still round-trips.
    env = dict(os.environ if base is None else base)
    every = env.pop("LC_ALL", "")
    if every:
        env.update(dict.fromkeys(_LC_KEPT, every))
    env.update({"LC_MESSAGES": "C", "LANGUAGE": "C",
                "GIT_LFS_SKIP_SMUDGE": "1", "GIT_TERMINAL_PROMPT": "0"})
    return env


class GitTimeout(BoostError):
    """:func:`run` killed git on its timeout.

    A git that exits on its own, failing or not, releases the locks it took;
    a killed one cannot, so only this failure can leave a ``.lock`` behind.
    A type rather than the wording, because a failure's own text can say
    "timed out after" too: curl's connect timeout does.

    ``subcommand`` is the git subcommand that ran out of time, so a caller
    can tell a remote that never answered (:data:`NETWORK_SUBCOMMANDS`) from
    a local command that hung.
    """

    def __init__(self, message: str, hint: str | None = None, *,
                 subcommand: str = ""):
        super().__init__(message, hint=hint)
        self.subcommand = subcommand


#: The git subcommands on the update path that talk to a remote. A timeout in
#: one of them is the network's; :class:`KillSwitch` kills only these, since a
#: local command finishes in milliseconds and may hold ``index.lock``.
NETWORK_SUBCOMMANDS = frozenset({"ls-remote", "fetch", "clone"})


class Unreachable(BoostError):
    """git could not reach the remote at all: no connection, no name lookup.

    The message is the one a plain failure would carry; the type is what
    tells "the network is down" apart from "the remote said no" (a 404, a
    refused key, a missing ref). ``cause`` is git's own line naming why, which
    :func:`_git_error` would drop for ssh: its cause line comes before the
    generic ``fatal: Could not read from remote repository``.
    """

    def __init__(self, message: str, *, cause: str):
        super().__init__(message)
        self.cause = cause


class Cancelled(BoostError):
    """A git call refused or killed because its :class:`KillSwitch` was
    thrown: the caller stopped, so nothing about the remote is known."""


#: What git prints, lowercased, when it never reached the remote. Captured
#: from git 2.56.1 / curl 8.7.1 / OpenSSH 10.5p1 against a closed port and an
#: unresolvable ``.invalid`` host, plus libc's strerror for the connect()
#: failures ssh and ``git://`` print verbatim (macOS spells ETIMEDOUT
#: "operation timed out", glibc "connection timed out") and libcurl's own
#: text where git has no error buffer to show. ``tests/unit/
#: test_gitutil_unreachable.py`` holds the captures. A proxy that answers
#: ("CONNECT tunnel failed, response 502") is not here: something answered.
_UNREACHABLE = (
    "could not resolve host", "couldn't resolve host",     # curl, ssh
    "could not resolve proxy", "couldn't resolve proxy",   # curl
    "unable to look up",                                   # git://
    "failed to connect to", "couldn't connect to server",  # curl
    "timeout was reached",                                 # curl
    "connection refused", "network is unreachable", "network is down",
    "no route to host", "host is down",
    "operation timed out", "connection timed out",
)


def unreachable_cause(stderr: str) -> str:
    """git's line saying the remote was never reached, or "" if none does.

    The first line holding a :data:`_UNREACHABLE` marker, without git's
    ``fatal:`` and, for curl, without the ``unable to access '<url>':``
    that says which tap rather than why.
    """
    for line in stderr.splitlines():
        if any(m in line.lower() for m in _UNREACHABLE):
            line = line.strip().removeprefix("fatal: ")
            head, sep, tail = line.partition("': ")
            return tail if sep and head.startswith("unable to access '") else line
    return ""


def network_cause(err: BaseException) -> str:
    """Why ``err`` means the remote was never reached, or "" if it does not.

    An :class:`Unreachable` names its cause; a :class:`GitTimeout` in a
    network subcommand is its own (a remote that never answered); anything
    else -- a refusal, a local failure, a :class:`Cancelled` -- is not the
    network's doing.
    """
    if isinstance(err, Unreachable):
        return err.cause
    if isinstance(err, GitTimeout) and err.subcommand in NETWORK_SUBCOMMANDS:
        return err.message
    return ""


#: The :class:`KillSwitch` each thread's git calls run under, if any.
_BOUND = threading.local()


def _bound_switch() -> KillSwitch | None:
    """The calling thread's :class:`KillSwitch`, or None."""
    return getattr(_BOUND, "switch", None)


class KillSwitch:
    """Stops a group of git calls from another thread.

    `boost update` runs its taps in a thread pool, and nothing reaches a
    worker's git from outside: Ctrl-C lands in the main thread only, and git
    runs in its own session (:func:`_exec`), so the terminal's SIGINT never
    reaches it either. Ctrl-C at 5 s into an update against a stalled network
    measured 301 s to exit, every in-flight probe waiting out its timeout.

    A thread runs its git calls under a switch with :meth:`bound`. Once
    :meth:`throw` is called, from any thread, every running network
    subcommand (:data:`NETWORK_SUBCOMMANDS`) under it is killed and every
    later call refused, each raising :class:`Cancelled`. A local subcommand
    already running is left to finish: it takes milliseconds, and a killed
    `reset` would leave ``index.lock`` behind.

    A network subcommand under it that exits 0 has heard from its remote,
    and :meth:`heard` calls ``on_answer`` the moment it does -- not when the
    caller's whole job returns, which a slow fetch after a quick probe puts
    long after the remote answered. Whoever decides to throw a switch for a
    remote that looks down listens here, so a remote that answered is never
    one it gives up on. :meth:`throw` itself stays unconditional: Ctrl-C
    stops a remote that answered too.
    """

    def __init__(self, on_answer: Callable[[], None] | None = None) -> None:
        self._lock = threading.Lock()
        self._live: dict[subprocess.Popen, str] = {}
        self._on_answer = on_answer
        self.thrown = False

    def heard(self) -> None:
        """A network git under this switch exited 0: tell the listener.

        Called with no lock of this switch held, because the listener takes
        its own lock, and the thread that throws a switch on a host it gave
        up on holds that lock while it takes this one."""
        if self._on_answer is not None:
            self._on_answer()

    @contextlib.contextmanager
    def bound(self):
        """Run the calling thread's git calls under this switch for the block."""
        outer = _bound_switch()
        _BOUND.switch = self
        try:
            yield self
        finally:
            _BOUND.switch = outer

    def throw(self) -> None:
        """Kill every running network git under this switch; refuse new ones."""
        with self._lock:
            self.thrown = True
            live = [proc for proc, sub in self._live.items()
                    if sub in NETWORK_SUBCOMMANDS]
        for proc in live:
            # A child its own thread has reaped may hand its pid on.
            if proc.returncode is None:
                _signal_tree(proc)

    def _watch(self, proc: subprocess.Popen, subcommand: str) -> bool:
        """Track a started child; False if the switch is already thrown."""
        with self._lock:
            if self.thrown:
                return False
            self._live[proc] = subcommand
            return True

    def _release(self, proc: subprocess.Popen) -> None:
        """Stop tracking a child that is done."""
        with self._lock:
            self._live.pop(proc, None)


def run(args: list[str], cwd: Path | None = None, check: bool = True,
        timeout: int = 300) -> subprocess.CompletedProcess:
    """Run `git *args` with captured text output; return the CompletedProcess.

    Raises BoostError if git is missing, :class:`GitTimeout` on timeout, or
    (when `check`) BoostError on nonzero exit.
    """
    require_git()
    try:
        proc = _exec(
            ["git", *args], cwd=str(cwd) if cwd else None, timeout=timeout,
            env=git_env(),
        )
    except subprocess.TimeoutExpired:
        name = _subcommand(args)
        raise GitTimeout("git%s timed out after %ds"
                         % (" " + name if name else "", timeout),
                         subcommand=name) from None
    if check and proc.returncode != 0:
        name = _subcommand(args)
        text = proc.stderr or proc.stdout or ""
        lock = git_lock_path(text)
        raise BoostError("git%s failed: %s"
                         % (" " + name if name else "", _git_error(text)),
                         hint=lock_hint(lock) if lock else None)
    return proc


def _exec(argv: list[str], *, cwd: str | None, timeout: float,
          env: dict[str, str], text: bool = True) -> subprocess.CompletedProcess:
    """`subprocess.run(argv, capture_output=True, text=True)`, except that a
    timeout (or an interrupt) kills git's whole process tree, not only git.

    `subprocess.run(timeout=)` SIGKILLs the direct child and nothing else, and
    git does its network work in children — `git clone`/`fetch` over https run
    `git remote-http` and `git-remote-http`. Measured against a server that
    accepts and never answers: after "git clone timed out" both helpers were
    still running, reparented to PID 1 and holding the connection, long after
    boost had exited. So git runs as the leader of its own session (POSIX) and
    the timeout kills the group; on Windows `taskkill /T` walks the tree.

    Under a thrown :class:`KillSwitch` it raises :class:`Cancelled` without
    starting anything, and a network subcommand the switch killed raises it
    too, rather than returning a failure the caller would act on. A network
    subcommand that exits 0 under a switch tells it so (:meth:`KillSwitch.
    heard`) before returning. Only a success: a killed git fails with
    nothing on stderr as well, so no failure is sure to be the remote's.
    """
    switch = _bound_switch()
    sub = _subcommand(argv[1:])
    if switch is not None and switch.thrown:
        raise _cancelled(sub)
    kwargs: dict = {}
    if sys.platform != "win32":
        kwargs["start_new_session"] = True
    # Git emits UTF-8 paths and messages on every platform; without an
    # explicit encoding, text mode decodes with the locale code page (cp1252
    # on en-US Windows), where a Cyrillic or CJK file name raises
    # UnicodeDecodeError out of `ls-files -z`.
    with subprocess.Popen(argv, cwd=cwd, env=env, text=text,
                          encoding="utf-8" if text else None,
                          errors="replace" if text else None,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          **kwargs) as proc:
        if switch is not None and not switch._watch(proc, sub):
            # Thrown between the check above and the start.
            _kill_tree(proc)
            raise _cancelled(sub)
        try:
            out, err = _communicate(proc, timeout, switch, sub)
        except BaseException:
            # Ctrl-C too: in its own session git no longer gets the
            # terminal's SIGINT, and Popen's __exit__ would wait on it.
            _kill_tree(proc)
            raise
        finally:
            if switch is not None:
                switch._release(proc)
    if switch is not None and sub in NETWORK_SUBCOMMANDS:
        if proc.returncode == 0:
            switch.heard()
        elif switch.thrown:
            raise _cancelled(sub)
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


#: Seconds between kills of a network git whose switch was thrown. One kill
#: is not always enough: a SIGKILL to the group that lands while git is
#: forking misses the child being born, and that child holds the pipes open
#: until its own timeout. Measured on macOS, throwing as soon as the child
#: had started: 26 throws in 200 left a `sleep 60` running, 0 with this.
_RESIGNAL = 0.2


def _communicate(proc: subprocess.Popen, timeout: float,
                 switch: KillSwitch | None, sub: str) -> tuple:
    """``proc.communicate(timeout=timeout)``, killing ``proc``'s group again
    every :data:`_RESIGNAL` seconds once ``switch`` is thrown, if ``sub`` is
    one it kills. The leader is not reaped until its pipes close, so its pid
    -- the group's id -- cannot be handed on while this waits."""
    if switch is None or sub not in NETWORK_SUBCOMMANDS:
        return proc.communicate(timeout=timeout)
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        try:
            return proc.communicate(timeout=min(_RESIGNAL, left))
        except subprocess.TimeoutExpired:
            if left <= _RESIGNAL:
                raise
            if switch.thrown:
                _signal_tree(proc)


def _cancelled(sub: str) -> Cancelled:
    """The :class:`Cancelled` for a git `sub` a thrown switch stopped."""
    return Cancelled("git %s not run: the update was stopped" % sub)


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill `proc` and every process it started, then reap it."""
    _signal_tree(proc)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.communicate(timeout=5)


def _signal_tree(proc: subprocess.Popen) -> None:
    """Kill `proc` and every process it started, without reaping it: safe
    from a thread other than the one waiting on `proc`."""
    if sys.platform == "win32":
        # Best effort, bounded: a taskkill that is missing or hangs must not
        # replace the timeout being reported with an error of its own.
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, check=False, timeout=10)
        with contextlib.suppress(OSError):
            proc.kill()
    else:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)


def _subcommand(args: list[str]) -> str:
    """The git subcommand in `args`, skipping global flags.

    Most calls in this module are repo-scoped (`-C <path> …`), so `args[0]` is
    `-C` and every one of their failures read `git -C failed` — naming a flag
    as if it were the command. `-C` and `-c` take a value; other leading flags
    do not.
    """
    i = 0
    while i < len(args):
        if args[i] in ("-C", "-c"):
            i += 2
        elif args[i].startswith("-"):
            i += 1
        else:
            return args[i]
    return ""


def _git_error(text: str) -> str:
    """Pull the one useful line out of git's multi-line failure output.

    git states the cause first and then advises, so the LAST line is usually the
    tail of a prose hint. A missing remote prints::

        fatal: '/nope' does not appear to be a git repository
        fatal: Could not read from remote repository.
        <blank>
        Please make sure you have the correct access rights
        and the repository exists.

    Taking the last line surfaced "and the repository exists." — a sentence
    fragment, with the one line that names the bad path thrown away. Prefer the
    first ``fatal:``/``error:`` line, which is git's own convention for the
    cause, and fall back to the last non-empty line for output that has neither.
    """
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    for line in lines:
        low = line.lower()
        if low.startswith(("fatal:", "error:")):
            return line
    return lines[-1] if lines else "unknown error"


# The wording git uses once GIT_TERMINAL_PROMPT=0 stops it from blocking on a
# credential prompt — all three cover the same underlying cause (a repo that
# does not exist, or exists but is private to the caller).
_CREDENTIAL_PROMPT_MARKERS = (
    "could not read username",
    "repository not found",
    "authentication failed",
)


def _credential_error(spec: str, stderr: str) -> BoostError | None:
    """A friendlier BoostError for a 404/private remote, or None otherwise.

    git's own text here — "could not read Username for '...': terminal
    prompts disabled" — reads as a login problem, not the actual cause. Name
    the spec and say what is really going on instead.
    """
    low = stderr.lower()
    if any(m in low for m in _CREDENTIAL_PROMPT_MARKERS):
        return BoostError("%s: repository not found or private" % spec,
                          hint="check the spelling, or that you have access")
    return None


# git's remote-helper transports run arbitrary commands straight from the URL
# (notably `ext::sh -c …`), so refuse them outright — boost only ever clones
# real http(s)/ssh/git remotes.
_UNSAFE_TRANSPORTS = ("ext::", "file::", "fd::")


# The working tree boost actually reads. `catalog.scan_dir` opens exactly three
# things: SKILL.md and loose workflow Markdown (`*.md`, which also covers the
# Copilot files named by a second extension, `catalog.KIND_SUFFIXES`), the rule
# suffixes (`*.mdc`), and the rule filenames. Everything else a tap ships is freight —
# measured across 458 taps on one machine, 12 GB of clones held 1.9 GB of
# Markdown; `Shopify/agent-skills` was 611 MB for the 30 SKILL.md files boost
# wanted, and checks out at 11 MB under this cone with a byte-identical catalog.
#
# Deliberately duplicated from catalog.RULE_SUFFIXES / RULE_FILENAMES rather
# than imported: catalog imports gitutil, so the dependency cannot run the other
# way without a cycle. `tests/unit/test_gitutil_sparse.py` fails the build if the
# two ever drift, which is what keeps the duplication honest.
#
# `/.boost/*` is not Markdown and is not optional: it holds `tap.manifest` and
# `tap.manifest.minisig` (core.provenance). Left out of the cone, every signed
# tap silently reports `unsigned` — a signature check that fails open, which is
# worse than one that fails.
#
# The three JSON names are an Agent Plugins package's manifest and configs
# (`agentplugin.FILES`, repeated here for the same import-cycle reason). They
# are bare names so they match at any depth, a plugin being any directory of a
# tap: without them a plugin skill's install could not say which MCP servers
# and hooks its plugin declares, because the files never reached the disk.
#
# They joined after clones already existed, so a clone made before them holds
# none of their blobs, and nothing adds them to its cone: an install reads a
# plugin's own files from the object store there (`store.plugin_declared`).
# Anything that `set`s the cone on an existing clone, or re-clones one, takes
# :func:`cone_patterns`, never this tuple whole: a `set` naming them fetches,
# and offline it fails after it has already emptied the clone, and a re-clone
# given them fetches files the old clone never had.
PLUGIN_PATTERNS = ("plugin.json", "mcp.json", "hooks.json")
SPARSE_PATTERNS = ("*.md", "*.mdc",
                   ".cursorrules", ".windsurfrules", ".clinerules",
                   "/.boost/*",
                   *PLUGIN_PATTERNS)

# git ≥2.25 for `--sparse`, ≥2.19 for `--filter`. Older git reports the flag as
# unknown rather than degrading, so we retry without it. A server that cannot
# filter needs no handling: git warns and sends everything by itself.
_NO_SUCH_OPTION = ("unknown option", "unrecognized option", "unknown switch")


def clone_shallow(url: str, dest: Path, sparse: bool = True,
                  patterns=SPARSE_PATTERNS) -> None:
    """Shallow-clone (`--depth 1`) `url` into `dest`, creating parent dirs.

    By default the clone is *blobless and sparse*: only the Markdown boost
    indexes is fetched and checked out (:data:`SPARSE_PATTERNS`), and anything
    else is left in the promisor remote until :func:`materialize` asks for it.
    Pass ``sparse=False`` for a full working tree — `boost import`, which reads
    a repo's whole contents rather than its catalog. ``patterns`` is the cone:
    `boost compact --reclone` gives a re-clone the old clone's own
    (:func:`cone_patterns`).

    Raises BoostError for unsafe remote-helper transports like `ext::`.
    """
    if url.lstrip().lower().startswith(_UNSAFE_TRANSPORTS):
        raise BoostError(
            "refusing to clone via unsafe git transport: %s" % url,
            hint="use an https://, ssh://, or git@ remote")
    dest.parent.mkdir(parents=True, exist_ok=True)
    # `-c core.autocrlf=false`: check out tap content byte-for-byte. On Windows
    # the default `autocrlf=true` rewrites LF->CRLF on checkout, which would
    # change the bytes of a signed manifest (core.provenance) and any content we
    # digest for integrity — so a tap that verifies on Linux would fail on
    # Windows. Forcing it off makes a clone identical across platforms.
    # `--` ends option parsing so a URL beginning with `-` cannot be read as a
    # git flag — argument-injection defense-in-depth beside registry.parse_spec.
    base = ["clone", "--depth", "1", "--quiet",
            "-c", "core.autocrlf=false", "-c", "core.eol=lf"]
    tail = ["--", url, str(dest)]
    existed = dest.exists()
    try:
        _clone(base, tail, url, dest, sparse, patterns)
    except BaseException:
        # A clone that failed or timed out part-way leaves `dest/.git` behind:
        # not a tap (nothing recorded it), yet a directory under repos/ that
        # every later look at the disk takes for one. Only a dir this call
        # created is removed — a caller's existing tree is not ours to delete.
        if not existed:
            # util.remove_path, not shutil.rmtree(ignore_errors=True): git
            # writes its objects read-only, which Windows will not unlink.
            with contextlib.suppress(OSError):
                util.remove_path(dest)
        raise


def _clone(base: list[str], tail: list[str], url: str, dest: Path,
           sparse: bool, patterns) -> None:
    """The body of :func:`clone_shallow`, which owns cleanup on failure."""
    if not sparse:
        _clone_or_translate([*base, *tail], url)
        _refuse_empty(dest, url)
        return

    proc = run([*base, "--filter=blob:none", "--sparse", *tail],
               timeout=600, check=False)
    if proc.returncode != 0:
        stderr = (proc.stderr or "") + (proc.stdout or "")
        if not any(m in stderr.lower() for m in _NO_SUCH_OPTION):
            _raise_git_error("git clone failed", url, stderr)
        # Too old for --sparse/--filter: a full clone still works, just larger.
        shutil.rmtree(dest, ignore_errors=True)
        _clone_or_translate([*base, *tail], url)
    else:
        set_sparse_cone(dest, patterns)
    _refuse_empty(dest, url)


def _refuse_empty(dest: Path, url: str) -> None:
    """Raise, removing `dest`, when the clone has no commit at all.

    git clones a repo with no commits without complaint, so `boost tap` of a
    freshly `git init`ed directory reported "tapped (0 items)" over skills
    sitting uncommitted in its working tree — and the next `boost update` died
    on git's own "ambiguous argument 'FETCH_HEAD'". A tap is a clone, and a
    clone carries only what was committed.
    """
    if run(["-C", str(dest), "rev-parse", "--verify", "--quiet", "HEAD"],
           check=False).returncode == 0:
        return
    shutil.rmtree(dest, ignore_errors=True)
    raise BoostError("%s has no commits" % url,
                     hint="commit your skills first — a tap indexes committed "
                          "content only")


def _clone_or_translate(argv: list[str], url: str) -> None:
    """`run(argv, timeout=600)`, translating a credential-prompt failure.

    Runs with ``check=False`` and inspects the raw output itself rather than
    catching the BoostError `run` would otherwise raise: `_git_error` keeps
    only the first `fatal:`/`error:` line, which for a 404 discards the
    preceding `remote: Repository not found.` line `_credential_error` also
    matches against.
    """
    proc = run(argv, timeout=600, check=False)
    if proc.returncode != 0:
        stderr = (proc.stderr or "") + (proc.stdout or "")
        _raise_git_error("git clone failed", url, stderr)


def _raise_git_error(prefix: str, spec: str, stderr: str) -> None:
    """Raise a BoostError for a failed git op, translating a credential
    prompt into the actual cause first."""
    cred = _credential_error(spec, stderr)
    if cred is not None:
        raise cred
    message = "%s: %s" % (prefix, _git_error(stderr))
    cause = unreachable_cause(stderr)
    if cause:
        raise Unreachable(message, cause=cause)
    raise BoostError(message)


def set_sparse_cone(repo: Path, patterns=SPARSE_PATTERNS) -> None:
    """Restrict `repo`'s working tree to `patterns`.

    `--no-cone` because cone mode matches directory prefixes only, and boost
    needs `*.md` at any depth.
    """
    # Under the same lock as :func:`_sparse_add`, which deletes a
    # sparse-checkout.lock it finds while holding it: a `boost compact`
    # running `set` beside an install must not have its live lock taken.
    repo = Path(repo)
    first, *rest = _argv_batches(list(patterns))
    with _sparse_guard(repo), _own_index_lock(repo):
        run([*_RAW_PATHS, "-C", str(repo), "sparse-checkout", "set",
             "--no-cone", *first])
        for batch in rest:
            run([*_RAW_PATHS, "-C", str(repo), "sparse-checkout", "add",
                 *batch])
    _SPARSE[str(repo)] = True


#: Characters of patterns one git command line is given. Windows caps the
#: whole line at 32,767, and a tap with hundreds of installed skills names a
#: pattern for each.
_ARGV_CHARS = 24_000


def _argv_batches(patterns: list[str]) -> list[list[str]]:
    """``patterns`` in order, split so each list fits one command line. At
    least one list, empty when ``patterns`` is."""
    batches: list[list[str]] = [[]]
    used = 0
    for pattern in patterns:
        cost = len(pattern) + 1
        if batches[-1] and used + cost > _ARGV_CHARS:
            batches.append([])
            used = 0
        batches[-1].append(pattern)
        used += cost
    return batches


@contextlib.contextmanager
def _own_index_lock(repo: Path) -> Iterator[None]:
    """Remove the ``index.lock`` a git run in here leaves when it times out.

    Only one that was absent on the way in: one already there is another git
    process's. Suppressed: git may have died before taking it, a gitfile
    clone's ``.git`` is no directory, and the timeout is the error worth
    reporting.
    """
    index_lock = repo / ".git" / "index.lock"
    held = index_lock.exists()
    try:
        yield
    except GitTimeout:
        if not held:
            with contextlib.suppress(OSError):
                index_lock.unlink()
        raise


def cone_patterns(repo: Path) -> tuple[str, ...]:
    """:data:`SPARSE_PATTERNS` as ``repo`` holds them without a fetch.

    Every pattern, less each of :data:`PLUGIN_PATTERNS` that the clone's cone
    file does not already list. A clone made before those names joined the
    cone never downloaded their blobs, so a `set` naming them goes to the
    network: online it fetches files the clone never had, and offline it
    fails after the `set` has emptied every materialized skill. A clone with
    no cone file (made before taps went sparse) gets the patterns it always
    got. One file read, no subprocess.
    """
    have = _sparse_list(repo) or set()
    return tuple(p for p in SPARSE_PATTERNS
                 if p not in PLUGIN_PATTERNS or p in have)


def narrow(repo: Path, patterns=None, keep: Iterable[str] = (),
           links: Iterable[str] = ()) -> None:
    """Apply the sparse cone to an existing clone, in place and offline.

    For the clones already on disk when taps went sparse. The freight leaves the
    working tree; `.git` keeps every blob it already downloaded, because a clone
    cannot be made blobless after the fact — that needs a re-clone.

    ``patterns`` defaults to the clone's own :func:`cone_patterns`, which is
    what keeps it offline on a clone older than a pattern.

    ``keep`` is the directories to leave whole (:func:`materialize`) and
    ``links`` the paths their symlinks need (:func:`materialize_paths`). They
    go into the one `set`: resetting the cone without them and adding each
    back cost a git process and a full ``ls-files`` per installed skill. It
    also emptied them all first, so one that could not be fetched took the
    rest with it; named in the `set`, they never leave the disk. Each is
    checked there afterwards, from one ``ls-files``.

    Only what the cone already lists goes into the `set`, or everything for a
    clone with no cone file, which has every blob. A path it does not list may
    need the network, and a `set` that fails to fetch has already removed the
    freight while the cone file still lists it: the next install of a skill
    in that freight read as whole and copied half. Those are widened to
    afterwards (:func:`widen`), where a failure removes nothing.

    The refresh is load-bearing: git silently declines to remove a path it
    considers not up to date, so a clone whose mtimes have moved — a restored
    backup, a copied BOOST_HOME — keeps every file while reporting success.
    `update-index --refresh` exits nonzero precisely when it had work to do.
    """
    if patterns is None:
        patterns = cone_patterns(repo)
    run(["-C", str(repo), "update-index", "--refresh"], check=False)
    have = _sparse_list(repo)
    keep, links = list(keep), list(links)
    absent = ([], []) if have is None else _unlisted(have, keep, links)
    rels, kept = _kept_patterns([d for d in keep if d not in absent[0]],
                                [p for p in links if p not in absent[1]])
    set_sparse_cone(repo, (*patterns, *kept))
    left = _reapply(repo)
    if left and owned_clone(repo):
        # A tracked file with local edits is the one thing the refresh cannot
        # fix: git keeps it, warns on stderr, and exits 0 — so compact
        # reported "compacted" over a file still on disk. Boost owns this
        # clone and only ever reads it, so the edit is put back to the commit
        # (its blob is local: the file was checked out) and the cone retried.
        run([*_RAW_PATHS, "--literal-pathspecs", "-C", str(repo), "checkout",
             "--", *left])
        left = _reapply(repo)
    if left:
        raise BoostError(
            "git kept %d locally modified file%s outside the sparse cone: %s"
            % (len(left), "" if len(left) == 1 else "s", ", ".join(left)),
            hint="discard the edits (`git -C %s checkout -- .`), then run "
                 "`boost compact` again" % util.shell_arg(str(repo)),
            wrap=True)
    if rels:
        _restore_kept(
            repo, _require_checked_out(repo, *rels, changed=True), patterns)
    widen(repo, *absent)


def _restore_kept(repo: Path, changed: list[str],
                  patterns: Iterable[str]) -> None:
    """Put ``changed``, files of the kept directories that were edited or
    deleted in the clone, back to the commit: as resetting the cone without
    them and adding them back once did. Only in a clone boost owns, and not a
    file ``patterns`` match, which that never touched."""
    lost = [path for path in changed
            if not any(fnmatch.fnmatchcase(part.lower(), pattern)
                       for part in path.split("/") for pattern in patterns)]
    if lost and owned_clone(repo):
        for batch in _argv_batches(lost):
            run([*_RAW_PATHS, "--literal-pathspecs", "-C", str(repo),
                 "checkout", "--", *batch])


#: The heading git prints, on stderr and with exit 0, over the tracked files it
#: declined to remove because they differ from the index.
_LEFT_BEHIND = "not up to date and were left despite sparse patterns"


def _reapply(repo: Path) -> list[str]:
    """`sparse-checkout reapply`; return the paths git left behind."""
    # quotepath off: the names are read back as paths, not displayed.
    proc = run([*_RAW_PATHS, "-c", "core.quotepath=false", "-C", str(repo),
                "sparse-checkout", "reapply"], check=False)
    left: list[str] = []
    listing = False
    for line in (proc.stderr or "").splitlines():
        if _LEFT_BEHIND in line:
            listing = True
        elif listing and line[:1] == "\t":
            left.append(line.strip())
        elif listing:
            listing = False
    return left


def owned_clone(repo: Path) -> bool:
    """True when ``repo`` is a git clone boost made, under its repos dir.

    The gate in front of every destructive git step (discarding edits,
    `git clean`): those are right for a tap clone, which boost only ever
    reads, and wrong anywhere else. Three things must hold — the path sits
    strictly inside :func:`paths.repos_dir` (both sides resolved, so a symlink
    out of it does not count), it has its own ``.git`` directory, and git
    agrees it is the top of its work tree. The last is what stops a plain
    directory there (the builtin tap) from resolving to an enclosing repo — a
    ``$HOME`` kept in git — and cleaning *that*.

    git names its top in the case on disk, and ``resolve()`` keeps whatever
    case it was given, so on APFS a tap configured as ``Leonxlnx/x`` over a
    clone at ``repos/leonxlnx__x`` failed the last check and was never
    cleaned. A respelling that differs **by case alone** is put to the
    filesystem; any other is refused without asking, because ``samefile``
    compares only ``(st_dev, st_ino)`` and a mount that reports inode 0 (some
    FAT, SMB and FUSE ones) calls every two paths on it one file — which
    would let the enclosing repo through.
    """
    try:
        root = paths.repos_dir().resolve()
        real = Path(repo).resolve()
    except OSError:
        return False
    # `parents` never holds the path itself, so the repos dir fails too.
    if root not in real.parents:
        return False
    if not (real / ".git").is_dir():
        return False
    proc = run(["-C", str(real), "rev-parse", "--show-toplevel"], check=False)
    if proc.returncode != 0:
        return False
    try:
        top = Path(proc.stdout.strip()).resolve()
        return top == real or (str(top).casefold() == str(real).casefold()
                               and os.path.samefile(top, real))
    except OSError:
        return False


def _clean(repo: Path) -> None:
    """Remove untracked files from a boost-owned clone; never ignored ones.

    `reset --hard` restores tracked files only, so a file planted in a clone
    survived every update and was indexed and installed as if it came from
    the commit the tap reports. ``-fd``, never ``-x``: an ignored file is not
    scanned as content, and boost has no business deleting it.
    """
    if owned_clone(repo):
        run(["-C", str(repo), "clean", "-fd", "--quiet"])


# repo path -> is-sparse, for the lifetime of the process. `materialize` runs
# once per installed skill in the loops `outdated`, `drift` and `sync` build, and
# a git subprocess each time cost ~135 ms — 4.5 s added to a 33-skill machine.
# Sparseness only changes through this module, which invalidates on the way.
_SPARSE: dict[str, bool] = {}


def forget_sparse(repo: Path) -> None:
    """Drop the remembered is-sparse answer for ``repo``: another clone was
    moved into its place, and the answer was about the old one."""
    _SPARSE.pop(str(repo), None)


def _sparse_list(repo: Path) -> set[str] | None:
    """Patterns in `repo`'s sparse-checkout file, or None if it has none.

    A plain file read, so the common "already materialized" answer costs no
    subprocess at all.
    """
    try:
        text = (Path(repo) / ".git" / "info"
                / "sparse-checkout").read_text(encoding="utf-8")
    except OSError:
        return None
    return {_pattern_line(ln) for ln in text.splitlines()
            if ln.strip() and not ln.startswith("#")}


def _pattern_line(line: str) -> str:
    """One sparse-checkout line as git reads it: an escaped trailing space
    (``\\ ``, which :func:`sparse_escape` writes) is part of the pattern."""
    body = line.strip()
    tail = line.rstrip("\r")
    return tail.lstrip() if tail.endswith("\\ ") else body


def is_sparse(repo: Path) -> bool:
    """True when `repo` has a sparse checkout configured."""
    key = str(repo)
    if key not in _SPARSE:
        proc = run(["-C", key, "config", "--get", "core.sparseCheckout"],
                   check=False)
        _SPARSE[key] = proc.stdout.strip().lower() == "true"
    return _SPARSE[key]


#: What git's no-cone sparse-checkout (gitignore) syntax reads as a wildcard
#: or an escape rather than as itself.
_PATTERN_SPECIAL = frozenset("\\[]*?")


def sparse_escape(rel: str) -> str:
    """``rel`` spelled as a sparse-checkout pattern matching only itself.

    The cone is no-cone (gitignore syntax), and `sparse-checkout add` writes
    a pattern verbatim, so a skill dir named ``glob[1]`` added as
    ``/skills/glob[1]/*`` was a character class matching ``glob1``: the real
    dir was never checked out and its ``scripts/`` installed as nothing,
    with no error. Each metacharacter takes a backslash, and so does a
    trailing space, which gitignore otherwise strips. A leading ``!`` or
    ``#`` needs nothing: every pattern built from this starts with ``/``.
    """
    out = "".join("\\" + c if c in _PATTERN_SPECIAL else c for c in rel)
    stripped = out.rstrip(" ")
    return stripped + "\\ " * (len(out) - len(stripped))


def materialize(repo: Path, rel_dir: str) -> None:
    """Widen `repo`'s sparse checkout so all of `rel_dir` is on disk.

    A skill's own files — `scripts/`, `assets/`, `references/` — sit outside the
    Markdown cone, so they exist in the index but not the working tree. Copying
    such a directory without this step succeeds and silently installs a skill
    with its scripts missing, which is why every consumer of a tap's real files
    goes through ``store.source_dir_for``.

    Uses `add`, never `set`: `set` replaces the pattern list and would un-fetch
    every previously materialized skill. A no-op on full clones (including every
    clone made before taps went sparse).

    A skill at the repo root (``rel_dir`` ``"."``) owns the whole tree, so the
    cone widens to ``/*``. This was once a no-op on the theory that the root
    needs no narrowing, but a sparse clone's root holds only Markdown: the
    skill's ``scripts/`` installed as nothing while verify, drift and doctor
    all called the copy healthy.

    An unreadable sparse-checkout file falls through to the git-config check
    rather than returning early: degrading to slower-but-correct is fine, and
    degrading to a silently incomplete copy is the bug this function exists to
    prevent.
    """
    rel, patterns = _dir_patterns(rel_dir)
    if is_materialized(repo, rel_dir):
        return
    _sparse_add(Path(repo), patterns, rel)
    _require_checked_out(Path(repo), rel)


def _dir_patterns(rel_dir: str) -> tuple[str, list[str]]:
    """``(rel, patterns)``: the cone patterns that check out all of
    ``rel_dir``, ``rel`` being the path :func:`materialize` reports."""
    rel = rel_dir.strip("/")
    if rel in ("", "."):
        return ".", ["/*"]
    return rel, ["/%s/*" % sparse_escape(form) for form in _spellings(rel)]


def _path_patterns(rel: str) -> list[str]:
    """The cone patterns for ``rel`` as itself and as a directory: what a
    symlink leads to may be either."""
    return [p for form in map(sparse_escape, _spellings(rel))
            for p in ("/%s" % form, "/%s/*" % form)]


def _kept_patterns(dirs: Iterable[str],
                   paths: Iterable[str]) -> tuple[list[str], list[str]]:
    """``(rels, patterns)`` for whole ``dirs`` and link-target ``paths``:
    the cone patterns that check them out, and the paths those cover."""
    rels: list[str] = []
    patterns: list[str] = []
    for rel_dir in dirs:
        rel, these = _dir_patterns(rel_dir)
        rels.append(rel)
        patterns += these
    for path in paths:
        rel = path.strip("/")
        if rel and rel != ".":
            rels.append(rel)
            patterns += _path_patterns(rel)
    return list(dict.fromkeys(rels)), list(dict.fromkeys(patterns))


def _unlisted(have: set[str], dirs: Iterable[str],
              paths: Iterable[str]) -> tuple[list[str], list[str]]:
    """The ``dirs`` and ``paths`` whose patterns are not all in ``have``."""
    return ([d for d in dirs if not have.issuperset(_dir_patterns(d)[1])],
            [p for p in paths
             if not have.issuperset(_kept_patterns((), [p])[1])])


def _name_some(rels: list[str]) -> str:
    """The first five of ``rels``, and how many more there are."""
    more = len(rels) - 5
    return ", ".join(rels[:5]) + (" and %d more" % more if more > 0 else "")


def widen(repo: Path, dirs: Iterable[str], paths: Iterable[str]) -> None:
    """:func:`materialize` each of ``dirs`` and :func:`materialize_paths`
    each of ``paths``, in one `sparse-checkout add` and one ``ls-files``."""
    have = _sparse_list(repo) or set()
    # Only what is missing: a failure names these, not all the caller keeps.
    rels, patterns = _kept_patterns(*_unlisted(have, dirs, paths))
    patterns = [p for p in patterns if p not in have]
    if not patterns or not is_sparse(Path(repo)):
        return
    _sparse_add(Path(repo), patterns, _name_some(rels))
    _require_checked_out(Path(repo), *rels)


def is_materialized(repo: Path, rel_dir: str) -> bool:
    """Whether all of ``rel_dir`` is already on disk: :func:`materialize`
    would return without touching git, so reading it costs no fetch.

    For a caller that may read a skill's tree but must not widen the cone
    to do it. A widened cone checks the new paths out, and on a blobless
    clone that downloads them. `boost compact` narrows a clone back to the
    Markdown cone and the skills installed from where it runs, so another
    project's are not whole after it.
    """
    _rel, patterns = _dir_patterns(rel_dir)
    have = _sparse_list(repo)
    if have is not None and all(p in have for p in patterns):
        return True
    return not is_sparse(Path(repo))


#: Passed to every git call that writes or reads a sparse pattern or an index
#: path. macOS git defaults ``core.precomposeunicode`` to true and rewrites its
#: *argv* to NFC, so a pattern for a path the index holds in NFD (a repo
#: authored on Linux: ``cafe\u0301``) was stored precomposed and matched
#: nothing. The skill's ``scripts/`` stayed skip-worktree and installed as
#: nothing, while doctor, drift and verify all called the copy healthy.
_RAW_PATHS = ["-c", "core.precomposeunicode=false"]


def _spellings(rel: str) -> list[str]:
    """``rel`` in NFC and NFD, deduplicated (one entry for plain ASCII).

    The name boost holds comes from a directory walk, and which form that
    returns depends on the filesystem (HFS+ decomposes, APFS keeps what git
    wrote), not on what the index records. A pattern in each form matches
    whichever one the index holds.
    """
    return list(dict.fromkeys(unicodedata.normalize(f, rel)
                              for f in ("NFC", "NFD")))


def _fold(path: str) -> str:
    """``path`` as a case- and normalization-insensitive filesystem sees it."""
    return unicodedata.normalize("NFC", path).casefold()


def _require_checked_out(repo: Path, *rels: str,
                         changed: bool = False) -> list[str]:
    """Refuse when a file under one of ``rels`` is still outside the sparse
    checkout, naming the first. With ``changed``, returns the files under them
    that differ from the index, a deleted one included; else nothing.

    Run once, right after the cone was widened for them: a pattern git
    stored but did not match leaves the files skip-worktree, and the copy
    that follows would install the half that exists and report success.
    """
    also = ["-c", "-m"] if changed else []
    proc = run([*_RAW_PATHS, "-C", str(repo), "ls-files", *also, "-t", "-z"],
               check=False)
    records = (proc.stdout or "").split("\0")
    outside = [rec[2:] for rec in records if rec.startswith("S ")]
    for rel in rels:
        _refuse_skipped(repo, rel, outside)
    return [rec[2:] for rec in records if rec.startswith("C ")
            and any(_under(rel, rec[2:]) for rel in rels)]


def _under(rel: str, path: str) -> bool:
    """Whether index path ``path`` is ``rel`` or under it.

    Normalization only, never case: on a case-sensitive clone ``skills/Lint``
    is another skill, rightly left outside the checkout that widened
    ``skills/lint``. The root (``"."``) owns every path. ``rel`` itself
    matches too: a link may lead to a file.
    """
    want = unicodedata.normalize("NFC", rel)
    path = unicodedata.normalize("NFC", path)
    return rel == "." or path == want or path.startswith(want + "/")


def _refuse_skipped(repo: Path, rel: str, outside: list[str]) -> None:
    """Raise when one of ``outside``, the index paths no checkout holds, is
    ``rel`` or under it."""
    skipped = [path for path in outside if _under(rel, path)]
    if skipped:
        raise BoostError(
            "could not check out %d file%s of %s from the %s tap (%s), so "
            "installing it would copy a partial skill"
            % (len(skipped), "" if len(skipped) == 1 else "s",
               "the repo root" if rel == "." else rel, repo.name,
               ", ".join(sorted(skipped)[:5])),
            hint="`boost update %s` and try again; if it persists, the tap's "
                 "sparse checkout cannot match this path" % repo.name,
            wrap=True)


#: The index mode of a gitlink: a submodule's commit, not a tree or a blob.
GITLINK_MODE = "160000"


def gitlinks(repo: Path, rel_dir: str) -> list[str]:
    """Repo-relative paths under ``rel_dir`` that are git submodules.

    boost never runs ``submodule update`` — a tap is a shallow clone of one
    repo — so a submodule checks out as an empty directory, and a skill whose
    ``scripts/`` is one installed as nothing, reported as a success. Read from
    the index (``ls-files -s``, mode ``160000``), which knows a gitlink
    whether or not the sparse cone holds its path. Empty when ``repo`` is not
    a git checkout git can read: nothing can be said about it, and the
    install that follows reports its own failures.
    """
    rel = rel_dir.strip("/")
    spec = [] if rel in ("", ".") else ["--", rel]
    proc = run([*_RAW_PATHS, "-C", str(repo), "ls-files", "-s", "-z", *spec],
               check=False)
    if proc.returncode != 0:
        return []
    found: list[str] = []
    for rec in (proc.stdout or "").split("\0"):
        meta, _tab, path = rec.partition("\t")
        if path and meta.split(" ", 1)[0] == GITLINK_MODE:
            found.append(path)
    return sorted(found)


def materialize_paths(repo: Path, rels: list[str]) -> None:
    """Widen `repo`'s sparse checkout to each repo-relative path in `rels`.

    For what a skill's symlinks point at elsewhere in the tap
    (``skills/x/helper.py -> ../../shared/helper.py``): :func:`materialize`
    checks out the skill's own dir, and a link out of it would otherwise lead
    to a file the cone never fetched. Each path is added as itself and as a
    directory (``/p`` and ``/p/*``), since a link may name either. One `add`
    for all of them, never `set`, and a no-op on a full clone.

    Each path is then checked as :func:`materialize` checks a skill's dir: a
    pattern git stored but did not match would leave the target
    skip-worktree, and the copy would hold whatever happened to be on disk.
    """
    widen(repo, (), rels)


#: The tree mode of a symlink.
SYMLINK_MODE = "120000"


def linked_parents(repo: Path, rels: Iterable[str]) -> list[str]:
    """The directories above ``rels`` that are not on disk and that HEAD
    holds as symlinks.

    Not just any missing parent: a cone pattern for one that is a real
    directory would check out everything in it. No git call when each path's
    parents are on disk, or the clone is not sparse.
    """
    above = dict.fromkeys(
        form for rel in rels for up in PurePosixPath(rel).parents
        if str(up) != "." and not os.path.lexists(Path(repo, up))
        for form in _spellings(str(up)))
    if not above or not is_sparse(Path(repo)):
        return []
    found: list[str] = []
    for batch in _argv_batches(list(above)):
        proc = run([*_RAW_PATHS, "-C", str(repo), "ls-tree", "-z", "HEAD",
                    "--", *batch], check=False)
        for rec in (proc.stdout or "").split("\0"):
            meta, _tab, path = rec.partition("\t")
            if meta.split(" ", 1)[0] == SYMLINK_MODE:
                found.append(path)
    return found


def files_at_head(repo: Path, rels: Iterable[str]) -> list[str]:
    """The regular files HEAD holds at or under ``rels``, on disk or not.

    Links and submodules are left out: what one leads to is not in the tree.
    Offline: only trees are read, which a blobless clone has, and
    ``GIT_NO_LAZY_FETCH`` keeps a clone without them from asking its remote.
    Empty when git cannot say; no git call for no ``rels``.
    """
    wanted = list(dict.fromkeys(s for rel in rels for s in _spellings(rel)))
    if not wanted:
        return []
    env = git_env() | {"GIT_NO_LAZY_FETCH": "1"}
    found: list[str] = []
    for batch in _argv_batches(wanted):
        try:
            proc = _exec(["git", *_RAW_PATHS, "-C", str(repo), "ls-tree", "-r",
                          "-z", "HEAD", "--", *batch], cwd=None,
                         timeout=ANCESTRY_TIMEOUT, env=env)
        except subprocess.TimeoutExpired:
            return []
        for rec in (proc.stdout or "").split("\0"):
            meta, _tab, path = rec.partition("\t")
            if meta.startswith("100"):
                found.append(path)
    return found


_CORE_IGNORECASE = re.compile(
    r"^\[core\][^\[]*?^\s*ignorecase\s*=\s*(true|yes|on|1)\s*$",
    re.IGNORECASE | re.MULTILINE | re.DOTALL)


def _ignorecase(repo: Path) -> bool:
    """Whether the clone records ``core.ignorecase = true``, read from
    ``.git/config`` as a file: `rebuild_tap` asks once per tap, and a git
    subprocess each time is ~40 ms over hundreds of taps."""
    try:
        text = (repo / ".git" / "config").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return _CORE_IGNORECASE.search(text) is not None


def case_collisions(repo: Path) -> list[list[str]]:
    """Index paths of ``repo`` that its checkout cannot hold apart.

    Each group is two or more paths that differ only by case (or Unicode
    normalization), sorted, e.g. ``["skills/Lint/SKILL.md",
    "skills/lint/SKILL.md"]``. On a case-insensitive filesystem git checks
    out one file for the lot, and every other file of each spelling lands in
    the same directory: `git clone` warns "the following paths have
    collided", which boost captures and never shows. Empty unless the clone
    records ``core.ignorecase`` (git sets it per clone after probing the
    filesystem), because on a case-sensitive one each path is its own file.

    Directories are grouped too, each spelling with a trailing ``/``
    (``["skills/Lint/", "skills/lint/"]``): two dirs that share no file name
    still check out as one, so ``skills/Lint`` holds ``skills/lint``'s
    scripts without any file colliding.
    """
    if not _ignorecase(Path(repo)):
        return []
    proc = run([*_RAW_PATHS, "-C", str(repo), "ls-files", "-z"], check=False)
    groups: dict[str, set[str]] = {}
    for path in (proc.stdout or "").split("\0"):
        if not path:
            continue
        groups.setdefault(_fold(path), set()).add(path)
        parts = path.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            spelled = "/".join(parts[:i]) + "/"
            groups.setdefault(_fold(spelled), set()).add(spelled)
    return sorted(sorted(g) for g in groups.values() if len(g) > 1)


#: Words in a git failure that mean the promisor fetch could not reach the
#: remote — the one case where "this needs network" is the true cause.
_TRANSPORT_ERRORS = ("unable to access", "could not resolve", "could not read "
                     "from remote", "failed to connect", "connection",
                     "timed out", "network")
NETWORK_HINT = "this needs network — the tap stores only Markdown locally"
#: Longer than :func:`run`'s own five minutes: a waiter must outlast the
#: slowest fetch another install can be making under the same lock.
SPARSE_LOCK_TIMEOUT = 330.0


#: git's wording for every lock it cannot take — ``index.lock``,
#: ``shallow.lock``, ``HEAD.lock``, a ref's ``.lock``, the sparse cone's. A
#: killed git leaves any of them behind, and each fails every later command in
#: that clone the same way.
_GIT_LOCK = re.compile(r"Unable to create '([^'\n]+?\.lock)': File exists")


def git_lock_path(text: str) -> str | None:
    """The lock file a git failure names, or None when it names none."""
    m = _GIT_LOCK.search(text)
    return m.group(1) if m else None


#: What :func:`lock_hint` calls a tap's clone, for callers that know it is one.
TAP_CLONE = "this tap's clone"


def lock_hint(lock: str | Path, where: str = "this repository") -> str:
    """The remedy for a git lock: the repo is healthy, the lock is not.

    `where` names the repo. The default is neutral because :func:`run` serves
    every repo boost touches — ``boost onboard --pr`` in the user's own
    project told them a "tap's clone" was busy. Callers that know they are in
    a tap pass :data:`TAP_CLONE`.
    """
    return ("another git process is working in %s; if none is, remove %s"
            % (where, lock))


def stale_locks(repo: Path) -> list[Path]:
    """git ``*.lock`` files sitting in ``repo``'s ``.git``.

    Where a killed git leaves them: the top of ``.git`` (``index.lock``,
    ``HEAD.lock``, ``shallow.lock``, ``config.lock``), ``info/`` (the sparse
    cone's) and ``refs/``. ``objects/`` is not walked — git takes no lock there
    and a full clone holds thousands of files. Boost's own ``boost-*.lock``
    sidecars are OS locks that persist by design (:func:`util.file_lock`), so
    they are never reported.
    """
    git_dir = Path(repo) / ".git"
    if not git_dir.is_dir():
        return []
    found: list[Path] = []
    root = str(git_dir)
    _scan_locks(root, False, found)
    _scan_locks(os.path.join(root, "info"), False, found)
    _scan_locks(os.path.join(root, "refs"), True, found)
    return sorted(found)


#: Whether ``*.lock`` matches ``X.LOCK``, as :meth:`Path.glob` answered it
#: before :func:`stale_locks` walked with ``os.scandir``: case-insensitively on
#: Windows, case-sensitively on every POSIX system, macOS included.
_GLOB_FOLDS_CASE = sys.platform == "win32"


def _scan_locks(where: str, deep: bool, found: list[Path]) -> None:
    """Append ``where``'s ``*.lock`` files to ``found``, and its
    subdirectories' when ``deep``.

    The three ``Path.glob`` calls this replaced cost a fifth of `boost doctor`
    over 471 clones (``refs/**`` lists each directory twice), and every answer
    they gave is kept: a directory that cannot be listed is skipped, a
    symlinked subdirectory is not descended (``where`` itself is followed),
    and a ``*.lock`` counts when what it reaches is a regular file. That last
    test is ``os.path.isfile``, which answers False on any stat error, as
    ``Path.is_file`` does on 3.15 (3.12 and 3.13 raised EACCES from a dir
    that can be listed but not searched). ``DirEntry.is_file`` raises ELOOP
    on a symlink loop, and one self-looping ``refs/heads/x.lock`` ended
    doctor with exit 70.
    """
    try:
        it = os.scandir(where)
    except OSError:
        return
    with it:
        for entry in it:
            if deep and _walkable(entry):
                _scan_locks(entry.path, True, found)
            name = entry.name
            if ((name.lower() if _GLOB_FOLDS_CASE else name).endswith(".lock")
                    and not name.startswith("boost-")
                    and os.path.isfile(entry.path)):
                found.append(Path(entry.path))


def _walkable(entry: os.DirEntry) -> bool:
    """Whether ``entry`` is a real directory to descend, never a symlink to
    one. A filesystem with no ``d_type`` answers with an ``lstat`` that can
    fail, and the glob's walk read that as not a directory."""
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        return False


def _git_lock_busy(err: BoostError) -> bool:
    """True for git's "Unable to create '...sparse-checkout.lock': File exists".

    Only the sparse cone's lock: it is the one :func:`_sparse_add` may remove
    when it finds it, under boost's lock on the same cone. Any other lock it
    finds belongs to whichever git command took it, and is the user's to
    remove; ``index.lock`` is removed only when :func:`_sparse_add`'s own
    git was killed holding it.
    """
    lock = git_lock_path(str(err))
    return lock is not None and lock.endswith("sparse-checkout.lock")


def _sparse_hint(err: BoostError) -> str | None:
    lock = git_lock_path(str(err))
    if lock:
        return lock_hint(lock, TAP_CLONE)
    low = str(err).lower()
    if any(w in low for w in _TRANSPORT_ERRORS):
        return NETWORK_HINT
    return None


def _unfetched(repo: Path, rels: list[str], err: BoostError) -> BoostError:
    """The error for files under ``rels`` that git could not check out."""
    return BoostError("could not fetch %s from the %s tap: %s"
                      % (_name_some(rels), repo.name, err),
                      hint=_sparse_hint(err))


def _sparse_guard(repo: Path):
    """Boost's own lock on ``repo``'s sparse cone (see :func:`_sparse_add`).

    Not strict: where the sidecar cannot be made — ``.git`` is a gitfile, or
    read-only — git's own error about that clone is the one worth reading,
    not a FileExistsError from boost's lock.
    """
    return util.file_lock(repo / ".git" / "boost-sparse.lock",
                          SPARSE_LOCK_TIMEOUT,
                          what="the %s tap's checkout" % repo.name,
                          strict=False)


def _sparse_add(repo: Path, patterns: list[str], what: str) -> None:
    """`git sparse-checkout add` ``patterns``, one boost process at a time.

    git takes ``.git/info/sparse-checkout.lock`` for the duration and fails
    outright — no wait, no retry — when it is already there, so 40 parallel
    `boost install`s from one tap lost one to "File exists". And a git that
    is killed (Ctrl-C, or :func:`run`'s timeout) cannot remove it, which used
    to fail every later install from that tap for good. So boost serialises on
    its own OS lock (``.git/boost-sparse.lock``, released when its holder
    dies), and while holding it treats a leftover git lock as a dead git's:
    no other boost can be in a sparse checkout of this clone just then. It
    is removed once and the add retried, the way :func:`unshallow` handles
    ``shallow.lock``.

    The cone is re-read inside the lock: the install that held it may have
    just added the very pattern this one is waiting to add.

    The add also takes ``.git/index.lock``, and a git killed on :func:`run`'s
    timeout — a stalled remote, while it fetches blobs — left it there: every
    later install from that tap failed on "File exists" until the user
    removed it. So an ``index.lock`` that was absent before the add is
    removed when the add times out; one that was there before is another git
    process's and is left alone, as :func:`unshallow` does with
    ``shallow.lock``.
    """
    git_lock = repo / ".git" / "info" / "sparse-checkout.lock"
    with _sparse_guard(repo):
        have = _sparse_list(repo) or set()
        todo = [p for p in patterns if p not in have]
        if not todo:
            return
        try:
            with _own_index_lock(repo):
                for batch in _argv_batches(todo):
                    argv = [*_RAW_PATHS, "-C", str(repo), "sparse-checkout",
                            "add", *batch]
                    try:
                        run(argv)
                    except BoostError as e:
                        if not _git_lock_busy(e):
                            raise
                        # Suppressed: on Windows a live git holding it open
                        # makes unlink raise, and the retry's own error then
                        # says so.
                        with contextlib.suppress(OSError):
                            git_lock.unlink(missing_ok=True)
                        run(argv)
        except BoostError as e:
            # The blobs live in the promisor remote, so this is the one step in
            # an install that can need the network — but say so only when the
            # error is a transport one: a local tap needs none, and blaming
            # the network for a lock file sent the user nowhere.
            raise _unfetched(repo, [what], e) from None


def _depth(repo: Path) -> list[str]:
    """``--depth 1`` for a shallow clone, nothing for a complete one.

    A clone :func:`unshallow` deepened so its skills' dates can be read must
    stay deep: a ``fetch --depth 1`` puts ``.git/shallow`` back and cuts the
    history to one commit again, and every date read after it is the HEAD's.
    """
    return ["--depth", "1"] if is_shallow(repo) else []


_HEADS = "refs/heads/"
_WILDCARD_REFSPEC = "+refs/heads/*:refs/remotes/origin/*"

#: Seconds a probe (:func:`remote_default_branch`, :func:`probe_clone`)
#: waits for the remote to answer.
#: The probe is one small round trip: across 185 real taps on github.com it
#: took 0.42 s on average with eight running at once, and 0.03 s against a
#: local clone (n=30, max 0.034 s). It used to inherit :func:`run`'s 300 s,
#: so a stalled proxy or half-dead VPN held each tap five minutes (one tap
#: measured 300.2 s) and `boost update` over 185 taps about two hours. Twenty
#: seconds is ~50x the healthy mean: a slow remote still answers, a dead one
#: costs a wave of taps 20 s, not 300.
PROBE_TIMEOUT = 20


def _probe(args: list[str], doing: str) -> subprocess.CompletedProcess:
    """``git <args>``, an ``ls-remote``, within :data:`PROBE_TIMEOUT` and
    unchecked.

    Raises :class:`Unreachable` when git never reached the remote, worded as
    the ``doing`` it goes before ("git fetch", "git clone") would have
    failed: git prints the same line for a refused connection or a failed
    lookup from ls-remote as from fetch and clone, so the tap reads exactly
    as it did before there was a probe. Any other failure is returned.
    """
    proc = run(args, check=False, timeout=PROBE_TIMEOUT)
    if proc.returncode != 0:
        stderr = (proc.stderr or "") + (proc.stdout or "")
        cause = unreachable_cause(stderr)
        if cause:
            raise Unreachable("%s failed: %s" % (doing, _git_error(stderr)),
                              cause=cause)
    return proc


def probe_clone(url: str) -> None:
    """Ask ``url`` for its HEAD before cloning it, as :func:`pull` asks a
    clone's remote before fetching.

    A clone has no probe of its own: its remote can send every ref and then
    be slow with the pack, and nothing says it answered until the clone
    exits 0. This ``ls-remote`` exiting 0 does, at once, under a
    :class:`KillSwitch` that listens (`boost update`). A stalled remote
    costs :data:`PROBE_TIMEOUT` (:class:`GitTimeout`) where the clone would
    wait 600 s; one never reached raises :class:`Unreachable`, worded as
    the clone's failure (:func:`_probe`). Any other answer -- a 404, a
    refused key -- is left for the clone to report in its own words.

    An unsafe transport is not run: :func:`clone_shallow` refuses it.
    """
    if url.lstrip().lower().startswith(_UNSAFE_TRANSPORTS):
        return
    _probe(["ls-remote", "--", url, "HEAD"], "git clone")


def remote_default_branch(repo: Path) -> tuple[str, str]:
    """The branch the remote's HEAD points at *now*, and the commit it names.

    Asks the remote (``ls-remote --symref origin HEAD``) rather than reading
    ``origin/HEAD``, which git sets once at clone time and never refreshes. An
    old server, a dumb transport or a detached remote HEAD prints no symref
    line, so the branch is ""; a failure is ``("", "")`` — the caller keeps
    today's behaviour. The commit comes from the same output, so knowing it
    costs no second round trip.

    Except a failure to reach the remote at all, which raises
    :class:`Unreachable`: the fetch that would follow could only wait on the
    same dead network again, and a network that drops connections after 10 s
    cost each tap both waits. It says "git fetch failed", the line that
    fetch printed when it did run. A probe that runs out of
    :data:`PROBE_TIMEOUT` raises :class:`GitTimeout`, as it always did.
    """
    proc = _probe(["-C", str(repo), "ls-remote", "--symref", "origin",
                   "HEAD"], "git fetch")
    if proc.returncode != 0:
        return "", ""
    branch = sha = ""
    for line in (proc.stdout or "").splitlines():
        ref, _, name = line.partition("\t")
        if name.strip() != "HEAD":
            continue
        if ref.startswith("ref: " + _HEADS):
            branch = ref[len("ref: " + _HEADS):].strip()
        elif not ref.startswith("ref: "):
            sha = ref.strip()
    return branch, sha


def follow_default_branch(repo: Path) -> tuple[str, str, bool]:
    """Point `repo`'s fetch refspec at the remote's current default branch.

    A tap is cloned ``--depth 1``, which implies ``--single-branch``: the
    refspec names the branch that was default *at clone time*. When upstream
    renames ``master`` to ``main`` or switches HEAD to a new branch, a plain
    ``fetch origin`` keeps fetching the old one — so `boost update` reported a
    stale clone "already up to date", and once the old branch was deleted it
    failed on every run with "couldn't find remote ref" until the tap was
    re-cloned. Returns ``(branch, sha, tracked)``: the branch followed, or ""
    when the remote would not name one (the refspec is then left alone); the
    commit the remote's HEAD names, or ""; and whether the refspec already
    covered the branch before this call. A wildcard refspec already covers
    every branch and is kept.
    """
    branch, sha = remote_default_branch(repo)
    if not branch:
        return "", sha, False
    spec = "+%s%s:refs/remotes/origin/%s" % (_HEADS, branch, branch)
    have = run(["-C", str(repo), "config", "--get-all", "remote.origin.fetch"],
               check=False).stdout.split()
    tracked = spec in have or _WILDCARD_REFSPEC in have
    if not tracked:
        run(["-C", str(repo), "config", "--replace-all",
             "remote.origin.fetch", spec])
    return branch, sha, tracked


def read_blob(repo: Path, rev: str, path: str,
              timeout: float = 300) -> bytes | None:
    """The exact bytes of ``path`` at commit ``rev``, or ``None`` if absent.

    Read from the object store, not the working tree, so a fetched commit can
    be inspected before the clone moves onto it. Bytes, not text: a signature
    covers the manifest's bytes, and text mode would translate its newlines.
    A blobless clone fetches the blob on demand; a blob it cannot fetch reads
    as absent, which a signature check treats as unsigned — failing closed.
    So does one not fetched within ``timeout`` seconds. git's stderr, which
    names the remote, is never read.
    """
    require_git()
    try:
        proc = _exec(["git", "-C", str(repo), "cat-file", "blob",
                      "%s:%s" % (rev, path)], cwd=None, timeout=timeout,
                     env=git_env(), text=False)
    except subprocess.TimeoutExpired:
        return None
    return proc.stdout if proc.returncode == 0 else None


def _rev(repo: Path, ref: str) -> str:
    """``ref`` resolved to a commit hash in ``repo``, or "" if it does not."""
    proc = run(["-C", str(repo), "rev-parse", "--verify", "--quiet",
                ref + "^{commit}"], check=False)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _at_remote_head(repo: Path, before: str, branch: str, remote: str) -> bool:
    """True when a fetch of ``branch`` would change nothing in ``repo``.

    HEAD and the branch's tracking ref must both already sit on ``remote``,
    the commit the remote's HEAD names. Two empty strings are not a match:
    an empty clone facing a remote that named no commit still fetches.
    """
    return (bool(remote)
            and remote == before == _rev(repo, "refs/remotes/origin/" + branch))


def _fetched_target(repo: Path, before: str) -> str:
    """The commit a fetch just brought: ``origin/HEAD``, else FETCH_HEAD."""
    # origin/HEAD may be unset on old git; fall back to the fetched head
    target = _rev(repo, "origin/HEAD")
    if not target or target == before:
        fetched = _rev(repo, "FETCH_HEAD")
        if not fetched and not before:
            # An upstream with no commits fetches nothing, and resetting to the
            # FETCH_HEAD it never wrote surfaced as git's "ambiguous argument
            # 'FETCH_HEAD'" — true, and no help to anyone holding a tap.
            raise BoostError(
                "%s has no commits" % (remote_url(repo) or repo),
                hint="commit to it first — a tap indexes committed content only")
        target = fetched or target
    return target


def _fetch(repo: Path, args: list[str]) -> subprocess.CompletedProcess:
    """``git -C repo <args>`` (a fetch), unchecked, removing the
    ``shallow.lock`` it took if it is killed.

    A fetch that runs out of time, or that a thrown :class:`KillSwitch`
    stops (Ctrl-C during `boost update`), cannot remove its own lock, and
    every later fetch of the tap would fail on "Unable to create ...
    shallow.lock: File exists" (as in :func:`unshallow`). A lock that was
    there before is another git's and is left. A fetch that fails by itself
    has already removed its own.
    """
    lock = Path(repo) / ".git" / "shallow.lock"
    held = lock.exists()
    try:
        return run(["-C", str(repo), *args], check=False)
    except (GitTimeout, Cancelled):
        if not held:
            lock.unlink(missing_ok=True)
        raise


def pull(repo: Path, verify: Callable[[str], None] | None = None) -> str:
    """Update a clone to the remote's current default branch, keeping it as
    shallow as it is. Returns a one-line summary.

    ``verify`` is called with the fetched commit **before** the clone moves
    onto it; raising from it leaves the working tree and HEAD exactly where
    they were. It is how a tap's provenance is checked on update: resetting
    first and checking after would put an unverified tree on disk, scannable
    and installable, for as long as the check took — or for good, if it
    crashed.

    A clone already at the remote's commit is not fetched: the ls-remote that
    names the default branch names that commit too, and the fetch after it
    was a second round trip per tap that brought nothing — half of a no-op
    `boost update`. It is still reset and cleaned below.
    """
    before = head_commit(repo)
    branch, remote, tracked = follow_default_branch(repo)
    current = tracked and _at_remote_head(repo, before, branch, remote)
    if not current:
        proc = _fetch(repo, ["fetch", *_depth(repo), "--quiet", "origin"])
        if proc.returncode != 0:
            stderr = (proc.stderr or "") + (proc.stdout or "")
            _raise_git_error("git fetch failed", remote_url(repo) or str(repo),
                             stderr)
    if branch:
        # `origin/HEAD` is a clone-time symref; move it with the branch so the
        # reset below lands on what was just fetched, not on the old branch.
        run(["-C", str(repo), "symbolic-ref", "refs/remotes/origin/HEAD",
             "refs/remotes/origin/" + branch], check=False)
    # Never FETCH_HEAD without a fetch: it is whatever the last one wrote —
    # a pin `checkout_commit` fetched, say — and resetting to it would move
    # a current clone backwards.
    target = before if current else _fetched_target(repo, before)
    if target:
        if verify is not None and target != before:
            verify(target)
        # Reset even when nothing moved: it is also what puts a hand-edited
        # clone back to the commit it claims to be at.
        run(["-C", str(repo), "reset", "--hard", "--quiet", target])
        _clean(repo)
    after = head_commit(repo)
    return "already up to date" if before == after else "%s → %s" % (
        before[:7] or "(no commits)", after[:7])


def head_commit(repo: Path) -> str:
    """Return the full HEAD commit hash of `repo`, or "" if unresolvable.

    "" with no git on PATH as well: this is a probe, and `run` would raise the
    "git is required" error from inside it — which ended `boost doctor` (and
    its `--json`) at the first cached tap, before its verdict, on the one
    machine where doctor's own "git not found" row was the useful line.

    Read from ``.git`` itself where :func:`_head_from_files` can, and asked of
    `git rev-parse HEAD` everywhere else. Called once per tap by doctor,
    health, fingerprint and every name lookup that misses, it forked git 755
    times for one `boost doctor` over 471 taps. Never cached: `pull` reads it
    on both sides of a fetch, and `boost mcp` is one process for a session.
    """
    if not has_git():
        return ""
    head = _head_from_files(repo)
    if head:
        return head
    proc = run(["-C", str(repo), "rev-parse", "HEAD"], check=False)
    return proc.stdout.strip() if proc.returncode == 0 else ""


#: A SHA-1 object id as git writes one. A SHA-256 repository's 64 characters
#: do not match, so :func:`_head_from_files` leaves those to git.
_SHA1 = re.compile(r"[0-9a-f]{40}")


def _head_from_files(repo: Path) -> str:
    """HEAD's commit read from ``repo/.git``, or "" to leave it to git.

    Answers the layouts a tap clone has: ``.git/HEAD`` holding a hash (a
    pinned tap, detached), or ``ref: refs/…`` naming a loose ref file or a
    ``packed-refs`` line. Over 471 real clones it agreed with `rev-parse`
    on every one. "" for anything else, so git answers exactly as before: a
    ``.git`` *file* (a worktree or submodule, whose refs live elsewhere), a
    reftable store, a SHA-256 id, an unborn branch, a ref that is itself a
    symref, a ref name git would refuse, an unreadable file, no ``.git`` at
    all (the builtin tap, where rev-parse walks up into parent dirs).
    """
    git_dir = Path(repo) / ".git"
    if not git_dir.is_dir() or (git_dir / "reftable").exists():
        return ""
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
        if _SHA1.fullmatch(head):
            return head
        if not head.startswith("ref: refs/"):
            return ""
        ref = head.removeprefix("ref: ")
        # `..` would leave .git; reftable's HEAD names `refs/heads/.invalid`.
        if any(not part or part.startswith(".") for part in ref.split("/")):
            return ""
        try:
            sha = (git_dir / ref).read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            # Only an absent loose ref defers to packed-refs: a present one
            # shadows it, so a loose value git might read differently is
            # git's to read, not a reason to take the packed line.
            sha = _packed_ref(git_dir / "packed-refs", ref)
    except (OSError, ValueError):     # UnicodeDecodeError is a ValueError
        return ""
    return sha if _SHA1.fullmatch(sha) else ""


def _packed_ref(packed: Path, ref: str) -> str:
    """The hash ``packed`` records for ``ref``, or "". Raises OSError when
    there is no ``packed-refs`` file."""
    for line in packed.read_text(encoding="utf-8").splitlines():
        if line.startswith(("#", "^")):
            continue     # the header, and the commit a tag above peels to
        sha, _, name = line.partition(" ")
        if name == ref:
            return sha
    return ""


#: git's words, lowercased, for a fetch by SHA of a commit the remote does not
#: serve: `upload-pack` over file/ssh ("not our ref"), the smart-HTTP protocol
#: ("unadvertised object") and a protocol-v2 server ("couldn't find remote
#: ref"). After a force-push and gc upstream, a pinned commit is simply gone.
_MISSING_COMMIT = ("not our ref", "unadvertised object",
                   "couldn't find remote ref")


class CommitNotUpstream(BoostError):
    """A commit asked for by SHA is not on the remote any more (or never was).

    Its own type so a caller that knows *why* it wanted the commit -- a tap's
    pin -- can say so and name the remedy that works, rather than relaying
    git's "fatal: git upload-pack: not our ref <sha>".
    """

    def __init__(self, sha: str, url: str):
        self.sha, self.url = sha, url
        super().__init__(
            "commit %s is not on %s (history rewritten upstream?)"
            % (sha[:7], url),
            hint="pin a commit that exists there, or tap without `--at` to "
                 "follow its default branch", wrap=True)


def checkout_commit(repo: Path, sha: str,
                    verify: Callable[[str], None] | None = None) -> None:
    """Detach `repo` at `sha`, fetching that commit first if it is absent.

    A tap is cloned `--depth 1`, so the commit a published shard was built from
    is usually *not* in the clone: the fetch is the normal path, not the
    fallback. GitHub serves a fetch by full SHA for a reachable commit, which
    is what makes pinning possible without un-shallowing a repo that exists to
    stay small.

    The fetch keeps `--depth 1` and the blobless filter for the same reason the
    clone does — pinning a tap must not cost the history and blobs the sparse
    clone was built to avoid (458 taps held 12 GB before that work). A clone
    that is already complete stays so (:func:`_depth`).
    """
    if not _is_sha(sha):
        raise BoostError("%r is not a full commit SHA" % sha,
                         hint="pin with the 40-character hash a manifest names")
    have = run(["-C", str(repo), "cat-file", "-e", sha + "^{commit}"],
               check=False)
    if have.returncode != 0:
        fetched = _fetch(repo, ["fetch", "--quiet", *_depth(repo),
                                "--filter=blob:none", "origin", sha])
        if fetched.returncode != 0:
            text = fetched.stderr or fetched.stdout or ""
            if any(m in text.lower() for m in _MISSING_COMMIT):
                raise CommitNotUpstream(sha, remote_url(repo) or "its remote")
            raise BoostError("git fetch failed: %s" % _git_error(text))
    if verify is not None:
        # As in `pull`: the commit is checked while the tree is still on the
        # old one, so a refusal moves nothing.
        verify(sha)
    run(["-C", str(repo), "checkout", "--quiet", "--detach", sha])
    _clean(repo)
    # A detached checkout leaves the sparse cone as it was, but re-applying is
    # cheap and keeps a pinned clone byte-identical to a freshly cloned one.
    run(["-C", str(repo), "sparse-checkout", "reapply"], check=False)


def _is_sha(value: str) -> bool:
    """True for a full 40-character hex commit hash.

    Deliberately strict. An abbreviated hash is ambiguous across a fetch, and a
    branch or tag name is not a pin at all — both would silently give a
    different tree than the shard was built against, which `import_shard` would
    then refuse with a confusing commit mismatch.
    """
    return len(value) == 40 and all(c in "0123456789abcdef" for c in value.lower())


#: Seconds :func:`is_ancestor` waits. It walks the local commit graph only,
#: so this bounds a wedged git rather than a slow answer.
ANCESTRY_TIMEOUT = 60

#: A full object id: SHA-1's 40 hex digits or SHA-256's 64.
_OBJECT_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def is_ancestor(repo: Path, commit: str, rev: str = "HEAD") -> bool:
    """Whether ``repo`` shows ``commit`` in the history of ``rev`` (or as it).

    False whenever it cannot show it: a commit the clone does not hold, a
    shallow clone whose depth-1 history stops above it, anything but a full
    object id (a ref name resolves to *something*, and a leading ``-`` is
    git's), no git, a timeout. So False means "not shown", never "shown not
    to be".

    ``GIT_NO_LAZY_FETCH``: a blobless clone asks its promisor remote for an
    object it lacks, so an unknown commit cost a network round trip (git
    answered "upload-pack: not our ref") from a check that must stay local.
    """
    if not (has_git() and _OBJECT_ID.fullmatch(commit)):
        return False
    env = git_env()
    env["GIT_NO_LAZY_FETCH"] = "1"
    try:
        proc = _exec(["git", "-C", str(repo), "merge-base", "--is-ancestor",
                      commit, rev], cwd=None, timeout=ANCESTRY_TIMEOUT,
                     env=env)
    except subprocess.TimeoutExpired:
        return False
    return proc.returncode == 0


def tracks(repo: Path, rel: str) -> bool:
    """Whether git at ``repo`` tracks ``rel``, so `git checkout -- rel` restores it.

    False without git or outside a work tree, never raising: it decides which
    remedy a message offers, and a checkout git cannot do is no remedy.
    """
    if not has_git():
        return False
    proc = run(["-C", str(repo), "ls-files", "--error-unmatch", "--", rel],
               check=False)
    return proc.returncode == 0


def ignored(repo: Path, rels: list[str]) -> list[str]:
    """The paths among ``rels`` that ``git add`` would refuse as ignored.

    A tracked file is never one, whatever the rules say: ``git add`` takes it.
    A git that cannot answer names nothing, and the ``add`` that follows
    reports its own failure.
    """
    if not rels:
        return []
    proc = run(["-C", str(repo), "check-ignore", "--", *rels], check=False)
    return proc.stdout.splitlines() if proc.returncode == 0 else []


def remote_url(repo: Path) -> str:
    """Return the URL of `repo`'s `origin` remote, or "" if it has none."""
    proc = run(["-C", str(repo), "remote", "get-url", "origin"], check=False)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def push_remote(repo: Path, branch: str) -> tuple[str, list[str]]:
    """The remote to push ``branch`` to, "" when unclear, and every remote.

    Read as `git push` reads it: ``pushRemote`` of the branch, then
    ``remote.pushDefault``, then the branch's own remote. ``branch`` may not
    exist yet, so the branch it would be cut from answers after it at each
    step. With nothing configured, the only remote. Never ``origin`` by name:
    beside a fork that is a guess, and a push cannot be taken back. A
    configured name that is no remote here is returned as it is, so a caller
    checks the name is in the list before it pushes.
    """
    names = run(["-C", str(repo), "remote"], check=False).stdout.split()
    branches = [b for b in (branch, branch_state(repo).branch) if b]
    keys = ["branch.%s.pushRemote" % b for b in branches]
    keys.append("remote.pushDefault")
    keys += ["branch.%s.remote" % b for b in branches]
    for key in keys:
        name = run(["-C", str(repo), "config", "--get", key],
                   check=False).stdout.strip()
        if name and name != ".":    # "." tracks a local branch
            return name, names
    return (names[0] if len(names) == 1 else ""), names


def unpushed(repo: Path, rev: str = "HEAD") -> list[str]:
    """The commits of ``rev`` that no remote is known to hold, newest first,
    each as ``<short hash> <subject>``.

    Known from the last fetch or push; nothing is contacted. Any remote
    counts, not only the one about to be pushed to: a commit fetched from
    `upstream` is not the user's private work because a fork lacks it. A
    repository with no commit yet has none. Raises ``BoostError`` when git
    cannot list them, since an empty answer would read as "nothing private".
    """
    if run(["-C", str(repo), "rev-parse", "--verify", "--quiet", rev],
           check=False).returncode != 0:
        return []
    return run(["-C", str(repo), "log", "--no-show-signature", "--no-color",
                "--format=%h %s", rev, "--not",
                "--remotes"]).stdout.splitlines()


def own_commits(repo: Path, branch: str, subject: str,
                paths: Iterable[str]) -> list[str]:
    """Full ids, newest first, of the commits a tool itself made on ``branch``.

    One has exactly ``subject`` and touches nothing outside ``paths``, so a
    commit someone amended other work into is not one. A commit that a remote
    holds under any other branch name has landed and is left out; a remote's
    own copy of ``branch`` does not count, since pushed is not landed.
    """
    text = run(["-C", str(repo), "log", "--no-show-signature", "--no-color",
                "--topo-order", "--no-merges", "--name-only", "--no-renames",
                "--no-relative", "--ignore-submodules=none",
                "--fixed-strings", "--grep=" + subject, "--format=%x00%H %s",
                _HEADS + branch, "--not", "--exclude=*/" + branch,
                "--remotes"]).stdout
    allowed, own = set(paths), []
    for entry in text.split("\0")[1:]:
        head, *names = entry.splitlines()
        commit, _, title = head.partition(" ")
        touched = {n for n in names if n}
        if title == subject and touched and touched <= allowed:
            own.append(commit)
    return own


def checked_out_at(repo: Path, branch: str) -> str:
    """The work tree of ``repo`` that has ``branch`` checked out, or "".

    Git refuses to check one branch out twice. "" also from a git too old to
    say (before 2.23), whose own refusal then answers.
    """
    return run(["-C", str(repo), "for-each-ref", "--format=%(worktreepath)",
                _HEADS + branch], check=False).stdout.strip()


def push_branch(repo: Path, remote: str, branch: str) -> None:
    """Push ``branch`` to the same name on ``remote`` and track it there.

    That one branch and no more, never forced: a full refspec, because a bare
    name goes through ``remote.<name>.push``, whose ``+`` forces; and the
    user's ``push.followTags`` and ``push.recurseSubmodules`` are off for it.
    """
    ref = _HEADS + branch
    run(["-C", str(repo), "push", "--no-follow-tags",
         "--recurse-submodules=no", "-u", remote, "%s:%s" % (ref, ref)])


def is_shallow(repo: Path) -> bool:
    """True when ``repo`` is a shallow clone, i.e. its history is cut short.

    ``.git/shallow`` lists the graft points and exists only in a shallow
    clone: git itself checks this file. A short log is not the same thing.
    A tap cloned from a local path is complete, because git ignores
    ``--depth`` there, and a path with one commit has a one-line history in
    any clone. Using the log's length made ``boost changelog`` recommend
    ``fetch --unshallow``, which fails on a complete repository.
    """
    return (Path(repo) / ".git" / "shallow").is_file()


#: Seconds :func:`unshallow` waits for history before giving the date up.
UNSHALLOW_TIMEOUT = 60

#: Clones whose :func:`unshallow` fetch timed out in this invocation.
_stalled: set[Path] = set()


def forget_stalled() -> None:
    """Start a new invocation for :func:`unshallow`: try every clone again.

    Called once per CLI command (``cli._dispatch``) and once per MCP tool
    call (``mcp.Registry.call``), as :func:`lockfile.begin_invocation` is.
    The MCP server is one long process, and without this one timeout would
    stop that tap being deepened until it restarted, network or no.
    """
    _stalled.clear()


def unshallow(repo: Path) -> bool:
    """Fetch the rest of a shallow clone's history, still without blobs.

    What makes a skill's date readable (:func:`path_updated_at`). Measured on
    real taps: 0.5 s and 156 KB for ``anthropics/skills`` (60 commits), 3 s
    and 11.5 MB for one with 3,220; a second run costs nothing. Commits and
    trees only — a blobless fetch brings no file outside the sparse cone.
    True when the clone is complete afterwards; a failure (offline, a remote
    that is gone) is False and raises nothing, since a date is never worth
    failing the install or update that asked for it. The fetch gets
    :data:`UNSHALLOW_TIMEOUT` rather than :func:`run`'s five minutes, so a
    huge or stalled remote costs an install a minute and an undated skill,
    not five.

    A timeout kills git, which then cannot remove the ``.git/shallow.lock``
    it took, and every later fetch of that tap (``boost update``) fails on
    "Unable to create ... shallow.lock: File exists". So a lock this fetch
    created is removed when it dies; one that was there before is another
    git process's and is left alone.

    Each skill installed asks again, so three skills from one stalled tap
    waited the timeout three times. A clone whose fetch timed out is False
    at once for the rest of the invocation (:func:`forget_stalled`); one
    whose fetch failed fast is tried again, since that costs little.
    """
    if not is_shallow(repo):
        return True
    if Path(repo) in _stalled:
        return False
    lock = Path(repo) / ".git" / "shallow.lock"
    held = lock.exists()
    try:
        proc = run(["-C", str(repo), "fetch", "--quiet", "--unshallow",
                    "--filter=blob:none", "origin"], check=False,
                   timeout=UNSHALLOW_TIMEOUT)
    except BoostError:
        if not held:
            lock.unlink(missing_ok=True)
        _stalled.add(Path(repo))
        return False
    return proc.returncode == 0 and not is_shallow(repo)


def _graft_points(repo: Path) -> set[str]:
    """The commits a shallow repo's history is cut at; empty for a complete one.

    Located with ``rev-parse --git-path``, so a worktree or submodule whose
    ``.git`` is a file finds its repository's list too.
    """
    proc = run(["-C", str(repo), "rev-parse", "--git-path", "shallow"], check=False)
    rel = proc.stdout.strip()
    if proc.returncode != 0 or not rel:
        return set()
    try:
        text = (Path(repo) / rel).read_text(encoding="utf-8")
    except OSError:
        return set()
    return {ln.strip() for ln in text.splitlines() if ln.strip()}


def path_updated_at(repo: Path, rel_dir: str = ".", rev: str = "HEAD") -> int | None:
    """When ``rel_dir`` last changed at ``rev``: a Unix time, or None.

    The committer time of the newest commit touching any file under the dir,
    so a change to a script or an asset counts as much as one to ``SKILL.md``.
    None when no commit touched it, git fails, or the commit found is one the
    history is cut at (:func:`_graft_points`). That last is not caution: git
    reads a graft point as a root commit that added every file, so in a
    ``--depth 1`` clone every dir "changed" in the HEAD commit, and the date
    is the HEAD's for all of them. Only the trees are read, which a blobless
    clone holds.
    """
    proc = run(["-C", str(repo), "log", "-1", "--format=%H" + _LOG_SEP + "%ct",
                rev or "HEAD", "--", rel_dir or "."], check=False)
    sha, _sep, when = proc.stdout.strip().partition(_LOG_SEP)
    if proc.returncode != 0 or not when.isdigit():
        return None
    return None if sha in _graft_points(repo) else int(when)


def head_time(repo: Path) -> int | None:
    """The HEAD commit's committer time, or None. No earlier than any date
    :func:`path_updated_at` can find at HEAD, shallow clone or not."""
    proc = run(["-C", str(repo), "log", "-1", "--format=%ct", "HEAD"], check=False)
    when = proc.stdout.strip()
    return int(when) if proc.returncode == 0 and when.isdigit() else None


#: Field separator for the machine-readable log format. ASCII US (unit
#: separator) rather than a printable delimiter: git will not insert it, and a
#: commit subject may legitimately contain a pipe, a tab, or the two-space run
#: `log_for_path`'s display format uses between its columns.
_LOG_SEP = "\x1f"


def _path_log(repo: Path, rel_path: str, n: int, pretty: str) -> list[str]:
    """Up to ``n`` ``git log`` lines in format ``pretty`` for ``rel_path``,
    newest first, without the commits the history is cut at.

    A graft point is dropped for the reason :func:`path_updated_at` drops it:
    git reads it as a root that added every file, so in a ``--depth 1`` clone
    every path's log was that one commit. Each line is asked for with its
    full ``%H`` in front, since the list holds full hashes. git is asked for
    ``n`` more rows than there are graft points: one can sort between real
    commits when a merge's side is cut, and ``n`` real rows still come back.

    A line with no separator is skipped before ``n`` is applied, as a blank
    one is: under ``log.showSignature=true`` git prints its gpg lines to
    stdout ahead of each signed commit, and ``-n`` counts commits only.
    """
    grafts = _graft_points(repo)
    proc = run(["-C", str(repo), "log", "--date=short",
                "-n", str(n + len(grafts)),
                "--pretty=format:%H" + _LOG_SEP + pretty, "--", rel_path],
               check=False)
    rows = []
    for line in proc.stdout.splitlines():
        sha, sep, rest = line.partition(_LOG_SEP)
        if not sep or sha in grafts:
            continue
        rows.append(rest)
    return rows[:n]


def log_for_path(repo: Path, rel_path: str = ".", n: int = 20) -> list[str]:
    """Formatted one-line log entries for a path inside a repo.

    A shallow clone's graft points are left out (:func:`_path_log`).
    """
    return _path_log(repo, rel_path, n, "%h  %ad  %an  %s")


def unshallow_note(repo: Path, shown: int, n: int) -> str:
    """The note a history listing of ``repo`` ends on, or "" for none.

    Fewer rows than the ``n`` asked for means git ran out of history. On a
    shallow clone that end may be the cut, not the first commit, however far
    the clone was deepened. A short log alone proves nothing: a local-path
    tap is complete, and there ``fetch --unshallow`` fails.
    """
    if shown >= n or not is_shallow(repo):
        return ""
    return ("(shallow clone: run `git -C %s fetch --unshallow` for full "
            "history)" % paths.tilde(repo))


def log_entries(repo: Path, rel_path: str = ".", n: int = 20) -> list[dict]:
    """Structured one-line log rows for a path inside a repo.

    The data counterpart of :func:`log_for_path`, which formats the same
    commits for display. Splitting that display string back into fields is a
    guess — the columns are separated by two spaces and an author name or a
    subject may contain them — so this asks git for an unambiguous separator
    instead of taking the format apart afterwards.

    ``maxsplit`` is pinned to three so a subject containing the separator
    cannot shift the other fields, and a blank subject still yields all four
    keys rather than a short row the caller would have to pad. A shallow
    clone's graft points are left out (:func:`_path_log`).
    """
    rows = []
    for line in _path_log(repo, rel_path, n,
                          _LOG_SEP.join(("%h", "%ad", "%an", "%s"))):
        parts = line.split(_LOG_SEP, 3)
        if len(parts) < 4:
            continue
        sha, date, author, subject = parts
        rows.append({"sha": sha, "date": date, "author": author,
                     "subject": subject})
    return rows


def is_repo(path: Path) -> bool:
    """Return True when `path` contains a `.git` entry."""
    return (Path(path) / ".git").exists()


def is_repo_root(path: Path) -> bool:
    """True when `path` is itself a git repository, bare or with a worktree.

    :func:`is_repo` asks for a ``.git`` entry, which every bare repository
    (``git clone --bare``, the usual shape of a local or self-hosted remote)
    lacks — so `boost tap <dir>.git` called a valid repo "not a git
    repository" and suggested `git init` on it. ``rev-parse --git-dir`` alone
    over-accepts: run from a subdirectory of a repo it answers with the
    parent's git dir, and that subdirectory is not something git can clone.
    So the git dir must be ``path`` itself (bare) or ``path/.git``. Both sides
    are resolved: on macOS a ``/var/folders`` path resolves to ``/private/var``.
    """
    p = Path(path)
    if (p / ".git").exists():
        return True
    proc = run(["-C", str(p), "rev-parse", "--absolute-git-dir"], check=False)
    if proc.returncode != 0:
        return False
    try:
        return Path(proc.stdout.strip()).resolve() == p.resolve()
    except OSError:
        return False


def enclosing_toplevel(path: Path) -> Path | None:
    """The top of the git work tree ``path`` sits *inside*, or None.

    None when ``path`` is in no work tree, or is that top itself. It is what
    tells "a subdirectory of a repo" from "not a repo at all", which
    :func:`is_repo_root` answers alike — and the remedies are opposite:
    `git init` in a subdirectory makes a nested repo inside the user's own.
    """
    proc = run(["-C", str(path), "rev-parse", "--show-toplevel"], check=False)
    top = proc.stdout.strip()
    if proc.returncode != 0 or not top:
        return None
    try:
        root = Path(top).resolve()
        return None if root == Path(path).resolve() else root
    except OSError:
        return None
