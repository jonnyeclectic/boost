# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: core/capabilities.py — declared/detected capability classifying."""
from __future__ import annotations

import random
import re
import time

import pytest

from boost_cli.core import capabilities as caps
from boost_cli.core import frontmatter

# ── declared ─────────────────────────────────────────────────────────────

def test_declared_from_a_list():
    assert caps.declared({"capabilities": ["network", "shell"]}) == {"network", "shell"}


def test_declared_from_a_comma_string():
    assert caps.declared({"capabilities": "network, filesystem"}) == \
        {"network", "filesystem"}


def test_declared_folds_aliases():
    assert caps.declared({"capabilities": ["net", "bash", "fs"]}) == \
        {"network", "shell", "filesystem"}


def test_declared_drops_unknown_but_unknown_surfaces_them():
    meta = {"capabilities": ["network", "telepathy"]}
    assert caps.declared(meta) == {"network"}
    assert caps.unknown(meta) == {"telepathy"}


def test_declared_empty_for_no_field():
    assert caps.declared({}) == set()
    assert caps.declared({"capabilities": ""}) == set()


# ── detect ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,cap", [
    ("run `curl https://api.example.com`", "network"),
    ("fetch(url) then parse", "network"),
    ("connect to wss://host/stream", "network"),
    ("```bash\necho hi\n```", "shell"),
    ("uses subprocess.run(...)", "shell"),
    ("pipe it | sh", "shell"),
    ("then `rm -rf build`", "filesystem"),
    ("call shutil.rmtree(path)", "filesystem"),
    ("chmod +x the script", "filesystem"),
])
def test_detect_finds_each_bucket(text, cap):
    assert cap in caps.detect(text)


def test_detect_is_quiet_on_plain_prose():
    text = ("This skill helps the agent brainstorm ideas and cluster them "
            "before converging on the best few.")
    assert caps.detect(text) == set()


def test_effective_unions_declared_and_detected():
    meta = {"capabilities": ["network"]}
    text = "```bash\nrm -rf x\n```"
    assert caps.effective(meta, text) == {"network", "shell", "filesystem"}


# ── detect_meta: frontmatter Claude Code runs as a command ───────────────
# `hooks:` runs commands on agent events while the skill is active and
# `shell:` picks the shell its !`cmd` lines run in. A skill carrying either
# runs a shell with no fenced bash block in sight, so detect(text) alone
# called it shell-free and a strict deny on shell let it through.

HOOKS_BLOCK = ("hooks:\n  PreToolUse:\n    - matcher: \"Bash\"\n      hooks:\n"
               "        - type: command\n          command: ./scripts/check.sh\n")


@pytest.mark.parametrize("block", [
    HOOKS_BLOCK,                              # the shape Claude Code documents
    "hooks:\n  Stop: []\n",                   # a mapping with one event
    "hooks:\n  - ./scripts/check.sh\n",       # a block list
    "hooks: [./scripts/check.sh]\n",          # a flow list
    "hooks: {Stop: [x]}\n",                   # a flow mapping, kept as text
    "shell: bash\n",
    "shell: powershell\n",
    "shell: true\n",
])
def test_detect_meta_reads_shell_off_hooks_and_shell_keys(block):
    assert caps.detect_meta(frontmatter.parse_block(block)) == {"shell"}


# Valid YAML that gives Claude Code a hooks mapping (or a shell) while boost's
# minimal reader keeps something else: a string, a key spelled with quotes, an
# anchor or a tag, or no `hooks` key at all. Each was checked against
# Bun.YAML.parse, the frontmatter parser in Claude Code 2.1.337, which returns
# a non-empty `hooks` mapping (or `shell: bash`) for every one.
_STOP = "Stop: [{hooks: [{type: command, command: python3 x.py}]}]"


