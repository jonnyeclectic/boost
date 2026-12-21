# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost update` stops asking a host whose first wave of taps all failed to
reach it.

On a stalled network every tap waited its probe's timeout in turn -- 185 taps
in waves of 8 at 300 s each is about two hours -- then printed one failure
per tap. The rule pinned here: for each host, the first ``min(jobs, taps
there)`` taps to finish are its first wave; if every one of them failed to
reach the remote, the rest of that host's taps are not tried (and a probe
still running there is killed). One answer of any kind in that wave and the
run goes exactly as before. Taps that ask no remote -- pinned, the wheel
tap, a local path -- are no evidence either way and are never stopped.

`gitutil.pull` is stubbed with the exceptions the real one raises, so the
bookkeeping is tested without a network; the stall itself is exercised
end-to-end in tests/functional/test_update_unreachable.py.
"""
from __future__ import annotations

import os
import sys
import threading
import time

import pytest

from boost_cli.core import config, gitutil, paths, registry
from boost_cli.errors import BoostError

RESOLVE = "Could not resolve host: github.com"


def _unreachable(url):
    return gitutil.Unreachable(
        "git fetch failed: fatal: unable to access '%s/': %s"
        % (url, RESOLVE), cause=RESOLVE)


def _taps(sandbox, rows):
    """Configure ``rows`` (name, url[, pin]) as cloned taps."""
    cfg = {"taps": []}
    for row in rows:
        name, url = row[0], row[1]
        entry = {"name": name, "url": url, "curated": False}
        if len(row) > 2:
            entry["pin"] = row[2]
        cfg["taps"].append(entry)
        (paths.repos_dir() / name.replace("/", "__") / ".git").mkdir(
            parents=True)
    config.save(cfg)


class Pulls(list):
    """The taps `gitutil.pull` was called for, in call order; ``outcome``
    maps a tap to what its pull does: raise an exception, return a summary,
    or call a function that does either."""

    def __init__(self):
        super().__init__()
        self.outcome: dict = {}


@pytest.fixture()
def pulls(monkeypatch):
    """Stub `gitutil.pull` with the outcomes the test sets."""
    called = Pulls()
    lock = threading.Lock()

    def pull(repo, verify=None):
        name = repo.name.replace("__", "/")
        with lock:
            called.append(name)
        got = called.outcome.get(name, "already up to date")
        if callable(got) and not isinstance(got, BaseException):
            got = got()
        if isinstance(got, BaseException):
            raise got
        return got

    monkeypatch.setattr(gitutil, "pull", pull)
    return called


def _jobs(monkeypatch, n):
    monkeypatch.setenv("BOOST_TAP_JOBS", str(n))


GH = "https://github.com/o/r%02d.git"


class TestTheFirstWave:
    def test_one_unreachable_wave_stops_the_host(self, sandbox, pulls,
                                                 monkeypatch):
        _jobs(monkeypatch, 1)
        names = ["o/r%02d" % i for i in range(30)]
        _taps(sandbox, [(n, GH % i) for i, n in enumerate(names)])
        for i, n in enumerate(names):
            pulls.outcome[n] = _unreachable(GH % i)
        stopped: list = []
        results, failures = registry.update(stopped=stopped)
        # One worker, so the wave is one tap: asked once, then nobody.
        assert pulls == ["o/r00"]
        assert results == {}
        assert list(failures) == names
        assert failures["o/r00"] == _unreachable(GH % 0).message
        assert {failures[n] for n in names[1:]} == {
            "not checked: https://github.com looked unreachable"}
        assert stopped == [registry.Stopped(
            hosts=("https://github.com",), cause=RESOLVE, failed=("o/r00",),
            skipped=tuple(names[1:]), answered=False)]

    def test_the_wave_is_as_wide_as_the_pool(self, sandbox, pulls,
                                             monkeypatch):
        _jobs(monkeypatch, 4)
        names = ["o/r%02d" % i for i in range(30)]
        _taps(sandbox, [(n, GH % i) for i, n in enumerate(names)])
        for i, n in enumerate(names):
            pulls.outcome[n] = _unreachable(GH % i)
        stopped: list = []
        registry.update(stopped=stopped)
        (stop,) = stopped
        # Four had to fail before anything stopped; the three other workers
        # may each have started one more before the fourth failure landed.
        assert 4 <= len(pulls) <= 7
        assert len(stop.failed) == len(pulls)
        assert sorted(stop.failed + stop.skipped) == names
        assert set(stop.failed) == set(pulls)

    def test_an_answer_in_the_wave_keeps_todays_behaviour(self, sandbox,
                                                          pulls, monkeypatch):
        _jobs(monkeypatch, 1)
        names = ["o/r%02d" % i for i in range(6)]
        _taps(sandbox, [(n, GH % i) for i, n in enumerate(names)])
        for i, n in enumerate(names[1:], 1):
            pulls.outcome[n] = _unreachable(GH % i)
        stopped: list = []
        results, failures = registry.update(stopped=stopped)
        assert pulls == names
        assert results == {"o/r00": "already up to date"}
        assert failures == {n: _unreachable(GH % i).message
                            for i, n in enumerate(names) if i}
        assert stopped == []

    def test_a_refusal_in_the_wave_is_an_answer(self, sandbox, pulls,
                                                monkeypatch):
        """A 404 means the host is up: the rest are still tried."""
        _jobs(monkeypatch, 1)
        names = ["o/r%02d" % i for i in range(4)]
        _taps(sandbox, [(n, GH % i) for i, n in enumerate(names)])
        pulls.outcome["o/r00"] = BoostError(
            "o/r00: repository not found or private")
        for i, n in enumerate(names[1:], 1):
            pulls.outcome[n] = _unreachable(GH % i)
        stopped: list = []
        _, failures = registry.update(stopped=stopped)
        assert pulls == names
        assert stopped == []
        assert failures["o/r00"] == "o/r00: repository not found or private"

    def test_a_wave_needs_every_tap_in_it_to_fail(self, sandbox, pulls,
                                                  monkeypatch):
        """Three taps, a pool of four: the wave is all three, so two
        failures and a success are not a stop, whatever order they land."""
        _jobs(monkeypatch, 4)
        names = ["o/r%02d" % i for i in range(3)]
        _taps(sandbox, [(n, GH % i) for i, n in enumerate(names)])
        pulls.outcome["o/r00"] = _unreachable(GH % 0)
        pulls.outcome["o/r01"] = _unreachable(GH % 1)
        stopped: list = []
        results, _ = registry.update(stopped=stopped)
        assert sorted(pulls) == names
        assert results == {"o/r02": "already up to date"}
        assert stopped == []

    def test_a_small_host_stops_after_all_its_taps(self, sandbox, pulls,
                                                   monkeypatch):
        _jobs(monkeypatch, 8)
        names = ["o/r00", "o/r01"]
        _taps(sandbox, [(n, GH % i) for i, n in enumerate(names)])
        for i, n in enumerate(names):
            pulls.outcome[n] = _unreachable(GH % i)
        stopped: list = []
        registry.update(stopped=stopped)
        assert sorted(pulls) == names
        assert [(s.hosts, sorted(s.failed), s.skipped) for s in stopped] == [
            (("https://github.com",), names, ())]


class TestTimeouts:
    @pytest.mark.parametrize("sub", ["ls-remote", "fetch", "clone"])
    def test_a_network_timeout_counts(self, sandbox, pulls, monkeypatch, sub):
        _jobs(monkeypatch, 1)
        _taps(sandbox, [("o/r00", GH % 0), ("o/r01", GH % 1)])
        msg = "git %s timed out after 20s" % sub
        pulls.outcome["o/r00"] = gitutil.GitTimeout(msg, subcommand=sub)
        stopped: list = []
        registry.update(stopped=stopped)
        assert pulls == ["o/r00"]
        assert [s.cause for s in stopped] == [msg]

    def test_a_local_timeout_does_not(self, sandbox, pulls, monkeypatch):
        _jobs(monkeypatch, 1)
        _taps(sandbox, [("o/r00", GH % 0), ("o/r01", GH % 1)])
        pulls.outcome["o/r00"] = gitutil.GitTimeout(
            "git reset timed out after 300s", subcommand="reset")
        stopped: list = []
        registry.update(stopped=stopped)
        assert pulls == ["o/r00", "o/r01"]
        assert stopped == []


class TestOnlyRemoteTapsAreEvidence:
    def test_pinned_and_local_taps_neither_count_nor_stop(
            self, sandbox, pulls, monkeypatch, tmp_path):
        """On a real install 285 of 470 taps are pinned: they finish first
        and must not read as the network answering. The local tap that
        pulled is work done all the same, so the run is not one that
        refreshed nothing (:class:`TestWorkThatAsksNoRemote`)."""
        _jobs(monkeypatch, 1)
        monkeypatch.setattr(registry, "off_pin", lambda tap: None)
        local = tmp_path / "local-src"
        local.mkdir()
        rows = [("p/%d" % i, "https://github.com/p/%d.git" % i, "a" * 40)
                for i in range(3)]
        rows += [("local", str(local)), ("o/r00", GH % 0), ("o/r01", GH % 1),
                 ("o/r02", GH % 2)]
        _taps(sandbox, rows)
        for i in range(3):
            pulls.outcome["o/r%02d" % i] = _unreachable(GH % i)
        stopped: list = []
        results, failures = registry.update(stopped=stopped)
        assert pulls == ["local", "o/r00"]
        assert results == {**{"p/%d" % i: "pinned at aaaaaaa (skipped)"
                              for i in range(3)},
                           "local": "already up to date"}
        assert failures == {
            "o/r00": _unreachable(GH % 0).message,
            "o/r01": "not checked: https://github.com looked unreachable",
            "o/r02": "not checked: https://github.com looked unreachable"}
        assert stopped == [registry.Stopped(
            ("https://github.com",), RESOLVE, ("o/r00",), ("o/r01", "o/r02"),
            answered=True)]

    def test_remote_host(self, sandbox):
        """The wave is per transport too: a firewall that drops port 22
        says nothing about https to the same host."""
        tap = registry.Tap
        assert registry._remote_host(
            tap(name="a", url="https://GitHub.com/o/r.git"), False) == (
            "https://github.com")
        assert registry._remote_host(
            tap(name="a", url="HTTP://github.com/o/r.git"), False) == (
            "http://github.com")
        assert registry._remote_host(
            tap(name="a", url="git@gitlab.example:o/r.git"), False) == (
            "ssh://gitlab.example")
        assert registry._remote_host(
            tap(name="a", url="ssh://git@gitlab.example:2222/o/r.git"),
            False) == "ssh://gitlab.example:2222"
        assert registry._remote_host(
            tap(name="a", url="file:///srv/o/r.git"), False) == ""
        assert registry._remote_host(tap(name="a", url="/srv/r"), False) == ""
        assert registry._remote_host(
            tap(name="a", url="file:///srv/r"), False) == ""
        assert registry._remote_host(
            tap(name="b", url=registry.WHEEL_SCHEME + "boost"), False) == ""


class TestHostsAreJudgedApart:
    def test_a_dead_host_does_not_stop_a_live_one(self, sandbox, pulls,
                                                  monkeypatch):
        """A refused connection fails in 0 ms and a healthy probe takes
        0.4 s, so a dead host can fill the first completions on its own."""
        _jobs(monkeypatch, 1)
        dead = ["d/%d" % i for i in range(5)]
        live = ["o/r%02d" % i for i in range(5)]
        rows = [(n, "https://dead.example/%s.git" % n) for n in dead]
        rows += [(n, GH % i) for i, n in enumerate(live)]
        _taps(sandbox, rows)
        for n in dead:
            pulls.outcome[n] = _unreachable("https://dead.example/" + n)
        stopped: list = []
        results, failures = registry.update(stopped=stopped)
        assert pulls == ["d/0", *live]
        assert results == dict.fromkeys(live, "already up to date")
        assert list(failures) == dead
        assert stopped == [registry.Stopped(
            ("https://dead.example",), RESOLVE, ("d/0",), tuple(dead[1:]),
            answered=True)]
        assert failures["d/1"] == (
            "not checked: https://dead.example looked unreachable")


class TestAfterTheStop:
    def test_the_cause_is_the_first_hosts(self, sandbox, pulls, monkeypatch):
        _jobs(monkeypatch, 1)
        _taps(sandbox, [("a/1", "https://a.example/1.git"),
                        ("b/1", "https://b.example/1.git"),
                        ("a/2", "https://a.example/2.git"),
                        ("b/2", "https://b.example/2.git")])
        pulls.outcome["a/1"] = gitutil.Unreachable("x", cause="A is gone")
        pulls.outcome["b/1"] = gitutil.Unreachable("y", cause="B is gone")
        stopped: list = []
        registry.update(stopped=stopped)
        assert stopped == [registry.Stopped(
            ("https://a.example", "https://b.example"), "A is gone",
            ("a/1", "b/1"), ("a/2", "b/2"), answered=False)]

    def test_a_tap_that_answers_after_the_stop_still_counts(
            self, sandbox, pulls, monkeypatch):
        """Two workers, four taps on one host: r02 is already running when
        the wave fills and gets its answer after the stop; r03 starts after
        it and is not tried."""
        _jobs(monkeypatch, 2)
        names = ["o/r00", "o/r01", "o/r02", "o/r03"]
        _taps(sandbox, [(n, GH % i) for i, n in enumerate(names)])
        running = threading.Event()

        def late():
            switch = gitutil._bound_switch()
            running.set()
            deadline = time.monotonic() + 20
            while not switch.thrown and time.monotonic() < deadline:
                time.sleep(0.01)
            return "already up to date"

        def second():
            assert running.wait(20)
            return _unreachable(GH % 1)
        pulls.outcome.update({"o/r00": _unreachable(GH % 0), "o/r01": second,
                              "o/r02": late})
        stopped: list = []
        results, failures = registry.update(stopped=stopped)
        assert sorted(pulls) == ["o/r00", "o/r01", "o/r02"]
        assert results == {"o/r02": "already up to date"}
        assert sorted(failures) == ["o/r00", "o/r01", "o/r03"]
        assert stopped == [registry.Stopped(
            ("https://github.com",), RESOLVE, ("o/r00", "o/r01"), ("o/r03",),
            answered=True)]


class TestTheRecord:
    """:class:`registry._Reach` fed by hand, where the order of finishing
    is the test's to choose."""

    def test_a_host_s_cause_is_its_first_failure(self, sandbox):
        _taps(sandbox, [("o/r00", GH % 0), ("o/r01", GH % 1),
                        ("o/r02", GH % 2)])
        reach = registry._Reach(registry.list_taps(), 2, False)
        reach.saw("o/r01", "first")
        reach.saw("o/r00", "second")
        reach.skip("o/r02")
        assert reach.stopped(["o/r00", "o/r01", "o/r02"]) == registry.Stopped(
            ("https://github.com",), "first", ("o/r00", "o/r01"), ("o/r02",),
            answered=False)


    def test_a_host_goes_down_and_its_switch_is_thrown_in_one_step(
            self, sandbox, monkeypatch):
        """A worker finishing a tap just after the wave filled records it,
        then checks the switch before its next tap. Thrown after the lock
        was let go, the switch could still read unthrown there, and that
        worker would start one more probe on a host already given up on."""
        _taps(sandbox, [("o/r00", GH % 0), ("o/r01", GH % 1)])
        reach = registry._Reach(registry.list_taps(), 1, False)
        switch = reach.switch("o/r00")
        held = []
        real = switch.throw

        def throw():
            held.append(reach._lock.locked())
            real()
        monkeypatch.setattr(switch, "throw", throw)
        reach.saw("o/r00", "gone")
        assert held == [True]
        assert switch.thrown


