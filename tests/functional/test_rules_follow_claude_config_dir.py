# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""A user-scope Claude Code rule goes where ``CLAUDE_CONFIG_DIR`` points.

Claude Code 2.1.347 (2026-12-14): "when it's set, ``~/.claude`` instructions
stop loading" -- the user's ``CLAUDE.md`` is ``$CLAUDE_CONFIG_DIR/CLAUDE.md``
then. boost kept writing the block beside the row's skills dir, so install
said "materialized", ``verify`` said ok and ``doctor`` said healthy over a
block Claude Code never loads.

Measured on 803372d0 with ``CLAUDE_CONFIG_DIR=$HOME/.claude-work``:
``boost install tdd-first`` wrote ``~/.claude/CLAUDE.md`` and left
``~/.claude-work`` empty, and verify, doctor and sync all reported nothing.

boost records the dir once, in config.json (``claude_config_dir``), the
first time a command that touches these rules runs with the variable set,
and every run after that writes by the record, whatever its own shell says.

The move itself is the relocation boost already makes for a repointed agent
dir (``agents.relocated_to``): doctor counts the row and names
``boost sync``, and sync takes only boost's block out of the old file.
"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from boost_cli.core import lockfile, rules, store

RULE = "tdd-first"
BODY = "Write the failing test before the code."
MINE = "# my notes\n\nkeep me\n"
WORK_NOTES = "# work notes\n"


@pytest.fixture()
def ruletap(boost, tmp_path):
    """A tap with one rule and one skill, tapped, nothing installed."""
    src = tmp_path / "rule-tap"
    (src / "rules").mkdir(parents=True)
    (src / "skills" / "alpha").mkdir(parents=True)
    (src / "rules" / (RULE + ".mdc")).write_text(
        "---\ndescription: Write the test first.\nalwaysApply: true\n---\n"
        + BODY + "\n", encoding="utf-8")
    (src / "skills" / "alpha" / "SKILL.md").write_text(
        "---\nname: alpha\ndescription: A skill.\n---\nBody.\n",
        encoding="utf-8")
    subprocess.run(["git", "init", "-q", "."], cwd=src, check=True)
    subprocess.run(["git", "add", "-A"], cwd=src, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-qm", "init"], cwd=src, check=True)
    boost("tap", str(src))
    return src


@pytest.fixture()
def default_md(sandbox):
    """``~/.claude/CLAUDE.md``, holding the user's own text."""
    p = sandbox / ".claude" / "CLAUDE.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(MINE, encoding="utf-8")
    return p


@pytest.fixture()
def work(sandbox):
    """An absolute config dir, not yet named by the variable."""
    d = sandbox / ".claude-work"
    d.mkdir()
    return d


def _claude_rows(name=RULE):
    return [m["path"] for m in lockfile.get_rule(name)["materializations"]
            if m.get("agent") == "claude-code"]


def _record(d):
    """Record ``d`` as the Claude config dir, as `boost config set` does."""
    from boost_cli.core import config
    config.set_value(rules.CLAUDE_CONFIG_KEY, str(d))


def _flat(text):
    return " ".join(text.split())


def _block(path):
    return rules.read_block(path.read_text(encoding="utf-8"), RULE)


def _want_block():
    return "# %s\n\n%s" % (RULE, BODY)


#: `boost sync`'s line for a block it moved as it was.
_MOVED = ("moved rule %s's block from ~/.claude/CLAUDE.md to "
          "~/.claude-work/CLAUDE.md" % RULE)


def _advance(src, words="New words."):
    """Commit new text for the rule to the tap's source repo."""
    (src / "rules" / (RULE + ".mdc")).write_text(
        "---\ndescription: Write the test first.\nalwaysApply: true\n---\n"
        + words + "\n", encoding="utf-8")
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-qam", "v2"], cwd=src, check=True)


class TestInstall:
    def test_the_block_lands_in_the_config_dir(self, boost, ruletap,
                                               default_md, work,
                                               monkeypatch):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        boost("install", RULE)
        assert default_md.read_text(encoding="utf-8") == MINE
        assert _block(work / "CLAUDE.md") == _want_block()
        assert _claude_rows() == [str(work / "CLAUDE.md")]
        assert _flat(boost("verify").out).startswith("%s ok rule" % RULE)
        assert "fully materialized" in boost("doctor").out

    @pytest.mark.parametrize("value", ["work", "~/.claude-work"])
    def test_a_value_that_is_not_absolute_is_ignored(self, boost, ruletap,
                                                     default_md, sandbox,
                                                     monkeypatch, value):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", value)
        boost("install", RULE)
        assert _block(default_md) == _want_block()
        assert _claude_rows() == [str(default_md)]
        # Nothing written against the working directory or an expanded `~`.
        assert not os.path.lexists(os.path.join(os.getcwd(), value))
        assert not os.path.lexists(sandbox / ".claude-work")
        assert "fully materialized" in boost("doctor").out

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="symlinked dirs need privileges on Windows")
    def test_skills_still_link_into_the_row_dir(self, boost, ruletap, sandbox,
                                                work, monkeypatch):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        boost("install", "alpha")
        assert os.path.islink(sandbox / ".claude" / "skills" / "alpha")
        assert not os.path.lexists(work / "skills")

    def test_project_scope_is_unchanged(self, boost, ruletap, sandbox, work,
                                        monkeypatch):
        repo = sandbox / "code" / "proj"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        boost("install", RULE, "--local")
        assert _block(repo / "CLAUDE.local.md") == _want_block()
        assert not os.path.lexists(work / "CLAUDE.md")
        assert not os.path.lexists(sandbox / ".claude" / "CLAUDE.md")


