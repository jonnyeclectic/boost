# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Functional tests for `boost hooks` (in-process CLI)."""
from __future__ import annotations

import json
import os
import re
import shlex
import sys

import pytest

from boost_cli.commands import bmad
from boost_cli.core import claude_settings as cs


class TestHooksAdd:
    def test_add_list_remove_global(self, boost, sandbox):
        r = boost("hooks", "add", "SessionStart",
                  "-c", "boost bmad orient", "-n", "bmad", "-s", "global",
                  "-m", "startup|resume")
        assert "added SessionStart hook 'bmad' (global)" in r.out
        assert (sandbox / ".claude" / "settings.json").exists()

        r = boost("hooks", "list")
        assert "bmad" in r.out and "SessionStart" in r.out

        r = boost("hooks", "remove", "-n", "bmad", "-s", "global")
        assert "removed 1 hook(s) named 'bmad' (global)" in r.out
        assert not cs.has_hook("global", "SessionStart", "bmad")

    def test_project_scope_writes_cwd(self, boost, sandbox, tmp_path, monkeypatch):
        proj = tmp_path / "proj"
        proj.mkdir()
        monkeypatch.chdir(proj)
        boost("hooks", "add", "SessionStart", "-c", "echo hi", "-n", "t")
        assert (proj / ".claude" / "settings.json").exists()

    def test_unknown_event_warns_but_adds(self, boost, sandbox):
        r = boost("hooks", "add", "Frobnicate",
                  "-c", "x", "-n", "z", "-s", "global")
        assert "not a known Claude hook event" in r.out
        assert cs.has_hook("global", "Frobnicate", "z")

    def test_first_add_prints_no_backup_line(self, boost, sandbox):
        r = boost("hooks", "add", "SessionStart",
                  "-c", "cmd", "-n", "bmad", "-s", "global")
        assert "backup:" not in r.out

    def test_second_add_prints_the_settings_snapshot_path(self, boost, sandbox):
        boost("hooks", "add", "SessionStart",
             "-c", "cmd-v1", "-n", "bmad", "-s", "global")
        r = boost("hooks", "add", "SessionStart",
                 "-c", "cmd-v2", "-n", "bmad", "-s", "global")
        assert "backup:" in r.out
        assert "claude-settings-history" in r.out

    def test_corrupt_settings_warns_but_add_still_succeeds(self, boost, sandbox):
        # A trailing-comma-style corrupt settings.json used to be silently
        # read as {} and then, on this very write, replaced outright —
        # dropping any `permissions`/`model` keys it held with no warning.
        p = cs.settings_path("global")
        p.parent.mkdir(parents=True)
        p.write_text('{"permissions": {"allow": ["Bash"]},', encoding="utf-8")
        r = boost("hooks", "add", "SessionStart",
                  "-c", "cmd", "-n", "bmad", "-s", "global")
        assert "invalid JSON" in r.err
        assert cs.has_hook("global", "SessionStart", "bmad")
        assert "backup:" in r.out

    def test_remove_absent_warns(self, boost, sandbox):
        r = boost("hooks", "remove", "-n", "nope", "-s", "global", expect=1)
        assert "no boost hook named 'nope'" in r.out

    def test_remove_unknown_event_hook_by_name(self, boost, sandbox):
        # `add` accepts an unrecognized event name with just a warning; a
        # by-name `remove` (no --event) must still find it, since it is not
        # among hookhost.events(host) and would otherwise be reported as
        # missing even though boost itself wrote it.
        boost("hooks", "add", "Bogus", "-c", "echo bogus", "-n", "b1",
              "-s", "global")
        r = boost("hooks", "remove", "-n", "b1", "-s", "global")
        assert "removed 1 hook(s) named 'b1'" in r.out
        assert not cs.has_hook("global", "Bogus", "b1")

    def test_list_filters_by_event(self, boost, sandbox):
        # `hooks list EVENT` used to silently ignore the extra word and show
        # every hook regardless.
        boost("hooks", "add", "SessionStart", "-c", "echo a", "-n", "a",
              "-s", "global")
        boost("hooks", "add", "SessionEnd", "-c", "echo b", "-n", "b",
              "-s", "global")
        r = boost("hooks", "list", "SessionStart")
        assert "a" in r.out and "SessionStart" in r.out
        assert "SessionEnd" not in r.out

        r = boost("hooks", "list", "NoSuchEvent")
        assert "no boost-managed hooks for event 'NoSuchEvent'" in r.out

    def test_remove_by_name_with_embedded_marker_in_command(self, boost, sandbox):
        # A command that itself contains the literal "# boost:" text (e.g.
        # quoting another hook's tagged command) must not corrupt name lookup
        # for the *outer* boost-added tag, which is always the last marker.
        boost("hooks", "add", "PostToolUse",
              "-c", "echo x # boost:zzz", "-n", "h9", "-s", "global")
        rows = cs.list_hooks("global")
        row = next(r for r in rows if r["name"] == "h9")
        assert row["command"] == "echo x # boost:zzz"
        r = boost("hooks", "remove", "-n", "h9", "-s", "global")
        assert "removed 1 hook(s) named 'h9'" in r.out
        assert not cs.has_hook("global", "PostToolUse", "h9")