class TestAMixedRunIsTodays:
    """A host given up on with nothing skipped, while other remotes
    answered, changes nothing: one dead tap among live ones still reads as
    that tap's failure, with today's exit code and refresh stamp."""

    def test_one_dead_tap_among_live_ones_is_reported_as_today(
            self, sandbox, pulls, monkeypatch):
        _jobs(monkeypatch, 4)
        live = ["o/r%02d" % i for i in range(6)]
        _taps(sandbox, [("d/0", "https://dead.example/d/0.git"),
                        *((n, GH % i) for i, n in enumerate(live))])
        pulls.outcome["d/0"] = _unreachable("https://dead.example/d/0.git")
        stopped: list = []
        results, failures = registry.update(stopped=stopped)
        assert stopped == []
        assert results == dict.fromkeys(live, "already up to date")
        assert failures == {
            "d/0": _unreachable("https://dead.example/d/0.git").message}
        assert paths.tap_refresh_marker().exists()

    def test_skipping_some_while_others_answer_keeps_the_stamp(
            self, sandbox, pulls, monkeypatch):
        _jobs(monkeypatch, 1)
        _taps(sandbox, [("d/0", "https://dead.example/d/0.git"),
                        ("d/1", "https://dead.example/d/1.git"),
                        ("o/r00", GH % 0)])
        pulls.outcome["d/0"] = _unreachable("https://dead.example/d/0.git")
        stopped: list = []
        registry.update(stopped=stopped)
        assert [(s.skipped, s.answered) for s in stopped] == [(("d/1",), True)]
        assert paths.tap_refresh_marker().exists()

    def test_only_a_host_with_taps_skipped_joins_the_line(
            self, sandbox, pulls, monkeypatch):
        """a.example failed its one tap and skipped none: its failure is
        reported as today. dead.example skipped one: it is the line, with
        its own cause."""
        _jobs(monkeypatch, 1)
        _taps(sandbox, [("a/0", "https://a.example/0.git"),
                        ("d/0", "https://dead.example/0.git"),
                        ("d/1", "https://dead.example/1.git"),
                        ("o/r00", GH % 0)])
        a_gone = gitutil.Unreachable("git fetch failed: A", cause="A gone")
        pulls.outcome.update({"a/0": a_gone,
                              "d/0": _unreachable("https://dead.example")})
        stopped: list = []
        results, failures = registry.update(stopped=stopped)
        assert pulls == ["a/0", "d/0", "o/r00"]
        assert results == {"o/r00": "already up to date"}
        assert failures == {
            "a/0": "git fetch failed: A",
            "d/0": _unreachable("https://dead.example").message,
            "d/1": "not checked: https://dead.example looked unreachable"}
        assert stopped == [registry.Stopped(
            ("https://dead.example",), RESOLVE, ("d/0",), ("d/1",),
            answered=True)]

    def test_ssh_refused_does_not_stop_https_to_the_same_host(
            self, sandbox, pulls, monkeypatch):
        _jobs(monkeypatch, 1)
        ssh = ["s/%d" % i for i in range(3)]
        _taps(sandbox, [*((n, "git@github.com:%s.git" % n) for n in ssh),
                        ("o/r00", GH % 0), ("o/r01", GH % 1)])
        refused = gitutil.Unreachable(
            "git fetch failed: fatal: Could not read from remote "
            "repository.", cause="ssh: connect to host github.com port 22: "
            "Connection refused")
        for n in ssh:
            pulls.outcome[n] = refused
        stopped: list = []
        results, _ = registry.update(stopped=stopped)
        assert pulls == ["s/0", "o/r00", "o/r01"]
        assert sorted(results) == ["o/r00", "o/r01"]
        assert [(s.hosts, s.skipped) for s in stopped] == [
            (("ssh://github.com",), ("s/1", "s/2"))]


