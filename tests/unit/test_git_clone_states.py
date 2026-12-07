# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Tap clones in states git leaves behind: a stale lock, local edits, planted
files, and a subdirectory of a work tree given as a tap.

Each was a silent wrong answer. A killed git's ``index.lock`` made `update`
advise `boost untap` on a healthy tap and doctor say healthy; a modified file
outside the cone made `compact` report success with the file on disk; an
untracked SKILL.md survived every update and installed as if it came from the
tap's commit; and `boost tap <repo>/skills` advised `git init` inside the
user's own repository.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from boost_cli.core import compact as compactplan
from boost_cli.core import gitutil, paths, registry, util
from boost_cli.errors import BoostError

#: `maintenance.auto=false` because `git commit` otherwise spawns a DETACHED
#: `git maintenance run --auto`, which creates and deletes
#: `.git/objects/maintenance.lock` after commit has returned. A `copytree` of
#: the fresh repo then lists that lock and finds it gone by the time it copies
#: it — `shutil.Error: ... maintenance.lock: No such file or directory`.
#: Measured under `pytest -n auto` (git 2.56): TestCommandsNameTheLock errored
#: twice in one run and passed serially, where the race is narrower.
_ID = ["-c", "user.email=t@t", "-c", "user.name=t", "-c", "maintenance.auto=false"]
#: The upstream's `.gitignore`: tracked, unmodified and outside the cone.
_IGNORE = b"*.log\n"
_SYMLINKS = pytest.mark.skipif(sys.platform == "win32",
                               reason="symlinks need privilege on Windows")
_MODE_BITS = pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="mode bits do not hide a directory on Windows or from root")


def _git(repo, *argv):
    return subprocess.run(["git", "-C", str(repo), *argv], check=True,
                          capture_output=True, text=True).stdout


def _upstream(dest: Path) -> Path:
    """A repo with one skill, an out-of-cone asset and an ignore rule."""
    skill = dest / "skills" / "demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: demo\ndescription: d\n---\nbody\n", encoding="utf-8")
    (dest / "assets").mkdir()
    (dest / "assets" / "big.bin").write_bytes(b"x" * 4096)
    (dest / ".gitignore").write_bytes(_IGNORE)
    subprocess.run(["git", "init", "-q", "-b", "main", str(dest)], check=True,
                   capture_output=True)
    _git(dest, "add", "-A")
    _git(dest, *_ID, "commit", "-qm", "init")
    return dest


def _commit(repo: Path, msg: str = "more") -> str:
    readme = repo / "README.md"
    with readme.open("a", encoding="utf-8") as f:
        f.write(msg + "\n")
    _git(repo, "add", "-A")
    _git(repo, *_ID, "commit", "-qm", msg)
    return _git(repo, "rev-parse", "HEAD").strip()


def _plant(clone: Path) -> tuple[Path, Path]:
    evil = clone / "skills" / "evil" / "SKILL.md"
    evil.parent.mkdir(parents=True)
    evil.write_text("---\nname: evil\ndescription: planted\n---\nx\n",
                    encoding="utf-8")
    ignored = clone / "keep.log"
    ignored.write_text("mine\n", encoding="utf-8")
    return evil, ignored


@pytest.fixture()
def owned(sandbox, tmp_path):
    """(upstream, clone) with the clone where boost keeps its taps."""
    up = _upstream(tmp_path / "up")
    clone = paths.repos_dir() / "t"
    clone.parent.mkdir(parents=True, exist_ok=True)
    gitutil.clone_shallow(str(up), clone)
    return up, clone