class TestHooksErrors:
    def test_add_missing_command(self, boost, sandbox):
        r = boost("hooks", "add", "SessionStart", "-n", "x",
                  "-s", "global", expect=2)
        assert "needs --command" in r.err

    def test_add_missing_event(self, boost, sandbox):
        r = boost("hooks", "add", "-c", "x", "-n", "y",
                  "-s", "global", expect=2)
        assert "needs an EVENT" in r.err

    def test_add_missing_name(self, boost, sandbox):
        r = boost("hooks", "add", "SessionStart", "-c", "x",
                  "-s", "global", expect=2)
        assert "needs --name" in r.err

    def test_list_fits_the_pane_with_a_long_name_and_command(
            self, boost, sandbox, monkeypatch):
        # `command` is the one protected column. Protecting `name` as well
        # left a remainder nothing could drop: name + command alone outgrew an
        # 80-column pane and the row printed past it, the very overflow the
        # fitter exists to prevent. These are the names `boost bmad
        # autopilot` installs.
        cmd = ("boost check --strict --json | jq -r '.issues[] | .msg'"
               " | head -20 | sort")          # 72 cells: name + command > 80
        boost("hooks", "add", "SessionStart", "-s", "global", "-n", "bmad",
              "-c", "boost bmad orient --quiet --and-then-report-status-to-the-user",
              "-m", "startup|resume|clear")
        boost("hooks", "add", "PreToolUse", "-s", "global", "-n", "bmad-route",
              "-c", cmd, "-m", "Bash")
        monkeypatch.setenv("COLUMNS", "80")
        r = boost("hooks", "list")
        lines = [ln for ln in r.out.splitlines() if ln.strip()]
        assert lines and max(len(ln) for ln in lines) <= 80, r.out
        assert cmd in r.out   # protected: whole, never clipped

    def test_list_empty(self, boost, sandbox):
        r = boost("hooks", "list")
        assert "no boost-managed hooks" in r.out

    def test_timeout_must_be_positive_int(self, boost, sandbox):
        # --timeout -5 used to write a negative timeout straight into
        # settings.json; --timeout 0 is no better (Gemini's is milliseconds,
        # fed to setTimeout — a hook that expires before it runs).
        r = boost("hooks", "add", "SessionStart", "-c", "x", "-n", "y",
                  "-s", "global", "--timeout", "-5", expect=2)
        assert "must be >= 1" in r.err
        r = boost("hooks", "add", "SessionStart", "-c", "x", "-n", "y",
                  "-s", "global", "--timeout", "0", expect=2)
        assert "must be >= 1" in r.err


_ANSI = re.compile(r"\x1b\[[0-9;]*m")
# 72 cells: wider than every pane below 72, so the protected command is the
# whole row there and the sweep reaches the width where it is all that is left.
_LONG_CMD = ("boost check --strict --json | jq -r '.issues[] | .msg'"
             " | head -20 | sort")