class TestRefreshStamp:
    def test_a_stopped_sweep_does_not_count_as_refreshed(self, sandbox, pulls,
                                                         monkeypatch):
        _jobs(monkeypatch, 1)
        monkeypatch.setattr(registry, "off_pin", lambda tap: None)
        _taps(sandbox, [("p/0", "https://github.com/p/0.git", "a" * 40),
                        ("o/r00", GH % 0), ("o/r01", GH % 1)])
        pulls.outcome["o/r00"] = _unreachable(GH % 0)
        registry.update()
        assert not paths.tap_refresh_marker().exists()

    def test_an_unstopped_one_still_does(self, sandbox, pulls, monkeypatch):
        _jobs(monkeypatch, 1)
        _taps(sandbox, [("o/r00", GH % 0)])
        registry.update()
        assert paths.tap_refresh_marker().exists()


class TestTheLine:
    def test_it_names_the_hosts_the_cause_and_the_counts(self):
        stop = registry.Stopped(("https://github.com", "ssh://gitlab.com"),
                                RESOLVE, ("a", "b"), ("c", "d", "e"), False)
        assert stop.line() == (
            "could not reach https://github.com, ssh://gitlab.com (%s) — 2 "
            "taps failed, "
            "3 taps not checked; run `boost update` again once the network "
            "is back" % RESOLVE)

    def test_one_of_each_is_singular(self):
        stop = registry.Stopped(("https://github.com",), RESOLVE, ("a",),
                                ("c",), False)
        assert stop.line() == (
            "could not reach https://github.com (%s) — 1 tap failed, 1 tap not "
            "checked; run `boost update` again once the network is back"
            % RESOLVE)