class TestLeftInTheDefaultFile:
    """Installed before the variable was set: the block sits in
    ``~/.claude/CLAUDE.md``, which Claude Code no longer reads."""

    @pytest.fixture()
    def left(self, boost, ruletap, default_md, work, monkeypatch):
        boost("install", RULE)
        assert _block(default_md) == _want_block()
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        return default_md

    def test_doctor_counts_it_and_names_sync(self, boost, left):
        out = _flat(boost("doctor", expect=1).out)
        assert ("rule %s for claude-code is at ~/.claude/CLAUDE.md, but "
                "Claude Code now reads ~/.claude-work/CLAUDE.md — run "
                "`boost sync` to move it" % RULE) in out
        assert "fully materialized" not in out

    def test_verify_drift_and_health_read_it_as_before(self, boost, left):
        # The owner scoped the report to doctor. These read the block where
        # it is, as on 803372d0, rather than calling it missing.
        assert _flat(boost("verify").out).startswith("%s ok rule" % RULE)
        drift = _flat(boost("drift").out)
        assert "store-missing" not in drift
        assert "%s (rule) in-sync" % RULE in drift
        health = _flat(boost("health").out)
        assert "needs attention" not in health

    def test_a_repointed_dir_is_still_missing_to_verify(self, boost, left,
                                                        tmp_path):
        # The relocation verify already read as missing keeps that answer.
        boost("config", "set", "agents.claude-code.dir",
              str(tmp_path / "elsewhere" / "skills"))
        assert "%s missing rule" % RULE in _flat(boost("verify", expect=1).out)

    def test_sync_moves_only_the_block(self, boost, left, work):
        (work / "CLAUDE.md").write_text(WORK_NOTES, encoding="utf-8")
        assert _MOVED in _flat(boost("sync").out)
        # Every byte of the user's own text stays, in both files.
        assert left.read_text(encoding="utf-8") == MINE
        moved = (work / "CLAUDE.md").read_text(encoding="utf-8")
        assert rules.strip_block(moved, RULE) == WORK_NOTES
        assert rules.read_block(moved, RULE) == _want_block()
        assert _claude_rows() == [str(work / "CLAUDE.md")]
        assert "fully materialized" in boost("doctor").out
        boost("verify")
        again = boost("sync").out
        assert "re-materialized" not in again
        assert "moved rule" not in again

    def test_a_default_file_boost_created_goes_when_emptied(
            self, boost, ruletap, sandbox, work, monkeypatch):
        boost("install", RULE)
        made = sandbox / ".claude" / "CLAUDE.md"
        assert _block(made) == _want_block()
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        boost("sync")
        assert not os.path.lexists(made)
        assert _block(work / "CLAUDE.md") == _want_block()

    def test_naming_the_default_dir_moves_nothing(self, boost, left, sandbox,
                                                  monkeypatch):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(sandbox / ".claude"))
        assert "fully materialized" in boost("doctor").out
        assert "re-materialized" not in boost("sync").out
        assert _block(left) == _want_block()

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="symlinked dirs need privileges on Windows")
    def test_the_default_dir_by_another_name_moves_nothing(
            self, boost, left, sandbox, tmp_path, monkeypatch):
        alias = tmp_path / "claude-alias"
        alias.symlink_to(sandbox / ".claude", target_is_directory=True)
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(alias))
        assert "fully materialized" in boost("doctor").out
        assert "re-materialized" not in boost("sync").out

    def test_an_edited_block_is_left_to_the_reinstall(self, boost, left,
                                                      work):
        # sync used to write the config dir's copy and keep the edited one,
        # saying "re-materialized" on every run while doctor named it again.
        text = left.read_text(encoding="utf-8")
        left.write_text(text.replace(BODY, "Mine now."), encoding="utf-8")
        out = _flat(boost("doctor", expect=1).out)
        assert ("rule %s for claude-code is at ~/.claude/CLAUDE.md, but "
                "Claude Code now reads ~/.claude-work/CLAUDE.md, and the block "
                "there was edited since boost wrote it — `boost reinstall %s` "
                "writes the tap's text to ~/.claude-work/CLAUDE.md and takes "
                "the edited block out, discarding the edit (copy it first to "
                "keep it)" % (RULE, RULE)) in out
        assert "`boost sync`" not in out
        assert "re-materialized" not in boost("sync").out
        assert "Mine now." in _block(left)
        assert not os.path.lexists(work / "CLAUDE.md")
        assert _claude_rows() == [str(left)]
        boost("reinstall", RULE)
        assert left.read_text(encoding="utf-8") == MINE
        assert _block(work / "CLAUDE.md") == _want_block()
        assert _claude_rows() == [str(work / "CLAUDE.md")]
        assert "● healthy" in boost("doctor").out


