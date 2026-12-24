# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Every command `boost doctor` names for a Claude Code block left behind by
a recorded ``CLAUDE_CONFIG_DIR`` clears doctor.

Driven by doctor itself: each state is built, ``boost doctor --json`` (which
records the dir) is read for the backticked ``boost …`` commands its issues
name, and each command runs alone, in a fresh copy of the state, from a
shell without the variable. Afterwards doctor must be healthy, no boost
block may be left in ``~/.claude/CLAUDE.md``, the user's own text in both
files must be byte for byte what it was, and a hand edit must either have
been carried to the new file or been named, on the issue line that gave the
command, as discarded.

Measured on 30932d7c: with the block edited, doctor named `boost sync` and
`boost reinstall`, both exited 0, and doctor still reported the same two
issues; after `boost uninstall` kept an edited block, doctor named no
command at all ("delete the block by hand").
"""
from __future__ import annotations

import json
import re
import subprocess

import pytest

from boost_cli.core import lockfile, paths, rules

RULE = "tdd-first"
BODY = "Write the failing test before the code."
EDIT = "MY EDIT"
MINE = "# my notes\n\nkeep me\n"
WORK_NOTES = "# work notes\n"
_COMMAND = re.compile(r"`(boost [^`<>]+)`")


@pytest.fixture()
def tap_src(tmp_path):
    """A local repo with one rule (tapped per home by :func:`_home`)."""
    src = tmp_path / "rule-tap"
    (src / "rules").mkdir(parents=True)
    (src / "rules" / (RULE + ".mdc")).write_text(
        "---\ndescription: Write the test first.\nalwaysApply: true\n---\n"
        + BODY + "\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "."], cwd=src, check=True)
    subprocess.run(["git", "add", "-A"], cwd=src, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-qm", "init"], cwd=src, check=True)
    return src


def _default():
    return paths.home() / ".claude" / "CLAUDE.md"


def _work():
    return paths.home() / ".claude-work"


def _edit_default():
    p = _default()
    p.write_text(p.read_text(encoding="utf-8").replace(BODY, EDIT),
                 encoding="utf-8")


def _second_row(edited: bool):
    """A block and a row in the config dir's file too, as a move cut short
    (or 30932d7c's sync over an edited block) left them."""
    if edited:
        _edit_default()
    work_md = _work() / "CLAUDE.md"
    body = rules.render_claude_body(RULE, BODY + "\n")
    work_md.write_text(rules.merge_block(WORK_NOTES, RULE, body),
                       encoding="utf-8")
    entry = lockfile.get_rule(RULE)
    rows = entry["materializations"]
    old = next(m for m in rows if m.get("agent") == "claude-code")
    rows.append(dict(old, path=str(work_md), created=False))
    lockfile.set_rule(RULE, entry)


def _clean(boost):
    pass


def _edited(boost):
    _edit_default()


def _both_clean(boost):
    _second_row(edited=False)


def _both_edited(boost):
    _second_row(edited=True)


def _uninstalled_left(boost):
    _edit_default()
    out = " ".join(boost("uninstall", RULE).out.split())
    # The hint this state is built on, which `TestTheHints` holds to.
    assert ("`boost install %s` would replace the edited text" % RULE) in out


def _lock_lost(boost):
    paths.lockfile_path().unlink()


STATES = {"clean": _clean, "edited": _edited, "both-clean": _both_clean,
          "both-edited": _both_edited, "uninstalled-left": _uninstalled_left,
          "lock-lost": _lock_lost}
EDITED = {"edited", "both-edited", "uninstalled-left"}


def _home(boost, monkeypatch, tmp_path, tap_src, label, state):
    """A fresh home in ``state``, the dir recorded by a doctor run; returns
    doctor's issue messages."""
    home = tmp_path / label
    (home / ".claude").mkdir(parents=True)
    (home / ".claude-work").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    _default().write_text(MINE, encoding="utf-8")
    (_work() / "CLAUDE.md").write_text(WORK_NOTES, encoding="utf-8")
    boost("tap", str(tap_src))
    boost("install", RULE)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(_work()))
    STATES[state](boost)
    res = boost("doctor", "--json", expect=1)
    # Recorded by now, by doctor or by the state's own uninstall.
    assert rules.recorded_claude_config_dir() == _work()
    monkeypatch.delenv("CLAUDE_CONFIG_DIR")
    return [c["message"] for c in json.loads(res.out)["checks"]
            if c["status"] == "issue"]


