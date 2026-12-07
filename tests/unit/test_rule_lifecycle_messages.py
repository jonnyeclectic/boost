# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: what the rule lifecycle says about a block or file it cannot
treat as plainly boost's.

Six places where the output was false or silent:

* a block whose end marker was deleted read as present, so `sync` and `heal`
  exited 0 over it, and the refusal's alternative remedy turned the rule's
  text into unmarked prose;
* an edited block kept by `uninstall` was left with no follow-up named, the
  orphan line's `boost install` remedy then overwrote the edit unannounced,
  and the install itself said nothing;
* `doctor` prescribed `boost reinstall` for a pinned rule the pin then
  refused;
* `uninstall` of a `--local` rule whose repo had moved said "removed from"
  every agent while every file stayed;
* a `.cursorrules` or Copilot rule landed in Cursor's rules dir with no
  frontmatter, which Cursor applies only on @-mention;
* a project install created `CLAUDE.local.md`, which stops Claude Code
  (2.1.277 and later) reading the repo's `AGENTS.md`.
"""
from __future__ import annotations

import itertools
import re
import shutil
from pathlib import Path

import pytest

from boost_cli import cli
from boost_cli.commands import configuration, pkg, quality
from boost_cli.core import catalog, lockfile, paths, registry, rules, store
from boost_cli.errors import BoostError

BODY = "---\nname: %s\n---\n\nAlways %s.\n"
_SEQ = itertools.count()


@pytest.fixture()
def tap(sandbox, fixture_tap_src, tmp_path):
    src = tmp_path / ("rule-life-%d" % next(_SEQ))
    shutil.copytree(fixture_tap_src, src, symlinks=True)
    t = registry.add(str(src))
    catalog.rebuild_tap(t)
    return t


def _rule(tap, name, says="test first", rel=None, text=None):
    rel = rel or "rules/%s.mdc" % name
    src = tap.path / rel
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text(text if text is not None else BODY % (name, says),
                   encoding="utf-8")
    catalog.rebuild_tap(tap)
    return {"name": name, "kind": "rule", "tap": tap.name, "version": "1.0.0",
            "rel_dir": str(Path(rel).parent), "skill_md": rel,
            "description": "", "curated": False, "meta": {"name": name}}


def _wf(tap, name):
    rel = "commands/%s.md" % name
    src = tap.path / rel
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text("---\ndescription: d\n---\nbody\n", encoding="utf-8")
    return {"name": name, "kind": "workflow", "tap": tap.name,
            "version": "1.0.0", "rel_dir": "commands", "skill_md": rel,
            "description": "", "curated": False, "meta": {}}


def _claude_md() -> Path:
    return paths.home() / ".claude" / "CLAUDE.md"


def _cursor(name) -> Path:
    return paths.home() / ".cursor" / "rules" / (name + ".mdc")


def _flat(captured) -> str:
    return " ".join((captured.out + captured.err).split())


def _drop_line(path: Path, line: str) -> str:
    text = path.read_text(encoding="utf-8").replace(line + "\n", "")
    path.write_text(text, encoding="utf-8")
    return text


# ── (a) a half-closed block ──────────────────────────────────────────────

class TestUnclosedBlock:
    START, END = rules.markers("r")

    def test_the_hint_takes_the_rule_text_with_the_start_marker(self):
        with pytest.raises(BoostError) as ei:
            rules.require_well_formed(self.START + "\n# r\n\nx\n", "r")
        assert ei.value.hint == (
            "restore `<!-- boost:rule:r end -->` after the rule's text (or "
            "delete `<!-- boost:rule:r start -->` and the rule's text below "
            "it), then run the command again")

    @pytest.mark.parametrize("text, ok", [
        (START + "\nB\n" + END + "\n", True),
        ("mine\n" + START + "\nB\n", False),                    # no end
        (START + "\nB\n" + END + "\nold\n" + END + "\n", False),  # stray end
        ("mine\n", False),                                       # no block
    ])
    def test_a_damaged_block_is_not_a_present_one(self, sandbox, tmp_path,
                                                  text, ok):
        p = tmp_path / "CLAUDE.md"
        p.write_text(text, encoding="utf-8")
        m = {"mode": rules.MODE_CLAUDE, "path": str(p)}
        assert store._rule_materialization_ok("r", m) is ok

    def test_the_mcp_surface_can_still_ask_the_old_question(self, sandbox,
                                                            tmp_path):
        p = tmp_path / "CLAUDE.md"
        p.write_text("mine\n" + self.START + "\nB\n", encoding="utf-8")
        m = {"mode": rules.MODE_CLAUDE, "path": str(p)}
        assert store._rule_materialization_ok("r", m, damaged=False) is True

    def _installed_then_unclosed(self, tap, name):
        md = _claude_md()
        md.parent.mkdir(parents=True, exist_ok=True)
        md.write_text("# Mine\n\nKeep it short.\n", encoding="utf-8")
        store.install(_rule(tap, name))
        return md, _drop_line(md, rules.markers(name)[1])

    def test_sync_plan_lists_it(self, tap):
        self._installed_then_unclosed(tap, "pl")
        assert ("rule", "pl") in store.sync_plan()["missing_materializations"]
        assert store.sync_plan(damaged_blocks=False)[
            "missing_materializations"] == []

    def test_heal_names_it_and_exits_1(self, tap, capsys):
        md, damaged = self._installed_then_unclosed(tap, "hl")
        capsys.readouterr()
        assert quality.cmd_heal([]) == 1
        out = _flat(capsys.readouterr())
        assert ("rule hl was not re-materialized: rule hl's managed block in "
                "%s has no matching end marker" % paths.tilde(md)) in out
        assert "nothing to heal" not in out
        assert md.read_text(encoding="utf-8") == damaged
        assert lockfile.get_rule("hl") is not None

    def test_sync_names_it_and_exits_nonzero(self, tap, capsys):
        md, damaged = self._installed_then_unclosed(tap, "sy")
        capsys.readouterr()
        assert pkg.cmd_sync([]) != 0
        out = _flat(capsys.readouterr())
        assert "rule sy was not re-materialized" in out
        assert "everything in sync" not in out
        assert md.read_text(encoding="utf-8") == damaged

    def test_snapshot_restore_warns_over_it(self, tap, capsys):
        """`snapshot restore` runs the same repair, and printed every action
        under a check mark, the refusal included."""
        store.install(catalog.find("brainstorming")[0])
        md, _ = self._installed_then_unclosed(tap, "sr")
        # A real repair beside it, so the check mark is shown to survive.
        store.install(_rule(tap, "sc"))
        damaged = md.read_text(encoding="utf-8")
        capsys.readouterr()
        assert cli.main(["snapshot", "save"]) == 0
        snap = re.search(r"saved (snap-[\w-]+)", capsys.readouterr().out)
        assert snap
        _cursor("sc").unlink()
        assert cli.main(["snapshot", "restore", snap.group(1)]) == 0
        out = _flat(capsys.readouterr())
        assert ("! rule sr was not re-materialized: rule sr's managed block "
                "in %s has no matching end marker" % paths.tilde(md)) in out
        assert "✓ rule sr was not re-materialized" not in out
        assert "✓ re-materialized rule sc from %s" % tap.name in out
        assert md.read_text(encoding="utf-8") == damaged

    def test_the_mcp_doctor_reply_is_held_as_it_was(self, tap):
        """Held for the MCP parity topic: `boost_doctor` reads the plan with
        ``damaged_blocks=False`` so its reply does not change here."""
        self._installed_then_unclosed(tap, "mc")
        text, err = configuration._tool_doctor({})
        assert "missing_materializations" not in text
        assert err is False


# ── (b) an edited block kept by uninstall ─────────────────────────────────

def _installed_then_edited(tap, name):
    md = _claude_md()
    md.parent.mkdir(parents=True, exist_ok=True)
    md.write_text("# Mine\n", encoding="utf-8")
    store.install(_rule(tap, name))
    md.write_text(md.read_text(encoding="utf-8").replace(
        "Always test first.", "Always test first, in CI."), encoding="utf-8")
    return md


class TestEditedBlockKept:
    def test_uninstall_says_which_kept_path_is_a_block(self, tap):
        md = _installed_then_edited(tap, "kb")
        cur = _cursor("kb")
        cur.write_text(cur.read_text(encoding="utf-8") + "mine\n",
                       encoding="utf-8")
        res = store.uninstall("kb")
        assert sorted(res["kept"]) == sorted([str(md), str(cur)])
        assert res["kept_blocks"] == [str(md)]

    def test_a_kept_rules_dir_file_is_no_block(self, tap):
        store.install(_rule(tap, "kf"))
        cur = _cursor("kf")
        cur.write_text(cur.read_text(encoding="utf-8") + "mine\n",
                       encoding="utf-8")
        res = store.uninstall("kf")
        assert res["kept"] == [str(cur)]
        assert "kept_blocks" not in res

    def test_the_cli_names_the_follow_up(self, tap, capsys):
        md = _installed_then_edited(tap, "ku")
        cur = _cursor("ku")
        cur.write_text(cur.read_text(encoding="utf-8") + "mine\n",
                       encoding="utf-8")
        capsys.readouterr()
        assert pkg.cmd_uninstall(["ku"]) == 0
        out = _flat(capsys.readouterr())
        assert ("left %s in place: it was edited since boost wrote it. boost "
                "no longer tracks rule ku's block there, so delete it by hand "
                "to remove it; `boost install ku` would replace the edited "
                "text" % paths.tilde(md)) in out
        # The rules-dir file keeps the plain line: an install refuses to
        # write over it, so "would replace" would be false there.
        assert ("left %s in place: it was edited since boost wrote it"
                % paths.tilde(cur)) in out
        assert ("left %s in place: it was edited since boost wrote it. boost"
                % paths.tilde(cur)) not in out

    def test_a_project_block_names_the_local_install(self, tap, tmp_path,
                                                     capsys, monkeypatch):
        """The kept block is in the repo's CLAUDE.local.md. Bare `boost
        install` is user scope and writes ~/.claude/CLAUDE.md, so naming it
        sent the user to a command that leaves the block alone."""
        repo = tmp_path / ("krepo-%d" % next(_SEQ))
        (repo / ".git").mkdir(parents=True)
        store.install(_rule(tap, "kl"), scope="project", base=str(repo))
        local = repo / "CLAUDE.local.md"
        local.write_text(local.read_text(encoding="utf-8").replace(
            "Always test first.", "Always test first, in CI."),
            encoding="utf-8")
        capsys.readouterr()
        assert pkg.cmd_uninstall(["kl"]) == 0
        out = _flat(capsys.readouterr())
        assert ("left %s in place: it was edited since boost wrote it. boost "
                "no longer tracks rule kl's block there, so delete it by hand "
                "to remove it; `boost install kl --local` (from %s) would "
                "replace the edited text"
                % (paths.tilde(local), paths.tilde(repo))) in out
        assert "`boost install kl` would" not in out
        # The command named is the one that reaches that block.
        monkeypatch.chdir(repo)
        assert cli.main(["install", "%s:kl" % tap.name, "--local"]) == 0
        assert "in CI" not in local.read_text(encoding="utf-8")
        assert "Always test first." in local.read_text(encoding="utf-8")
        assert not _claude_md().exists()

    def test_install_names_the_unrecorded_text_it_replaces(self, tap):
        md = _installed_then_edited(tap, "ir")
        store.uninstall("ir")
        res = store.install(_rule(tap, "ir"))
        assert res.rule_notes == [
            "%s held a block of this rule that boost had no record of, with "
            "different text — replaced it with the tap's" % paths.tilde(md)]
        assert "in CI" not in md.read_text(encoding="utf-8")

    def test_an_identical_unrecorded_block_is_replaced_silently(self, tap):
        store.install(_rule(tap, "same"))
        lockfile.remove_rule("same")
        res = store.install(_rule(tap, "same"))
        assert res.rule_notes == []

    def test_a_recorded_block_is_not_announced(self, tap):
        _installed_then_edited(tap, "rec")
        res = store.install(_rule(tap, "rec"), force=True)
        assert res.rule_notes == []

    def test_replaces_text(self):
        text = rules.merge_block("mine\n", "r", "# r\n\nA")
        assert rules.replaces_text(text, "r", "# r\n\nB")
        assert not rules.replaces_text(text, "r", "# r\n\nA\n")
        assert not rules.replaces_text("mine\n", "r", "# r\n\nB")

    def test_the_install_cli_prints_it(self, tap, capsys):
        _installed_then_edited(tap, "pc")
        store.uninstall("pc")
        capsys.readouterr()
        assert cli.main(["install", "%s:pc" % tap.name]) == 0
        assert ("pc: %s held a block of this rule that boost had no record "
                "of" % paths.tilde(_claude_md())) in _flat(capsys.readouterr())


class TestOrphanBlockRemedy:
    WANT = ("carries the block of rule %s, which the lock does not record — "
            "no boost command removes it until `boost install %s` re-records "
            "it, or delete the block by hand")
    EDITED = ("carries the block of rule %s, which the lock does not record "
              "and whose text differs from the tap's — no boost command "
              "removes it until `boost install %s` re-records it, replacing "
              "the block's current text with the tap's, or delete the block "
              "by hand")

    def test_the_line_says_an_install_replaces_edited_text(self, tap):
        md = _installed_then_edited(tap, "ob")
        store.uninstall("ob")
        rows = [("ob", str(md))]
        assert store.rule_block_lines(rows, compare_tap=True) == [
            paths.tilde(md) + " " + self.EDITED % ("ob", "ob")]
        # The MCP reply's words are held as they were.
        assert store.rule_block_lines(rows) == [
            paths.tilde(md) + " " + self.WANT % ("ob", "ob")]

    def test_an_unedited_block_keeps_the_plain_line(self, tap):
        store.install(_rule(tap, "un"))
        lockfile.remove_rule("un")
        rows = [("un", str(_claude_md()))]
        assert store.rule_block_lines(rows, compare_tap=True) == [
            paths.tilde(_claude_md()) + " " + self.WANT % ("un", "un")]

    def test_a_block_one_tap_s_copy_would_write_is_not_replaced(
            self, tap, fixture_tap_src, tmp_path):
        """Two taps carry the rule: a block matching either copy is not
        called a replacement, since installing that copy changes nothing."""
        store.install(_rule(tap, "tw"))
        lockfile.remove_rule("tw")
        src = tmp_path / ("rule-life-other-%d" % next(_SEQ))
        shutil.copytree(fixture_tap_src, src, symlinks=True)
        other = registry.add(str(src))
        _rule(other, "tw", says="something else")
        rows = [("tw", str(_claude_md()))]
        assert store.rule_block_lines(rows, compare_tap=True) == [
            paths.tilde(_claude_md()) + " " + self.WANT % ("tw", "tw")]

    def test_an_unreadable_file_keeps_the_plain_line(self, tap):
        store.install(_rule(tap, "ur"))
        lockfile.remove_rule("ur")
        md = _claude_md()
        md.write_bytes(md.read_bytes().replace(b"Always", b"Caf\xe9"))
        assert store.rule_block_lines([("ur", str(md))],
                                      compare_tap=True) == [
            paths.tilde(md) + " " + self.WANT % ("ur", "ur")]

    def test_the_tap_body_is_titled_as_install_titles_it(self, tap):
        """By the frontmatter name first, as `_install_rule` does, so the
        comparison is against the text an install would write."""
        entry = _rule(tap, "real")
        assert store._tap_claude_body({**entry, "name": "other"}) == \
            rules.render_claude_body("real", "\nAlways test first.\n")
        bare = _rule(tap, "bare", rel="b/.cursorrules", text="Be brief.\n")
        assert store._tap_claude_body(bare) == "# bare\n\nBe brief."
        assert store._tap_claude_body({**bare, "tap": "no-such-tap"}) is None

    def test_a_name_the_taps_lack_keeps_the_plain_line(self, sandbox):
        md = _claude_md()
        md.parent.mkdir(parents=True, exist_ok=True)
        md.write_text(rules.merge_block("", "ghost", "# ghost\n\nx"),
                      encoding="utf-8")
        assert store.rule_block_lines([("ghost", str(md))],
                                      compare_tap=True) == [
            paths.tilde(md) + " " + self.WANT % ("ghost", "ghost")]

    def test_doctor_and_heal_say_it(self, tap, capsys):
        md = _installed_then_edited(tap, "dh")
        store.uninstall("dh")
        capsys.readouterr()
        assert quality.cmd_doctor([]) == 1
        want = paths.tilde(md) + " " + self.EDITED % ("dh", "dh")
        assert want in _flat(capsys.readouterr())
        assert quality.cmd_heal([]) == 1
        assert want in _flat(capsys.readouterr())
        text, _ = configuration._tool_doctor({})
        assert self.EDITED % ("dh", "dh") not in " ".join(text.split())
        assert self.WANT % ("dh", "dh") in " ".join(text.split())


# ── (c) a pinned rule's missing file ──────────────────────────────────────

class TestPinnedMissingFile:
    def _pinned_moved_missing(self, tap, name):
        entry = _rule(tap, name)
        store.install(entry)
        row = lockfile.get_rule(name)
        row["pinned"] = True
        lockfile.set_rule(name, row)
        (tap.path / entry["skill_md"]).write_text(BODY % (name, "v2"),
                                                  encoding="utf-8")
        _cursor(name).unlink()

    def test_doctor_names_the_decline_not_reinstall(self, tap, capsys):
        self._pinned_moved_missing(tap, "pm")
        capsys.readouterr()
        assert quality.cmd_doctor([]) == 1
        out = _flat(capsys.readouterr())
        assert ("rule pm missing its cursor materialization, and it is pinned "
                "and its tap source has moved — repair declined (`boost "
                "unpin pm`, then `boost reinstall pm` to accept the new "
                "content)") in out
        assert "run `boost reinstall pm`" not in out

    def test_the_line_is_the_pin_s_only(self, tap):
        self._pinned_moved_missing(tap, "po")
        assert store.pin_declined("rule", "po") == (
            "it is pinned and its tap source has moved — repair declined "
            "(`boost unpin po`, then `boost reinstall po` to accept the new "
            "content)")
        row = lockfile.get_rule("po")
        row["pinned"] = False
        lockfile.set_rule("po", row)
        assert store.pin_declined("rule", "po") is None

    def test_another_decline_is_not_the_pin_s(self, tap):
        """A tap with no clone declines the repair too, in its own words;
        doctor's reinstall line for it is not this change's to alter."""
        self._pinned_moved_missing(tap, "pc")
        assert store.plan_missing_materialization("rule", "pc").action == \
            "declined"
        shutil.rmtree(tap.path)
        assert store.plan_missing_materialization("rule", "pc").action == \
            "declined"
        assert store.pin_declined("rule", "pc") is None

    def test_an_unpinned_rule_keeps_reinstall(self, tap, capsys):
        store.install(_rule(tap, "up"))
        _cursor("up").unlink()
        capsys.readouterr()
        assert quality.cmd_doctor([]) == 1
        assert ("rule up missing its cursor materialization — run `boost "
                "reinstall up`") in _flat(capsys.readouterr())