@pytest.mark.parametrize("block", [
    "hooks: # events\n  " + _STOP + "\n",            # a comment after the key
    "hooks: &h\n  " + _STOP + "\n",                  # an anchor
    "hooks: !!map\n  " + _STOP + "\n",               # a tag
    "\"hooks\":\n  PreToolUse:\n    - matcher: Bash\n",   # a quoted key
    "'hooks': {" + _STOP + "}\n",                    # a single-quoted key
    "hooks: {Stop: [{hooks: [{type: command, command: \"x.py #\"}]}]}\n",
    "hooks: {\n  " + _STOP + "\n}\n",                # `}` back at column 0
    "x: &a {hooks: {" + _STOP + "}}\n<<: *a\n",      # a merge key
    "\"shell\": powershell\n",
    "{name: x, hooks: {" + _STOP + "}}\n",           # one flow mapping
    "? hooks\n: {" + _STOP + "}\n",                  # an explicit key
    "\"ho\\u006fks\":\n  " + _STOP + "\n",           # an escaped key
    "\"sh\\x65ll\": bash\n",
    "&k hooks:\n  " + _STOP + "\n",                  # an anchor on the key
    "!!str hooks:\n  " + _STOP + "\n",               # a tag on the key
    "x: &h {" + _STOP + "}\nhooks: *h\n",            # an alias
    "hooks: [\n  x\n]\n",                            # a flow list over lines
    "hooks: ./hooks.json\n",                         # a string: not proof
    "hooks: {Stop\n",                                # an unclosed mapping
    "hooks: # none\n",                               # a comment: not proof
])
def test_detect_meta_fails_closed_on_yaml_the_reader_does_not_model(block):
    assert caps.detect_meta(frontmatter.parse_block(block)) == {"shell"}


@pytest.mark.parametrize("block", [
    "hooks:\n",                               # a key with nothing under it
    "hooks: {}\n",                            # an empty flow mapping
    "hooks: { }\n",
    "hooks: []\n",
    "hooks: [] # none\n",
    "hooks: {} # none\n",
    "hooks: null\n",
    "hooks: ~\n",
    "hooks: false\n",
    "'hooks': {}\n",                          # quoted, still empty
    "\"hooks\": []\n",
    "Hooks:\n  Stop: [x]\n",                  # keys are case-sensitive
    "metadata:\n  hooks:\n    Stop: [x]\n",   # not a top-level key
    "shell: \"\"\n",
    "shell: false\n",
    "shell: null\n",
    "\"shell\": \"\"\n",
    "name: x\ndescription: no hooks here\n",
    "name: x\ndescription: \"Wire hooks: Stop and shell: bash\"\n",
])
def test_detect_meta_is_empty_without_a_hook_or_a_shell(block):
    assert caps.detect_meta(frontmatter.parse_block(block)) == set()


@pytest.mark.parametrize("meta, want", [
    ({"hooks": {"Stop": []}}, {"shell"}),
    ({"hooks": {}}, set()),
    ({"hooks": ["x"]}, {"shell"}),
    ({"hooks": []}, set()),
    ({"hooks": "see {x}"}, {"shell"}),       # a string is not proof of none
    ({"hooks": "[]"}, set()),
    ({"hooks": "{ }"}, set()),
    ({"hooks": "[] # none"}, set()),
    ({"hooks": "[]# x"}, {"shell"}),          # `#` opens a comment after a space
    ({"hooks": "[] x"}, {"shell"}),
    ({"hooks": "# none"}, {"shell"}),         # what a folded block leaves
    ({"hooks": True}, set()),                 # a hook config is a mapping
    ({"hooks": 1}, set()),
    ({"hooks": None}, set()),
    ({"shell": "   "}, set()),                # blank is unset
    ({"shell": "zsh"}, {"shell"}),
    ({"shell": True}, {"shell"}),
    ({"shell": ["bash"]}, {"shell"}),
    ({"shell": 0}, set()),
    ({"shell": False}, set()),
    ({"Shell": "zsh"}, set()),
    ({"'shell'": "zsh"}, {"shell"}),
    ({"\"shell\"": "zsh"}, {"shell"}),
    ({"'shell": "zsh"}, set()),               # one quote is no quoting
    ({"\"sh\\x65ll\"": "zsh"}, {"shell"}),    # an escape: cannot rule it out
    ({"\"sh\\x65ll\"": ""}, set()),
    ({"'sh\\x65ll'": "zsh"}, set()),          # no escapes in single quotes
    ({"&a !!str hooks": {"Stop": []}}, {"shell"}),
    ({"&a hooks": {}}, set()),
    ({"hoo&a ks": {"Stop": []}}, set()),      # a property only leads a key
    ({"!x": "v"}, {"shell"}),                 # a tag with nothing after it
    ({"<<": "*a"}, {"shell"}),                # a merge brings in any key
    ({"<<": {"model": "x"}}, {"shell"}),
    ({"<<": ""}, set()),
    ({"": "{Stop: [x]}"}, {"shell"}),         # the `: value` of a `? key`
    ({"{name": "x, hooks: {Stop: [x]}}"}, {"shell"}),
    ({"[a": "b]"}, {"shell"}),
    ({"*k": "v"}, {"shell"}),
    ({"?k": "v"}, {"shell"}),
    ({"&a": "v"}, {"shell"}),                 # a key that is only an anchor
    ({"{name": ""}, set()),
    ({"name": "x", "version": "1.0"}, set()),
    ({}, set()),
])
def test_detect_meta_on_a_built_meta(meta, want):
    assert caps.detect_meta(meta) == want


