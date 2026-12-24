# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost sync` moves a Claude Code block left behind when boost recorded a
``CLAUDE_CONFIG_DIR`` as it is (`store.movable_blocks`, `store.move_blocks`).

Claude Code 2.1.347 reads ``$CLAUDE_CONFIG_DIR/CLAUDE.md`` instead of
``~/.claude/CLAUDE.md`` while the variable is set. Doctor counts a block
left in the old file and names `boost sync`, which re-installed the rule
from its tap: a pinned rule whose source had moved was declined (exit 1,
the block still where Claude Code does not read it), a rule whose source
had gone could not move, and an unpinned one took the tap's newer text
unreviewed. The move reads the recorded body out of the old file instead.

verify, drift and health read such a block where it is, as before the
variable counted (`integrity.materialized_status`): the owner scoped the
report to doctor.
"""
from __future__ import annotations

import os
import subprocess

import pytest

from boost_cli.core import agents, integrity, lockfile, paths, rules, store
from boost_cli.errors import BoostError

RULE = "tdd-first"
BODY = "# %s\n\nWrite the failing test before the code." % RULE
MINE = "# my notes\n\nkeep me\n"
WORK_NOTES = "# work notes\n"


@pytest.fixture()
def ruletap(boost, tmp_path):
    src = tmp_path / "rule-tap"
    (src / "rules").mkdir(parents=True)
    (src / "rules" / (RULE + ".mdc")).write_text(
        "---\ndescription: Write the test first.\nalwaysApply: true\n---\n"
        "Write the failing test before the code.\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "."], cwd=src, check=True)
    subprocess.run(["git", "add", "-A"], cwd=src, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-qm", "init"], cwd=src, check=True)
    boost("tap", str(src))
    return src


@pytest.fixture()
def default_md(sandbox):
    p = sandbox / ".claude" / "CLAUDE.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(MINE, encoding="utf-8")
    return p


@pytest.fixture()
def work(sandbox):
    d = sandbox / ".claude-work"
    d.mkdir()
    return d


def _record(d):
    """Record ``d`` as the Claude config dir, as `boost config set` does."""
    from boost_cli.core import config
    config.set_value(rules.CLAUDE_CONFIG_KEY, str(d))


def _forget():
    """Drop the record, as `boost config unset` does."""
    from boost_cli.core import config
    config.unset(rules.CLAUDE_CONFIG_KEY)


@pytest.fixture()
def left(boost, ruletap, default_md, work, monkeypatch):
    """Installed before boost recorded ``work`` as the config dir."""
    boost("install", RULE)
    _record(work)
    return default_md


def _entry():
    return lockfile.get_rule(RULE)


def _claude_row(entry=None):
    return next(m for m in (entry or _entry())["materializations"]
                if m.get("agent") == "claude-code")


def _set_claude_row(**fields):
    entry = _entry()
    for m in entry["materializations"]:
        if m.get("agent") == "claude-code":
            m.update(fields)
    lockfile.set_rule(RULE, entry)


class TestMovableBlocks:
    def test_the_left_behind_block(self, left, work):
        entry = _entry()
        assert store.movable_blocks(RULE, entry) == [store.BlockMove(
            _claude_row(entry), work / "CLAUDE.md", BODY)]

    def test_none_while_the_variable_is_unset(self, left, monkeypatch):
        _forget()
        assert store.movable_blocks(RULE, _entry()) == []

    def test_none_for_the_move_back(self, boost, ruletap, default_md, work,
                                    monkeypatch):
        # Relocated, but re-installed as every other relocation is.
        _record(work)
        boost("install", RULE)
        _forget()
        entry = _entry()
        assert agents.relocated_to("rule", RULE, entry, _claude_row(entry))
        assert store.movable_blocks(RULE, entry) == []

    def test_none_for_a_row_already_there(self, boost, ruletap, work,
                                          monkeypatch):
        _record(work)
        boost("install", RULE)
        assert store.movable_blocks(RULE, _entry()) == []

    def test_only_claude_code_rows(self, left, boost, sandbox, work):
        boost("config", "set", "agents.gemini.dir", "~/.gemini2/skills")
        entry = _entry()
        assert agents.relocated_to(
            "rule", RULE, entry,
            next(m for m in entry["materializations"]
                 if m.get("agent") == "gemini")) is not None
        assert [mv.row.get("agent") for mv in
                store.movable_blocks(RULE, entry)] == ["claude-code"]

    @pytest.mark.parametrize("fields", [
        {"sha256": ""}, {"unwritable": True}, {"stale": True},
        {"mode": rules.MODE_FILE}])
    def test_none_for_a_row_it_cannot_vouch_for(self, left, fields):
        _set_claude_row(**fields)
        assert store.movable_blocks(RULE, _entry()) == []

    def test_none_for_an_edited_block(self, left):
        left.write_text(rules.merge_block(MINE, RULE, BODY + " Edited."),
                        encoding="utf-8")
        assert store.movable_blocks(RULE, _entry()) == []

    def test_none_for_a_damaged_block(self, left):
        start, _end = rules.markers(RULE)
        left.write_text(MINE + start + "\n" + BODY + "\n", encoding="utf-8")
        assert store.movable_blocks(RULE, _entry()) == []

    def test_none_for_two_copies(self, left):
        text = left.read_text(encoding="utf-8")
        start, end = rules.markers(RULE)
        left.write_text(text + "\n" + start + "\n" + BODY + "\n" + end + "\n",
                        encoding="utf-8")
        assert len(rules.block_spans(left.read_text(encoding="utf-8"),
                                     RULE)) == 2
        assert store.movable_blocks(RULE, _entry()) == []

    def test_none_for_a_file_that_is_not_utf8(self, left):
        left.write_bytes(b"\xff\xfe" + left.read_bytes())
        assert store.movable_blocks(RULE, _entry()) == []

    def test_none_when_the_old_file_is_gone(self, left):
        left.unlink()
        assert store.movable_blocks(RULE, _entry()) == []

    def test_none_over_other_text_of_the_rule_there(self, left, work):
        (work / "CLAUDE.md").write_text(
            rules.merge_block(WORK_NOTES, RULE, "# mine"), encoding="utf-8")
        assert store.movable_blocks(RULE, _entry()) == []

    def test_none_over_a_damaged_destination(self, left, work):
        start, _end = rules.markers(RULE)
        (work / "CLAUDE.md").write_text(start + "\n", encoding="utf-8")
        assert store.movable_blocks(RULE, _entry()) == []

    def test_none_over_a_destination_that_is_not_utf8(self, left, work):
        (work / "CLAUDE.md").write_bytes(b"\xff\xfe")
        assert store.movable_blocks(RULE, _entry()) == []

    @pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0,
                        reason="POSIX modes, which root ignores")
    def test_none_into_a_dir_that_refuses_writes(self, left, work, request):
        work.chmod(0o555)
        request.addfinalizer(lambda: work.chmod(0o755))
        assert store.movable_blocks(RULE, _entry()) == []

    def test_none_where_a_file_is_in_the_way(self, left, sandbox,
                                             monkeypatch):
        (sandbox / "w").write_text("x\n", encoding="utf-8")
        _record(sandbox / "w")
        assert store.movable_blocks(RULE, _entry()) == []

    @pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0,
                        reason="POSIX modes, which root ignores")
    def test_none_out_of_a_dir_that_refuses_writes(self, left, request):
        left.parent.chmod(0o555)
        request.addfinalizer(lambda: left.parent.chmod(0o755))
        assert store.movable_blocks(RULE, _entry()) == []

    def test_the_same_body_there_is_a_move_cut_short(self, left, work):
        (work / "CLAUDE.md").write_text(
            rules.merge_block(WORK_NOTES, RULE, BODY), encoding="utf-8")
        assert [mv.dest for mv in store.movable_blocks(RULE, _entry())] == [
            work / "CLAUDE.md"]

    def test_another_rules_block_there_is_no_obstacle(self, left, work):
        (work / "CLAUDE.md").write_text(
            rules.merge_block(WORK_NOTES, "other", "# other"),
            encoding="utf-8")
        assert len(store.movable_blocks(RULE, _entry())) == 1


class TestMoveBlocks:
    def test_moves_the_block_and_only_the_block(self, left, work):
        before = _entry()
        assert store.move_blocks(RULE) == [
            "moved rule %s's block from ~/.claude/CLAUDE.md to "
            "~/.claude-work/CLAUDE.md" % RULE]
        assert left.read_text(encoding="utf-8") == MINE
        assert rules.read_block((work / "CLAUDE.md").read_text(
            encoding="utf-8"), RULE) == BODY
        after = _entry()
        assert {k: v for k, v in after.items() if k != "materializations"} \
            == {k: v for k, v in before.items() if k != "materializations"}
        assert _claude_row(after) == dict(
            _claude_row(before), path=str(work / "CLAUDE.md"), created=True)
        others = [m for m in after["materializations"]
                  if m.get("agent") != "claude-code"]
        assert others == [m for m in before["materializations"]
                          if m.get("agent") != "claude-code"]
        assert store.move_blocks(RULE) == []

    def test_a_users_file_there_is_not_boosts(self, left, work):
        (work / "CLAUDE.md").write_text(WORK_NOTES, encoding="utf-8")
        store.move_blocks(RULE)
        text = (work / "CLAUDE.md").read_text(encoding="utf-8")
        assert rules.strip_block(text, RULE) == WORK_NOTES
        assert _claude_row()["created"] is False

    def test_a_copy_already_there_is_not_written_twice(self, left, work):
        there = rules.merge_block(WORK_NOTES, RULE, BODY)
        (work / "CLAUDE.md").write_text(there, encoding="utf-8")
        store.move_blocks(RULE)
        assert (work / "CLAUDE.md").read_text(encoding="utf-8") == there
        assert left.read_text(encoding="utf-8") == MINE
        assert _claude_row()["path"] == str(work / "CLAUDE.md")

    def test_an_old_file_boost_made_goes_when_emptied(self, boost, ruletap,
                                                      sandbox, work,
                                                      monkeypatch):
        boost("install", RULE)
        made = sandbox / ".claude" / "CLAUDE.md"
        _record(work)
        store.move_blocks(RULE)
        assert not made.exists()
        assert rules.read_block((work / "CLAUDE.md").read_text(
            encoding="utf-8"), RULE) == BODY

    def test_the_config_dir_is_made(self, left, sandbox, monkeypatch):
        far = sandbox / "not" / "yet"
        _record(far)
        store.move_blocks(RULE)
        assert rules.read_block((far / "CLAUDE.md").read_text(
            encoding="utf-8"), RULE) == BODY

    def test_nothing_to_move_writes_nothing(self, left, monkeypatch):
        _forget()
        before = _entry()
        assert store.move_blocks(RULE) == []
        assert _entry() == before

    def test_an_unknown_rule_moves_nothing(self, sandbox):
        assert store.move_blocks("no-such-rule") == []

    def test_a_lock_that_refuses_leaves_a_file_boost_made(self, boost,
                                                          ruletap, sandbox,
                                                          work, monkeypatch):
        # The old block came out before the lock was written, and the undo
        # could not bring back a file the strip had deleted: the block was
        # then in neither file while the row named the old one.
        boost("install", RULE)
        made = sandbox / ".claude" / "CLAUDE.md"
        old = made.read_text(encoding="utf-8")
        _record(work)
        before = _entry()

        def refuse(name, entry):
            raise OSError("lock refused")
        monkeypatch.setattr(lockfile, "set_rule", refuse)
        with pytest.raises(OSError, match="lock refused"):
            store.move_blocks(RULE)
        assert made.read_text(encoding="utf-8") == old
        assert not (work / "CLAUDE.md").exists()
        assert _entry() == before

    def test_both_rows_are_recorded_before_the_old_block_goes(
            self, left, work, monkeypatch):
        # A stop between the lock and the strip leaves a lock that matches
        # the disk -- the block in both files, a row for each -- and the
        # next run finishes the move.
        def stop(*_a, **_k):
            raise KeyboardInterrupt
        real = store._retire_block
        monkeypatch.setattr(store, "_retire_block", stop)
        with pytest.raises(KeyboardInterrupt):
            store.move_blocks(RULE)
        monkeypatch.setattr(store, "_retire_block", real)
        assert [m["path"] for m in _entry()["materializations"]
                if m.get("agent") == "claude-code"] == [
            str(work / "CLAUDE.md"), str(left)]
        assert rules.read_block(left.read_text(encoding="utf-8"),
                                RULE) == BODY
        assert len(store.move_blocks(RULE)) == 1
        assert [m["path"] for m in _entry()["materializations"]
                if m.get("agent") == "claude-code"] == [
            str(work / "CLAUDE.md")]
        assert left.read_text(encoding="utf-8") == MINE

    def test_an_old_file_that_refuses_the_strip_is_named(self, left, work,
                                                         monkeypatch):
        def refuse(*_a, **_k):
            raise PermissionError("no")
        monkeypatch.setattr(store, "_retire_block", refuse)
        [line] = store.move_blocks(RULE)
        assert line == (
            "rule %s's block was copied to ~/.claude-work/CLAUDE.md but not "
            "taken out of ~/.claude/CLAUDE.md: no — run `boost sync` once it "
            "can be written" % RULE)
        assert store.is_unrepaired(line)
        assert not store.is_unrepaired(
            "moved rule %s's block from a to b" % RULE)
        assert [m["path"] for m in _entry()["materializations"]
                if m.get("agent") == "claude-code"] == [
            str(work / "CLAUDE.md"), str(left)]

    def test_an_old_block_edited_meanwhile_stays_recorded(self, left, work,
                                                          monkeypatch):
        monkeypatch.setattr(store, "_retire_block", lambda *_a: False)
        [line] = store.move_blocks(RULE)
        assert line == (
            "rule %s's block was copied to ~/.claude-work/CLAUDE.md but not "
            "taken out of ~/.claude/CLAUDE.md: it changed during the move — "
            "run `boost sync` once it can be written" % RULE)
        assert len([m for m in _entry()["materializations"]
                    if m.get("agent") == "claude-code"]) == 2

    @pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0,
                        reason="POSIX modes, which root ignores")
    def test_a_store_that_refuses_the_record_writes_nothing(
            self, left, sandbox, monkeypatch, request):
        # Asked before the first write, as an install asks: otherwise the
        # config dir was made, written, and left behind empty by the undo.
        far = sandbox / "not-yet"
        _record(far)
        store_dir = paths.store_dir()
        store_dir.chmod(0o555)
        request.addfinalizer(lambda: store_dir.chmod(0o755))
        with pytest.raises(BoostError):
            store.move_blocks(RULE)
        assert not os.path.lexists(far)
        assert rules.read_block(left.read_text(encoding="utf-8"),
                                RULE) == BODY

    def test_a_lock_that_refuses_puts_both_files_back(self, left, work,
                                                      monkeypatch):
        (work / "CLAUDE.md").write_text(WORK_NOTES, encoding="utf-8")
        old = left.read_text(encoding="utf-8")
        before = _entry()

        def refuse(name, entry):
            raise OSError("lock refused")
        monkeypatch.setattr(lockfile, "set_rule", refuse)
        with pytest.raises(OSError, match="lock refused"):
            store.move_blocks(RULE)
        assert left.read_text(encoding="utf-8") == old
        assert (work / "CLAUDE.md").read_text(encoding="utf-8") == WORK_NOTES
        assert _entry() == before


class TestSyncAroundTheMove:
    def test_the_plan_lists_it_and_the_run_moves_only(self, left, work):
        plan = store.sync_plan()
        assert ("rule", RULE) in plan["missing_materializations"]
        actions = store.sync_apply(plan)
        assert actions == [
            "moved rule %s's block from ~/.claude/CLAUDE.md to "
            "~/.claude-work/CLAUDE.md" % RULE]
        assert ("rule", RULE) not in store.sync_plan()[
            "missing_materializations"]

    def test_the_preview_words_the_move_alone(self, left, work):
        lines = store.sync_preview(store.sync_plan())
        assert ("would move rule %s's block from ~/.claude/CLAUDE.md to "
                "~/.claude-work/CLAUDE.md" % RULE) in lines
        assert not any("re-materialize" in ln for ln in lines)
        assert not (work / "CLAUDE.md").exists()

    def test_another_fault_still_goes_to_the_reinstall(self, left, boost,
                                                       work):
        boost("config", "set", "agents.cursor.dir", "~/.cursor2/skills")
        plan = store.sync_plan()
        lines = store.sync_preview(plan)
        assert any(ln.startswith("would move rule %s's block" % RULE)
                   for ln in lines)
        assert "would re-materialize rule %s from rule-tap" % RULE in lines
        actions = store.sync_apply(plan)
        assert actions[0].startswith("moved rule %s's block" % RULE)
        assert "re-materialized rule %s from rule-tap" % RULE in actions
        assert _claude_row()["path"] == str(work / "CLAUDE.md")
        assert ("rule", RULE) not in store.sync_plan()[
            "missing_materializations"]

    @pytest.mark.parametrize("err", [OSError("refused"),
                                     BoostError("store refused")])
    def test_a_move_that_fails_goes_to_the_reinstall(self, left, work,
                                                     monkeypatch, err):
        # A dir that changed between the check and the write: the move has
        # undone itself, and the rest of the run goes on.
        def fail(name):
            raise err
        monkeypatch.setattr(store, "move_blocks", fail)
        actions = store.sync_apply(store.sync_plan())
        assert actions == ["re-materialized rule %s from rule-tap" % RULE]
        assert _claude_row()["path"] == str(work / "CLAUDE.md")

    def test_moving_rows_are_left_out_of_the_question(self, left):
        entry = _entry()
        assert store._rule_needs_repair(RULE, entry)
        assert not store._rule_needs_repair(
            RULE, entry, moving={id(_claude_row(entry))})
        assert store._rule_needs_repair(RULE, entry, moving={id(object())})


class TestVerifyReadsItWhereItIs:
    def test_left_by_the_variable_is_ok(self, left):
        entry = _entry()
        assert integrity.materialized_status(RULE, entry, "rule") \
            == integrity.STATUS_OK

    def test_relocated_without_the_variable_is_missing(self, left, boost,
                                                       monkeypatch):
        _forget()
        boost("config", "set", "agents.cursor.dir", "~/.cursor2/skills")
        assert integrity.materialized_status(RULE, _entry(), "rule") \
            == integrity.STATUS_MISSING

    def test_the_move_back_is_missing(self, boost, ruletap, default_md, work,
                                      monkeypatch):
        _record(work)
        boost("install", RULE)
        _forget()
        assert integrity.materialized_status(RULE, _entry(), "rule") \
            == integrity.STATUS_MISSING


class TestRelocatedToCanLeaveTheRecordOut:
    def test_left_out_the_record_names_no_move(self, left, work):
        entry = _entry()
        m = _claude_row(entry)
        assert agents.relocated_to("rule", RULE, entry, m) == (
            work / "CLAUDE.md")
        assert agents.relocated_to("rule", RULE, entry, m,
                                   follow_config_dir=False) is None

    def test_the_shell_is_not_asked(self, left, work, sandbox, monkeypatch):
        entry = _entry()
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(sandbox / "other"))
        assert agents.relocated_to("rule", RULE, entry, _claude_row(entry)) \
            == work / "CLAUDE.md"
        monkeypatch.delenv("CLAUDE_CONFIG_DIR")
        assert agents.relocated_to("rule", RULE, entry, _claude_row(entry)) \
            == work / "CLAUDE.md"

    def test_rule_target_takes_it_too(self, sandbox):
        skills = paths.home() / ".claude" / "skills"
        _record(sandbox / "w")
        assert rules.rule_target("claude-code", skills, RULE)[1] == (
            sandbox / "w" / "CLAUDE.md")
        assert rules.rule_target("claude-code", skills, RULE,
                                 follow_config_dir=False)[1] == (
            skills.parent / "CLAUDE.md")


class TestUnrecordedBlocksInBothFiles:
    """`store.orphaned_rule_blocks` reads ``~/.claude/CLAUDE.md`` as well
    while the variable names another dir: on 803372d0 doctor named a block
    there that no row records, and the variable did not remove it."""

    def _ghost(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rules.merge_block(MINE, "ghost", "# ghost"),
                        encoding="utf-8")

    def test_both_files_config_dir_first(self, sandbox, work, monkeypatch):
        default = sandbox / ".claude" / "CLAUDE.md"
        self._ghost(default)
        self._ghost(work / "CLAUDE.md")
        _record(work)
        assert store.orphaned_rule_blocks({}) == [
            ("ghost", str(work / "CLAUDE.md")), ("ghost", str(default))]
        assert store.orphaned_rule_blocks(
            self._recorded(work / "CLAUDE.md", default)) == []

    @staticmethod
    def _recorded(*files):
        return {"ghost": {"materializations": [
            {"agent": "claude-code", "path": str(f)} for f in files]}}

    def test_keyed_on_the_file_not_the_name(self, sandbox, work):
        # A row of the rule in one file says nothing about its block in the
        # other: the verifier's `boost install` after an uninstall left the
        # edited block in ~/.claude/CLAUDE.md, and doctor called it healthy.
        default = sandbox / ".claude" / "CLAUDE.md"
        self._ghost(default)
        self._ghost(work / "CLAUDE.md")
        _record(work)
        assert store.orphaned_rule_blocks(
            self._recorded(work / "CLAUDE.md")) == [("ghost", str(default))]
        assert store.orphaned_rule_blocks(self._recorded(default)) == [
            ("ghost", str(work / "CLAUDE.md"))]
        assert store.orphaned_rule_blocks({"ghost": {}}) == [
            ("ghost", str(work / "CLAUDE.md")), ("ghost", str(default))]
        # Another rule's row in that file records none of this one.
        other = {"other": self._recorded(work / "CLAUDE.md", default)["ghost"]}
        assert len(store.orphaned_rule_blocks(other)) == 2

    @pytest.mark.skipif(os.name == "nt",
                        reason="symlinked dirs need privileges on Windows")
    def test_a_row_naming_the_file_by_another_path_records_it(self, sandbox,
                                                              work):
        self._ghost(work / "CLAUDE.md")
        alias = sandbox / "alias"
        alias.symlink_to(work, target_is_directory=True)
        _record(work)
        assert store.orphaned_rule_blocks(
            self._recorded(alias / "CLAUDE.md")) == []

    def test_one_file_when_they_are_the_same(self, sandbox, monkeypatch):
        default = sandbox / ".claude" / "CLAUDE.md"
        self._ghost(default)
        assert store.orphaned_rule_blocks({}) == [("ghost", str(default))]
        _record(sandbox / ".claude")
        assert store.orphaned_rule_blocks({}) == [("ghost", str(default))]

    def test_the_line_names_the_file_read_instead(self, sandbox, work,
                                                  monkeypatch):
        default = sandbox / ".claude" / "CLAUDE.md"
        _record(work)
        assert store.rule_block_lines([("ghost", str(default))]) == [
            "~/.claude/CLAUDE.md carries the block of rule ghost, which the "
            "lock does not record, and Claude Code reads "
            "~/.claude-work/CLAUDE.md instead while CLAUDE_CONFIG_DIR is "
            "set — no boost command removes it; delete the block by hand"]
        assert store.rule_block_lines(
            [("ghost", str(work / "CLAUDE.md"))]) == [
            "~/.claude-work/CLAUDE.md carries the block of rule ghost, which "
            "the lock does not record — no boost command removes it until "
            "`boost install ghost` re-records it, or delete the block by hand"]

    def test_read_instead(self, sandbox, work, monkeypatch, boost):
        default = sandbox / ".claude" / "CLAUDE.md"
        assert store._read_instead(default) is None
        _record(work)
        assert store._read_instead(default) == work / "CLAUDE.md"
        assert store._read_instead(work / "CLAUDE.md") is None
        assert store._read_instead(sandbox / ".gemini" / "GEMINI.md") is None
        _record(sandbox / ".claude")
        assert store._read_instead(default) is None
        _record(work)
        boost("config", "set", "agents.claude-code.enabled", "false")
        assert store._read_instead(default) is None