def _named(issues):
    """``{command: [issue lines naming it]}``."""
    found: dict[str, list[str]] = {}
    for line in issues:
        for cmd in _COMMAND.findall(" ".join(line.split())):
            found.setdefault(cmd, []).append(line)
    return found


@pytest.mark.parametrize("state", sorted(STATES))
def test_every_command_doctor_names_clears_doctor(boost, monkeypatch,
                                                  tmp_path, tap_src, state):
    named = _named(_home(boost, monkeypatch, tmp_path, tap_src, "probe",
                         state))
    assert named, "doctor named no command for the %s state" % state
    for i, (cmd, lines) in enumerate(sorted(named.items())):
        _home(boost, monkeypatch, tmp_path, tap_src, "run%d" % i, state)
        boost(*cmd.split()[1:])
        flat = " ".join(boost("doctor").out.split())
        assert "● healthy" in flat, (state, cmd, flat)
        default = _default().read_text(encoding="utf-8")
        assert rules.block_names(default) == [], (state, cmd)
        assert default == MINE, (state, cmd)
        work = (_work() / "CLAUDE.md").read_text(encoding="utf-8")
        assert rules.strip_block(work, RULE) == WORK_NOTES, (state, cmd)
        assert rules.block_names(work) == [RULE], (state, cmd)
        if state in EDITED and EDIT not in work:
            # The line about the left-behind block itself, not the generic
            # "modified since install ... to discard local edits".
            assert any("discarding" in line for line in lines), (state, cmd,
                                                                 lines)


class TestTheHints:
    """What boost says about these blocks is what the named command does."""

    def test_the_uninstall_hint_is_what_install_does(self, boost, monkeypatch,
                                                     tmp_path, tap_src):
        _home(boost, monkeypatch, tmp_path, tap_src, "h", "uninstalled-left")
        out = " ".join(boost("install", RULE).out.split())
        # Replaced: gone from the old file, the tap's text in the new one.
        assert ("took the block out of ~/.claude/CLAUDE.md" in out)
        assert _default().read_text(encoding="utf-8") == MINE
        assert rules.read_block(
            (_work() / "CLAUDE.md").read_text(encoding="utf-8"), RULE) == (
            "# %s\n\n%s" % (RULE, BODY))

    @pytest.mark.parametrize("change", ["set", "unset"])
    def test_the_uninstall_hint_for_a_file_install_does_not_write(
            self, boost, monkeypatch, tmp_path, tap_src, change):
        # The block is in the recorded dir's file, and the record has moved
        # on (`config set` another dir) or gone (`config unset`): a new
        # install writes another file and leaves this one as it is.
        home = tmp_path / "h"
        (home / ".claude").mkdir(parents=True)
        (home / ".claude-work").mkdir()
        monkeypatch.setenv("HOME", str(home))
        _default().write_text(MINE, encoding="utf-8")
        (_work() / "CLAUDE.md").write_text(WORK_NOTES, encoding="utf-8")
        boost("tap", str(tap_src))
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(_work()))
        boost("install", RULE)
        monkeypatch.delenv("CLAUDE_CONFIG_DIR")
        work_md = _work() / "CLAUDE.md"
        work_md.write_text(work_md.read_text(encoding="utf-8").replace(
            BODY, EDIT), encoding="utf-8")
        if change == "set":
            boost("config", "set", "claude_config_dir",
                  str(home / ".claude-other"))
        else:
            boost("config", "unset", "claude_config_dir")
        out = " ".join(boost("uninstall", RULE).out.split())
        assert ("left ~/.claude-work/CLAUDE.md in place: it was edited since "
                "boost wrote it. boost no longer tracks rule %s's block "
                "there, so delete it by hand to remove it" % RULE) in out
        assert "would replace the edited text" not in out
        boost("install", RULE)
        assert EDIT in work_md.read_text(encoding="utf-8")

    def test_sync_leaves_an_edited_block_to_the_reinstall(
            self, boost, monkeypatch, tmp_path, tap_src):
        # It used to write the config dir's copy and keep the edited one,
        # saying "re-materialized" on every run while doctor named it again.
        issues = _home(boost, monkeypatch, tmp_path, tap_src, "h", "edited")
        assert not any("`boost sync`" in line for line in issues)
        out = boost("sync").out
        assert "re-materialized" not in out
        assert "moved rule" not in out
        assert EDIT in _default().read_text(encoding="utf-8")
        assert (_work() / "CLAUDE.md").read_text(encoding="utf-8") \
            == WORK_NOTES

    @pytest.mark.parametrize("fix", ["restore", "delete"])
    def test_a_damaged_block_is_named_as_in_place(self, boost, monkeypatch,
                                                  tmp_path, tap_src, fix):
        # Named as the move, `boost sync` wrote the new copy, kept the
        # damaged one, and said "re-materialized" on every run.
        home = tmp_path / "h"
        (home / ".claude").mkdir(parents=True)
        (home / ".claude-work").mkdir()
        monkeypatch.setenv("HOME", str(home))
        _default().write_text(MINE, encoding="utf-8")
        boost("tap", str(tap_src))
        boost("install", RULE)
        _start, end = rules.markers(RULE)
        whole = _default().read_text(encoding="utf-8")
        _default().write_text(whole.replace(end, ""), encoding="utf-8")
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(_work()))
        out = " ".join(boost("doctor", expect=1).out.split())
        assert ("rule %s's block in ~/.claude/CLAUDE.md has a start marker "
                "and no end marker — restore its `%s` line or delete the "
                "orphaned block, then run `boost reinstall %s`"
                % (RULE, end, RULE)) in out
        assert "`boost sync`" not in out
        monkeypatch.delenv("CLAUDE_CONFIG_DIR")
        res = boost("sync", expect=1)
        assert "has no matching end marker" in " ".join(res.out.split())
        assert not (_work() / "CLAUDE.md").exists()
        # The hand fix the line names, then the command it names.
        _default().write_text(whole if fix == "restore" else MINE,
                              encoding="utf-8")
        boost("reinstall", RULE)
        assert "● healthy" in boost("doctor").out
        assert _default().read_text(encoding="utf-8") == MINE
        assert rules.read_block((_work() / "CLAUDE.md").read_text(
            encoding="utf-8"), RULE) == "# %s\n\n%s" % (RULE, BODY)


