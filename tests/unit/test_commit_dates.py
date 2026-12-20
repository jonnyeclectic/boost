# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost taps` remembers each tap's HEAD commit date by commit SHA.

Every unpinned clone cost `boost taps` one `git log -1` (177 forks on a
471-tap install, all 471 under `--json`) to print a date that only changes
when the tap moves. A commit's `--date=short` day is a property of the commit
itself, so :class:`commitdates.CommitDays` keeps it in
``cache/commit_dates.json`` under the SHA read from ``.git`` on every run: a
tap that moved misses and asks git, and the output is the same either way.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess

import pytest

from boost_cli.core import commitdates, gitutil, paths, util
from boost_cli.errors import BoostError

#: Committer times of the fixture commits: 2020-01-01 and 2021-01-01, UTC.
OLD, NEW = 1577836800, 1609459200
#: A day git never prints for these fixtures, so a hit is unmistakable.
SENTINEL = "1999-12-31"


def _git(repo, *args, when=None):
    env = os.environ.copy()
    if when is not None:
        stamp = "@%d +0000" % when
        env |= {"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True, env=env).stdout.strip()


def _commit(repo, when):
    (repo / "SKILL.md").write_text("# %d\n" % when, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "at %d" % when, when=when)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def repo(sandbox, tmp_path):
    """A clone-shaped repo whose one commit is dated 2020-01-01."""
    r = tmp_path / "clone"
    r.mkdir()
    _git(r, "init", "-q")
    _git(r, "config", "user.email", "t@boost.test")
    _git(r, "config", "user.name", "T")
    _commit(r, OLD)
    return r


def _seed(memo: dict | list | str | bytes) -> None:
    paths.cache_dir().mkdir(parents=True, exist_ok=True)
    if isinstance(memo, bytes):
        commitdates.memo_path().write_bytes(memo)
        return
    text = memo if isinstance(memo, str) else json.dumps(memo)
    commitdates.memo_path().write_text(text, encoding="utf-8")


def _stored() -> dict:
    return json.loads(commitdates.memo_path().read_text(encoding="utf-8"))


def _no_git_log(monkeypatch):
    """Fail the test if anything asks git for a date."""
    def refuse(args, *a, **k):
        raise AssertionError("git was asked: %r" % (args,))
    monkeypatch.setattr(gitutil, "run", refuse)


def _count_git_logs(monkeypatch) -> list:
    calls: list = []
    real = gitutil.run

    def counting(args, *a, **k):
        if "log" in args:
            calls.append(args)
        return real(args, *a, **k)
    monkeypatch.setattr(gitutil, "run", counting)
    return calls


class TestMemoPath:
    def test_lives_in_the_cache_dir_under_its_registered_name(self, sandbox):
        assert commitdates.memo_path() == paths.cache_dir() / "commit_dates.json"
        assert "commit_dates.json" in paths.INTERNAL_CACHE_FILES


class TestMiss:
    def test_asks_git_and_stores_exactly_the_commit_it_asked_about(
            self, repo, monkeypatch):
        sha = gitutil.head_commit(repo)
        calls = _count_git_logs(monkeypatch)
        days = commitdates.CommitDays.load()
        assert days.day(repo) == "2020-01-01"
        assert calls == [["-C", str(repo), "log", "-1", "--date=short",
                          "--format=%cd%n%H"]]
        days.save([repo])
        assert commitdates.memo_path().read_text(encoding="utf-8") == (
            '{"%s": "2020-01-01"}' % sha)

    def test_the_day_is_the_commits_own_not_the_local_one(
            self, repo, monkeypatch):
        # `--date=short` prints the day in the commit's recorded offset, so
        # the stored value cannot depend on the machine that stored it.
        repo2 = repo.parent / "tz"
        repo2.mkdir()
        _git(repo2, "init", "-q")
        _git(repo2, "config", "user.email", "t@boost.test")
        _git(repo2, "config", "user.name", "T")
        (repo2 / "f.md").write_text("x\n", encoding="utf-8")
        _git(repo2, "add", "-A")
        # 2019-12-31 12:00 UTC is already 2020-01-01 at +14:00.
        when = OLD - 12 * 3600
        env = os.environ | {"GIT_COMMITTER_DATE": "@%d +1400" % when,
                            "GIT_AUTHOR_DATE": "@%d +1400" % when}
        subprocess.run(["git", "-C", str(repo2), "commit", "-qm", "tz"],
                       check=True, capture_output=True, env=env)
        monkeypatch.setenv("TZ", "UTC")
        days = commitdates.CommitDays.load()
        assert days.day(repo2) == "2020-01-01"
        days.save([repo2])
        assert list(_stored().values()) == ["2020-01-01"]


class TestHit:
    def test_a_stored_day_is_served_without_asking_git(
            self, repo, monkeypatch):
        _seed({gitutil.head_commit(repo): SENTINEL})
        _no_git_log(monkeypatch)
        assert commitdates.CommitDays.load().day(repo) == SENTINEL

    def test_a_warm_run_does_not_rewrite_the_memo(self, repo, monkeypatch):
        _seed({gitutil.head_commit(repo): SENTINEL})
        writes: list = []
        monkeypatch.setattr(util, "atomic_write_text",
                            lambda *a, **k: writes.append(a))
        days = commitdates.CommitDays.load()
        days.day(repo)
        days.save([repo])
        assert not writes

    def test_a_run_that_asked_nothing_does_not_write(self, repo):
        commitdates.CommitDays.load().save([repo])
        assert not commitdates.memo_path().exists()


class TestMovedTap:
    def test_a_new_head_misses_and_the_old_commit_is_dropped(
            self, repo, tmp_path):
        old = gitutil.head_commit(repo)
        other = tmp_path / "other"
        other.mkdir()
        _git(other, "init", "-q")
        _git(other, "config", "user.email", "t@boost.test")
        _git(other, "config", "user.name", "T")
        still = _commit(other, OLD + 86400)           # not `old`'s twin
        assert still != old
        _seed({old: SENTINEL, still: "2020-01-02"})
        new = _commit(repo, NEW)                      # the tap moved
        days = commitdates.CommitDays.load()
        assert days.day(repo) == "2021-01-01"
        assert days.day(other) == "2020-01-02"
        days.save([repo, other])
        # Bounded by the clones there are: the commit `repo` left is gone,
        # and `other`'s entry stays although this run only read it.
        assert _stored() == {still: "2020-01-02", new: "2021-01-01"}

    def test_a_clone_not_dated_this_run_keeps_its_entry(self, repo, tmp_path):
        # The table dates only unpinned rows while --json dates every row:
        # pruning to what one run read would make each evict the other's.
        pinned = tmp_path / "pinned"
        pinned.mkdir()
        _git(pinned, "init", "-q")
        _git(pinned, "config", "user.email", "t@boost.test")
        _git(pinned, "config", "user.name", "T")
        pin = _commit(pinned, NEW)
        _seed({pin: "2021-01-01"})
        days = commitdates.CommitDays.load()
        days.day(repo)
        days.save([repo, pinned])
        assert _stored() == {gitutil.head_commit(repo): "2020-01-01",
                             pin: "2021-01-01"}


class TestSaveReadsEachHeadOnce:
    def test_a_head_read_for_its_day_is_not_read_again_to_prune(
            self, repo, tmp_path, monkeypatch):
        # ~100 us a clone on a real install, 471 of them: reading every HEAD
        # twice was most of what a cold run cost over asking git alone.
        undated = tmp_path / "undated"
        undated.mkdir()
        _git(undated, "init", "-q")
        _git(undated, "config", "user.email", "t@boost.test")
        _git(undated, "config", "user.name", "T")
        pin = _commit(undated, NEW)
        _seed({pin: "2021-01-01"})
        read: list = []
        real = gitutil._head_from_files

        def counting(r):
            read.append(r)
            return real(r)
        monkeypatch.setattr(gitutil, "_head_from_files", counting)
        days = commitdates.CommitDays.load()
        days.day(repo)
        days.save([repo, undated])
        assert read == [repo, undated]
        assert _stored() == {pin: "2021-01-01",
                             gitutil.head_commit(repo): "2020-01-01"}


class TestCorruptMemo:
    @pytest.mark.parametrize("text", ["{not json", "[1, 2]", '"a string"',
                                      b"{\"\xff\xfe\": 1}"])
    def test_an_unreadable_memo_is_an_empty_one(self, repo, text):
        _seed(text)
        days = commitdates.CommitDays.load()
        assert days.day(repo) == "2020-01-01"
        days.save([repo])
        assert _stored() == {gitutil.head_commit(repo): "2020-01-01"}

    @pytest.mark.parametrize("value", [5, None, "", ["2020-01-01"],
                                       "not a day", "2020-1-1",
                                       "No signature\n2020-01-01"])
    def test_an_entry_that_is_not_a_day_is_not_a_hit(self, repo, value):
        sha = gitutil.head_commit(repo)
        _seed({sha: value})
        days = commitdates.CommitDays.load()
        assert days.day(repo) == "2020-01-01"
        days.save([repo])
        assert _stored() == {sha: "2020-01-01"}

    def test_keys_that_are_not_commits_are_dropped(self, repo, monkeypatch):
        # Not a SHA-1 id, so no HEAD read from files can ever equal it --
        # least of all the "" that means "HEAD could not be read".
        monkeypatch.setattr(gitutil, "_head_from_files", lambda r: "")
        _seed({"": SENTINEL, "HEAD": SENTINEL, "ABC": SENTINEL})
        assert commitdates.CommitDays.load().day(repo) == "2020-01-01"


class TestWhereGitMustAnswer:
    def test_unreadable_head_asks_git_and_stores_nothing(
            self, repo, monkeypatch):
        # A worktree's `.git` file, a reftable store, a SHA-256 repo: HEAD is
        # git's to read, so there is no SHA to remember the day under.
        monkeypatch.setattr(gitutil, "_head_from_files", lambda r: "")
        days = commitdates.CommitDays.load()
        assert days.day(repo) == "2020-01-01"
        days.save([repo])
        assert not commitdates.memo_path().exists()

    def test_a_failed_git_log_is_none_and_never_remembered(
            self, repo, monkeypatch):
        sha = gitutil.head_commit(repo)
        real = gitutil.run

        def failing(args, *a, **k):
            if "log" in args:
                return subprocess.CompletedProcess(args, 128, "2020-01-01\n",
                                                   "fatal: bad object")
            return real(args, *a, **k)
        monkeypatch.setattr(gitutil, "run", failing)
        days = commitdates.CommitDays.load()
        assert days.day(repo) is None
        days.save([repo])
        assert not commitdates.memo_path().exists()
        assert sha                                   # HEAD itself was readable

    def test_an_empty_answer_is_none_and_never_remembered(
            self, repo, monkeypatch):
        monkeypatch.setattr(gitutil, "run", lambda args, *a, **k:
                            subprocess.CompletedProcess(args, 0, " \n", ""))
        days = commitdates.CommitDays.load()
        assert days.day(repo) is None
        days.save([repo])
        assert not commitdates.memo_path().exists()

    def test_no_git_on_path_raises_as_git_log_did(self, repo, monkeypatch):
        # Today's caller suppresses this and prints the catalogue's own
        # timestamp; a remembered commit day would print something else.
        _seed({gitutil.head_commit(repo): SENTINEL})
        monkeypatch.setattr(gitutil, "has_git", bool)   # bool() is False
        days = commitdates.CommitDays.load()
        with pytest.raises(BoostError, match="git is required"):
            days.day(repo)

    @pytest.mark.parametrize("var", ["GIT_DIR", "GIT_COMMON_DIR",
                                     "GIT_OBJECT_DIRECTORY"])
    def test_a_git_dir_override_bypasses_the_memo(
            self, repo, tmp_path, monkeypatch, var):
        # Inside a git hook GIT_DIR names the hook's repo, and `git -C <tap>`
        # then reads that one: its answer is not this SHA's to remember.
        sha = gitutil.head_commit(repo)
        _seed({sha: SENTINEL})
        monkeypatch.setenv(var, str(repo / ".git" if var == "GIT_DIR"
                                    else tmp_path / "elsewhere"))
        calls = _count_git_logs(monkeypatch)
        days = commitdates.CommitDays.load()
        assert days.day(repo) != SENTINEL
        assert len(calls) == 1
        days.save([repo])
        assert _stored() == {sha: SENTINEL}         # left as it was

    @pytest.mark.skipif(not hasattr(os, "geteuid"), reason="POSIX owners")
    @pytest.mark.parametrize("which", ["repo", "git_dir"])
    def test_a_clone_someone_else_owns_is_left_to_git(
            self, repo, monkeypatch, which):
        # git refuses a repository another user owns (safe.directory). A day
        # remembered from before the owner changed must not answer for it.
        sha = gitutil.head_commit(repo)
        _seed({sha: SENTINEL})
        other = repo if which == "repo" else repo / ".git"
        real_stat = os.stat

        def stat(path, *a, **k):
            st = real_stat(path, *a, **k)
            if os.fspath(path) == os.fspath(other):
                fields = list(st)
                fields[4] = os.geteuid() + 1                 # st_uid
                return os.stat_result(fields)
            return st
        monkeypatch.setattr(os, "stat", stat)
        calls = _count_git_logs(monkeypatch)
        days = commitdates.CommitDays.load()
        assert days.day(repo) == "2020-01-01"
        assert len(calls) == 1
        days.save([repo])
        assert _stored() == {sha: SENTINEL}         # nothing new stored


#: Committer time of the enclosing repo's commit: 2001-09-09, UTC.
OUTER = 1000000000


@pytest.fixture()
def nested(sandbox, tmp_path):
    """A clone dated 2020-01-01 inside a repo whose commit is 2001-09-09.

    Where git does not accept ``clone/.git`` as a repository it walks up,
    and `git -C clone log` then answers about ``outer`` -- a dotfiles repo
    at $HOME, say.
    """
    outer = tmp_path / "outer"
    outer.mkdir()
    _git(outer, "init", "-q")
    _git(outer, "config", "user.email", "t@boost.test")
    _git(outer, "config", "user.name", "T")
    _git(outer, "commit", "-q", "--allow-empty", "-m", "outer", when=OUTER)
    clone = outer / "clone"
    clone.mkdir()
    _git(clone, "init", "-q")
    _git(clone, "config", "user.email", "t@boost.test")
    _git(clone, "config", "user.name", "T")
    _commit(clone, OLD)
    return clone


def _unaccept(clone, part):
    """Make ``clone/.git`` something git does not accept as a repository,
    keeping its HEAD readable from files; returns the undo."""
    git_dir = clone / ".git"
    if part == "refs":
        _git(clone, "pack-refs", "--all")      # HEAD still reads, from here
    aside = clone.parent / ("aside-" + part)
    (git_dir / part).rename(aside)
    return lambda: aside.rename(git_dir / part)


def _answering(monkeypatch, stdout, rc=0):
    """`git log` prints ``stdout``; every other git call is real."""
    real = gitutil.run

    def fake(args, *a, **k):
        if "log" in args:
            return subprocess.CompletedProcess(args, rc, stdout, "")
        return real(args, *a, **k)
    monkeypatch.setattr(gitutil, "run", fake)


class TestTheAnswerIsAboutTheClone:
    """git's answer is remembered only when it names the commit `_key` read."""

    @pytest.mark.parametrize("part", ["objects", "refs"])
    def test_a_clone_git_walks_past_is_not_remembered_under_its_sha(
            self, nested, part):
        sha = gitutil.head_commit(nested)
        undo = _unaccept(nested, part)
        assert gitutil._head_from_files(nested) == sha    # still reads
        days = commitdates.CommitDays.load()
        assert days.day(nested) == "2001-09-09"       # the outer repo's, as before
        days.save([nested])
        assert not commitdates.memo_path().exists()
        undo()
        days = commitdates.CommitDays.load()
        assert days.day(nested) == "2020-01-01"       # its own, once repaired
        days.save([nested])
        assert _stored() == {sha: "2020-01-01"}

    @pytest.mark.parametrize("part", ["objects", "refs"])
    def test_a_remembered_day_does_not_answer_for_a_clone_git_walks_past(
            self, nested, part):
        _seed({gitutil.head_commit(nested): SENTINEL})
        _unaccept(nested, part)
        assert commitdates.CommitDays.load().day(nested) == "2001-09-09"

    def test_a_remembered_day_does_not_answer_for_a_clone_git_refuses(
            self, repo, tmp_path, monkeypatch):
        # Nothing above to walk into: git fails, and the caller prints the
        # catalogue's own timestamp, as before.
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
        _seed({gitutil.head_commit(repo): SENTINEL})
        _unaccept(repo, "objects")
        assert commitdates.CommitDays.load().day(repo) is None

    def test_an_answer_about_another_commit_is_returned_not_stored(
            self, repo, monkeypatch):
        # HEAD moved between reading it and asking git, or git answered
        # about some other repository: the day is printed, as before, but
        # it is not this SHA's to remember.
        _answering(monkeypatch, "2001-09-09\n%s\n" % ("f" * 40))
        days = commitdates.CommitDays.load()
        assert days.day(repo) == "2001-09-09"
        days.save([repo])
        assert not commitdates.memo_path().exists()

    def test_an_answer_naming_the_commit_is_stored(self, repo, monkeypatch):
        sha = gitutil.head_commit(repo)
        _answering(monkeypatch, "2001-09-09\n%s\n" % sha)
        days = commitdates.CommitDays.load()
        assert days.day(repo) == "2001-09-09"
        days.save([repo])
        assert _stored() == {sha: "2001-09-09"}

    def test_lines_git_prints_before_the_format_are_returned_not_stored(
            self, repo, monkeypatch):
        # log.showSignature prints a verdict ahead of the format; the old
        # `--format=%cd` returned it too, and it depends on the keyring,
        # not the commit.
        sha = gitutil.head_commit(repo)
        _answering(monkeypatch, "No signature\n2020-01-01\n%s\n" % sha)
        days = commitdates.CommitDays.load()
        assert days.day(repo) == "No signature\n2020-01-01"
        days.save([repo])
        assert not commitdates.memo_path().exists()

    def test_a_failed_answer_naming_the_commit_is_not_stored(
            self, repo, monkeypatch):
        sha = gitutil.head_commit(repo)
        _answering(monkeypatch, "2020-01-01\n%s\n" % sha, rc=1)
        days = commitdates.CommitDays.load()
        assert days.day(repo) is None
        days.save([repo])
        assert not commitdates.memo_path().exists()


class TestOwned:
    @pytest.mark.skipif(not hasattr(os, "geteuid"), reason="POSIX owners")
    def test_a_clone_it_cannot_stat_does_not_count(self, tmp_path):
        assert not commitdates._owned(tmp_path / "gone")

    def test_a_clone_it_owns_counts(self, repo):
        assert commitdates._owned(repo)

    def test_without_posix_owners_every_clone_counts(
            self, tmp_path, monkeypatch):
        monkeypatch.delattr(os, "geteuid", raising=False)
        assert commitdates._owned(tmp_path / "gone")


class TestBestEffortWrite:
    def test_a_cache_dir_it_cannot_write_costs_only_the_memo(
            self, repo, monkeypatch):
        def refuse(*a, **k):
            raise PermissionError(13, "Permission denied")
        monkeypatch.setattr(util, "atomic_write_text", refuse)
        days = commitdates.CommitDays.load()
        assert days.day(repo) == "2020-01-01"
        days.save([repo])                            # no exception
        assert not commitdates.memo_path().exists()

    def test_a_missing_cache_dir_is_created(self, repo):
        shutil.rmtree(paths.cache_dir(), ignore_errors=True)
        days = commitdates.CommitDays.load()
        days.day(repo)
        days.save([repo])
        assert _stored() == {gitutil.head_commit(repo): "2020-01-01"}


class TestBoostTaps:
    """The command's output is the same cold and warm, in both modes."""

    @pytest.mark.parametrize("argv", [("taps",), ("taps", "--json")])
    def test_warm_output_is_byte_identical_and_asks_git_nothing(
            self, boost, tapped, monkeypatch, argv):
        cold = boost(*argv)
        assert commitdates.memo_path().exists()
        calls = _count_git_logs(monkeypatch)
        warm = boost(*argv)
        assert (warm.rc, warm.out, warm.err) == (cold.rc, cold.out, cold.err)
        assert calls == []
        if argv[-1] == "--json":
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}",
                                json.loads(warm.out)[0]["updated"])

    def test_an_uncloned_tap_is_dated_from_its_catalogue_and_not_remembered(
            self, boost, tapped):
        generated = json.loads(
            (paths.cache_dir() / "fixture-tap.json").read_text(
                encoding="utf-8"))["generated"]
        util.rmtree(paths.repos_dir() / "fixture-tap")
        data = json.loads(boost("taps", "--json").out)
        assert data[0]["updated"] == generated
        assert not commitdates.memo_path().exists()