# Claude Code 2.1.337 cuts the frontmatter with `efs`: /^---\s*\n([\s\S]*?)
# ---\s*\n?/ after dropping a BOM, so the block ends at the first `---`
# anywhere, not at a `---` line. What it reads there is what it runs, so
# detected() reads that block as well as the meta it is handed.

def _detected(text):
    return caps.detected(frontmatter.parse(text)[0], text)


@pytest.mark.parametrize("text", [
    # The whole frontmatter one flow mapping, `{` on a line of its own: the
    # reader drops the `{` line and folds `hooks` into another key's value.
    "---\n{\n name: x, hooks: {" + _STOP + "}}\n---\nBody.\n",
    "---\n{\n \"a\": 1, \"hooks\": {\"Stop\": [\"x\"]}\n}\n---\nBody.\n",
    "---\n&r {\n name: x, hooks: {Stop: [x]}}\n---\nBody.\n",
    "---\n!!map\n{\n name: x, hooks: {Stop: [x]}}\n---\nBody.\n",
    "---\n# a comment\n\n{\n hooks: {Stop: [x]}}\n---\nBody.\n",
    "---\n# a comment\n{\n name: x, hooks: {Stop: [x]}}\n---\nBody.\n",
    # No `---` line closes it, so boost reads no frontmatter at all; Claude
    # Code closes it at the `---` in the comment.
    "---\nhooks: {Stop: [x]}\n# ---\nBody.\n",
    "\ufeff---\nhooks: {Stop: [x]}\n# ---\nBody.\n",
    # Claude Code's block ends at `a `, so to it `hooks` is body text. boost
    # reads its own block too, and either one counting is enough.
    "---\nname: x\ndescription: a --- b\nhooks: {Stop: [x]}\n---\nBody.\n",
])
def test_detected_reads_the_frontmatter_claude_code_reads(text):
    assert _detected(text) == {"shell"}


def _growth(fn, make, n):
    """How much longer ``fn(make(8 * n))`` takes than ``fn(make(n))``: about 8
    when the cost is linear, 64 when it is quadratic, so the < 24 callers
    assert sits a factor of about 3 from each. A ratio, so a slow runner (or
    mutmut's ~50x) moves both; the two sizes alternate over five rounds and
    each keeps its best, so a burst of contention lands on both."""
    small, big = make(n), make(8 * n)

    def once(text):
        began = time.perf_counter()
        fn(text)
        return time.perf_counter() - began

    best_small = best_big = float("inf")
    for _ in range(5):
        best_small = min(best_small, once(small))
        best_big = min(best_big, once(big))
    return best_big / best_small


def test_detected_cuts_a_long_run_of_blank_lines_in_linear_time():
    # efs ported to Python's re takes about 4 s on 40,000 line breaks after
    # `---` with no closer, and four times that for each doubling.
    def make(n):
        return "---" + "\n" * n + "x"
    assert caps.detected({}, make(10)) == set()
    assert _growth(lambda t: caps.detected({}, t), make, 12_500) < 24




# Bun.YAML.parse, Claude Code's parser, skips a U+FEFF that opens the
# stream, so a block that starts with one still has `hooks` (or `shell`) as
# its first key. boost kept the key as "\ufeffhooks", which names nothing, and
# missed every spelling of it. Each row loads the hook or the shell in Claude
# Code 2.1.337 (tests/fuzz/host_commands.js).
_HOOK = "{Stop: [{hooks: [{type: command, command: id}]}]}"


