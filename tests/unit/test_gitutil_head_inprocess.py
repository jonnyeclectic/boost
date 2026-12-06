# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: `gitutil.head_commit` reads a clone's HEAD without forking git.

On a 471-tap install `boost doctor` ran `git rev-parse HEAD` 755 times (once
per tap for the stale-catalog check, again for each of 284 pinned taps),
`boost health` 471 times, and a mistyped skill name 470 times. The layouts a
clone actually has -- a branch, a detached pin, a packed-only ref -- are
answered from `.git/HEAD` plus a loose ref or `packed-refs`; everything else
still goes to `git rev-parse HEAD`.

The two paths are told apart by whether `gitutil.run` was called: the
fallback gives the same answer, so equality with git alone proves nothing.
"""
from __future__ import annotations

import subprocess

import pytest

from boost_cli.core import gitutil

SHA = "0123456789abcdef0123456789abcdef01234567"
FROM_GIT = "answered-by-git"


def _git(cwd, *args):
    return subprocess.run(
        ["git", "-c", "user.email=t@t.test", "-c", "user.name=t",
         "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
        cwd=str(cwd), check=True, capture_output=True, text=True,
    ).stdout.strip()


def _rev(repo):
    """git's own answer for HEAD, "" where it fails -- head_commit's contract."""
    proc = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                          capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _repo(path, *init, commits=1):
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main", *init)
    for i in range(commits):
        _git(path, "commit", "-q", "--allow-empty", "-m", "c%d" % i)
    return path


def _layout(root, head, files=None):
    """A hand-made ``.git`` holding ``HEAD`` and ``files`` ({relpath: text})."""
    git_dir = root / ".git"
    git_dir.mkdir(parents=True)
    (git_dir / "HEAD").write_text(head + "\n", encoding="utf-8")
    for rel, text in (files or {}).items():
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    return root


class _Proc:
    def __init__(self, rc, stdout):
        self.returncode, self.stdout, self.stderr = rc, stdout, ""


@pytest.fixture
def stub_git(monkeypatch):
    """`gitutil.run` answering FROM_GIT: a value only the fallback returns."""
    calls = []

    def run(args, **kw):
        calls.append(list(args))
        return _Proc(0, FROM_GIT + "\n")
    monkeypatch.setattr(gitutil, "run", run)
    return calls


@pytest.fixture
def spy_git(monkeypatch):
    """`gitutil.run` passed through to the real git, with its calls counted."""
    calls = []
    real = gitutil.run

    def run(args, **kw):
        calls.append(list(args))
        return real(args, **kw)
    monkeypatch.setattr(gitutil, "run", run)
    return calls


class TestCommonLayoutsSpawnNothing:
    def test_a_branch_checkout(self, sandbox, tmp_path, stub_git):
        repo = _repo(tmp_path / "r")
        assert (repo / ".git" / "refs" / "heads" / "main").is_file()
        assert gitutil.head_commit(repo) == _rev(repo) != ""
        assert stub_git == []

    def test_a_branch_other_than_main(self, sandbox, tmp_path, stub_git):
        repo = _repo(tmp_path / "r")
        _git(repo, "checkout", "-q", "-b", "feature")
        _git(repo, "commit", "-q", "--allow-empty", "-m", "f")
        want = _rev(repo)
        assert want != _git(repo, "rev-parse", "main")
        assert gitutil.head_commit(repo) == want
        assert stub_git == []

    def test_a_detached_head(self, sandbox, tmp_path, stub_git):
        """What every pinned tap is: 285 of the 471 measured clones."""
        repo = _repo(tmp_path / "r", commits=2)
        first = _git(repo, "rev-parse", "HEAD~1")
        _git(repo, "checkout", "-q", "--detach", first)
        assert (repo / ".git" / "HEAD").read_text(encoding="utf-8").strip() \
            == first
        assert gitutil.head_commit(repo) == first == _rev(repo)
        assert stub_git == []

    def test_a_ref_that_is_only_in_packed_refs(self, sandbox, tmp_path,
                                               stub_git):
        repo = _repo(tmp_path / "r")
        _git(repo, "pack-refs", "--all")
        assert not (repo / ".git" / "refs" / "heads" / "main").exists()
        assert gitutil.head_commit(repo) == _rev(repo) != ""
        assert stub_git == []

    def test_packed_refs_answers_for_the_ref_head_names(self, sandbox,
                                                        tmp_path, stub_git):
        """An annotated tag packs as its own line plus a ``^`` peel line,
        under a ``#`` header: none of them is HEAD's commit."""
        repo = _repo(tmp_path / "r")
        _git(repo, "tag", "-a", "v1", "-m", "v1")
        _git(repo, "pack-refs", "--all")
        packed = (repo / ".git" / "packed-refs").read_text(encoding="utf-8")
        tag_object = _git(repo, "rev-parse", "refs/tags/v1")
        assert packed.startswith("#") and "\n^" in packed
        assert tag_object in packed and tag_object != _rev(repo)
        assert gitutil.head_commit(repo) == _rev(repo)
        assert stub_git == []

    def test_comment_and_peel_lines_never_answer(self, sandbox, tmp_path,
                                                 stub_git):
        repo = _layout(tmp_path / "r", "ref: refs/heads/main", {
            ".git/packed-refs": "# refs/heads/main\n^%s refs/heads/main\n"
                                "%s refs/heads/main\n" % ("e" * 40, SHA)})
        assert gitutil.head_commit(repo) == SHA
        assert stub_git == []

    def test_a_loose_ref_shadows_a_stale_packed_one(self, sandbox, tmp_path,
                                                    stub_git):
        repo = _repo(tmp_path / "r")
        _git(repo, "pack-refs", "--all")
        old = _rev(repo)
        _git(repo, "commit", "-q", "--allow-empty", "-m", "after the pack")
        new = _rev(repo)
        packed = (repo / ".git" / "packed-refs").read_text(encoding="utf-8")
        assert new != old and "%s refs/heads/main" % old in packed
        assert gitutil.head_commit(repo) == new
        assert stub_git == []

    def test_a_moved_head_is_read_again(self, sandbox, tmp_path, stub_git):
        """No memo: `update` reads HEAD on both sides of a fetch, and `boost
        mcp` is one process for a whole session."""
        repo = _repo(tmp_path / "r")
        before = gitutil.head_commit(repo)
        _git(repo, "commit", "-q", "--allow-empty", "-m", "moved")
        after = gitutil.head_commit(repo)
        assert before != after == _rev(repo)
        assert stub_git == []

    def test_no_git_on_path_is_still_a_probe(self, sandbox, tmp_path,
                                             stub_git, monkeypatch):
        """The `has_git` gate stays first: a readable HEAD is not an answer
        on a machine whose doctor's useful line is "git not found"."""
        repo = _repo(tmp_path / "r")
        monkeypatch.setattr(gitutil, "has_git", lambda: False)
        assert gitutil.head_commit(repo) == ""
        assert stub_git == []