class TestGitLockPath:
    @pytest.mark.parametrize("lock", [
        "/r/.git/index.lock", "/r/.git/shallow.lock",
        "/r/.git/refs/heads/main.lock", "/r/.git/info/sparse-checkout.lock"])
    def test_names_any_lock_git_could_not_take(self, lock):
        text = "fatal: Unable to create '%s': File exists.\n\nAnother" % lock
        assert gitutil.git_lock_path(text) == lock

    @pytest.mark.parametrize("text", [
        "", "fatal: could not open '/r/.git/index.lock': Permission denied",
        "fatal: Unable to create '/r/.git/index': File exists."])
    def test_names_nothing_otherwise(self, text):
        assert gitutil.git_lock_path(text) is None

    def test_hint_names_the_path_and_never_untap(self):
        assert gitutil.lock_hint("/r/.git/index.lock", gitutil.TAP_CLONE) == (
            "another git process is working in this tap's clone; if none is, "
            "remove /r/.git/index.lock")

    def test_hint_is_neutral_unless_told_it_is_a_tap(self):
        # gitutil.run serves the user's own repo too (`boost onboard --pr`).
        assert gitutil.lock_hint("/r/.git/index.lock") == (
            "another git process is working in this repository; if none is, "
            "remove /r/.git/index.lock")

    def test_run_attaches_the_hint_from_real_git(self, owned):
        _up, clone = owned
        lock = clone / ".git" / "index.lock"
        lock.write_text("", encoding="utf-8")
        with pytest.raises(BoostError) as err:
            gitutil.run(["-C", str(clone), "reset", "--hard", "--quiet"])
        named = gitutil.git_lock_path(err.value.message)
        assert named is not None
        assert Path(named).resolve() == lock.resolve()
        assert err.value.hint == gitutil.lock_hint(named)
        assert "working in this repository;" in err.value.hint

    def test_run_gives_no_hint_for_other_failures(self, tmp_path):
        with pytest.raises(BoostError) as err:
            gitutil.run(["-C", str(tmp_path), "rev-parse", "--verify",
                         "nope^{commit}"])
        assert err.value.hint is None

    def test_sparse_add_does_not_remove_a_lock_it_does_not_own(
            self, monkeypatch, tmp_path):
        repo = tmp_path / "repo"
        (repo / ".git" / "info").mkdir(parents=True)
        sparse_lock = repo / ".git" / "info" / "sparse-checkout.lock"
        sparse_lock.write_text("", encoding="utf-8")
        busy = ("git sparse-checkout failed: fatal: Unable to create "
                "'/x/.git/index.lock': File exists.")
        calls: list = []

        def fake(argv, **_k):
            calls.append(argv)
            raise BoostError(busy)
        monkeypatch.setattr(gitutil, "_sparse_list", lambda r: set())
        monkeypatch.setattr(gitutil, "run", fake)
        with pytest.raises(BoostError) as err:
            gitutil._sparse_add(repo, ["/skills/a/*"], "skills/a")
        assert len(calls) == 1
        assert sparse_lock.exists()
        assert err.value.message == ("could not fetch skills/a from the repo "
                                     "tap: " + busy)
        assert err.value.hint == gitutil.lock_hint("/x/.git/index.lock",
                                                   gitutil.TAP_CLONE)