# ── (d) removals claimed only where they happened ─────────────────────────

class TestRemovedClaims:
    def _local(self, tap, tmp_path, name):
        repo = tmp_path / ("repo-%d" % next(_SEQ))
        (repo / ".git").mkdir(parents=True)
        store.install(_rule(tap, name), scope="project", base=str(repo))
        return repo

    def test_a_moved_repo_removes_nothing_and_says_so(self, tap, tmp_path):
        repo = self._local(tap, tmp_path, "mv")
        moved = repo.with_name(repo.name + "-moved")
        repo.rename(moved)
        info = store.uninstall("mv")
        assert info["unlinked"] == []
        assert info["removed_count"] == 0
        assert info["base_gone"] is True
        assert lockfile.get_rule("mv") is None
        assert (moved / ".cursor" / "rules" / "mv.mdc").exists()

    def test_a_repo_in_place_is_not_gone(self, tap, tmp_path):
        self._local(tap, tmp_path, "ip")
        info = store.uninstall("ip")
        assert "base_gone" not in info
        assert sorted(info["unlinked"]) == ["claude-code", "codex", "cursor",
                                            "gemini", "windsurf"]

    def test_nothing_removed_in_place_is_no_gone_base(self, tap, tmp_path):
        repo = self._local(tap, tmp_path, "np")
        for m in lockfile.get_rule("np")["materializations"]:
            Path(m["path"]).unlink()
        info = store.uninstall("np")
        assert info["removed_count"] == 0
        assert info["unlinked"] == []
        assert "base_gone" not in info
        assert repo.is_dir()

    def test_a_workflow_in_a_moved_repo_says_so_too(self, tap, tmp_path):
        repo = tmp_path / ("wrepo-%d" % next(_SEQ))
        (repo / ".git").mkdir(parents=True)
        store.install(_wf(tap, "wm"), scope="project", base=str(repo))
        moved = repo.with_name(repo.name + "-moved")
        repo.rename(moved)
        info = store.uninstall("wm")
        assert info["unlinked"] == []
        assert info["removed_count"] == 0
        assert info["base_gone"] is True
        assert (moved / ".claude" / "commands" / "wm.md").exists()

    def test_a_file_already_gone_names_no_agent(self, tap):
        store.install(_rule(tap, "fg"))
        _cursor("fg").unlink()
        info = store.uninstall("fg")
        assert "cursor" not in info["unlinked"]
        assert "windsurf" in info["unlinked"]
        assert "base_gone" not in info

    def test_a_workflow_file_already_gone_names_no_agent(self, tap):
        store.install(_wf(tap, "wg"), as_skill=False)
        rows = lockfile.get_workflow("wg")["materializations"]
        gone = next(m for m in rows if m["agent"] == "cursor")
        Path(gone["path"]).unlink()
        info = store.uninstall("wg")
        assert "cursor" not in info["unlinked"]
        assert "claude-code" in info["unlinked"]

    def test_the_cli_says_nothing_was_removed(self, tap, tmp_path, capsys):
        repo = self._local(tap, tmp_path, "cl")
        repo.rename(repo.with_name(repo.name + "-moved"))
        capsys.readouterr()
        assert pkg.cmd_uninstall(["cl"]) == 0
        out = _flat(capsys.readouterr())
        assert "removed from" not in out
        assert ("nothing removed: %s no longer exists — dropped the record; "
                "if you moved the repo, its files are still there"
                % paths.tilde(repo)) in out


