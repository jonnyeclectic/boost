# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost update` on a network that is down: one line, and over quickly.

A fake `git` first on PATH plays the remote -- failing at once the way git
does against a closed port, or hanging the way it does behind a stalled
proxy -- and hands every local subcommand to the real git, so the clones,
config and catalog are real. Before: thirty failures and "drop a dead one
with `boost untap`" for a refused connection; for a stall, every tap waited
out its probe in turn (30 taps measured 1201 s at the 300 s default), and
Ctrl-C at 5 s still took 301 s to exit.
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from boost_cli.core import config, gitutil, paths, registry

pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="a POSIX shell script stands in for git")

ROOT = Path(__file__).resolve().parents[2]

REFUSED = ("fatal: unable to access 'https://github.com/o/r.git/': Failed to "
           "connect to github.com port 443 after 0 ms: Couldn't connect to "
           "server")

#: How a full `boost update` closes when no tap was refreshed: plain, not
#: the green check mark of a run that did its job.
NOTHING_REFRESHED = "\n  no tap was refreshed\n"


def _fake_git(bin_dir: Path, log: Path, remote: str) -> None:
    """Put a `git` on PATH whose ls-remote/fetch/clone ``remote`` does.

    ``remote`` is shell run in place of the network subcommand; the real git
    answers everything else. Each network call appends to ``log`` and leaves
    ``started.<n>`` (holding its pid, renamed into place so it is never
    seen empty) and, if it ever ends on its own,
    ``finished.<n>`` beside it. A clone whose origin names ``/live/`` is a
    remote that answers: its probe reports the clone's own branch and HEAD,
    so the update finds it current and needs no fetch.
    """
    real = shutil.which("git")
    bin_dir.mkdir()
    script = bin_dir / "git"
    script.write_text(
        "#!/bin/sh\n"
        'sub=""\n'
        'for a in "$@"; do case "$a" in ls-remote|fetch|clone) sub=$a; '
        "break;; esac; done\n"
        'if [ -z "$sub" ]; then exec "%s" "$@"; fi\n'
        'echo "$sub" >> "%s"\n'
        'if [ "$1" = -C ] && [ "$sub" = ls-remote ]; then\n'
        '  case "$("%s" -C "$2" remote get-url origin)" in */live/*)\n'
        '    printf "ref: refs/heads/%%s\\tHEAD\\n%%s\\tHEAD\\n" '
        '"$("%s" -C "$2" rev-parse --abbrev-ref HEAD)" '
        '"$("%s" -C "$2" rev-parse HEAD)"; exit 0;;\n'
        "  esac\n"
        "fi\n"
        'n=$$\n'
        # Written aside and renamed: a fake killed between the redirect's
        # open and its write would leave an empty marker for _all_dead.
        'echo $$ > "%s/.started.$n" && mv "%s/.started.$n" "%s/started.$n"\n'
        "%s\n"
        'status=$?\n'
        'touch "%s/finished.$n"\n'
        "exit $status\n"
        % (real, log, real, real, real, log.parent, log.parent, log.parent,
           remote, log.parent),
        encoding="utf-8")
    script.chmod(0o755)


def _clones(urls: dict[str, str]) -> list[dict]:
    """A real clone per ``{name: url}``, copied from the tapped fixture."""
    src = next(p for p in paths.repos_dir().iterdir() if p.is_dir())
    rows = []
    for name, url in urls.items():
        dest = paths.repos_dir() / name.replace("/", "__")
        shutil.copytree(src, dest, symlinks=True)
        subprocess.run(["git", "-C", str(dest), "remote", "set-url", "origin",
                        url], check=True, capture_output=True)
        rows.append({"name": name, "url": url, "curated": False})
    return rows


def _pinned() -> dict:
    """The tapped fixture's row, pinned where its clone is."""
    row = dict(config.load()["taps"][0])
    row["pin"] = gitutil.head_commit(registry.get(row["name"]).path)
    return row


@pytest.fixture()
def state(tmp_path, monkeypatch):
    """Where the fake git keeps its log and markers; four workers."""
    monkeypatch.setenv("BOOST_TAP_JOBS", "4")
    path = tmp_path / "fake-git"
    path.mkdir()
    return path


@pytest.fixture()
def thirty(boost, tapped, state):
    """Thirty github.com taps with real clones, plus one pinned tap."""
    rows = _clones({"o/r%02d" % i: "https://github.com/o/r%02d.git" % i
                    for i in range(30)})
    config.save({"taps": [_pinned(), *rows]})
    return state


def _use(monkeypatch, state: Path, remote: str) -> Path:
    log = state / "network.log"
    log.touch()
    _fake_git(state / "bin", log, remote)
    monkeypatch.setenv("PATH", "%s%s%s" % (state / "bin", os.pathsep,
                                           os.environ["PATH"]))
    return log


def _calls(log: Path) -> list[str]:
    return log.read_text(encoding="utf-8").split()


