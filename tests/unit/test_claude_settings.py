# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for core/claude_settings.py — the settings.json / hook primitive."""
from __future__ import annotations

import json

import pytest

from boost_cli.core import claude_settings as cs
from boost_cli.core import hookhost as hh
from boost_cli.core import paths
from boost_cli.errors import BoostError

# ------------------------------------------------------------------ scope paths

class TestScopePaths:
    def test_global_path_under_home(self, sandbox):
        assert cs.settings_path("global") == sandbox / ".claude" / "settings.json"

    def test_project_path_under_cwd(self, sandbox, tmp_path):
        proj = tmp_path / "proj"
        assert cs.settings_path("project", proj) == proj / ".claude" / "settings.json"

    def test_unknown_scope_raises(self, sandbox):
        with pytest.raises(BoostError):
            cs.settings_path("bogus")


# ------------------------------------------------------------------ load / save

class TestLoadSave:
    def test_missing_file_is_empty(self, sandbox):
        assert cs.load("global") == {}

    def test_corrupt_file_is_empty(self, sandbox):
        p = cs.settings_path("global")
        p.parent.mkdir(parents=True)
        p.write_text("{not json", encoding="utf-8")
        assert cs.load("global") == {}

    def test_corrupt_file_warns_on_stderr_naming_the_file(self, sandbox, capsys):
        p = cs.settings_path("global")
        p.parent.mkdir(parents=True)
        p.write_text("{not json", encoding="utf-8")
        cs.load("global")
        captured = capsys.readouterr()
        assert str(p) in captured.err
        assert captured.out == ""

    def test_missing_file_does_not_warn(self, sandbox, capsys):
        cs.load("global")
        captured = capsys.readouterr()
        assert captured.err == ""

    def test_a_quiet_read_of_a_corrupt_file_is_empty_and_silent(self, sandbox,
                                                               capsys):
        # For a reader that only looks — `hooks remove`'s search for where a
        # missed hook is — and will never write the file it warns about.
        p = cs.settings_path("global")
        p.parent.mkdir(parents=True)
        p.write_text("{not json", encoding="utf-8")
        assert cs.load("global", quiet=True) == {}
        assert capsys.readouterr().err == ""
        assert cs.load("global", quiet=False) == {}
        assert str(p) in capsys.readouterr().err

    def test_a_quiet_read_of_a_good_file_still_reads_it(self, sandbox,
                                                        capsys):
        cs.save("global", {"model": "opus"})
        capsys.readouterr()
        assert cs.load("global", quiet=True) == {"model": "opus"}
        assert cs.load("global") == {"model": "opus"}
        assert capsys.readouterr().err == ""

    def test_save_round_trips(self, sandbox):
        cs.save("global", {"model": "opus"})
        assert cs.load("global") == {"model": "opus"}
        # valid, pretty-printed JSON on disk
        raw = cs.settings_path("global").read_text(encoding="utf-8")
        assert json.loads(raw)["model"] == "opus"

    def test_save_returns_none_when_nothing_to_snapshot(self, sandbox):
        assert cs.save("global", {"model": "opus"}) is None

    def test_save_snapshots_prior_version(self, sandbox):
        cs.save("global", {"v": 1})
        dest = cs.save("global", {"v": 2})
        hist = list((paths.state_dir() / "claude-settings-history").glob("global-*.json"))
        assert len(hist) == 1
        assert json.loads(hist[0].read_text(encoding="utf-8")) == {"v": 1}
        # the returned path is exactly the snapshot just written
        assert dest == hist[0]

    def test_save_is_a_no_op_when_the_content_is_unchanged(self, sandbox):
        """A re-save of byte-identical content must not snapshot or rewrite.

        The bug this closes: a no-op `boost bmad on` re-serialised the same
        hooks every run, so `save` snapshotted and rewrote a file that had not
        actually changed — four burned history slots per no-op run (2 hosts x
        2 hooks), enough to evict every real snapshot in ~13 re-runs.
        """
        cs.save("global", {"model": "opus"})
        p = cs.settings_path("global")
        before = p.stat().st_mtime_ns
        dest = cs.save("global", {"model": "opus"})
        assert dest is None
        hist = list((paths.state_dir() / "claude-settings-history").glob("global-*.json"))
        assert hist == []
        assert p.stat().st_mtime_ns == before

    def test_save_still_snapshots_when_only_key_order_changes(self, sandbox):
        """Two dicts that print different JSON must not be treated as equal —
        this only skips writes whose serialised bytes are identical."""
        cs.save("global", {"a": 1, "b": 2})
        dest = cs.save("global", {"b": 2, "a": 1})
        assert dest is not None

    def test_save_snapshots_a_corrupt_prior_file_verbatim(self, sandbox):
        p = cs.settings_path("global")
        p.parent.mkdir(parents=True)
        p.write_text("{not json", encoding="utf-8")
        dest = cs.save("global", {"model": "opus"})
        assert dest is not None
        assert dest.read_text(encoding="utf-8") == "{not json"