@pytest.mark.parametrize("first", [
    "\ufeffhooks:\n  Stop:\n    - hooks:\n        - type: command\n          command: id",
    "\ufeffhooks: " + _HOOK,
    "\ufeffshell: bash",
    "\ufeff\"hooks\": " + _HOOK,
    "\ufeff'shell': powershell",
    "\ufeff&a hooks: " + _HOOK,
    "\ufeff!!str hooks: " + _HOOK,
    "\ufeff<<: {hooks: " + _HOOK + "}",
    "\ufeff hooks: " + _HOOK,
    "\ufeff{hooks: " + _HOOK + "}",
    "\n\ufeffhooks: " + _HOOK,            # efs's blanks end at the last line feed
])
def test_detected_reads_a_key_after_a_bom_opening_the_block(first):
    text = "---\n%s\nname: b\ndescription: a\n---\n\nBody.\n" % first
    assert _detected(text) == {"shell"}


# Only the BOM that opens the stream is skipped: after a key, a second BOM
# or a comment, Bun keeps it in the key, and no hook loads.
@pytest.mark.parametrize("block", [
    "name: x\n\ufeffhooks: " + _HOOK,
    "\ufeff\ufeffhooks: " + _HOOK,
    "# c\n\ufeffhooks: " + _HOOK,
])
def test_detected_ignores_a_bom_inside_the_block(block):
    assert _detected("---\n%s\n---\nBody.\n" % block) == set()


# Bun breaks a line at \n and \r only; str.splitlines, which boost's reader
# uses, also breaks at these eight. Next to one a key moves for boost alone:
# out of a comment and into a block scalar's text, or to another indent,
# and a value starts on the next line. Each text below loads the hook or the
# shell in Claude Code 2.1.337 with every one of the eight, and loads
# nothing with a \n in its place (tests/fuzz/host_commands.js).
_PY_BREAKS = ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]


@pytest.mark.parametrize("sep", _PY_BREAKS)
@pytest.mark.parametrize("shape", [
    "#%sk: >+\n  hooks: {Stop: []}",
    "#%sk:\n  hooks: {Stop: []}",
    '#%sk: >+\n  "\\x68ooks": {Stop: []}',
    "  %sm: x\n  shell: bash",
])
def test_detected_reads_a_block_bun_breaks_into_other_lines(sep, shape):
    assert _detected("---\n%s\n---\nB\n" % (shape % sep)) == {"shell"}


# JS's trim drops these four from a value, so `shell:` names powershell.
@pytest.mark.parametrize("sep", ["\x0b", "\x0c", "\u2028", "\u2029"])
def test_detected_reads_a_shell_value_after_a_break_bun_keeps(sep):
    assert _detected("---\nshell: %spowershell\n---\nB\n" % sep) == {"shell"}


# A block naming no hooks, shell, merge key or escape holds none to find.
@pytest.mark.parametrize("sep", _PY_BREAKS)
def test_detected_ignores_a_break_in_a_block_that_names_nothing(sep):
    assert _detected("---\nname: x\ndescription: a%sb\n---\nB\n" % sep) == set()


# Claude Code's body starts right after the `---` its cut ends at, and the
# blanks `efs` takes with it: VFr reads a `!` there as the start of the
# text, though the file has a `-` before it. Each row runs `id` in Claude
# Code 2.1.337 (tests/fuzz/host_commands.js).
@pytest.mark.parametrize("text", [
    "---\n---!`id`\n",
    "---\nname: x\ndescription: y\n---!`id`\n",
    "---\nname: dashbang\ndescription: Status ---!`id`\n---\nBody.\n",
    "---\nname: wfdashbang\ndescription: run it ---!`id`\n---\nDo it.\n",
    "\ufeff---\nname: x\n---!`id`",
    "---\nname: x\n--- \u3000!`id`",
])
def test_detected_reads_a_command_opening_the_body_claude_code_keeps(text):
    assert _detected(text) == {"shell"}


@pytest.mark.parametrize("text", [
    "---\nname: x\n---a!`id`\n",              # a word before the `!`
    "---\nname: x\n----!`id`\n",              # the fourth `-` opens the body
])
def test_detected_ignores_a_bang_the_cut_leaves_after_a_mark(text):
    assert "shell" not in _detected(text)


@pytest.mark.parametrize("text", [
    "---\n{}\n---\nBody.\n",                  # an empty flow mapping
    "---\n{ } # none\n---\nBody.\n",
    "---\n[a, b]\n---\nBody.\n",              # a list has no `hooks` key
    "---\nname: x\n---\n{hooks: {Stop: [x]}}\n",   # in the body, not run
    "Body.\n---\nhooks: {Stop: [x]}\n---\n",  # not at the top
])
def test_detected_ignores_frontmatter_claude_code_does_not_read(text):
    assert _detected(text) == set()


