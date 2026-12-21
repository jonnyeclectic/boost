# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""A remote boost could not reach is told apart from one that answered "no".

`boost update` on a stalled or dead network used to wait `run()`'s 300 s per
tap at the default-branch probe (185 taps: about two hours, silently). Two
things here make the network's absence something code can act on: the probe
gets its own short timeout, and a failure whose stderr says the remote was
never reached raises :class:`gitutil.Unreachable` -- with the message it
always had -- instead of a plain BoostError. The stderr below is verbatim,
captured from git 2.56.1 (curl 8.7.1, OpenSSH 10.5p1) on macOS with every
proxy variable unset, against a closed local port and an unresolvable
``.invalid`` host; the errno and curl strings are the platforms' own
(``os.strerror``, ``curl_easy_strerror``).
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

import pytest

from boost_cli.core import gitutil
from boost_cli.errors import BoostError


class FakeProc:
    def __init__(self, rc=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = rc, stdout, stderr


_SSH_TAIL = ("fatal: Could not read from remote repository.\n\nPlease make "
             "sure you have the correct access rights\nand the repository "
             "exists.\n")

#: (stderr git printed, the cause boost names for it)
CAPTURED = {
    "https, closed port": (
        "fatal: unable to access 'https://127.0.0.1:1/o/r.git/': Failed to "
        "connect to 127.0.0.1 port 1 after 0 ms: Couldn't connect to server\n",
        "Failed to connect to 127.0.0.1 port 1 after 0 ms: Couldn't connect "
        "to server"),
    "https, unresolvable host": (
        "fatal: unable to access 'https://nonexistent-boost-probe.invalid/o/"
        "r.git/': Could not resolve host: nonexistent-boost-probe.invalid\n",
        "Could not resolve host: nonexistent-boost-probe.invalid"),
    "https, unresolvable proxy": (
        "fatal: unable to access 'https://github.com/o/r.git/': Could not "
        "resolve proxy: proxy.boost-probe.invalid\n",
        "Could not resolve proxy: proxy.boost-probe.invalid"),
    "git://, closed port": (
        "fatal: unable to connect to 127.0.0.1:\n127.0.0.1[0: 127.0.0.1]: "
        "errno=Connection refused\n\n",
        "127.0.0.1[0: 127.0.0.1]: errno=Connection refused"),
    "git://, unresolvable host": (
        "fatal: unable to look up nonexistent-boost-probe.invalid (port 9418) "
        "(nodename nor servname provided, or not known)\n",
        "unable to look up nonexistent-boost-probe.invalid (port 9418) "
        "(nodename nor servname provided, or not known)"),
    "ssh, closed port": (
        "ssh: connect to host 127.0.0.1 port 1: Connection refused\r\n"
        + _SSH_TAIL,
        "ssh: connect to host 127.0.0.1 port 1: Connection refused"),
    "ssh, unresolvable host": (
        "ssh: Could not resolve hostname nonexistent-boost-probe.invalid: "
        "nodename nor servname provided, or not known\r\n" + _SSH_TAIL,
        "ssh: Could not resolve hostname nonexistent-boost-probe.invalid: "
        "nodename nor servname provided, or not known"),
}

#: libc's strerror for the connect() failures ssh and git:// print verbatim
#: (macOS spells ETIMEDOUT "Operation timed out", glibc "Connection timed
#: out"), and libcurl's own text where it has no error buffer to print.
ERRNO_AND_CURL = (
    "Network is unreachable", "No route to host", "Operation timed out",
    "Connection timed out", "Host is down", "Network is down",
    "Couldn't resolve host name", "Couldn't resolve proxy name",
    "Couldn't connect to server", "Timeout was reached",
)

#: Failures from a remote that answered: none of them is the network.
ANSWERED = (
    "remote: Repository not found.\nfatal: repository "
    "'https://github.com/o/gone/' not found\n",
    "fatal: could not read Username for 'https://github.com': terminal "
    "prompts disabled\n",
    "git@github.com: Permission denied (publickey).\r\n" + _SSH_TAIL,
    "fatal: unable to access 'https://self.example/o/r.git/': SSL "
    "certificate problem: self signed certificate\n",
    "fatal: unable to access 'https://github.com/o/r.git/': The requested "
    "URL returned error: 429\n",
    "fatal: couldn't find remote ref refs/heads/master\n",
    # The sandbox's own proxy refusing a destination: a proxy that answered.
    "fatal: unable to access 'https://x.invalid/o/r.git/': CONNECT tunnel "
    "failed, response 502\n",
    # A sandbox's EPERM on connect: the machine refused, not the network.
    "fatal: unable to connect to 2001:db8::1:\n2001:db8::1[0: 2001:db8::1]: "
    "errno=Operation not permitted\n\n",
    "",
)


#: The git subcommands that talk to a remote on the update path.
NETWORK = ["clone", "fetch", "ls-remote"]


def test_the_network_subcommands_are_exactly_these():
    assert frozenset(NETWORK) == gitutil.NETWORK_SUBCOMMANDS


class TestUnreachableCause:
    @pytest.mark.parametrize("name", sorted(CAPTURED))
    def test_each_captured_failure_names_its_cause(self, name):
        stderr, cause = CAPTURED[name]
        assert gitutil.unreachable_cause(stderr) == cause

    @pytest.mark.parametrize("text", ERRNO_AND_CURL)
    def test_each_errno_and_curl_string_counts(self, text):
        line = "ssh: connect to host github.com port 22: %s" % text
        assert gitutil.unreachable_cause(line + "\r\n" + _SSH_TAIL) == line
        # and in any case: git does not normalise these
        assert gitutil.unreachable_cause(line.upper()) == line.upper()

    @pytest.mark.parametrize("stderr", ANSWERED)
    def test_a_remote_that_answered_is_not_unreachable(self, stderr):
        assert gitutil.unreachable_cause(stderr) == ""

    def test_the_first_matching_line_wins(self):
        assert gitutil.unreachable_cause(
            "warning: x\nssh: connect to host a port 22: No route to host\n"
            "ssh: connect to host b port 22: Connection refused\n") == (
            "ssh: connect to host a port 22: No route to host")


class TestRaiseGitError:
    @pytest.mark.parametrize("name", sorted(CAPTURED))
    def test_unreachable_keeps_the_message_it_always_had(self, name):
        stderr, cause = CAPTURED[name]
        with pytest.raises(gitutil.Unreachable) as ei:
            gitutil._raise_git_error("git fetch failed", "o/r", stderr)
        assert ei.value.message == "git fetch failed: %s" % gitutil._git_error(
            stderr)
        assert ei.value.cause == cause
        assert isinstance(ei.value, BoostError)

    @pytest.mark.parametrize("stderr", ANSWERED[2:])
    def test_any_other_failure_is_a_plain_boost_error(self, stderr):
        with pytest.raises(BoostError) as ei:
            gitutil._raise_git_error("git fetch failed", "o/r", stderr)
        assert not isinstance(ei.value, gitutil.Unreachable)

    def test_a_credential_prompt_is_still_translated_first(self):
        with pytest.raises(BoostError) as ei:
            gitutil._raise_git_error(
                "git clone failed", "o/r",
                "fatal: could not read Username: Could not resolve host: x\n")
        assert ei.value.message == "o/r: repository not found or private"
        assert not isinstance(ei.value, gitutil.Unreachable)


class TestNetworkCause:
    def test_unreachable_gives_its_cause(self):
        err = gitutil.Unreachable("git fetch failed: x", cause="No route")
        assert gitutil.network_cause(err) == "No route"

    @pytest.mark.parametrize("sub", NETWORK)
    def test_a_network_timeout_is_its_own_cause(self, sub):
        err = gitutil.GitTimeout("git %s timed out after 20s" % sub,
                                 subcommand=sub)
        assert gitutil.network_cause(err) == "git %s timed out after 20s" % sub

    @pytest.mark.parametrize("sub", ["reset", "clean", "rev-parse", ""])
    def test_a_local_timeout_is_not_the_network(self, sub):
        err = gitutil.GitTimeout("git reset timed out after 300s",
                                 subcommand=sub)
        assert gitutil.network_cause(err) == ""

    def test_run_records_which_subcommand_timed_out(self, monkeypatch):
        def boom(*a, **k):
            raise subprocess.TimeoutExpired(cmd="git", timeout=3)
        monkeypatch.setattr(gitutil, "_exec", boom)
        with pytest.raises(gitutil.GitTimeout) as ei:
            gitutil.run(["-C", "/r", "ls-remote", "origin"], timeout=3)
        assert ei.value.subcommand == "ls-remote"

    def test_anything_else_is_not_the_network(self):
        assert gitutil.network_cause(BoostError("git fetch failed: x")) == ""
        assert gitutil.network_cause(
            gitutil.Cancelled("git fetch not run")) == ""


class TestProbe:
    def _stub(self, monkeypatch, *procs):
        calls = []
        queue = list(procs)

        def fake(argv, **kw):
            calls.append((argv, kw))
            return queue.pop(0)
        monkeypatch.setattr(gitutil, "_exec", fake)
        return calls

    def test_the_probe_has_its_own_short_timeout(self, monkeypatch, tmp_path):
        calls = self._stub(monkeypatch, FakeProc(0, "ref: refs/heads/main\tHEAD"
                                                    "\n" + "a" * 40 + "\tHEAD\n"))
        assert gitutil.remote_default_branch(tmp_path) == ("main", "a" * 40)
        (argv, kw), = calls
        assert argv[-4:] == ["ls-remote", "--symref", "origin", "HEAD"]
        assert kw["timeout"] == gitutil.PROBE_TIMEOUT == 20

    def test_the_timeout_is_read_when_the_probe_runs(self, monkeypatch,
                                                     tmp_path):
        monkeypatch.setattr(gitutil, "PROBE_TIMEOUT", 2)
        calls = self._stub(monkeypatch, FakeProc(0, ""))
        gitutil.remote_default_branch(tmp_path)
        assert calls[0][1]["timeout"] == 2

    def test_an_unreachable_remote_raises_rather_than_falling_through(
            self, monkeypatch, tmp_path):
        """Worded as the fetch it stands in for, which printed this very
        line before the probe raised: git's text for a remote it never
        reached is the same from ls-remote as from fetch."""
        stderr, cause = CAPTURED["https, unresolvable host"]
        self._stub(monkeypatch, FakeProc(128, "", stderr))
        with pytest.raises(gitutil.Unreachable) as ei:
            gitutil.remote_default_branch(tmp_path)
        assert ei.value.message == (
            "git fetch failed: fatal: unable to access 'https://"
            "nonexistent-boost-probe.invalid/o/r.git/': Could not resolve "
            "host: nonexistent-boost-probe.invalid")
        assert ei.value.cause == cause

    def test_any_other_probe_failure_still_means_no_answer(self, monkeypatch,
                                                           tmp_path):
        self._stub(monkeypatch, FakeProc(128, "", ANSWERED[0]))
        assert gitutil.remote_default_branch(tmp_path) == ("", "")

    def test_pull_does_not_fetch_after_an_unreachable_probe(self, monkeypatch,
                                                            tmp_path):
        """The fetch would only wait on the same dead network a second time:
        a network that closes connections after 10 s cost each tap 20."""
        stderr, _ = CAPTURED["ssh, closed port"]
        monkeypatch.setattr(gitutil, "head_commit", lambda repo: "b" * 40)
        calls = self._stub(monkeypatch, FakeProc(128, "", stderr))
        with pytest.raises(gitutil.Unreachable):
            gitutil.pull(tmp_path)
        assert [gitutil._subcommand(a[1:]) for a, _ in calls] == ["ls-remote"]


URL = "https://nonexistent-boost-probe.invalid/o/r.git"


class TestProbeBeforeAClone:
    """A tap with no clone is cloned, and `git clone` has no probe of its
    own: nothing it does counts as the remote answering until it exits 0,
    and against a stalled remote it waits 600 s. :func:`gitutil.probe_clone`
    asks the remote first, the way a cloned tap's pull does."""

    def _stub(self, monkeypatch, proc):
        calls = []

        def fake(argv, **kw):
            calls.append((argv, kw))
            return proc
        monkeypatch.setattr(gitutil, "_exec", fake)
        return calls

    def test_it_is_one_ls_remote_of_the_url_on_the_probe_s_timeout(
            self, monkeypatch):
        calls = self._stub(monkeypatch, FakeProc(0, "a" * 40 + "\tHEAD\n"))
        assert gitutil.probe_clone(URL) is None
        (argv, kw), = calls
        # `--` so a URL starting with `-` is no option, as in the clone.
        assert argv == ["git", "ls-remote", "--", URL, "HEAD"]
        assert kw["timeout"] == gitutil.PROBE_TIMEOUT

    def test_the_timeout_is_read_when_the_probe_runs(self, monkeypatch):
        monkeypatch.setattr(gitutil, "PROBE_TIMEOUT", 3)
        calls = self._stub(monkeypatch, FakeProc(0))
        gitutil.probe_clone(URL)
        assert calls[0][1]["timeout"] == 3

    def test_an_unreachable_remote_reads_as_the_clone_would_have_failed(
            self, monkeypatch):
        """Base cloned, and the clone printed this very line: git's text
        for a remote it never reached is the same from ls-remote."""
        stderr, cause = CAPTURED["https, unresolvable host"]
        self._stub(monkeypatch, FakeProc(128, "", stderr))
        with pytest.raises(gitutil.Unreachable) as ei:
            gitutil.probe_clone(URL)
        assert ei.value.message == (
            "git clone failed: fatal: unable to access 'https://"
            "nonexistent-boost-probe.invalid/o/r.git/': Could not resolve "
            "host: nonexistent-boost-probe.invalid")
        assert ei.value.cause == cause

    @pytest.mark.parametrize("stderr", ANSWERED)
    def test_a_remote_that_answered_no_is_left_to_the_clone(self, monkeypatch,
                                                            stderr):
        """A 404 or a refused key: the clone says so in its own words, as
        it did before there was a probe."""
        self._stub(monkeypatch, FakeProc(128, "", stderr))
        assert gitutil.probe_clone(URL) is None

    def test_a_stalled_remote_times_out_as_a_probe(self, monkeypatch):
        def fake(argv, **kw):
            raise subprocess.TimeoutExpired(argv, kw["timeout"])
        monkeypatch.setattr(gitutil, "_exec", fake)
        with pytest.raises(gitutil.GitTimeout) as ei:
            gitutil.probe_clone(URL)
        assert ei.value.message == "git ls-remote timed out after 20s"
        assert gitutil.network_cause(ei.value) == ei.value.message

    @pytest.mark.parametrize("url", ["ext::sh -c touch% /tmp/x",
                                     "EXT::sh", "  fd::7", "file::/x"])
    def test_an_unsafe_transport_is_never_run(self, monkeypatch, url):
        """`clone_shallow` refuses these before git starts; a probe in front
        of it must not run what it would have refused."""
        calls = self._stub(monkeypatch, FakeProc(0))
        assert gitutil.probe_clone(url) is None
        assert calls == []


def _sleeper(tmp_path, name="git"):
    """An executable that sleeps until killed, recording its pid."""
    exe = tmp_path / name
    # Written aside and renamed, so _wait_for never sees an empty pid file.
    exe.write_text('#!/bin/sh\necho $$ > "%(d)s/.pid.$1" && '
                   'mv "%(d)s/.pid.$1" "%(d)s/pid.$1"\nsleep 60\n'
                   % {"d": tmp_path}, encoding="utf-8")
    exe.chmod(0o755)
    return exe


def _wait_for(path, seconds=10.0):
    deadline = time.monotonic() + seconds
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert path.exists(), "the child never started"


class TestKillSwitch:
    def test_a_thrown_switch_refuses_to_start_git(self, monkeypatch):
        started = []
        monkeypatch.setattr(gitutil.subprocess, "Popen",
                            lambda *a, **k: started.append(a))
        switch = gitutil.KillSwitch()
        switch.throw()
        with switch.bound(), pytest.raises(gitutil.Cancelled) as ei:
            gitutil._exec(["git", "-C", "/r", "fetch", "origin"], cwd=None,
                          timeout=5, env={})
        assert started == []
        assert ei.value.message == "git fetch not run: the update was stopped"

    def test_the_binding_ends_with_the_block(self, monkeypatch):
        switch = gitutil.KillSwitch()
        switch.throw()
        with switch.bound():
            pass
        proc = gitutil._exec([sys.executable, "-c", "print('ok')"], cwd=None,
                             timeout=30, env=dict(os.environ))
        assert proc.stdout.strip() == "ok"

    def test_the_binding_is_per_thread(self):
        switch = gitutil.KillSwitch()
        switch.throw()
        seen = []
        with switch.bound():
            t = threading.Thread(target=lambda: seen.append(
                gitutil._exec([sys.executable, "-c", "print(1)"], cwd=None,
                              timeout=30, env=dict(os.environ)).returncode))
            t.start()
            t.join()
        assert seen == [0]

    def test_bindings_nest(self):
        outer, inner = gitutil.KillSwitch(), gitutil.KillSwitch()
        with outer.bound():
            with inner.bound():
                assert gitutil._bound_switch() is inner
            assert gitutil._bound_switch() is outer
        assert gitutil._bound_switch() is None

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
    @pytest.mark.parametrize("sub", NETWORK)
    def test_throwing_kills_a_running_network_git(self, tmp_path, sub):
        exe = _sleeper(tmp_path)
        switch = gitutil.KillSwitch()
        caught = []

        def call():
            with switch.bound():
                try:
                    gitutil._exec([str(exe), sub], cwd=None, timeout=60,
                                  env=dict(os.environ))
                except gitutil.Cancelled as err:
                    caught.append(err.message)
        t = threading.Thread(target=call)
        t.start()
        _wait_for(tmp_path / ("pid." + sub))
        switch.throw()
        t.join(30)
        assert not t.is_alive(), "the killed git was waited on"
        assert caught == ["git %s not run: the update was stopped" % sub]

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
    def test_a_local_git_is_left_to_finish(self, tmp_path):
        """A local command takes milliseconds and may hold `index.lock`:
        killed, it would leave the lock behind for the next run."""
        exe = tmp_path / "git"
        exe.write_text('#!/bin/sh\ntouch "%s/started"\nsleep 1\necho done\n'
                       % tmp_path, encoding="utf-8")
        exe.chmod(0o755)
        switch = gitutil.KillSwitch()
        out = []

        def call():
            with switch.bound():
                out.append(gitutil._exec([str(exe), "reset"], cwd=None,
                                         timeout=60, env=dict(os.environ)))
        t = threading.Thread(target=call)
        t.start()
        _wait_for(tmp_path / "started")
        switch.throw()
        t.join(30)
        assert [(p.returncode, p.stdout) for p in out] == [(0, "done\n")]

    def test_a_switch_thrown_between_spawn_and_watch_kills_the_child(
            self, monkeypatch):
        """The window between the pre-spawn check and registering the
        child: a throw landing there must not let the child run on."""
        switch = gitutil.KillSwitch()
        killed = []
        monkeypatch.setattr(gitutil, "_kill_tree", killed.append)

        class P:
            pid, returncode = 999999, None

            def __init__(self, *a, **k):
                switch.throw()

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def communicate(self, timeout=None):
                raise AssertionError("a cancelled git was waited on")
        monkeypatch.setattr(gitutil.subprocess, "Popen", P)
        with switch.bound(), pytest.raises(gitutil.Cancelled):
            gitutil._exec(["git", "fetch"], cwd=None, timeout=5, env={})
        assert len(killed) == 1

    def test_a_finished_child_is_not_signalled(self, monkeypatch):
        """Its pid may already belong to someone else."""
        signalled = []
        monkeypatch.setattr(gitutil, "_signal_tree", signalled.append)
        switch = gitutil.KillSwitch()

        class Done:
            returncode = 0

        class Live:
            returncode = None
        done, live = Done(), Live()
        assert switch._watch(done, "fetch") and switch._watch(live, "fetch")
        switch.throw()
        assert signalled == [live]

    def test_a_released_child_is_not_signalled(self, monkeypatch):
        signalled = []
        monkeypatch.setattr(gitutil, "_signal_tree", signalled.append)
        switch = gitutil.KillSwitch()

        class Live:
            returncode = None
        live = Live()
        switch._watch(live, "ls-remote")
        switch._release(live)
        switch.throw()
        assert signalled == []
        assert switch.thrown is True


def _exits(tmp_path, rc):
    """An executable that exits ``rc`` at once."""
    exe = tmp_path / "git"
    exe.write_text("#!/bin/sh\nexit %d\n" % rc, encoding="utf-8")
    exe.chmod(0o755)
    return exe


@pytest.mark.skipif(sys.platform == "win32",
                    reason="a POSIX shell script stands in for git")
class TestHeard:
    """A network git that exits 0 under a switch is its remote answering,
    and the switch says so the moment it ends -- not when the tap's whole
    update does, which a slow fetch after a quick probe can put a minute
    later, long enough for the host to be given up on in between."""

    @pytest.mark.parametrize("sub", NETWORK)
    def test_a_network_git_that_succeeds_is_heard(self, tmp_path, sub):
        heard = []
        switch = gitutil.KillSwitch(
            on_answer=lambda: heard.append(switch._lock.locked()))
        with switch.bound():
            proc = gitutil._exec([str(_exits(tmp_path, 0)), sub], cwd=None,
                                 timeout=30, env=dict(os.environ))
        assert proc.returncode == 0
        # Once, and with the switch's own lock free: the listener takes its
        # own lock, and the give-up holds that one while it throws this.
        assert heard == [False]

    @pytest.mark.parametrize("rc", [1, 128])
    def test_a_failure_is_not(self, tmp_path, rc):
        """A killed git fails with nothing on stderr too: only a success
        is sure to have come from the remote."""
        heard = []
        switch = gitutil.KillSwitch(on_answer=lambda: heard.append(1))
        with switch.bound():
            gitutil._exec([str(_exits(tmp_path, rc)), "ls-remote"], cwd=None,
                          timeout=30, env=dict(os.environ))
        assert heard == []

    def test_a_local_git_is_not(self, tmp_path):
        heard = []
        switch = gitutil.KillSwitch(on_answer=lambda: heard.append(1))
        with switch.bound():
            gitutil._exec([str(_exits(tmp_path, 0)), "reset"], cwd=None,
                          timeout=30, env=dict(os.environ))
        assert heard == []

    def test_a_switch_with_no_listener_is_fine(self, tmp_path):
        with gitutil.KillSwitch().bound():
            proc = gitutil._exec([str(_exits(tmp_path, 0)), "fetch"],
                                 cwd=None, timeout=30, env=dict(os.environ))
        assert proc.returncode == 0


class _Clock:
    """A `time` stand-in whose clock moves only when the fake git waits."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now


class _Waiting:
    """A child whose `communicate` times out ``waits`` times, then returns."""

    def __init__(self, clock, waits):
        self.clock, self.waits, self.slices = clock, waits, []

    def communicate(self, timeout=None):
        self.slices.append(timeout)
        if len(self.slices) <= self.waits:
            self.clock.now += timeout
            raise subprocess.TimeoutExpired("git", timeout)
        return "out", "err"


class TestCommunicate:
    """A kill that lands while git is forking misses the child being born,
    which then holds the pipes open: measured on macOS, 26 of 200 throws
    right at start left the child running. The waiting thread kills again."""

    @pytest.fixture()
    def clock(self, monkeypatch):
        clock = _Clock()
        monkeypatch.setattr(gitutil, "time", clock)
        return clock

    @pytest.fixture()
    def signalled(self, monkeypatch):
        got = []
        monkeypatch.setattr(gitutil, "_signal_tree", got.append)
        return got

    def test_a_thrown_switch_kills_again_while_it_waits(self, clock,
                                                        signalled):
        switch = gitutil.KillSwitch()
        switch.thrown = True
        proc = _Waiting(clock, waits=2)
        assert gitutil._communicate(proc, 60, switch, "fetch") == ("out",
                                                                    "err")
        assert signalled == [proc, proc]
        assert proc.slices == [gitutil._RESIGNAL] * 3 == [0.2] * 3

    def test_an_unthrown_switch_only_waits(self, clock, signalled):
        proc = _Waiting(clock, waits=3)
        gitutil._communicate(proc, 60, gitutil.KillSwitch(), "ls-remote")
        assert signalled == []
        assert len(proc.slices) == 4

    def test_the_timeout_still_ends_the_wait(self, clock, signalled,
                                             monkeypatch):
        # Binary fractions, so the slices add up exactly.
        monkeypatch.setattr(gitutil, "_RESIGNAL", 0.25)
        proc = _Waiting(clock, waits=99)
        with pytest.raises(subprocess.TimeoutExpired):
            gitutil._communicate(proc, 1, gitutil.KillSwitch(), "fetch")
        assert proc.slices == [0.25] * 4
        assert clock.now == 1001.0

    def test_the_last_slice_is_what_is_left(self, clock, signalled,
                                            monkeypatch):
        monkeypatch.setattr(gitutil, "_RESIGNAL", 0.25)
        proc = _Waiting(clock, waits=99)
        with pytest.raises(subprocess.TimeoutExpired):
            gitutil._communicate(proc, 0.625, gitutil.KillSwitch(), "fetch")
        assert proc.slices == [0.25, 0.25, 0.125]

    @pytest.mark.parametrize("switch, sub", [
        (None, "fetch"), (gitutil.KillSwitch(), "reset")])
    def test_without_a_switch_or_for_a_local_git_it_waits_once(
            self, clock, signalled, switch, sub):
        proc = _Waiting(clock, waits=0)
        assert gitutil._communicate(proc, 37, switch, sub) == ("out", "err")
        assert proc.slices == [37]


class TestKilledFetch:
    """Ctrl-C now kills a fetch the pool used to wait out, and a killed git
    cannot remove the ``shallow.lock`` it took: every later fetch of that
    tap would fail on "Unable to create ... shallow.lock: File exists"."""

    @pytest.fixture()
    def repo(self, tmp_path, monkeypatch):
        (tmp_path / ".git").mkdir()
        monkeypatch.setattr(gitutil, "head_commit", lambda repo: "b" * 40)
        monkeypatch.setattr(gitutil, "follow_default_branch",
                            lambda repo: ("main", "a" * 40, True))
        return tmp_path

    def _fetch_dies(self, monkeypatch, repo, exc):
        def run(args, **kw):
            if "fetch" in args:
                (repo / ".git" / "shallow.lock").write_text("", encoding="utf-8")
                raise exc
            return FakeProc(0)
        monkeypatch.setattr(gitutil, "run", run)

    @pytest.mark.parametrize("exc", [
        gitutil.Cancelled("git fetch not run: the update was stopped"),
        gitutil.GitTimeout("git fetch timed out after 300s",
                           subcommand="fetch")])
    def test_a_killed_fetch_takes_its_lock_with_it(self, repo, monkeypatch,
                                                   exc):
        self._fetch_dies(monkeypatch, repo, exc)
        with pytest.raises(type(exc)):
            gitutil.pull(repo)
        assert not (repo / ".git" / "shallow.lock").exists()

    def test_a_lock_already_there_is_someone_elses(self, repo, monkeypatch):
        lock = repo / ".git" / "shallow.lock"
        lock.write_text("theirs", encoding="utf-8")
        self._fetch_dies(monkeypatch, repo, gitutil.Cancelled("x"))
        with pytest.raises(gitutil.Cancelled):
            gitutil.pull(repo)
        assert lock.read_text(encoding="utf-8") == ""   # git's write, not removed

    def test_a_fetch_that_fails_by_itself_is_left_alone(self, repo,
                                                        monkeypatch):
        """git removes its own lock when it exits; one left behind is not
        this fetch's to judge."""
        def run(args, **kw):
            if "fetch" in args:
                (repo / ".git" / "shallow.lock").write_text("", encoding="utf-8")
                return FakeProc(128, "", "fatal: couldn't find remote ref x\n")
            return FakeProc(0)
        monkeypatch.setattr(gitutil, "run", run)
        monkeypatch.setattr(gitutil, "remote_url", lambda repo: "o/r")
        with pytest.raises(BoostError):
            gitutil.pull(repo)
        assert (repo / ".git" / "shallow.lock").exists()


class TestKilledPinFetch:
    """The same for the fetch that puts a pinned tap back on its pin: it
    runs in `boost update`'s pool too, so Ctrl-C can now kill it."""

    SHA = "c" * 40

    @pytest.fixture()
    def repo(self, tmp_path):
        (tmp_path / ".git").mkdir()
        return tmp_path

    def _fetch_dies(self, monkeypatch, repo, exc):
        def run(args, **kw):
            if "fetch" in args:
                (repo / ".git" / "shallow.lock").write_text("", encoding="utf-8")
                raise exc
            return FakeProc(1)  # cat-file -e: the pinned commit is not here
        monkeypatch.setattr(gitutil, "run", run)

    @pytest.mark.parametrize("exc", [
        gitutil.Cancelled("git fetch not run: the update was stopped"),
        gitutil.GitTimeout("git fetch timed out after 300s",
                           subcommand="fetch")])
    def test_a_killed_fetch_takes_its_lock_with_it(self, repo, monkeypatch,
                                                   exc):
        self._fetch_dies(monkeypatch, repo, exc)
        with pytest.raises(type(exc)):
            gitutil.checkout_commit(repo, self.SHA)
        assert not (repo / ".git" / "shallow.lock").exists()

    def test_a_lock_already_there_is_someone_elses(self, repo, monkeypatch):
        lock = repo / ".git" / "shallow.lock"
        lock.write_text("theirs", encoding="utf-8")
        self._fetch_dies(monkeypatch, repo, gitutil.Cancelled("x"))
        with pytest.raises(gitutil.Cancelled):
            gitutil.checkout_commit(repo, self.SHA)
        assert lock.read_text(encoding="utf-8") == ""   # git's write, not removed
