# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: `boost completions --install` writes the file the shell reads.

zsh reads ``$ZDOTDIR/.zshrc`` whenever ``$ZDOTDIR`` is set and non-empty, and
``~/.zshrc`` only otherwise. boost always wrote ``~/.zshrc``, so a user who
keeps their zsh config under ``~/.config/zsh`` got ``✓ wired boost completions
into ~/.zshrc`` and a shell that never ran the block.
"""
from __future__ import annotations

import os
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


# ---------------------------------------------------------------- bash login

# `boost completions bash --install` still writes ~/.bashrc — which file to
# write is a product call — but a bash *login* shell reads the first of
# ~/.bash_profile, ~/.bash_login, ~/.profile that exists, and never ~/.bashrc
# unless that file sources it. macOS terminals open login shells, so there a
# fresh HOME reads no ~/.bashrc at all. boost says so rather than letting
# "✓ wired" stand for a block the next window will not run.

SOURCES = "[ -f ~/.bashrc ] && . ~/.bashrc\n"


class TestBashLoginGap:
    @pytest.mark.parametrize("name", [".bash_profile", ".bash_login",
                                      ".profile"])
    def test_a_login_file_that_sources_bashrc_is_no_gap(self, sandbox, name):
        (sandbox / name).write_text("export A=1\n" + SOURCES, encoding="utf-8")
        assert complete.bash_login_gap(platform="darwin") is None

    @pytest.mark.parametrize("name", [".bash_profile", ".bash_login",
                                      ".profile"])
    def test_a_login_file_that_does_not_is_named(self, sandbox, name):
        (sandbox / name).write_text("export A=1\n", encoding="utf-8")
        assert complete.bash_login_gap(platform="linux") == \
            complete.LoginGap(path=sandbox / name, exists=True)

    def test_only_the_first_existing_file_counts(self, sandbox):
        # bash stops at ~/.bash_profile, so a ~/.profile that sources
        # ~/.bashrc is never read.
        (sandbox / ".bash_profile").write_text("export A=1\n",
                                               encoding="utf-8")
        (sandbox / ".profile").write_text(SOURCES, encoding="utf-8")
        assert complete.bash_login_gap(platform="darwin") == \
            complete.LoginGap(path=sandbox / ".bash_profile", exists=True)

    def test_bash_login_comes_before_profile(self, sandbox):
        (sandbox / ".bash_login").write_text(SOURCES, encoding="utf-8")
        (sandbox / ".profile").write_text("export A=1\n", encoding="utf-8")
        assert complete.bash_login_gap(platform="darwin") is None

    def test_a_commented_out_source_line_does_not_count(self, sandbox):
        (sandbox / ".bash_profile").write_text("  # . ~/.bashrc\n",
                                               encoding="utf-8")
        assert complete.bash_login_gap(platform="linux") == \
            complete.LoginGap(path=sandbox / ".bash_profile", exists=True)

    @pytest.mark.parametrize("line", [
        'source "$HOME/.bashrc"\n',
        "if [ -f ~/.bashrc ]; then\n  . ~/.bashrc\nfi\n",
        "[[ -r ~/.bashrc ]] && source ~/.bashrc  # interactive config\n",
    ])
    def test_the_usual_spellings_count(self, sandbox, line):
        (sandbox / ".bash_profile").write_text(line, encoding="utf-8")
        assert complete.bash_login_gap(platform="darwin") is None

    @pytest.mark.parametrize("hop", ["~/.profile", '"$HOME/.bash_login"'])
    def test_one_hop_through_another_login_file_counts(self, sandbox, hop):
        # A ~/.bash_profile that sources ~/.profile, which sources ~/.bashrc,
        # is a common layout, and a real login shell loads the block.
        (sandbox / ".bash_profile").write_text(". %s\n" % hop,
                                               encoding="utf-8")
        (sandbox / hop.strip('"').rsplit("/", 1)[1]).write_text(
            SOURCES, encoding="utf-8")
        assert complete.bash_login_gap(platform="darwin") is None

    def test_a_hop_that_does_not_reach_bashrc_names_the_first_file(self,
                                                                   sandbox):
        (sandbox / ".bash_profile").write_text(". ~/.profile\n",
                                               encoding="utf-8")
        (sandbox / ".profile").write_text("export A=1\n", encoding="utf-8")
        assert complete.bash_login_gap(platform="linux") == \
            complete.LoginGap(path=sandbox / ".bash_profile", exists=True)

    def test_a_commented_out_hop_does_not_count(self, sandbox):
        (sandbox / ".bash_profile").write_text("# . ~/.profile\n",
                                               encoding="utf-8")
        (sandbox / ".profile").write_text(SOURCES, encoding="utf-8")
        assert complete.bash_login_gap(platform="linux") == \
            complete.LoginGap(path=sandbox / ".bash_profile", exists=True)

    def test_a_hop_to_a_missing_file_is_still_a_gap(self, sandbox):
        (sandbox / ".bash_profile").write_text(
            "[ -f ~/.profile ] && . ~/.profile\n", encoding="utf-8")
        assert complete.bash_login_gap(platform="linux") == \
            complete.LoginGap(path=sandbox / ".bash_profile", exists=True)

    def test_none_on_macos_names_the_file_to_create(self, sandbox):
        assert complete.bash_login_gap(platform="darwin") == \
            complete.LoginGap(path=sandbox / ".bash_profile", exists=False)

    def test_none_elsewhere_is_no_gap(self, sandbox):
        # Linux terminals open non-login shells, which read ~/.bashrc.
        assert complete.bash_login_gap(platform="linux") is None

    def test_the_platform_defaults_to_this_one(self, sandbox):
        got = complete.bash_login_gap()
        if sys.platform == "darwin":
            assert got == complete.LoginGap(sandbox / ".bash_profile", False)
        else:
            assert got is None

    @pytest.mark.skipif(sys.platform == "win32"
                        or (hasattr(os, "geteuid") and os.geteuid() == 0),
                        reason="needs POSIX permissions, not root")
    def test_an_unreadable_file_is_skipped_as_bash_skips_it(self, sandbox):
        first = sandbox / ".bash_profile"
        first.write_text("export A=1\n", encoding="utf-8")
        first.chmod(0)
        (sandbox / ".profile").write_text(SOURCES, encoding="utf-8")
        try:
            assert complete.bash_login_gap(platform="darwin") is None
        finally:
            first.chmod(0o644)

    @pytest.mark.parametrize("name", [".bash_profile", ".bash_login"])
    def test_a_bash_only_file_gets_the_plain_line(self, sandbox, name):
        (sandbox / name).write_text("export A=1\n", encoding="utf-8")
        gap = complete.bash_login_gap(platform="linux")
        assert gap is not None
        assert gap.line == "[ -f ~/.bashrc ] && . ~/.bashrc"

    def test_a_missing_bash_profile_gets_the_plain_line(self, sandbox):
        gap = complete.bash_login_gap(platform="darwin")
        assert gap is not None
        assert gap.line == "[ -f ~/.bashrc ] && . ~/.bashrc"

    def test_profile_gets_a_line_only_bash_follows(self, sandbox):
        # sh and dash read ~/.profile too, and ~/.bashrc is bash code.
        (sandbox / ".profile").write_text("export A=1\n", encoding="utf-8")
        gap = complete.bash_login_gap(platform="linux")
        assert gap is not None
        assert gap.line == \
            '[ -n "$BASH_VERSION" ] && [ -f ~/.bashrc ] && . ~/.bashrc'


_BASH = "/bin/bash"


@pytest.mark.skipif(sys.platform == "win32" or not os.path.exists(_BASH),
                    reason="needs a POSIX /bin/bash")
@pytest.mark.parametrize("files", [
    {},
    {".bash_profile": "export A=1\n"},
    {".bash_profile": SOURCES},
    {".bash_login": SOURCES, ".profile": "export A=1\n"},
    {".bash_profile": "export A=1\n", ".profile": SOURCES},
    {".profile": SOURCES},
    {".profile": "export A=1\n"},
    {".bash_profile": ". ~/.profile\n", ".profile": SOURCES},
    {".bash_profile": "source ~/.profile\n", ".profile": "export A=1\n"},
], ids=["none", "profile-no-source", "profile-sources", "login-sources",
        "profile-shadows-dot-profile", "dot-profile-sources",
        "dot-profile-no-source", "via-dot-profile", "via-dot-profile-no-source"])
def test_the_gap_agrees_with_a_real_bash_login_shell(sandbox, tmp_path,
                                                     files):
    for name, text in files.items():
        (sandbox / name).write_text(text, encoding="utf-8")
    complete.install("bash")
    _fake_boost(tmp_path / "bin", "bash")
    env = {"PATH": "%s:/usr/bin:/bin" % (tmp_path / "bin"),
           "HOME": str(sandbox), "BASH_SILENCE_DEPRECATION_WARNING": "1"}

    def login_shell_loads():
        res = subprocess.run([_BASH, "-l", "-i", "-c", "complete -p boost"],
                             capture_output=True, text=True, env=env,
                             check=False, timeout=60)
        return "complete -F _boost_complete boost" in res.stdout.splitlines()

    # "darwin": a terminal that opens login shells, which is what this runs.
    gap = complete.bash_login_gap(platform="darwin")
    assert (gap is None) == login_shell_loads(), gap
    if gap is not None:
        # ...and the line boost tells the user to add is one that works.
        with gap.path.open("a", encoding="utf-8") as f:
            f.write(gap.line + "\n")
        assert login_shell_loads(), gap
        assert complete.bash_login_gap(platform="darwin") is None