# -------------------------------------------------------------------- hook CRUD

class TestHooks:
    def test_add_then_has_and_list(self, sandbox):
        cs.add_hook("global", "SessionStart", "bmad", "boost bmad orient",
                    matcher="startup|resume")
        assert cs.has_hook("global", "SessionStart", "bmad")
        rows = cs.list_hooks("global")
        assert rows == [{
            "scope": "global", "event": "SessionStart", "name": "bmad",
            "command": "boost bmad orient", "matcher": "startup|resume",
            # `add_hook`'s own default, reported in seconds.
            "timeout": 10,
        }]

    def test_add_hook_returns_none_on_first_write(self, sandbox):
        assert cs.add_hook("global", "SessionStart", "bmad", "cmd") is None

    def test_add_hook_returns_snapshot_path_on_second_write(self, sandbox):
        cs.add_hook("global", "SessionStart", "bmad", "cmd-v1")
        dest = cs.add_hook("global", "SessionStart", "bmad", "cmd-v2")
        assert dest is not None
        assert dest.exists()

    def test_marker_embedded_in_command(self, sandbox):
        cs.add_hook("global", "SessionStart", "bmad", "boost bmad orient")
        data = cs.load("global")
        cmd = data["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        assert cmd == "boost bmad orient # boost:bmad"

    def test_add_is_idempotent(self, sandbox):
        cs.add_hook("global", "SessionStart", "bmad", "cmd-v1")
        cs.add_hook("global", "SessionStart", "bmad", "cmd-v2")
        rows = cs.list_hooks("global")
        assert len(rows) == 1
        assert rows[0]["command"] == "cmd-v2"

    def test_remove_returns_count_and_clears(self, sandbox):
        cs.add_hook("global", "SessionStart", "bmad", "cmd")
        assert cs.remove_hook("global", "SessionStart", "bmad") == 1
        assert not cs.has_hook("global", "SessionStart", "bmad")
        # empty hooks/event pruned entirely
        assert cs.load("global") == {}

    def test_remove_absent_is_zero(self, sandbox):
        assert cs.remove_hook("global", "SessionStart", "bmad") == 0

    def test_hook_name_uses_last_marker_not_first(self, sandbox):
        # A command that itself contains the literal "# boost:" text (e.g.
        # quoting another hook's tagged command) must not be mistaken for
        # boost's own trailing tag, which is always the *last* marker.
        cs.add_hook("global", "SessionStart", "h9", "echo x # boost:zzz")
        rows = cs.list_hooks("global")
        assert rows == [{
            "scope": "global", "event": "SessionStart", "name": "h9",
            "command": "echo x # boost:zzz", "matcher": "", "timeout": 10,
        }]
        assert cs.has_hook("global", "SessionStart", "h9")
        assert cs.remove_hook("global", "SessionStart", "h9") == 1

    def test_remove_by_name_scans_events_actually_present(self, sandbox):
        # remove_hook_by_name with event=None must find a hook filed under an
        # event outside the known-event table (add_hook accepts any event
        # name; only the CLI layer warns).
        cs.add_hook("global", "Bogus", "b1", "echo bogus")
        assert cs.remove_hook_by_name("global", "b1") == 1
        assert not cs.has_hook("global", "Bogus", "b1")

    def test_remove_by_name_with_explicit_event_is_scoped(self, sandbox):
        cs.add_hook("global", "SessionStart", "n", "echo a")
        cs.add_hook("global", "Stop", "n", "echo b")
        assert cs.remove_hook_by_name("global", "n", event="Stop") == 1
        assert not cs.has_hook("global", "Stop", "n")
        assert cs.has_hook("global", "SessionStart", "n")

    def test_remove_by_name_absent_is_zero(self, sandbox):
        assert cs.remove_hook_by_name("global", "nope") == 0

    def test_remove_by_name_no_hooks_key_is_zero(self, sandbox):
        cs.save("global", {"model": "opus"})
        assert cs.remove_hook_by_name("global", "nope") == 0

    def test_never_clobbers_user_hooks(self, sandbox):
        # A pre-existing, non-boost user hook must survive add + remove.
        user_block = {"matcher": "Bash",
                      "hooks": [{"type": "command", "command": "my-guard.sh"}]}
        cs.save("global", {"hooks": {"SessionStart": [user_block]},
                           "model": "opus"})
        cs.add_hook("global", "SessionStart", "bmad", "boost bmad orient")
        cs.remove_hook("global", "SessionStart", "bmad")
        data = cs.load("global")
        # user's hook + unrelated setting intact; ours gone
        assert data["model"] == "opus"
        assert data["hooks"]["SessionStart"] == [user_block]
        assert cs.list_hooks("global") == []

    def test_same_name_prefix_not_confused(self, sandbox):
        # 'bmad' and 'bmad-extra' are distinct despite the shared prefix.
        cs.add_hook("global", "SessionStart", "bmad", "a")
        cs.add_hook("global", "SessionStart", "bmad-extra", "b")
        assert cs.remove_hook("global", "SessionStart", "bmad") == 1
        assert cs.has_hook("global", "SessionStart", "bmad-extra")
        assert not cs.has_hook("global", "SessionStart", "bmad")

    def test_list_all_scopes(self, sandbox, tmp_path):
        proj = tmp_path / "proj"
        cs.add_hook("global", "SessionStart", "bmad", "g")
        cs.add_hook("project", "SessionStart", "bmad", "p", project_dir=proj)
        rows = cs.list_hooks(project_dir=proj)
        scopes = sorted(r["scope"] for r in rows)
        assert scopes == ["global", "project"]

    def test_add_without_matcher_omits_key(self, sandbox):
        cs.add_hook("global", "SessionStart", "bmad", "cmd")
        block = cs.load("global")["hooks"]["SessionStart"][0]
        assert "matcher" not in block


class TestHookTimeoutIsReportedInSeconds:
    """`hooks list` reads back what `hooks add` wrote, and the stored number is
    in the host's own units — Claude seconds, Gemini milliseconds."""

    def test_a_claude_hook_reports_the_seconds_it_was_given(self, sandbox):
        cs.add_hook("global", "SessionStart", "t", "cmd", timeout=25)
        assert cs.list_hooks("global")[0]["timeout"] == 25

    def test_a_gemini_hook_reports_seconds_not_its_stored_milliseconds(
            self, sandbox):
        """The asymmetry that makes a raw passthrough wrong: the same
        `--timeout 25` is stored as 25000 here."""
        cs.add_hook("global", "BeforeTool", "t", "cmd", timeout=25,
                    host=hh.GEMINI)
        stored = cs.load("global", host=hh.GEMINI)
        assert stored["hooks"]["BeforeTool"][0]["hooks"][0]["timeout"] == 25000
        rows = cs.list_hooks("global", host=hh.GEMINI)
        assert rows[0]["timeout"] == 25


def test_a_hand_written_block_with_no_timeout_reports_none(sandbox):
    """`add_hook` always writes one, but boost is not the only writer of this
    file — a hook block someone else wrote may carry no timeout at all, and
    reporting `0` would describe a hook that gives up instantly."""
    cs.add_hook("global", "SessionStart", "t", "cmd")
    data = cs.load("global")
    del data["hooks"]["SessionStart"][0]["hooks"][0]["timeout"]
    cs.save("global", data)
    assert cs.list_hooks("global")[0]["timeout"] is None


class TestAddHooksIsOneWrite:
    """Several hooks in one file: every one lands, or none does."""

    PAIR = (cs.Hook("SessionStart", "a", "echo a", "startup"),
            cs.Hook("Stop", "b", "echo b", None, 20))

    def test_every_hook_lands_as_add_hook_writes_it(self, sandbox):
        assert cs.add_hooks("global", self.PAIR) is None
        assert json.loads(cs.settings_path("global").read_text(
            encoding="utf-8")) == {"hooks": {
                "SessionStart": [{"matcher": "startup", "hooks": [
                    {"type": "command", "command": "echo a # boost:a",
                     "timeout": 10}]}],
                "Stop": [{"hooks": [
                    {"type": "command", "command": "echo b # boost:b",
                     "timeout": 20}]}]}}

    def test_one_refused_hook_writes_none_of_them(self, sandbox):
        p = cs.settings_path("global")
        p.parent.mkdir(parents=True)
        p.write_text('{"hooks": {"Stop": "mine"}}', encoding="utf-8")
        with pytest.raises(BoostError, match=r"hooks\.Stop must be a list"):
            cs.add_hooks("global", self.PAIR)
        assert p.read_text(encoding="utf-8") == '{"hooks": {"Stop": "mine"}}'

    def test_the_prior_file_is_snapshotted_once(self, sandbox):
        p = cs.settings_path("global")
        p.parent.mkdir(parents=True)
        p.write_text("{}", encoding="utf-8")
        snap = cs.add_hooks("global", self.PAIR)
        assert snap is not None and snap.read_text(encoding="utf-8") == "{}"
        assert list(snap.parent.iterdir()) == [snap]
