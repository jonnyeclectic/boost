# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""The day each tap's HEAD commit was made, remembered by commit SHA.

`boost taps` prints one date per unpinned clone (every clone under
``--json``), and each used to cost a `git log -1` fork: 177 on a 471-tap
install for the table, 471 for the JSON, to print dates that change only
when a tap moves. What git prints there, ``--date=short --format=%cd``, is a
property of the commit itself -- its committer day in the offset the commit
recorded, not the machine's -- so the same SHA always gets the same answer.

So the answer is kept in ``cache/commit_dates.json`` under the SHA, and HEAD
is still read on every run, from ``.git`` itself
(:func:`gitutil._head_from_files`, no fork). A tap that moved has a new SHA,
misses, and asks git exactly as before; nothing here can go stale, because
nothing remembered can change. `gitutil.head_commit`'s "never cached" rule
stands: HEAD is not what is remembered.

Only git's own successful answer is stored, and only where git's answer is
a function of the SHA alone (:meth:`CommitDays._key`). Everywhere else --
no git on PATH, a ``GIT_DIR`` pointing git somewhere else, a clone another
user owns, a HEAD only git can read -- git is asked, as it always was.
"""
from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Iterable
from pathlib import Path

from . import gitutil, jsonstate, paths, util

#: Environment variables that point `git -C <clone>` at another repository or
#: object store. Set (a git hook sets GIT_DIR, for one), git's answer is about
#: that repository, and remembering it under the clone's SHA would hand a
#: wrong day to every later run.
_ELSEWHERE = ("GIT_DIR", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY")


def memo_path() -> Path:
    """Where the memo lives; in ``paths.INTERNAL_CACHE_FILES``."""
    return paths.cache_dir() / "commit_dates.json"


def _owned(repo: Path) -> bool:
    """True unless git's ``safe.directory`` check could refuse ``repo``.

    git refuses a repository whose working tree or ``.git`` another user
    owns, and today's caller then prints the catalogue's own timestamp. A day
    remembered from before the owner changed must not answer for that, so a
    clone counts only when both belong to whoever runs boost. Where there are
    no POSIX owners (Windows), it always counts.
    """
    if not hasattr(os, "geteuid"):
        return True
    uid = os.geteuid()
    try:
        return all(p.stat().st_uid == uid for p in (repo, repo / ".git"))
    except OSError:
        return False


class CommitDays:
    """Commit SHA -> git's ``--date=short`` day, for one command's run.

    Load once, ask :meth:`day` from any number of threads, then :meth:`save`
    once on the loading thread. Concurrent :meth:`day` calls touch the dicts
    one ``get`` or one assignment at a time, so they need no lock.
    """

    def __init__(self, memo: dict | None = None) -> None:
        # Only a SHA-1 key can equal a HEAD read from files, and only a
        # non-empty string is something git printed: anything else in a
        # hand-edited or half-written file is a miss, never a hit.
        self._memo = {sha: day for sha, day in (memo or {}).items()
                      if gitutil._SHA1.fullmatch(sha)
                      and isinstance(day, str) and day}
        self._added = False
        #: The key :meth:`day` read for each clone, for :meth:`save` to reuse.
        self._heads: dict[Path, str] = {}
        self._usable = gitutil.has_git() and not any(
            os.environ.get(var) for var in _ELSEWHERE)

    @classmethod
    def load(cls) -> CommitDays:
        """The memo on disk; empty when it is missing, unreadable or corrupt."""
        return cls(jsonstate.read_object(memo_path())[0] or {})

    def _key(self, repo: Path) -> str:
        """The SHA ``repo``'s day may be remembered under, or "" for none."""
        if not self._usable or not _owned(repo):
            return ""
        return gitutil._head_from_files(repo)

    def day(self, repo: Path) -> str | None:
        """git's ``--date=short`` day of ``repo``'s HEAD commit, else None.

        None where git exits non-zero or prints nothing, as before. Raises
        what `gitutil.run` raises (no git on PATH, a timeout); a hit never
        does, because no git means no hit.
        """
        sha = self._heads[repo] = self._key(repo)
        hit = self._memo.get(sha)
        if hit:
            return hit
        # --date=short --format=%cd == %cs, but works on git < 2.21 too
        proc = gitutil.run(["-C", str(repo), "log", "-1", "--date=short",
                            "--format=%cd"], check=False)
        day = proc.stdout.strip() if proc.returncode == 0 else ""
        if sha and day:
            self._memo[sha] = day
            self._added = True
        return day or None

    def save(self, live: Iterable[Path]) -> None:
        """Write the memo back if this run added to it; best effort.

        Keeps only the commits some clone in ``live`` is at now, so the file
        is bounded by the clones there are, and a run that dated a subset
        (the table skips pinned clones) keeps the rest's entries. A HEAD
        :meth:`day` already read is not read again: at ~100 us a clone, the
        second pass over 471 was most of what a cold run added to git's own
        time. A run that added nothing does not write. A cache dir it cannot
        write loses the memo, never the command: the next run asks git again.
        """
        if not self._added:
            return
        heads = {self._heads[repo] if repo in self._heads
                 else gitutil._head_from_files(repo) for repo in live}
        keep = {sha: day for sha, day in self._memo.items() if sha in heads}
        with contextlib.suppress(OSError):     # it makes the cache dir too
            util.atomic_write_text(memo_path(), json.dumps(keep))
