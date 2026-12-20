# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: whether a tap's clone can speak for the commit an installed
item came from, which `boost update --prune` must know before it calls the
item removed.

It never asked. A tap pinned behind an install lost every item added after
its pin ("no longer in tap"), and `boost install` then found nothing to put
back until `update --force` dropped the pin its vectors depend on.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from boost_cli.core import gitutil, paths, registry

#: `maintenance.auto=false`: a detached `maintenance run --auto` races
#: anything that reads `.git` after a commit (test_git_clone_states.py).
_ID = ["-c", "user.email=t@t", "-c", "user.name=t",
       "-c", "maintenance.auto=false"]


def _git(repo: Path, *argv: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *argv], check=True,
                          capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, name: str) -> str:
    (repo / name).write_text(name + "\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, *_ID, "commit", "-qm", name)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def history(tmp_path):
    """A repo with three commits: ``(repo, [c1, c2, c3])``, HEAD at c3."""
    repo = tmp_path / "up"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    return repo, [_commit(repo, n) for n in ("a", "b", "c")]


class TestIsAncestor:
    def test_an_older_commit_is_one(self, history):
        repo, (c1, _c2, _c3) = history
        assert gitutil.is_ancestor(repo, c1) is True

    def test_head_itself_counts(self, history):
        repo, (_c1, _c2, c3) = history
        assert gitutil.is_ancestor(repo, c3) is True

    def test_a_newer_commit_is_not(self, history):
        repo, (c1, c2, _c3) = history
        _git(repo, "checkout", "-q", "--detach", c1)
        assert gitutil.is_ancestor(repo, c2) is False

    def test_rev_names_the_descendant(self, history):
        repo, (c1, c2, _c3) = history
        assert gitutil.is_ancestor(repo, c2, c1) is False
        assert gitutil.is_ancestor(repo, c1, c2) is True

    def test_a_commit_the_clone_does_not_hold_is_not(self, history):
        repo, _ = history
        assert gitutil.is_ancestor(repo, "f" * 40) is False

    @pytest.mark.parametrize("commit", ["", "HEAD", "--all", "abc1234",
                                        "g" * 40, "A" * 40])
    def test_anything_but_an_object_id_is_not_asked(self, history,
                                                     monkeypatch, commit):
        # A ref name would resolve to *something*; a flag would be git's.
        repo, _ = history
        monkeypatch.setattr(gitutil, "_exec", lambda *a, **k: pytest.fail(
            "git was run for %r" % commit))
        assert gitutil.is_ancestor(repo, commit) is False

    def test_a_sha256_object_id_is_asked(self, history, monkeypatch):
        repo, _ = history
        seen = []
        monkeypatch.setattr(gitutil, "_exec", lambda argv, **kw: seen.append(
            argv) or subprocess.CompletedProcess(argv, 0, "", ""))
        assert gitutil.is_ancestor(repo, "a" * 64) is True
        assert seen[0][-3:] == ["--is-ancestor", "a" * 64, "HEAD"]

    def test_it_never_fetches_a_missing_commit(self, history, monkeypatch):
        # A blobless clone asks its promisor remote for an object it lacks:
        # a network round trip, from a check that must stay local.
        repo, (c1, _c2, _c3) = history
        seen = {}

        def fake(argv, **kw):
            seen.update(argv=argv, **kw)
            return subprocess.CompletedProcess(argv, 1, "", "")
        monkeypatch.setattr(gitutil, "_exec", fake)
        assert gitutil.is_ancestor(repo, c1) is False
        assert seen["argv"] == ["git", "-C", str(repo), "merge-base",
                                "--is-ancestor", c1, "HEAD"]
        assert seen["env"]["GIT_NO_LAZY_FETCH"] == "1"
        assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0"
        assert seen["cwd"] is None
        assert seen["timeout"] == gitutil.ANCESTRY_TIMEOUT == 60

    def test_a_timeout_is_not_an_answer(self, history, monkeypatch):
        repo, (c1, _c2, _c3) = history

        def slow(argv, **kw):
            raise subprocess.TimeoutExpired(argv, 1)
        monkeypatch.setattr(gitutil, "_exec", slow)
        assert gitutil.is_ancestor(repo, c1) is False

    def test_without_git_it_is_not(self, history, monkeypatch):
        repo, (c1, _c2, _c3) = history
        monkeypatch.setattr(gitutil, "has_git", lambda: False)
        assert gitutil.is_ancestor(repo, c1) is False

    def test_a_shallow_clone_cannot_show_it(self, history, tmp_path):
        # Why `behind_install` reads a shallow clone's "no" as nothing: the
        # depth-1 fetch every GitHub tap takes cuts the history it would walk.
        repo, (c1, _c2, c3) = history
        clone = tmp_path / "clone"
        # A URL: git ignores `--depth` when cloning a plain path.
        subprocess.run(["git", "clone", "-q", "--depth", "1",
                        repo.as_uri(), str(clone)], check=True,
                       capture_output=True)
        _git(clone, "fetch", "-q", "origin", c1)
        assert gitutil.is_shallow(clone)
        assert _git(clone, "rev-parse", "HEAD") == c3
        assert gitutil.is_ancestor(clone, c1) is False


def _tap(history, pin=""):
    """``history``'s repo cloned where boost keeps tap ``t``."""
    repo, _ = history
    tap = registry.Tap(name="t", url=str(repo), pin=pin)
    tap.path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "-q", str(repo), str(tap.path)],
                   check=True, capture_output=True)
    return tap