def _add_autopilot_hooks(boost, long_command=False):
    """The two hooks `boost bmad on` installs, by its own names and matcher,
    and optionally a third whose command outgrows a narrow pane."""
    boost("hooks", "add", "SessionStart", "-s", "global", "-n", bmad.HOOK_NAME,
          "-c", "boost bmad orient --scope global || true",
          "-m", bmad.HOOK_MATCHER)
    boost("hooks", "add", "UserPromptSubmit", "-s", "global",
          "-n", bmad.ROUTE_HOOK_NAME,
          "-c", "boost bmad route --scope global || true")
    if long_command:
        boost("hooks", "add", "PreToolUse", "-s", "global", "-n", "lint-gate",
              "-c", _LONG_CMD, "-m", "Bash")


def _header(printed: str) -> list[str]:
    return _ANSI.sub("", printed).splitlines()[0].replace("│", " ").split()


def _widest(printed: str) -> int:
    return max(len(line) for line in _ANSI.sub("", printed).splitlines())


class TestListColumnOrder:
    """`name` is what `boost hooks remove -n` takes, and `out.table` drops
    columns right to left. With `name` fourth, a narrow pane dropped it second
    — after `matcher` — while `host`, the same word on every row, survived:
    COLUMNS=65 printed `host scope event command` for the autopilot's hooks.
    """

    def test_name_is_the_first_column(self, boost, sandbox, monkeypatch):
        # No COLUMNS and no TTY: nothing is fitted, every column prints.
        monkeypatch.delenv("COLUMNS", raising=False)
        _add_autopilot_hooks(boost)
        r = boost("hooks", "list")
        assert _header(r.out) == ["name", "host", "scope", "event", "matcher",
                                  "command"]
        assert r.out.splitlines()[1].startswith(bmad.HOOK_NAME + " ")

    def test_the_measured_pane_keeps_the_name(self, boost, sandbox,
                                              monkeypatch):
        monkeypatch.setenv("COLUMNS", "65")
        _add_autopilot_hooks(boost)
        r = boost("hooks", "list")
        header = _header(r.out)
        assert header[0] == "name" and header[-1] == "command", r.out
        assert _widest(r.out) <= 65, r.out

    @pytest.mark.parametrize("color", [False, True], ids=["piped", "colour"])
    def test_name_outlasts_every_other_droppable_column(
            self, boost, sandbox, monkeypatch, color):
        # `command` is protected (`keep=`), so below its own 72 cells it is
        # the whole row and overflows by design. Everywhere else the row fits,
        # and whenever anything besides `command` survives, `name` does.
        monkeypatch.setenv("BOOST_COLOR", "always" if color else "never")
        _add_autopilot_hooks(boost, long_command=True)
        name_and_command_only = []
        for cols in range(40, 101):
            monkeypatch.setenv("COLUMNS", str(cols))
            r = boost("hooks", "list")
            header = _header(r.out)
            assert _LONG_CMD in r.out, (cols, r.out)
            if header == ["command"]:
                continue
            assert header[0] == "name", (cols, r.out)
            assert _widest(r.out) <= cols, (cols, r.out)
            if header == ["name", "command"]:
                name_and_command_only.append(cols)
        # The band where one column fits beside the command is the one that
        # printed `host` alone before.
        assert name_and_command_only, "name never survived alone"


