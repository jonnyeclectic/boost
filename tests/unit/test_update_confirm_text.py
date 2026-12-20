# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: the risky-update prompt prints a tap's diff as inert text."""
from __future__ import annotations

from boost_cli.commands import pkg
from boost_cli.core.updatediff import TreeDiff


def test_the_diff_reaches_the_terminal_without_control_bytes(capsys):
    # A tap's frontmatter is upstream text. The gate now asks on a block it
    # cannot fully read, which is exactly the block holding control bytes,
    # so the diff it shows must not hand an OSC title set, a clear-screen
    # or a colour change to the user's terminal.
    text = ("--- a/SKILL.md\n+++ b/SKILL.md\n"
            "-version: 1.0.0\x9b2J\n"
            "+version: 1.0.1\x9b2J\n"
            " description: Clean desc \x1b]0;PWNED\x07\x1b[2J\x1b[31mRED"
            "\x1b[0m end\r\n")
    diff = TreeDiff(text=text, risky=True, changed=True,
                    reasons=("changes frontmatter boost cannot fully read",))
    assert pkg._show_and_confirm("raw-ansi", diff, "raw-ansi", yes=True)
    warned, shown = capsys.readouterr().out.split("\n", 1)
    assert warned == ("  ! raw-ansi: upstream update changes frontmatter boost"
                      " cannot fully read")
    assert shown == (
        "--- a/SKILL.md\n+++ b/SKILL.md\n"
        "-version: 1.0.02J\n"
        "+version: 1.0.12J\n"
        " description: Clean desc ]0;PWNED[2J[31mRED[0m end\n"
        "\n")


def test_the_diff_keeps_its_lines_and_its_indentation(capsys):
    # One line of the diff is one line on screen: the newlines that make it
    # a unified diff stay, and a tab inside a line is still white space.
    diff = TreeDiff(text="@@ -1 +1 @@\n-a\tb\n+  a b", risky=True,
                    changed=True, reasons=("adds a command",))
    pkg._show_and_confirm("x", diff, "x", yes=True)
    shown = capsys.readouterr().out.split("\n", 1)[1]
    assert shown == "@@ -1 +1 @@\n-a b\n+  a b\n"