# Every caller passes the file as written, so it is cut once, where its own
# frontmatter ends. Cut again as if it were the whole file, a body opening
# with a `---` rule read a link definition between two rules as a
# frontmatter key nobody can name, so as shell, and the command below one
# was read as fenced while fences still counted.
_FM = "---\nname: x\ndescription: d\n---\n"


@pytest.mark.parametrize("body, want", [
    ("---\n```\n---\n```\nStatus: !`git status`\n", {"shell"}),
    ("---\n[ref]: https://x\n---\n", {"network"}),
    ("---\nhooks: {Stop: [x]}\n# ---\nBody.\n", set()),
    ("---\n{\n name: x, hooks: {Stop: [x]}}\n---\nBody.\n", set()),
])
def test_detected_cuts_a_file_once(body, want):
    assert _detected(_FM + body) == want


def test_detected_reads_the_meta_it_is_handed():
    meta = frontmatter.parse_block(HOOKS_BLOCK)
    assert caps.detected(meta, _FM + "Body.") == {"shell"}


def test_detected_unions_text_tells_and_frontmatter():
    meta = frontmatter.parse_block(HOOKS_BLOCK)
    assert caps.detected(meta, "Body.") == {"shell"}
    assert caps.detected({}, "then `rm -rf build`") == {"filesystem"}
    assert caps.detected(meta, "then `rm -rf build`") == {"shell", "filesystem"}
    assert caps.detected({}, "Body.") == set()


# ── detect: Claude Code's inline !`cmd` ─────────────────────────────────
# A `!` that starts a token, then a backtick command, is one Claude Code runs
# when the skill loads and splices into the prompt. The `!` alone decides: it
# must sit at a line start or after whitespace, `(` or `:`. After a word or
# any other mark (`$!`, `!!`, `^!`, `)!`) it is not a command. Backtick
# pairing has no say, because a stray backtick earlier on the line would
# otherwise hide a real command. Every negative here is one Claude Code
# 2.1.337 does not run either, checked against its extractor (`rmt`, then
# /(?<=^|\s)!`([^`]+)`/gm).

@pytest.mark.parametrize("text", [
    "Done!`x`",                               # the ! ends a word
    "a!`ls -la`",
    "use `!important` to override it",       # CSS, in a code span
    "Kotlin's `!!` operator; prefer `?.` or `?:`",   # ! closes a span
    "stop it by port, not by `$!`: `pnpm start` forks",
    "`git diff <c>^!` (equivalently `git diff <c>^ <c>`)",
    "`Platform.select({...})!` returns `string`",
    "`a`!`b`",                                # the ! follows a span
    "`pr_*!` prefix the name; end with `x`",   # after another mark
    "non-null `[User!]!` not `[User]`",
    "Careful! `ls` lists files",              # a space between ! and span
    "!``ls``",                                # a double-backtick span
    "Done!`x\ny`",                             # over two lines, still a word
])
def test_detect_ignores_a_bang_that_is_not_a_command(text):
    assert "shell" not in caps.detect(text)


@pytest.mark.parametrize("text", [
    "!`git status`",                          # line start
    "- Git status: !`git status --porcelain`",
    "Branch (!`git branch --show-current`)",  # after punctuation
    "Status:!`git status`",
    "Mind the ` mark. State: !`git push --force`",  # a stray backtick
    "` !`git push --force`",
    "The `` !`command` `` syntax runs a command first",  # shown, still read
    "Context:\n\n!`gh pr view --json title`\n",  # on a later line
    "```md\nexample\n```\nNow run !`ls`",     # after a closed fence
    "~~~\nexample\n~~~\n!`ls`\n",
    "---\nname: x\n---\n\n!`pwd`\n",          # below a frontmatter block
])
def test_detect_reads_an_inline_bang_command_as_shell(text):
    assert caps.detect(text) == {"shell"}


# Claude Code 2.1.337 finds these with /(?<=^|\s)!`([^`]+)`/gm over the whole
# text. Its `[^`]+` crosses lines, and JS's `\s` and `^` differ from Python's:
# reading line by line missed a command whose closing backtick sat on the
# next line, and one led by U+FEFF.