class TestEverythingElseAsksGit:
    """Layouts the reader does not own fall through to `git rev-parse HEAD`
    unchanged -- including ones it could have misread had it tried."""

    def _asks_git(self, repo, stub_git):
        assert gitutil.head_commit(repo) == FROM_GIT
        assert stub_git == [["-C", str(repo), "rev-parse", "HEAD"]]

    def test_a_reftable_dir_beside_a_readable_loose_ref(self, sandbox,
                                                        tmp_path, stub_git):
        repo = _layout(tmp_path / "r", "ref: refs/heads/main",
                       {".git/refs/heads/main": SHA + "\n"})
        (repo / ".git" / "reftable").mkdir()
        self._asks_git(repo, stub_git)

    def test_reftables_invalid_head_even_with_a_file_of_that_name(
            self, sandbox, tmp_path, stub_git):
        repo = _layout(tmp_path / "r", "ref: refs/heads/.invalid",
                       {".git/refs/heads/.invalid": SHA + "\n"})
        self._asks_git(repo, stub_git)

    def test_a_ref_that_climbs_out_of_the_git_dir(self, sandbox, tmp_path,
                                                  stub_git):
        repo = _layout(tmp_path / "r", "ref: refs/../../outside",
                       {"outside": SHA + "\n"})
        self._asks_git(repo, stub_git)

    def test_a_ref_with_an_empty_component(self, sandbox, tmp_path,
                                           stub_git):
        repo = _layout(tmp_path / "r", "ref: refs//main",
                       {".git/refs/main": SHA + "\n"})
        self._asks_git(repo, stub_git)

    def test_a_symref_outside_refs(self, sandbox, tmp_path, stub_git):
        repo = _layout(tmp_path / "r", "ref: main", {".git/main": SHA + "\n"})
        self._asks_git(repo, stub_git)

    def test_a_sha256_detached_head(self, sandbox, tmp_path, stub_git):
        self._asks_git(_layout(tmp_path / "r", "a" * 64), stub_git)

    def test_an_uppercase_head(self, sandbox, tmp_path, stub_git):
        self._asks_git(_layout(tmp_path / "r", SHA.upper()), stub_git)

    def test_head_that_is_neither_a_hash_nor_a_ref(self, sandbox, tmp_path,
                                                   stub_git):
        self._asks_git(_layout(tmp_path / "r", "nonsense"), stub_git)

    def test_a_loose_ref_git_could_not_mean_is_not_bypassed_by_packed(
            self, sandbox, tmp_path, stub_git):
        """A loose ref shadows packed-refs, so an unreadable loose value must
        not be replaced by the packed one."""
        repo = _layout(tmp_path / "r", "ref: refs/heads/main", {
            ".git/refs/heads/main": "b" * 64 + "\n",
            ".git/packed-refs": "%s refs/heads/main\n" % SHA})
        self._asks_git(repo, stub_git)

    def test_a_loose_ref_that_is_itself_a_symref(self, sandbox, tmp_path,
                                                 stub_git):
        repo = _layout(tmp_path / "r", "ref: refs/heads/main", {
            ".git/refs/heads/main": "ref: refs/heads/other\n",
            ".git/refs/heads/other": SHA + "\n"})
        self._asks_git(repo, stub_git)

    def test_a_packed_ref_that_is_not_a_hash(self, sandbox, tmp_path,
                                             stub_git):
        repo = _layout(tmp_path / "r", "ref: refs/heads/main",
                       {".git/packed-refs": "xyz refs/heads/main\n"})
        self._asks_git(repo, stub_git)

    def test_a_ref_in_neither_place(self, sandbox, tmp_path, stub_git):
        repo = _layout(tmp_path / "r", "ref: refs/heads/main",
                       {".git/packed-refs": "%s refs/heads/other\n" % SHA})
        self._asks_git(repo, stub_git)

    def test_an_unreadable_head(self, sandbox, tmp_path, stub_git):
        repo = tmp_path / "r"
        (repo / ".git" / "HEAD").mkdir(parents=True)
        self._asks_git(repo, stub_git)

    def test_a_head_that_is_not_text(self, sandbox, tmp_path, stub_git):
        repo = _layout(tmp_path / "r", "")
        (repo / ".git" / "HEAD").write_bytes(b"ref: refs/heads/\xff\xfe\n")
        self._asks_git(repo, stub_git)


