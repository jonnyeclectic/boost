# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""A no-op `boost update` made two network round trips per tap.

`pull` asked the remote for its default branch (`ls-remote --symref origin
HEAD`), then fetched — and the ls-remote's own output already named the commit
the fetch would bring. Measured over 185 unpinned taps: fetch 0.54 s and
ls-remote 0.42 s each, 25 s for an update that changed nothing. A clone that
sits on that commit is no longer fetched; it is still reset and cleaned, and
still follows a renamed default branch.
"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

from boost_cli.core import gitutil, paths, registry
from boost_cli.errors import BoostError

#: `maintenance.auto=false`: see test_git_clone_states.py — a detached
#: `maintenance run --auto` races anything that reads `.git` after a commit.
_ID = ["-c", "user.email=t@t", "-c", "user.name=t", "-c", "maintenance.auto=false"]


def _git(repo: Path, *argv: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *argv], check=True,
                          capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, name: str) -> str:
    (repo / name).write_text(name + "\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, *_ID, "commit", "-qm", name)
    return _git(repo, "rev-parse", "HEAD")


def _state(clone: Path) -> dict:
    """What a fetch could change in a clone: HEAD, every ref, the tree."""
    return {
        "HEAD": _git(clone, "rev-parse", "HEAD"),
        "refs": _git(clone, "for-each-ref",
                     "--format=%(refname) %(objectname) %(symref)"),
        "status": _git(clone, "status", "--porcelain", "--untracked-files=all"),
        "refspec": _git(clone, "config", "--get-all", "remote.origin.fetch"),
        "shallow": gitutil.is_shallow(clone),
    }


@pytest.fixture()
def owned(sandbox, tmp_path):
    """(upstream, clone), the clone where boost keeps taps so it is cleaned."""
    up = tmp_path / "up"
    (up / "skills" / "demo").mkdir(parents=True)
    (up / "skills" / "demo" / "SKILL.md").write_text(
        "---\nname: demo\ndescription: d\n---\nbody\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main", str(up)], check=True,
                   capture_output=True)
    _git(up, "add", "-A")
    _git(up, *_ID, "commit", "-qm", "init")
    clone = paths.repos_dir() / "t"
    clone.parent.mkdir(parents=True, exist_ok=True)
    gitutil.clone_shallow(str(up), clone)
    return up, clone


@pytest.fixture()
def calls(monkeypatch):
    """Every git subcommand `gitutil.run` starts, in order; git still runs."""
    seen: list[str] = []
    real = gitutil.run

    def counting(args, **kw):
        seen.append(gitutil._subcommand(args))
        return real(args, **kw)
    monkeypatch.setattr(gitutil, "run", counting)
    return seen


class TestACurrentCloneIsNotFetched:
    def test_one_round_trip_and_two_fewer_git_processes(self, owned, calls):
        _up, clone = owned
        assert gitutil.pull(clone) == "already up to date"
        # Was nine: ls-remote, config, fetch, symbolic-ref, rev-parse
        # origin/HEAD, rev-parse FETCH_HEAD, reset, rev-parse, clean — two
        # of them network. Now one network call and seven processes.
        assert calls == ["ls-remote", "config", "rev-parse", "symbolic-ref",
                         "reset", "rev-parse", "clean"]

    def test_leaves_the_clone_as_a_fetch_would(self, owned, calls):
        _up, clone = owned
        before = _state(clone)
        gitutil.pull(clone)
        assert "fetch" not in calls
        assert _state(clone) == before

    def test_a_hand_edited_clone_is_still_restored(self, owned, calls):
        _up, clone = owned
        skill = clone / "skills" / "demo" / "SKILL.md"
        original = skill.read_text(encoding="utf-8")
        skill.write_text("tampered\n", encoding="utf-8")
        planted = clone / "skills" / "evil" / "SKILL.md"
        planted.parent.mkdir(parents=True)
        planted.write_text("---\nname: evil\n---\n", encoding="utf-8")

        assert gitutil.pull(clone) == "already up to date"
        assert "fetch" not in calls
        assert skill.read_text(encoding="utf-8") == original
        assert not planted.exists()
        assert _state(clone)["status"] == ""

    def test_a_stale_fetch_head_is_not_read(self, owned, calls):
        # FETCH_HEAD is whatever the last fetch wrote. Without a fetch, the
        # fallback that reads it would reset a current clone onto an old
        # commit, so a current clone is reset to its own HEAD.
        up, clone = owned
        old = gitutil.head_commit(clone)
        new = _commit(up, "b.md")
        gitutil.pull(clone)
        (clone / ".git" / "FETCH_HEAD").write_text(
            "%s\t\tbranch 'main' of %s\n" % (old, up), encoding="utf-8")
        calls.clear()

        assert gitutil.pull(clone) == "already up to date"
        assert "fetch" not in calls
        assert gitutil.head_commit(clone) == new


