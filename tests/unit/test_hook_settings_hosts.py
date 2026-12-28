# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the host-aware side of core/claude_settings.py.

`tests/unit/test_claude_settings.py` pins the Claude behaviour and must keep
passing untouched; this file pins what changes when `host="gemini"` is passed.
Everything runs against the `sandbox` fixture's throwaway $HOME, so the real
~/.gemini is never opened.
"""
from __future__ import annotations

import json

import pytest

from boost_cli.core import claude_settings as cs
from boost_cli.core import hookhost as hh
from boost_cli.core import paths
from boost_cli.errors import BoostError


class TestScopePaths:
    def test_gemini_global_is_under_dot_gemini(self, sandbox):
        assert cs.settings_path("global", host=hh.GEMINI) == \
            sandbox / ".gemini" / "settings.json"

    def test_gemini_project_is_under_cwd_dot_gemini(self, sandbox, tmp_path):
        proj = tmp_path / "proj"
        assert cs.settings_path("project", proj, host=hh.GEMINI) == \
            proj / ".gemini" / "settings.json"

    def test_claude_remains_the_default(self, sandbox):
        assert cs.settings_path("global") == sandbox / ".claude" / "settings.json"

    def test_unknown_host_raises(self, sandbox):
        with pytest.raises(BoostError):
            cs.settings_path("global", host="emacs")


class TestGeminiHookCrud:
    def test_add_writes_the_gemini_block_shape(self, sandbox):
        cs.add_hook("global", "BeforeTool", "guard", "boost check",
                    matcher="run_shell_command", timeout=10, host=hh.GEMINI)
        data = json.loads(
            (sandbox / ".gemini" / "settings.json").read_text(encoding="utf-8"))
        block = data["hooks"]["BeforeTool"][0]
        assert block["matcher"] == "run_shell_command"
        entry = block["hooks"][0]
        assert entry["type"] == "command"
        assert entry["command"] == "boost check # boost:guard"
        assert entry["timeout"] == 10_000      # seconds in, milliseconds out
        assert entry["name"] == "boost:guard"

    def test_the_two_hosts_do_not_see_each_others_hooks(self, sandbox):
        cs.add_hook("global", "SessionStart", "a", "echo c", host=hh.CLAUDE)
        cs.add_hook("global", "SessionStart", "b", "echo g", host=hh.GEMINI)
        assert cs.has_hook("global", "SessionStart", "a", host=hh.CLAUDE)
        assert not cs.has_hook("global", "SessionStart", "b", host=hh.CLAUDE)
        assert cs.has_hook("global", "SessionStart", "b", host=hh.GEMINI)
        assert not cs.has_hook("global", "SessionStart", "a", host=hh.GEMINI)

    def test_adding_a_gemini_hook_never_touches_claude_settings(self, sandbox):
        cs.add_hook("global", "SessionStart", "g", "echo g", host=hh.GEMINI)
        assert not (sandbox / ".claude").exists()

    def test_remove_is_scoped_to_its_host(self, sandbox):
        cs.add_hook("global", "SessionStart", "n", "echo x", host=hh.CLAUDE)
        cs.add_hook("global", "SessionStart", "n", "echo x", host=hh.GEMINI)
        assert cs.remove_hook("global", "SessionStart", "n", host=hh.GEMINI) == 1
        assert not cs.has_hook("global", "SessionStart", "n", host=hh.GEMINI)
        assert cs.has_hook("global", "SessionStart", "n", host=hh.CLAUDE)

    def test_add_is_idempotent(self, sandbox):
        for _ in range(3):
            cs.add_hook("global", "SessionStart", "g", "echo g", host=hh.GEMINI)
        data = cs.load("global", host=hh.GEMINI)
        assert len(data["hooks"]["SessionStart"]) == 1

    def test_a_users_own_gemini_hook_survives(self, sandbox):
        p = sandbox / ".gemini"
        p.mkdir()
        (p / "settings.json").write_text(json.dumps({
            "mcpServers": {"x": {}},
            "hooks": {"BeforeTool": [
                {"hooks": [{"type": "command", "command": "mine.sh"}]}]},
        }), encoding="utf-8")
        cs.add_hook("global", "BeforeTool", "g", "echo g", host=hh.GEMINI)
        cs.remove_hook("global", "BeforeTool", "g", host=hh.GEMINI)
        data = cs.load("global", host=hh.GEMINI)
        assert data["mcpServers"] == {"x": {}}
        assert data["hooks"]["BeforeTool"][0]["hooks"][0]["command"] == "mine.sh"


class TestListHooks:
    def test_rows_carry_their_host(self, sandbox):
        cs.add_hook("global", "SessionStart", "c", "echo c", host=hh.CLAUDE)
        cs.add_hook("global", "BeforeTool", "g", "echo g", host=hh.GEMINI)
        rows = cs.list_all_hooks(host=hh.GEMINI)
        assert [(r["host"], r["event"], r["name"]) for r in rows] == \
            [("gemini", "BeforeTool", "g")]

    def test_claude_rows_report_their_host_too(self, sandbox):
        cs.add_hook("global", "SessionStart", "c", "echo c")
        assert cs.list_all_hooks()[0]["host"] == "claude"
        # list_hooks keeps its original single-host row shape.
        assert "host" not in cs.list_hooks()[0]


class TestHistorySnapshots:
    def test_gemini_snapshots_do_not_collide_with_claude(self, sandbox):
        cs.save("global", {"a": 1}, host=hh.CLAUDE)
        cs.save("global", {"a": 2}, host=hh.CLAUDE)     # snapshots the first
        cs.save("global", {"b": 1}, host=hh.GEMINI)
        cs.save("global", {"b": 2}, host=hh.GEMINI)     # snapshots the first
        hist = paths.state_dir() / "claude-settings-history"
        names = sorted(f.name.split("-")[0] for f in hist.glob("*.json"))
        assert names == ["gemini", "global"]
        gem = next(hist.glob("gemini-global-*.json"))
        assert json.loads(gem.read_text(encoding="utf-8")) == {"b": 1}


def _here(host: str, scope: str, event: str | None = None,
          force: bool = False) -> cs.Place:
    return cs.Place(host, scope, event, force)


class TestElsewhere:
    """Where a by-name `hooks remove` that missed should have looked.

    `hooks remove -n c2 --scope global` searches one host (Claude, unless
    told otherwise) and one scope, so a hook `hooks list` shows under codex
    was reported as absent with nothing saying where it is. `elsewhere`
    answers with the places to re-run against: with the same EVENT and that
    place's flags (`event` None), or naming the other event it sits under.
    """

    def test_a_hook_on_another_host_is_found(self, sandbox):
        cs.add_hook("global", "PermissionRequest", "c2", "echo p",
                    host=hh.CODEX)
        assert cs.elsewhere("c2", hh.CLAUDE, "global") == \
            [_here(hh.CODEX, "global")]

    def test_a_hook_in_another_scope_is_found(self, sandbox):
        cs.add_hook("global", "SessionStart", "t2", "echo t")
        assert cs.elsewhere("t2", hh.CLAUDE, "project") == \
            [_here(hh.CLAUDE, "global")]

    def test_only_hooks_with_that_name(self, sandbox):
        cs.add_hook("global", "SessionStart", "other", "echo o")
        cs.add_hook("global", "BeforeTool", "other", "echo o", host=hh.GEMINI)
        assert cs.elsewhere("t2", hh.CLAUDE, "project") == []
        assert cs.elsewhere("t2", hh.CLAUDE, "project", event="Stop") == []
        # A row that does not match is skipped, not the end of the search:
        # the Claude and Gemini rows come first in report order.
        cs.add_hook("global", "Stop", "t2", "echo t", host=hh.CODEX)
        assert cs.elsewhere("t2", hh.CLAUDE, "project") == \
            [_here(hh.CODEX, "global")]

    def test_the_name_is_trimmed_as_the_remove_trims_it(self, sandbox):
        cs.add_hook("global", "SessionStart", "t2", "echo t")
        assert cs.elsewhere(" t2 ", hh.CLAUDE, "project") == \
            [_here(hh.CLAUDE, "global")]

    def test_the_searched_place_offers_only_its_other_events(self, sandbox):
        # Re-running with the flags just used is the command that missed, so
        # the place itself comes back only when an EVENT was given and the
        # hook sits under a different one there.
        cs.add_hook("global", "SessionStart", "t2", "echo t")
        assert cs.elsewhere("t2", hh.CLAUDE, "global") == []
        assert cs.elsewhere("t2", hh.CLAUDE, "global",
                            event="SessionStart") == []
        assert cs.elsewhere("t2", hh.CLAUDE, "global",
                            event="SessionEnd") == \
            [_here(hh.CLAUDE, "global", "SessionStart")]

    def test_one_place_however_many_events_hold_it(self, sandbox):
        cs.add_hook("global", "SessionStart", "x", "echo a", host=hh.CODEX)
        cs.add_hook("global", "Stop", "x", "echo b", host=hh.CODEX)
        assert cs.elsewhere("x", hh.CLAUDE, "global") == \
            [_here(hh.CODEX, "global")]

    def test_every_host_and_scope_in_report_order(self, sandbox):
        cs.add_hook("project", "SessionStart", "x", "echo a")
        cs.add_hook("global", "SessionStart", "x", "echo b", host=hh.GEMINI)
        cs.add_hook("project", "SessionStart", "x", "echo c", host=hh.GEMINI)
        cs.add_hook("global", "SessionStart", "x", "echo d", host=hh.CODEX)
        assert cs.elsewhere("x", hh.CLAUDE, "global") == [
            _here(hh.CLAUDE, "project"), _here(hh.GEMINI, "global"),
            _here(hh.GEMINI, "project"), _here(hh.CODEX, "global")]

    def test_an_event_names_the_places_where_it_would_not_match(self,
                                                                 sandbox):
        # The user's EVENT is re-sent on the re-run, spelled their way, and
        # each host translates it: PreToolUse is Gemini's BeforeTool, so the
        # BeforeTool hook matches as it is. The AfterTool one is named with
        # its own event, which is what a re-run has to pass to reach it.
        cs.add_hook("global", "BeforeTool", "x", "echo a", host=hh.GEMINI)
        cs.add_hook("project", "AfterTool", "x", "echo b", host=hh.GEMINI)
        cs.add_hook("global", "PreToolUse", "x", "echo c", host=hh.CODEX)
        assert cs.elsewhere("x", hh.CLAUDE, "global", event="PreToolUse") == [
            _here(hh.GEMINI, "global"),
            _here(hh.GEMINI, "project", "AfterTool"),
            _here(hh.CODEX, "global")]

    def test_a_place_the_event_matches_is_not_also_offered_its_others(
            self, sandbox):
        cs.add_hook("global", "BeforeTool", "x", "echo a", host=hh.GEMINI)
        cs.add_hook("global", "AfterTool", "x", "echo b", host=hh.GEMINI)
        assert cs.elsewhere("x", hh.CLAUDE, "global", event="PreToolUse") == \
            [_here(hh.GEMINI, "global")]

    def test_each_other_event_in_a_place_is_named_once(self, sandbox):
        cs.add_hook("global", "SessionStart", "x", "echo a", host=hh.CODEX)
        cs.add_hook("global", "Stop", "x", "echo b", host=hh.CODEX)
        # Two blocks under one event, both ours: hand-merged, say.
        data = cs.load("global", host=hh.CODEX)
        data["hooks"]["Stop"].append(
            {"hooks": [{"type": "command", "command": "echo c # boost:x"}]})
        cs.save("global", data, host=hh.CODEX)
        assert cs.elsewhere("x", hh.CLAUDE, "global", event="PreToolUse") == [
            _here(hh.CODEX, "global", "SessionStart"),
            _here(hh.CODEX, "global", "Stop")]

    def test_a_block_shared_with_another_writer_still_holds_ours(self,
                                                                  sandbox):
        # gstack and boost both write Stop hooks; one block can carry both.
        cs.save("global", {"hooks": {"Stop": [{"hooks": [
            {"type": "command", "command": "gstack-stop"},
            {"type": "command", "command": "echo x # boost:x"}]}]}},
            host=hh.CODEX)
        assert cs.elsewhere("x", hh.CLAUDE, "global") == \
            [_here(hh.CODEX, "global")]
        assert cs.elsewhere("x", hh.CLAUDE, "global", event="SessionEnd") == \
            [_here(hh.CODEX, "global", "Stop")]

    def test_an_event_a_host_cannot_spell_matches_nothing_there(self, sandbox):
        # Codex has no Notification, so `hooks remove Notification --host
        # codex` is refused before it reads the file: a hand-written Codex
        # Notification hook is not a place the re-run could reach.
        cs.add_hook("global", "Notification", "x", "echo a", host=hh.GEMINI)
        cs.add_hook("global", "Notification", "x", "echo b", host=hh.CODEX)
        assert cs.elsewhere("x", hh.CLAUDE, "project",
                            event="Notification") == [_here(hh.GEMINI,
                                                            "global")]

    def test_an_event_its_host_spells_differently_is_not_named(self,
                                                                sandbox):
        # `hooks remove Stop --host gemini` searches AfterAgent, and `hooks
        # remove Notification --host codex` is refused, so a hint naming
        # either would be a command that misses. The Gemini PreCompress
        # hook is spelled as Gemini spells it and is named.
        cs.add_hook("global", "Stop", "x", "echo a", host=hh.GEMINI)
        cs.add_hook("global", "PreCompress", "x", "echo b", host=hh.GEMINI)
        cs.add_hook("global", "Notification", "x", "echo c", host=hh.CODEX)
        assert cs.elsewhere("x", hh.CLAUDE, "global", event="SessionEnd") == \
            [_here(hh.GEMINI, "global", "PreCompress")]

    def test_a_place_outside_home_needs_force(self, sandbox, monkeypatch,
                                              tmp_path):
        # A remove there is refused without --force, so the place says so.
        monkeypatch.setenv("CODEX_HOME", str(tmp_path / "real-codex"))
        cs.add_hook("global", "Stop", "x", "echo a", host=hh.CODEX,
                    force=True)
        cs.add_hook("project", "Stop", "x", "echo b", host=hh.CODEX)
        cs.add_hook("global", "AfterAgent", "x", "echo c", host=hh.GEMINI)
        assert cs.elsewhere("x", hh.CLAUDE, "global") == [
            _here(hh.GEMINI, "global"),
            _here(hh.CODEX, "global", force=True),
            _here(hh.CODEX, "project")]
        assert cs.elsewhere("x", hh.CODEX, "global", event="SessionEnd") == [
            _here(hh.GEMINI, "global", "AfterAgent"),
            _here(hh.CODEX, "global", "Stop", force=True),
            _here(hh.CODEX, "project", "Stop")]

    @staticmethod
    def _spy_loads(monkeypatch) -> list[tuple]:
        seen: list[tuple] = []
        real = cs.load

        def spy(scope, project_dir=None, host=hh.CLAUDE, **kw):
            seen.append((host, scope, kw.get("quiet", False)))
            return real(scope, project_dir, host, **kw)

        monkeypatch.setattr(cs, "load", spy)
        return seen

    def test_the_searched_place_is_not_read_again(self, sandbox, monkeypatch):
        # The remove just read it and found no hook by that name under any
        # event; a second read only repeats its warning, if it had one.
        seen = self._spy_loads(monkeypatch)
        cs.elsewhere("x", hh.CLAUDE, "global")
        assert [(h, s) for h, s, _ in seen] == [
            (hh.CLAUDE, "project"), (hh.GEMINI, "global"),
            (hh.GEMINI, "project"), (hh.CODEX, "global"),
            (hh.CODEX, "project")]

    def test_with_an_event_the_searched_place_is_read_for_other_events(
            self, sandbox, monkeypatch):
        # `remove SessionEnd` looked under SessionEnd only, so whether the
        # name sits under another event here is still unknown.
        seen = self._spy_loads(monkeypatch)
        cs.elsewhere("x", hh.GEMINI, "project", event="SessionEnd")
        assert [(h, s) for h, s, _ in seen] == [
            (hh.CLAUDE, "global"), (hh.CLAUDE, "project"),
            (hh.GEMINI, "global"), (hh.GEMINI, "project"),
            (hh.CODEX, "global"), (hh.CODEX, "project")]

    def test_every_read_is_quiet(self, sandbox, monkeypatch):
        seen = self._spy_loads(monkeypatch)
        cs.elsewhere("x", hh.CLAUDE, "global", event="Stop")
        assert seen and all(quiet is True for _, _, quiet in seen)

    def test_nothing_anywhere_is_an_empty_answer(self, sandbox):
        assert cs.elsewhere("x", hh.CLAUDE, "global") == []

    def test_project_scope_is_read_from_the_project_dir_given(self, sandbox,
                                                              tmp_path):
        proj = tmp_path / "proj"
        proj.mkdir()
        cs.add_hook("project", "SessionStart", "x", "echo p", project_dir=proj)
        # The cwd is another directory, whose project holds nothing.
        assert cs.elsewhere("x", hh.GEMINI, "global") == []
        assert cs.elsewhere("x", hh.GEMINI, "global", project_dir=proj) == \
            [_here(hh.CLAUDE, "project")]


class TestUnreadable:
    """A directory on the name cannot be read as a file on any platform."""

    def test_names_the_host_scope_and_file_in_report_order(self, sandbox,
                                                           tmp_path):
        proj = tmp_path / "proj"
        want = []
        for host, scope in ((hh.CLAUDE, "project"), (hh.GEMINI, "global")):
            p = cs.settings_path(scope, proj, host=host)
            p.mkdir(parents=True)
            want.append((host, scope, p))
        rows = cs.unreadable(project_dir=proj)
        assert [(r["host"], r["scope"], r["path"]) for r in rows] == [
            (h, s, str(p)) for h, s, p in want]
        assert all(set(r) == {"host", "scope", "path", "error"}
                   and r["error"] for r in rows)
        assert cs.unreadable("project", proj) == rows[:1]
        assert cs.unreadable("global", proj) == rows[1:]
        assert cs.unreadable(project_dir=proj, host=hh.GEMINI) == rows[1:]
        assert cs.unreadable(project_dir=proj, host=hh.CODEX) == []

    def test_absent_corrupt_and_good_files_are_not(self, sandbox, capsys):
        cs.add_hook("global", "SessionStart", "a", "echo c", host=hh.CLAUDE)
        p = cs.settings_path("global", host=hh.GEMINI)
        p.parent.mkdir()
        p.write_text("{", encoding="utf-8")
        assert cs.unreadable("global") == []
        assert capsys.readouterr().err == ""

    def test_no_project_has_no_file_to_miss(self, sandbox, monkeypatch):
        monkeypatch.chdir(sandbox)
        assert cs.unreadable("project") == []
