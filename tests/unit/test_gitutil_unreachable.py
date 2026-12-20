# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""A remote boost could not reach is told apart from one that answered "no".

`boost update` on a stalled or dead network used to wait `run()`'s 300 s per
tap at the default-branch probe (185 taps: about two hours, silently). The
probe gets its own short timeout.
"""
from __future__ import annotations

from boost_cli.core import gitutil


class FakeProc:
    def __init__(self, rc=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = rc, stdout, stderr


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
