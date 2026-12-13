# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""When a skill's files last changed, read from a tap clone's history.

A tap is cloned ``--depth 1``, and there ``git log -1 -- <dir>`` does not fail:
it names the one commit the clone has, for every dir. On a real
``anthropics/skills`` clone that gave all three skills tried the HEAD date,
where the full history gave three different ones. So a date read at a graft
point is no date, and these tests pin that, the real dates once the clone is
deepened, and that updating a deepened clone keeps it deep.
"""
from __future__ import annotations

import os
import subprocess

import pytest

from boost_cli.core import gitutil, paths

#: Committer times for the fixture's two commits: 2020-01-01 and 2021-01-01.
OLD, NEW = 1577836800, 1609459200


def _git(*args, cwd, when=None):
    env = os.environ.copy()
    if when is not None:
        stamp = "@%d +0000" % when
        env |= {"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
    subprocess.run(["git", *args], cwd=str(cwd), check=True,
                   capture_output=True, text=True, env=env)


def _commit(repo, rel, when):
    f = repo / rel / "SKILL.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("# %s %d\n" % (rel, when), encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _git("commit", "-qm", "touch %s" % rel, cwd=repo, when=when)


@pytest.fixture()
def tap(tmp_path):
    """A repo whose ``skills/a`` changed in 2020 and ``skills/b`` in 2021."""
    repo = tmp_path / "src"
    repo.mkdir()
    _git("init", "-q", cwd=repo)
    _git("config", "user.email", "t@test", cwd=repo)
    _git("config", "user.name", "T", cwd=repo)
    # Without it a file:// fetch drops --filter with a warning, and the test
    # would not exercise the blobless fetch a real tap makes.
    _git("config", "uploadpack.allowFilter", "true", cwd=repo)
    _commit(repo, "skills/a", OLD)
    _commit(repo, "skills/b", NEW)
    return repo


def _shallow_clone(src, dest):
    # A path clone ignores --depth; a file:// URL is what honours it.
    _git("clone", "-q", "--depth", "1", "--filter=blob:none", src.as_uri(),
         str(dest), cwd=src.parent)
    return dest


class TestPathUpdatedAt:
    def test_each_dir_gets_its_own_date(self, tap):
        assert gitutil.path_updated_at(tap, "skills/a") == OLD
        assert gitutil.path_updated_at(tap, "skills/b") == NEW

    def test_the_root_gets_the_newest(self, tap):
        assert gitutil.path_updated_at(tap, ".") == NEW
        assert gitutil.path_updated_at(tap) == NEW

    def test_at_a_named_revision(self, tap):
        first = subprocess.run(["git", "rev-list", "--max-parents=0", "HEAD"],
                               cwd=tap, capture_output=True, text=True,
                               check=True).stdout.strip()
        assert gitutil.path_updated_at(tap, ".", rev=first) == OLD
        assert gitutil.path_updated_at(tap, "skills/b", rev=first) is None

    def test_an_empty_revision_means_head(self, tap):
        assert gitutil.path_updated_at(tap, "skills/b", rev="") == NEW

    def test_a_dir_no_commit_touched(self, tap):
        assert gitutil.path_updated_at(tap, "skills/nope") is None

    def test_an_unknown_revision(self, tap):
        assert gitutil.path_updated_at(tap, ".", rev="f" * 40) is None

    def test_not_a_repo(self, tmp_path):
        assert gitutil.path_updated_at(tmp_path) is None

    def test_a_shallow_clone_has_no_date(self, tap, tmp_path):
        clone = _shallow_clone(tap, tmp_path / "clone")
        assert gitutil.is_shallow(clone)
        # The graft point "touched" both dirs; neither date can be trusted.
        assert gitutil.path_updated_at(clone, "skills/a") is None
        assert gitutil.path_updated_at(clone, "skills/b") is None

    def test_a_dir_inside_a_shallow_clone_too(self, tap, tmp_path):
        clone = _shallow_clone(tap, tmp_path / "clone")
        assert gitutil.path_updated_at(clone / "skills", "b") is None

    def test_a_commit_past_the_graft_point_is_a_real_date(self, tap, tmp_path):
        _commit(tap, "skills/a", NEW + 100)
        clone = tmp_path / "clone"
        _git("clone", "-q", "--depth", "2", tap.as_uri(), str(clone),
             cwd=tmp_path)
        assert gitutil.is_shallow(clone)
        assert gitutil.path_updated_at(clone, "skills/a") == NEW + 100
        assert gitutil.path_updated_at(clone, "skills/b") is None

    def test_the_graft_list_is_found_through_a_dot_git_file(self, tap, tmp_path):
        clone = _shallow_clone(tap, tmp_path / "clone")
        wt = tmp_path / "wt"
        _git("worktree", "add", "-q", "--detach", str(wt), cwd=clone)
        assert (wt / ".git").is_file()
        assert gitutil.path_updated_at(wt, "skills/b") is None


class TestUnshallow:
    def test_deepens_a_shallow_clone(self, tap, tmp_path):
        clone = _shallow_clone(tap, tmp_path / "clone")
        assert gitutil.unshallow(clone) is True
        assert not gitutil.is_shallow(clone)
        assert gitutil.path_updated_at(clone, "skills/a") == OLD
        assert gitutil.path_updated_at(clone, "skills/b") == NEW

    def test_a_complete_clone_is_left_alone(self, tap, monkeypatch):
        monkeypatch.setattr(gitutil, "run", lambda *a, **k: pytest.fail("ran"))
        assert gitutil.unshallow(tap) is True

    def test_a_failed_fetch_is_false_and_raises_nothing(self, tap, tmp_path):
        clone = _shallow_clone(tap, tmp_path / "clone")
        _git("remote", "set-url", "origin", (tmp_path / "gone").as_uri(),
             cwd=clone)
        assert gitutil.unshallow(clone) is False
        assert gitutil.is_shallow(clone)

    def test_a_fetch_that_leaves_it_shallow_is_false(self, tap, tmp_path,
                                                     monkeypatch):
        clone = _shallow_clone(tap, tmp_path / "clone")
        monkeypatch.setattr(gitutil, "run",
                            lambda *a, **k: subprocess.CompletedProcess(a, 0, "", ""))
        assert gitutil.unshallow(clone) is False

    def test_the_fetch_has_its_own_short_timeout(self, tap, tmp_path, monkeypatch):
        clone = _shallow_clone(tap, tmp_path / "clone")
        seen = []

        def rec(args, **kw):
            seen.append(kw.get("timeout"))
            return subprocess.CompletedProcess(args, 0, "", "")
        monkeypatch.setattr(gitutil, "run", rec)
        gitutil.unshallow(clone)
        assert seen == [gitutil.UNSHALLOW_TIMEOUT] and gitutil.UNSHALLOW_TIMEOUT == 60

    def test_a_timed_out_fetch_is_false(self, tap, tmp_path, monkeypatch):
        clone = _shallow_clone(tap, tmp_path / "clone")

        def boom(*a, **k):
            raise gitutil.BoostError("git fetch timed out after 60s")
        monkeypatch.setattr(gitutil, "run", boom)
        assert gitutil.unshallow(clone) is False

    def test_a_timed_out_fetch_leaves_no_shallow_lock(self, tap, tmp_path,
                                                      monkeypatch):
        # A killed `fetch --unshallow` leaves .git/shallow.lock, and every
        # later fetch of that tap then dies "Unable to create ... File exists".
        clone = _shallow_clone(tap, tmp_path / "clone")
        lock = clone / ".git" / "shallow.lock"
        real = gitutil.run

        def killed(args, **kw):
            if "--unshallow" in args:
                lock.write_text("", encoding="utf-8")
                raise gitutil.BoostError("git fetch timed out after 60s")
            return real(args, **kw)
        monkeypatch.setattr(gitutil, "run", killed)
        assert gitutil.unshallow(clone) is False
        assert not lock.exists()
        _commit(tap, "skills/a", NEW + 100)
        gitutil.pull(clone)            # the next update still fetches

    def test_a_lock_held_before_the_fetch_is_not_removed(self, tap, tmp_path,
                                                         monkeypatch):
        clone = _shallow_clone(tap, tmp_path / "clone")
        lock = clone / ".git" / "shallow.lock"
        lock.write_text("", encoding="utf-8")

        def boom(*a, **k):
            raise gitutil.BoostError("git fetch timed out after 60s")
        monkeypatch.setattr(gitutil, "run", boom)
        assert gitutil.unshallow(clone) is False
        assert lock.exists(), "another git process's lock is not ours to drop"

    def _count(self, monkeypatch, outcome):
        """Stub `run` to count fetches; each raises or returns ``outcome``."""
        calls: list = []

        def fake(args, **_k):
            calls.append(args[1])
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        monkeypatch.setattr(gitutil, "run", fake)
        return calls

    def test_a_clone_that_timed_out_is_not_waited_on_again(
            self, tap, tmp_path, monkeypatch):
        # Measured: three skills from one stalled tap in one install waited
        # the full timeout three times, once per skill.
        clone = _shallow_clone(tap, tmp_path / "clone")
        calls = self._count(monkeypatch, gitutil.GitTimeout(
            "git fetch timed out after 60s"))
        assert gitutil.unshallow(clone) is False
        assert gitutil.unshallow(clone) is False
        assert gitutil.unshallow(clone) is False
        assert calls == [str(clone)]

    def test_a_fast_failure_is_tried_again(self, tap, tmp_path, monkeypatch):
        clone = _shallow_clone(tap, tmp_path / "clone")
        calls = self._count(monkeypatch, subprocess.CompletedProcess(
            [], 128, "", "fatal: unable to access"))
        assert gitutil.unshallow(clone) is False
        assert gitutil.unshallow(clone) is False
        assert calls == [str(clone), str(clone)]

    def test_another_clone_still_fetches(self, tap, tmp_path, monkeypatch):
        stalled = _shallow_clone(tap, tmp_path / "stalled")
        other = _shallow_clone(tap, tmp_path / "other")
        calls = self._count(monkeypatch, gitutil.GitTimeout(
            "git fetch timed out after 60s"))
        gitutil.unshallow(stalled)
        assert gitutil.unshallow(other) is False
        assert calls == [str(stalled), str(other)]

    def test_forgotten_at_the_next_invocation(self, tap, tmp_path, monkeypatch):
        clone = _shallow_clone(tap, tmp_path / "clone")
        calls = self._count(monkeypatch, gitutil.GitTimeout(
            "git fetch timed out after 60s"))
        gitutil.unshallow(clone)
        gitutil.forget_stalled()
        gitutil.unshallow(clone)
        assert calls == [str(clone), str(clone)]

    def test_a_stalled_clone_deepened_since_is_complete(self, tap, tmp_path,
                                                        monkeypatch):
        clone = _shallow_clone(tap, tmp_path / "clone")
        calls = self._count(monkeypatch, gitutil.GitTimeout(
            "git fetch timed out after 60s"))
        gitutil.unshallow(clone)
        _git("fetch", "-q", "--unshallow", "origin", cwd=clone)
        assert gitutil.unshallow(clone) is True
        assert calls == [str(clone)]

    def test_the_fetch_stays_blobless(self, tap, tmp_path, monkeypatch):
        clone = _shallow_clone(tap, tmp_path / "clone")
        calls = []
        real = gitutil.run

        def rec(args, **kw):
            calls.append(args)
            return real(args, **kw)
        monkeypatch.setattr(gitutil, "run", rec)
        gitutil.unshallow(clone)
        assert ["-C", str(clone), "fetch", "--quiet", "--unshallow",
                "--filter=blob:none", "origin"] in calls


class TestUpdatingKeepsADeepCloneDeep:
    def test_pull(self, tap, tmp_path):
        clone = _shallow_clone(tap, tmp_path / "clone")
        gitutil.unshallow(clone)
        _commit(tap, "skills/a", NEW + 100)
        gitutil.pull(clone)
        assert not gitutil.is_shallow(clone)
        assert gitutil.path_updated_at(clone, "skills/b") == NEW

    def test_checkout_commit(self, tap, tmp_path):
        clone = _shallow_clone(tap, tmp_path / "clone")
        gitutil.unshallow(clone)
        _commit(tap, "skills/a", NEW + 100)
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tap,
                             capture_output=True, text=True,
                             check=True).stdout.strip()
        gitutil.checkout_commit(clone, sha)
        assert gitutil.head_commit(clone) == sha
        assert not gitutil.is_shallow(clone)

    def test_a_shallow_clone_is_still_fetched_at_depth_one(self, tap, tmp_path):
        clone = _shallow_clone(tap, tmp_path / "clone")
        _commit(tap, "skills/a", NEW + 100)
        _commit(tap, "skills/b", NEW + 200)
        gitutil.pull(clone)
        out = subprocess.run(["git", "rev-list", "--count", "HEAD"], cwd=clone,
                             capture_output=True, text=True, check=True)
        assert out.stdout.strip() == "1"


class TestHeadTime:
    def test_the_newest_commit(self, tap):
        assert gitutil.head_time(tap) == NEW

    def test_a_shallow_clone_still_has_one(self, tap, tmp_path):
        assert gitutil.head_time(_shallow_clone(tap, tmp_path / "clone")) == NEW

    def test_not_a_repo(self, tmp_path):
        assert gitutil.head_time(tmp_path) is None


def _sha(repo, rev="HEAD"):
    return subprocess.run(["git", "rev-parse", rev], cwd=repo,
                          capture_output=True, text=True,
                          check=True).stdout.strip()


def _subjects(repo, rel=".", n=20):
    return [row["subject"] for row in gitutil.log_entries(repo, rel, n)]


class TestLogSkipsGraftPoints:
    """`boost log` and `stats` list a path's history; a cut is not history.

    git reads a graft point as a root commit that added every file, so in a
    ``--depth 1`` clone every path's log was the one commit the clone holds:
    `boost log using-git-worktrees` named a release commit that never touched
    the skill. :func:`gitutil.path_updated_at` already drops that row for a
    date; the two log readers drop it the same way.
    """

    def test_a_depth_one_clone_has_no_history_for_any_path(self, tap,
                                                           tmp_path):
        clone = _shallow_clone(tap, tmp_path / "clone")
        assert gitutil.is_shallow(clone)
        # Before: both listed "touch skills/b", which never touched skills/a.
        assert gitutil.log_for_path(clone, "skills/a") == []
        assert gitutil.log_entries(clone, "skills/a", 20) == []
        assert gitutil.log_for_path(clone, ".") == []

    def test_a_deepened_clone_keeps_the_commits_past_the_cut(self, tap,
                                                             tmp_path):
        _commit(tap, "skills/a", NEW + 100)
        clone = tmp_path / "clone"
        _git("clone", "-q", "--depth", "2", tap.as_uri(), str(clone),
             cwd=tmp_path)
        assert gitutil.is_shallow(clone)
        assert _subjects(clone) == ["touch skills/a"]
        (line,) = gitutil.log_for_path(clone, ".")
        assert line.endswith("  T  touch skills/a")
        assert line.split()[0] == _sha(clone)[:len(line.split()[0])]

    def test_a_complete_repository_is_unchanged(self, tap):
        lines = gitutil.log_for_path(tap, ".")
        assert [ln.split("  ", 3)[3] for ln in lines] == [
            "touch skills/b", "touch skills/a"]
        assert lines[0] == "%s  2021-01-01  T  touch skills/b" % (
            _sha(tap)[:len(lines[0].split()[0])])
        assert _subjects(tap) == ["touch skills/b", "touch skills/a"]

    def test_n_counts_real_commits_when_the_cut_is_not_last(self, tap):
        # A merge whose one side is cut: the graft point sorts between real
        # commits by date, so dropping it after `-n 2` left one row where
        # two exist.
        base = _sha(tap, "HEAD~1")
        _git("checkout", "-qb", "side", base, cwd=tap)
        _commit(tap, "skills/s", NEW + 50)
        cut = _sha(tap)
        _git("checkout", "-q", "-", cwd=tap)
        _git("merge", "-q", "--no-ff", "-m", "merge side", "side", cwd=tap,
             when=NEW + 100)
        (tap / ".git" / "shallow").write_text(cut + "\n", encoding="utf-8")
        assert _subjects(tap, ".", 2) == ["merge side", "touch skills/b"]
        lines = gitutil.log_for_path(tap, ".", n=2)
        assert [ln.rsplit("  ", 1)[1] for ln in lines] == [
            "merge side", "touch skills/b"]

    def test_n_still_caps_the_rows(self, tap):
        _commit(tap, "skills/c", NEW + 100)
        _commit(tap, "skills/d", NEW + 200)
        root = _sha(tap, "HEAD~3")
        (tap / ".git" / "shallow").write_text(root + "\n", encoding="utf-8")
        assert _subjects(tap, ".", 2) == ["touch skills/d", "touch skills/c"]
        assert len(gitutil.log_for_path(tap, ".", n=2)) == 2
        assert _subjects(tap, ".", 20) == [
            "touch skills/d", "touch skills/c", "touch skills/b"]


class TestUnshallowNote:
    """The line `log` and `changelog` end on when the history may be cut."""

    def test_a_shallow_clone_short_of_n_gets_the_remedy(self, tap, tmp_path,
                                                        monkeypatch):
        clone = _shallow_clone(tap, tmp_path / "clone")
        monkeypatch.setenv("HOME", str(tmp_path))
        assert paths.tilde(clone) == "~/clone"
        want = ("(shallow clone: run `git -C ~/clone fetch --unshallow` for "
                "full history)")
        assert gitutil.unshallow_note(clone, 0, 20) == want
        assert gitutil.unshallow_note(clone, 19, 20) == want

    def test_every_row_asked_for_came_back(self, tap, tmp_path):
        clone = _shallow_clone(tap, tmp_path / "clone")
        assert gitutil.unshallow_note(clone, 20, 20) == ""

    def test_a_complete_clone_never_gets_it(self, tap):
        # `fetch --unshallow` fails on a complete repository.
        assert gitutil.unshallow_note(tap, 0, 20) == ""


class TestAStallIsForgottenPerInvocation:
    """A stalled clone is skipped for the rest of one command, not for the
    life of the process: the MCP server is one long process, and one timeout
    would otherwise stop that tap being deepened until it restarted."""

    def test_each_cli_command(self, sandbox, monkeypatch, tmp_path):
        import boost_cli.commands.taps as taps_mod
        from boost_cli import cli
        gitutil._stalled.add(tmp_path / "clone")
        seen = []
        monkeypatch.setattr(taps_mod, "cmd_taps",
                            lambda argv: seen.append(set(gitutil._stalled)))
        assert cli._dispatch("taps", []) == 0
        assert seen == [set()]

    def test_each_mcp_tool_call(self, sandbox, tmp_path):
        from boost_cli.core import mcp
        reg = mcp.Registry()
        seen = []
        reg.register("probe", "reads the memo", {"type": "object"},
                     lambda args: (seen.append(set(gitutil._stalled)), False))
        gitutil._stalled.add(tmp_path / "clone")
        reg.call("probe", {})
        assert seen == [set()]