class TestStaleLocks:
    def test_finds_git_locks_and_skips_boost_s_own(self, tmp_path):
        git = tmp_path / "r" / ".git"
        for rel in ("index.lock", "info/sparse-checkout.lock",
                    "refs/heads/main.lock", "boost-sparse.lock",
                    "objects/ab/x.lock", "index"):
            (git / rel).parent.mkdir(parents=True, exist_ok=True)
            (git / rel).write_text("", encoding="utf-8")
        (git / "dir.lock").mkdir()
        assert gitutil.stale_locks(tmp_path / "r") == sorted([
            git / "index.lock", git / "info" / "sparse-checkout.lock",
            git / "refs" / "heads" / "main.lock"])

    def test_nothing_without_a_git_dir(self, tmp_path):
        (tmp_path / "plain").mkdir()
        assert gitutil.stale_locks(tmp_path / "plain") == []
        (tmp_path / "gitfile").mkdir()
        (tmp_path / "gitfile" / ".git").write_text("gitdir: x\n",
                                                   encoding="utf-8")
        assert gitutil.stale_locks(tmp_path / "gitfile") == []

    def test_a_healthy_clone_has_none(self, owned):
        assert gitutil.stale_locks(owned[1]) == []

    # The walk is os.scandir where it was three Path.glob calls (doctor asks
    # it of every tap). Each test below is an answer the globs gave.
    @staticmethod
    def _git(tmp_path: Path) -> Path:
        git = tmp_path / "r" / ".git"
        for sub in ("info", "refs/heads", "refs/tags"):
            (git / sub).mkdir(parents=True)
        return git

    @staticmethod
    def _touch(path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
        return path

    def test_only_refs_is_walked_below_its_top(self, tmp_path):
        git = self._git(tmp_path)
        deep = self._touch(git / "refs" / "remotes" / "o" / "x" / "deep.lock")
        for rel in ("logs/HEAD.lock", "info/sub/i.lock", "objects/p/x.lock",
                    "modules/m/index.lock"):
            self._touch(git / rel)
        assert gitutil.stale_locks(tmp_path / "r") == [deep]

    def test_any_name_ending_in_lock_counts(self, tmp_path):
        git = self._git(tmp_path)
        want = [self._touch(git / ".lock"),
                self._touch(git / "info" / ".x.lock"),
                self._touch(git / "refs" / ".h" / ".y.lock")]
        for rel in ("lock", "x.locked", "refs/heads/x.lock.bak", "info/xlock"):
            self._touch(git / rel)
        assert gitutil.stale_locks(tmp_path / "r") == sorted(want)

    def test_boost_s_own_sidecars_are_skipped_at_every_level(self, tmp_path):
        git = self._git(tmp_path)
        for rel in ("boost-a.lock", "info/boost-b.lock",
                    "refs/heads/boost-c.lock"):
            self._touch(git / rel)
        # The prefix is matched as written, as `str.startswith` always did.
        loud = self._touch(git / "BOOST-d.lock")
        assert gitutil.stale_locks(tmp_path / "r") == [loud]

    def test_a_directory_named_lock_is_walked_not_reported(self, tmp_path):
        git = self._git(tmp_path)
        (git / "top.lock").mkdir()
        (git / "info" / "info.lock").mkdir()
        inner = self._touch(git / "refs" / "z.lock" / "in.lock")
        assert gitutil.stale_locks(tmp_path / "r") == [inner]

    def test_case_folds_where_path_glob_folded_it(self, tmp_path, monkeypatch):
        git = self._git(tmp_path)
        upper = self._touch(git / "refs" / "heads" / "UPPER.LOCK")
        mixed = self._touch(git / "Mixed.Lock")
        lower = self._touch(git / "info" / "lower.lock")
        monkeypatch.setattr(gitutil, "_GLOB_FOLDS_CASE", False)
        assert gitutil.stale_locks(tmp_path / "r") == [lower]
        monkeypatch.setattr(gitutil, "_GLOB_FOLDS_CASE", True)
        assert gitutil.stale_locks(tmp_path / "r") == sorted([upper, mixed,
                                                              lower])

    def test_case_folds_on_windows_only(self):
        """Path.glob's default: case-insensitive on Windows, sensitive on
        POSIX (macOS included, case-insensitive disk or not)."""
        assert gitutil._GLOB_FOLDS_CASE is (sys.platform == "win32")

    def test_answers_what_the_globs_did(self, tmp_path):
        git = self._git(tmp_path)
        for rel in ("index.lock", "HEAD.lock", "boost-x.lock", "UP.LOCK",
                    "info/sparse-checkout.lock", "info/a/b.lock",
                    "refs/heads/main.lock", "refs/tags/v1.lock",
                    "refs/remotes/origin/HEAD.lock", "refs/z.lock/in.lock",
                    "refs/heads/BOOST-y.lock", "logs/refs/heads/m.lock",
                    "objects/ab/c.lock", "refs/heads/Q.LOCK"):
            self._touch(git / rel)
        (git / "d.lock").mkdir()
        if sys.platform != "win32":
            other = self._touch(tmp_path / "f")
            (git / "refs" / "heads" / "f.lock").symlink_to(other)
            (git / "refs" / "heads" / "gone.lock").symlink_to(tmp_path / "x")
            (git / "refs" / "heads" / "loop.lock").symlink_to("loop.lock")
            self._touch(tmp_path / "far" / "far.lock")
            (git / "refs" / "far").symlink_to(tmp_path / "far")
        found = []
        for where, pattern in ((git, "*.lock"), (git / "info", "*.lock"),
                               (git / "refs", "**/*.lock")):
            found.extend(p for p in where.glob(pattern)
                         if p.is_file() and not p.name.startswith("boost-"))
        assert gitutil.stale_locks(tmp_path / "r") == sorted(found)

    @_SYMLINKS
    def test_a_lock_symlink_loop_is_not_a_crash(self, tmp_path):
        """`DirEntry.is_file` raises ELOOP where `Path.is_file` answered
        False: a self-loop named *.lock ended `boost doctor` with exit 70."""
        git = self._git(tmp_path)
        for where in (git, git / "info", git / "refs" / "heads"):
            (where / "loop.lock").symlink_to("loop.lock")
        assert gitutil.stale_locks(tmp_path / "r") == []

    @_SYMLINKS
    def test_a_lock_symlink_counts_by_what_it_reaches(self, tmp_path):
        git = self._git(tmp_path)
        live = git / "refs" / "heads" / "live.lock"
        live.symlink_to(self._touch(tmp_path / "target"))
        (git / "refs" / "heads" / "dead.lock").symlink_to(tmp_path / "gone")
        (git / "dir.lock").symlink_to(tmp_path)
        assert gitutil.stale_locks(tmp_path / "r") == [live]

    @_SYMLINKS
    def test_a_symlinked_dir_inside_refs_is_not_descended(self, tmp_path):
        git = self._git(tmp_path)
        self._touch(tmp_path / "elsewhere" / "far.lock")
        (git / "refs" / "linked").symlink_to(tmp_path / "elsewhere")
        assert gitutil.stale_locks(tmp_path / "r") == []

    @_SYMLINKS
    def test_a_symlinked_refs_or_info_is_walked(self, tmp_path):
        git = self._git(tmp_path)
        shutil.rmtree(git / "refs")
        shutil.rmtree(git / "info")
        self._touch(tmp_path / "real-refs" / "heads" / "r.lock")
        self._touch(tmp_path / "real-info" / "i.lock")
        (git / "refs").symlink_to(tmp_path / "real-refs")
        (git / "info").symlink_to(tmp_path / "real-info")
        assert gitutil.stale_locks(tmp_path / "r") == sorted([
            git / "refs" / "heads" / "r.lock", git / "info" / "i.lock"])

    @_MODE_BITS
    def test_a_dir_it_cannot_list_is_skipped(self, tmp_path):
        git = self._git(tmp_path)
        shut = git / "refs" / "sub"
        self._touch(shut / "a.lock")
        seen = self._touch(git / "refs" / "heads" / "seen.lock")
        shut.chmod(0)
        try:
            assert gitutil.stale_locks(tmp_path / "r") == [seen]
        finally:
            shut.chmod(0o700)

    @_MODE_BITS
    def test_a_lock_it_cannot_stat_is_not_reported(self, tmp_path):
        """A dir it may list but not search (0o400). `Path.is_file` raised
        EACCES there on 3.12 and 3.13 and answers False on 3.15 (all three
        measured): the walk answers as 3.15 does, and never raises out of
        doctor."""
        git = self._git(tmp_path)
        self._touch(git / "info" / "b.lock")
        self._touch(git / "refs" / "heads" / "c.lock")
        for d in (git / "info", git / "refs" / "heads"):
            d.chmod(0o400)
        try:
            assert gitutil.stale_locks(tmp_path / "r") == []
        finally:
            for d in (git / "info", git / "refs" / "heads"):
                d.chmod(0o700)

    def test_an_entry_it_cannot_type_is_not_descended(self):
        """A filesystem without d_type answers `is_dir` with an lstat, which
        can fail; the glob's walk treated that as not a directory."""
        asked = []

        class Entry:
            def __init__(self, answer):
                self.answer = answer

            def is_dir(self, *, follow_symlinks=True):
                asked.append(follow_symlinks)
                if isinstance(self.answer, Exception):
                    raise self.answer
                return self.answer

        assert gitutil._walkable(Entry(PermissionError(13, "no"))) is False
        assert gitutil._walkable(Entry(True)) is True
        assert gitutil._walkable(Entry(False)) is False
        assert asked == [False, False, False]


#: WindowsPath equality folds case, so a toplevel that differs by case alone
#: already equals the path and the branch that asks `samefile` is never
#: reached there. Ubuntu runs these; they are its mutant killers.
_CASE_BLIND_PATHS = pytest.mark.skipif(
    sys.platform == "win32",
    reason="WindowsPath equality folds case: the case-only branch is never "
           "reached")


class TestOwnedClone:
    def test_a_clone_in_the_repos_dir(self, owned):
        assert gitutil.owned_clone(owned[1]) is True

    def test_not_the_repos_dir_itself(self, owned):
        assert gitutil.owned_clone(paths.repos_dir()) is False

    def test_not_a_clone_elsewhere(self, sandbox, tmp_path):
        up = _upstream(tmp_path / "up")
        assert gitutil.owned_clone(up) is False

    def test_not_a_plain_dir_inside_an_enclosing_repo(self, sandbox):
        # repos_dir inside a repo (a $HOME kept in git): a `.git` there that
        # git does not accept resolves to the enclosing repo's top.
        root = paths.repos_dir()
        root.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", str(root)], check=True,
                       capture_output=True)
        fake = root / "builtin"
        (fake / ".git").mkdir(parents=True)
        assert gitutil.owned_clone(fake) is False
        (root / "plain").mkdir()
        assert gitutil.owned_clone(root / "plain") is False

    @pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
    def test_not_a_symlink_out_of_the_repos_dir(self, sandbox, tmp_path):
        up = _upstream(tmp_path / "up")
        paths.repos_dir().mkdir(parents=True, exist_ok=True)
        link = paths.repos_dir() / "linked"
        link.symlink_to(up, target_is_directory=True)
        assert gitutil.owned_clone(link) is False

    def test_the_clone_spelled_in_another_case(self, owned):
        # `resolve()` keeps the case it is given and git answers in the case
        # on disk, so a configured `Leonxlnx/x` over `repos/leonxlnx__x` was
        # never "owned" and `git clean` never ran on it.
        clone = owned[1]
        variant = clone.parent / clone.name.swapcase()
        if not variant.exists():
            pytest.skip("this filesystem is case-sensitive")
        assert gitutil.owned_clone(variant) is True
        evil, _ = _plant(clone)
        gitutil.pull(variant)
        assert not evil.exists()

    @staticmethod
    def _toplevel(monkeypatch, top: Path, same) -> None:
        """git names ``top`` as the work tree; the filesystem answers ``same``."""
        real_run = gitutil.run

        def fake(argv, **kw):
            if argv[-2:] == ["rev-parse", "--show-toplevel"]:
                return subprocess.CompletedProcess(argv, 0, "%s\n" % top, "")
            return real_run(argv, **kw)
        monkeypatch.setattr(gitutil, "run", fake)
        monkeypatch.setattr(gitutil.os.path, "samefile", same)

    @_CASE_BLIND_PATHS
    @pytest.mark.parametrize("same", [True, False])
    def test_a_case_only_respelling_is_asked_of_the_filesystem(
            self, owned, monkeypatch, same):
        # Runs on any POSIX disk: git's answer differs from the path by case
        # alone. On Windows the paths compare equal and `samefile` is moot.
        real = owned[1].resolve()
        self._toplevel(monkeypatch, real.parent / real.name.swapcase(),
                       lambda a, b: same)
        assert gitutil.owned_clone(owned[1]) is same

    def test_an_enclosing_repo_never_passes_though_every_path_is_one_file(
            self, owned, monkeypatch):
        # A mount reporting st_ino 0 makes `samefile` true for any two paths
        # on it; only a case-only respelling may be asked about at all.
        real = owned[1].resolve()
        self._toplevel(monkeypatch, real.parent, lambda a, b: True)
        assert gitutil.owned_clone(owned[1]) is False

    @_CASE_BLIND_PATHS
    def test_a_filesystem_error_is_not_ownership(self, owned, monkeypatch):
        def gone(a, b):
            raise OSError("vanished")
        real = owned[1].resolve()
        self._toplevel(monkeypatch, real.parent / real.name.swapcase(), gone)
        assert gitutil.owned_clone(owned[1]) is False


