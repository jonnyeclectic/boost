# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`out.visible`: tap text shown to a reader, with its controls spelled out.

`boost cat` and `boost preview` print a skill for a person deciding whether
to install it, so a control byte there is shown as its escape rather than
dropped (`out.plain`) or obeyed (what they did before). The set is
`out.plain`'s own, so the two cannot drift apart.
"""
from __future__ import annotations

import re

import pytest

from boost_cli.core import output as out


class TestVisible:
    @pytest.mark.parametrize("raw,shown", [
        ("a\x1b[8mb", "a\\x1b[8mb"),
        ("\x1b]0;PWNED\x07", "\\x1b]0;PWNED\\x07"),
        ("\x00", "\\x00"),
        ("\x08", "\\x08"),
        ("\x0b\x0c\r", "\\x0b\\x0c\\x0d"),
        ("\x1f", "\\x1f"),
        ("\x7f", "\\x7f"),
        ("\x80", "\\x80"),
        ("\x9b31m", "\\x9b31m"),
        ("\x9f", "\\x9f"),
        ("؜", "\\u061c"),
        ("‎‏", "\\u200e\\u200f"),
        ("x‮y", "x\\u202ey"),
        ("‪", "\\u202a"),
        ("⁦⁩", "\\u2066\\u2069"),
    ])
    def test_each_control_is_spelled_out(self, raw, shown):
        assert out.visible(raw) == shown

    @pytest.mark.parametrize("text", [
        "plain words", "tab\there", "two\nlines", "  éж中",
        " ⁥‍؛؝", "\\x1b already text", "",
    ])
    def test_text_without_a_control_is_unchanged(self, text):
        assert out.visible(text) == text

    def test_fold_turns_tab_and_newline_into_a_space(self):
        assert out.visible("a\tb\nc\x1bd", fold=True) == "a b c\\x1bd"

    def test_without_fold_tab_and_newline_stay(self):
        assert out.visible("a\tb\nc") == "a\tb\nc"

    def test_takes_any_object(self):
        assert out.visible(12) == "12"

    def test_no_control_survives_and_nothing_else_changes(self):
        every = "".join(chr(c) for c in range(0x3000))
        shown = out.visible(every)
        assert out._CONTROL_RE.search(shown) is None
        # Taking the escapes back out leaves exactly the non-control text.
        assert re.sub(r"\\x[0-9a-f]{2}|\\u[0-9a-f]{4}", "", shown) == (
            out._CONTROL_RE.sub("", every))

    def test_is_plain_with_the_controls_kept_in_sight(self):
        text = "name\x1b]0;x\x07\tend"
        assert out.plain(text) == "name]0;x end"
        assert out.visible(text, fold=True) == "name\\x1b]0;x\\x07 end"