class TestTheMoveIsVerbatim:
    """`boost sync` moves a left-behind block as it is: the recorded,
    unedited body read out of the old file, never the tap's text.

    It used to re-install the rule from its tap instead, so the one
    command doctor named declined a pinned rule whose source had moved
    ("repair declined (`boost unpin`, then `boost reinstall`...)") and
    exited 1 with the block still where Claude Code does not read it,
    could not move a rule whose source had gone, and handed an unpinned
    rule the tap's newer text without `boost update`'s review.
    """

    @pytest.fixture()
    def moved_on(self, boost, ruletap, default_md):
        """Installed, then the tap's copy of the rule moved on."""
        boost("install", RULE)
        _advance(ruletap)
        return lockfile.get_rule(RULE)

    def _held(self, before):
        """The fields a verbatim move must leave as they were."""
        after = lockfile.get_rule(RULE)
        for key in ("sha256", "commit", "version", "pinned", "updated_at",
                    "content"):
            assert after.get(key) == before.get(key), key
        [was] = [m for m in before["materializations"]
                 if m.get("agent") == "claude-code"]
        [now] = [m for m in after["materializations"]
                 if m.get("agent") == "claude-code"]
        assert now == dict(was, path=now["path"], created=now["created"])
        return now

    def test_a_pinned_rule_whose_source_moved(self, boost, ruletap,
                                              default_md, work, monkeypatch):
        boost("install", RULE)
        boost("pin", RULE)
        _advance(ruletap)
        assert "held back" in boost("update").out
        before = lockfile.get_rule(RULE)
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        assert "run `boost sync` to move it" in _flat(
            boost("doctor", expect=1).out)
        out = _flat(boost("sync").out)
        assert _MOVED in out
        assert "declined" not in out
        assert "re-materialized" not in out
        assert _block(work / "CLAUDE.md") == _want_block()
        assert default_md.read_text(encoding="utf-8") == MINE
        now = self._held(before)
        assert now["path"] == str(work / "CLAUDE.md")
        assert now["created"] is True
        assert "fully materialized" in boost("doctor").out
        assert "moved rule" not in boost("sync").out

    def test_heal_previews_and_makes_the_same_move(self, boost, ruletap,
                                                   default_md, work,
                                                   monkeypatch):
        boost("install", RULE)
        boost("pin", RULE)
        _advance(ruletap)
        boost("update")
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        dry = _flat(boost("heal", "--dry-run", expect=None).out)
        assert "would move" + _MOVED[len("moved"):] in dry
        assert "declined" not in dry
        assert "would re-materialize" not in dry
        assert not os.path.lexists(work / "CLAUDE.md")
        assert _MOVED in _flat(boost("heal").out)
        assert _block(work / "CLAUDE.md") == _want_block()

    def test_an_unpinned_rule_keeps_its_text(self, boost, moved_on, ruletap,
                                             default_md, work, monkeypatch):
        boost("update", "--taps-only")
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        assert _MOVED in _flat(boost("sync").out)
        assert _block(work / "CLAUDE.md") == _want_block()
        self._held(moved_on)
        # The new text is still `boost update`'s to offer.
        assert "refreshed rule %s" % RULE in boost("update").out
        assert _block(work / "CLAUDE.md") == "# %s\n\nNew words." % RULE

    def test_a_rule_whose_source_is_gone(self, boost, moved_on, default_md,
                                         work, monkeypatch):
        from boost_cli.core import registry
        tap = registry.get(moved_on["tap"])
        (tap.path / moved_on["source_file"]).unlink()
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        out = _flat(boost("sync").out)
        assert _MOVED in out
        assert "source is gone" not in out
        assert _block(work / "CLAUDE.md") == _want_block()
        assert default_md.read_text(encoding="utf-8") == MINE

    def test_a_copy_already_there_is_not_doubled(self, boost, moved_on,
                                                 default_md, work,
                                                 monkeypatch):
        # A move cut short after the new file was written.
        there = rules.merge_block(WORK_NOTES, RULE, _want_block())
        (work / "CLAUDE.md").write_text(there, encoding="utf-8")
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        assert _MOVED in _flat(boost("sync").out)
        assert (work / "CLAUDE.md").read_text(encoding="utf-8") == there
        assert default_md.read_text(encoding="utf-8") == MINE
        # The file was the user's before the move reached it.
        assert self._held(moved_on)["created"] is False

    @pytest.mark.skipif(sys.platform == "win32"
                        or (hasattr(os, "geteuid") and os.geteuid() == 0),
                        reason="POSIX modes, which root ignores")
    @pytest.mark.parametrize("shape", ["read-only", "under-read-only",
                                       "a-file"])
    def test_a_config_dir_that_refuses_is_left_to_the_reinstall(
            self, boost, ruletap, default_md, sandbox, monkeypatch, request,
            shape):
        # The move wrote first and asked nothing, so sync and heal crashed
        # (exit 70, PermissionError / FileExistsError). 7031d162 re-installed
        # and named the dir; so does this, and the block stays put.
        boost("install", RULE)
        if shape == "a-file":
            cfg = sandbox / "w"
            cfg.write_text("x\n", encoding="utf-8")
        else:
            ro = sandbox / "ro"
            ro.mkdir()
            cfg = ro if shape == "read-only" else ro / "w"
            ro.chmod(0o555)
            request.addfinalizer(lambda: ro.chmod(0o755))
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
        assert "would move" not in boost("heal", "--dry-run", expect=None).out
        out = _flat(boost("sync", expect=1).out)
        assert "moved rule" not in out
        assert ("is not writable" in out) != (shape == "a-file")
        assert ("is not a directory" in out) == (shape == "a-file")
        assert _block(default_md) == _want_block()
        # The re-install's own record of the refusal, as on 7031d162.
        [row] = [m for m in lockfile.get_rule(RULE)["materializations"]
                 if m.get("agent") == "claude-code"]
        assert row["unwritable"] is True
        assert "moved rule" not in _flat(boost("heal", expect=1).out)

    def test_codex_is_re_installed_as_before(self, boost, ruletap, work,
                                             tmp_path, monkeypatch):
        # What 803372d0 does for a relocated CODEX_HOME, whose pinned rule
        # it declines: the verbatim move is Claude Code's alone.
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        boost("install", RULE)
        boost("pin", RULE)
        _advance(ruletap)
        boost("update")
        monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codexhome"))
        out = _flat(boost("sync", expect=1).out)
        assert ("rule %s is pinned and its tap source has moved — repair "
                "declined" % RULE) in out
        assert "moved rule" not in out
        assert _block(work / "CLAUDE.md") == _want_block()

    def test_other_text_there_is_the_tap_install_s_to_replace(
            self, boost, ruletap, default_md, work, monkeypatch):
        boost("install", RULE)
        (work / "CLAUDE.md").write_text(
            rules.merge_block(WORK_NOTES, RULE, "# mine\n\nother"),
            encoding="utf-8")
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        out = _flat(boost("sync").out)
        assert "moved rule" not in out
        assert "re-materialized rule %s" % RULE in out
        assert _block(work / "CLAUDE.md") == _want_block()