class TestHooksRobustness:
    """`--name` padding, foreign entry shapes, and the project root."""

    def test_a_padded_name_is_added_once_and_removed_by_the_same_name(
            self, boost, sandbox):
        for _ in range(2):
            r = boost("hooks", "add", "Stop", "-c", "echo a",
                      "-n", "my hook ", "-s", "global")
            assert "hook 'my hook' (global)" in r.out
        assert len(cs.list_hooks("global")) == 1
        r = boost("hooks", "remove", "-n", "my hook ", "-s", "global")
        assert "removed 1 hook(s) named 'my hook' (global)" in r.out

    def test_an_all_whitespace_name_is_refused(self, boost, sandbox):
        r = boost("hooks", "add", "Stop", "-c", "x", "-n", "   ",
                  "-s", "global", expect=2)
        # Refused at parse time now, by the shared `util.nonempty_str` type,
        # before the handler's own "needs --name" check is reached.
        assert r.err.splitlines()[0] == ("Error: argument -n/--name: "
                                         "must not be empty")
        assert not cs.settings_path("global").exists()

    def test_doctor_list_and_remove_survive_a_string_hook_entry(
            self, boost, sandbox):
        p = cs.settings_path("global")
        p.parent.mkdir(parents=True)
        p.write_text('{"hooks": {"Stop": [{"hooks": ["echo hi"]}]}}',
                     encoding="utf-8")
        before = p.read_text(encoding="utf-8")
        for argv in (("doctor",), ("hooks", "list"),
                     ("hooks", "remove", "-n", "a", "-s", "global")):
            r = boost(*argv, expect=None)
            assert "unexpected error" not in r.out + r.err, argv
            assert r.rc in (0, 1), argv
        assert p.read_text(encoding="utf-8") == before

    def test_add_names_a_non_object_hooks_key_instead_of_crashing(
            self, boost, sandbox):
        p = cs.settings_path("global")
        p.parent.mkdir(parents=True)
        p.write_text('{"hooks": []}', encoding="utf-8")
        r = boost("hooks", "add", "SessionStart", "-c", "x", "-n", "a",
                  "-s", "global", expect=None)
        assert r.rc == 1
        assert "'hooks' must be an object" in r.out + r.err
        assert "unexpected error" not in r.out + r.err
        assert p.read_text(encoding="utf-8") == '{"hooks": []}'

    def test_a_subdirectory_add_lands_at_the_repo_root(
            self, boost, sandbox, tmp_path, monkeypatch):
        repo = tmp_path / "proj-cli-subdir"
        deep = repo / "src" / "deep"
        deep.mkdir(parents=True)
        (repo / ".git").mkdir()
        monkeypatch.chdir(deep)
        boost("hooks", "add", "SessionStart", "-c", "echo hi", "-n", "h5")
        assert (repo / ".claude" / "settings.json").is_file()
        assert not (deep / ".claude").exists()
        monkeypatch.chdir(repo)
        assert "h5" in boost("hooks", "list").out

    def test_a_project_add_from_home_is_refused(
            self, boost, sandbox, monkeypatch):
        monkeypatch.chdir(sandbox)
        r = boost("hooks", "add", "SessionStart", "-c", "echo", "-n", "h2",
                  expect=None)
        assert r.rc == 1
        assert "no project here" in r.out + r.err
        assert not (sandbox / ".claude" / "settings.json").exists()


class TestSettingsFileOddities:
    """`hooks` on a settings.json someone else also edits."""

    @pytest.mark.skipif(
        sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
        reason="chmod does not refuse writes on Windows or as root")
    def test_read_only_settings_is_rc_1_not_a_crash(self, boost, sandbox):
        p = sandbox / ".claude" / "settings.json"
        p.parent.mkdir()
        p.write_text('{\n  "model": "opus"\n}\n', encoding="utf-8")
        p.chmod(0o444)
        try:
            r = boost("hooks", "add", "SessionStart", "-c", "echo hi",
                      "-n", "ro", "--scope", "global", expect=1)
        finally:
            p.chmod(0o644)
        assert "could not save ~/.claude/settings.json (it is read-only)" \
            in r.err
        assert "chmod u+w ~/.claude/settings.json" in r.err
        assert "unexpected error" not in r.err

    def test_list_survives_a_non_numeric_timeout(self, boost, sandbox):
        p = sandbox / ".claude" / "settings.json"
        p.parent.mkdir()
        p.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
            {"type": "command", "command": "x # boost:t",
             "timeout": "ten"}]}]}}), encoding="utf-8")
        r = boost("hooks", "list", "--host", "claude", "--json")
        assert json.loads(r.out)["hooks"] == [{
            "host": "claude", "scope": "global", "event": "Stop",
            "name": "t", "matcher": None, "command": "x", "timeout": None}]

    def test_gemini_sub_second_timeout_is_not_zero(self, boost, sandbox):
        p = sandbox / ".gemini" / "settings.json"
        p.parent.mkdir()
        p.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
            {"type": "command", "command": "x # boost:g",
             "timeout": 500}]}]}}), encoding="utf-8")
        r = boost("hooks", "list", "--host", "gemini", "--json")
        assert [h["timeout"] for h in json.loads(r.out)["hooks"]] == [0.5]