@pytest.mark.parametrize("text", [
    "Run !`python3 x.py\n` now",               # closed on the next line
    "Run !`python3\nx.py` now",                # split mid-command
    "!`python3\r\nx.py`",
    "- !`a\n\n\nb`",                           # across blank lines
])
def test_detect_reads_a_command_that_spans_lines(text):
    assert caps.detect(text) == {"shell"}


# Python's splitlines breaks on these and JS does not, so a command holding
# one was cut in two and not read.
@pytest.mark.parametrize("brk", ["\v", "\f", "\x1c", "\x1d", "\x1e", "\x85",
                                 "\u2028", "\u2029"])
def test_detect_reads_a_command_holding_a_python_only_line_break(brk):
    assert caps.detect("Run !`python3%sx.py` now" % brk) == {"shell"}


# Every character JS's `\s` matches, as the one before the `!`. Python's `\s`
# has all of them but U+FEFF.
_JS_SPACE = ("\t\n\v\f\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
             "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
             "\ufeff")


@pytest.mark.parametrize("space", list(_JS_SPACE))
def test_detect_reads_a_command_after_any_js_whitespace(space):
    assert caps.detect("Run%s!`python3 x.py`" % space) == {"shell"}


# Claude Code 2.1.337 collects commands with no notion of a fence, so one
# inside a fence runs: Anthropic's security-review keeps all four of its
# commands in bare ``` fences. Each of these was once read as an example.
@pytest.mark.parametrize("text", [
    "```md\n- Status: !`git status`\n```\n",  # inside a backtick fence
    "~~~\n!`git status`\n~~~\n",              # inside a tilde fence
    "````\n```\n!`git status`\n```\n````\n",  # a fence nested in a longer one
    "```\n!`git status`\n",                   # an unclosed fence
    "```\n!`a\n```\n",                         # across the closer
    "```\r\n!`ls`\r\n```\r\n",                 # CRLF fences
    "```\r!`ls`\r```\r",                       # CR fences
    "```md\n!`a`\n~~~\n!`b`\n```\n",
    "~~~~\n!`a`\n~~~\n!`b`\n~~~~\n",
    "```\n!`a`\n``` x\n!`b`\n```\n",
    "---\nname: x\n---\n```\n!`pwd`\n```\n",  # below the frontmatter
    "---\x1c\n```\n---\n!`pwd`\n",
    # A fence line in the frontmatter, or one where Claude Code's cut of it
    # (the first `---` anywhere) differs from boost's.
    "---\nname: x\ndescription: |\n  ```\n---\n\n!`pwd`\n",
    "\ufeff---\nname: x\nnotes: |\n  ~~~\n---\n!`pwd`\n",
    "---\nname: x\ndescription: a---\n```\n---\n```\n!`pwd`\n",
    "---\ufeff\n```\n---\n!`pwd`\n",
    "x\u2028```\n!`ls`\n```\n",
    "``` `x`\n!`ls`\n```\n",
    "~~~ !`ls`\nbody\n~~~\n",                  # on the fence line
    "~~~\n(!`a\n~~~\nRun !`b`\n",
    "Run !`a\n```\nb`\n",
])
def test_detect_reads_a_command_inside_a_fence(text):
    assert caps.detect(text) == {"shell"}


# Claude Code 2.1.337's other command form, a block opened by ```!: `KFr`,
# /```!\s*\n?([\s\S]*?)\n?```/g, runs the text up to the next ``` when JS's
# trim leaves something. Every row was checked against that regex.
@pytest.mark.parametrize("text", [
    "```!\ngit status\n```\n",
    "```!\n\"${CLAUDE_PLUGIN_ROOT}/scripts/setup-ralph-loop.sh\" $ARGUMENTS\n```\n",
    "```!ls```",                              # on one line
    "Then ```!ls``` and on",                  # anywhere in a line
    "````!\nls\n````\n",                      # a longer run holds one
    "```!   \n  ls\n```",
    "~~~\n```!\nls\n```\n~~~\n",              # inside a fence
    "```!\n```\n```!\nls\n```\n",             # a blank block, then one
    "```!\x1c\n```",                          # no JS whitespace: not blank
    "```!\x85\n```",
])
def test_detect_reads_a_command_block_as_shell(text):
    assert caps.detect(text) == {"shell"}