class TestFallbackAgreesWithGit:
    """The fallback layouts against the real git, which still answers them."""

    def _via_git(self, repo, spy_git):
        want = _rev(repo)
        assert gitutil.head_commit(repo) == want
        assert spy_git == [["-C", str(repo), "rev-parse", "HEAD"]]
        return want

    def test_a_worktree_whose_git_is_a_file(self, sandbox, tmp_path,
                                            spy_git):
        repo = _repo(tmp_path / "r")
        wt = tmp_path / "wt"
        _git(repo, "worktree", "add", "-q", "--detach", str(wt))
        assert (wt / ".git").is_file()
        assert self._via_git(wt, spy_git) == _rev(repo) != ""

    def test_a_real_reftable_repo(self, sandbox, tmp_path, spy_git):
        try:
            repo = _repo(tmp_path / "r", "--ref-format=reftable")
        except subprocess.CalledProcessError:
            pytest.skip("this git cannot create a reftable repository")
        assert (repo / ".git" / "reftable").is_dir()
        assert self._via_git(repo, spy_git) != ""

    def test_a_real_sha256_repo(self, sandbox, tmp_path, spy_git):
        try:
            repo = _repo(tmp_path / "r", "--object-format=sha256")
        except subprocess.CalledProcessError:
            pytest.skip("this git cannot create a sha256 repository")
        assert len(self._via_git(repo, spy_git)) == 64

    def test_an_unborn_branch(self, sandbox, tmp_path, spy_git):
        repo = _repo(tmp_path / "r", commits=0)
        assert self._via_git(repo, spy_git) == ""

    def test_a_dir_with_no_git(self, sandbox, tmp_path, spy_git):
        """The builtin tap: no `.git`, so git answers as it always did."""
        plain = tmp_path / "plain"
        plain.mkdir()
        self._via_git(plain, spy_git)

    def test_a_subdir_of_a_repo_still_gets_the_parents_head(
            self, sandbox, tmp_path, spy_git):
        """rev-parse walks up from a dir with no `.git`; that is kept."""
        repo = _repo(tmp_path / "r")
        (repo / "sub").mkdir()
        assert self._via_git(repo / "sub", spy_git) == _rev(repo) != ""