def _hinted(out: str) -> list[list[str]]:
    """The backtick span of each hint line, split as a shell would split it.

    A full `boost hooks remove ...` command loses its leading `boost`, so the
    result can go straight back to the runner; a flags-only hint is returned
    as its flags. Running what was printed, rather than retyping it, is what
    makes a test fail when the hint is not exact.
    """
    spans = re.findall(r"hint: .*?`([^`]*)`", " ".join(out.split()))
    argvs = [shlex.split(s) for s in spans]
    return [a[1:] if a[:1] == ["boost"] else a for a in argvs]


class TestRemoveMissSaysWhereToLook:
    """`hooks remove -n NAME` searches one host and one scope.

    Both default (claude, project), and the miss used to name neither the host
    it searched nor the place `hooks list` shows the hook: a codex/global hook
    read `! no boost hook named 'c2' in global scope`. Only the failure path
    changes; the success lines keep their `(global)` wording.
    """

    def test_the_miss_names_the_host_and_scope_it_searched(self, boost,
                                                           sandbox):
        r = boost("hooks", "remove", "-n", "nope", "-s", "global", expect=1)
        assert "no boost hook named 'nope' in claude/global scope" in r.out
        assert "hint:" not in r.out

    def test_a_hook_on_another_host_gets_the_flags_that_find_it(self, boost,
                                                                sandbox):
        boost("hooks", "add", "PermissionRequest", "--host", "codex",
              "-c", "echo p", "-n", "c2", "-s", "global")
        r = boost("hooks", "remove", "-n", "c2", "-s", "global", expect=1)
        assert "no boost hook named 'c2' in claude/global scope" in r.out
        assert ("hint: 'c2' is in codex/global — re-run with "
                "`--host codex --scope global`") in " ".join(r.out.split())
        # Following the hint works.
        r = boost("hooks", "remove", "-n", "c2", "--host", "codex",
                  "--scope", "global")
        assert "removed 1 hook(s) named 'c2' (codex/global)" in r.out

    def test_a_hook_in_another_scope_gets_the_flags_too(self, boost, sandbox):
        boost("hooks", "add", "SessionStart", "-c", "echo t", "-n", "t2",
              "-s", "global")
        r = boost("hooks", "remove", "-n", "t2", expect=1)
        assert "in claude/project scope" in r.out
        assert "`--host claude --scope global`" in r.out
        r = boost("hooks", "remove", "-n", "t2", "--host", "claude",
                  "--scope", "global")
        assert "removed 1 hook(s) named 't2' (global)" in r.out

    def test_with_an_event_the_hint_is_where_that_event_matches(self, boost,
                                                                sandbox):
        boost("hooks", "add", "BeforeTool", "--host", "gemini", "-c", "x",
              "-n", "g", "-s", "global")
        boost("hooks", "add", "Stop", "--host", "codex", "-c", "x",
              "-n", "g", "-s", "global")
        r = boost("hooks", "remove", "PreToolUse", "-n", "g", "-s", "global",
                  expect=1)
        flat = " ".join(r.out.split())
        assert ("no boost hook named 'g' in claude/global scope for event "
                "'PreToolUse'") in flat
        assert ("hint: 'g' is in gemini/global — re-run with "
                "`--host gemini --scope global`") in flat
        # A Stop hook, which PreToolUse misses: named with its own event.
        assert ("hint: 'g' is in codex/global under Stop — re-run as "
                "`boost hooks remove Stop -n g --host codex --scope global`"
                ) in flat
        r = boost("hooks", "remove", "PreToolUse", "-n", "g",
                  "--host", "gemini", "--scope", "global")
        assert "removed 1 hook(s) named 'g' (gemini/global)" in r.out

    def test_the_same_place_under_another_event_gets_the_command(
            self, boost, sandbox):
        # `hooks list` shows `t claude global SessionStart`; the miss used to
        # say flatly that claude/global held no hook named 't'.
        boost("hooks", "add", "SessionStart", "-c", "x", "-n", "t",
              "-s", "global")
        r = boost("hooks", "remove", "SessionEnd", "-n", "t", "-s", "global",
                  expect=1)
        flat = " ".join(r.out.split())
        assert ("no boost hook named 't' in claude/global scope for event "
                "'SessionEnd'") in flat
        assert ("hint: 't' is in claude/global under SessionStart — re-run "
                "as `boost hooks remove SessionStart -n t --host claude "
                "--scope global`") in flat
        r = boost(*_hinted(r.out)[0])
        assert "removed 1 hook(s) named 't' (global)" in r.out

    def test_the_miss_line_names_the_event_as_the_host_spells_it(
            self, boost, sandbox):
        r = boost("hooks", "remove", "PreToolUse", "--host", "gemini",
                  "-n", "g", "-s", "global", expect=1)
        assert ("no boost hook named 'g' in gemini/global scope for event "
                "'BeforeTool'") in " ".join(r.out.split())

    def test_other_hosts_are_searched_with_the_event_as_typed(self, boost,
                                                              sandbox):
        # `--host gemini PreToolUse` searched Gemini's BeforeTool, but the
        # Claude hook is under PreToolUse: the re-run keeps the EVENT as
        # typed, so only the flags change.
        boost("hooks", "add", "PreToolUse", "-c", "x", "-n", "g",
              "-s", "global")
        r = boost("hooks", "remove", "PreToolUse", "--host", "gemini",
                  "-n", "g", "-s", "global", expect=1)
        assert ("hint: 'g' is in claude/global — re-run with "
                "`--host claude --scope global`") in " ".join(r.out.split())
        r = boost("hooks", "remove", "PreToolUse", "-n", "g",
                  *_hinted(r.out)[0])
        assert "removed 1 hook(s) named 'g' (global)" in r.out

    def test_an_event_that_matches_nowhere_gets_no_hint(self, boost, sandbox):
        boost("hooks", "add", "SessionStart", "-c", "x", "-n", "other",
              "-s", "global")
        r = boost("hooks", "remove", "SessionEnd", "-n", "t", "-s", "global",
                  expect=1)
        assert "no boost hook named 't' in claude/global scope for event " \
            "'SessionEnd'" in " ".join(r.out.split())
        assert "hint:" not in r.out

    def test_a_name_with_a_space_is_quoted_in_the_command(self, boost,
                                                          sandbox):
        boost("hooks", "add", "SessionStart", "-c", "x", "-n", "my hook",
              "-s", "global")
        r = boost("hooks", "remove", "Stop", "-n", "my hook", "-s", "global",
                  expect=1)
        assert ("`boost hooks remove SessionStart -n 'my hook' --host claude "
                "--scope global`") in " ".join(r.out.split())
        r = boost(*_hinted(r.out)[0])
        assert "removed 1 hook(s) named 'my hook' (global)" in r.out

    def test_a_hook_outside_home_gets_force_in_its_flags(
            self, boost, sandbox, monkeypatch, tmp_path):
        # `$CODEX_HOME` is ambient: it can point outside boost's $HOME, where
        # a re-run without --force is refused before it reads anything.
        codex_home = tmp_path / "real-codex"
        assert not str(codex_home).startswith(str(sandbox))
        monkeypatch.setenv("CODEX_HOME", str(codex_home))
        boost("hooks", "add", "Stop", "--host", "codex", "--force",
              "-c", "x", "-n", "c2", "-s", "global")
        argv = ("hooks", "remove", "-n", "c2", "-s", "global")
        r = boost(*argv, expect=1)
        flat = " ".join(r.out.split())
        assert ("hint: 'c2' is in codex/global, outside this $HOME — re-run "
                "with `--host codex --scope global --force`") in flat
        r = boost(*argv, *_hinted(r.out)[0])
        assert "removed 1 hook(s) named 'c2' (codex/global)" in r.out

    def test_a_full_command_outside_home_gets_force_too(
            self, boost, sandbox, monkeypatch, tmp_path):
        monkeypatch.setenv("CODEX_HOME", str(tmp_path / "real-codex"))
        boost("hooks", "add", "Stop", "--host", "codex", "--force",
              "-c", "x", "-n", "c2", "-s", "global")
        r = boost("hooks", "remove", "SessionStart", "-n", "c2",
                  "-s", "global", expect=1)
        assert ("`boost hooks remove Stop -n c2 --host codex --scope global "
                "--force`") in " ".join(r.out.split())
        r = boost(*_hinted(r.out)[0])
        assert "removed 1 hook(s) named 'c2' (codex/global)" in r.out

    def test_a_corrupt_searched_file_is_warned_about_once(self, boost,
                                                          sandbox):
        # The remove reads it and warns; the search for elsewhere must not
        # read it again and print the same warning a second time.
        p = sandbox / ".claude" / "settings.json"
        p.parent.mkdir()
        p.write_text('{"permissions": {"allow": ["Bash"]},', encoding="utf-8")
        r = boost("hooks", "remove", "-n", "x", "-s", "global", expect=1)
        assert r.err.count("reading as empty") == 1
        r = boost("hooks", "remove", "Stop", "-n", "x", "-s", "global",
                  expect=1)
        assert r.err.count("reading as empty") == 1

    def test_another_hosts_corrupt_file_is_not_warned_about(self, boost,
                                                            sandbox):
        # "the next write here replaces its contents" is about a file this
        # command never writes — the search only reads it, for a hint.
        p = sandbox / ".gemini" / "settings.json"
        p.parent.mkdir()
        p.write_text('{"model": "x",', encoding="utf-8")
        r = boost("hooks", "remove", "-n", "x", "-s", "global", expect=1)
        assert "reading as empty" not in r.err
        assert "gemini" not in r.out

    def test_project_scope_with_no_project_says_what_add_says(
            self, boost, sandbox, monkeypatch):
        boost("hooks", "add", "SessionStart", "-c", "x", "-n", "t2",
              "-s", "global")
        monkeypatch.chdir(sandbox)          # $HOME: there is no project here
        added = boost("hooks", "add", "SessionStart", "-c", "x", "-n", "y",
                      expect=1)
        removed = boost("hooks", "remove", "-n", "t2", expect=1)
        assert "there is no project here for a project-scope hook" in \
            removed.err
        assert removed.err == added.err
        assert "no boost hook named" not in removed.out
        assert cs.has_hook("global", "SessionStart", "t2")