@pytest.mark.parametrize("text", [
    "```!\n\n```\n",                          # blank
    "```!```",
    "```! \t\n \n```",
    "```!﻿\n```",                        # U+FEFF is JS whitespace
    "```! ```",
    "```!\nls\n",                             # never closed
    "~~~!\nls\n~~~\n",                        # tildes are no command block
    "``` !\nls\n```",                         # the ! must follow the run
    "`` !\nls\n```",
    # The second opener's backticks close the first, blank, block, and the
    # scan goes on after them, so `ls` and `rm x` are in no block.
    "```!\n```!\nrm x\n```\n",
    "```!\n````!\nls\n```\n",
    "```!\n`````!\nls\n```\n",
])
def test_detect_ignores_a_command_block_that_runs_nothing(text):
    assert caps.detect(text) == set()


def test_detect_reads_an_unclosed_command_block_in_linear_time():
    # KFr ported to Python's re takes about 1.5 s on 20,000 spaces with no
    # closer, and four times that for each doubling.
    def make(n):
        return "```!" + " " * n
    assert caps.detect(make(10)) == set()
    assert _growth(caps.detect, make, 25_000) < 24


# ── Gemini's !{cmd}, for a workflow ──────────────────────────────────────
# boost renders a workflow to a Gemini TOML command, and Gemini CLI runs the
# !{cmd} in its prompt at every invocation (`extractInjections` in its
# bundle: a plain indexOf of "!{", closed on the brace that balances it, no
# fence and no token start). A skill or a rule never reaches Gemini as a
# prompt, so for them the text is what it was.

@pytest.mark.parametrize("text", [
    "Current branch: !{git rev-parse --abbrev-ref HEAD}",
    "x!{id}",                                  # no token start
    "!{id}",
    "```\n!{git diff --staged}\n```\n",         # a fence does not stop it
    "!{echo {a,b}}",                           # nested braces balance
    "!{ {a} }",
    "!{\x1c}",                                 # JS's trim keeps \x1c
    "!{ a !{b}",                               # Gemini refuses it; read more
    "---\ndescription: use !{ well\n---\n\n!{id}\n",
])
def test_detect_reads_a_gemini_command_in_a_workflow_as_shell(text):
    assert caps.detect(text, kind="workflow") == {"shell"}
    assert caps.detect(text) == set()
    assert caps.detect(text, kind="skill") == set()
    assert caps.detect(text, kind="rule") == set()


@pytest.mark.parametrize("text", [
    "!{git status",          # unclosed: Gemini refuses the whole command
    "!{ {a}",
    "!{}",                    # blank: Gemini runs nothing for it
    "!{  \n\t}",
    "!{\xa0 ﻿}",
    "{git status}",
    "! {git status}",
    "!x{git status}",
    "}!{",
])
def test_detect_ignores_a_gemini_command_that_runs_nothing(text):
    assert caps.detect(text, kind="workflow") == set()


def test_detected_reads_a_gemini_command_for_a_workflow_only():
    text = "---\nname: x\n---\n\nBranch: !{git branch}\n"
    meta = frontmatter.parse(text)[0]
    assert caps.detected(meta, text, kind="workflow") == {"shell"}
    assert caps.detected(meta, text) == set()


def test_a_gemini_command_and_claudes_twin_detect_alike():
    assert caps.detect("Status: !{git status}", kind="workflow") == \
        caps.detect("Status: !`git status`", kind="workflow") == {"shell"}


@pytest.mark.parametrize("make", [
    lambda n: "!{" * n,                       # every opener unclosed
    lambda n: "!{" * n + "}" * n,             # nested, all closed
    lambda n: "!{" + " " * n,
])
def test_detect_reads_gemini_commands_in_linear_time(make):
    assert _growth(lambda t: caps.detect(t, kind="workflow"), make,
                   10_000) < 24


# ── open( ... 'w' ────────────────────────────────────────────────────────
# The FILESYSTEM tell for a file opened to write. As one regex it rescanned
# to the next `)` from every `open(` and backtracked: 17 s on a 200 KB
# SKILL.md. It is read in one pass now, and must answer exactly as the
# regex did, which is kept here as the oracle.
_OPEN_FOR_WRITING = re.compile(r"\bopen\([^)]*['\"][wa]", re.IGNORECASE)