# ── (e) a rule Cursor reads only on @-mention ─────────────────────────────

class TestCursorManualOnly:
    @pytest.mark.parametrize("source, meta, manual", [
        (".cursorrules", {}, True),
        (".windsurfrules", {}, True),
        (".clinerules", {}, True),
        ("py.instructions.md", {"applyTo": "**/*.py"}, True),
        ("x.mdc", {}, False),
        (".cursorrules", {"alwaysApply": True}, False),
        (".cursorrules", {"alwaysApply": False}, True),
        (".cursorrules", {"globs": "**/*.ts"}, False),
        ("py.instructions.md", {"description": "when typing"}, False),
    ])
    def test_which_sources_land_manual_only(self, source, meta, manual):
        assert rules.cursor_manual_only(source, meta) is manual

    def test_install_says_so_once(self, tap):
        res = store.install(_rule(tap, "legacy", rel="legacy/.cursorrules",
                                  text="Prefer small pull requests.\n"))
        assert res.rule_notes == [
            "Cursor applies %s only when @-mentioned: the file has no "
            "alwaysApply or globs frontmatter" % paths.tilde(_cursor("legacy"))]

    def test_an_mdc_rule_says_nothing(self, tap):
        assert store.install(_rule(tap, "plainmdc")).rule_notes == []

    def test_no_cursor_file_no_note(self, tap):
        mine = _cursor("held")
        mine.parent.mkdir(parents=True, exist_ok=True)
        mine.write_text("my own\n", encoding="utf-8")
        res = store.install(_rule(tap, "held", rel="h/.cursorrules",
                                  text="Prefer small.\n"))
        assert str(mine) in res.foreign
        assert res.rule_notes == []