class TestUntrackedFilesAreRemoved:
    def test_pull_cleans_untracked_and_keeps_ignored(self, owned):
        _up, clone = owned
        evil, ignored = _plant(clone)
        assert gitutil.pull(clone) == "already up to date"
        assert not evil.exists()
        assert not evil.parent.exists()
        assert ignored.read_text(encoding="utf-8") == "mine\n"
        assert _git(clone, "status", "--porcelain", "--untracked-files=all") \
            == ""

    def test_pull_after_an_upstream_move_does_not_index_it(self, owned):
        from boost_cli.core import catalog
        up, clone = owned
        evil, _ = _plant(clone)
        new = _commit(up)
        assert gitutil.pull(clone).endswith("→ %s" % new[:7])
        assert not evil.exists()
        names = {e["name"] for e in catalog.scan_dir(clone)}
        assert names == {"demo"}

    def test_checkout_commit_cleans_untracked(self, owned):
        up, clone = owned
        sha = _commit(up)
        evil, ignored = _plant(clone)
        gitutil.checkout_commit(clone, sha)
        assert not evil.exists()
        assert ignored.exists()

    def test_a_clone_boost_does_not_own_is_left_alone(self, sandbox, tmp_path):
        up = _upstream(tmp_path / "up")
        clone = tmp_path / "elsewhere"
        gitutil.clone_shallow(str(up), clone)
        evil, _ = _plant(clone)
        gitutil.pull(clone)
        assert evil.exists()