def _sleeper(tmp_path):
    """A `git` that records its pid per tap, then sleeps a minute."""
    exe = tmp_path / "git"
    # Written aside and renamed, so a reader never sees an empty pid file.
    exe.write_text('#!/bin/sh\necho $$ > "%(d)s/.started.$2" && '
                   'mv "%(d)s/.started.$2" "%(d)s/started.$2"\nsleep 60\n'
                   'touch "%(d)s/finished.$2"\n' % {"d": tmp_path},
                   encoding="utf-8")
    exe.chmod(0o755)
    return exe


def _probe(exe, name):
    """A pull that sits in a network probe until it is killed."""
    def probe():
        gitutil._exec([str(exe), "ls-remote", name.replace("/", "_")],
                      cwd=None, timeout=120, env=dict(os.environ))
        raise AssertionError("the probe for %s was not killed" % name)
    return probe


def _all_dead(tmp_path):
    """Every sleeper that started is gone, and none slept its minute."""
    started = sorted(tmp_path.glob("started.*"))
    for f in started:
        with pytest.raises(ProcessLookupError):
            os.kill(int(f.read_text(encoding="utf-8")), 0)
    assert list(tmp_path.glob("finished.*")) == []
    return [f.name.removeprefix("started.") for f in started]


def _wait_for(path, seconds=20.0):
    deadline = time.monotonic() + seconds
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert path.exists(), "%s never appeared" % path.name


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
class TestInFlight:
    def test_a_probe_still_running_on_a_stopped_host_is_killed(
            self, sandbox, pulls, monkeypatch, tmp_path):
        """Two workers, three taps on one host. r00 fails at once, r02
        takes its worker and sits in a probe, r01 fails once r02 is in the
        probe: the wave is full, and r02's probe must die rather than be
        waited on."""
        _jobs(monkeypatch, 2)
        exe = _sleeper(tmp_path)
        names = ["o/r00", "o/r01", "o/r02"]
        _taps(sandbox, [(n, GH % i) for i, n in enumerate(names)])

        def second():
            _wait_for(tmp_path / "started.o_r02")
            return _unreachable(GH % 1)
        pulls.outcome.update({"o/r00": _unreachable(GH % 0), "o/r01": second,
                              "o/r02": _probe(exe, "o/r02")})
        stopped: list = []
        _, failures = registry.update(stopped=stopped)
        assert _all_dead(tmp_path) == ["o_r02"]
        assert [(sorted(s.failed), s.skipped) for s in stopped] == [
            (["o/r00", "o/r01"], ("o/r02",))]
        assert failures["o/r02"] == (
            "not checked: https://github.com looked unreachable")

    def test_ctrl_c_kills_running_probes_and_starts_nothing_queued(
            self, sandbox, pulls, monkeypatch, tmp_path):
        """KeyboardInterrupt lands in the main thread; here r00's worker
        raises it, which the pool hands to the main thread the same way."""
        _jobs(monkeypatch, 2)
        exe = _sleeper(tmp_path)
        names = ["o/r%02d" % i for i in range(10)]
        _taps(sandbox, [(n, GH % i) for i, n in enumerate(names)])

        def interrupt():
            _wait_for(tmp_path / "started.o_r01")
            raise KeyboardInterrupt
        pulls.outcome.update({n: _probe(exe, n) for n in names})
        pulls.outcome["o/r00"] = interrupt
        with pytest.raises(KeyboardInterrupt):
            registry.update()
        started = _all_dead(tmp_path)
        assert "o_r01" in started
        # r00's worker may take r02 before the interrupt is handled; nothing
        # further back in the queue is started.
        assert {"o/r00", "o/r01"} <= set(pulls) <= {"o/r00", "o/r01",
                                                     "o/r02"}


