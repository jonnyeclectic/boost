# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: frontmatter as Claude Code reads it, and the plain subset.

The values asserted for a plain block are what Bun's YAML gives the same
text (Claude Code 2.1.337's parser); the value readers are pinned against
the bundle's own ``Msr``/``Ie``, ``Q``, ``Bf`` and ``ibi``. The
differential fuzz (``tests/fuzz/diff_update_gate.py``) checks both against
the real bundle; these keep each rule falsifiable without it.
"""
from __future__ import annotations

import pytest

from boost_cli.core import hostview as hv

SEPS = ["\u2028", "\u2029", "\x85", "\x1c", "\x1d", "\x1e", "\x0b", "\x0c"]


def _read(block: str):
    return hv.read_plain(block)


def _refused(block: str) -> str | None:
    """The line named for a block outside the subset (None if inside)."""
    assert hv.plain_block(block) is (hv.unplain_line(block) is None)
    return hv.unplain_line(block)


class TestHostBlock:
    def test_the_block_between_the_fences(self):
        assert hv.host_block("---\nname: x\n---\nbody\n") == "name: x\n"

    def test_one_byte_order_mark_is_dropped(self):
        assert hv.host_block("\ufeff---\nname: x\n---\n") == "name: x\n"

    def test_a_second_one_hides_the_fence(self):
        assert hv.host_block("\ufeff\ufeff---\nname: x\n---\n") is None

    def test_no_closing_dashes_is_no_block(self):
        assert hv.host_block("---\nname: x\n") is None

    def test_the_guard_looks_past_the_opening_fence(self):
        # `indexOf("---", 3)`: the opening run itself does not count.
        assert hv.host_block("----\nname: x\n") is None
        assert hv.host_block("---\n---\n") == ""

    def test_it_must_open_the_file(self):
        assert hv.host_block("\n---\nname: x\n---\n") is None

    def test_it_ends_at_the_first_dashes_even_mid_line(self):
        assert hv.host_block("---\nname: a---b\n---\n") == "name: a"

    def test_js_space_pads_the_opening_fence(self):
        assert hv.host_block("--- \u3000\r\nname: x\n---\n") == "name: x\n"

    def test_crlf_lines_keep_their_carriage_returns(self):
        assert hv.host_block("---\r\nname: x\r\n---\r\n") == "name: x\r\n"

    def test_a_python_only_space_is_no_padding(self):
        assert hv.host_block("---\x1c\nname: x\n---\n") is None

    def test_a_long_run_with_no_close_is_quick(self):
        assert hv.host_block("---" + "\n" * 200_000) is None



class TestHostCut:
    """The block and the body as Claude Code 2.1.337 keeps them (``Dd``):
    the body starts after the closing ``---`` and the JS blanks ``efs``
    takes after it, so it can start mid-line. Each row was checked against
    ``efs`` and ``Dd`` cut out of the binary."""

    @pytest.mark.parametrize("text, block, body", [
        ("---\nname: x\n---\nbody\n", "name: x\n", "body\n"),
        ("---\nname: x\n---!`id`\n", "name: x\n", "!`id`\n"),
        ("---\n---!`id`\n", "", "!`id`\n"),
        ("---\nd: a ---!`id`\n---\nB\n", "d: a ", "!`id`\n---\nB\n"),
        ("---\nname: x\n---  \n\n  body", "name: x\n", "body"),
        ("---\nname: x\n--- \u3000\ufeff!`id`", "name: x\n", "!`id`"),
        ("---\nname: x\n---\x1cbody", "name: x\n", "\x1cbody"),
        ("\ufeff---\nname: x\n---\nbody", "name: x\n", "body"),
        ("---\r\nname: x\r\n---\r\nbody", "name: x\r\n", "body"),
        ("---\nname: x\n---a!`id`\n", "name: x\n", "a!`id`\n"),
        ("---\nname: x\n----!`id`\n", "name: x\n", "-!`id`\n"),
        ("---  \n \nname: x\n---\n", "name: x\n", ""),
        ("---\n\n  name: x\n---\n", "  name: x\n", ""),
        ("---\u2028\nname: x\n---\n", "name: x\n", ""),
        ("---\nname: a---b\n---\n", "name: a", "b\n---\n"),
    ])
    def test_the_block_and_the_body(self, text, block, body):
        assert hv.host_cut(text) == (block, body)
        assert hv.host_block(text) == block

    @pytest.mark.parametrize("text", [
        "---\nname: x\n",                     # never closed
        "x\n---\n---\n",                      # not at the start
        "x---\nname: x\n---\n",
        "---\u2028name: u\u2028---\u2028b",   # no line feed after `---`
        "\ufeff\ufeff---\nx\n---\n",          # one BOM is dropped, not two
        "--- x\n---\n",
        "---\nabc\n",
        "---\x1c\nname: x\n---\n",            # \x1c is no JS whitespace
        "----\nx\n---\n",
        "---\n\n\n",
    ])
    def test_no_cut(self, text):
        assert hv.host_cut(text) is None
        assert hv.host_block(text) is None


class TestCharacters:
    @pytest.mark.parametrize("sep", SEPS)
    def test_a_line_separator_only_python_splits_on(self, sep):
        block = "name: x #%sshell: bash\n" % sep
        assert _refused(block) == "name: x #%sshell: bash" % sep

    @pytest.mark.parametrize("ch", ["\t", "\xa0", "\u3000", "\ufeff", "\u200b",
                                    "\u202e", "\u2066", "\x00", "\x7f", "\x9f",
                                    "\ue000", "\u0378"])
    def test_a_character_outside_the_subset(self, ch):
        assert _refused("name: x\ndescription: a%sb\n" % ch) == "description: a%sb" % ch

    @pytest.mark.parametrize("ch", ["é", "日", "€", "—", "\u0301", "٣", "~"])
    def test_printable_text_is_in_it(self, ch):
        assert _read("description: a%sb\n" % ch) == {"description": "a%sb" % ch}

    def test_crlf_line_ends(self):
        assert _read("name: x\r\nshell: bash\r\n") == {"name": "x", "shell": "bash"}

    def test_a_lone_carriage_return_names_its_line(self):
        assert _refused("name: x\nshell: bash\rzsh\nk: v\n") == "shell: bash\rzsh"

    def test_a_lone_carriage_return_on_the_last_line(self):
        assert _refused("name: x\nshell: bash\r") == "shell: bash\r"


class TestBudget:
    def test_exactly_the_line_budget(self):
        block = "".join("k%d: v\n" % i for i in range(hv.MAX_LINES))
        assert hv.plain_block(block)

    def test_one_line_past_it(self):
        block = "".join("k%d: v\n" % i for i in range(hv.MAX_LINES + 1))
        assert _refused(block) == "k%d: v" % hv.MAX_LINES

    def test_without_a_final_newline(self):
        block = "".join("k%d: v\n" % i for i in range(hv.MAX_LINES)) + "z: v"
        assert _refused(block) == "z: v"

    def test_exactly_the_character_budget(self):
        block = "d: " + "x" * (hv.MAX_CHARS - 4) + "\n"
        assert len(block) == hv.MAX_CHARS
        assert hv.plain_block(block)

    def test_one_character_past_it_names_the_line_it_ends_in(self):
        block = "a: b\nd: " + "x" * (hv.MAX_CHARS - 13) + "\nz: v\n"
        assert len(block) == hv.MAX_CHARS + 1
        assert _refused(block) == "z: v"


class TestKeys:
    def test_plain_and_quoted_keys(self):
        assert _read("a.b-c_1: 1\n\"x y\": 2\n'it''s': 3\nünï: 4\n") == {
            "a.b-c_1": 1, "x y": 2, "it's": 3, "ünï": 4}

    def test_a_single_quoted_backslash_is_kept(self):
        assert _read("'a\\b': 1\n") == {"a\\b": 1}

    @pytest.mark.parametrize("line", [
        '"a\\x2db": 1', "  name: x", "? x", "<<: {a: b}", '"<<": {a: b}',
        "&a k: v", "!!str k: v", "name: x: y", "- a", "stray words",
        "-k: v", "k : v", "k:v", "[a]: 1", "%YAML 1.2", "...",
    ])
    def test_a_line_that_is_not_a_plain_key(self, line):
        assert _refused("name: demo\n%s\n" % line if not line.startswith("name")
                        else line + "\n") == line

    def test_a_key_twice(self):
        assert _refused("shell: bash\nname: x\nshell: zsh\n") == "shell: zsh"

    def test_a_quoted_key_the_same_as_a_plain_one(self):
        assert _refused("shell: bash\n'shell': zsh\n") == "'shell': zsh"

    # Bun types a plain key as it types a value: `01` and `+1` are the key
    # "1", `True` is "true", `1e3` is "1000", `0x1F` is "31", `~` is "null".
    # Duplicates then resolve last-wins, so a block that reads as two keys
    # here may be one key to the host (9,733 spellings probed against
    # Bun 1.4.5: every key it gives back changed matches this rule).
    @pytest.mark.parametrize("key", [
        "01", "1", "0", "True", "true", "TRUE", "Null", "null", "NULL",
        "False", "false", "FALSE", "1e0", "1e3", "1E3", "0x1F", "0o17",
        "1.0", "1.", "9007199254740993",
    ])
    def test_a_plain_key_bun_would_type_is_refused(self, key):
        assert _refused("name: x\n%s: v\n" % key) == "%s: v" % key
        assert _refused("hooks:\n  %s: []\n" % key) == "  %s: []" % key
        assert _refused("tools:\n  - %s: v\n" % key) == "  - %s: v" % key
        assert _refused("tools: {%s: v}\n" % key) == "tools: {%s: v}" % key

    @pytest.mark.parametrize("key", ["1password", "2fa", "2001-12-14", "1_000"])
    def test_so_is_one_that_only_opens_like_a_number(self, key):
        # Bun keeps these as text; refusing them costs a prompt, not a miss.
        assert _refused("name: x\n%s: v\n" % key) == "%s: v" % key
        assert _refused("tools: {%s: v}\n" % key) == "tools: {%s: v}" % key

    @pytest.mark.parametrize("key", ["~", ".inf", "-.Inf", ".NaN", "+1", "-1", ".5"])
    def test_and_one_only_a_flow_mapping_can_spell(self, key):
        assert _refused("tools: {%s: v}\n" % key) == "tools: {%s: v}" % key
        assert _refused("metadata: {a: 1, %s: v}\n" % key) == (
            "metadata: {a: 1, %s: v}" % key)

    @pytest.mark.parametrize("key", ["yes", "on", "y", "tRuE", "nULL", "Infinity", "a1", "x.5"])
    def test_a_plain_key_bun_keeps_as_text(self, key):
        assert _read("%s: v\nhooks:\n  %s: []\ntools: {%s: v}\n" % (key, key, key)) == {
            key: "v", "hooks": {key: []}, "tools": {key: "v"}}

    def test_a_quoted_key_is_text_however_it_reads(self):
        assert _read("\"01\": a\n'True': b\nhooks: {'1e3': [], \"~\": []}\n") == {
            "01": "a", "True": "b", "hooks": {"1e3": [], "~": []}}

    def test_comments_and_blank_lines(self):
        assert _read("# head\n\nname: x\n   \n  # indented\nshell: bash # c\n") == {
            "name": "x", "shell": "bash"}

    def test_an_empty_block(self):
        assert _read("") == {}


class TestScalars:
    @pytest.mark.parametrize("text, value", [
        ("~", None), ("null", None), ("Null", None), ("NULL", None), ("", None),
        ("true", True), ("True", True), ("TRUE", True),
        ("false", False), ("False", False), ("FALSE", False),
        ("tRuE", "tRuE"), ("nULL", "nULL"), ("yes", "yes"), ("on", "on"),
        ("0", 0), ("-7", -7), ("123456789012345", 123456789012345),
        ("bash # note", "bash"), ("bash#x", "bash#x"), ("a b  ", "a b"),
        ("'a''b'", "a'b"), ('"a b"', "a b"), ("'#x'", "#x"),
        ('"x" # c', "x"), ("#x", None), ("-x", "-x"), ("a-", "a-"), ("Bash(*)", "Bash(*)"),
    ])
    def test_a_gated_value(self, text, value):
        meta = _read("shell: %s\n" % text if text else "shell:\n")
        assert meta == {"shell": value}
        assert type(meta["shell"]) is type(value)

    @pytest.mark.parametrize("text", [
        "01", "+1", "1.0", "1.", ".5", "1e3", "0x1", "0o7", "-01",
        "1234567890123456", ".inf", "-.Inf", ".NaN",
    ])
    def test_a_number_bun_reads_otherwise_is_refused_on_a_gated_key(self, text):
        assert _refused("shell: %s\n" % text) == "shell: %s" % text

    @pytest.mark.parametrize("text", ["01", "1.0", ".inf", "0x1"])
    def test_and_kept_as_text_on_another(self, text):
        assert _read("version: %s\n" % text) == {"version": text}

    @pytest.mark.parametrize("text", [
        "@x", "`x`", "%x", "!x", "&a x", "*a", "|", ">", "- x", "? x", ": x",
        ", x", "a: b", "a:", '"a\\nb"', '"x" y', "'x' y", "'open",
        '"open', "]", "}",
    ])
    def test_a_value_outside_the_subset(self, text):
        assert _refused("shell: %s\n" % text) == "shell: %s" % text

    def test_a_block_scalar_on_another_key(self):
        assert _read("description: |\n  a\n\n  b\nshell: bash\n") == {
            "description": None, "shell": "bash"}

    def test_a_block_scalar_with_a_header(self):
        assert _read("description: >- # c\n  a\n# done\nshell: bash\n") == {
            "description": None, "shell": "bash"}

    @pytest.mark.parametrize("body, line", [
        ("description: |\n  a\n   b\n c\n", " c"),
        ("description: |\nx\n", "x"),
        ("description: |\n  a\n  # c\n b\n", " b"),
        ("description: |x\n  a\n", "description: |x"),
        ("description: |\n \n  a\n", "description: |"),
        ("description: |\n- x\n", "- x"),
    ])
    def test_a_block_scalar_that_does_not_end_cleanly(self, body, line):
        assert _refused(body) == line

    def test_a_folded_plain_value_on_another_key(self):
        assert _read("description: a\n  b\n\n  c\nshell: bash\n") == {
            "description": None, "shell": "bash"}

    @pytest.mark.parametrize("body, line", [
        ("shell: a\n  b\n", "  b"),
        ("description: a # c\n  b\n", "  b"),
        ("description: 'a'\n  b\n", "  b"),
        ("description: [a]\n  b\n", "  b"),
        ("description: a\n  b: c\n", "  b: c"),
        ("description: a\n  - b\n", "  - b"),
        ("description: a\n  #c\n  d\n", "  d"),
        ("description: a\n  `b`\n", "  `b`"),
        ("description: a\n  b #c\n", "  b #c"),
        ("description: a\n  b:\n", "  b:"),
    ])
    def test_a_continuation_outside_the_subset(self, body, line):
        assert _refused(body) == line

    def test_a_quoted_value_that_runs_on(self):
        assert _read("description: 'a\n  b'\nshell: bash\n") == {
            "description": None, "shell": "bash"}

    def test_over_several_lines_with_a_doubled_quote(self):
        assert _read("description: 'a\n  b\n\n  it''s'\nshell: bash\n") == {
            "description": None, "shell": "bash"}

    @pytest.mark.parametrize("body, line", [
        ("shell: 'a\n  b'\n", "shell: 'a"),
        ("description: 'a\n  b' c\n", "  b' c"),
        ("description: 'a\n  b'\n  c\n", "  c"),
        ("description: 'a\nb'\n", "description: 'a"),
        ("description: \"a\n  \\b\"\n", "  \\b\""),
        ("description: 'a\n  b\n", "description: 'a"),
        ("description: \"a\\\n  b\"\n", "description: \"a\\"),
        ("description: 'a\n- b'\n", "- b'"),
    ])
    def test_a_run_on_quote_outside_the_subset(self, body, line):
        assert _refused(body) == line


class TestFlow:
    @pytest.mark.parametrize("text, value", [
        ("[a, b]", ["a", "b"]), ("[a,b]", ["a", "b"]), ("[ ]", []), ("{}", {}),
        ("[a, [b, c]]", ["a", ["b", "c"]]), ("{a: 1, b: [x]}", {"a": 1, "b": ["x"]}),
        ("['a, b', \"c\"]", ["a, b", "c"]), ("[true, ~, 3]", [True, None, 3]),
        ("{'k': v}", {"k": "v"}), ("[a] # c", ["a"]), ("[Bash(a b)]", ["Bash(a b)"]),
    ])
    def test_a_one_line_collection(self, text, value):
        assert _read("tools: %s\n" % text) == {"tools": value}

    @pytest.mark.parametrize("text", [
        "[a,", "[a, ]", "[a,,b]", "[, a]", "[a] x", "{a}", "{a:1}", "{a: 1, a: 2}",
        "{[a]: 1}", "{a,b: 1}", "{<<: {x: 1}}", "['<<': 1]x", "[&a x]", "[*a]",
        "[a: b]", "[a b: c]", "['a, b]", "{'a: 1}", "[\"a\\\"]", "[1.0]", "[!x]", "[" * 18 + "]" * 18, "[a]]",
        '{"k":v}',
    ])
    def test_a_collection_outside_the_subset(self, text):
        assert _refused("tools: %s\n" % text) == "tools: %s" % text

    def test_seventeen_levels_deep_is_read(self):
        assert _read("tools: %s%s\n" % ("[" * 17, "]" * 17)) is not None

    def test_a_flow_list_over_two_lines(self):
        assert _refused("tools: [a,\n  b]\n") == "tools: [a,"


class TestBlockCollections:
    def test_a_hooks_block(self):
        block = ("hooks:\n  PreToolUse:\n    - matcher: Bash\n      hooks:\n"
                 "        - type: command\n          command: ./x.sh\n"
                 "  Stop:\n  - hooks: []\n")
        assert _read(block) == {"hooks": {
            "PreToolUse": [{"matcher": "Bash", "hooks": [
                {"type": "command", "command": "./x.sh"}]}],
            "Stop": [{"hooks": []}]}}

    def test_a_list_at_the_keys_own_indent(self):
        assert _read("tools:\n- Read\n- Bash\nshell: bash\n") == {
            "tools": ["Read", "Bash"], "shell": "bash"}

    def test_an_empty_item_and_a_nested_list(self):
        assert _read("tools:\n  -\n  - - a\n") is None
        assert _read("tools:\n  -\n  -\n    - a\n") == {"tools": [None, ["a"]]}

    def test_an_item_holding_a_mapping_over_lines(self):
        assert _read("s:\n  - a: 1\n    b: 2\n  - c: 3\n") == {
            "s": [{"a": 1, "b": 2}, {"c": 3}]}

    def test_a_nested_key_without_a_value(self):
        assert _read("hooks:\n  Stop:\n  Start: x\n") == {
            "hooks": {"Stop": None, "Start": "x"}}

    @pytest.mark.parametrize("body, line", [
        ("hooks:\n  a: 1\n    b: 2\n", "    b: 2"),
        ("hooks:\n    a: 1\n  b: 2\n", "  b: 2"),
        ("hooks:\n  a: 1\n  a: 2\n", "  a: 2"),
        ("hooks:\n  - a\n    b\n", "    b"),
        ("hooks:\n  - a\n  b: 1\n", "  b: 1"),
        ("hooks:\n  a: 1\n  - b\n", "  - b"),
        ("hooks:\n  a: |\n    x\n", "  a: |"),
        ("hooks:\n  a: 'x\n    y'\n", "  a: 'x"),
        ("hooks:\n  a b\n", "  a b"),
        ("hooks: x\n  y: 1\n", "  y: 1"),
        ("hooks:\n  - a: 1\n   b: 2\n", "   b: 2"),
        ("hooks:\n  a:\n      b: 1\n    c: 2\n", "    c: 2"),
        ("meta:\n  - |\n    x\n", "  - |"),
        ("meta:\n  - 'x\n    y'\n", "  - 'x"),
        ("meta:\n  a: |\n    x\n", "  a: |"),
        ("meta:\n  a: 'x\n    y'\n", "  a: 'x"),
    ])
    def test_a_nested_line_outside_the_subset(self, body, line):
        assert _refused(body) == line


class TestTruthy:
    @pytest.mark.parametrize("value", [
        True, 1, 1.0, "1", "true", "TRUE", "tRuE", "yes", "Yes", "on", "ON",
        " on ", "true\u3000", "\ufeffyes", "\xa0on",
    ])
    def test_true(self, value):
        assert hv.truthy(value) is True

    @pytest.mark.parametrize("value", [
        False, None, 0, 2, 0.5, "", "0", "no", "off", "false", "y", "t",
        "\x85true", "true\x1c", "yes!", [True], ["true"], {"a": 1}, {},
    ])
    def test_false(self, value):
        assert hv.truthy(value) is False


class TestTokens:
    @pytest.mark.parametrize("items, out", [
        (["Read Bash"], ["Read", "Bash"]),
        (["Read,Bash"], ["Read", "Bash"]),
        (["Read, ,,Bash"], ["Read", "Bash"]),
        (["Bash(a, b) Read"], ["Bash(a, b)", "Read"]),
        (["Bash(a(b), c) x"], ["Bash(a(b)", "c)", "x"]),
        (["a)b c"], ["a)b", "c"]),
        (["Bash(git add"], ["Bash(git add"]),
        (["Read\tBash"], ["Read\tBash"]),
        (["Read\xa0Bash"], ["Read\xa0Bash"]),
        (["\u3000Read\u3000"], ["Read"]),
        (["\tRead"], ["Read"]),
        (["Read", "", "Bash Grep"], ["Read", "Bash", "Grep"]),
        (["  "], []),
        ([], []),
    ])
    def test_split(self, items, out):
        assert hv.tokens(items) == out


class TestToolList:
    @pytest.mark.parametrize("value, out", [
        (None, None), ("", []), (False, []), (0, []), (5, []), ({"a": 1}, []),
        (True, []), ([], []), ("Read Bash", ["Read", "Bash"]),
        (["Read", 1, None, ["x"], "Bash(a, b)"], ["Read", "Bash(a, b)"]),
        ("Read, *", ["*"]), (["*", "Read"], ["*"]), ("Read*", ["Read*"]),
    ])
    def test_read(self, value, out):
        assert hv.tool_list(value) == out


class TestShell:
    @pytest.mark.parametrize("value, out", [
        ("bash", "bash"), (" Bash ", "bash"), ("POWERSHELL", "powershell"),
        (["powershell"], "powershell"), ("zsh", None), (None, None),
        (True, None), ("bash,zsh", None), (["bash", "zsh"], None),
        ("\u3000bash", "bash"),
    ])
    def test_read(self, value, out):
        assert hv.shell(value) == out


class TestJsString:
    @pytest.mark.parametrize("value, out", [
        (True, "true"), (False, "false"), (None, "null"), (2.0, "2"),
        (2.5, "2.5"), (3, "3"), ("x", "x"), ([1, None, "a"], "1,,a"),
        ([[1, 2], 3], "1,2,3"), ({"a": 1}, "[object Object]"),
        ([{"a": 1}], "[object Object]"), ([], ""),
    ])
    def test_written(self, value, out):
        assert hv._js_string(value) == out