class TestAFetchStillRunsWhenItWouldBringSomething:
    def test_a_new_upstream_commit(self, owned, calls):
        up, clone = owned
        new = _commit(up, "b.md")
        assert gitutil.pull(clone).endswith("→ %s" % new[:7])
        assert calls.count("fetch") == 1
        assert gitutil.head_commit(clone) == new
        assert _git(clone, "rev-parse", "refs/remotes/origin/main") == new

    def test_a_renamed_default_branch_at_the_same_commit(self, owned, calls):
        up, clone = owned
        head = gitutil.head_commit(clone)
        _git(up, "branch", "-m", "main", "trunk")

        assert gitutil.pull(clone) == "already up to date"
        assert calls.count("fetch") == 1
        assert _git(clone, "config", "--get-all", "remote.origin.fetch") \
            == "+refs/heads/trunk:refs/remotes/origin/trunk"
        assert _git(clone, "symbolic-ref", "refs/remotes/origin/HEAD") \
            == "refs/remotes/origin/trunk"
        assert _git(clone, "rev-parse", "refs/remotes/origin/trunk") == head

        calls.clear()
        assert gitutil.pull(clone) == "already up to date"
        assert "fetch" not in calls        # the next one is a no-op again

    def test_a_refspec_that_had_to_change(self, owned, calls):
        # The tracking ref already holds the commit, but the refspec did not
        # name the branch: it is rewritten and fetched through.
        _up, clone = owned
        _git(clone, "config", "--replace-all", "remote.origin.fetch",
             "+refs/heads/old:refs/remotes/origin/old")
        assert gitutil.pull(clone) == "already up to date"
        assert calls.count("fetch") == 1
        assert _git(clone, "config", "--get-all", "remote.origin.fetch") \
            == "+refs/heads/main:refs/remotes/origin/main"

    def test_a_tracking_ref_behind_the_remote(self, owned, calls):
        # HEAD is on the remote's commit but origin/main is not, so a fetch
        # would move a ref: it runs, and the clone stays where it is.
        up, clone = owned
        old = gitutil.head_commit(clone)
        new = _commit(up, "b.md")
        gitutil.pull(clone)
        _git(clone, "update-ref", "refs/remotes/origin/main", old)
        calls.clear()

        assert gitutil.pull(clone) == "already up to date"
        assert calls.count("fetch") == 1
        assert _git(clone, "rev-parse", "refs/remotes/origin/main") == new
        assert gitutil.head_commit(clone) == new


class _Proc:
    def __init__(self, rc=0, stdout=""):
        self.returncode, self.stdout, self.stderr = rc, stdout, ""


def test_an_empty_clone_and_a_remote_naming_no_commit_is_fetched(
        tmp_path, monkeypatch):
    # "" == "" is not "already there": with no commit on either side the fetch
    # still runs, and the clone is reported as empty rather than current.
    seen = []

    def rec(args, **kw):
        seen.append(gitutil._subcommand(args))
        if "ls-remote" in args:
            return _Proc(stdout="ref: refs/heads/main\tHEAD\n")
        if "--get-all" in args:
            return _Proc(stdout="+refs/heads/main:refs/remotes/origin/main\n")
        if "rev-parse" in args:
            return _Proc(rc=1)
        return _Proc()
    monkeypatch.setattr(gitutil, "run", rec)
    with pytest.raises(BoostError, match="has no commits"):
        gitutil.pull(tmp_path / "clone")
    assert "fetch" in seen


def test_update_stamps_the_refresh_marker_without_fetching(owned, calls):
    # The first clone already stamps the marker, so it is aged first: only
    # the sweep can bring it back under a day.
    up, _clone = owned
    tap = registry.add(str(up))
    old = time.time() - 30 * 86400
    os.utime(paths.tap_refresh_marker(), (old, old))
    calls.clear()
    results, failures = registry.update()
    assert (results, failures) == ({tap.name: "already up to date"}, {})
    assert "fetch" not in calls
    assert registry.refresh_age_days() < 1