def _remote(tmp_path):
    """A `git` whose ls-remote answers at once and whose fetch waits for a
    ``release`` file (30 s at most), recording its pid in ``fetch.pid`` and
    leaving ``fetched`` if it was released rather than killed."""
    exe = tmp_path / "git"
    exe.write_text(
        '#!/bin/sh\n'
        'case "$1" in\n'
        '  ls-remote) exit 0;;\n'
        '  fetch) echo $$ > "%(d)s/.fetch.pid"; '
        'mv "%(d)s/.fetch.pid" "%(d)s/fetch.pid"; i=0\n'
        '    while [ ! -e "%(d)s/release" ] && [ $i -lt 1500 ]; do\n'
        '      sleep 0.02; i=$((i+1)); done\n'
        '    [ -e "%(d)s/release" ] && touch "%(d)s/fetched"; exit 0;;\n'
        'esac\n'
        'exit 2\n' % {"d": tmp_path}, encoding="utf-8")
    exe.chmod(0o755)
    return exe


def _answers(exe, probed):
    """A pull whose probe answers, then whose fetch runs as long as ``exe``
    makes it -- real git calls, under the tap's switch."""
    def pull():
        env = dict(os.environ)
        gitutil._exec([str(exe), "ls-remote"], cwd=None, timeout=60, env=env)
        probed.set()
        gitutil._exec([str(exe), "fetch"], cwd=None, timeout=60, env=env)
        return "aaaaaaa → bbbbbbb"
    return pull


@pytest.mark.skipif(sys.platform == "win32",
                    reason="a POSIX shell script stands in for git")
