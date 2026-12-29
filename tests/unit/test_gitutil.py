# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: boost_cli/core/gitutil.py — the stdlib git wrapper."""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import time

import pytest

from boost_cli.core import gitutil
from boost_cli.errors import BoostError


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=str(cwd), check=True,
                   capture_output=True, text=True)


def _make_repo(path, author="Test Author"):
    path.mkdir(parents=True)
    _git("init", "-q", cwd=path)
    _git("config", "user.email", "t@test", cwd=path)
    _git("config", "user.name", author, cwd=path)
    (path / "a.txt").write_text("one\n", encoding="utf-8")
    _git("add", "-A", cwd=path)
    _git("commit", "-qm", "add a", cwd=path)
    return path


class FakeProc:
    def __init__(self, rc=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = rc, stdout, stderr


def _record_run(monkeypatch, stdout=""):
    """Replace gitutil.run with a recorder returning a fixed FakeProc.

    Returns the list of (args, kwargs) tuples every call appends to, so a test
    can assert the exact git argv the wrapper builds — independent of the host
    filesystem's case sensitivity (which lets HEAD/head, .git/.GIT survive on
    a real repo).
    """
    calls = []

    def rec(args, **kw):
        calls.append((args, kw))
        return FakeProc(rc=0, stdout=stdout)
    monkeypatch.setattr("boost_cli.core.gitutil.run", rec)
    return calls


class TestIgnored:
    def test_names_the_ignored_paths_only_in_the_order_asked(self, tmp_path):
        repo = _make_repo(tmp_path / "r")
        (repo / ".gitignore").write_text("skip/\n*.log\n", encoding="utf-8")
        assert gitutil.ignored(repo, ["b.log", "keep.md", "skip/a.json"]) == [
            "b.log", "skip/a.json"]

    def test_empty_when_no_rule_matches(self, tmp_path):
        repo = _make_repo(tmp_path / "r")
        assert gitutil.ignored(repo, ["keep.md"]) == []

    def test_empty_for_no_paths_without_asking_git(self, tmp_path,
                                                   monkeypatch):
        # `git check-ignore` with no path is an error, not "none".
        calls = _record_run(monkeypatch)
        assert gitutil.ignored(tmp_path, []) == []
        assert calls == []

    def test_a_tracked_file_is_not_ignored(self, tmp_path):
        # `git add` takes it whatever the rules say.
        repo = _make_repo(tmp_path / "r")
        (repo / ".gitignore").write_text("a.txt\n", encoding="utf-8")
        assert gitutil.ignored(repo, ["a.txt"]) == []

    def test_a_failure_is_not_an_answer(self, tmp_path):
        assert gitutil.ignored(tmp_path, ["a.txt"]) == []


class TestPushRemote:
    B = "boost/x"

    def _repo(self, tmp_path, *remotes, **config):
        repo = _make_repo(tmp_path / "r")
        _git("checkout", "-q", "-b", "trunk", cwd=repo)
        for name in remotes:
            _git("remote", "add", name, str(tmp_path / name), cwd=repo)
        for key, value in config.get("config", {}).items():
            _git("config", key, value, cwd=repo)
        return repo

    def test_no_remote(self, tmp_path):
        assert gitutil.push_remote(self._repo(tmp_path), self.B) == ("", [])

    def test_the_only_remote_whatever_its_name(self, tmp_path):
        repo = self._repo(tmp_path, "upstream")
        assert gitutil.push_remote(repo, self.B) == ("upstream", ["upstream"])

    def test_several_and_nothing_configured_is_no_answer(self, tmp_path):
        repo = self._repo(tmp_path, "origin", "fork")
        assert gitutil.push_remote(repo, self.B) == ("", ["fork", "origin"])

    def test_the_order_configuration_is_read_in(self, tmp_path):
        # Each later key outranks every one before it, as for `git push`.
        repo = self._repo(tmp_path, "a", "b", "c", "d", "e")
        for key, remote in (("branch.trunk.remote", "a"),
                            ("branch.boost/x.remote", "b"),
                            ("remote.pushDefault", "c"),
                            ("branch.trunk.pushRemote", "d"),
                            ("branch.boost/x.pushRemote", "e")):
            _git("config", key, remote, cwd=repo)
            assert gitutil.push_remote(repo, self.B)[0] == remote, key

    def test_a_branch_tracking_a_local_one_names_no_remote(self, tmp_path):
        repo = self._repo(tmp_path, "origin", "fork",
                          config={"branch.trunk.remote": "."})
        assert gitutil.push_remote(repo, self.B)[0] == ""

    def test_a_configured_name_that_is_no_remote_is_not_replaced(
            self, tmp_path):
        # The user said where pushes go. Going elsewhere would be a guess.
        repo = self._repo(tmp_path, "origin",
                          config={"remote.pushDefault": "gone"})
        # Returned as configured, so the caller can say what it read.
        assert gitutil.push_remote(repo, self.B) == ("gone", ["origin"])


class TestUnpushed:
    def _commit(self, repo, subject):
        _git("commit", "-q", "--allow-empty", "-m", subject, cwd=repo)

    def _clone(self, tmp_path, *remotes):
        repo = _make_repo(tmp_path / "r")
        for name in remotes:
            _git("init", "-q", "--bare", str(tmp_path / name), cwd=repo)
            _git("remote", "add", name, str(tmp_path / name), cwd=repo)
        return repo

    def _subjects(self, repo):
        lines = gitutil.unpushed(repo)
        assert all(re.fullmatch(r"[0-9a-f]{7,40} .+", ln) for ln in lines)
        return [ln.split(" ", 1)[1] for ln in lines]

    def test_newest_first_and_only_what_no_remote_holds(self, tmp_path):
        repo = self._clone(tmp_path, "origin")
        _git("push", "-q", "origin", "HEAD", cwd=repo)
        assert gitutil.unpushed(repo) == []
        self._commit(repo, "one")
        self._commit(repo, "two words")
        assert self._subjects(repo) == ["two words", "one"]

    def test_a_commit_on_any_remote_is_not_private(self, tmp_path):
        repo = self._clone(tmp_path, "fork", "upstream")
        self._commit(repo, "from upstream")
        _git("push", "-q", "upstream", "HEAD", cwd=repo)
        assert gitutil.unpushed(repo) == []

    def test_never_fetched_counts_everything(self, tmp_path):
        repo = self._clone(tmp_path, "origin")
        assert len(gitutil.unpushed(repo)) == 1

    def test_no_commit_yet_is_none(self, tmp_path):
        _git("init", "-q", str(tmp_path / "new"), cwd=tmp_path)
        assert gitutil.unpushed(tmp_path / "new") == []

    def test_another_branch_than_the_one_checked_out(self, tmp_path):
        repo = self._clone(tmp_path, "origin")
        _git("push", "-q", "origin", "HEAD", cwd=repo)
        _git("checkout", "-q", "-b", "side", cwd=repo)
        self._commit(repo, "on side")
        _git("checkout", "-q", "-", cwd=repo)
        assert gitutil.unpushed(repo) == []
        assert [ln.split(" ", 1)[1] for ln in gitutil.unpushed(
            repo, "refs/heads/side")] == ["on side"]
        assert gitutil.unpushed(repo, "refs/heads/none") == []

    def test_a_git_that_cannot_list_them_is_an_error(self, tmp_path,
                                                     monkeypatch):
        # An empty list here would publish the commits without a word.
        repo = self._clone(tmp_path, "origin")
        real = gitutil.run
        monkeypatch.setattr(
            gitutil, "run", lambda args, **kw: real(
                ["-C", str(repo), "log", "no-such-rev"]
                if "log" in args else args, **kw))
        with pytest.raises(BoostError):
            gitutil.unpushed(repo)


class TestOwnCommits:
    B = "boost/x"

    def _commit(self, repo, subject, *names):
        for name in names:
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            with (repo / name).open("a", encoding="utf-8") as fh:
                fh.write("x\n")
        _git("add", "-A", cwd=repo)
        _git("commit", "-q", "--allow-empty", "-m", subject, cwd=repo)
        return _git_out("rev-parse", "HEAD", cwd=repo)

    def _own(self, repo):
        return gitutil.own_commits(repo, self.B, "add [it]", ["f", "d/g"])

    def _repo(self, tmp_path):
        repo = _make_repo(tmp_path / "r")
        _git("init", "-q", "--bare", str(tmp_path / "o"), cwd=repo)
        _git("remote", "add", "o", str(tmp_path / "o"), cwd=repo)
        _git("push", "-q", "o", "HEAD:refs/heads/trunk", cwd=repo)
        _git("checkout", "-q", "-b", self.B, cwd=repo)
        return repo

    def test_exact_subject_and_only_the_named_paths(self, tmp_path):
        repo = self._repo(tmp_path)
        one = self._commit(repo, "add [it]", "f")
        self._commit(repo, "add [it]", "f", "secret")   # amended into
        self._commit(repo, "add [it]")                  # touches nothing
        self._commit(repo, "add [it] again", "f")
        self._commit(repo, "mine", "d/g")
        _git("mv", "secret", "d/g2", cwd=repo)
        self._commit(repo, "add [it]")
        two = self._commit(repo, "add [it]\n\na body", "f", "d/g")
        _git("checkout", "-q", "-", cwd=repo)           # read from beside it
        assert self._own(repo) == [two, one]

    def test_pushed_is_not_landed_but_on_another_branch_is(self, tmp_path):
        repo = self._repo(tmp_path)
        one = self._commit(repo, "add [it]", "f")
        _git("push", "-q", "o", self.B, cwd=repo)
        assert self._own(repo) == [one]
        _git("push", "-q", "o", self.B + ":refs/heads/trunk", cwd=repo)
        assert self._own(repo) == []


class TestCheckedOutAt:
    def test_names_the_work_tree_that_holds_the_branch(self, tmp_path):
        repo = _make_repo(tmp_path / "r")
        _git("branch", "a/b", cwd=repo)
        assert gitutil.checked_out_at(repo, "a/b") == ""
        assert gitutil.checked_out_at(repo, "none") == ""
        _git("worktree", "add", "-q", str(tmp_path / "w"), "a/b", cwd=repo)
        assert (tmp_path / "w").samefile(gitutil.checked_out_at(repo, "a/b"))

    def test_a_git_that_cannot_say_answers_empty(self, tmp_path):
        assert gitutil.checked_out_at(tmp_path, "a/b") == ""


class TestPushBranch:
    def test_pushes_one_branch_unforced_and_tracks_it(self, tmp_path,
                                                      monkeypatch):
        calls = _record_run(monkeypatch)
        gitutil.push_branch(tmp_path, "origin", "boost/x")
        assert calls == [([
            "-C", str(tmp_path), "push", "--no-follow-tags",
            "--recurse-submodules=no", "-u", "origin",
            "refs/heads/boost/x:refs/heads/boost/x"], {})]


class TestHasGitAndRun:
    def test_has_git_true_on_real_path(self):
        assert gitutil.has_git() is True

    def test_has_git_false_when_missing(self, monkeypatch):
        monkeypatch.setattr("boost_cli.core.gitutil.shutil.which", lambda n: None)
        assert gitutil.has_git() is False

    def test_run_missing_git_raises_with_brew_hint(self, monkeypatch):
        monkeypatch.setattr("boost_cli.core.gitutil.shutil.which", lambda n: None)
        with pytest.raises(BoostError) as ei:
            gitutil.run(["status"])
        assert ei.value.message == "git is required but was not found on PATH"
        assert "brew install git" in ei.value.hint

    def test_run_happy(self):
        proc = gitutil.run(["--version"])
        assert proc.returncode == 0
        assert proc.stdout.startswith("git version")

    def test_run_check_failure_raises_with_stderr_tail(self, tmp_path):
        with pytest.raises(BoostError) as ei:
            gitutil.run(["rev-parse", "HEAD"], cwd=tmp_path)
        assert ei.value.message.startswith("git rev-parse failed:")
        assert "not a git repository" in ei.value.message.lower()

    def test_run_check_failure_unknown_error(self, monkeypatch):
        monkeypatch.setattr("boost_cli.core.gitutil._exec",
                            lambda *a, **k: FakeProc(rc=1))
        with pytest.raises(BoostError) as ei:
            gitutil.run(["status"])
        assert ei.value.message == "git status failed: unknown error"

    def test_run_check_false_returns_proc(self, tmp_path):
        proc = gitutil.run(["rev-parse", "HEAD"], cwd=tmp_path, check=False)
        assert proc.returncode != 0

    def test_run_timeout_raises(self, monkeypatch):
        def boom(*a, **k):
            raise subprocess.TimeoutExpired(cmd="git", timeout=7)
        monkeypatch.setattr("boost_cli.core.gitutil._exec", boom)
        with pytest.raises(BoostError) as ei:
            gitutil.run(["fetch"], timeout=7)
        assert ei.value.message == "git fetch timed out after 7s"

    def test_a_timeout_is_told_apart_from_a_failure(self, monkeypatch):
        """Only a killed git can leave its lock behind, and a failure's own
        text can say "timed out after" (curl's connect timeout does), so the
        caller needs the kind, not the wording."""
        def boom(*a, **k):
            raise subprocess.TimeoutExpired(cmd="git", timeout=7)
        monkeypatch.setattr("boost_cli.core.gitutil._exec", boom)
        with pytest.raises(gitutil.GitTimeout):
            gitutil.run(["fetch"], timeout=7)
        monkeypatch.setattr(
            "boost_cli.core.gitutil._exec",
            lambda *a, **k: FakeProc(rc=128, stderr=(
                "fatal: unable to access 'https://x/': Connection timed out "
                "after 300001 milliseconds")))
        with pytest.raises(BoostError) as ei:
            gitutil.run(["fetch"])
        assert not isinstance(ei.value, gitutil.GitTimeout)

    def test_has_git_queries_the_git_binary_by_name(self, monkeypatch):
        seen = []
        monkeypatch.setattr("boost_cli.core.gitutil.shutil.which",
                            lambda name: seen.append(name) or "/usr/bin/git")
        gitutil.has_git()
        assert seen == ["git"]     # exact binary name, not "GIT"

    def test_run_invokes_git_binary_with_default_timeout(self, monkeypatch):
        calls = []

        def rec(argv, **kw):
            calls.append((argv, kw))
            return FakeProc(rc=0, stdout="ok")
        monkeypatch.setattr("boost_cli.core.gitutil._exec", rec)
        gitutil.run(["status", "-s"], cwd=None)
        (argv, kw), = calls
        assert argv == ["git", "status", "-s"]     # literal "git", args appended
        assert kw["timeout"] == 300                 # default timeout forwarded
        assert kw["cwd"] is None

    def test_timeout_names_the_subcommand_not_a_global_flag(self, monkeypatch):
        """Every repo-scoped call starts `-C <path>`, so the timeout read
        `git -C timed out after 120s` — a flag named as the command."""
        def boom(*a, **k):
            raise subprocess.TimeoutExpired(cmd="git", timeout=7)
        monkeypatch.setattr("boost_cli.core.gitutil._exec", boom)
        for argv, want in (
                (["-C", "/some/repo", "fetch", "origin"],
                 "git fetch timed out after 7s"),
                (["-c", "k=v", "-C", "/r", "pull"], "git pull timed out after 7s"),
                (["--version"], "git timed out after 7s")):
            with pytest.raises(BoostError) as ei:
                gitutil.run(argv, timeout=7)
            assert ei.value.message == want


class TestExecKillsTheTree:
    """A timeout must take git's helpers with it, not only git."""

    def test_popen_gets_its_own_session_and_pipes(self, monkeypatch):
        seen = {}

        class P:
            pid, returncode = 4242, 0

            def __init__(self, argv, **kw):
                seen["argv"], seen["kw"] = argv, kw

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def communicate(self, timeout=None):
                seen["timeout"] = timeout
                return "out", "err"
        monkeypatch.setattr(gitutil.subprocess, "Popen", P)
        proc = gitutil._exec(["git", "status"], cwd="/w", timeout=9,
                             env={"A": "1"})
        assert (proc.args, proc.returncode, proc.stdout, proc.stderr) == (
            ["git", "status"], 0, "out", "err")
        kw = seen["kw"]
        assert kw["cwd"] == "/w" and kw["env"] == {"A": "1"}
        assert kw["text"] is True
        assert kw["stdout"] is subprocess.PIPE
        assert kw["stderr"] is subprocess.PIPE
        assert seen["timeout"] == 9
        assert ("start_new_session" in kw) is (sys.platform != "win32")

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
    def test_timeout_kills_grandchildren(self, tmp_path):
        pidfile = tmp_path / "pid"
        with pytest.raises(subprocess.TimeoutExpired):
            gitutil._exec(["sh", "-c", 'sleep 60 & echo $! > "$1"; wait',
                           "sh", str(pidfile)],
                          cwd=None, timeout=1, env=dict(os.environ))
        pid = int(pidfile.read_text(encoding="utf-8"))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        os.kill(pid, signal.SIGKILL)
        pytest.fail("the grandchild outlived its timed-out parent")

    def test_kill_tree_on_windows_uses_taskkill_then_kill(self, monkeypatch):
        calls = []
        monkeypatch.setattr(gitutil.sys, "platform", "win32")
        monkeypatch.setattr(gitutil.subprocess, "run",
                            lambda argv, **kw: calls.append(argv))

        class P:
            pid = 77

            def kill(self):
                calls.append("kill")

            def communicate(self, timeout=None):
                calls.append(("communicate", timeout))
                return "", ""
        gitutil._kill_tree(P())
        assert calls == [["taskkill", "/F", "/T", "/PID", "77"], "kill",
                         ("communicate", 5)]

    @pytest.mark.parametrize("exc", [FileNotFoundError("taskkill"),
                                     subprocess.TimeoutExpired("taskkill", 10)])
    def test_kill_tree_on_windows_survives_a_failing_taskkill(self, monkeypatch,
                                                              exc):
        calls = []
        monkeypatch.setattr(gitutil.sys, "platform", "win32")

        def run(argv, **kw):
            calls.append(kw.get("timeout"))
            raise exc
        monkeypatch.setattr(gitutil.subprocess, "run", run)

        class P:
            pid = 76

            def kill(self):
                calls.append("kill")

            def communicate(self, timeout=None):
                return "", ""
        gitutil._kill_tree(P())
        assert calls == [10, "kill"]

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
    def test_kill_tree_on_posix_kills_the_group(self, monkeypatch):
        calls = []
        monkeypatch.setattr(gitutil.os, "killpg",
                            lambda pid, sig: calls.append((pid, sig)))

        class P:
            pid = 78

            def communicate(self, timeout=None):
                calls.append(("communicate", timeout))
                return "", ""
        gitutil._kill_tree(P())
        assert calls == [(78, signal.SIGKILL), ("communicate", 5)]

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
    def test_kill_tree_tolerates_a_group_already_gone(self, monkeypatch):
        def gone(pid, sig):
            raise ProcessLookupError(pid)
        monkeypatch.setattr(gitutil.os, "killpg", gone)

        class P:
            pid = 79

            def communicate(self, timeout=None):
                raise subprocess.TimeoutExpired("git", timeout)
        gitutil._kill_tree(P())     # neither error escapes

    def test_run_disables_terminal_credential_prompt(self, monkeypatch):
        # Without GIT_TERMINAL_PROMPT=0, a clone/fetch against a deleted or
        # private repo blocks on "Username for 'https://github.com':" (or
        # dies as "Device not configured" with no tty) instead of failing.
        seen = {}

        def rec(argv, **kw):
            seen.update(kw.get("env") or {})
            return FakeProc(rc=0, stdout="ok")
        monkeypatch.setattr("boost_cli.core.gitutil._exec", rec)
        gitutil.run(["status"])
        assert seen["GIT_TERMINAL_PROMPT"] == "0"
        assert seen["GIT_LFS_SKIP_SMUDGE"] == "1"

    def test_run_failure_prefers_stdout_when_stderr_empty(self, monkeypatch):
        # stderr empty, stdout carries the real error -> it must reach the message
        monkeypatch.setattr("boost_cli.core.gitutil._exec",
                            lambda *a, **k: FakeProc(rc=1, stdout="fatal: bad object\n"))
        with pytest.raises(BoostError) as ei:
            gitutil.run(["cat-file", "-p", "deadbeef"])
        assert ei.value.message == "git cat-file failed: fatal: bad object"

    def test_failure_names_the_subcommand_not_a_global_flag(self, monkeypatch):
        """Most calls here are repo-scoped (`-C <path> …`), and taking args[0]
        reported every one of them as `git -C failed` — a flag, not a command."""
        monkeypatch.setattr("boost_cli.core.gitutil._exec",
                            lambda *a, **k: FakeProc(rc=1, stdout="fatal: nope\n"))
        with pytest.raises(BoostError) as ei:
            gitutil.run(["-C", "/some/repo", "fetch", "--depth", "1", "origin"])
        assert ei.value.message == "git fetch failed: fatal: nope"

    def test_failure_skips_dash_c_config_pairs_too(self, monkeypatch):
        monkeypatch.setattr("boost_cli.core.gitutil._exec",
                            lambda *a, **k: FakeProc(rc=1, stdout="fatal: nope\n"))
        with pytest.raises(BoostError) as ei:
            gitutil.run(["-c", "user.name=x", "commit", "-m", "y"])
        assert ei.value.message == "git commit failed: fatal: nope"

    def test_failure_on_an_all_flag_argv_still_says_git(self, monkeypatch):
        monkeypatch.setattr("boost_cli.core.gitutil._exec",
                            lambda *a, **k: FakeProc(rc=1, stdout="fatal: nope\n"))
        with pytest.raises(BoostError) as ei:
            gitutil.run(["--version"])
        assert ei.value.message == "git failed: fatal: nope"


class TestCloneAndInspect:
    def test_clone_shallow_and_head_commit(self, tmp_path, fixture_tap_src):
        dest = tmp_path / "deep" / "nested" / "clone"   # parent auto-created
        gitutil.clone_shallow(str(fixture_tap_src), dest)
        assert (dest / "skills" / "brainstorming" / "SKILL.md").is_file()
        assert gitutil.is_repo(dest) is True
        head = gitutil.head_commit(dest)
        assert re.fullmatch(r"[0-9a-f]{40}", head)
        assert gitutil.remote_url(dest) == str(fixture_tap_src)

    def test_is_repo_false_on_plain_dir(self, tmp_path):
        assert gitutil.is_repo(tmp_path) is False

    def test_is_repo_root_accepts_a_worktree_and_a_bare_repo(self, tmp_path):
        work = _make_repo(tmp_path / "work")
        bare = tmp_path / "remote.git"
        _git("clone", "-q", "--bare", str(work), str(bare), cwd=tmp_path)
        assert gitutil.is_repo(bare) is False      # no `.git` entry
        assert gitutil.is_repo_root(work) is True
        assert gitutil.is_repo_root(bare) is True

    def test_is_repo_root_refuses_a_repo_subdir_and_a_plain_dir(self, tmp_path):
        """rev-parse answers for a subdirectory with its parent's git dir;
        neither that subdirectory nor a bare repo's `objects/` is a repo."""
        work = _make_repo(tmp_path / "work")
        (work / "sub").mkdir()
        bare = tmp_path / "remote.git"
        _git("clone", "-q", "--bare", str(work), str(bare), cwd=tmp_path)
        plain = tmp_path / "plain"
        plain.mkdir()
        assert gitutil.is_repo_root(work / "sub") is False
        assert gitutil.is_repo_root(bare / "objects") is False
        assert gitutil.is_repo_root(plain) is False

    def test_head_commit_empty_on_non_repo(self, tmp_path):
        assert gitutil.head_commit(tmp_path) == ""

    def test_head_commit_is_a_probe_without_git(self, tmp_path, monkeypatch):
        """No git on PATH answers "", rather than raising "git is required"
        out of `boost doctor` before its verdict."""
        monkeypatch.setattr(gitutil, "has_git", lambda: False)
        monkeypatch.setattr(gitutil, "_exec",
                            lambda *a, **k: pytest.fail("git was run"))
        assert gitutil.head_commit(tmp_path) == ""

    def test_timed_out_clone_leaves_no_half_clone(self, tmp_path, monkeypatch):
        dest = tmp_path / "repos" / "o__slow"

        def stall(argv, **kw):
            (dest / ".git").mkdir(parents=True)
            raise subprocess.TimeoutExpired(cmd="git", timeout=600)
        monkeypatch.setattr(gitutil, "has_git", lambda: True)
        monkeypatch.setattr(gitutil, "_exec", stall)
        with pytest.raises(BoostError) as ei:
            gitutil.clone_shallow("https://example.test/o/slow.git", dest)
        assert ei.value.message == "git clone timed out after 600s"
        assert not dest.exists()
        assert dest.parent.is_dir()      # only what the clone made goes

    def test_failed_clone_keeps_a_dir_that_was_already_there(self, tmp_path,
                                                             monkeypatch):
        dest = tmp_path / "mine"
        (dest / "keep.txt").parent.mkdir()
        (dest / "keep.txt").write_text("x", encoding="utf-8")
        monkeypatch.setattr(gitutil, "has_git", lambda: True)
        monkeypatch.setattr(gitutil, "_exec", lambda argv, **kw: FakeProc(
            rc=128, stderr="fatal: unable to access: timed out\n"))
        with pytest.raises(BoostError):
            gitutil.clone_shallow("https://example.test/o/r.git", dest)
        assert (dest / "keep.txt").read_text(encoding="utf-8") == "x"

    def test_remote_url_empty_on_non_repo(self, tmp_path):
        assert gitutil.remote_url(tmp_path) == ""

    def test_clone_shallow_issues_exact_argv(self, tmp_path, monkeypatch):
        calls = _record_run(monkeypatch)
        gitutil.clone_shallow("git@example:x.git", tmp_path / "d", sparse=False)
        # The clone, then the check that it holds a commit at all.
        (args, kw), (verify, _) = calls
        assert verify == ["-C", str(tmp_path / "d"), "rev-parse", "--verify", "--quiet", "HEAD"]
        assert args == ["clone", "--depth", "1", "--quiet",
                        "-c", "core.autocrlf=false", "-c", "core.eol=lf", "--",
                        "git@example:x.git", str(tmp_path / "d")]
        assert kw.get("timeout") == 600     # long clone timeout, not the 300 default

    def test_sparse_clone_issues_exact_argv(self, tmp_path, monkeypatch):
        """The default: same flags plus the blobless/sparse pair, then the cone."""
        calls = _record_run(monkeypatch)
        gitutil.clone_shallow("git@example:x.git", tmp_path / "d")
        (clone_args, kw), (cone_args, _), (verify, _) = calls
        assert verify == ["-C", str(tmp_path / "d"), "rev-parse", "--verify", "--quiet", "HEAD"]
        assert clone_args == ["clone", "--depth", "1", "--quiet",
                              "-c", "core.autocrlf=false", "-c", "core.eol=lf",
                              "--filter=blob:none", "--sparse", "--",
                              "git@example:x.git", str(tmp_path / "d")]
        assert kw.get("timeout") == 600
        assert cone_args == ["-c", "core.precomposeunicode=false", "-C",
                             str(tmp_path / "d"), "sparse-checkout", "set",
                             "--no-cone", *gitutil.SPARSE_PATTERNS]

    def test_clone_shallow_puts_end_of_options_before_url(self, tmp_path,
                                                          monkeypatch):
        # a URL beginning with `-` must be a positional, never a git flag
        calls = _record_run(monkeypatch)
        gitutil.clone_shallow("--upload-pack=evil", tmp_path / "d")
        args, _kw = calls[0]
        assert "--" in args and args.index("--") < args.index("--upload-pack=evil")

    @pytest.mark.parametrize("bad", [
        "ext::sh -c evil", "file::/etc/passwd", "fd::7",
        "EXT::sh -c evil",           # case-insensitive
        "  ext::sh -c evil",         # leading whitespace stripped first
    ])
    def test_clone_shallow_rejects_unsafe_transports(self, tmp_path, monkeypatch,
                                                     bad):
        calls = _record_run(monkeypatch)
        with pytest.raises(BoostError) as ei:
            gitutil.clone_shallow(bad, tmp_path / "d")
        assert "unsafe git transport" in ei.value.message
        assert calls == []           # git is never invoked for a rejected URL

    def test_clone_shallow_allows_ordinary_https(self, tmp_path, monkeypatch):
        calls = _record_run(monkeypatch)
        gitutil.clone_shallow("https://github.com/o/r", tmp_path / "d")
        # a normal remote clones, not rejected: the clone, its sparse cone,
        # then the check that it holds a commit
        assert len(calls) == 3
        assert calls[0][0][0] == "clone"
        assert "sparse-checkout" in calls[1][0]

    def test_head_commit_argv_is_rev_parse_head(self, tmp_path, monkeypatch):
        calls = _record_run(monkeypatch, stdout="c0ffee\n")
        assert gitutil.head_commit(tmp_path / "r") == "c0ffee"
        (args, kw), = calls
        assert args == ["-C", str(tmp_path / "r"), "rev-parse", "HEAD"]
        assert kw.get("check") is False     # non-fatal: empty string on failure

    def test_remote_url_argv_is_remote_get_url_origin(self, tmp_path, monkeypatch):
        calls = _record_run(monkeypatch, stdout="https://x/y\n")
        assert gitutil.remote_url(tmp_path / "r") == "https://x/y"
        (args, kw), = calls
        assert args == ["-C", str(tmp_path / "r"), "remote", "get-url", "origin"]
        assert kw.get("check") is False


class TestPull:
    def test_pull_already_up_to_date(self, tmp_path):
        origin = _make_repo(tmp_path / "origin")
        clone = tmp_path / "clone"
        gitutil.clone_shallow(str(origin), clone)
        assert gitutil.pull(clone) == "already up to date"

    def test_pull_new_commit_reports_shas(self, tmp_path):
        origin = _make_repo(tmp_path / "origin")
        clone = tmp_path / "clone"
        gitutil.clone_shallow(str(origin), clone)
        before = gitutil.head_commit(clone)
        (origin / "b.txt").write_text("two\n", encoding="utf-8")
        _git("add", "-A", cwd=origin)
        _git("commit", "-qm", "add b", cwd=origin)

        summary = gitutil.pull(clone)
        after = gitutil.head_commit(clone)
        assert re.fullmatch(r"[0-9a-f]{7} → [0-9a-f]{7}", summary)
        assert summary == "%s → %s" % (before[:7], after[:7])
        assert after == gitutil.head_commit(origin)
        assert after != before

    def test_pull_issues_reset_sequence_and_falls_back_to_fetch_head(
            self, tmp_path, monkeypatch):
        # Drive pull() through a recorder so the exact git argv is asserted.
        # origin/HEAD resolves to the SAME sha as HEAD, which forces the
        # FETCH_HEAD fallback; the clone is then reset to that resolved sha.
        shas = iter(["a" * 40, "a" * 40, "b" * 40, "b" * 40])
        calls = []

        def rec(args, **kw):
            calls.append((args, kw))
            out = next(shas) + "\n" if "rev-parse" in args else ""
            return FakeProc(rc=0, stdout=out)
        monkeypatch.setattr("boost_cli.core.gitutil.run", rec)

        repo = tmp_path / "clone"
        (repo / ".git").mkdir(parents=True)
        (repo / ".git" / "shallow").write_text("a" * 40 + "\n", encoding="utf-8")
        summary = gitutil.pull(repo)
        assert summary == "aaaaaaa → bbbbbbb"

        argvs = [a for a, _ in calls]
        # every subcommand targets the given repo, never str(None)
        assert all(a[1] == str(repo) for a in argvs)
        assert ["-C", str(repo), "fetch", "--depth", "1", "--quiet", "origin"] in argvs
        assert ["-C", str(repo), "rev-parse", "--verify", "--quiet",
                "origin/HEAD^{commit}"] in argvs
        # fallback fired: FETCH_HEAD resolved, and the reset names its sha
        assert ["-C", str(repo), "rev-parse", "--verify", "--quiet",
                "FETCH_HEAD^{commit}"] in argvs
        resets = [a for a in argvs if "reset" in a]
        assert resets == [["-C", str(repo), "reset", "--hard", "--quiet",
                           "b" * 40]]

    def test_pull_keeps_a_complete_clone_complete(self, tmp_path, monkeypatch):
        calls = _record_run(monkeypatch, stdout="a" * 40 + "\n")
        gitutil.pull(tmp_path / "clone")
        assert ["-C", str(tmp_path / "clone"), "fetch", "--quiet", "origin"] in [
            a for a, _ in calls]

    def test_pull_skips_fallback_when_origin_head_moves(self, tmp_path, monkeypatch):
        # When origin/HEAD already names a new commit, FETCH_HEAD is never
        # consulted (guards the == before condition, not !=).
        shas = iter(["a" * 40, "b" * 40, "b" * 40])
        calls = []

        def rec(args, **kw):
            calls.append(args)
            out = next(shas) + "\n" if "rev-parse" in args else ""
            return FakeProc(rc=0, stdout=out)
        monkeypatch.setattr("boost_cli.core.gitutil.run", rec)

        assert gitutil.pull(tmp_path / "clone") == "aaaaaaa → bbbbbbb"
        assert not any("FETCH_HEAD^{commit}" in a for a in calls)
        assert ["-C", str(tmp_path / "clone"), "reset", "--hard", "--quiet",
                "b" * 40] in calls

    def test_verify_sees_the_fetched_commit_before_the_clone_moves(
            self, tmp_path):
        origin = _make_repo(tmp_path / "origin")
        clone = tmp_path / "clone"
        gitutil.clone_shallow(str(origin), clone)
        before = gitutil.head_commit(clone)
        (origin / "b.md").write_text("two\n", encoding="utf-8")
        _git("add", "-A", cwd=origin)
        _git("commit", "-qm", "add b", cwd=origin)
        new = gitutil.head_commit(origin)
        seen = []

        def refuse(commit):
            seen.append((commit, gitutil.head_commit(clone),
                         (clone / "b.md").exists()))
            raise BoostError("no")
        with pytest.raises(BoostError, match="no"):
            gitutil.pull(clone, verify=refuse)
        assert seen == [(new, before, False)]     # judged before any move
        assert gitutil.head_commit(clone) == before
        assert not (clone / "b.md").exists()

        assert gitutil.pull(clone, verify=lambda c: None) == "%s → %s" % (
            before[:7], new[:7])
        assert (clone / "b.md").is_file()

    def test_verify_is_not_asked_when_nothing_moved(self, tmp_path):
        origin = _make_repo(tmp_path / "origin")
        clone = tmp_path / "clone"
        gitutil.clone_shallow(str(origin), clone)
        seen = []
        assert gitutil.pull(clone, verify=seen.append) == "already up to date"
        assert seen == []

    def test_checkout_commit_verify_refusal_moves_nothing(self, tmp_path):
        origin = _make_repo(tmp_path / "origin")
        first = gitutil.head_commit(origin)
        (origin / "b.md").write_text("two\n", encoding="utf-8")
        _git("add", "-A", cwd=origin)
        _git("commit", "-qm", "add b", cwd=origin)
        clone = tmp_path / "clone"
        gitutil.clone_shallow(str(origin), clone)
        head = gitutil.head_commit(clone)
        seen = []

        def refuse(commit):
            seen.append(commit)
            raise BoostError("no")
        with pytest.raises(BoostError):
            gitutil.checkout_commit(clone, first, verify=refuse)
        assert seen == [first]
        assert gitutil.head_commit(clone) == head
        gitutil.checkout_commit(clone, first, verify=seen.append)
        assert gitutil.head_commit(clone) == first


class TestCheckoutCommitMissingUpstream:
    SHA = "2b227a0d595e333e5d8e5a3ba71a3ea1fa16bd5a"

    def _fake(self, monkeypatch, stderr):
        calls = []

        def rec(args, **kw):
            calls.append(args)
            if "cat-file" in args:
                return FakeProc(rc=1)
            if "fetch" in args:
                assert kw.get("check") is False
                return FakeProc(rc=128, stderr=stderr)
            if "get-url" in args:
                return FakeProc(rc=0, stdout="https://github.com/o/r\n")
            return FakeProc(rc=0)
        monkeypatch.setattr("boost_cli.core.gitutil.run", rec)
        return calls

    @pytest.mark.parametrize("stderr", [
        "fatal: git upload-pack: not our ref %s\n" % SHA,
        "error: Server does not allow request for unadvertised object %s\n"
        % SHA,
        "fatal: Couldn't find remote ref %s\n" % SHA,
    ])
    def test_a_commit_the_remote_lacks_is_named(self, tmp_path, monkeypatch,
                                                stderr):
        calls = self._fake(monkeypatch, stderr)
        with pytest.raises(gitutil.CommitNotUpstream) as ei:
            gitutil.checkout_commit(tmp_path, self.SHA)
        assert ei.value.message == ("commit 2b227a0 is not on "
                                    "https://github.com/o/r (history "
                                    "rewritten upstream?)")
        assert ei.value.hint == ("pin a commit that exists there, or tap "
                                 "without `--at` to follow its default branch")
        assert (ei.value.sha, ei.value.url) == (self.SHA,
                                                "https://github.com/o/r")
        assert not any("checkout" in c for c in calls)

    def test_any_other_fetch_failure_keeps_gits_words(self, tmp_path,
                                                      monkeypatch):
        self._fake(monkeypatch, "fatal: unable to access 'x': timeout\n")
        with pytest.raises(BoostError) as ei:
            gitutil.checkout_commit(tmp_path, self.SHA)
        assert not isinstance(ei.value, gitutil.CommitNotUpstream)
        assert ei.value.message == ("git fetch failed: fatal: unable to "
                                    "access 'x': timeout")

    def test_a_real_gcd_commit_is_reported_missing(self, tmp_path):
        origin = _make_repo(tmp_path / "origin")
        first = gitutil.head_commit(origin)
        (origin / "b.md").write_text("two\n", encoding="utf-8")
        _git("add", "-A", cwd=origin)
        _git("commit", "-qm", "add b", cwd=origin)
        gone = gitutil.head_commit(origin)
        _git("reset", "-q", "--hard", first, cwd=origin)
        _git("reflog", "expire", "--expire=now", "--all", cwd=origin)
        _git("gc", "-q", "--prune=now", cwd=origin)
        fresh = tmp_path / "fresh"
        gitutil.clone_shallow(str(origin), fresh)
        with pytest.raises(gitutil.CommitNotUpstream) as ei:
            gitutil.checkout_commit(fresh, gone)
        assert ei.value.sha == gone


class TestReadBlob:
    def test_returns_exact_bytes_at_a_commit(self, tmp_path):
        repo = _make_repo(tmp_path / "repo")
        (repo / ".boost").mkdir()
        (repo / ".boost" / "m").write_bytes(b"line\r\nnext\n")
        _git("-c", "core.autocrlf=false", "add", "-A", cwd=repo)
        _git("commit", "-qm", "m", cwd=repo)
        sha = gitutil.head_commit(repo)
        (repo / ".boost" / "m").write_bytes(b"changed\n")   # tree, not index
        assert gitutil.read_blob(repo, sha, ".boost/m") == b"line\r\nnext\n"

    def test_missing_path_is_none(self, tmp_path):
        repo = _make_repo(tmp_path / "repo")
        assert gitutil.read_blob(repo, gitutil.head_commit(repo),
                                 ".boost/nope") is None


def _git_out(*args, cwd):
    return subprocess.run(["git", *args], cwd=str(cwd), check=True,
                          capture_output=True, text=True).stdout.strip()


def _move_default_branch(origin, new="trunk", delete_old=False):
    """Switch `origin`'s HEAD to a new branch carrying one more commit."""
    old = _git_out("symbolic-ref", "--short", "HEAD", cwd=origin)
    _git("checkout", "-qb", new, cwd=origin)
    (origin / "trunk-only.md").write_text("new\n", encoding="utf-8")
    (origin / "blob.bin").write_text("freight\n", encoding="utf-8")
    _git("add", "-A", cwd=origin)
    _git("commit", "-qm", "on " + new, cwd=origin)
    if delete_old:
        _git("branch", "-qD", old, cwd=origin)
    return old


class TestPullFollowsTheDefaultBranch:
    """`--depth 1` implies one branch, so the refspec froze on the branch that
    was default at clone time: a renamed or switched upstream default read as
    "already up to date", and deleting the old branch broke every update."""

    def test_follows_a_switched_default_branch(self, tmp_path):
        origin = _make_repo(tmp_path / "origin-switch")
        clone = tmp_path / "clone-switch"
        gitutil.clone_shallow(origin.as_uri(), clone)
        before = gitutil.head_commit(clone)
        _move_default_branch(origin)

        summary = gitutil.pull(clone)
        after = gitutil.head_commit(clone)
        assert after == gitutil.head_commit(origin)
        assert summary == "%s → %s" % (before[:7], after[:7])
        assert (clone / "trunk-only.md").is_file()
        assert _git_out("config", "--get-all", "remote.origin.fetch",
                        cwd=clone) == "+refs/heads/trunk:refs/remotes/origin/trunk"
        assert _git_out("symbolic-ref", "refs/remotes/origin/HEAD",
                        cwd=clone) == "refs/remotes/origin/trunk"

    def test_survives_the_old_branch_being_deleted(self, tmp_path):
        origin = _make_repo(tmp_path / "origin-rename")
        clone = tmp_path / "clone-rename"
        gitutil.clone_shallow(origin.as_uri(), clone)
        _move_default_branch(origin, delete_old=True)

        gitutil.pull(clone)
        assert gitutil.head_commit(clone) == gitutil.head_commit(origin)
        # a second run is a plain up-to-date pull, not a recurring failure
        assert gitutil.pull(clone) == "already up to date"

    def test_keeps_the_clone_shallow_blobless_and_sparse(self, tmp_path):
        origin = _make_repo(tmp_path / "origin-sparse")
        clone = tmp_path / "clone-sparse"
        gitutil.clone_shallow(origin.as_uri(), clone)
        _move_default_branch(origin, delete_old=True)

        gitutil.pull(clone)
        assert gitutil.is_shallow(clone)
        assert gitutil.is_sparse(clone)
        assert (clone / "trunk-only.md").is_file()
        assert not (clone / "blob.bin").exists()     # outside the cone
        assert _git_out("config", "remote.origin.partialclonefilter",
                        cwd=clone) == "blob:none"

    def test_parses_the_symref_line(self, tmp_path, monkeypatch):
        calls = _record_run(
            monkeypatch,
            stdout="ref: refs/heads/dev/x\tHEAD\n%s\tHEAD\n" % ("a" * 40))
        assert gitutil.remote_default_branch(tmp_path) == ("dev/x", "a" * 40)
        (args, kw), = calls
        assert args == ["-C", str(tmp_path), "ls-remote", "--symref",
                        "origin", "HEAD"]
        assert kw.get("check") is False

    @pytest.mark.parametrize(("stdout", "sha"), [
        ("%s\tHEAD\n" % ("a" * 40), "a" * 40),         # no symref (old server)
        ("ref: refs/heads/main\trefs/heads/x\n", ""),  # not HEAD's symref
        ("ref: refs/tags/v1\tHEAD\n", ""),             # not a branch
        ("%s\trefs/heads/x\n" % ("b" * 40), ""),       # not HEAD's commit
        ("", ""),
    ])
    def test_no_branch_when_the_remote_names_none(self, tmp_path, monkeypatch,
                                                  stdout, sha):
        _record_run(monkeypatch, stdout=stdout)
        assert gitutil.remote_default_branch(tmp_path) == ("", sha)

    def test_no_branch_when_ls_remote_fails(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "boost_cli.core.gitutil.run",
            lambda args, **kw: FakeProc(
                rc=128, stdout="ref: refs/heads/m\tHEAD\n%s\tHEAD\n" % ("a" * 40)))
        assert gitutil.remote_default_branch(tmp_path) == ("", "")

    @pytest.mark.parametrize("have", [
        "+refs/heads/main:refs/remotes/origin/main\n",
        "+refs/heads/*:refs/remotes/origin/*\n",
    ])
    def test_leaves_a_covering_refspec_alone(self, tmp_path, monkeypatch, have):
        calls = []

        def rec(args, **kw):
            calls.append(args)
            if "ls-remote" in args:
                return FakeProc(stdout="ref: refs/heads/main\tHEAD\n"
                                       "%s\tHEAD\n" % ("c" * 40))
            return FakeProc(stdout=have)
        monkeypatch.setattr("boost_cli.core.gitutil.run", rec)
        assert gitutil.follow_default_branch(tmp_path) == ("main", "c" * 40,
                                                           True)
        assert not any("--replace-all" in a for a in calls)

    def test_rewrites_a_refspec_that_names_another_branch(self, tmp_path,
                                                          monkeypatch):
        calls = []

        def rec(args, **kw):
            calls.append(args)
            if "ls-remote" in args:
                return FakeProc(stdout="ref: refs/heads/main\tHEAD\n")
            return FakeProc(stdout="+refs/heads/master:refs/remotes/origin/master\n")
        monkeypatch.setattr("boost_cli.core.gitutil.run", rec)
        assert gitutil.follow_default_branch(tmp_path) == ("main", "", False)
        assert calls[-1] == ["-C", str(tmp_path), "config", "--replace-all",
                             "remote.origin.fetch",
                             "+refs/heads/main:refs/remotes/origin/main"]

    @pytest.mark.parametrize("stdout", ["", "%s\tHEAD\n" % ("a" * 40)])
    def test_no_refspec_change_when_the_remote_names_no_branch(
            self, tmp_path, monkeypatch, stdout):
        calls = _record_run(monkeypatch, stdout=stdout)
        assert gitutil.follow_default_branch(tmp_path) == (
            "", stdout[:40], False)
        assert [a[2] for a, _ in calls] == ["ls-remote"]

    def test_pull_without_a_named_branch_leaves_origin_head(self, tmp_path,
                                                            monkeypatch):
        calls = _record_run(monkeypatch, stdout="a" * 40 + "\n")
        gitutil.pull(tmp_path / "clone")
        assert not any("symbolic-ref" in a for a, _ in calls)


class TestCredentialPromptTranslation:
    """A 404/private remote, once GIT_TERMINAL_PROMPT=0 stops git blocking on
    a credential prompt, fails fast with wording that reads as a login
    problem. gitutil translates it into the actual cause instead."""

    @pytest.mark.parametrize("stderr", [
        "fatal: could not read Username for 'https://github.com': "
        "terminal prompts disabled",
        "remote: Repository not found.\n"
        "fatal: repository 'https://github.com/x/y/' not found",
        "fatal: Authentication failed for 'https://github.com/x/y/'",
    ])
    def test_matches_known_markers(self, stderr):
        err = gitutil._credential_error("x/y", stderr)
        assert err is not None
        assert err.message == "x/y: repository not found or private"
        assert "access" in err.hint

    def test_none_for_an_unrelated_failure(self):
        assert gitutil._credential_error("x/y", "fatal: not a git repository") is None

    def test_clone_shallow_translates_sparse_attempt_failure(self, tmp_path,
                                                              monkeypatch):
        # The realistic two-line shape: "remote: Repository not found." ahead
        # of the fatal line _git_error would otherwise surface alone.
        calls = []

        def rec(args, **kw):
            calls.append(args)
            if "clone" in args:
                return FakeProc(
                    rc=128,
                    stderr="remote: Repository not found.\n"
                          "fatal: repository 'https://github.com/nosuch/repo/' "
                          "not found")
            return FakeProc(rc=0)
        monkeypatch.setattr("boost_cli.core.gitutil.run", rec)
        with pytest.raises(BoostError) as ei:
            gitutil.clone_shallow("https://github.com/nosuch/repo", tmp_path / "d")
        assert ei.value.message == ("https://github.com/nosuch/repo: "
                                    "repository not found or private")
        assert len(calls) == 1     # fails before the sparse-cone follow-up call

    def test_clone_shallow_translates_full_clone_failure(self, tmp_path,
                                                          monkeypatch):
        def rec(args, **kw):
            assert kw.get("check") is False
            return FakeProc(rc=128, stderr="fatal: Authentication failed "
                                           "for 'https://github.com/nosuch/repo/'")
        monkeypatch.setattr("boost_cli.core.gitutil.run", rec)
        with pytest.raises(BoostError) as ei:
            gitutil.clone_shallow("https://github.com/nosuch/repo", tmp_path / "d",
                                  sparse=False)
        assert ei.value.message == ("https://github.com/nosuch/repo: "
                                    "repository not found or private")

    def test_pull_translates_fetch_failure(self, tmp_path, monkeypatch):
        def rec(args, **kw):
            if "fetch" in args:
                assert kw.get("check") is False
                return FakeProc(
                    rc=128,
                    stderr="remote: Repository not found.\n"
                          "fatal: repository 'https://github.com/x/y/' not found")
            if "get-url" in args:
                return FakeProc(rc=0, stdout="https://github.com/x/y\n")
            return FakeProc(rc=0, stdout="a" * 40 + "\n")
        monkeypatch.setattr("boost_cli.core.gitutil.run", rec)
        with pytest.raises(BoostError) as ei:
            gitutil.pull(tmp_path / "clone")
        assert ei.value.message == ("https://github.com/x/y: "
                                    "repository not found or private")

    def test_pull_reraises_an_unrelated_fetch_failure(self, tmp_path, monkeypatch):
        def rec(args, **kw):
            if "fetch" in args:
                return FakeProc(rc=128, stderr="fatal: unable to access "
                                               "'https://github.com/x/y/': timeout")
            return FakeProc(rc=0, stdout="a" * 40 + "\n")
        monkeypatch.setattr("boost_cli.core.gitutil.run", rec)
        with pytest.raises(BoostError) as ei:
            gitutil.pull(tmp_path / "clone")
        assert ei.value.message == ("git fetch failed: fatal: unable to access "
                                    "'https://github.com/x/y/': timeout")


class TestLogForPath:
    def test_line_format(self, tmp_path):
        repo = _make_repo(tmp_path / "repo")
        lines = gitutil.log_for_path(repo)
        assert len(lines) == 1
        assert re.fullmatch(
            r"[0-9a-f]{7,}  \d{4}-\d{2}-\d{2}  Test Author  add a", lines[0])

    def test_path_filtering_and_limit(self, tmp_path):
        repo = _make_repo(tmp_path / "repo")
        sub = repo / "b"
        sub.mkdir()
        (sub / "c.txt").write_text("c\n", encoding="utf-8")
        _git("add", "-A", cwd=repo)
        _git("commit", "-qm", "add c", cwd=repo)

        all_lines = gitutil.log_for_path(repo)
        assert len(all_lines) == 2
        assert all_lines[0].endswith("add c")     # newest first
        assert all_lines[1].endswith("add a")

        only_b = gitutil.log_for_path(repo, "b")
        assert len(only_b) == 1
        assert only_b[0].endswith("add c")

        limited = gitutil.log_for_path(repo, ".", n=1)
        assert len(limited) == 1
        assert limited[0].endswith("add c")

    def test_no_commits_for_path(self, tmp_path):
        repo = _make_repo(tmp_path / "repo")
        assert gitutil.log_for_path(repo, "nonexistent-path") == []

    def test_log_for_path_argv_forwards_path_and_limit(self, tmp_path, monkeypatch):
        calls = _record_run(monkeypatch, stdout="")
        gitutil.log_for_path(tmp_path / "r", "sub/dir", n=5)
        # The first call asks where the graft list lives (no shallow file
        # here, so no graft points and no extra rows asked for).
        (args, kw), = [c for c in calls if "log" in c[0]]
        assert args == ["-C", str(tmp_path / "r"), "log", "--date=short",
                        "-n", "5", "--pretty=format:%H\x1f%h  %ad  %an  %s",
                        "--", "sub/dir"]
        assert kw.get("check") is False

    def test_log_for_path_defaults_to_twenty_entries(self, tmp_path, monkeypatch):
        calls = _record_run(monkeypatch, stdout="")
        gitutil.log_for_path(tmp_path / "r")           # no n= -> default cap
        (args, _), = [c for c in calls if "log" in c[0]]
        assert args[args.index("-n") + 1] == "20"      # default limit, not 21
        assert args[-1] == "."                         # default rel_path


class TestBranchState:
    """gitutil.branch_state keeps "no git on PATH", "not a repo" and "in a
    repo with a branch" as three distinct answers instead of one bare None,
    which callers used to conflate (boost_cli/commands/intelligence.py's
    `context` and `impact` both misreported a missing git binary as "not in
    a git repository")."""

    def test_no_git_binary(self, monkeypatch):
        monkeypatch.setattr("boost_cli.core.gitutil.shutil.which", lambda n: None)
        state = gitutil.branch_state()
        assert state == gitutil.BranchState(has_git=False, in_repo=False, branch=None)

    def test_git_present_but_not_a_repo(self, tmp_path):
        state = gitutil.branch_state(tmp_path)
        assert state == gitutil.BranchState(has_git=True, in_repo=False, branch=None)

    def test_in_repo_on_a_named_branch(self, tmp_path):
        repo = _make_repo(tmp_path / "repo")
        _git("checkout", "-qb", "feature/x", cwd=repo)
        state = gitutil.branch_state(repo)
        assert state == gitutil.BranchState(has_git=True, in_repo=True,
                                            branch="feature/x")

    def test_defaults_to_cwd(self, tmp_path, monkeypatch):
        repo = _make_repo(tmp_path / "repo")
        _git("checkout", "-qb", "main-ish", cwd=repo)
        monkeypatch.chdir(repo)
        assert gitutil.branch_state().branch == "main-ish"

    def test_not_a_repo_short_circuits_before_branch_lookup(self, tmp_path,
                                                             monkeypatch):
        calls = _record_run(monkeypatch, stdout="false")
        gitutil.branch_state(tmp_path)
        # only the is-inside-work-tree probe ran — no point asking for a
        # branch name outside any repo.
        assert len(calls) == 1
        assert calls[0][0][-1] == "--is-inside-work-tree"


class TestLogEntries:
    """Structured git log rows, for the commands that speak `--json`.

    `log_for_path` formats `%h  %ad  %an  %s` and returns strings, which is
    right for a prose listing and unusable as data: splitting it back apart
    guesses where the fields were. The separator is what makes the parse
    exact, and these are the inputs that defeat a whitespace split.
    """

    def test_fields_are_split_on_the_separator_not_on_whitespace(self, tmp_path):
        repo = _make_repo(tmp_path / "r", author="Ada  Two  Spaces")
        (repo / "a.txt").write_text("two\n", encoding="utf-8")
        _git("add", "-A", cwd=repo)
        # A subject carrying the exact two-space run the prose format uses as
        # its delimiter, plus a pipe, which a `|`-separated format would lose.
        _git("commit", "-qm", "fix:  spaced  subject | with a pipe", cwd=repo)

        rows = gitutil.log_entries(repo, ".", 1)
        assert len(rows) == 1
        row = rows[0]
        assert row["author"] == "Ada  Two  Spaces"
        assert row["subject"] == "fix:  spaced  subject | with a pipe"
        assert re.fullmatch(r"[0-9a-f]{7,}", row["sha"])
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["date"])

    def test_an_empty_subject_still_yields_all_four_fields(self, tmp_path):
        """`--allow-empty-message` produces a blank `%s`. A parse that drops
        short rows would silently omit the commit entirely."""
        repo = _make_repo(tmp_path / "r")
        (repo / "a.txt").write_text("three\n", encoding="utf-8")
        _git("add", "-A", cwd=repo)
        _git("commit", "-q", "--allow-empty-message", "-m", "", cwd=repo)

        row = gitutil.log_entries(repo, ".", 1)[0]
        assert row["subject"] == ""
        assert set(row) == {"sha", "date", "author", "subject"}

    def test_limit_and_path_scope_are_honoured(self, tmp_path):
        repo = _make_repo(tmp_path / "r")
        (repo / "other.txt").write_text("x\n", encoding="utf-8")
        _git("add", "-A", cwd=repo)
        _git("commit", "-qm", "touch other", cwd=repo)

        assert len(gitutil.log_entries(repo, ".", 1)) == 1
        # Scoped to a path only that commit touched.
        only = gitutil.log_entries(repo, "other.txt", 10)
        assert [r["subject"] for r in only] == ["touch other"]

    def test_a_repo_with_no_matching_commits_is_an_empty_list(self, tmp_path):
        """Not an error and not None: "nothing touched this path" is an
        answer, and the caller renders it as an empty array."""
        repo = _make_repo(tmp_path / "r")
        assert gitutil.log_entries(repo, "nope.txt", 10) == []

    def test_the_short_sha_is_what_is_reported(self, tmp_path):
        """`%h`, not `%H`. The payload's `sha` is what a person pastes back
        into `git show`, and a 40-character hash is the same answer in a
        shape nothing else in boost's output uses."""
        repo = _make_repo(tmp_path / "r")
        row = gitutil.log_entries(repo, ".", 1)[0]
        full = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo),
                              capture_output=True, text=True,
                              check=True).stdout.strip()
        assert len(row["sha"]) < len(full)
        assert full.startswith(row["sha"])

    def test_the_separator_survives_inside_a_subject(self, tmp_path):
        """The one input the separator itself cannot survive without
        `maxsplit`.

        A subject containing `\\x1f` splits into five fields, and every way of
        handling that except pinning the split is wrong: unpacking five names
        into four raises, and splitting from the right shifts `sha`, `date`
        and `author` by one. The remainder belongs to the subject, which is
        the last field precisely so it can hold anything.
        """
        repo = _make_repo(tmp_path / "r")
        (repo / "a.txt").write_text("sep\n", encoding="utf-8")
        _git("add", "-A", cwd=repo)
        _git("commit", "-qm", "fix: a \x1f inside the subject", cwd=repo)

        row = gitutil.log_entries(repo, ".", 1)[0]
        assert row["subject"] == "fix: a \x1f inside the subject"
        assert row["author"] == "Test Author"
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["date"])

    def test_a_directory_that_is_not_a_repo_is_an_empty_list(self, tmp_path):
        """`check=False` is the whole of the error handling, and it is
        deliberate: `changelog --json` runs over whatever path it was handed,
        and a directory git refuses is an empty history, not a traceback out
        of the middle of a JSON document."""
        plain = tmp_path / "not-a-repo"
        plain.mkdir()
        assert gitutil.log_entries(plain, ".", 10) == []

    def test_the_defaults_are_the_whole_repo_and_twenty_rows(self, tmp_path):
        """Both defaults are part of the contract the callers rely on:
        `changelog` asks for a path and a count, `log` takes them from here."""
        repo = _make_repo(tmp_path / "r")
        for i in range(21):
            (repo / "a.txt").write_text("%d\n" % i, encoding="utf-8")
            _git("add", "-A", cwd=repo)
            _git("commit", "-qm", "commit %d" % i, cwd=repo)

        rows = gitutil.log_entries(repo)
        assert len(rows) == 20
        assert rows[0]["subject"] == "commit 20"

    def test_one_unparseable_line_drops_that_row_and_keeps_the_rest(
            self, monkeypatch):
        """`continue`, never `break`.

        git does not produce these lines, which is exactly why the guards need
        a test: a `break` would read as equivalent until the day something
        upstream emits one, and then it would truncate the history at the
        first oddity instead of skipping it — a shorter answer that still
        looks like a complete one.
        """
        sep = "\x1f"
        # Each row leads with the full %H the graft filter reads.
        _record_run(monkeypatch, stdout="\n".join((
            sep.join(("a" * 40, "aaa1111", "2026-01-01", "Ada", "first")),
            "",                                    # blank line
            "   ",                                 # whitespace-only line
            sep.join(("c" * 40, "short", "row")),  # too few fields
            sep.join(("b" * 40, "bbb2222", "2026-01-02", "Bee", "last")),
        )))
        rows = gitutil.log_entries("/repo", ".", 10)
        assert [r["subject"] for r in rows] == ["first", "last"]