# ── (f) CLAUDE.local.md hiding AGENTS.md ──────────────────────────────────

TEAM = "# Team\n\nAlways run make test.\n"


def _repo(tmp_path, agents_md=TEAM):
    repo = tmp_path / ("amd-%d" % next(_SEQ))
    (repo / ".git").mkdir(parents=True)
    if agents_md is not None:
        (repo / "AGENTS.md").write_text(agents_md, encoding="utf-8")
    return repo


class TestHiddenAgentsMd:
    def test_a_team_agents_md_is_hidden(self, sandbox, tmp_path):
        repo = _repo(tmp_path)
        local = repo / "CLAUDE.local.md"
        assert rules.hidden_agents_md(repo, local) == repo / "AGENTS.md"
        local.write_text("x\n", encoding="utf-8")   # its own file: ignored
        assert rules.hidden_agents_md(repo, local) == repo / "AGENTS.md"

    def test_no_agents_md_hides_nothing(self, sandbox, tmp_path):
        repo = _repo(tmp_path, agents_md=None)
        assert rules.hidden_agents_md(repo, repo / "CLAUDE.local.md") is None

    def test_a_block_the_local_file_repeats_hides_nothing(self, sandbox,
                                                          tmp_path):
        """Only a block ``claude_local`` holds too, or the one an install
        is ``adding``, costs Claude nothing; any other rule's block in
        AGENTS.md is a rule Claude stops reading."""
        repo = _repo(tmp_path, agents_md=rules.merge_block("", "r", "# r"))
        local = repo / "CLAUDE.local.md"
        assert rules.hidden_agents_md(repo, local, adding="r") is None
        assert (rules.hidden_agents_md(repo, local, adding="other")
                == repo / "AGENTS.md")
        assert rules.hidden_agents_md(repo, local) == repo / "AGENTS.md"
        local.write_text(rules.merge_block("", "r", "# r"), encoding="utf-8")
        assert rules.hidden_agents_md(repo, local) is None
        local.write_text(rules.merge_block("", "s", "# s"), encoding="utf-8")
        assert rules.hidden_agents_md(repo, local) == repo / "AGENTS.md"
        assert rules.hidden_agents_md(repo, local, adding="r") is None
        # Not UTF-8: unreadable, so it repeats nothing, its block included.
        local.write_bytes(b"\xff\xfe\n"
                          + rules.merge_block("", "r", "# r").encode())
        assert rules.hidden_agents_md(repo, local) == repo / "AGENTS.md"

    @pytest.mark.parametrize("claude", ["CLAUDE.md", ".claude/CLAUDE.md",
                                        "CLAUDE.local.md"])
    def test_a_claude_file_already_there_hides_it_already(self, sandbox,
                                                          tmp_path, claude):
        repo = _repo(tmp_path)
        (repo / claude).parent.mkdir(parents=True, exist_ok=True)
        (repo / claude).write_text("mine\n", encoding="utf-8")
        own = repo / "sub" / "CLAUDE.local.md"
        (repo / "sub").mkdir()
        assert rules.hidden_agents_md(repo / "sub", own) is None

    def test_the_walk_reaches_the_repo_root_and_stops(self, sandbox,
                                                      tmp_path):
        repo = _repo(tmp_path)
        sub = repo / "pkg"
        sub.mkdir()
        assert (rules.hidden_agents_md(sub, sub / "CLAUDE.local.md")
                == repo / "AGENTS.md")
        # Above the repo root is not this repo's file.
        outer = tmp_path / ("outer-%d" % next(_SEQ))
        inner = _repo(outer, agents_md=None)
        (outer / "AGENTS.md").write_text(TEAM, encoding="utf-8")
        assert rules.hidden_agents_md(inner, inner / "CLAUDE.local.md") is None

    def test_a_link_into_a_repo_reads_only_itself(self, sandbox, tmp_path):
        """A base reached through a link whose nominal parents never reach
        the repo root: the walk stays at the base, never above it."""
        real = _repo(tmp_path, agents_md=None)
        (real / "sub").mkdir()
        elsewhere = tmp_path / ("elsewhere-%d" % next(_SEQ))
        elsewhere.mkdir()
        (elsewhere / "AGENTS.md").write_text(TEAM, encoding="utf-8")
        link = elsewhere / "lnk"
        link.symlink_to(real / "sub", target_is_directory=True)
        assert rules.hidden_agents_md(link, link / "CLAUDE.local.md") is None

    def test_an_unmarked_base_reads_only_itself(self, sandbox, tmp_path):
        top = tmp_path / ("plain-%d" % next(_SEQ))
        (top / "deep").mkdir(parents=True)
        (top / "AGENTS.md").write_text(TEAM, encoding="utf-8")
        assert rules.hidden_agents_md(top / "deep",
                                      top / "deep" / "CLAUDE.local.md") is None
        assert (rules.hidden_agents_md(top, top / "CLAUDE.local.md")
                == top / "AGENTS.md")

    def test_install_warns_when_it_creates_the_file(self, tap, tmp_path):
        repo = _repo(tmp_path)
        res = store.install(_rule(tap, "am"), scope="project", base=str(repo))
        assert res.rule_notes == [rules.agents_md_line(
            repo / "CLAUDE.local.md", repo / "AGENTS.md")]
        assert rules.agents_md_line(Path("/r/CLAUDE.local.md"),
                                    Path("/r/AGENTS.md")) == (
            "/r/CLAUDE.local.md stops Claude Code reading /r/AGENTS.md: "
            "Claude Code 2.1.277 and later reads AGENTS.md only while no "
            "CLAUDE.md or CLAUDE.local.md exists — set Project instructions "
            "to claude-md-and-agents-md in Claude Code's /config to read both")

    def test_install_is_silent_without_a_team_agents_md(self, tap, tmp_path):
        repo = _repo(tmp_path, agents_md=None)
        res = store.install(_rule(tap, "nm"), scope="project", base=str(repo))
        assert res.rule_notes == []
        assert (repo / "AGENTS.md").exists()   # codex's, written by boost

    def test_install_is_silent_over_its_own_block_only(self, tap, tmp_path):
        """An AGENTS.md holding this rule's block alone loses Claude nothing;
        one holding another rule's block loses that rule."""
        repo = _repo(tmp_path, agents_md=rules.merge_block("", "bo", "# bo"))
        res = store.install(_rule(tap, "bo"), scope="project", base=str(repo))
        # Only the replaced-text note (its text was not the tap's).
        assert res.rule_notes == [
            "%s held a block of this rule that boost had no record of, with "
            "different text — replaced it with the tap's"
            % paths.tilde(repo / "AGENTS.md")]
        repo = _repo(tmp_path, agents_md=rules.merge_block("", "other",
                                                           "# other"))
        res = store.install(_rule(tap, "bp"), scope="project", base=str(repo))
        assert res.rule_notes == [rules.agents_md_line(
            repo / "CLAUDE.local.md", repo / "AGENTS.md")]

    def test_install_warns_over_another_rule_s_codex_block(self, tap,
                                                           tmp_path):
        """rule-a installed for codex alone lives only in AGENTS.md; the
        CLAUDE.local.md rule-b creates takes it out of Claude's sessions."""
        repo = _repo(tmp_path, agents_md=None)
        store.install(_rule(tap, "ca"), scope="project", base=str(repo),
                      only_agents=["codex"])
        local = repo / "CLAUDE.local.md"
        assert not local.exists()
        res = store.install(_rule(tap, "cb"), scope="project", base=str(repo))
        assert res.rule_notes == [rules.agents_md_line(
            local, repo / "AGENTS.md")]
        assert store.hidden_agents_md_rows() == [
            (str(local), str(repo / "AGENTS.md"))]

    def test_install_warns_when_the_local_file_was_deleted(self, tap,
                                                           tmp_path):
        """rule-a's CLAUDE.local.md deleted by hand: until heal writes it
        back, the file rule-b creates holds rule-b alone."""
        repo = _repo(tmp_path, agents_md=None)
        da = _rule(tap, "da")
        store.install(da, scope="project", base=str(repo))
        local = repo / "CLAUDE.local.md"
        local.unlink()
        # Reinstalling da: AGENTS.md holds da's own codex block alone, which
        # the new file repeats — no loss.
        res = store.install(da, force=True, scope="project", base=str(repo))
        assert res.rule_notes == []
        local.unlink()
        res = store.install(_rule(tap, "db"), scope="project", base=str(repo))
        assert res.rule_notes == [rules.agents_md_line(
            local, repo / "AGENTS.md")]

    def test_install_is_silent_when_the_file_was_there(self, tap, tmp_path):
        repo = _repo(tmp_path)
        (repo / "CLAUDE.local.md").write_text("mine\n", encoding="utf-8")
        res = store.install(_rule(tap, "th"), scope="project", base=str(repo))
        assert res.rule_notes == []

    def test_doctor_notes_it_without_counting_it(self, tap, tmp_path, capsys,
                                                 monkeypatch):
        repo = _repo(tmp_path)
        monkeypatch.chdir(repo)
        store.install(_rule(tap, "dn"), scope="project", base=str(repo))
        local, agents_md = repo / "CLAUDE.local.md", repo / "AGENTS.md"
        assert store.hidden_agents_md_rows() == [(str(local), str(agents_md))]
        line = " ".join(rules.agents_md_line(local, agents_md).split())

        def verdict(text):
            return [ln for ln in text.splitlines()
                    if "issue" in ln or "healthy" in ln]

        capsys.readouterr()
        rc = quality.cmd_doctor([])
        noted = capsys.readouterr()
        assert line in _flat(noted)
        # The team's text gone, codex's block kept: the same state for
        # every other check, and no note.
        agents_md.write_text(agents_md.read_text(encoding="utf-8").replace(
            TEAM, ""), encoding="utf-8")
        assert store.hidden_agents_md_rows() == []
        assert quality.cmd_doctor([]) == rc
        plain = capsys.readouterr()
        assert line not in _flat(plain)
        assert verdict(noted.out) == verdict(plain.out)

    def test_each_file_is_named_once(self, tap, tmp_path):
        repo = _repo(tmp_path)
        store.install(_rule(tap, "o1"), scope="project", base=str(repo))
        store.install(_rule(tap, "o2"), scope="project", base=str(repo))
        assert store.hidden_agents_md_rows() == [
            (str(repo / "CLAUDE.local.md"), str(repo / "AGENTS.md"))]

    def test_a_file_since_deleted_names_nothing(self, tap, tmp_path):
        repo = _repo(tmp_path)
        store.install(_rule(tap, "fd"), scope="project", base=str(repo))
        (repo / "CLAUDE.local.md").unlink()
        assert store.hidden_agents_md_rows() == []

    def test_a_row_naming_no_directory_is_skipped(self, tap, tmp_path):
        """A lock is a file on disk: a project row whose base names no
        directory (`scopes.names_a_directory`) is read as no repo's."""
        repo = _repo(tmp_path)
        store.install(_rule(tap, "nb"), scope="project", base=str(repo))
        row = lockfile.get_rule("nb")
        for bad in (None, "relative/dir"):
            row["base"] = bad
            lockfile.set_rule("nb", row)
            assert store.hidden_agents_md_rows() == []

    def test_a_user_scope_row_is_not_read(self, tap, tmp_path):
        store.install(_rule(tap, "us"))
        assert store.hidden_agents_md_rows() == []

    def test_a_user_made_local_file_is_not_boost_s(self, tap, tmp_path):
        repo = _repo(tmp_path)
        (repo / "CLAUDE.local.md").write_text("mine\n", encoding="utf-8")
        store.install(_rule(tap, "um"), scope="project", base=str(repo))
        assert store.hidden_agents_md_rows() == []