class TestAnAnsweredHostIsNeverGivenUp:
    """An answer counts the moment a network git hears one, not when the
    tap's whole update returns. A tap whose probe answered and whose fetch
    took a while used to have its fetch killed once ``min(jobs, n)`` other
    taps on its host had failed to reach it: "not checked", a run that
    said no remote answered, exit 1 and no refresh stamp."""

    def test_a_slow_fetch_after_an_answered_probe_is_not_killed(
            self, sandbox, pulls, monkeypatch, tmp_path):
        """Three workers, four taps on one host. r00's probe answers; r01,
        r02 and r03 -- the whole first wave to finish -- fail to reach the
        host only after it has; r00's fetch is let go only once all three
        have been recorded, so the wave is full while it runs."""
        _jobs(monkeypatch, 3)
        exe = _remote(tmp_path)
        names = ["o/r%02d" % i for i in range(4)]
        _taps(sandbox, [(n, GH % i) for i, n in enumerate(names)])
        probed = threading.Event()
        recorded: list = []
        real = registry._Reach.saw

        def saw(self, name, cause, *args, **kwargs):
            real(self, name, cause, *args, **kwargs)
            if cause:
                recorded.append(name)
                if len(recorded) == 3:
                    (tmp_path / "release").touch()
        monkeypatch.setattr(registry._Reach, "saw", saw)

        def fails(i):
            def fail():
                assert probed.wait(20)
                return _unreachable(GH % i)
            return fail
        pulls.outcome.update({n: fails(i) for i, n in enumerate(names) if i})
        pulls.outcome["o/r00"] = _answers(exe, probed)
        stopped: list = []
        results, failures = registry.update(stopped=stopped)
        assert sorted(recorded) == names[1:]
        assert (tmp_path / "fetched").exists()
        assert results == {"o/r00": "aaaaaaa → bbbbbbb"}
        assert failures == {n: _unreachable(GH % i).message
                            for i, n in enumerate(names) if i}
        assert stopped == []
        assert paths.tap_refresh_marker().exists()

    def test_ctrl_c_still_kills_a_fetch_on_an_answered_host(
            self, sandbox, pulls, monkeypatch, tmp_path):
        """An answered host is never given up, but Ctrl-C is not a give-up:
        it stops everything, a fetch on a host that answered included.

        The interrupt is r00's, first in the pool's order, so the main
        thread meets it at once -- as it does a real Ctrl-C -- rather than
        after waiting on r01's result."""
        _jobs(monkeypatch, 2)
        exe = _remote(tmp_path)
        _taps(sandbox, [("o/r00", GH % 0), ("o/r01", GH % 1)])

        def interrupt():
            _wait_for(tmp_path / "fetch.pid")
            raise KeyboardInterrupt
        pulls.outcome.update({"o/r00": interrupt,
                              "o/r01": _answers(exe, threading.Event())})
        t0 = time.monotonic()
        with pytest.raises(KeyboardInterrupt):
            registry.update()
        # The fetch waits 30 s for a release that never comes.
        assert time.monotonic() - t0 < 10
        pid = int((tmp_path / "fetch.pid").read_text(encoding="utf-8"))
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
        assert not (tmp_path / "fetched").exists()


def _cloner(tmp_path, monkeypatch, probe="exit 0"):
    """Every git call runs a script instead, which logs its subcommand to
    ``calls``. ``ls-remote`` runs ``probe``; ``clone`` records its pid in
    ``clone.pid`` and waits for a ``release`` file (30 s at most), leaving
    ``cloned`` if it was released rather than killed. `_reclone` is one
    such clone, so what runs under the tap's switch is real git calls."""
    exe = tmp_path / "git"
    exe.write_text(
        '#!/bin/sh\n'
        'for a in "$@"; do case "$a" in ls-remote|clone) sub=$a; break;; '
        'esac; done\n'
        'echo "$sub" >> "%(d)s/calls"\n'
        'case "$sub" in\n'
        '  ls-remote) %(probe)s;;\n'
        '  clone) echo $$ > "%(d)s/.clone.pid"; '
        'mv "%(d)s/.clone.pid" "%(d)s/clone.pid"; i=0\n'
        '    while [ ! -e "%(d)s/release" ] && [ $i -lt 1500 ]; do\n'
        '      sleep 0.02; i=$((i+1)); done\n'
        '    [ -e "%(d)s/release" ] && touch "%(d)s/cloned"; exit 0;;\n'
        'esac\n'
        'exit 2\n' % {"d": tmp_path, "probe": probe}, encoding="utf-8")
    exe.chmod(0o755)
    real = gitutil._exec
    monkeypatch.setattr(gitutil, "_exec", lambda argv, **kw: real(
        [str(exe), *argv[1:]], **kw))
    monkeypatch.setattr(registry, "_reclone", lambda tap, pin: gitutil.run(
        ["clone", "--", tap.url, str(tap.path)], timeout=60))

    def calls():
        log = tmp_path / "calls"
        return log.read_text(encoding="utf-8").split() if log.exists() else []
    return calls


def _uncloned(name, url):
    """Add a tap that has no clone yet, first in the run's order."""
    config.mutate(lambda cfg: cfg["taps"].insert(
        0, {"name": name, "url": url, "curated": False}))


@pytest.mark.skipif(sys.platform == "win32",
                    reason="a POSIX shell script stands in for git")