def _all_dead(state: Path) -> list[Path]:
    """Every fake git that started is gone, and none ran to its end."""
    started = sorted(state.glob("started.*"))
    for f in started:
        with pytest.raises(ProcessLookupError):
            os.kill(int(f.read_text(encoding="utf-8")), 0)
    assert list(state.glob("finished.*")) == []
    return started


def _git_locks():
    """Lock files git left in the clones. ``boost-sparse.lock`` is boost's
    own OS lock, a file that stays and is released when its holder dies."""
    return sorted(str(p) for p in paths.repos_dir().rglob("*.lock")
                  if p.name != "boost-sparse.lock")


def _said(r) -> str:
    """Everything printed, its line folds undone."""
    return " ".join((r.out + r.err).split())


class TestRefused:
    def test_one_line_instead_of_one_failure_per_tap(self, boost, thirty,
                                                     monkeypatch):
        log = _use(monkeypatch, thirty,
                   'echo "%s" >&2; exit 128' % REFUSED)
        r = boost("update", "--taps-only", expect=1)
        calls = _calls(log)
        # The first wave is the pool's width; three more may have started
        # before its last failure landed. None of them went on to fetch.
        assert 4 <= len(calls) <= 7
        assert set(calls) == {"ls-remote"}
        assert "o/r" not in r.out + r.err
        said = re.findall(
            r"! could not reach https://github\.com \(Failed to connect to "
            r"github\.com port 443 after 0 ms: Couldn't connect to server\) — "
            r"(\d+) taps failed, (\d+) taps not checked; run `boost update` "
            r"again once the network is back", _said(r))
        assert len(said) == 1
        failed, unchecked = map(int, said[0])
        # The wave decided it; a probe still running then was killed and
        # counts as not checked.
        assert 4 <= failed <= len(calls)
        assert failed + unchecked == 30
        assert _said(r).count("!") == 1
        assert "untap" not in r.out + r.err
        assert "fixture-tap: pinned at" in r.out
        # --taps-only has no closing line, and gains none.
        assert "no tap was refreshed" not in r.out
        assert "everything up to date" not in r.out
        assert _git_locks() == []

    def test_the_full_update_exits_non_zero_too(self, boost, thirty,
                                                monkeypatch):
        """The pinned tap's "skipped" lands in results, which on its own
        made a run where nothing was reached exit 0."""
        _use(monkeypatch, thirty, 'echo "%s" >&2; exit 128' % REFUSED)
        r = boost("update", expect=1)
        assert r.out.count("could not reach https://github.com") == 1
        # It closed on "✓ everything up to date, except the taps above"
        # with no tap refreshed: a check mark over a run that reached
        # nothing. A pin held still is not a refresh.
        assert r.out.endswith(NOTHING_REFRESHED)
        assert "✓ everything up to date" not in r.out

    def test_with_no_pinned_tap_beside_them(self, boost, tapped, state,
                                            monkeypatch):
        """Every tap on the dead host, none held still: ``results`` is
        empty, and the run closed on the same check mark."""
        rows = _clones({"o/r%02d" % i: "https://github.com/o/r%02d.git" % i
                        for i in range(6)})
        config.save({"taps": rows})
        _use(monkeypatch, state, 'echo "%s" >&2; exit 128' % REFUSED)
        r = boost("update", expect=1)
        assert r.out.count("could not reach https://github.com") == 1
        assert r.out.endswith(NOTHING_REFRESHED)
        assert "✓ everything up to date" not in r.out

    def test_a_host_that_answered_keeps_the_check_mark(self, boost, tapped,
                                                       state, monkeypatch):
        """github.com is still given up on and its unchecked taps are still
        one line, but a tap on another host answered: the run refreshed
        something, and closes exactly as it always did."""
        rows = _clones({"o/r%02d" % i: "https://github.com/o/r%02d.git" % i
                        for i in range(12)})
        live = _clones({"l/0": "https://live.example/live/l0.git"})
        config.save({"taps": [_pinned(), *rows, *live]})
        _use(monkeypatch, state, 'echo "%s" >&2; exit 128' % REFUSED)
        r = boost("update", expect=0)
        said = re.findall(r"(\d+) taps failed, (\d+) taps not checked",
                          _said(r))
        assert [sum(map(int, s)) for s in said] == [12]
        assert int(said[0][1]) > 0
        assert "✓ l/0: already up to date" in r.out
        assert r.out.endswith(
            "  ✓ everything up to date, except the taps above\n")
        assert "no tap was refreshed" not in r.out


class TestOneDeadTapAmongLiveOnes:
    """Nothing skipped and other remotes answered: today's report, today's
    exit code and today's refresh stamp."""

    def test_it_is_reported_as_it_always_was(self, boost, tapped, state,
                                             monkeypatch):
        live = {"o/r%02d" % i: "https://github.com/live/r%02d.git" % i
                for i in range(6)}
        rows = _clones({"d/0": "https://dead.example/d/0.git", **live})
        config.save({"taps": [_pinned(), *rows]})
        _use(monkeypatch, state, 'echo "%s" >&2; exit 128' % REFUSED)
        # The tap's first clone stamped already: drop it, so the stamp seen
        # after is this update's.
        paths.tap_refresh_marker().unlink(missing_ok=True)
        r = boost("update", "--taps-only", expect=0)
        assert "could not reach" not in r.out + r.err
        # Word for word what base printed, its fetch failing on this text.
        assert ("! d/0: git fetch failed: %s" % REFUSED) in r.out
        for name in live:
            assert "✓ %s: already up to date" % name in r.out
        assert ("1 of 8 taps could not be refreshed — the rest are up to "
                "date. Drop a dead one with `boost untap <name>`.") in r.out
        assert paths.tap_refresh_marker().exists()


