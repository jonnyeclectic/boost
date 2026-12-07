# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests for core/hh.py — the per-host hook table.

Every claim here was established against Gemini CLI 0.57.0's own bundle
(`@google/gemini-cli/bundle`): its shipped `docs/hooks/*.md`, its
`HookEventName` enum and `EVENT_MAPPING` table in the bundled JS, and an
observed `gemini hooks migrate --from-claude` run. See the module docstring.
"""
from __future__ import annotations

import json

import pytest

from boost_cli.core import hookhost as hh
from boost_cli.errors import BoostError


class TestTable:
    def test_hosts_lead_with_claude_then_gemini(self):
        # Order is report order and the first is the default for a write, so
        # a third host appends rather than reordering. Codex's own facts are
        # pinned in test_hookhost_codex.py.
        assert hh.hosts()[:2] == ["claude", "gemini"]
        assert hh.hosts() == ["claude", "gemini", "codex"]

    def test_cli_names(self):
        assert hh.cli(hh.CLAUDE) == "claude"
        assert hh.cli(hh.GEMINI) == "gemini"

    def test_labels(self):
        assert hh.label(hh.CLAUDE) == "Claude Code"
        assert hh.label(hh.GEMINI) == "Gemini CLI"

    def test_settings_dirs_differ(self):
        assert hh.settings_dir(hh.CLAUDE) == ".claude"
        assert hh.settings_dir(hh.GEMINI) == ".gemini"

    def test_event_label_keeps_claude_wording(self):
        # `boost hooks add` interpolates this into "not a known %s hook event";
        # "Claude Code hook event" would read wrong for an event namespace.
        assert hh.event_label(hh.CLAUDE) == "Claude"
        assert hh.event_label(hh.GEMINI) == "Gemini"

    def test_unknown_host_raises_boost_error(self):
        for fn in (hh.cli, hh.label, hh.settings_dir, hh.event_label,
                   hh.events, hh.history_prefix):
            with pytest.raises(BoostError):
                fn("emacs")


class TestResolve:
    def test_none_and_auto_mean_every_host(self):
        assert hh.resolve(None) == hh.hosts()
        assert hh.resolve("auto") == hh.hosts()
        assert hh.resolve("") == hh.hosts()

    def test_named_host_selects_one(self):
        assert hh.resolve("gemini") == ["gemini"]

    def test_unknown_host_raises(self):
        with pytest.raises(BoostError):
            hh.resolve("emacs")


class TestTimeout:
    def test_claude_timeout_is_seconds_verbatim(self):
        # Claude Code's hook `timeout` field is seconds; boost's --timeout is
        # seconds, so the conversion is the identity and must stay so — the
        # existing settings.json bytes depend on it.
        assert hh.timeout(hh.CLAUDE, 10) == 10
        assert hh.timeout(hh.CLAUDE, 1) == 1

    def test_gemini_timeout_is_milliseconds(self):
        # bundle chunk-S3MXVTTY.js: `DEFAULT_HOOK_TIMEOUT = 6e4` and
        # `setTimeout(... , timeout)` rejecting with "Hook timed out after
        # ${timeout}ms". A verbatim 10 would be ten milliseconds.
        assert hh.timeout(hh.GEMINI, 10) == 10_000
        assert hh.timeout(hh.GEMINI, 1) == 1000

    def test_timeout_unit_names_the_units(self):
        assert hh.timeout_unit(hh.CLAUDE) == "seconds"
        assert hh.timeout_unit(hh.GEMINI) == "milliseconds"

    def test_unknown_host_timeout_raises(self):
        with pytest.raises(BoostError):
            hh.timeout("emacs", 10)


class TestEvents:
    def test_claude_events_include_the_lifecycle_set(self):
        for ev in ("SessionStart", "PreToolUse", "PostToolUse", "PreCompact"):
            assert ev in hh.events(hh.CLAUDE)

    def test_gemini_events_match_the_bundled_enum(self):
        # bundle chunk-S3MXVTTY.js, `var HookEventName` — all eleven, verbatim.
        assert set(hh.events(hh.GEMINI)) == {
            "BeforeTool", "AfterTool", "BeforeAgent", "Notification",
            "AfterAgent", "SessionStart", "SessionEnd", "PreCompress",
            "BeforeModel", "AfterModel", "BeforeToolSelection",
        }

    def test_gemini_has_no_claude_only_event_names(self):
        for ev in ("PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop",
                   "PreCompact"):
            assert ev not in hh.events(hh.GEMINI)


class TestEventMapping:
    def test_every_claude_event_is_mapped_explicitly(self):
        # The point of the table: no Claude event may fall through unnoticed.
        assert set(hh.CLAUDE_TO_GEMINI) == set(hh.events(hh.CLAUDE))

    def test_mapping_matches_gemini_own_migrate_table(self):
        assert hh.CLAUDE_TO_GEMINI["PreToolUse"] == "BeforeTool"
        assert hh.CLAUDE_TO_GEMINI["PostToolUse"] == "AfterTool"
        assert hh.CLAUDE_TO_GEMINI["UserPromptSubmit"] == "BeforeAgent"
        assert hh.CLAUDE_TO_GEMINI["Stop"] == "AfterAgent"
        assert hh.CLAUDE_TO_GEMINI["PreCompact"] == "PreCompress"
        assert hh.CLAUDE_TO_GEMINI["SessionStart"] == "SessionStart"
        assert hh.CLAUDE_TO_GEMINI["SessionEnd"] == "SessionEnd"
        assert hh.CLAUDE_TO_GEMINI["Notification"] == "Notification"

    def test_subagent_events_have_no_counterpart(self):
        # Gemini has no sub-agents. Upstream's own EVENT_MAPPING keys
        # "SubAgentStop" (capital A), which Claude Code never emits, so
        # `gemini hooks migrate` writes the unmapped "SubagentStop" straight
        # into settings.json — an event the CLI can never fire. boost says no.
        assert hh.CLAUDE_TO_GEMINI["SubagentStop"] is None
        assert hh.CLAUDE_TO_GEMINI["SubagentStart"] is None

    def test_every_mapped_target_is_a_real_gemini_event(self):
        for target in hh.CLAUDE_TO_GEMINI.values():
            if target is not None:
                assert target in hh.events(hh.GEMINI)


class TestTranslate:
    def test_claude_is_the_identity(self):
        assert hh.translate(hh.CLAUDE, "PreToolUse") == "PreToolUse"
        assert hh.translate(hh.CLAUDE, "SubagentStop") == "SubagentStop"

    def test_gemini_native_names_pass_through(self):
        assert hh.translate(hh.GEMINI, "BeforeTool") == "BeforeTool"
        assert hh.translate(hh.GEMINI, "BeforeToolSelection") == "BeforeToolSelection"

    def test_gemini_translates_claude_names(self):
        assert hh.translate(hh.GEMINI, "PreToolUse") == "BeforeTool"
        assert hh.translate(hh.GEMINI, "PreCompact") == "PreCompress"

    def test_gemini_returns_none_for_an_unbridgeable_event(self):
        assert hh.translate(hh.GEMINI, "SubagentStop") is None

    def test_an_unrecognised_name_passes_through_unchanged(self):
        # Not our job to reject it — the command layer warns and adds anyway,
        # exactly as it always has for Claude.
        assert hh.translate(hh.GEMINI, "Frobnicate") == "Frobnicate"
        assert hh.translate(hh.CLAUDE, "Frobnicate") == "Frobnicate"

    def test_unknown_host_raises(self):
        with pytest.raises(BoostError):
            hh.translate("emacs", "SessionStart")


class TestHookEntry:
    def test_claude_entry_shape_is_unchanged(self):
        e = hh.hook_entry(hh.CLAUDE, "cmd # boost:n", 10, name="n")
        assert e == {"type": "command", "command": "cmd # boost:n", "timeout": 10}
        assert list(e) == ["type", "command", "timeout"]   # key order matters

    def test_gemini_entry_converts_timeout_and_names_the_hook(self):
        e = hh.hook_entry(hh.GEMINI, "cmd # boost:n", 10, name="n")
        assert e["timeout"] == 10_000
        assert e["type"] == "command"
        # Gemini's optional `name` field is what `/hooks enable <name>` and the
        # `/hooks panel` display use; Claude Code has no such field.
        assert e["name"] == "boost:n"

    def test_gemini_entry_without_a_name_omits_the_field(self):
        assert "name" not in hh.hook_entry(hh.GEMINI, "cmd", 5)

    def test_history_prefixes_keep_the_two_hosts_apart(self):
        # claude_settings.save() snapshots to "<prefix><scope>-<stamp>.json";
        # Claude's filenames predate this and must not move.
        assert hh.history_prefix(hh.CLAUDE) == ""
        assert hh.history_prefix(hh.GEMINI) == "gemini-"


class TestSecondsIsTheInverseOfTimeout:
    """`timeout()` converts seconds into a host's native units; reading a
    settings file back needs the other direction.

    Without it a `hooks list --json` consumer comparing two hosts would see
    `10` for Claude and `10000` for Gemini describing the same `--timeout 10`,
    and reasonably conclude the Gemini hook was a thousand times more patient.
    """

    @pytest.mark.parametrize("host", list(hh.hosts()))
    def test_round_trips_every_host(self, host):
        for seconds in (1, 10, 60, 3600):
            assert hh.timeout_seconds(host, hh.timeout(host, seconds)) \
                == seconds

    def test_claude_stores_seconds_and_gemini_milliseconds(self):
        """The asymmetry itself, pinned — the upstream `migrate` command copies
        the number verbatim and turns a 10-second hook into a 10ms one."""
        assert hh.timeout_seconds(hh.CLAUDE, 10) == 10
        assert hh.timeout_seconds(hh.GEMINI, 10000) == 10

    def test_a_missing_timeout_stays_missing(self):
        """A hook block written without a timeout has none. Reporting 0 would
        claim a hook that times out instantly."""
        assert hh.timeout_seconds(hh.CLAUDE, None) is None

    def test_a_value_that_is_not_a_whole_second_stays_fractional(self):
        """A hand-written Gemini block can hold any millisecond count.

        Flooring it reported a 500 ms hook as `0` — the instant give-up the
        `None` rule exists to rule out — and 1500 ms as `1`. An exact multiple
        stays an `int`, so every value boost wrote reads back unchanged.
        """
        assert hh.timeout_seconds(hh.GEMINI, 500) == 0.5
        assert hh.timeout_seconds(hh.GEMINI, 1500) == 1.5
        assert hh.timeout_seconds(hh.GEMINI, 10500) == 10.5
        ten = hh.timeout_seconds(hh.GEMINI, 10000)
        assert ten == 10 and type(ten) is int
        assert hh.timeout_seconds(hh.CLAUDE, 2.5) == 2.5
        whole = hh.timeout_seconds(hh.CLAUDE, 10.0)
        assert whole == 10 and type(whole) is int
        assert hh.timeout_seconds(hh.GEMINI, 0) == 0

    @pytest.mark.parametrize("native", [
        "ten", "10", True, False, float("inf"), float("-inf"), float("nan"),
        [10], {"s": 10},
    ])
    def test_a_value_that_is_not_a_finite_number_is_none(self, native):
        """The file has other writers; one odd field crashed `hooks list`
        with a ValueError (`int("ten")`) or an OverflowError (`1e400`)."""
        for host in hh.hosts():
            assert hh.timeout_seconds(host, native) is None


class TestContextOutput:
    """How a hook's stdout reaches the model, per host.

    Gemini turns non-JSON stdout into a `systemMessage` shown to the user and
    adds only `additionalContext` to the model's history, so plain text is the
    regression: the briefing reached Gemini users and never the model.
    """

    @pytest.mark.parametrize("event,native", [
        ("SessionStart", "SessionStart"), ("UserPromptSubmit", "BeforeAgent")])
    def test_gemini_always_gets_json_under_its_own_event_name(self, event, native):
        out = hh.context_output(hh.GEMINI, event, "the text")
        assert json.loads(out) == {"hookSpecificOutput": {
            "hookEventName": native, "additionalContext": "the text"}}

    def test_claude_session_start_is_plain_text_as_before(self):
        assert hh.context_output(hh.CLAUDE, "SessionStart", "a\nb") == "a\nb"

    def test_claude_prompt_context_bytes_are_unchanged(self):
        assert hh.context_output(hh.CLAUDE, "UserPromptSubmit", "x") == (
            '{"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", '
            '"additionalContext": "x"}}')


class TestClaudeDocumentedEvents:
    """The list the Claude-host "not a known Claude hook event" warning reads.

    Claude Code's hooks reference (code.claude.com/docs/en/hooks, retrieved
    2026-12-07) documents 34 events; `CLAUDE_EVENTS` has 10, so `hooks add
    PermissionRequest` warned about an event Claude Code fires. The fix widens
    only the warning: `CLAUDE_EVENTS` is also what the Gemini and Codex
    translation tables are keyed by, and adding a name there turns a
    warn-and-add into a refusal on those hosts.
    """

    DOCUMENTED = (
        "SessionStart", "Setup", "UserPromptSubmit", "UserPromptExpansion",
        "PreSkillShellCommand", "PreToolUse", "PermissionRequest",
        "PermissionDenied", "PostToolUse", "PostToolUseFailure",
        "PostToolBatch", "Notification", "MessageDisplay", "SubagentStart",
        "SubagentStop", "TaskCreated", "TaskCompleted", "Stop", "StopFailure",
        "TeammateIdle", "InstructionsLoaded", "ConfigChange", "CwdChanged",
        "DirectoryAdded", "FileChanged", "WorktreeCreate", "WorktreeRemove",
        "PreCompact", "PostCompact", "PreModelSwitch", "PostModelSwitch",
        "Elicitation", "ElicitationResult", "SessionEnd",
    )

    def test_the_table_is_the_reference_table_in_its_order(self):
        assert hh.CLAUDE_DOCUMENTED_EVENTS == self.DOCUMENTED
        assert len(hh.CLAUDE_DOCUMENTED_EVENTS) == 34

    def test_every_translated_claude_event_is_documented(self):
        assert set(hh.CLAUDE_EVENTS) <= set(hh.CLAUDE_DOCUMENTED_EVENTS)

    @pytest.mark.parametrize("event", ["PermissionRequest", "TaskCompleted",
                                       "PostToolUseFailure",
                                       "PreSkillShellCommand",
                                       "SessionStart", "SessionEnd"])
    def test_a_documented_event_is_known_on_claude(self, event):
        assert hh.known_event(hh.CLAUDE, event) is True

    @pytest.mark.parametrize("event", ["Frobnicate", "permissionrequest",
                                       "BeforeTool", ""])
    def test_anything_else_is_still_unknown_on_claude(self, event):
        assert hh.known_event(hh.CLAUDE, event) is False

    def test_other_hosts_still_read_their_own_vocabulary(self):
        # A Claude-only documented name is not a Gemini event, and the
        # Gemini warning for it stays — the widening is Claude's alone.
        assert hh.known_event(hh.GEMINI, "PermissionRequest") is False
        assert hh.known_event(hh.GEMINI, "TaskCompleted") is False
        assert hh.known_event(hh.GEMINI, "BeforeTool") is True
        assert hh.known_event(hh.CODEX, "PermissionRequest") is True
        assert hh.known_event(hh.CODEX, "TaskCompleted") is False

    def test_an_unknown_host_raises(self):
        with pytest.raises(BoostError):
            hh.known_event("nope", "SessionStart")

    def test_the_translation_tables_are_untouched(self):
        # Widening CLAUDE_EVENTS instead would have made each of these a
        # refusal (translate -> None) on a host that today warns and adds.
        assert hh.events(hh.CLAUDE) == hh.CLAUDE_EVENTS
        assert len(hh.CLAUDE_EVENTS) == 10
        assert hh.translate(hh.GEMINI, "PermissionRequest") == \
            "PermissionRequest"
        assert hh.translate(hh.GEMINI, "TaskCompleted") == "TaskCompleted"
        assert hh.translate(hh.CODEX, "TaskCompleted") is None
        assert hh.unmappable(hh.GEMINI) == ("SubagentStop", "SubagentStart")
        assert hh.unmappable(hh.CODEX) == ("Notification",)