class TestAnUnclonedTapIsProbedFirst:
    """A tap with no clone is cloned, and `git clone` has no probe: nothing
    counted as the remote answering until the clone exited 0. A remote that
    sent its refs and was slow with the pack had the clone killed once
    ``min(jobs, n)`` stalled siblings filled the wave -- "not checked", no
    remote answered, exit 1 and no stamp, where base cloned and exited 0.
    And on a stalled network the clone waited its 600 s."""

    def test_its_answer_keeps_a_slow_clone_alive(self, sandbox, pulls,
                                                 monkeypatch, tmp_path):
        """Three workers, four taps on one host. r00 has no clone. Its
        siblings -- the whole first wave to finish -- fail to reach the
        host only once r00's clone is running, and the clone is let go
        only once all three have been recorded."""
        _jobs(monkeypatch, 3)
        calls = _cloner(tmp_path, monkeypatch)
        names = ["o/r%02d" % i for i in range(4)]
        _taps(sandbox, [(n, GH % i) for i, n in enumerate(names) if i])
        _uncloned("o/r00", GH % 0)
        recorded: list = []
        real = registry._Reach.saw

        def saw(self, name, cause, *args, **kwargs):
            real(self, name, cause, *args, **kwargs)
            if cause:
                recorded.append(name)
                if len(recorded) == 3:
                    (tmp_path / "release").touch()
        monkeypatch.setattr(registry._Reach, "saw", saw)

        def fails(i):
            def fail():
                _wait_for(tmp_path / "clone.pid")
                return _unreachable(GH % i)
            return fail
        pulls.outcome.update({n: fails(i) for i, n in enumerate(names) if i})
        stopped: list = []
        results, failures = registry.update(stopped=stopped)
        assert results == {"o/r00": "cloned"}
        assert (tmp_path / "cloned").exists()
        assert sorted(recorded) == names[1:]
        assert calls() == ["ls-remote", "clone"]
        assert failures == {n: _unreachable(GH % i).message
                            for i, n in enumerate(names) if i}
        assert stopped == []
        assert paths.tap_refresh_marker().exists()

    def test_an_unreachable_remote_is_not_cloned(self, sandbox, pulls,
                                                 monkeypatch, tmp_path):
        """The tap reads as base's clone failing, git's line and all."""
        _jobs(monkeypatch, 1)
        calls = _cloner(tmp_path, monkeypatch, probe=(
            "echo \"fatal: unable to access '$3/': %s\" >&2; exit 128"
            % RESOLVE))
        _taps(sandbox, [])
        _uncloned("o/r00", GH % 0)
        _uncloned("o/r01", GH % 1)
        stopped: list = []
        results, failures = registry.update(stopped=stopped)
        assert calls() == ["ls-remote"]
        assert results == {}
        assert failures["o/r01"] == (
            "git clone failed: fatal: unable to access '%s/': %s"
            % (GH % 1, RESOLVE))
        assert stopped == [registry.Stopped(
            ("https://github.com",), RESOLVE, ("o/r01",), ("o/r00",),
            answered=False)]

    def test_a_stalled_remote_costs_the_probe_s_timeout_not_the_clone_s(
            self, sandbox, pulls, monkeypatch, tmp_path):
        _jobs(monkeypatch, 1)
        monkeypatch.setattr(gitutil, "PROBE_TIMEOUT", 1)
        calls = _cloner(tmp_path, monkeypatch, probe="sleep 60")
        _taps(sandbox, [])
        _uncloned("o/r00", GH % 0)
        _uncloned("o/r01", GH % 1)
        t0 = time.monotonic()
        stopped: list = []
        _, failures = registry.update(stopped=stopped)
        assert time.monotonic() - t0 < 30
        assert calls() == ["ls-remote"]
        assert failures["o/r01"] == "git ls-remote timed out after 1s"
        assert [(s.failed, s.skipped) for s in stopped] == [
            (("o/r01",), ("o/r00",))]

    @pytest.mark.parametrize("url", ["path", "file"])
    def test_a_tap_that_asks_no_remote_is_not_probed(
            self, sandbox, pulls, monkeypatch, tmp_path, url):
        """A local path says nothing about any network: it is cloned as
        before, with nothing in front of it."""
        _jobs(monkeypatch, 1)
        calls = _cloner(tmp_path, monkeypatch)
        (tmp_path / "release").touch()
        src = tmp_path / "src"
        src.mkdir()
        _taps(sandbox, [])
        _uncloned("local", str(src) if url == "path" else src.as_uri())
        results, _ = registry.update()
        assert calls() == ["clone"]
        assert results == {"local": "cloned"}


@pytest.mark.skipif(sys.platform == "win32",
                    reason="a POSIX shell script stands in for git")
class TestTheOrderOfAnswerAndGiveUp:
    """:class:`registry._Reach` fed by hand. An answer and a full wave of
    failures are ordered by one lock: whichever lands first decides."""

    @pytest.fixture()
    def reach(self, sandbox):
        _taps(sandbox, [("o/r00", GH % 0), ("o/r01", GH % 1),
                        ("o/r02", GH % 2)])
        return registry._Reach(registry.list_taps(), 2, False)

    def _probe(self, reach, tmp_path):
        """r00's probe, a real git call that exits 0 under its switch."""
        exe = tmp_path / "git"
        exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        exe.chmod(0o755)
        with reach.switch("o/r00").bound():
            gitutil._exec([str(exe), "ls-remote"], cwd=None, timeout=30,
                          env=dict(os.environ))

    def test_an_answer_first_and_the_host_is_never_given_up(self, reach,
                                                            tmp_path):
        self._probe(reach, tmp_path)
        reach.saw("o/r01", "gone")
        reach.saw("o/r02", "gone")
        assert reach.down == []
        assert not reach.switch("o/r00").thrown
        assert reach.stopped(["o/r00", "o/r01", "o/r02"]) is None

    def test_the_answer_needs_no_tap_to_have_finished(self, reach, tmp_path):
        """Nothing has returned from its update yet, and the run has
        already been answered."""
        self._probe(reach, tmp_path)
        assert reach.answered is True

    def test_a_full_wave_first_and_a_late_answer_takes_nothing_back(
            self, reach):
        """The host's other taps are already killed and its next git is
        refused, so an answer landing after the give-up changes nothing:
        the host stays down and the run still answered nothing."""
        reach.saw("o/r01", "gone")
        reach.saw("o/r02", "gone")
        switch = reach.switch("o/r00")
        assert switch.thrown
        switch.heard()
        assert reach.down == ["https://github.com"]
        assert reach.answered is False
        assert reach.stopped(["o/r00", "o/r01", "o/r02"]) == registry.Stopped(
            ("https://github.com",), "gone", ("o/r01", "o/r02"), (),
            answered=False)

    def test_a_tap_that_asks_no_remote_has_no_listener(self, sandbox,
                                                       tmp_path):
        """A local tap's fetch succeeding is not a remote answering."""
        local = tmp_path / "src"
        local.mkdir()
        _taps(sandbox, [("local", str(local)), ("o/r00", GH % 0)])
        reach = registry._Reach(registry.list_taps(), 1, False)
        exe = tmp_path / "git"
        exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        exe.chmod(0o755)
        with reach.switch("local").bound():
            gitutil._exec([str(exe), "fetch"], cwd=None, timeout=30,
                          env=dict(os.environ))
        assert reach.answered is False
        reach.saw("o/r00", "gone")
        assert reach.down == ["https://github.com"]