class TestPathLogSkipsLinesThatAreNotCommits:
    """`log.showSignature=true` in a user's gitconfig, over signed commits.

    git then writes its gpg lines to stdout before each commit, even under
    ``--pretty=format:``, and ``-n`` counts commits only. Taken as rows they
    used up ``n``: with three per commit, ``boost log X -n 20`` listed about
    five commits, some of them blank, and ``stats`` reported an empty
    upstream commit. A line with no separator is not a commit; nor is a cut.
    """

    _GPG = ("gpg: Signature made Mon Dec  1 10:00:00 2026 UTC",
            "gpg:                using RSA key 4AEE18F83AFDEB23",
            "gpg: Can't check signature: No public key")
    _CUT = "c" * 40

    def _git_log(self, monkeypatch, *rows):
        """Fake ``git log`` printing gpg lines before each ``(sha, rest)``."""
        monkeypatch.setattr(gitutil, "_graft_points", lambda repo: {self._CUT})
        lines = []
        for sha, rest in rows:
            lines += [*self._GPG, sha + "\x1f" + rest]
        _record_run(monkeypatch, stdout="\n".join(lines))

    def test_log_entries_counts_commits_not_lines(self, monkeypatch):
        sep = "\x1f"
        self._git_log(monkeypatch,
                      ("a" * 40, sep.join(("aaa1111", "2026-01-03", "Ada",
                                           "first"))),
                      (self._CUT, sep.join(("ccc3333", "2026-01-02", "Cut",
                                            "the cut"))),
                      ("b" * 40, sep.join(("bbb2222", "2026-01-01", "Bee",
                                           "last"))))
        assert [r["subject"] for r in gitutil.log_entries("/repo", ".", 2)] \
            == ["first", "last"]
        assert [r["sha"] for r in gitutil.log_entries("/repo", ".", 1)] \
            == ["aaa1111"]

    def test_log_for_path_has_no_blank_rows(self, monkeypatch):
        self._git_log(monkeypatch,
                      ("a" * 40, "aaa1111  2026-01-03  Ada  first"),
                      (self._CUT, "ccc3333  2026-01-02  Cut  the cut"),
                      ("b" * 40, "bbb2222  2026-01-01  Bee  last"))
        assert gitutil.log_for_path("/repo", ".", n=2) == [
            "aaa1111  2026-01-03  Ada  first",
            "bbb2222  2026-01-01  Bee  last"]
        # `stats` asks for one: the upstream commit, never "".
        assert gitutil.log_for_path("/repo", ".", n=1) == [
            "aaa1111  2026-01-03  Ada  first"]
