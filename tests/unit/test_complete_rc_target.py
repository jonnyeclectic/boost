# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: `boost completions --install` writes the file the shell reads.

zsh reads ``$ZDOTDIR/.zshrc`` whenever ``$ZDOTDIR`` is set and non-empty, and
``~/.zshrc`` only otherwise. boost always wrote ``~/.zshrc``, so a user who
keeps their zsh config under ``~/.config/zsh`` got ``✓ wired boost completions
into ~/.zshrc`` and a shell that never ran the block.
"""
from __future__ import annotations

import shutil
import subprocess
import sys

import pytest

from boost_cli.core import complete


@pytest.fixture
def zdotdir(sandbox, monkeypatch):
    zd = sandbox / ".config" / "zsh"
    zd.mkdir(parents=True)
    monkeypatch.setenv("ZDOTDIR", str(zd))
    return zd


class TestZshFollowsZdotdir:
    def test_without_zdotdir_it_is_the_home_zshrc(self, sandbox):
        assert complete._rc_path("zsh") == sandbox / ".zshrc"

    def test_an_empty_zdotdir_counts_as_unset(self, sandbox, monkeypatch):
        # zsh's own rule: `${ZDOTDIR:-$HOME}`.
        monkeypatch.setenv("ZDOTDIR", "")
        assert complete._rc_path("zsh") == sandbox / ".zshrc"

    def test_install_writes_the_zdotdir_zshrc_and_nothing_else(self, sandbox,
                                                                zdotdir):
        assert complete.install("zsh") == zdotdir / ".zshrc"
        assert (zdotdir / ".zshrc").read_text(encoding="utf-8") == \
            complete._rc_block("zsh") + "\n"
        assert not (sandbox / ".zshrc").exists()

    def test_uninstall_removes_it_from_the_same_file(self, sandbox, zdotdir):
        rc = zdotdir / ".zshrc"
        rc.write_text("export A=1\n", encoding="utf-8")
        complete.install("zsh")
        assert complete.uninstall("zsh") == rc
        assert rc.read_text(encoding="utf-8") == "export A=1\n"

    def test_uninstall_leaves_a_home_zshrc_alone(self, sandbox, zdotdir):
        # A block boost wrote to ~/.zshrc before this fix is in a file zsh
        # never reads; --uninstall answers for the file it would install to.
        home_rc = sandbox / ".zshrc"
        home_rc.write_text(complete._rc_block("zsh") + "\n", encoding="utf-8")
        plan = complete.plan_uninstall("zsh")
        assert (plan.path, plan.action) == (zdotdir / ".zshrc", "none")

    def test_the_dry_run_names_the_zdotdir_file(self, zdotdir):
        plan = complete.plan_install("zsh")
        assert (plan.path, plan.action) == (zdotdir / ".zshrc", "create")

    def test_bash_does_not_follow_zdotdir(self, sandbox, zdotdir):
        assert complete._rc_path("bash") == sandbox / ".bashrc"

    def test_a_zdotdir_that_does_not_exist_yet_is_created(self, sandbox,
                                                          monkeypatch):
        zd = sandbox / "dots" / "zsh"
        monkeypatch.setenv("ZDOTDIR", str(zd))
        complete.install("zsh")
        assert (zd / ".zshrc").read_text(encoding="utf-8") == \
            complete._rc_block("zsh") + "\n"


def _fake_boost(bindir, shell):
    """A `boost` on PATH that answers `completions <shell> --eval`."""
    bindir.mkdir()
    script = bindir / ("eval." + shell)
    script.write_text(complete.eval_script(shell), encoding="utf-8")
    fake = bindir / "boost"
    fake.write_text('#!/bin/sh\ncat "%s"\n' % script, encoding="utf-8")
    fake.chmod(0o755)


@pytest.mark.skipif(sys.platform == "win32" or shutil.which("zsh") is None,
                    reason="needs zsh")
def test_a_real_zsh_with_zdotdir_registers_the_completion(sandbox, zdotdir,
                                                          tmp_path):
    complete.install("zsh")
    _fake_boost(tmp_path / "bin", "zsh")
    env = {"PATH": "%s:/usr/bin:/bin" % (tmp_path / "bin"),
           "HOME": str(sandbox), "ZDOTDIR": str(zdotdir)}
    # -d: skip /etc/zshrc and friends, so only the user's files decide.
    res = subprocess.run([shutil.which("zsh"), "-d", "-i", "-c",
                          'print -r -- "comps=${_comps[boost]:-NONE}"'],
                         capture_output=True, text=True, env=env,
                         check=False, timeout=60)
    assert "comps=_boost" in res.stdout.splitlines(), (res.stdout, res.stderr)