class TestDocumentedClaudeEvents:
    """Claude Code documents 34 hook events; `hooks add` knew 10 of them and
    warned "not a known Claude hook event" about the other 24."""

    @pytest.mark.parametrize("event", ["PermissionRequest", "TaskCompleted",
                                       "PostToolUseFailure",
                                       "PreSkillShellCommand"])
    def test_a_documented_event_adds_without_a_warning(self, boost, sandbox,
                                                       event):
        r = boost("hooks", "add", event, "-c", "echo hi", "-n", "p",
                  "-s", "global")
        assert "not a known" not in r.out
        assert "added %s hook 'p' (global)" % event in r.out

    def test_gemini_still_warns_for_a_claude_only_event(self, boost, sandbox):
        # The widening is the Claude host's warning alone: Gemini has no
        # PermissionRequest, and translation is unchanged.
        r = boost("hooks", "add", "PermissionRequest", "--host", "gemini",
                  "-c", "echo hi", "-n", "p", "-s", "global")
        assert "'PermissionRequest' is not a known Gemini hook event" in r.out
        assert cs.has_hook("global", "PermissionRequest", "p", host="gemini")

    def test_codex_still_refuses_a_claude_event_it_lacks(self, boost, sandbox):
        r = boost("hooks", "add", "TaskCompleted", "--host", "codex",
                  "-c", "echo hi", "-n", "p", "-s", "global", expect=1)
        assert "'TaskCompleted' is not a known Codex hook event" in r.err