class TestUninstall:
    def test_a_block_recorded_before_the_variable(self, boost, ruletap,
                                                  default_md, work,
                                                  monkeypatch):
        boost("install", RULE)
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        boost("uninstall", RULE)
        assert default_md.read_text(encoding="utf-8") == MINE
        assert not os.path.lexists(work / "CLAUDE.md")

    def test_a_block_recorded_under_the_variable(self, boost, ruletap,
                                                 default_md, work,
                                                 monkeypatch):
        (work / "CLAUDE.md").write_text(WORK_NOTES, encoding="utf-8")
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        boost("install", RULE)
        monkeypatch.delenv("CLAUDE_CONFIG_DIR")
        boost("uninstall", RULE)
        assert (work / "CLAUDE.md").read_text(encoding="utf-8") == WORK_NOTES
        assert default_md.read_text(encoding="utf-8") == MINE

    def test_after_a_move(self, boost, ruletap, default_md, work,
                          monkeypatch):
        boost("install", RULE)
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        boost("sync")
        boost("uninstall", RULE)
        assert default_md.read_text(encoding="utf-8") == MINE
        assert not os.path.lexists(work / "CLAUDE.md")


class TestTheRecordHolds:
    """boost records the dir once (``claude_config_dir`` in config.json) and
    every later run writes there, whatever its own shell says. It used to
    read the variable from each run's environment, so a plain terminal
    without it moved every block back to ``~/.claude/CLAUDE.md`` and a
    Claude session that exported it moved them out again."""

    NOTE_TAIL = (", but boost keeps Claude Code's user-scope rules for the "
                 "recorded claude_config_dir, ~/.claude-work — change it with "
                 "`boost config set claude_config_dir <dir>`, or drop it with "
                 "`boost config unset claude_config_dir`")

    @pytest.fixture()
    def installed(self, boost, ruletap, default_md, work, monkeypatch):
        (work / "CLAUDE.md").write_text(WORK_NOTES, encoding="utf-8")
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        boost("install", RULE)
        assert _claude_rows() == [str(work / "CLAUDE.md")]
        return work / "CLAUDE.md"

    def _nothing_moved(self, boost, installed, default_md):
        assert "● healthy" in boost("doctor").out
        again = boost("sync").out
        assert "re-materialized" not in again
        assert "moved rule" not in again
        assert _block(installed) == _want_block()
        assert rules.strip_block(installed.read_text(encoding="utf-8"),
                                 RULE) == WORK_NOTES
        assert default_md.read_text(encoding="utf-8") == MINE
        assert _claude_rows() == [str(installed)]

    def test_a_shell_without_the_variable_moves_nothing(
            self, boost, installed, default_md, monkeypatch):
        monkeypatch.delenv("CLAUDE_CONFIG_DIR")
        out = _flat(boost("doctor").out)
        # A note, not an issue: the exit code and the verdict are unmoved.
        assert ("this shell does not set CLAUDE_CONFIG_DIR"
                + self.NOTE_TAIL) in out
        self._nothing_moved(boost, installed, default_md)
        assert _flat(boost("verify").out).startswith("%s ok rule" % RULE)

    def test_a_shell_with_another_value_moves_nothing(
            self, boost, installed, default_md, sandbox, monkeypatch):
        other = sandbox / ".claude-other"
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(other))
        out = _flat(boost("doctor").out)
        assert ("this shell sets CLAUDE_CONFIG_DIR to %s" % other
                + self.NOTE_TAIL) in out
        self._nothing_moved(boost, installed, default_md)
        assert not os.path.lexists(other)

    def test_the_first_command_records_it_once_and_says_so(
            self, boost, ruletap, work, monkeypatch):
        import json
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        res = boost("doctor", "--json")
        json.loads(res.out)          # stdout stays the report
        assert _flat(res.err) == (
            "recorded claude_config_dir = ~/.claude-work, from "
            "CLAUDE_CONFIG_DIR: boost now keeps Claude Code's user-scope "
            "rules for that dir, whatever a later shell sets — undo it with "
            "`boost config unset claude_config_dir` from a shell without the "
            "variable")
        assert boost("config", "get", "claude_config_dir").out == (
            "%s\n" % work)
        assert "recorded" not in boost("doctor", "--json").err
        assert "this shell" not in boost("doctor").out

    @pytest.mark.parametrize("argv", [
        ("install", RULE), ("uninstall", RULE), ("reinstall", RULE),
        ("sync",), ("heal",), ("doctor",)])
    def test_each_command_that_touches_these_rules_records_it(
            self, boost, ruletap, work, monkeypatch, argv):
        if argv[0] in ("uninstall", "reinstall"):
            boost("install", RULE)
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        assert "recorded claude_config_dir" in boost(*argv, expect=None).err
        assert rules.recorded_claude_config_dir() == work

    @pytest.mark.parametrize("argv", [("verify",), ("list",), ("update",)])
    def test_other_commands_only_read_it(self, boost, ruletap, work,
                                         monkeypatch, argv):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        assert "recorded" not in boost(*argv, expect=None).err
        assert rules.recorded_claude_config_dir() is None

    def test_the_undo_it_names_puts_the_block_back(self, boost, installed,
                                                   default_md, monkeypatch):
        monkeypatch.delenv("CLAUDE_CONFIG_DIR")
        boost("config", "unset", "claude_config_dir")
        out = _flat(boost("doctor", expect=1).out)
        assert ("rule %s for claude-code is at ~/.claude-work/CLAUDE.md, but "
                "Claude Code now reads ~/.claude/CLAUDE.md — run `boost sync` "
                "to move it" % RULE) in out
        boost("sync")
        assert "● healthy" in boost("doctor").out
        assert _block(default_md) == _want_block()
        assert rules.strip_block(default_md.read_text(encoding="utf-8"),
                                 RULE) == MINE
        assert installed.read_text(encoding="utf-8") == WORK_NOTES

    def test_config_set_moves_it_and_refuses_a_relative_dir(
            self, boost, installed, sandbox, monkeypatch):
        monkeypatch.delenv("CLAUDE_CONFIG_DIR")
        res = boost("config", "set", "claude_config_dir", "work", expect=1)
        assert "absolute" in res.err
        assert rules.recorded_claude_config_dir() == installed.parent
        other = sandbox / ".claude-other"
        boost("config", "set", "claude_config_dir", str(other))
        assert "run `boost sync` to move it" in _flat(
            boost("doctor", expect=1).out)
        boost("sync")
        assert "● healthy" in boost("doctor").out
        assert _block(other / "CLAUDE.md") == _want_block()
        assert installed.read_text(encoding="utf-8") == WORK_NOTES