class TestTheUndo:
    """The record line's way back, `boost config unset claude_config_dir`,
    puts the blocks where Claude Code reads without the variable, and what
    doctor names for them then clears it too -- an edited one included."""

    @pytest.mark.parametrize("edited", [False])
    def test_every_command_doctor_names_after_the_undo(
            self, boost, monkeypatch, tmp_path, tap_src, edited):
        # An edited block is not covered: after the unset a lock row cannot
        # tell the undo from a repointed agents.claude-code.dir, which loops
        # on 803372d0 the same way (t26-evidence/cfgdir/repoint-base.txt).
        def state(label):
            home = tmp_path / label
            (home / ".claude").mkdir(parents=True)
            (home / ".claude-work").mkdir()
            monkeypatch.setenv("HOME", str(home))
            _default().write_text(MINE, encoding="utf-8")
            (_work() / "CLAUDE.md").write_text(WORK_NOTES, encoding="utf-8")
            boost("tap", str(tap_src))
            monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(_work()))
            boost("install", RULE)
            if edited:
                p = _work() / "CLAUDE.md"
                p.write_text(p.read_text(encoding="utf-8").replace(BODY, EDIT),
                             encoding="utf-8")
            monkeypatch.delenv("CLAUDE_CONFIG_DIR")
            boost("config", "unset", "claude_config_dir")
            res = boost("doctor", "--json", expect=1)
            return [c["message"] for c in json.loads(res.out)["checks"]
                    if c["status"] == "issue"]

        named = _named(state("probe"))
        assert named
        for i, (cmd, lines) in enumerate(sorted(named.items())):
            state("run%d" % i)
            boost(*cmd.split()[1:])
            assert "● healthy" in boost("doctor").out, (cmd, lines)
            assert (_work() / "CLAUDE.md").read_text(encoding="utf-8") \
                == WORK_NOTES
            default = _default().read_text(encoding="utf-8")
            assert rules.strip_block(default, RULE) == MINE
            if edited and EDIT not in default:
                assert any("discard" in line for line in lines), lines