class TestNarrowWithLocalEdits:
    def _dirty(self, clone: Path) -> Path:
        _git(clone, "sparse-checkout", "disable")
        big = clone / "assets" / "big.bin"
        big.write_bytes(b"y" * 8192)
        assert _git(clone, "ls-files", "-m") == "assets/big.bin\n"
        return big

    def test_an_owned_clone_frees_what_the_dry_run_promised(self, owned):
        _up, clone = owned
        big = self._dirty(clone)
        promised = compactplan.plan(clone, []).freight
        assert promised == 8192 + len(_IGNORE)
        gone = big.stat().st_size + (clone / ".gitignore").stat().st_size
        assert gone == promised
        gitutil.narrow(clone)
        assert not big.exists()
        assert not (clone / ".gitignore").exists()
        assert (clone / "skills" / "demo" / "SKILL.md").exists()
        assert compactplan.plan(clone, []).freight == 0

    def test_elsewhere_it_is_not_promised_and_not_reported_as_done(
            self, sandbox, tmp_path):
        up = _upstream(tmp_path / "up")
        clone = tmp_path / "elsewhere"
        gitutil.clone_shallow(str(up), clone)
        big = self._dirty(clone)
        assert compactplan.plan(clone, []).freight == len(_IGNORE)
        with pytest.raises(BoostError) as err:
            gitutil.narrow(clone)
        assert err.value.message == ("git kept 1 locally modified file outside "
                                     "the sparse cone: assets/big.bin")
        assert err.value.hint == (
            "discard the edits (`git -C %s checkout -- .`), then run "
            "`boost compact` again" % util.shell_arg(str(clone)))
        assert big.read_bytes() == b"y" * 8192

    def test_reapply_reads_every_path_git_left(self, monkeypatch, tmp_path):
        stderr = ("warning: The following paths are not up to date and were "
                  "left despite sparse patterns:\n\ta/x.bin\n\tb c/y.bin\n\n"
                  "After fixing the above paths, you may want to run `git "
                  "sparse-checkout reapply`.\n\tnot/a/path\n")
        seen: list = []

        def fake(argv, **_k):
            seen.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", stderr)
        monkeypatch.setattr(gitutil, "run", fake)
        assert gitutil._reapply(tmp_path) == ["a/x.bin", "b c/y.bin"]
        assert seen == [["-c", "core.precomposeunicode=false", "-c",
                         "core.quotepath=false", "-C", str(tmp_path),
                         "sparse-checkout", "reapply"]]

    def test_reapply_with_nothing_left(self, monkeypatch, tmp_path):
        monkeypatch.setattr(gitutil, "run", lambda argv, **_k:
                            subprocess.CompletedProcess(argv, 0, "", None))
        assert gitutil._reapply(tmp_path) == []