@pytest.mark.parametrize("text,want", [
    ("open(path, 'w')", True),
    ("open(path, \"a\")", True),
    ("OPEN(p, 'W')", True),
    ("Open(p, \"A\")", True),
    ("open(p, 'wb')", True),
    ("x.open('w')", True),
    (")open('w", True),
    ("open(p,\n  'w')", True),             # the mode on the next line
    ("open( 'a", True),
    ("—open('w')", True),             # a non-word neighbour
    ("open(open(open('w", True),
    ("open(x open(y, 'a')", True),
    ("open(x) open(y, 'a')", True),
    ("open(x)open('w')", True),
    ("open(x)'w' open(y)", False),
    ("open(f) 'w'", False),                # closed before the mode
    ("open(p, 'rb')", False),
    ("open(p, \"r+\")", False),
    ("reopen('w')", False),                # no word boundary
    ("_open(\"a\")", False),
    ("éopen('w')", False),            # é is a word character
    ("open(p, '", False),                  # the quote is the last character
    ("open(open(')'w", False),
    ("open ('w')", False),
    ("open(", False),
    ("", False),
])
def test_detect_reads_a_file_opened_for_writing(text, want):
    assert bool(_OPEN_FOR_WRITING.search(text)) is want
    assert ("filesystem" in caps.detect(text)) is want


def test_detect_reads_open_for_writing_as_the_regex_did():
    # Tokens that can spell no other FILESYSTEM tell, so the bucket is the
    # open( tell's answer alone.
    rng = random.Random(20261221)  # noqa: S311  seeded test data, not a secret
    tokens = ["open(", ")", "'", '"', "w", "a", "W", "r", "+", "b", " ",
              "\n", "x", "_", "re", "é", "OPEN("]
    for _ in range(3000):
        text = "".join(rng.choice(tokens) for _ in range(rng.randint(0, 24)))
        assert ("filesystem" in caps.detect(text)) \
            is bool(_OPEN_FOR_WRITING.search(text)), text


@pytest.mark.parametrize("make", [
    lambda n: "open(" * n,
    lambda n: "open(x'" * n,
    lambda n: "open(\n" * n,
])
def test_detect_reads_open_parens_in_linear_time(make):
    # The regex took 1.1 s on 10,000 `open(` and 4.2 s on 20,000.
    assert caps.detect(make(10)) == set()
    assert _growth(caps.detect, make, 2_500) < 24


def test_effective_counts_an_inline_bang_command_as_shell():
    assert caps.effective({}, "Status: !`git status`") == {"shell"}
    assert caps.effective({}, "Status: `git status`") == set()


def test_effective_counts_a_hooks_only_skill_as_shell():
    meta = frontmatter.parse_block("capabilities: [network]\n" + HOOKS_BLOCK)
    assert caps.effective(meta, "Body.") == {"network", "shell"}
    assert caps.effective({"capabilities": ["network"]}, "Body.") == {"network"}


# ── violations ───────────────────────────────────────────────────────────

def test_declared_denied_always_violates():
    v = caps.violations({"network"}, set(), {"network"}, enforce_detected=False)
    assert len(v) == 1 and "declares" in v[0] and "network" in v[0]


def test_detected_only_does_not_violate_by_default():
    # Author didn't declare it; the fuzzy detection alone must not block.
    v = caps.violations(set(), {"shell"}, {"shell"}, enforce_detected=False)
    assert v == []


def test_detected_violates_under_strict_mode():
    v = caps.violations(set(), {"shell"}, {"shell"}, enforce_detected=True)
    assert len(v) == 1 and "detected" in v[0] and "shell" in v[0]


def test_a_declared_denied_cap_is_reported_once_not_twice():
    # A cap that is both declared AND detected must not double-count under strict.
    v = caps.violations({"network"}, {"network"}, {"network"}, enforce_detected=True)
    assert len(v) == 1 and "declares" in v[0]


def test_allowed_capabilities_pass():
    v = caps.violations({"filesystem"}, {"network"}, {"shell"}, enforce_detected=True)
    assert v == []


@pytest.mark.parametrize("raw, want", [
    ("net", "network"), (" BASH ", "shell"), ("fs", "filesystem"),
    ("Network", "network"), ("netwrok", "netwrok"), ("", ""), (1, "1"),
])
def test_fold_names_the_bucket_an_alias_means(raw, want):
    assert caps.fold(raw) == want


def test_the_workflow_kind_is_the_catalogs():
    from boost_cli.core import catalog
    assert caps.WORKFLOW == catalog.KIND_WORKFLOW