class TestWorkThatAsksNoRemote:
    """A run whose every network tap sat on a host given up on still did
    something if a local-path or ``file://`` tap pulled, or boost's own tap
    was re-copied from the wheel: today's exit code and refresh stamp, and
    a dead host with nothing skipped reads as its taps' own failures. Only a
    pin held still is no work at all -- "no remote answered" is for a run
    that refreshed nothing."""

    def _dead(self, sandbox, monkeypatch, extra, n=3):
        _jobs(monkeypatch, 1)
        _taps(sandbox, [*extra, *(("o/r%02d" % i, GH % i)
                                  for i in range(n))])

    @pytest.fixture()
    def local(self, tmp_path):
        path = tmp_path / "local-src"
        path.mkdir()
        return path

    @pytest.mark.parametrize("url", ["path", "file"])
    def test_a_local_tap_that_pulled_is_work(self, sandbox, pulls,
                                             monkeypatch, local, url):
        src = str(local) if url == "path" else local.as_uri()
        self._dead(sandbox, monkeypatch, [("local", src)])
        pulls.outcome["o/r00"] = _unreachable(GH % 0)
        stopped: list = []
        results, _ = registry.update(stopped=stopped)
        assert results == {"local": "already up to date"}
        assert stopped == [registry.Stopped(
            ("https://github.com",), RESOLVE, ("o/r00",), ("o/r01", "o/r02"),
            answered=True)]
        assert paths.tap_refresh_marker().exists()

    @pytest.mark.parametrize("pin, summary", [
        (None, "cloned"), ("a" * 40, "cloned at aaaaaaa")])
    def test_a_local_tap_cloned_is_work(self, sandbox, pulls, monkeypatch,
                                        local, pin, summary):
        """A local tap with no clone yet is cloned, pinned or not."""
        monkeypatch.setattr(registry, "_reclone", lambda tap, at: None)
        self._dead(sandbox, monkeypatch, [])
        row = {"name": "local", "url": str(local), "curated": False}
        if pin:
            row["pin"] = pin
        config.mutate(lambda cfg: cfg["taps"].insert(0, row))
        pulls.outcome["o/r00"] = _unreachable(GH % 0)
        stopped: list = []
        results, _ = registry.update(stopped=stopped)
        assert results == {"local": summary}
        assert [s.answered for s in stopped] == [True]
        assert paths.tap_refresh_marker().exists()

    def test_the_wheel_tap_refreshed_is_work(self, sandbox, pulls,
                                             monkeypatch):
        from boost_cli.core import builtin
        self._dead(sandbox, monkeypatch,
                   [(builtin.BUILTIN_TAP, builtin.BUILTIN_URL)])
        pulls.outcome["o/r00"] = _unreachable(GH % 0)
        stopped: list = []
        results, _ = registry.update(stopped=stopped)
        assert results == {
            builtin.BUILTIN_TAP: "refreshed from the installed package"}
        assert [s.answered for s in stopped] == [True]
        assert paths.tap_refresh_marker().exists()

    def test_a_pin_put_back_is_work(self, sandbox, pulls, monkeypatch):
        monkeypatch.setattr(registry, "off_pin", lambda tap: "b" * 40)
        monkeypatch.setattr(gitutil, "checkout_commit",
                            lambda *a, **k: None)
        self._dead(sandbox, monkeypatch,
                   [("p/0", "https://github.com/p/0.git", "a" * 40)])
        pulls.outcome["o/r00"] = _unreachable(GH % 0)
        stopped: list = []
        results, _ = registry.update(stopped=stopped)
        assert results == {"p/0": "bbbbbbb → aaaaaaa (back on its pin)"}
        assert [s.answered for s in stopped] == [True]
        assert paths.tap_refresh_marker().exists()

    def test_a_pin_held_still_is_not(self, sandbox, pulls, monkeypatch):
        monkeypatch.setattr(registry, "off_pin", lambda tap: None)
        self._dead(sandbox, monkeypatch,
                   [("p/0", "https://github.com/p/0.git", "a" * 40)])
        pulls.outcome["o/r00"] = _unreachable(GH % 0)
        stopped: list = []
        results, _ = registry.update(stopped=stopped)
        assert results == {"p/0": "pinned at aaaaaaa (skipped)"}
        assert [s.answered for s in stopped] == [False]
        assert not paths.tap_refresh_marker().exists()

    def test_a_local_tap_that_failed_is_not(self, sandbox, pulls,
                                            monkeypatch, local):
        self._dead(sandbox, monkeypatch, [("local", str(local))])
        pulls.outcome["local"] = BoostError("git fetch failed: not a repo")
        pulls.outcome["o/r00"] = _unreachable(GH % 0)
        stopped: list = []
        results, _ = registry.update(stopped=stopped)
        assert results == {}
        assert [s.answered for s in stopped] == [False]
        assert not paths.tap_refresh_marker().exists()

    def test_one_dead_remote_beside_local_work_reads_as_today(
            self, sandbox, pulls, monkeypatch, local):
        """The only network tap, on a dead self-hosted remote: one tap is
        no evidence the network is down, and the local tap refreshed."""
        _jobs(monkeypatch, 1)
        _taps(sandbox, [("local", str(local)),
                        ("d/0", "https://git.dead.example/d/0.git")])
        dead = _unreachable("https://git.dead.example/d/0.git")
        pulls.outcome["d/0"] = dead
        stopped: list = []
        results, failures = registry.update(stopped=stopped)
        assert stopped == []
        assert results == {"local": "already up to date"}
        assert failures == {"d/0": dead.message}
        assert paths.tap_refresh_marker().exists()