def _shallow_tap(history, tmp_path, pin=""):
    repo, (c1, _c2, _c3) = history
    tap = registry.Tap(name="t", url=str(repo), pin=pin)
    tap.path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "-q", "--depth", "1",
                    repo.as_uri(), str(tap.path)], check=True,
                   capture_output=True)
    _git(tap.path, "fetch", "-q", "origin", c1)
    return tap


class TestBehindInstall:
    def test_a_row_with_no_commit_is_never_behind(self, sandbox, history,
                                                  monkeypatch):
        # Rows older than the `commit` field: holding them would end prune
        # for every early install, so they are judged as before.
        tap = _tap(history, pin="0" * 40)
        monkeypatch.setattr(gitutil, "is_ancestor", lambda *a, **k:
                            pytest.fail("git was asked about no commit"))
        assert registry.behind_install(tap, "") is False

    def test_a_complete_clone_past_the_commit_is_not(self, sandbox, history):
        _repo, (c1, _c2, _c3) = history
        assert registry.behind_install(_tap(history), c1) is False

    def test_a_complete_clone_before_the_commit_is(self, sandbox, history):
        _repo, (c1, c2, _c3) = history
        tap = _tap(history, pin=c1)
        _git(tap.path, "checkout", "-q", "--detach", c1)
        assert registry.behind_install(tap, c2) is True

    def test_a_complete_clone_decides_without_a_pin(self, sandbox, history):
        _repo, (c1, c2, _c3) = history
        tap = _tap(history)
        _git(tap.path, "checkout", "-q", "--detach", c1)
        assert registry.behind_install(tap, c2) is True

    def test_a_commit_the_clone_does_not_hold_is(self, sandbox, history):
        assert registry.behind_install(_tap(history), "e" * 40) is True

    def test_an_unpinned_shallow_clone_is_not_asked(self, sandbox, history,
                                                    tmp_path, monkeypatch):
        # Its "no" would be the depth-1 cut, not the history: every genuine
        # drop on a GitHub tap would be held. Unpinned, `update` just moved
        # it to upstream's own HEAD, which is the answer prune wants.
        _repo, (c1, _c2, _c3) = history
        tap = _shallow_tap(history, tmp_path)
        monkeypatch.setattr(gitutil, "is_ancestor", lambda *a, **k:
                            pytest.fail("a shallow clone was asked"))
        assert registry.behind_install(tap, c1) is False

    def test_a_pinned_shallow_clone_holds_what_it_cannot_show(
            self, sandbox, history, tmp_path):
        _repo, (c1, _c2, c3) = history
        tap = _shallow_tap(history, tmp_path, pin=c3)
        assert registry.behind_install(tap, c1) is True

    def test_a_pinned_clone_at_the_commit_is_not(self, sandbox, history,
                                                 tmp_path):
        _repo, (_c1, _c2, c3) = history
        tap = _shallow_tap(history, tmp_path, pin=c3)
        assert registry.behind_install(tap, c3) is False


def test_paths_are_sandboxed(sandbox):
    # `_tap` writes under repos_dir(); a real ~/.boost must never be it.
    assert str(paths.repos_dir()).startswith(str(sandbox))