class TestScheduledUpdate:
    """launchd and cron run `boost update` with only what
    `configuration._schedule_env` hands them, which carries no
    ``CLAUDE_CONFIG_DIR``. The record is what places the block, so the job's
    refresh of a changed rule rewrites it where it is."""

    def test_the_job_refreshes_the_block_where_it_is(self, boost, ruletap,
                                                     default_md, work,
                                                     monkeypatch):
        from boost_cli.commands import configuration
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        boost("install", RULE)
        job_env = configuration._schedule_env()
        assert "CLAUDE_CONFIG_DIR" not in job_env
        # The job's environment, not the shell's.
        monkeypatch.delenv("CLAUDE_CONFIG_DIR")
        for k, v in job_env.items():
            monkeypatch.setenv(k, v)
        _advance(ruletap)
        assert "refreshed rule %s" % RULE in boost("update").out
        assert _block(work / "CLAUDE.md") == "# %s\n\nNew words." % RULE
        assert default_md.read_text(encoding="utf-8") == MINE
        assert _claude_rows() == [str(work / "CLAUDE.md")]


class TestUnrecordedBlocks:
    """`store.orphaned_rule_blocks` reads the user-scope files for boost
    blocks no lock row records. With the variable set, Claude Code has two:
    the one in that dir, which boost writes, and ``~/.claude/CLAUDE.md``,
    whose unrecorded blocks doctor named on 803372d0 and still names.

    A block in the second is named with the remedy that clears it:
    ``boost install NAME`` writes the first file and takes that block out
    (`store._take_out_unrecorded`). A *recorded* block left there is what
    doctor counts as a move (`TestLeftInTheDefaultFile`).
    """

    LEFT = ("~/.claude/CLAUDE.md carries the block of rule ghost, which the "
            "lock does not record there, and boost writes Claude Code's rules "
            "to ~/.claude-work/CLAUDE.md, the recorded claude_config_dir — "
            "`boost install ghost` writes the tap's text there and takes this "
            "block out, or delete the block by hand")

    def _ghost(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rules.merge_block(MINE, "ghost", "# ghost\n\nboo"),
                        encoding="utf-8")

    def test_one_in_the_config_dir_is_found(self, boost, sandbox, work,
                                            monkeypatch):
        _record(work)
        self._ghost(work / "CLAUDE.md")
        assert store.orphaned_rule_blocks({}) == [
            ("ghost", str(work / "CLAUDE.md"))]

    def test_one_left_in_the_default_file_is_still_named(self, boost, sandbox,
                                                         work, monkeypatch):
        default = sandbox / ".claude" / "CLAUDE.md"
        self._ghost(default)
        _record(work)
        assert store.orphaned_rule_blocks({}) == [("ghost", str(default))]
        out = _flat(boost("doctor", expect=1).out)
        assert self.LEFT in out
        assert self.LEFT in _flat(boost("heal", expect=1).out)

    def test_each_file_once(self, boost, sandbox, work, monkeypatch):
        default = sandbox / ".claude" / "CLAUDE.md"
        self._ghost(default)
        self._ghost(work / "CLAUDE.md")
        _record(work)
        assert store.orphaned_rule_blocks({}) == [
            ("ghost", str(work / "CLAUDE.md")), ("ghost", str(default))]
        out = _flat(boost("doctor", expect=1).out)
        assert self.LEFT in out
        assert ("~/.claude-work/CLAUDE.md carries the block of rule ghost, "
                "which the lock does not record — no boost command removes "
                "it until `boost install ghost` re-records it") in out

    def test_a_block_the_installed_rule_does_not_record_is_named(
            self, boost, ruletap, default_md, work, monkeypatch):
        # Keyed on the name alone, any row of the rule hid every block of it,
        # and doctor said healthy over one in a file no row names.
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        boost("install", RULE)
        default_md.write_text(rules.merge_block(MINE, RULE, "# mine"),
                              encoding="utf-8")
        assert store.orphaned_rule_blocks() == [(RULE, str(default_md))]
        out = _flat(boost("doctor", expect=1).out)
        assert ("~/.claude/CLAUDE.md carries the block of rule %s" % RULE) \
            in out
        assert "● healthy" not in out

    def test_unset_names_it_as_before(self, boost, sandbox):
        default = sandbox / ".claude" / "CLAUDE.md"
        self._ghost(default)
        assert store.orphaned_rule_blocks({}) == [("ghost", str(default))]
        out = _flat(boost("doctor", expect=1).out)
        assert ("~/.claude/CLAUDE.md carries the block of rule ghost, which "
                "the lock does not record — no boost command removes it "
                "until `boost install ghost` re-records it") in out
        assert "instead while CLAUDE_CONFIG_DIR" not in out