class TestTapASubdirectory:
    def test_names_the_repository_and_never_git_init(self, sandbox, tmp_path):
        up = _upstream(tmp_path / "up")
        sub = up / "skills"
        with pytest.raises(BoostError) as err:
            registry.parse_spec(str(sub))
        top = up.resolve()
        assert err.value.message == (
            "%s is inside the git repository at %s; boost taps a whole "
            "repository" % (sub, top))
        assert err.value.hint == (
            "`boost tap %s`, or `boost import %s` to copy just this directory "
            "in without a tap" % (util.shell_arg(str(top)),
                                  util.shell_arg(str(sub))))
        assert "git init" not in err.value.hint

    def test_enclosing_toplevel(self, tmp_path):
        up = _upstream(tmp_path / "up")
        assert gitutil.enclosing_toplevel(up / "skills" / "demo") \
            == up.resolve()
        assert gitutil.enclosing_toplevel(up) is None
        (tmp_path / "plain").mkdir()
        assert gitutil.enclosing_toplevel(tmp_path / "plain") is None


class TestCommandsNameTheLock:
    @pytest.fixture()
    def locked(self, boost, tmp_path):
        up = tmp_path / "lk"
        shutil.copytree(_upstream(tmp_path / "src"), up)
        boost("tap", up)
        clone = registry.get("lk").path
        lock = clone / ".git" / "index.lock"
        lock.write_text("", encoding="utf-8")
        _commit(up)
        return clone, lock

    def test_update_names_the_lock_instead_of_untap(self, boost, locked):
        _clone, lock = locked
        r = boost("update", expect=1)
        named = gitutil.git_lock_path(r.out)
        assert named is not None and Path(named).resolve() == lock.resolve()
        assert "lk: %s" % gitutil.lock_hint(named, gitutil.TAP_CLONE) in r.out
        assert "boost untap" not in r.out
        assert "could not be refreshed" not in r.out

    def test_doctor_flags_it(self, boost, locked):
        _clone, lock = locked
        r = boost("doctor", "--json", expect=None)
        assert r.rc == 1
        issues = [c["message"] for c in json.loads(r.out)["checks"]
                  if c["name"] == "tap" and c["status"] != "ok"]
        assert issues == ["tap lk has a git lock file in its clone — %s"
                          % gitutil.lock_hint(paths.tilde(lock),
                                              gitutil.TAP_CLONE)]

    def test_doctor_is_quiet_once_it_is_gone(self, boost, locked):
        _clone, lock = locked
        lock.unlink()
        r = boost("doctor", "--json", expect=None)
        assert "git lock file" not in r.out

    @_SYMLINKS
    def test_doctor_reports_past_a_lock_symlink_loop(self, boost, locked):
        """Exit 70 ("Too many levels of symbolic links") was the scandir
        walk's answer; the glob's was the report it always printed."""
        clone, lock = locked
        lock.unlink()
        before = boost("doctor", "--json", expect=None)
        (clone / ".git" / "refs" / "heads" / "loop.lock").symlink_to(
            "loop.lock")
        after = boost("doctor", "--json", expect=None)
        assert (after.rc, after.err) == (before.rc, before.err)
        assert json.loads(after.out)["checks"] == json.loads(
            before.out)["checks"]

    def test_compact_prints_the_hint(self, boost, locked):
        _clone, _lock = locked
        r = boost("compact", "lk", expect=1)
        assert "could not compact lk" in r.out
        # narrow's failure comes through gitutil.run, which cannot know
        # the repo is a tap, so it words the repo neutrally.
        assert "another git process is working in this repository" in r.out
