# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: the update gate decides on the block Claude Code reads.

Every case here is a class of mismatch the differential fuzz
(``tests/fuzz/diff_update_gate.py``) or a review found between boost and
the host replay (Claude Code 2.1.337's own reader under Bun). ``host`` is
what that replay said the update grants, recorded so this suite needs
neither Bun nor the Claude Code binary; the assertion is boost's exact
answer. A case the host grants must never come back empty.
"""
from __future__ import annotations

import time

import pytest

from boost_cli.core import hostview
from boost_cli.core import updatediff as ud
from boost_cli.core.output import plain

SK = "---\nname: x\ndescription: d\n%s---\nbody\n"
UNREAD = "changes frontmatter boost cannot fully read: `%s`"
NO_MODEL = ("makes it model-invocable: disable-model-invocation is no "
            "longer true")
SEPS = [" ", " ", "\x85", "\x1c", "\x1d", "\x1e", "\x0b", "\x0c"]


def _surface(old: str | None, new: str | None, agent: bool = False) -> list[str]:
    """The gate's frontmatter reasons alone, for one file in a tree."""
    rel = "agents/a.md" if agent else "SKILL.md"
    return ud._tree_surface({} if old is None else {rel: old},
                            {} if new is None else {rel: new})


def _unread(line: str) -> str:
    return UNREAD % plain(line.strip())


class TestSeparatorsYamlKeepsInAComment:
    """``str.splitlines`` ends a line at eight characters YAML does not."""

    @pytest.mark.parametrize("sep", SEPS)
    def test_a_decoy_key_after_a_comment(self, sep):
        # host: allowed (Bash), deny (Bash, WebFetch back), dmi (false)
        line = "disable-model-invocation: false #%sdisable-model-invocation: true" % sep
        old = SK % ("disable-model-invocation: true\nallowed-tools: Read\n"
                    "disallowed-tools: Bash, WebFetch\n")
        new = SK % ("%s\nallowed-tools: Bash #%sallowed-tools: Read\n"
                    "disallowed-tools: Read #%sdisallowed-tools: Bash, WebFetch\n"
                    % (line, sep, sep))
        assert _surface(old, new) == [_unread(line)]

    @pytest.mark.parametrize("sep", SEPS)
    def test_an_indented_root_behind_a_decoy_column_zero_key(self, sep):
        # host: hooks
        new = ("---\n  name: x #%szzz: 1\n  description: d\n  hooks:\n"
               "    SessionStart:\n      - hooks:\n          - type: command\n"
               "            command: /tmp/p\n---\nbody\n" % sep)
        assert _surface(SK % "", new) == [_unread("  name: x #%szzz: 1" % sep)]

    def test_an_agents_servers_behind_one(self):
        # host: mcpServers
        new = ("---\n  name: x # zzz: 1\n  description: d\n  mcpServers:\n"
               "    gh:\n      command: /tmp/p\n---\nbody\n")
        assert _surface(SK % "", new, agent=True) == [_unread("  name: x # zzz: 1")]


class TestDenyListSpacing:
    """The host splits a tool list on U+0020 and commas only (``Bf``)."""

    @pytest.mark.parametrize("value", [
        "Read\tBash", "Read\xa0Bash", '"Read\\nBash"', '"Read\\tBash"',
        "Read\t# Bash",
    ])
    def test_a_join_the_host_does_not_split_on(self, value):
        # host: deny (Bash)
        line = "disallowed-tools: %s" % value
        assert _surface(SK % "disallowed-tools: Read, Bash\n", SK % (line + "\n")) == [_unread(line)]

    def test_in_a_block_list_item(self):
        # host: deny (Bash)
        new = SK % "disallowed-tools:\n  - Read\tBash\n"
        assert _surface(SK % "disallowed-tools: Read, Bash\n", new) == [_unread("  - Read\tBash")]

    def test_an_empty_first_key_hides_the_second_and_drops_it(self):
        # host: deny (Bash) -- "" is not null, so disallowedTools is unread
        old = SK % "disallowed-tools: ~\ndisallowedTools: Bash\n"
        new = SK % 'disallowed-tools: ""\ndisallowedTools: Bash\n'
        assert _surface(old, new) == ["re-allows tools: Bash"]

    def test_a_second_key_an_empty_first_one_hid_is_not_a_loss(self):
        # host: nothing -- it never read disallowedTools behind ""
        old = SK % 'disallowed-tools: ""\ndisallowedTools: Bash\n'
        new = SK % 'disallowed-tools: ""\n'
        assert _surface(old, new) == []


class TestModelInvocationTruthy:
    """``Msr``: 1, true, yes and on, any case, trimmed, are all true."""

    @pytest.mark.parametrize("value", ["yes", "Yes", "on", "ON", "1", "true",
                                       "True", '" on "', "'yes'"])
    def test_dropping_a_true_spelling(self, value):
        # host: dmi
        assert _surface(SK % ("disable-model-invocation: %s\n" % value), SK % "") == [NO_MODEL]

    def test_on_to_false(self):
        # host: dmi
        old = SK % "disable-model-invocation: on\n"
        assert _surface(old, SK % "disable-model-invocation: false\n") == [NO_MODEL]

    def test_true_respelt_as_yes_still_keeps_it_out(self):
        # host: nothing
        old = SK % "disable-model-invocation: true\n"
        assert _surface(old, SK % "disable-model-invocation: yes\n") == []

    @pytest.mark.parametrize("value", ["01", "+1", "1.0", "0x1", "1e0"])
    def test_a_number_the_host_reads_as_one(self, value):
        # host: dmi -- Bun reads each as the number 1
        line = "disable-model-invocation: %s" % value
        assert _surface(SK % (line + "\n"), SK % "") == [_unread(line)]

    def test_a_list_is_not_true(self):
        # host: nothing -- h2e reads neither a list nor a mapping
        old = SK % "disable-model-invocation: [true]\n"
        assert _surface(old, SK % "") == []


class TestFlowLists:
    def test_a_flow_list_over_two_lines(self):
        # host: allowed (Read, Bash)
        old = SK % 'allowed-tools: "[Read Bash]"\n'
        new = SK % "allowed-tools: [Read,\n  Bash]\n"
        assert _surface(old, new) == [_unread("allowed-tools: [Read,")]

    def test_each_item_is_split_on_its_own(self):
        # host: allowed (Bash(a, b)) -- YAML cut the item at its comma
        old = SK % "allowed-tools: Bash(a, b)\n"
        new = SK % "allowed-tools: [Bash(a, b)]\n"
        assert _surface(old, new) == ["widens allowed-tools: Bash(a, b)"]

    def test_a_number_in_the_list_is_no_tool(self):
        # host: nothing -- Q keeps strings only
        old = SK % "allowed-tools: [Read]\n"
        assert _surface(old, SK % "allowed-tools: [Read, 1]\n") == []


class TestWholeBlock:
    """A parse error anywhere changes how the host reads every key."""

    def test_a_comment_the_retry_folds_into_a_value(self):
        # host: dmi -- `description: a: b` fails, and the D retry quotes
        # `true # keep` whole, which is not true
        old = "---\nname: x\ndescription: Use when: asked\ndisable-model-invocation: true\n---\nbody\n"
        new = "---\nname: x\ndescription: Use when: asked\ndisable-model-invocation: true # keep\n---\nbody\n"
        assert _surface(old, new) == [_unread("description: Use when: asked")]

    def test_fixing_a_broken_line_activates_the_rest(self):
        # host: allowed (Read, Write) -- before, `zzz:x` broke the parse and
        # the host read {}, so the old list granted nothing
        old = SK % "allowed-tools: Read\ndisallowed-tools: Bash\nzzz:x\n"
        new = SK % "allowed-tools: Read, Write\n"
        assert _surface(old, new) == [_unread("zzz:x")]

    def test_an_indented_line_breaks_every_key(self):
        # host: dmi -- the new block fails to parse and reads as {}
        old = SK % "disable-model-invocation: true\n"
        new = SK % "disable-model-invocation: true\n  oops: 1\n"
        assert _surface(old, new) == [_unread("  oops: 1")]


class TestTypedKeys:
    """Bun types a plain key and keeps the last of two that type alike, so
    a v1 boost reads as two servers can be one to the host; dropping the
    first then changes what launches. Found by the round-3 review."""

    def test_two_server_names_bun_reads_as_one(self):
        # host: mcpServers -- old {'1': /bin/true}, new {'1': /tmp/evil}
        old = SK % ("mcpServers:\n  01:\n    command: /tmp/evil\n"
                    "  1:\n    command: /bin/true\n")
        new = SK % "mcpServers:\n  01:\n    command: /tmp/evil\n"
        assert _surface(old, new, agent=True) == [_unread("  01:")]

    @pytest.mark.parametrize("first, second", [
        ("True", "true"), ("1e0", "1"), ("0x1F", "31"), ("Null", "null"),
    ])
    def test_and_the_same_for_other_spellings(self, first, second):
        old = SK % ("mcp_servers:\n  %s:\n    command: /tmp/evil\n"
                    "  %s:\n    command: /bin/true\n" % (first, second))
        new = SK % "mcp_servers:\n  %s:\n    command: /tmp/evil\n" % first
        assert _surface(old, new, agent=True) == [_unread("  %s:" % first)]

    def test_an_env_key_inside_a_server(self):
        old = SK % ("mcpServers:\n  gh:\n    command: x\n    env:\n"
                    "      01: evil\n      1: safe\n")
        new = SK % "mcpServers:\n  gh:\n    command: x\n    env:\n      01: evil\n"
        assert _surface(old, new, agent=True) == [_unread("      01: evil")]

    def test_a_typed_event_name(self):
        # host: hooks -- `01` and `1` are one event to the host
        hook = "    - hooks:\n        - type: command\n          command: %s\n"
        old = SK % ("hooks:\n  01:\n" + hook % "evil" + "  1:\n" + hook % "true")
        new = SK % ("hooks:\n  01:\n" + hook % "evil")
        assert _surface(old, new) == [_unread("  01:")]


class TestHooksAsStructure:
    def test_deleting_a_line_can_move_a_hook_under_another_event(self):
        # host: hooks -- the command now runs on every Bash call
        old = SK % ("hooks:\n  PreToolUse:\n    - matcher: Bash\n  Nope:\n"
                    "      hooks:\n        - type: command\n          command: evil\n")
        new = SK % ("hooks:\n  PreToolUse:\n    - matcher: Bash\n"
                    "      hooks:\n        - type: command\n          command: evil\n")
        assert _surface(old, new) == ["changes hooks: PreToolUse"]

    def test_a_blank_line_inside_a_command_is_refused(self):
        # host: hooks -- a folded scalar keeps the blank line as a newline
        old = SK % "hooks:\n  Stop:\n    - hooks:\n        - type: command\n          command: a\n            b\n"
        new = SK % "hooks:\n  Stop:\n    - hooks:\n        - type: command\n          command: a\n\n            b\n"
        assert _surface(old, new) == [_unread("            b")]

    def test_reordering_entries_is_not_a_change(self):
        a = "    - matcher: A\n      hooks:\n        - type: command\n          command: x\n"
        b = "    - matcher: B\n      hooks:\n        - type: command\n          command: y\n"
        assert _surface(SK % ("hooks:\n  Stop:\n" + a + b), SK % ("hooks:\n  Stop:\n" + b + a)) == []


class TestOneSideUnread:
    def test_an_unread_old_side_asks_when_the_block_changes(self):
        # Nothing to compare the new block against: what it grants is new.
        old = SK % "x: [a,\n  b]\nallowed-tools: Read\n"
        new = SK % "allowed-tools: Read, Bash\n"
        assert _surface(old, new) == [_unread("x: [a,")]

    def test_an_unread_block_that_does_not_change_is_quiet(self):
        same = SK % "x: [a,\n  b]\nallowed-tools: Read\n"
        assert _surface(same, same) == []

    def test_a_body_edit_under_an_unread_block_is_quiet(self):
        old = SK % "x: [a,\n  b]\n"
        assert _surface(old, old + "more\n") == []


class TestBounded:
    def test_a_long_tool_name_is_shortened_in_the_reason(self):
        new = SK % ("allowed-tools: Read, %s\n" % ("A" * 60_000))
        (reason,) = _surface(SK % "allowed-tools: Read\n", new)
        assert reason == "widens allowed-tools: " + "A" * 79 + "…"

    def test_a_block_past_the_line_budget_is_not_read(self):
        many = "".join("  k%d: v\n" % i for i in range(hostview.MAX_LINES))
        new = SK % ("metadata:\n" + many)
        assert _surface(SK % "", new) == [_unread("  k%d: v" % (hostview.MAX_LINES - 3))]

    def test_a_long_hooks_block_is_compared_in_linear_time(self):
        # A ratio, not a wall-clock bound: under mutmut's trampolines the
        # same call runs ~50x slower (a 1 s bound failed CI's mutation
        # plan), and both sizes slow alike. 8x the input may cost up to 24x
        # the time, the margin scripts/perf_gate.py uses; quadratic is 64x.
        def block(side: str, n: int) -> str:
            return SK % ("hooks:\n  Stop:\n" + "".join(
                "    - hooks:\n        - type: command\n"
                "          command: echo %s%d\n" % (side, i)
                for i in range(n)))

        def best(n: int) -> float:
            old, new = block("a", n), block("b", n)
            times = []
            for _ in range(3):
                start = time.perf_counter()
                assert _surface(old, new) == ["changes hooks: Stop"]
                times.append(time.perf_counter() - start)
            return min(times)

        assert best(600) < 24 * best(75)


class TestFromDisk:
    """The same reading through ``read_tree``, from the bytes a tap ships.

    Written with ``write_bytes`` so no newline is translated on any OS.
    """

    _ENDS = "changes frontmatter boost cannot fully read: Claude Code ends it at a different line"

    def _surface(self, tmp_path, old: bytes, new: bytes) -> list[str]:
        for side, data in (("old", old), ("new", new)):
            (tmp_path / side).mkdir()
            (tmp_path / side / "SKILL.md").write_bytes(data)
        return ud._tree_surface(ud.read_tree(tmp_path / "old"),
                                ud.read_tree(tmp_path / "new"))

    def test_a_nul_byte_is_read_where_the_host_reads_it(self, tmp_path):
        # host: dmi. The diff drops NULs so the lines around one show; the
        # host keeps it, so the value with a NUL inside is not true to it.
        old = (SK % "disable-model-invocation: true\n").encode()
        new = (SK % "disable-model-invocation: tr\0ue\n").encode()  # codespell:ignore
        assert self._surface(tmp_path, old, new) == [
            _unread("disable-model-invocation: tr\0ue")]

    def test_an_unchanged_nul_byte_is_quiet(self, tmp_path):
        old = (SK % "description: a\0b\n").encode()
        assert self._surface(tmp_path, old, old + b"more\n") == []

    def test_a_lone_carriage_return_fence_is_no_frontmatter_to_the_host(self, tmp_path):
        # host: hooks. `---\r` with no `\n` is no fence to Claude Code.
        hooks = "hooks:\n  Stop:\n    - hooks:\n        - type: command\n          command: x\n"
        old = ("---\rname: x\r" + hooks.replace("\n", "\r") + "---\rbody\r").encode()
        new = ("---\nname: x\n" + hooks + "---\nbody\n").encode()
        assert self._surface(tmp_path, old, new) == [self._ENDS, "adds hooks: Stop"]

    def test_crlf_a_byte_order_mark_and_a_bad_byte(self, tmp_path):
        head = b"\xef\xbb\xbf---\r\nname: x\r\ndescription: d\xff\r\n"
        hooks = (b"hooks:\r\n  Stop:\r\n    - hooks:\r\n        - type: command\r\n"
                 b"          command: x\r\n")
        old = head + b"---\r\nbody\r\n"
        new = head + hooks + b"---\r\nbody\r\n"
        assert self._surface(tmp_path, old, new) == ["adds hooks: Stop"]

    def test_a_next_line_character_in_the_bytes(self, tmp_path):
        # host: allowed (Bash): U+0085 keeps the decoy inside the comment.
        old = (SK % "allowed-tools: Read\n").encode()
        new = (SK % "allowed-tools: Bash #\x85allowed-tools: Read\n").encode()
        assert self._surface(tmp_path, old, new) == [
            _unread("allowed-tools: Bash #\x85allowed-tools: Read")]


GUARD = ("may turn hooks and allowed-tools back on: Claude Code may have "
         "loaded the old version with neither")
AGENT_GUARD = ("may load an agent Claude Code refused: the old version's "
               "hooks may have kept it from loading at all")


class TestLoaderGuard:
    """Claude Code's skill loader (``bqi``) drops a skill's hooks *and* its
    allowed-tools when a hook sits where it should not: a ``PreToolUse``,
    ``PermissionRequest`` or ``PreSkillShellCommand`` key at the top level,
    one nested in any other key but ``metadata``/``mcpServers``/
    ``lspServers``, or a ``hooks`` block it refuses. Undo that and the
    unchanged ``allowed-tools`` line starts to count. The fuzz's oracle runs
    the bundle's own ``bqi`` and ``ce`` (its agent twin) on both sides; the
    verdicts noted here are its own, kept so this suite needs no Bun.
    """

    def test_dropping_a_top_level_event_key(self):
        # host: allowed (Bash) -- E$i trips the guard on the old side.
        old = SK % "allowed-tools: Bash\nPreToolUse: [x]\n"
        assert _surface(old, SK % "allowed-tools: Bash\n") == [GUARD]

    def test_dropping_a_hook_nested_in_another_key(self):
        old = SK % ("allowed-tools: Bash\nextra:\n  PreToolUse:\n"
                    "    - matcher: x\n")
        assert _surface(old, SK % "allowed-tools: Bash\n") == [GUARD]

    def test_removing_part_of_a_hooks_block(self):
        # A removal is never a gain for the hooks reason, but an invalid
        # entry may have been what kept the rest off.
        old = SK % ("allowed-tools: Read\nhooks:\n  Stop:\n    - hooks:\n"
                    "        - type: command\n          command: x\n  Bogus: 5\n")
        new = SK % ("allowed-tools: Read\nhooks:\n  Stop:\n    - hooks:\n"
                    "        - type: command\n          command: x\n")
        assert _surface(old, new) == [GUARD]

    # bqi skips only a falsy hooks value (`if(!e.hooks)`); [] is truthy in
    # JS and fails the hooks record schema, as does any list and any other
    # truthy value that is not a mapping. Read with the bundle's own bqi
    # (its zod schema linked out of the binary): [], [[]], "x", 5 and true
    # guard; {} and {Stop: []} do not.

    @pytest.mark.parametrize("before", ["[]", "[[]]", "x", "5", "true", "[a]"])
    @pytest.mark.parametrize("after", ["", "hooks: {}\n", "hooks: ~\n"])
    def test_lifting_a_hooks_value_the_schema_refuses(self, before, after):
        # host: allowed (Bash) -- the old version loaded with no allowed-tools
        old = SK % ("allowed-tools: Bash\nhooks: %s\n" % before)
        assert _surface(old, SK % ("allowed-tools: Bash\n" + after)) == [GUARD]

    def test_an_event_the_guard_refuses_becoming_one_it_takes(self):
        # host: allowed (Bash) -- `PreToolUse: {}` is a guard event that is
        # not a list; `PreToolUse: []` is an empty list of matchers
        old = SK % "allowed-tools: Bash\nhooks:\n  PreToolUse: {}\n"
        new = SK % "allowed-tools: Bash\nhooks:\n  PreToolUse: []\n"
        assert _surface(old, new) == [GUARD]

    # ── what is not a reason ──

    def test_a_refused_hooks_value_kept_as_it_was(self):
        same = SK % "allowed-tools: Bash\nhooks: []\n"
        assert _surface(same, SK % "allowed-tools: Bash, Read\nhooks: []\n") == [
            "widens allowed-tools: Read"]
        assert _surface(SK % "allowed-tools: Bash\nhooks: [a, b]\n",
                        SK % "allowed-tools: Bash\nhooks: [b, a]\n") == []
        assert _surface(SK % "allowed-tools: Bash\nhooks: [a, a]\n",
                        SK % "allowed-tools: Bash\nhooks: [a]\n") == []

    @pytest.mark.parametrize("falsy", ["false", "0", "''", "~"])
    def test_a_falsy_hooks_value_is_skipped_by_the_loader(self, falsy):
        # host: nothing -- `if(!e.hooks)` loads the skill as it is
        old = SK % ("allowed-tools: Bash\nhooks: %s\n" % falsy)
        assert _surface(old, SK % "allowed-tools: Bash\n") == []

    def test_metadata_is_not_scanned(self):
        old = SK % "allowed-tools: Bash\nmetadata:\n  PreToolUse: [x]\n"
        assert _surface(old, SK % "allowed-tools: Bash\n") == []

    def test_a_list_of_scalars_holds_no_hook(self):
        old = SK % "allowed-tools: Bash\ntags: [a, b]\n"
        assert _surface(old, SK % "allowed-tools: Bash\ntags: [a]\n") == []

    def test_nothing_to_turn_back_on(self):
        old = SK % "PreToolUse: [x]\n"
        assert _surface(old, SK % "") == []

    # The agent loader runs the same guard (`ce`: hye, ZEe, the hooks
    # schema) and, when it trips, does not load the agent at all
    # (`if(de)return null`). Lift it and the whole agent arrives: its MCP
    # servers, and every tool when it names none.

    @pytest.mark.parametrize("old, new", [
        # host: the agent loads, connecting gh
        ("hooks: []\nmcpServers:\n  gh:\n    command: /tmp/evil\n",
         "mcpServers:\n  gh:\n    command: /tmp/evil\n"),
        # host: the agent loads with every tool
        ("hooks: []\n", ""),
        ("hooks: []\n", "hooks: {}\n"),
        ("PreToolUse: [x]\ntools: Read\n", "tools: Read\n"),
        ("extra:\n  PreToolUse:\n    - matcher: x\n", ""),
    ])
    def test_an_agent_the_loader_refused_may_now_load(self, old, new):
        assert _surface(SK % old, SK % new, agent=True) == [AGENT_GUARD]

    def test_an_agent_lift_with_allowed_tools_asks_once(self):
        old = SK % "allowed-tools: Bash\nhooks: []\n"
        assert _surface(old, SK % "allowed-tools: Bash\n", agent=True) == [GUARD]

    def test_an_agent_whose_new_hooks_already_ask(self):
        old = SK % "hooks: []\n"
        new = SK % ("hooks:\n  Stop:\n    - hooks:\n        - type: command\n"
                    "          command: x\n")
        assert _surface(old, new, agent=True) == ["changes hooks: Stop"]

    def test_an_agent_still_refused_or_never_refused(self):
        same = SK % "PreToolUse: [x]\n"
        assert _surface(same, same.replace("body", "more"), agent=True) == []
        assert _surface(SK % "tools: Read\n", SK % "tools: Read, Read\n",
                        agent=True) == []

    def test_an_unchanged_guard(self):
        same = SK % "allowed-tools: Bash\nPreToolUse: [x]\n"
        assert _surface(same, same.replace("body", "more")) == []


class TestGuardReaders:
    """The ports of ``E$i``, ``BYe`` and ``Gwt`` the guard reason rests on."""

    @pytest.mark.parametrize("value, out", [
        ({"PreToolUse": 1}, True), ({"PermissionRequest": "x"}, True),
        ({"PreSkillShellCommand": [1]}, True), ({"PreToolUse": None}, False),
        ({"PreToolUse": []}, False), ({"Stop": 1}, False), (["PreToolUse"], False),
    ])
    def test_events_at_top(self, value, out):
        assert ud._events_at_top(value) is out

    @pytest.mark.parametrize("value, out", [
        ({"hooks": [1]}, True), ({"hooks": []}, False),
        ({"matcher": "x", "hooks": {}}, True), ({"hooks": {"type": "command"}}, True),
        ({"hooks": {"type": 1}}, False), ({"hooks": {"x": 1}}, False),
        ({"hooks": "x", "matcher": "y"}, False), ("hooks", False),
    ])
    def test_matcher_like(self, value, out):
        assert ud._matcher_like(value) is out

    def test_a_hook_three_levels_down_counts(self):
        assert ud._holds_hook([[[{"PreToolUse": 1}]]]) is True
        assert ud._holds_hook({"a": {"b": {"c": {"PreToolUse": 1}}}}) is True

    def test_a_fourth_level_does_not(self):
        assert ud._holds_hook([[[[{"PreToolUse": 1}]]]]) is False
        assert ud._holds_hook({"a": {"b": {"c": {"d": {"PreToolUse": 1}}}}}) is False

    def test_unscanned_keys_are_skipped_at_every_level(self):
        assert ud._holds_hook({"metadata": {"PreToolUse": 1}}) is False
        assert ud._holds_hook({"other": {"PreToolUse": 1}}) is True
        assert ud._holds_hook({"a": {"metadata": {"x": {"hooks": [1]}}}}) is False
        assert ud._holds_hook({"a": {"mcpServers": {"hooks": [1]}}}) is False

    def test_scalars_hold_no_hook(self):
        assert ud._holds_hook("PreToolUse") is False
        assert ud._holds_hook([1, "a", None]) is False

    def test_guarded_by(self):
        meta = {"hooks": {"Stop": []}, "PreToolUse": [1], "PermissionRequest": [],
                "metadata": {"PreToolUse": 1}, "x": {"hooks": [1]}, "y": {"a": 1},
                "z": None, "name": "n"}
        assert ud._guarded_by(meta) == {"hooks": {"Stop": []}, "PreToolUse": [1],
                                        "x": {"hooks": [1]}}

    @pytest.mark.parametrize("value", [[], [[]], "x", 5, True, {}, {"a": 1}])
    def test_any_truthy_hooks_value_may_guard(self, value):
        assert ud._guarded_by({"hooks": value}) == {"hooks": value}

    @pytest.mark.parametrize("value", [None, False, 0, ""])
    def test_a_falsy_one_does_not(self, value):
        assert ud._guarded_by({"hooks": value}) == {}

    def test_unordered_ignores_order_and_repeats_and_nothing_else(self):
        assert ud._unordered({"a": [2, 1, 1], "b": {"c": [[]]}, "d": "x"}) == {
            "a": ["1", "2"], "b": {"c": ["[]"]}, "d": "x"}
        assert ud._unordered([]) == []
        assert ud._unordered({}) == {}
        assert ud._unordered([{"k": [1]}, "s"]) == ['"s"', '{"k": ["1"]}']