class TestOutsideHome:
    """The variable can name a dir outside ``$HOME``, which neither the
    home nor the row's ``~/.claude`` places."""

    @pytest.fixture()
    def far(self, tmp_path, monkeypatch):
        d = tmp_path / "elsewhere"
        d.mkdir()
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(d))
        return d

    def test_install_doctor_and_uninstall(self, boost, ruletap, default_md,
                                          far):
        boost("install", RULE)
        assert _block(far / "CLAUDE.md") == _want_block()
        assert "fully materialized" in boost("doctor").out
        boost("uninstall", RULE)
        assert not os.path.lexists(far / "CLAUDE.md")
        assert default_md.read_text(encoding="utf-8") == MINE

    def test_a_snapshot_restores_on_the_machine_that_saved_it(
            self, boost, ruletap, far):
        # Refused before `lockfile._rehome` placed the row: "rule tdd-first
        # records files outside this home that boost cannot place in it".
        from boost_cli.core import paths
        boost("install", RULE)
        boost("snapshot", "save", "s1")
        snap = next(paths.snapshots_dir().glob("snap-*.tar.gz")).name
        boost("snapshot", "restore", snap[:-len(".tar.gz")], "-y")
        assert _claude_rows() == [str(far / "CLAUDE.md")]
        assert "fully materialized" in boost("doctor").out

    def test_a_snapshot_restores_without_the_variable(
            self, boost, ruletap, default_md, far, monkeypatch):
        # Refused whole before the sidecar recorded the dir: "rule tdd-first
        # records files outside this home that boost cannot place in it".
        # The record outlives the shell, so the row stays where it is.
        from boost_cli.core import paths
        boost("install", RULE)
        boost("snapshot", "save", "s1")
        snap = next(paths.snapshots_dir().glob("snap-*.tar.gz")).name
        monkeypatch.delenv("CLAUDE_CONFIG_DIR")
        boost("snapshot", "restore", snap[:-len(".tar.gz")], "-y")
        assert _claude_rows() == [str(far / "CLAUDE.md")]
        assert _block(far / "CLAUDE.md") == _want_block()
        assert default_md.read_text(encoding="utf-8") == MINE
        assert "● healthy" in boost("doctor").out