SSH_REFUSED = "ssh: connect to host github.com port 22: Connection refused"


class TestOneHostDownAnotherAnswering:
    def test_the_advice_counts_the_taps_under_the_host_line_too(
            self, boost, tapped, state, monkeypatch):
        """Port 22 refused, https answering: twelve ssh taps are one line,
        and three https taps on a host that answered fail one by one. "the
        rest are up to date" said 3 of 16 while the twelve ssh taps were
        not refreshed either. Four https taps in a pool of four: the live
        one is in its host's wave, so that host is never given up."""
        ssh = {"s/%02d" % i: "git@github.com:o/s%02d.git" % i
               for i in range(12)}
        https = {"h/00": "https://github.com/live/h00.git",
                 **{"h/%02d" % i: "https://github.com/o/h%02d.git" % i
                    for i in range(1, 4)}}
        config.save({"taps": _clones({**ssh, **https})})
        real = shutil.which("git")
        _use(monkeypatch, state,
             'case "$("%s" -C "$2" remote get-url origin)" in\n'
             '  git@*) echo "%s" >&2; echo "fatal: Could not read from '
             'remote repository." >&2;;\n'
             '  *) echo "%s" >&2;;\n'
             "esac\n"
             "exit 128" % (real, SSH_REFUSED, REFUSED))
        paths.tap_refresh_marker().unlink(missing_ok=True)
        r = boost("update", "--taps-only", expect=0)
        said = re.findall(
            r"! could not reach ssh://github\.com \(%s\) — (\d+) taps failed, "
            r"(\d+) taps not checked" % re.escape(SSH_REFUSED), _said(r))
        assert [sum(map(int, s)) for s in said] == [12]
        assert "✓ h/00: already up to date" in r.out
        for i in range(1, 4):
            assert "! h/%02d: git fetch failed: %s" % (i, REFUSED) in r.out
        assert ("15 of 16 taps could not be refreshed — the rest are up to "
                "date. Drop a dead one with `boost untap <name>`.") in _said(r)
        assert paths.tap_refresh_marker().exists()


class TestStalled:
    def test_the_first_wave_times_out_and_the_rest_are_not_asked(
            self, boost, thirty, monkeypatch):
        log = _use(monkeypatch, thirty, "sleep 60")
        monkeypatch.setattr(gitutil, "PROBE_TIMEOUT", 1)
        t0 = time.monotonic()
        r = boost("update", "--taps-only", expect=1)
        took = time.monotonic() - t0
        calls = _calls(log)
        assert 4 <= len(calls) <= 7
        assert "(git ls-remote timed out after 1s)" in _said(r)
        # A probe started when a first-wave worker timed out can be killed
        # by the stop before its marker is written: logged, never started.
        assert 4 <= len(_all_dead(thirty)) <= len(calls)
        # Without the stop: 30 taps / 4 workers x the 1 s probe, and each
        # killed probe's helpers would be waited on for their 60 s sleep.
        assert took < 30
        assert _git_locks() == []

    def test_the_full_update_closes_on_no_tap_refreshed(self, boost, thirty,
                                                        monkeypatch):
        """The case the check mark was first seen on: a stalled network,
        one line for the host, then "✓ everything up to date, except the
        taps above" at exit 1."""
        _use(monkeypatch, thirty, "sleep 60")
        monkeypatch.setattr(gitutil, "PROBE_TIMEOUT", 1)
        r = boost("update", expect=1)
        assert "(git ls-remote timed out after 1s)" in _said(r)
        assert r.out.endswith(NOTHING_REFRESHED)
        assert "✓ everything up to date" not in r.out


class TestCtrlC:
    def test_an_interrupt_returns_without_waiting_out_the_probes(
            self, thirty, monkeypatch):
        _use(monkeypatch, thirty, "sleep 60")
        env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8")
        proc = subprocess.Popen(
            [sys.executable, "-m", "boost_cli", "update", "--taps-only"],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 60
            while (len(list(thirty.glob("started.*"))) < 4
                   and time.monotonic() < deadline):
                time.sleep(0.05)
            assert len(list(thirty.glob("started.*"))) == 4
            proc.send_signal(signal.SIGINT)
            t0 = time.monotonic()
            proc.communicate(timeout=60)
            took = time.monotonic() - t0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
        # The probe's own timeout is 20 s and each fake git sleeps 60 s:
        # returning well inside either means nothing was waited out.
        assert took < gitutil.PROBE_TIMEOUT / 2
        assert proc.returncode == 130
        assert len(_all_dead(thirty)) == 4
        assert _git_locks() == []
