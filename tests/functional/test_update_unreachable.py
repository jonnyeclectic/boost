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
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from boost_cli.core import config, gitutil, paths

pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="a POSIX shell script stands in for git")

ROOT = Path(__file__).resolve().parents[2]

REFUSED = ("fatal: unable to access 'https://github.com/o/r.git/': Failed to "
           "connect to github.com port 443 after 0 ms: Couldn't connect to "
           "server")


def _fake_git(bin_dir: Path, log: Path, remote: str) -> None:
    """Put a `git` on PATH whose ls-remote/fetch/clone ``remote`` does.

    ``remote`` is shell run in place of the network subcommand; the real git
    answers everything else. Each network call appends to ``log`` and leaves
    ``started.<n>`` (holding its pid) and, if it ever ends on its own,
    ``finished.<n>`` beside it.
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
        'n=$$\n'
        'echo $$ > "%s/started.$n"\n'
        "%s\n"
        'status=$?\n'
        'touch "%s/finished.$n"\n'
        "exit $status\n"
        % (real, log, log.parent, remote, log.parent), encoding="utf-8")
    script.chmod(0o755)


@pytest.fixture()
def thirty(boost, tapped, tmp_path, monkeypatch):
    """Thirty github.com taps with real clones, plus one pinned tap, and a
    log the fake git writes its network calls to."""
    src = next(p for p in paths.repos_dir().iterdir() if p.is_dir())
    rows = []
    for i in range(30):
        name = "o/r%02d" % i
        url = "https://github.com/o/r%02d.git" % i
        dest = paths.repos_dir() / name.replace("/", "__")
        shutil.copytree(src, dest, symlinks=True)
        subprocess.run(["git", "-C", str(dest), "remote", "set-url", "origin",
                        url], check=True, capture_output=True)
        rows.append({"name": name, "url": url, "curated": False})
    pinned = dict(config.load()["taps"][0])
    pinned["pin"] = gitutil.head_commit(src)
    config.save({"taps": [pinned, *rows]})
    monkeypatch.setenv("BOOST_TAP_JOBS", "4")
    state = tmp_path / "fake-git"
    state.mkdir()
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
        line = (
            "! could not reach github.com (Failed to connect to github.com "
            "port 443 after 0 ms: Couldn't connect to server) — %d taps "
            "failed, %d taps not checked; run `boost update` again once the "
            "network is back" % (len(calls), 30 - len(calls)))
        assert _said(r).count(line) == 1
        assert _said(r).count("!") == 1
        assert "untap" not in r.out + r.err
        assert "fixture-tap: pinned at" in r.out
        assert _git_locks() == []

    def test_the_full_update_exits_non_zero_too(self, boost, thirty,
                                                monkeypatch):
        """The pinned tap's "skipped" lands in results, which on its own
        made a run where nothing was reached exit 0."""
        _use(monkeypatch, thirty, 'echo "%s" >&2; exit 128' % REFUSED)
        r = boost("update", expect=1)
        assert r.out.count("could not reach github.com") == 1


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
        assert len(_all_dead(thirty)) == len(calls)
        # Without the stop: 30 taps / 4 workers x the 1 s probe, and each
        # killed probe's helpers would be waited on for their 60 s sleep.
        assert took < 30
        assert _git_locks() == []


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