class TestAClaudeProfileRowThere:
    """A hand-added agent row for the profile in the recorded dir
    (``agents.claude-work``, ``skills_only`` false) writes each rule into
    ``<dir>/rules/``, which Claude Code reads there. Writing the
    ``CLAUDE.md`` beside it as well loaded every rule twice under that
    profile, with doctor healthy; on 803372d0 it was loaded once, the
    claude-code row writing ``~/.claude/CLAUDE.md``. So that row keeps
    ``~/.claude/CLAUDE.md`` while such a row reads the dir."""

    @pytest.fixture()
    def profile(self, boost, ruletap, sandbox, work):
        (work / ".claude.json").write_text("{}", encoding="utf-8")
        boost("config", "set", "agents.claude-work",
              '{"dir": "%s", "skills_only": false}' % (work / "skills"))
        return work

    def _loaded_once(self, boost, default_md, work):
        assert _block(default_md) == _want_block()
        assert not os.path.lexists(work / "CLAUDE.md") or (
            RULE not in rules.block_names(
                (work / "CLAUDE.md").read_text(encoding="utf-8")))
        assert (work / "rules" / (RULE + ".md")).is_file()
        assert _claude_rows() == [str(default_md)]
        assert "● healthy" in boost("doctor").out

    def test_each_rule_is_loaded_once(self, boost, profile, default_md,
                                      monkeypatch):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(profile))
        boost("install", RULE)
        assert rules.recorded_claude_config_dir() == profile
        self._loaded_once(boost, default_md, profile)

    def test_a_row_added_after_the_move_is_cleared_by_sync(
            self, boost, ruletap, default_md, work, monkeypatch):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        boost("install", RULE)
        assert _claude_rows() == [str(work / "CLAUDE.md")]
        (work / ".claude.json").write_text("{}", encoding="utf-8")
        boost("config", "set", "agents.claude-work",
              '{"dir": "%s", "skills_only": false}' % (work / "skills"))
        out = _flat(boost("doctor", expect=1).out)
        assert "run `boost sync`" in out
        boost("sync")
        self._loaded_once(boost, default_md, work)

    def test_a_skills_only_row_takes_no_rule(self, boost, ruletap, default_md,
                                             work, monkeypatch):
        # It writes nothing into rules/, so the CLAUDE.md there is the one.
        (work / ".claude.json").write_text("{}", encoding="utf-8")
        boost("config", "set", "agents.claude-work",
              '{"dir": "%s", "skills_only": true}' % (work / "skills"))
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        boost("install", RULE)
        assert _claude_rows() == [str(work / "CLAUDE.md")]
        assert not os.path.lexists(work / "rules")

    def test_an_edited_block_moved_back_is_left_to_the_reinstall(
            self, boost, ruletap, default_md, work, monkeypatch):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(work))
        boost("install", RULE)
        p = work / "CLAUDE.md"
        p.write_text(p.read_text(encoding="utf-8").replace(BODY, "Mine now."),
                     encoding="utf-8")
        (work / ".claude.json").write_text("{}", encoding="utf-8")
        boost("config", "set", "agents.claude-work",
              '{"dir": "%s", "skills_only": false}' % (work / "skills"))
        out = _flat(boost("doctor", expect=1).out)
        assert "`boost reinstall %s`" % RULE in out
        assert "discarding the edit" in out
        assert "is at ~/.claude-work/CLAUDE.md, but Claude Code now reads " \
            "~/.claude/CLAUDE.md" in out
        assert "recorded claude_config_dir" not in out
        # The new row's own line names `boost sync`, which writes its file
        # and leaves the edit; the reinstall clears both.
        boost("sync")
        assert "discarding the edit" in _flat(boost("doctor", expect=1).out)
        boost("reinstall", RULE)
        # The file held only the block boost wrote there: it goes with it.
        assert not os.path.lexists(p)
        self._loaded_once(boost, default_md, work)
