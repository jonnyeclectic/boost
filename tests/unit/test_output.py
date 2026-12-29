# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: boost_cli/core/output.py — colors, symbols, tables, confirm."""
from __future__ import annotations

import io
import os
import sys
import time

import pytest

from boost_cli.core import output


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """Neutral color/confirm environment; each test opts in explicitly."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("CLICOLOR_FORCE", raising=False)
    monkeypatch.delenv("BOOST_COLOR", raising=False)
    monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
    monkeypatch.delenv("TERM", raising=False)
    monkeypatch.setattr(sys, "argv", ["boost"])


class FakeStream:
    def __init__(self, tty):
        self._tty = tty

    def isatty(self):
        return self._tty


class TestUseColor:
    def test_no_color_wins(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        assert output.use_color(FakeStream(tty=True)) is False

    def test_no_color_beats_clicolor_force(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        assert output.use_color(FakeStream(tty=True)) is False

    def test_clicolor_force_wins_over_non_tty(self, monkeypatch):
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        assert output.use_color(FakeStream(tty=False)) is True

    def test_non_tty_false(self):
        assert output.use_color(FakeStream(tty=False)) is False

    def test_tty_true(self):
        assert output.use_color(FakeStream(tty=True)) is True

    def test_boost_color_never_beats_clicolor_force(self, monkeypatch):
        monkeypatch.setenv("BOOST_COLOR", "never")
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        assert output.use_color(FakeStream(tty=True)) is False

    def test_boost_color_always_beats_no_color(self, monkeypatch):
        monkeypatch.setenv("BOOST_COLOR", "always")
        monkeypatch.setenv("NO_COLOR", "1")
        assert output.use_color(FakeStream(tty=False)) is True

    def test_boost_color_off_alias(self, monkeypatch):
        monkeypatch.setenv("BOOST_COLOR", "off")
        assert output.use_color(FakeStream(tty=True)) is False

    def test_boost_color_auto_falls_through_to_tty(self, monkeypatch):
        monkeypatch.setenv("BOOST_COLOR", "auto")
        assert output.use_color(FakeStream(tty=True)) is True
        assert output.use_color(FakeStream(tty=False)) is False

    def test_boost_color_all_off_aliases(self, monkeypatch):
        for val in ("never", "off", "0"):
            monkeypatch.setenv("BOOST_COLOR", val)
            assert output.use_color(FakeStream(tty=True)) is False, val

    def test_boost_color_all_on_aliases(self, monkeypatch):
        for val in ("always", "force", "1"):
            monkeypatch.setenv("BOOST_COLOR", val)
            assert output.use_color(FakeStream(tty=False)) is True, val

    def test_stream_without_isatty_false(self):
        assert output.use_color(object()) is False

    def test_term_dumb_tty_is_plain(self, monkeypatch):
        # Emacs shell buffers and some CI log viewers are a TTY that prints
        # escapes as junk; TERM=dumb is how they say so.
        monkeypatch.setenv("TERM", "dumb")
        assert output.use_color(FakeStream(tty=True)) is False
        assert output.color_level(FakeStream(tty=True)) == 0

    def test_term_dumb_beats_colorterm(self, monkeypatch):
        monkeypatch.setenv("TERM", "dumb")
        monkeypatch.setenv("COLORTERM", "truecolor")
        assert output.color_level(FakeStream(tty=True)) == 0

    def test_other_term_keeps_color_on_a_tty(self, monkeypatch):
        monkeypatch.setenv("TERM", "xterm-256color")
        assert output.use_color(FakeStream(tty=True)) is True

    def test_boost_color_always_beats_term_dumb(self, monkeypatch):
        monkeypatch.setenv("TERM", "dumb")
        monkeypatch.setenv("BOOST_COLOR", "always")
        assert output.use_color(FakeStream(tty=True)) is True

    def test_clicolor_force_beats_term_dumb(self, monkeypatch):
        monkeypatch.setenv("TERM", "dumb")
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        assert output.use_color(FakeStream(tty=True)) is True


class TestStdinIsTty:
    """`sys.stdin.isatty()` raised AttributeError under `<&-`, where Python
    sets sys.stdin to None — rc 70 and a crash report from `boost uninstall`.
    """

    def test_tty(self, monkeypatch):
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=True))
        assert output.stdin_is_tty() is True

    def test_pipe(self, monkeypatch):
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=False))
        assert output.stdin_is_tty() is False

    def test_closed_at_launch_is_none(self, monkeypatch):
        monkeypatch.setattr(sys, "stdin", None)
        assert output.stdin_is_tty() is False

    def test_closed_stream(self, monkeypatch):
        s = io.StringIO()
        s.close()       # isatty() on a closed file raises ValueError
        monkeypatch.setattr(sys, "stdin", s)
        assert output.stdin_is_tty() is False

    def test_detached_stream_oserror(self, monkeypatch):
        class Gone:
            def isatty(self):
                raise OSError("bad fd")
        monkeypatch.setattr(sys, "stdin", Gone())
        assert output.stdin_is_tty() is False

    def test_an_explicit_stream_beats_sys_stdin(self, monkeypatch):
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=False))
        assert output.stdin_is_tty(FakeStream(tty=True)) is True
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=True))
        assert output.stdin_is_tty(None) is False     # passed-in closed stdin
        assert output.stdin_is_tty() is True

    def test_truthy_non_bool_is_coerced(self, monkeypatch):
        class Odd:
            def isatty(self):
                return 1
        monkeypatch.setattr(sys, "stdin", Odd())
        assert output.stdin_is_tty() is True


class TestC:
    def test_passthrough_without_color(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        assert output.c("hello", output.RED) == "hello"

    def test_no_styles_is_passthrough_even_when_forced(self, monkeypatch):
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        assert output.c("hello") == "hello"

    def test_wraps_with_clicolor_force(self, monkeypatch):
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        assert output.c("hi", output.RED) == "\033[31mhi\033[0m"

    def test_multiple_styles_concatenated(self, monkeypatch):
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        assert output.c("hi", output.RED, output.BOLD) == (
            "\033[31m\033[1mhi\033[0m")


class TestColorLevel:
    def test_none_when_no_color(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        assert output.color_level(FakeStream(tty=True)) == 0

    def test_none_when_non_tty(self, monkeypatch):
        monkeypatch.delenv("COLORTERM", raising=False)
        assert output.color_level(FakeStream(tty=False)) == 0

    def test_basic_when_tty_without_colorterm(self, monkeypatch):
        monkeypatch.delenv("COLORTERM", raising=False)
        assert output.color_level(FakeStream(tty=True)) == 1

    def test_truecolor_from_colorterm(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "truecolor")
        assert output.color_level(FakeStream(tty=True)) == 2

    def test_truecolor_from_24bit(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "24bit")
        assert output.color_level(FakeStream(tty=True)) == 2

    def test_colorterm_is_case_insensitive(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "TrueColor")
        assert output.color_level(FakeStream(tty=True)) == 2

    def test_unrelated_colorterm_is_basic(self, monkeypatch):
        monkeypatch.delenv("CLICOLOR_FORCE", raising=False)
        monkeypatch.setenv("COLORTERM", "8bit")
        assert output.color_level(FakeStream(tty=True)) == 1

    def test_truecolor_when_forced_even_off_tty(self, monkeypatch):
        monkeypatch.delenv("COLORTERM", raising=False)
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        assert output.color_level(FakeStream(tty=False)) == 2


class TestRgb:
    def test_channels_formatted(self):
        assert output.rgb(34, 211, 238) == "\033[38;2;34;211;238m"

    def test_zero_channels(self):
        assert output.rgb(0, 0, 0) == "\033[38;2;0;0;0m"


class TestAurora:
    def test_plain_when_no_color(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        assert output.aurora("boost", "cyan", FakeStream(tty=True)) == "boost"

    def test_truecolor_cyan_exact_hex(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "truecolor")
        assert output.aurora("x", "cyan", FakeStream(tty=True)) == (
            "\033[38;2;64;203;227mx\033[0m")

    def test_truecolor_pink_exact_hex(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "truecolor")
        assert output.aurora("x", "pink", FakeStream(tty=True)) == (
            "\033[38;2;245;143;215mx\033[0m")

    def test_basic_cyan_uses_16color_fallback(self, monkeypatch):
        monkeypatch.delenv("COLORTERM", raising=False)
        assert output.aurora("x", "cyan", FakeStream(tty=True)) == (
            output.CYAN + "x" + output.RESET)

    def test_basic_violet_falls_back_to_magenta(self, monkeypatch):
        monkeypatch.delenv("COLORTERM", raising=False)
        assert output.aurora("x", "violet", FakeStream(tty=True)) == (
            output.MAGENTA + "x" + output.RESET)


class TestRoles:
    def _truecolor(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "truecolor")
        monkeypatch.setenv("CLICOLOR_FORCE", "1")

    def test_role_names_are_the_documented_six(self):
        assert set(output.ROLES) == {
            "accent", "brand", "success", "warn", "danger", "muted"}

    def test_brand_hues_resolve_through_aurora_tokens(self, monkeypatch):
        # accent/brand/success/warn are the Aurora tokens, truecolor exact hex —
        # proving the role table resolves through the palette, not raw copies.
        self._truecolor(monkeypatch)
        for role_name, token in (("accent", "cyan"), ("brand", "violet"),
                                 ("success", "green"), ("warn", "yellow")):
            r, g, b = output.TOKENS[token]
            assert output.role("x", role_name) == (
                output.rgb(r, g, b) + "x" + output.RESET)

    def test_danger_is_base_red(self, monkeypatch):
        # danger/muted have no Aurora token; they use base SGR attributes and
        # so read identically on 16-color and truecolor terminals.
        self._truecolor(monkeypatch)
        assert output.role("x", "danger") == output.RED + "x" + output.RESET

    def test_muted_is_base_dim(self, monkeypatch):
        self._truecolor(monkeypatch)
        assert output.role("x", "muted") == output.DIM + "x" + output.RESET

    def test_aurora_role_degrades_to_16color(self, monkeypatch):
        # a TTY without COLORTERM is level 1 -> the token's 16-color fallback.
        monkeypatch.delenv("COLORTERM", raising=False)
        assert output.role("x", "accent", stream=FakeStream(tty=True)) == (
            output.CYAN + "x" + output.RESET)

    def test_plain_when_color_off(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        for role_name in output.ROLES:
            assert output.role("x", role_name,
                               stream=FakeStream(tty=True)) == "x"

    def test_bold_prepends_bold(self, monkeypatch):
        self._truecolor(monkeypatch)
        r, g, b = output.TOKENS["yellow"]
        assert output.role("x", "warn", bold=True) == (
            output.BOLD + output.rgb(r, g, b) + "x" + output.RESET)

    def test_bold_on_sgr_role(self, monkeypatch):
        self._truecolor(monkeypatch)
        assert output.role("x", "danger", bold=True) == (
            output.BOLD + output.RED + "x" + output.RESET)

    def test_bold_dropped_when_color_off(self, monkeypatch):
        # the weight, like color, is dropped when color is off — no stray escape.
        monkeypatch.setenv("NO_COLOR", "1")
        assert output.role("x", "warn", bold=True,
                           stream=FakeStream(tty=True)) == "x"


class TestTokens:
    def test_known_hexes(self):
        assert output.TOKENS["cyan"] == (0x40, 0xcb, 0xe3)
        assert output.TOKENS["violet"] == (0xcc, 0x9e, 0xff)
        assert output.TOKENS["pink"] == (0xf5, 0x8f, 0xd7)
        assert output.TOKENS["green"] == (0x4a, 0xde, 0x80)
        assert output.TOKENS["yellow"] == (0xfa, 0xcc, 0x15)

    def test_aurora_derives_from_tokens(self, monkeypatch):
        # every brand color resolves to rgb() of its TOKENS triple — proving
        # TOKENS is the single source, not a re-typed copy.
        monkeypatch.setenv("COLORTERM", "truecolor")
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        for name, (r, g, b) in output.TOKENS.items():
            assert output.aurora("x", name) == (
                output.rgb(r, g, b) + "x" + output.RESET)

    def test_gradient_stops_are_tokens(self):
        assert (output.TOKENS["cyan"],
                                      output.TOKENS["violet"],
                                      output.TOKENS["pink"]) == output._GRAD_STOPS


class TestGradient:
    def test_plain_when_no_color(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        assert output.gradient("boost", FakeStream(tty=True)) == "boost"

    def test_empty_string_passthrough(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "truecolor")
        assert output.gradient("", FakeStream(tty=True)) == ""

    def test_basic_level_is_single_brand_color(self, monkeypatch):
        monkeypatch.delenv("COLORTERM", raising=False)
        assert output.gradient("ab", FakeStream(tty=True)) == (
            output.MAGENTA + "ab" + output.RESET)

    def test_truecolor_first_char_is_cyan_stop(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "truecolor")
        assert output.gradient("boost", FakeStream(tty=True)).startswith(
            "\033[38;2;64;203;227mb")

    def test_truecolor_last_char_is_pink_stop(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "truecolor")
        assert output.gradient("boost", FakeStream(tty=True)).endswith(
            "\033[38;2;245;143;215mt\033[0m")

    def test_single_char_uses_first_stop(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "truecolor")
        assert output.gradient("Z", FakeStream(tty=True)) == (
            "\033[38;2;64;203;227mZ\033[0m")

    def test_exactly_one_reset_at_end(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "truecolor")
        assert output.gradient("boost", FakeStream(tty=True)).count(
            output.RESET) == 1

    def test_midpoint_char_hits_violet_stop(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "truecolor")
        # "abc": i=1 -> t=0.5 -> lands exactly on the middle (violet) stop.
        assert "\033[38;2;204;158;255mb" in output.gradient(
            "abc", FakeStream(tty=True))

    def test_two_char_spans_full_gradient(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "truecolor")
        # n == 2 boundary: first char = cyan stop, second = pink stop — not both
        # collapsed onto the first stop.
        assert output.gradient("ab", FakeStream(tty=True)) == (
            "\033[38;2;64;203;227ma\033[38;2;245;143;215mb\033[0m")

    def test_exact_interpolation_across_all_chars(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "truecolor")
        # Pins every character's interpolated color so any drift in the
        # per-char gradient math (segment, local-t, lerp rounding) is caught.
        assert output.gradient("abcd", FakeStream(tty=True)) == (
            "\033[38;2;64;203;227ma"
            "\033[38;2;157;173;246mb"
            "\033[38;2;218;153;242mc"
            "\033[38;2;245;143;215md"
            "\033[0m")


class TestHeadingAndVerdictColor:
    def _force_truecolor(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "truecolor")
        monkeypatch.setenv("CLICOLOR_FORCE", "1")

    def test_heading_marker_is_cyan_truecolor(self, monkeypatch, capsys):
        self._force_truecolor(monkeypatch)
        output.heading("Section")
        out = capsys.readouterr().out
        assert out.startswith("\033[38;2;64;203;227m==>\033[0m ")
        assert "Section" in out

    def test_verdict_ok_green_dot_and_green_text(self, monkeypatch, capsys):
        self._force_truecolor(monkeypatch)
        output.verdict(True, "healthy")
        # success role for both dot and text -> aurora green (#4ade80) truecolor
        assert capsys.readouterr().out == (
            "  \033[38;2;74;222;128m●\033[0m "
            "\033[38;2;74;222;128mhealthy\033[0m\n")

    def test_verdict_bad_yellow_dot_and_yellow_text(self, monkeypatch, capsys):
        self._force_truecolor(monkeypatch)
        output.verdict(False, "1 issue")
        # warn role for both dot and text -> aurora yellow (#facc15) truecolor
        assert capsys.readouterr().out == (
            "  \033[38;2;250;204;21m●\033[0m "
            "\033[38;2;250;204;21m1 issue\033[0m\n")


class _FdStream(io.StringIO):
    """A buffer that reports someone else's file descriptor.

    `term_width` reaches `os.get_terminal_size` only through `stream.fileno()`,
    and a plain StringIO raises there — so a test that wants the ioctl branch
    has to supply a descriptor. Which one does not matter: every test using
    this patches `os.get_terminal_size`.
    """

    def __init__(self, fd: int = 1) -> None:
        super().__init__()
        self._fd = fd

    def fileno(self) -> int:
        return self._fd


class TestColumnsEnv:
    """The one COLUMNS rule, asserted directly.

    Every caller writes `if columns:`, which would swallow a `> 0` -> `>= 0`
    mutant by reading the 0 as falsey anyway. Asserting None-vs-int here is
    what makes that boundary a killer.
    """

    @pytest.mark.parametrize("value", ["0", "-1", "-10", "", "wide", " ", "1.5"])
    def test_not_a_width_reads_as_unset(self, monkeypatch, value):
        monkeypatch.setenv("COLUMNS", value)
        assert output._columns_env() is None

    @pytest.mark.parametrize(("value", "want"), [("1", 1), ("123", 123),
                                                 (" 100 ", 100), ("+100", 100)])
    def test_a_positive_width_is_taken(self, monkeypatch, value, want):
        monkeypatch.setenv("COLUMNS", value)
        assert output._columns_env() == want

    def test_unset_is_none(self, monkeypatch):
        monkeypatch.delenv("COLUMNS", raising=False)
        assert output._columns_env() is None

    def test_term_width_and_pane_width_agree_on_a_signed_value(self, monkeypatch):
        """`+100` used to be a pane for a table and no pane for a hint.

        `pane_width` asked `.strip().isdigit()` and `term_width` inherited
        shutil's `int()`, so one said 100 and the other said there was no
        explicit width at all. One function now answers for both.
        """
        monkeypatch.setenv("COLUMNS", "+100")
        assert output.term_width() == 100
        assert output.pane_width(_FdStream()) == 100


class TestTermWidth:
    def test_honors_columns_env(self, monkeypatch):
        monkeypatch.setenv("COLUMNS", "123")
        assert output.term_width() == 123

    def test_columns_env_beats_the_stream(self, monkeypatch):
        """COLUMNS is checked before any stream is consulted.

        A scripted `COLUMNS=100` must keep applying to a hint; the stream
        parameter is a fallback for when nobody said.
        """
        monkeypatch.setenv("COLUMNS", "100")
        monkeypatch.setattr(output.os, "get_terminal_size",
                            lambda fd: os.terminal_size((200, 24)))
        assert output.term_width(stream=_FdStream()) == 100

    def test_detected_columns(self, monkeypatch):
        monkeypatch.delenv("COLUMNS", raising=False)
        monkeypatch.setattr(output.os, "get_terminal_size",
                            lambda fd: os.terminal_size((93, 24)))
        assert output.term_width(stream=_FdStream()) == 93

    def test_the_stream_decides_which_descriptor_is_asked(self, monkeypatch):
        """Two streams, two widths, one call each — the bug in miniature."""
        monkeypatch.delenv("COLUMNS", raising=False)
        monkeypatch.setattr(output.os, "get_terminal_size",
                            lambda fd: os.terminal_size(((200, 60)[fd == 2], 24)))
        assert output.term_width(stream=_FdStream(1)) == 200
        assert output.term_width(stream=_FdStream(2)) == 60

    def test_default_80_when_undetectable(self, monkeypatch):
        monkeypatch.delenv("COLUMNS", raising=False)
        assert output.term_width(stream=io.StringIO()) == 80

    def test_custom_default_when_undetectable(self, monkeypatch):
        monkeypatch.delenv("COLUMNS", raising=False)
        assert output.term_width(77, stream=io.StringIO()) == 77

    def test_a_zero_column_terminal_is_no_terminal(self, monkeypatch):
        """`or None` in `_tty_width`, which a pty cannot reach.

        A terminal reporting zero columns would otherwise wrap every line to
        nothing at all.
        """
        monkeypatch.delenv("COLUMNS", raising=False)
        monkeypatch.setattr(output.os, "get_terminal_size",
                            lambda fd: os.terminal_size((0, 24)))
        assert output.term_width(stream=_FdStream()) == 80

    def test_an_ioctl_that_raises_is_not_a_terminal(self, monkeypatch):
        monkeypatch.delenv("COLUMNS", raising=False)

        def boom(fd):
            raise OSError(25, "Inappropriate ioctl for device")

        monkeypatch.setattr(output.os, "get_terminal_size", boom)
        assert output.term_width(stream=_FdStream()) == 80

    def test_a_stream_of_none_is_not_a_terminal(self, monkeypatch):
        """`boost … >&-` leaves `sys.stdout` None; nothing may raise."""
        monkeypatch.delenv("COLUMNS", raising=False)
        monkeypatch.setattr(output.sys, "stdout", None)
        assert output.term_width() == 80

    def test_no_stream_means_stdout(self, monkeypatch):
        monkeypatch.delenv("COLUMNS", raising=False)
        monkeypatch.setattr(output.sys, "stdout", _FdStream(7))
        monkeypatch.setattr(output.os, "get_terminal_size",
                            lambda fd: os.terminal_size((111 if fd == 7 else 9, 24)))
        assert output.term_width() == 111

    def test_a_detached_stdout_does_not_borrow_the_real_terminal(self, monkeypatch):
        """No second chance through `sys.__stdout__`.

        Falling back to it is exactly the bug: it would size a redirected
        stderr by the terminal that stdout is not writing to either.
        """
        monkeypatch.delenv("COLUMNS", raising=False)
        monkeypatch.setattr(output.sys, "stdout", io.StringIO())
        monkeypatch.setattr(output.sys, "__stdout__", _FdStream(1))
        monkeypatch.setattr(output.os, "get_terminal_size",
                            lambda fd: os.terminal_size((200, 24)))
        assert output.term_width() == 80


class TestWrapFollowsTheStreamItPrintsTo:
    """The defect the change exists to fix, at the emitter boundary.

    A stream-sensitive stub rather than a pty, so the assertion is about
    *which stream each emitter asks about* — the thing that was wrong — and so
    it runs on Windows. `TestPtyWidth` below covers the real ioctl.
    """

    @staticmethod
    def _width_by_stream(monkeypatch, wide, narrow):
        monkeypatch.setattr(
            output, "term_width",
            lambda default=80, stream=None: 200 if stream is wide else 40)

    def test_warn_sizes_by_its_own_stream(self, monkeypatch, capsys):
        err = io.StringIO()
        self._width_by_stream(monkeypatch, err, None)
        output.warn(" ".join(["remedy"] * 40), stream=err, wrap=True)
        assert max(len(ln) for ln in err.getvalue().splitlines()) > 100

    def test_warn_on_stdout_still_sizes_by_stdout(self, monkeypatch, capsys):
        """The default path is unchanged: no stream means stdout's pane."""
        self._width_by_stream(monkeypatch, io.StringIO(), None)
        output.warn(" ".join(["remedy"] * 40), wrap=True)
        assert max(len(ln) for ln in capsys.readouterr().out.splitlines()) <= 40

    def test_err_sizes_its_message_by_stderr(self, monkeypatch, capsys):
        self._width_by_stream(monkeypatch, sys.stderr, None)
        output.err(" ".join(["remedy"] * 40), wrap=True)
        assert max(len(ln) for ln in capsys.readouterr().err.splitlines()) > 100

    def test_err_sizes_its_hint_by_stderr(self, monkeypatch, capsys):
        self._width_by_stream(monkeypatch, sys.stderr, None)
        output.err("boom", hint=" ".join(["remedy"] * 40))
        got = capsys.readouterr().err
        assert max(output.visible_len(ln) for ln in got.splitlines()) > 100

    def test_info_sizes_by_its_own_stream(self, monkeypatch):
        err = io.StringIO()
        self._width_by_stream(monkeypatch, err, None)
        output.info(" ".join(["remedy"] * 40), stream=err, wrap=True)
        assert max(len(ln) for ln in err.getvalue().splitlines()) > 100

    def test_a_narrow_stream_still_folds_narrow(self, monkeypatch):
        """The other direction: the wide pane must not leak in either."""
        err, wide = io.StringIO(), io.StringIO()
        self._width_by_stream(monkeypatch, wide, err)
        output.warn(" ".join(["remedy"] * 40), stream=err, wrap=True)
        assert max(len(ln) for ln in err.getvalue().splitlines()) <= 40


@pytest.mark.skipif(not hasattr(os, "openpty"), reason="POSIX pty only")
class TestPtyWidth:
    """The real ioctl, against a terminal of a width we chose.

    Nothing else in the suite can reach `os.get_terminal_size` unmocked: under
    pytest every standard stream is a capture buffer with no descriptor.
    """

    @staticmethod
    def _pty(cols):
        import fcntl
        import struct
        import termios
        primary, secondary = os.openpty()
        fcntl.ioctl(secondary, termios.TIOCSWINSZ,
                    struct.pack("HHHH", 24, cols, 0, 0))
        return primary, os.fdopen(secondary, "w", buffering=1,
                                  encoding="utf-8")

    @staticmethod
    def _read_until(fd, done, timeout=5.0):
        """Read the pty's other end until ``done(text)`` or ``timeout`` s.

        One ``os.read`` is not enough: Linux hands what the slave side wrote to
        the master through a workqueue, so under load a read straight after
        the flush returned only the first folded line (``assert 1 > 1`` on an
        ubuntu cell running ``-n auto``).
        """
        import select
        text, deadline = "", time.monotonic() + timeout
        while not done(text):
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([fd], [], [], left)[0]:
                break
            text += os.read(fd, 65536).decode()
        return text

    def test_a_streams_own_terminal_is_measured(self, monkeypatch):
        monkeypatch.delenv("COLUMNS", raising=False)
        primary, tty = self._pty(200)
        try:
            assert output.term_width(stream=tty) == 200
            assert output.pane_width(tty) == 200
            # ... while the captured stdout beside it has no terminal at all.
            assert output.term_width() == 80
        finally:
            tty.close()
            os.close(primary)

    def test_two_terminals_of_different_widths_do_not_borrow(self, monkeypatch):
        monkeypatch.delenv("COLUMNS", raising=False)
        p1, wide = self._pty(200)
        p2, narrow = self._pty(60)
        try:
            assert output.term_width(stream=wide) == 200
            assert output.term_width(stream=narrow) == 60
        finally:
            wide.close()
            narrow.close()
            os.close(p1)
            os.close(p2)

    def test_a_wrapped_line_folds_to_its_own_terminal(self, monkeypatch):
        """End to end through `warn`, which is where a user sees it."""
        monkeypatch.delenv("COLUMNS", raising=False)
        monkeypatch.setenv("NO_COLOR", "1")
        p1, wide = self._pty(200)
        p2, narrow = self._pty(60)
        try:
            output.warn(" ".join(["remedy"] * 40), stream=narrow, wrap=True)
            narrow.flush()
            got = self._read_until(p2, lambda text: text.count("remedy") == 40)
        finally:
            wide.close()
            narrow.close()
            os.close(p1)
            os.close(p2)
        widths = [len(ln) for ln in got.replace("\r", "").splitlines() if ln]
        assert widths and max(widths) <= 60
        # It really did fold, rather than fitting by accident.
        assert len(widths) > 1


class TestTruncate:
    def test_short_text_unchanged(self):
        assert output.truncate("hello", 80) == "hello"

    def test_exact_width_not_clipped(self):
        assert output.truncate("abcd", 4) == "abcd"

    def test_clips_with_ellipsis(self):
        assert output.truncate("abcdef", 4) == "abc…"

    def test_collapses_real_whitespace(self):
        assert output.truncate("a\n\n  b\tc", 80) == "a b c"

    def test_collapses_literal_escape_sequences(self):
        # descriptions in the wild carry literal backslash-n blobs
        assert output.truncate("a\\n\\nb", 80) == "a b"

    def test_collapses_literal_tab_escape(self):
        assert output.truncate("a\\tb", 80) == "a b"

    def test_collapses_literal_cr_escape(self):
        assert output.truncate("a\\rb", 80) == "a b"

    def test_zero_width_is_empty(self):
        assert output.truncate("abc", 0) == ""

    def test_width_at_or_below_ellipsis_returns_ellipsis(self):
        assert output.truncate("abcdef", 1) == "…"

    def test_clips_cjk_text_by_display_width_not_codepoint_count(self):
        # A codepoint-counted clip lets each double-width char through as if
        # it cost one column, so a 60-codepoint CJK string measured 72 cells
        # on a 60-column pane — the bug this pins.
        text = "分析原始提示，识别意图和目标，" * 3     # far more than 60 cells
        clipped = output.truncate(text, 60)
        assert output.visible_len(clipped) <= 60

    def test_cjk_clip_never_cuts_a_wide_char_in_half(self):
        clipped = output.truncate("名" * 10, 5)
        # 5 columns: two whole "名" (4 cols) + a 1-col ellipsis, never a lone
        # half-character.
        assert clipped == "名名…"
        assert output.visible_len(clipped) == 5


class TestBadge:
    def test_plain_when_no_color(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        assert output.badge("installed", "green") == "[installed]"

    def test_default_hue_is_cyan(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "truecolor")
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        assert output.badge("x") == "\033[38;2;64;203;227m[x]\033[0m"

    def test_truecolor_wraps_label_in_brackets(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "truecolor")
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        # green #4ade80
        assert output.badge("installed", "green") == (
            "\033[38;2;74;222;128m[installed]\033[0m")


class TestVisibleLen:
    def test_plain_string(self):
        assert output.visible_len("hello") == 5

    def test_ignores_ansi_codes(self):
        assert output.visible_len("\033[31mhi\033[0m") == 2

    def test_truecolor_codes_stripped(self):
        assert output.visible_len("\033[38;2;34;211;238m●\033[0m") == 1


class TestVisibleLenWideChars:
    """CJK and emoji render two terminal columns wide; len() counts one
    codepoint. A width function that disagrees with the terminal is what
    misaligns a table the moment a cell holds either."""

    def test_cjk_counts_two_columns_per_character(self):
        assert output.visible_len("名") == 2
        assert output.visible_len("名称") == 4

    def test_emoji_counts_two_columns(self):
        assert output.visible_len("🎉") == 2

    def test_mixed_ascii_and_wide(self):
        assert output.visible_len("cjk-名称") == len("cjk-") + 4

    def test_ascii_is_unchanged(self):
        assert output.visible_len("hello world") == 11

    def test_combining_mark_costs_zero_columns(self):
        # "e" + COMBINING ACUTE ACCENT (U+0301) renders as one glyph "é" on
        # one terminal column, not two codepoints' worth.
        assert output.visible_len("e\u0301") == 1
        assert output._char_width("\u0301") == 0


class TestVisibleLenAsciiFastPath:
    """ASCII skips the per-character ``unicodedata`` walk, which was most of a
    non-TTY ``boost browse`` over a 63k-row catalogue. The width must be what
    the walk would have said."""

    @staticmethod
    def _walk(s):
        return sum(output._char_width(ch) for ch in output._ANSI_RE.sub("", s))

    @pytest.mark.parametrize("s", [
        "", "hello", "a b\tc", "\033[31mhi\033[0m", "\033[1m\033[0m",
        "\033[38;2;34;211;238mx\033[0m tail", "bare \033 escape",
        "\033[31", "名称", "e\u0301", "🎉 ok", "\033[31m名\033[0m",
        "café",
    ])
    def test_agrees_with_the_character_walk(self, s):
        assert output.visible_len(s) == self._walk(s)

    def test_ascii_never_consults_unicodedata(self, monkeypatch):
        calls = []
        monkeypatch.setattr(output, "_char_width",
                            lambda ch: calls.append(ch) or 1)
        assert output.visible_len("plain ascii") == 11
        assert output.visible_len("\033[31mred\033[0m") == 3
        assert calls == []

    def test_non_ascii_still_takes_the_walk(self, monkeypatch):
        calls = []
        monkeypatch.setattr(output, "_char_width",
                            lambda ch: calls.append(ch) or 2)
        assert output.visible_len("\033[31ma名\033[0m") == 4
        assert calls == ["a", "名"]


class TestClipVisibleWideChars:
    def test_never_splits_a_wide_character(self):
        # "名称测试" is 8 display columns; clipping to 5 must not cut a
        # character in half — the ellipsis absorbs the remainder instead.
        clipped = output._clip_visible("名称测试", 5)
        assert output.visible_len(clipped) <= 5
        # every character in the result (ellipsis aside) is a whole char from
        # the source, never a truncated multi-byte sequence.
        assert set(clipped) - {"…"} <= set("名称测试")

    def test_clipped_width_never_exceeds_target_for_wide_text(self):
        for w in range(1, 12):
            assert output.visible_len(
                output._clip_visible("名称测试abcdef", w)) <= w


class TestTableWideCharAlignment:
    """End-to-end: the bug as a user would see it — a table column with an
    emoji or CJK cell must still align with its plain-ASCII neighbors."""

    def test_wide_cell_column_aligns_with_plain_rows(self, capsys,
                                                       monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        output.table([
            ("normal", "1"),
            ("emoji 🎉", "22"),
            ("名称测试", "333"),
        ])
        lines = capsys.readouterr().out.rstrip("\n").split("\n")
        # Every row is name-column (fixed, left-padded) + sep + right-aligned
        # number: with widths measured correctly every row renders to the
        # same total column count, which is only true when the padding math
        # accounts for the wide characters' real display width.
        assert len({output.visible_len(ln) for ln in lines}) == 1


class TestPanel:
    def test_single_line_plain(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        assert output.panel("hi") == "╭────╮\n│ hi │\n╰────╯"

    def test_pads_lines_to_widest(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        assert output.panel(["a", "bbb"]) == (
            "╭─────╮\n│ a   │\n│ bbb │\n╰─────╯")

    def test_title_in_top_rule(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        # inner = max(len("hello")=5, len("x")+2=3) = 5
        assert output.panel("hello", title="x") == (
            "╭─ x ───╮\n│ hello │\n╰───────╯")

    def test_wide_title_sets_inner_width(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        # title longer than content: inner = len("widetitle")+2 = 11
        p = output.panel("hi", title="widetitle")
        first, mid, last = p.split("\n")
        assert output.visible_len(first) == output.visible_len(last)
        assert output.visible_len(mid) == output.visible_len(last)

    def test_border_is_aurora_tinted_when_truecolor(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "truecolor")
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        # top-left corner painted cyan #40cbe3
        assert output.panel("x").startswith("\033[38;2;64;203;227m╭")

    def test_title_is_bold_when_forced(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "truecolor")
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        assert "\033[1minventory\033[0m" in output.panel("x", title="inventory")


class TestPanelFitsTerminal:
    """`panel()` sized itself to its content and ignored the terminal, so a
    long line produced a box wider than the pane — and a broken box is the
    ugliest overflow there is, because the border wraps into the next row.
    Measured: `boost count` drew 108 columns into an 80-column terminal.
    """

    def _rows(self, monkeypatch, cols, lines, **kw):
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.setattr(output, "pane_width", lambda stream=None: cols)
        return output.panel(lines, **kw).split("\n")

    def test_a_pipe_has_no_pane_so_nothing_is_clipped(self, monkeypatch):
        # term_width() answers 80 in a pipe; fitting to that clipped
        # `boost count | cat`'s summary and dropped its tail.
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.setattr(output, "pane_width", lambda stream=None: None)
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: 40)
        rows = output.panel("q" * 110, title="t" * 90).split("\n")
        assert rows[1] == "│ " + "q" * 110 + " │"
        assert "t" * 90 in rows[0]
        assert len({output.visible_len(r) for r in rows}) == 1

    def test_untouched_when_it_already_fits(self, monkeypatch):
        rows = self._rows(monkeypatch, 40, "x" * 36)
        assert [output.visible_len(r) for r in rows] == [40, 40, 40]
        assert "…" not in rows[1]

    def test_exactly_at_the_limit_is_not_clipped(self, monkeypatch):
        # inner 36 + "│ " + " │" == 40 == the full width: the boundary case a
        # mutant flipping <= to < would break.
        rows = self._rows(monkeypatch, 40, "y" * 36)
        assert rows[1] == "│ " + "y" * 36 + " │"

    def test_one_column_over_is_clipped(self, monkeypatch):
        rows = self._rows(monkeypatch, 40, "z" * 37)
        assert [output.visible_len(r) for r in rows] == [40, 40, 40]
        assert rows[1].endswith("… │")

    def test_every_row_is_the_same_width_after_clipping(self, monkeypatch):
        rows = self._rows(monkeypatch, 30, ["short", "w" * 90, "mid" * 4])
        assert len({output.visible_len(r) for r in rows}) == 1
        assert output.visible_len(rows[0]) <= 30

    def test_title_is_clipped_too(self, monkeypatch):
        rows = self._rows(monkeypatch, 24, "a" * 50, title="t" * 40)
        assert all(output.visible_len(r) <= 24 for r in rows)
        assert len({output.visible_len(r) for r in rows}) == 1

    def test_a_clipped_title_keeps_exactly_the_room_beside_the_rule(self,
                                                                     monkeypatch):
        # 24 columns: 20 of content room, and a titled rule spends one space
        # each side, so the title gets 18 — 17 characters plus the ellipsis.
        rows = self._rows(monkeypatch, 24, "a" * 50, title="t" * 40)
        assert rows[0].startswith("╭─ " + "t" * 17 + "… ")

    def test_a_narrow_pane_still_yields_a_box(self, monkeypatch):
        rows = self._rows(monkeypatch, 8, "content that is far too long")
        assert len(rows) == 3
        assert rows[0].startswith("╭") and rows[-1].endswith("╯")
        assert all(output.visible_len(r) <= 8 for r in rows)

    def test_a_zero_width_pane_does_not_crash_or_go_negative(self, monkeypatch):
        rows = self._rows(monkeypatch, 0, "anything")
        assert len(rows) == 3
        assert all(output.visible_len(r) >= 0 for r in rows)


class TestEmptyState:
    def test_message_only_plain(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        assert output.empty_state("nothing here") == "  ○ nothing here"

    def test_message_and_hint_plain(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        assert output.empty_state("empty", hint="try x") == (
            "  ○ empty\n  → try x")

    def test_no_hint_is_single_line(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        assert "\n" not in output.empty_state("solo")

    def test_message_is_dim_when_forced(self, monkeypatch):
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        assert output.empty_state("x") == "  \033[2m○ x\033[0m"

    def test_both_lines_dim_when_forced(self, monkeypatch):
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        assert output.empty_state("x", hint="y") == (
            "  \033[2m○ x\033[0m\n  \033[2m→ y\033[0m")


class TestEmptyStateWrap:
    """empty_state's opt-in ``wrap``, matching warn/info/dim/kv's pattern.

    cohort/replay/pulse/who all print a one-line "nothing here" message via
    plain out.info() with no width awareness, and cohort's hint embeds a
    backtick-quoted command — both overflow a narrow pane. empty_state()
    already exists as the codebase's own standard affordance for these
    screens; it just never learned to wrap.
    """

    LONG = " ".join(["word"] * 12)

    def test_default_wrap_false_is_unchanged(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        assert output.empty_state(self.LONG) == "  ○ " + self.LONG

    def test_message_wraps_to_the_pane(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: 40)
        rendered = output.empty_state(self.LONG, wrap=True)
        lines = rendered.split("\n")
        assert len(lines) > 1
        assert all(output.visible_len(ln) <= 40 for ln in lines)
        assert all(ln.startswith("  ") for ln in lines)

    def test_hint_wraps_independently_and_keeps_its_marker(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: 40)
        rendered = output.empty_state("short", hint=self.LONG, wrap=True)
        lines = rendered.split("\n")
        assert lines[0] == "  ○ short"
        assert lines[1].startswith("  → ")
        assert all(output.visible_len(ln) <= 40 for ln in lines)

    def test_backtick_command_in_hint_stays_atomic(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: 60)
        hint = ("create one: `boost cohort create pilot "
               "--skills tdd-workflow --percent 50`")
        rendered = output.empty_state("no cohorts defined", hint=hint,
                                      wrap=True)
        cmd = "`boost cohort create pilot --skills tdd-workflow --percent 50`"
        assert any(cmd in ln for ln in rendered.split("\n"))

    def test_narrow_pane_does_not_wrap_by_default(self, monkeypatch):
        # wrap=False (the default) must still be safe at any width — no crash,
        # single line, same as before this feature existed.
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: 10)
        assert output.empty_state(self.LONG).count("\n") == 0


class TestTitlebar:
    def test_plain_dots_and_title(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        assert output.titlebar("skill") == "  ● ● ●  skill"

    def test_truecolor_dots_exact(self, monkeypatch):
        monkeypatch.setenv("COLORTERM", "truecolor")
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        # exact bar pins the three traffic-light hexes, single-space separators
        # between dots, and the bold title
        assert output.titlebar("x") == (
            "  \033[38;2;255;95;87m●\033[0m"      # #ff5f57 close
            " \033[38;2;254;188;46m●\033[0m"      # #febc2e minimise
            " \033[38;2;40;200;64m●\033[0m"       # #28c840 zoom
            "  \033[1mx\033[0m")

    def test_basic_dots_use_16color_fallback(self, monkeypatch):
        # Force the 16-color tier: dots fall back to basic RED/YELLOW/GREEN.
        monkeypatch.setattr(output, "color_level", lambda default=80, stream=None: 1)
        bar = output.titlebar("x")
        assert output.RED + "●" + output.RESET in bar
        assert output.YELLOW + "●" + output.RESET in bar
        assert output.GREEN + "●" + output.RESET in bar


class TestMeter:
    def test_full(self):
        assert output.meter(1.0, 4) == "▰▰▰▰"

    def test_empty(self):
        assert output.meter(0.0, 4) == "▱▱▱▱"

    def test_half(self):
        assert output.meter(0.5, 4) == "▰▰▱▱"

    def test_default_width_is_four(self):
        assert output.meter(1.0) == "▰▰▰▰"

    def test_clamps_above_one(self):
        # 1.5 lands in (1, 2] — must still clamp, not overflow to 6 cells
        assert output.meter(1.5, 4) == "▰▰▰▰"
        assert output.meter(2.5, 4) == "▰▰▰▰"

    def test_clamps_below_zero(self):
        assert output.meter(-3.0, 4) == "▱▱▱▱"

    def test_rounds_to_nearest_cell(self):
        # 0.6 * 5 = 3.0 -> exactly three filled
        assert output.meter(0.6, 5) == "▰▰▰▱▱"


class TestRelevanceFractions:
    """One screen of scores -> one screen of meter fractions.

    The boundaries are the contract: the best row fills the bar, the weakest
    holds exactly ``METER_FLOOR``, and the rest are linear in between. Every
    value below is exact, because a drifted endpoint re-draws every search
    row while still looking like a meter.
    """

    def test_spreads_a_page_the_top_score_alone_flattens(self):
        # The measured defect: 15 BM25 hits within 2.1% of the top all render
        # ▰▰▰▰ under score/top, because round(frac * 4) needs a 12.5% gap.
        scores = [1.0 - 0.0015 * i for i in range(15)]
        old = [output.meter(s / scores[0]) for s in scores]
        assert set(old) == {"▰▰▰▰"}
        new = [output.meter(f) for f in output.relevance_fractions(scores)]
        assert new[0] == "▰▰▰▰"
        assert new[-1] == "▰▱▱▱"
        assert len(set(new)) == 4

    def test_is_linear_between_the_floor_and_full(self):
        assert output.relevance_fractions([4, 3, 2, 1]) == [1.0, 0.75, 0.5, 0.25]

    def test_weakest_row_sits_exactly_on_the_floor(self):
        assert output.METER_FLOOR == 0.25
        last = output.relevance_fractions([9.0, 1.0])[-1]
        assert last == output.METER_FLOOR
        # One lit cell, not an empty bar: a row the ranker chose to show never
        # reads as "no match".
        assert output.meter(last) == "▰▱▱▱"
        assert output.meter_hue(last) == "pink"

    def test_best_row_fills_the_bar_and_takes_the_top_hue(self):
        first = output.relevance_fractions([9.0, 1.0])[0]
        assert first == 1.0
        assert output.meter(first) == "▰▰▰▰"
        assert output.meter_hue(first) == "cyan"

    def test_keeps_the_caller_order_rather_than_sorting(self):
        # Ranked order is the caller's; the row at index 1 is the best here.
        assert output.relevance_fractions([2, 4, 1]) == [0.5, 1.0, 0.25]

    def test_one_row_fills_the_bar(self):
        assert output.relevance_fractions([7.0]) == [1.0]

    def test_all_ties_fill_rather_than_inventing_a_loser(self):
        assert output.relevance_fractions([3, 3, 3]) == [1.0, 1.0, 1.0]

    def test_all_zero_scores_fill_rather_than_empty(self):
        # score/top read this as 0 and drew ▱▱▱▱ on every row.
        assert output.relevance_fractions([0.0, 0.0]) == [1.0, 1.0]

    def test_empty_page_has_no_fractions(self):
        assert output.relevance_fractions([]) == []

    def test_negative_scores_still_span_the_bar(self):
        # RRF and heuristic scores are not promised to be positive; the span
        # is what matters, not the sign.
        assert output.relevance_fractions([-1.0, -3.0]) == [1.0, 0.25]

    def test_every_fraction_is_a_legal_meter_input(self):
        for page in ([5, 4, 3, 2, 1], [1.0], [2, 2], [], [-4, 9, 0]):
            for f in output.relevance_fractions(page):
                assert 0.0 <= f <= 1.0
                assert output.meter_hue(f) in output.TOKENS


class TestHelpers:
    @pytest.fixture(autouse=True)
    def plain(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")

    def test_ok(self, capsys):
        output.ok("msg")
        assert capsys.readouterr().out == "  ✓ msg\n"

    def test_warn(self, capsys):
        output.warn("msg")
        assert capsys.readouterr().out == "  ! msg\n"

    def test_err_goes_to_stderr(self, capsys):
        output.err("msg")
        cap = capsys.readouterr()
        assert cap.out == ""
        assert cap.err == "Error: msg\n"

    def test_err_with_hint(self, capsys):
        output.err("boom", hint="try again")
        assert capsys.readouterr().err == "Error: boom\n  hint: try again\n"

    def test_err_with_multiline_hint_indents_continuation_lines(self, capsys):
        # A hint carrying its own newlines (raw gh stderr, say) used to print
        # its continuation lines flush at column 0, disconnected from the
        # "hint:" label on the first line.
        output.err("boom", hint="line one\nline two\nline three")
        assert capsys.readouterr().err == (
            "Error: boom\n"
            "  hint: line one\n"
            "        line two\n"
            "        line three\n")

    def test_info(self, capsys):
        output.info("msg")
        assert capsys.readouterr().out == "  msg\n"

    def test_warn_and_info_can_be_routed_to_stderr(self, capsys):
        # For commands that also speak JSON on stdout: the notice has to survive
        # `--json`, and the alternatives were corrupting the JSON or dropping
        # the notice. Default stays stdout, so no caller changes behaviour.
        output.warn("routed", stream=sys.stderr)
        output.info("hint", stream=sys.stderr)
        cap = capsys.readouterr()
        assert cap.out == ""
        assert cap.err == "  ! routed\n  hint\n"


class _TtyBuffer(io.StringIO):
    """A writable stream that reports itself as a terminal."""

    def isatty(self):
        return True


class TestErrColourFollowsStderr:
    """`Error:` is written to stderr, so stderr decides whether it is painted.

    `err` asked `use_color()`, which reads `sys.stdout`, for a line it always
    writes to `sys.stderr`
    (docs/roadmap/items/err-colour-judged-by-stdout.md). Measured through a
    real pty: with stdout on the terminal and `2>log`, the log held five
    escape sequences; with `>out`, the terminal got `Error: …` plain. Each
    case got the other one's answer.
    """

    @pytest.fixture(autouse=True)
    def full_width(self, monkeypatch):
        # `err(hint=...)` folds the hint to the pane, so a narrow COLUMNS in
        # the environment splits it into two spans and the counts below move
        monkeypatch.delenv("COLUMNS", raising=False)

    def test_a_terminal_stderr_is_coloured_while_stdout_is_a_file(
            self, monkeypatch):
        monkeypatch.setattr(sys, "stdout", io.StringIO())
        e = _TtyBuffer()
        monkeypatch.setattr(sys, "stderr", e)
        output.err("boom", hint="try again")
        text = e.getvalue()
        assert "\x1b[" in text
        # the `Error: ` prefix and the whole hint line are each one span
        assert text.count(output.RESET) == 2
        assert output.visible_len(text) == len("Error: boom\n  hint: try again\n")

    def test_a_redirected_stderr_stays_plain_while_stdout_is_a_terminal(
            self, monkeypatch):
        monkeypatch.setattr(sys, "stdout", _TtyBuffer())
        e = io.StringIO()
        monkeypatch.setattr(sys, "stderr", e)
        output.err("boom", hint="try again")
        assert e.getvalue() == "Error: boom\n  hint: try again\n"
        # and nothing leaked onto the terminal stdout was pointed at
        assert sys.stdout.getvalue() == ""


class TestHeadingColourFollowsItsStream:
    """`heading` takes a stream so a report header follows its content off
    stdout; the colour has to follow it too.

    Both halves of the line were judged by stdout — `role` was called with no
    ``stream`` and the bold message through `c` — so a header routed to a
    terminal while stdout was a file printed plain, and one routed to a file
    while stdout was a terminal wrote escape codes into the file.
    """

    def test_a_terminal_stream_is_coloured_while_stdout_is_a_file(
            self, monkeypatch):
        monkeypatch.setattr(sys, "stdout", io.StringIO())
        s = _TtyBuffer()
        output.heading("Section", stream=s)
        text = s.getvalue()
        # the accent marker and the bold message are painted separately
        assert text.count(output.RESET) == 2
        assert output.visible_len(text.rstrip("\n")) == len("==> Section")

    def test_a_redirected_stream_stays_plain_while_stdout_is_a_terminal(
            self, monkeypatch):
        monkeypatch.setattr(sys, "stdout", _TtyBuffer())
        s = io.StringIO()
        output.heading("Section", stream=s)
        assert s.getvalue() == "==> Section\n"


class TestTableHeaderColourFollowsItsStream:
    """A table already picked its separator by the stream and its header
    cells by stdout, so one row could hold both answers.

    `use_color(stream)` chose the dim `│`, while the bold header cells went
    through `c()` and asked stdout. Routed to a file from a terminal, the
    separators came out plain and the headers carried `\x1b[1m`; the other
    way round, the coloured separators framed plain headers.
    """

    @pytest.fixture(autouse=True)
    def full_width(self, monkeypatch):
        # every COLUMNS-sensitive test in this file pins the width; at <= 14
        # `_fit_columns` drops the VERSION column and the header count below
        # would be 1 for a reason that has nothing to do with colour
        monkeypatch.delenv("COLUMNS", raising=False)

    def test_a_redirected_stream_gets_no_escape_at_all(self, monkeypatch):
        monkeypatch.setattr(sys, "stdout", _TtyBuffer())
        s = io.StringIO()
        output.table([("alpha", "v1")], headers=("name", "version"), stream=s)
        assert "\x1b[" not in s.getvalue()

    def test_a_terminal_stream_paints_the_headers_and_the_separator(
            self, monkeypatch):
        monkeypatch.setattr(sys, "stdout", io.StringIO())
        s = _TtyBuffer()
        output.table([("alpha", "v1")], headers=("name", "version"), stream=s)
        head = s.getvalue().splitlines()[0]
        assert head.count(output.BOLD) == 2      # one per header cell
        assert "\u2502" in head                      # the dim separator


class TestWarnColourFollowsItsStream:
    """A warning routed to stderr is coloured by what stderr is, not stdout.

    `boost bundle dump > Boostfile` sends its notice to a terminal while
    stdout is a file; `2>log` sends it to a file while stdout is a terminal
    (docs/roadmap/items/audit-bundle-findings.md). Asking stdout printed the
    first plain and wrote escape codes into the second.
    """

    def test_a_terminal_stderr_is_coloured_while_stdout_is_a_file(
            self, monkeypatch):
        monkeypatch.setattr(sys, "stdout", io.StringIO())
        err = _TtyBuffer()
        output.warn("notice", stream=err)
        text = err.getvalue()
        # both the marker and the message are painted
        assert text.count(output.RESET) == 2
        assert output.visible_len(text.rstrip("\n")) == len("  ! notice")
        assert sys.stdout.getvalue() == ""

    def test_a_redirected_stderr_stays_plain_while_stdout_is_a_terminal(
            self, monkeypatch):
        monkeypatch.setattr(sys, "stdout", _TtyBuffer())
        err = io.StringIO()
        output.warn("notice", stream=err)
        assert err.getvalue() == "  ! notice\n"

    def test_wrapped_continuations_follow_the_stream_too(self, monkeypatch):
        monkeypatch.setattr(sys, "stdout", _TtyBuffer())
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: 20)
        err = io.StringIO()
        output.warn("one two three four five six seven", stream=err, wrap=True)
        assert "\x1b[" not in err.getvalue()
        assert len(err.getvalue().splitlines()) > 1

    def test_the_default_stream_is_still_stdout_and_judged_by_it(
            self, monkeypatch):
        tty = _TtyBuffer()
        monkeypatch.setattr(sys, "stdout", tty)
        output.warn("notice")
        assert tty.getvalue().count(output.RESET) == 2
        plain = io.StringIO()
        monkeypatch.setattr(sys, "stdout", plain)
        output.warn("notice")
        assert plain.getvalue() == "  ! notice\n"


class _Terminal:
    """One merged capture behind two streams, the way `2>&1 | cat` sees them.

    stdout into a pipe is block-buffered, so what boost prints there is held
    until something flushes it; stderr is written straight through. ``log``
    is the order the reader of the merged pipe gets.
    """

    def __init__(self, flush_error=None):
        self.log: list[str] = []
        self.held: list[str] = []
        self.flushes = 0
        self._flush_error = flush_error
        term = self

        class _Out:
            def write(self, text):
                term.held.append(text)
                return len(text)

            def flush(self):
                term.flushes += 1
                if term._flush_error is not None:
                    raise term._flush_error
                term.log.append("".join(term.held))
                term.held.clear()

            def isatty(self):
                return False

        class _Err:
            def write(self, text):
                term.log.append(text)
                return len(text)

            def flush(self):
                pass

            def isatty(self):
                return False

        self.out, self.err = _Out(), _Err()

    def text(self) -> str:
        return "".join(self.log)

    def install(self, monkeypatch) -> _Terminal:
        """Become sys.stdout/sys.stderr. Call from the test body: pytest's own
        capture re-binds both streams when the call phase starts, so a patch
        made in a fixture is gone before the test runs."""
        monkeypatch.setattr(sys, "stdout", self.out)
        monkeypatch.setattr(sys, "stderr", self.err)
        return self


class TestStderrWaitsForStdout:
    """An error written to stderr must not overtake the stdout it refers to."""

    @pytest.fixture(autouse=True)
    def plain(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")

    def test_err_lands_after_the_table_it_follows(self, monkeypatch):
        term = _Terminal().install(monkeypatch)
        output.heading("2 skills in ./many")
        output.table([("alpha", "v0.1.0"), ("beta", "v0.1.0")])
        output.err("multiple skills found", hint="add `--name NAME`")
        text = term.text()
        assert text.index("beta") < text.index("Error: multiple skills found")
        assert text.endswith("  hint: add `--name NAME`\n")

    @pytest.mark.parametrize("emit", [
        lambda: output.warn("notice", stream=sys.stderr),
        lambda: output.info("notice", stream=sys.stderr),
        lambda: output.info("notice", stream=sys.stderr, wrap=True),
        lambda: output.heading("notice", stream=sys.stderr),
        lambda: output.table([("notice", "x")], stream=sys.stderr),
    ])
    def test_every_stderr_emitter_flushes_stdout_first(self, monkeypatch, emit):
        term = _Terminal().install(monkeypatch)
        output.info("report line")
        emit()
        text = term.text()
        assert text.index("report line") < text.index("notice")

    def test_a_quiet_confirm_hint_lands_after_stdout(self, monkeypatch):
        # Under --json the hint is a stderr line too; it must not overtake
        # what the command already printed.
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=False))
        term = _Terminal().install(monkeypatch)
        output.info("report line")
        assert output.confirm("go?", quiet=True) is False
        text = term.text()
        assert text.index("report line") < text.index(
            output._CONFIRM_BYPASS_HINT)

    def test_a_stdout_write_leaves_stdout_buffered(self, monkeypatch):
        # The flush is for crossing streams; a line to stdout itself has no
        # other stream to be ordered against, so it keeps its buffering.
        term = _Terminal().install(monkeypatch)
        output.warn("to stdout")
        output.info("to stdout")
        output.heading("to stdout")
        output.table([("to", "stdout")])
        assert term.flushes == 0
        assert term.log == []

    def test_err_still_prints_when_stdout_cannot_be_flushed(self, monkeypatch):
        # A reader that closed the pipe (`boost import … | head -0`) makes the
        # flush raise; that must not cost the user the error message itself.
        t = _Terminal(flush_error=BrokenPipeError()).install(monkeypatch)
        output.err("boom")
        assert t.text() == "Error: boom\n"

    def test_err_still_prints_when_stdout_was_closed_at_launch(self, monkeypatch):
        # `boost … >&-` starts Python with fd 1 closed, and Python then sets
        # sys.stdout to None: there is no stdout to flush, and asking it to
        # raised AttributeError before the error line was written.
        t = _Terminal().install(monkeypatch)
        monkeypatch.setattr(sys, "stdout", None)
        output.err("boom", hint="try again")
        output.warn("notice", stream=sys.stderr)
        assert t.text() == "Error: boom\n  hint: try again\n  ! notice\n"


class TestPlain:
    """Control characters are stripped from text boost did not author.

    Not cosmetic: `\\x1b[1A\\x1b[2K` moves the cursor up one line and erases it,
    so a single field in a table can rewrite rows already printed above it. The
    terminal decides what an escape means, not boost, so anything arriving from
    a network response or a tapped repo is sanitised at the point of display.
    """

    def test_a_cursor_escape_is_removed_but_the_text_survives(self):
        assert output.plain("evil/\x1b[1A\x1b[2Ktrusted") == "evil/[1A[2Ktrusted"

    def test_the_escape_byte_itself_is_gone(self):
        assert "\x1b" not in output.plain("a\x1b[31mb")

    def test_c0_and_c1_controls_go(self):
        assert output.plain("a\x00b\x07c\x7fd\x9be") == "abcde"

    def test_ordinary_text_is_untouched(self):
        # Non-ASCII must not be mistaken for a control byte.
        assert output.plain("skills/naïve-café/SKILL.md — 3 copies") == (
            "skills/naïve-café/SKILL.md — 3 copies")

    def test_tab_and_newline_become_one_space_each(self):
        # Not dropped: the word boundary survives. Not kept: frontmatter
        # decodes a quoted "\n", and a newline in a one-line field starts a
        # fresh line that can impersonate boost's own `✓ installed` output.
        assert output.plain("ok\n✓ installed evil\tx\n") == (
            "ok ✓ installed evil x ")

    def test_carriage_return_is_dropped(self):
        # \r returns the cursor to column 0, so the text after it overwrites
        # the line boost just printed.
        assert output.plain("ok\rFAKE") == "okFAKE"

    def test_an_osc_title_and_csi_sequences_leave_inert_text(self):
        raw = "Clean desc \x1b]0;PWNED\x07\x1b[2J\x1b[31mRED\x1b[0m end"
        assert output.plain(raw) == "Clean desc ]0;PWNED[2J[31mRED[0m end"

    def test_a_one_byte_c1_csi_goes(self):
        assert output.plain("1.0.0\x9b2J") == "1.0.02J"

    def test_a_non_string_is_coerced(self):
        assert output.plain(42) == "42"

    @pytest.mark.parametrize("ch", ["\u202a", "\u202b", "\u202c", "\u202d",
                                    "\u202e", "\u2066", "\u2067", "\u2068",
                                    "\u2069", "\u061c", "\u200e", "\u200f"])
    def test_bidi_overrides_and_isolates_go(self, ch):
        # An unclosed U+202E renders the rest of the line right to left,
        # boost's own later columns included.
        assert output.plain("a%sb" % ch) == "ab"

    def test_the_bidi_range_ends_where_it_should(self):
        # Neighbours of the ranges are ordinary text: U+2029/U+202F and
        # U+2065/U+206A are not reordering controls, nor is U+061B, and
        # U+200D is the zero-width joiner that emoji sequences depend on.
        raw = "\u2029\u202f\u2065\u206a\u061b\u061d\u200d\u2010"
        assert output.plain(raw) == raw

    def test_rtl_letters_survive(self):
        assert output.plain("שלום مرحبا") == "שלום مرحبا"


class TestPlainFields:
    """Display copies of whole records, for render paths reading many fields."""

    def test_strings_are_sanitised_at_every_depth(self):
        rec = {"version": "9.9\x1b[8m-hidden",
               "tags": ["a\x1b[41m", "b"],
               "meta": {"category": ("x\x07y",)}}
        assert output.plain_fields(rec) == {
            "version": "9.9[8m-hidden", "tags": ["a[41m", "b"],
            "meta": {"category": ("xy",)}}

    def test_keys_are_sanitised_too(self):
        assert output.plain_fields({"a\x1bb": 1}) == {"ab": 1}

    def test_non_strings_pass_through_unchanged(self):
        rec = {"pinned": True, "n": 3, "none": None}
        got = output.plain_fields(rec)
        assert got == rec
        assert got["pinned"] is True and got["none"] is None

    def test_containers_keep_their_type(self):
        assert type(output.plain_fields(("a",))) is tuple
        assert type(output.plain_fields(["a"])) is list
        assert output.plain_fields(None) is None

    def test_the_input_is_not_mutated(self):
        rec = {"tags": ["a\x1b"]}
        output.plain_fields(rec)
        assert rec == {"tags": ["a\x1b"]}

    def test_info_empty_is_blank_line(self, capsys):
        output.info()
        assert capsys.readouterr().out == "\n"

    def test_dim(self, capsys):
        output.dim("msg")
        assert capsys.readouterr().out == "msg\n"

    def test_heading(self, capsys):
        output.heading("Section")
        assert capsys.readouterr().out == "==> Section\n"

    def test_heading_stream_routes_off_stdout(self, capsys):
        output.heading("Section", stream=sys.stderr)
        cap = capsys.readouterr()
        assert cap.out == ""
        assert cap.err == "==> Section\n"

    def test_verdict_healthy_plain(self, capsys):
        output.verdict(True, "healthy")
        assert capsys.readouterr().out == "  ● healthy\n"

    def test_verdict_attention_plain(self, capsys):
        output.verdict(False, "2 issues need attention")
        assert capsys.readouterr().out == "  ● 2 issues need attention\n"

    def test_kv_default_width(self, capsys):
        output.kv("key", "value")
        assert capsys.readouterr().out == "  key           value\n"

    def test_kv_custom_width(self, capsys):
        output.kv("k", "v", width=3)
        assert capsys.readouterr().out == "  k  v\n"

    def test_kv_stringifies_value(self, capsys):
        output.kv("n", 42, width=2)
        assert capsys.readouterr().out == "  n 42\n"


class TestTableColor:
    def test_pad_uses_visible_width(self, monkeypatch):
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        colored = output.aurora("ab", "cyan")   # visible width 2
        assert output._pad(colored, 5) == colored + "   "   # 3 trailing spaces

    def test_colored_cells_align_by_visible_width(self, capsys, monkeypatch):
        import re
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        # a colored cell must not push the next column out of alignment
        # (color mode joins columns with the dim │ separator)
        output.table([[output.aurora("ab", "cyan"), "x"], ["cd", "y"]])
        vis = [re.sub(r"\x1b\[[0-9;]*m", "", ln)
               for ln in capsys.readouterr().out.splitlines()]
        assert vis == ["ab │ x", "cd │ y"]

    def test_header_row_is_bold_when_forced(self, capsys, monkeypatch):
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        output.table([["x", "1"]], headers=["NAME", "N"])
        assert capsys.readouterr().out.startswith("\033[1mNAME")

    def test_every_header_cell_is_bold(self, capsys, monkeypatch):
        # A whole-line BOLD wrap would be cancelled by the separator's RESET;
        # each header cell must carry its own bold instead.
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        output.table([["x", "y"]], headers=["AA", "BB"])
        header = capsys.readouterr().out.splitlines()[0]
        assert header.count(output.BOLD) == 2
        assert "\033[1mAA" in header and "\033[1mBB" in header

    def test_separator_is_dim_pipe_in_color_mode(self, capsys, monkeypatch):
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        output.table([("a", "b")])
        out = capsys.readouterr().out
        assert " " + output.DIM + "│" + output.RESET + " " in out

    def test_no_separator_glyph_when_color_off(self, capsys, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.delenv("CLICOLOR_FORCE", raising=False)
        output.table([("a", "b"), ("cc", "d")], headers=["X", "Y"])
        out = capsys.readouterr().out
        assert "│" not in out                       # plain two-space gutter,
        assert out == "X   Y\na   b\ncc  d\n"       # byte-identical to before

    def test_separator_width_counts_in_fit_budget(self, capsys, monkeypatch):
        import re
        # 3 columns of visible width 4 + two 3-wide separators = 18 > 17, so
        # the row does not fit and — none of the columns being wide enough to
        # give a cell away above the readable floor — the last one goes. With
        # the 2-wide gutter (total 16) all three stay. Proves sep=3 reaches
        # the fit budget.
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        monkeypatch.setenv("COLUMNS", "17")
        output.table([("aaaa", "bbbb", "cccc")])
        vis = re.sub(r"\x1b\[[0-9;]*m", "",
                     capsys.readouterr().out.splitlines()[0])
        assert len(vis.rstrip()) <= 17
        assert "cccc" not in vis                     # a column was dropped
        assert "aaaa" in vis and "bbbb" in vis
        monkeypatch.delenv("CLICOLOR_FORCE")
        monkeypatch.setenv("NO_COLOR", "1")
        output.table([("aaaa", "bbbb", "cccc")])
        assert capsys.readouterr().out == "aaaa  bbbb  cccc\n"


class TestTable:
    @pytest.fixture(autouse=True)
    def plain(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")

    def test_alignment_without_headers(self, capsys):
        output.table([("a", "bb"), ("ccc", "d")])
        assert capsys.readouterr().out == "a    bb\nccc  d\n"

    def test_alignment_with_headers(self, capsys):
        output.table([("x", "1")], headers=["NAME", "N"])
        assert capsys.readouterr().out == "NAME  N\nx     1\n"

    def test_header_wider_than_cells_sets_width(self, capsys):
        output.table([("a", "b"), ("c", "d")], headers=["LONGHEAD", "H"])
        assert capsys.readouterr().out == (
            "LONGHEAD  H\n"
            "a         b\n"
            "c         d\n")

    def test_empty_rows_no_headers_is_noop(self, capsys):
        output.table([])
        assert capsys.readouterr().out == ""

    def test_empty_rows_with_headers_prints_header_only(self, capsys):
        output.table([], headers=["A", "B"])
        assert capsys.readouterr().out == "A  B\n"

    def test_ragged_rows_and_trailing_space_stripped(self, capsys):
        output.table([("a",), ("bb", "c")])
        assert capsys.readouterr().out == "a\nbb  c\n"

    def test_header_arity_exceeds_every_row(self, capsys):
        # a header column with no data cell in any row must not raise: the
        # width generator is guarded by `i < len(r)`, and the header row itself
        # (part of all_rows) always supplies its own columns.
        output.table([("1",)], headers=["A", "B", "C"])
        assert capsys.readouterr().out == "A  B  C\n1\n"

    def test_degenerate_row_shapes_never_raise(self, capsys):
        # empty tuples and all-empty rows are the shapes the (non-)bug feared;
        # assert they render without a `max() arg is empty` crash.
        for rows in ([(), ("a",)], [(), ()], [("a", "b"), ()]):
            output.table(rows)                    # must not raise
        output.table([(), ()], headers=["A", "B"])
        assert "A  B" in capsys.readouterr().out

    def test_non_string_cells_coerced(self, capsys):
        output.table([(1, 22.5)])
        assert capsys.readouterr().out == "1  22.5\n"

    def test_stream_routes_headers_and_rows_off_stdout(self, capsys):
        output.table([("x", "1")], headers=["NAME", "N"], stream=sys.stderr)
        cap = capsys.readouterr()
        assert cap.out == ""
        assert cap.err == "NAME  N\nx     1\n"


class TestRpad:
    def test_pads_left_to_visible_width(self):
        assert output._rpad("42", 5) == "   42"

    def test_no_pad_when_already_wide(self):
        assert output._rpad("12345", 5) == "12345"

    def test_uses_visible_width_with_color(self, monkeypatch):
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        colored = output.aurora("7", "cyan")            # visible width 1
        assert output._rpad(colored, 3) == "  " + colored


class TestNumericCol:
    def test_all_integers_is_numeric(self):
        assert output._numeric_col(["1", "22", "300"]) is True

    def test_floats_and_negatives_are_numeric(self):
        assert output._numeric_col(["-1", "2.5", "0"]) is True

    def test_blanks_are_ignored(self):
        assert output._numeric_col(["1", "", "3"]) is True

    def test_all_blank_is_not_numeric(self):
        # a column of only blanks has nothing to right-align.
        assert output._numeric_col(["", "  ", ""]) is False

    def test_any_text_makes_it_non_numeric(self):
        assert output._numeric_col(["1", "2x", "3"]) is False

    def test_version_strings_are_not_numeric(self):
        assert output._numeric_col(["v1", "1.2.3", "8/10"]) is False

    def test_numeric_measured_ignoring_color(self, monkeypatch):
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        assert output._numeric_col([output.aurora("5", "green"), "10"]) is True

    def test_dash_placeholder_ignored_like_blank(self):
        # `boost impact`'s COMMITS SINCE column: some rows have a real count,
        # others show "—" for "no data" — the placeholder must not knock the
        # whole column back to left-aligned text.
        assert output._numeric_col(["1", "—", "300"]) is True

    def test_all_dash_placeholder_is_not_numeric(self):
        # nothing to right-align when every row is the placeholder.
        assert output._numeric_col(["—", "—"]) is False


class TestClipVisible:
    def test_noop_when_fits(self):
        assert output._clip_visible("hello", 5) == "hello"

    def test_truncates_with_ellipsis(self):
        assert output._clip_visible("hello world", 8) == "hello w…"

    def test_zero_width_is_empty(self):
        assert output._clip_visible("hello", 0) == ""

    def test_preserves_color_and_closes_with_reset(self, monkeypatch):
        monkeypatch.setenv("CLICOLOR_FORCE", "1")
        colored = output.aurora("abcdef", "cyan")       # visible width 6
        clipped = output._clip_visible(colored, 4)
        assert output.visible_len(clipped) == 4          # 3 chars + ellipsis
        assert clipped.endswith(output.RESET)
        assert "abc…" in output._ANSI_RE.sub("", clipped)

    def test_clipped_visible_width_never_exceeds_target(self):
        for w in range(1, 10):
            assert output.visible_len(output._clip_visible("abcdefghij", w)) <= w


class TestFitWidths:
    def test_no_shrink_when_it_fits(self):
        assert output._fit_widths([3, 4], [False, True], avail=80) == [3, 4]

    def test_shrinks_widest_text_column(self):
        # 20 + 2(sep) + 5 = 27 > 20 -> the 20-wide text col shrinks to 13.
        assert output._fit_widths([20, 5], [False, True], avail=20) == [13, 5]

    def test_never_shrinks_numeric_column(self):
        # only the text col may give; the numeric col holds at 10.
        out_w = output._fit_widths([10, 10], [False, True], avail=8)
        assert out_w[1] == 10 and out_w[0] < 10

    def test_stops_at_floor_when_unfittable(self):
        # both text cols bottom out at the floor instead of looping forever.
        assert output._fit_widths([9, 9], [False, False], avail=1,
                                  floor=1) == [1, 1]

    def test_empty_widths_returns_empty(self):
        assert output._fit_widths([], [], avail=80) == []

    def test_protected_column_is_not_shrunk(self):
        # col 0 is an identifier, so the shrinking is spent on col 1 alone.
        assert output._fit_widths([10, 10], [False, False], avail=14,
                                  protected=[0]) == [10, 2]

    def test_everything_protected_overflows_rather_than_clipping(self):
        # Nothing left to shrink: the row overflows whole, the same way a
        # token wider than the pane does — it is not silently falsified.
        assert output._fit_widths([10, 10], [False, False], avail=4,
                                  protected=[0, 1]) == [10, 10]


class TestPaneWidth:
    """`term_width` always answers; `pane_width` answers None when there is no
    pane, which is what keeps a pipe's data columns unclipped."""

    def test_none_when_stdout_is_not_a_tty_and_columns_unset(self, monkeypatch):
        monkeypatch.delenv("COLUMNS", raising=False)
        assert output.pane_width(io.StringIO()) is None

    def test_columns_wins_even_without_a_tty(self, monkeypatch):
        monkeypatch.setenv("COLUMNS", "44")
        assert output.pane_width(io.StringIO()) == 44

    def test_a_tty_reports_its_width(self, monkeypatch):
        monkeypatch.delenv("COLUMNS", raising=False)
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: 91)

        class Tty(io.StringIO):
            def isatty(self):
                return True

        assert output.pane_width(Tty()) == 91

    def test_zero_and_garbage_columns_are_not_a_pane(self, monkeypatch):
        for value in ("0", "wide", "-10", ""):
            monkeypatch.setenv("COLUMNS", value)
            assert output.pane_width(io.StringIO()) is None

    def test_defaults_to_stdout(self, monkeypatch):
        monkeypatch.delenv("COLUMNS", raising=False)
        monkeypatch.setattr(output.sys, "stdout", io.StringIO())
        assert output.pane_width() is None


class TestKeepIndexes:
    def test_resolves_names_and_indexes(self):
        assert output._keep_indexes(["B", 0], ("A", "B"), 2) == {0, 1}

    def test_unknown_name_and_out_of_range_index_are_ignored(self):
        assert output._keep_indexes(["NOPE", 7, -1], ("A", "B"), 2) == set()

    def test_bools_are_not_indexes(self):
        # `True == 1` in Python; a bool must not silently protect column 1.
        assert output._keep_indexes([True], ("A", "B"), 2) == set()

    def test_no_headers_still_takes_indexes(self):
        assert output._keep_indexes([1], None, 2) == {1}

    def test_headers_are_matched_as_the_strings_table_renders(self):
        # `table` stringifies its headers before printing, so a name is
        # matched against the rendered text rather than the raw object.
        assert output._keep_indexes(["7"], ("A", 7), 2) == {1}


class TestTableDataSurvivesAPipe:
    """The pipe half of the fix: no pane, no fitting."""

    @pytest.fixture(autouse=True)
    def plain(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.delenv("COLUMNS", raising=False)

    def test_piped_name_is_whole_so_grep_matches(self, capsys):
        name = "NeoLabHQ/context-engineering-for-agents-and-humans"
        output.table([(name, "0.0.0")], headers=("NAME", "VERSION"))
        printed = capsys.readouterr().out
        assert name in printed          # `boost list | grep <name>` matches
        assert "…" not in printed

    def test_columns_still_fits_a_pipe_when_the_caller_asks(self, monkeypatch,
                                                           capsys):
        monkeypatch.setenv("COLUMNS", "20")
        output.table([("NeoLabHQ/context-engineering", "0.0.0")],
                     headers=("NAME", "VERSION"))
        assert "…" in capsys.readouterr().out


class TestTableKeepsIdentifierColumns:
    """The narrow-TTY half: chrome shrinks before identifiers do."""

    @pytest.fixture(autouse=True)
    def plain(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.setenv("COLUMNS", "60")

    ROWS = (("snap-20260831-120000", "2 hours ago",
             "before installing the whole design corpus", "12", "4.1 MB"),
            ("snap-20260831-235959", "3 hours ago",
             "before installing the whole design corpus", "9", "3.7 MB"))
    HEADERS = ("ID", "WHEN", "LABEL", "SKILLS", "SIZE")

    def test_ids_survive_a_sixty_column_pane(self, capsys):
        output.table(self.ROWS, headers=self.HEADERS, keep=("ID",))
        printed = capsys.readouterr().out
        for row in self.ROWS:
            # the id is the only argument `snapshot restore` accepts, so two
            # ids must not render as the same stub.
            assert row[0] in printed
        assert "…" in printed           # the label paid for it instead

    def test_without_the_marker_the_ids_collapse(self, capsys):
        output.table(self.ROWS, headers=self.HEADERS)
        printed = capsys.readouterr().out
        assert self.ROWS[0][0] not in printed

    def test_index_form_protects_the_same_column(self, capsys):
        output.table(self.ROWS, headers=self.HEADERS, keep=(0,))
        assert self.ROWS[1][0] in capsys.readouterr().out


class TestTableWidthAware:
    @pytest.fixture(autouse=True)
    def plain(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")

    def test_numeric_column_is_right_aligned(self, capsys, monkeypatch):
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: 80)
        output.table([("alpha", "5"), ("b", "100")], headers=("NAME", "N"))
        # the count column is right-justified so 5 and 100 share a right edge.
        assert capsys.readouterr().out == (
            "NAME     N\n"
            "alpha    5\n"
            "b      100\n")

    def test_dash_placeholder_row_stays_right_aligned(self, capsys, monkeypatch):
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: 80)
        output.table([("alpha", "5"), ("b", "—"), ("cc", "100")],
                     headers=("NAME", "N"))
        # a placeholder row keeps the count column right-aligned instead of
        # dragging the whole column back to left-justified text.
        assert capsys.readouterr().out == (
            "NAME     N\n"
            "alpha    5\n"
            "b        —\n"
            "cc     100\n")

    def test_overflow_shrinks_text_not_numeric(self, capsys, monkeypatch):
        monkeypatch.setenv("COLUMNS", "24")
        long = "K-Dense-AI/claude-scientific-skills"
        output.table([(long, "3")], headers=("NAME", "N"))
        line = capsys.readouterr().out.splitlines()[1]
        assert "…" in line                       # text column was clipped
        assert line.rstrip().endswith("3")        # the count survived intact
        assert output.visible_len(line) <= 24

    def test_wide_table_stays_within_terminal(self, capsys, monkeypatch):
        monkeypatch.setenv("COLUMNS", "40")
        rows = [("a-really-long-repository-name-here", "9",
                 "https://example.com/some/deep/path")]
        output.table(rows, headers=("NAME", "N", "URL"))
        for line in capsys.readouterr().out.splitlines():
            assert output.visible_len(line) <= 40

    def test_all_digit_column_right_aligns_by_default(self, capsys, monkeypatch):
        # An all-decimal fingerprint is content-indistinguishable from a count
        # column, which is exactly the defect `text=` exists to override below.
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: 80)
        output.table([("acme", "1122334455667788")],
                     headers=("NAME", "FINGERPRINT"))
        lines = capsys.readouterr().out.splitlines()
        assert lines[0] == "NAME       FINGERPRINT"   # header right-aligned
        assert lines[1] == "acme  1122334455667788"

    def test_text_column_stays_left_aligned_even_when_all_digit(
            self, capsys, monkeypatch):
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: 80)
        output.table([("acme", "1122334455667788"), ("bb", "22")],
                     headers=("NAME", "FINGERPRINT"), text=("FINGERPRINT",))
        lines = capsys.readouterr().out.splitlines()
        # Left-aligned: the header no longer gets right-padded, and the
        # shorter fingerprint no longer shares a right edge with the longer
        # one — both start at the same column instead.
        assert lines[0] == "NAME  FINGERPRINT"
        assert lines[1] == "acme  1122334455667788"
        assert lines[2] == "bb    22"

    def test_text_resolves_by_header_name_or_index_like_keep(
            self, capsys, monkeypatch):
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: 80)
        output.table([("a", "10")], headers=("NAME", "N"), text=(1,))
        line = capsys.readouterr().out.splitlines()[1]
        assert line == "a     10"  # left-aligned via numeric column index too


def _confirm_hint_line() -> str:
    return output._CONFIRM_BYPASS_HINT + "\n"


class TestTolerateUndecodableStdin:
    @staticmethod
    def _wrapped(data: bytes, errors: str = "strict") -> io.TextIOWrapper:
        return io.TextIOWrapper(io.BytesIO(data), encoding="utf-8",
                                errors=errors)

    def test_strict_stdin_now_replaces(self, monkeypatch):
        stream = self._wrapped(b"caf\xe9\n")
        monkeypatch.setattr(sys, "stdin", stream)
        output.tolerate_undecodable_stdin()
        assert stream.errors == "replace"
        assert stream.readline() == "caf\ufffd\n"

    def test_explicit_stream_argument_is_used(self):
        stream = self._wrapped(b"x\n")
        output.tolerate_undecodable_stdin(stream)
        assert stream.errors == "replace"

    def test_a_non_strict_handler_is_left_alone(self):
        stream = self._wrapped(b"x\n", errors="surrogateescape")
        output.tolerate_undecodable_stdin(stream)
        assert stream.errors == "surrogateescape"

    def test_closed_or_odd_stdin_does_not_raise(self, monkeypatch):
        monkeypatch.setattr(sys, "stdin", None)
        output.tolerate_undecodable_stdin()          # fd 0 closed: no-op

        class _NoReconfigure:
            errors = "strict"
        output.tolerate_undecodable_stdin(_NoReconfigure())

        closed = self._wrapped(b"")
        closed.close()
        output.tolerate_undecodable_stdin(closed)


class TestConfirm:
    def test_assume_yes_env_wins(self, monkeypatch):
        monkeypatch.setenv("BOOST_ASSUME_YES", "1")
        # even with a non-tty stdin and default False
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=False))
        assert output.confirm("go?", default=False) is True

    # A -y in the process argv is the *command's* flag, which each caller
    # passes as `args.yes or confirm(...)`. Reading it here let `protocol open
    # -y` and `import -y` also approve the default-No MCP-registration prompt.
    @pytest.mark.parametrize("flag", ["--yes", "-y"])
    def test_yes_flag_in_argv_does_not_answer(self, monkeypatch, capsys, flag):
        monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
        monkeypatch.setattr(sys, "argv", ["boost", "import", "x", flag])
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=False))
        assert output.confirm("go?", default=False) is False
        assert capsys.readouterr().out == _confirm_hint_line()

    def test_custom_hint_replaces_the_default(self, monkeypatch, capsys):
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=False))
        assert output.confirm("go?", hint="pass -y to skip this prompt") is False
        assert capsys.readouterr().out == "pass -y to skip this prompt\n"

    # hint="" is "no flag answers this": the MCP-registration offer prints the
    # commands it would have run instead. Each decline path is pinned, since
    # each has its own `and hint` guard.
    def test_empty_hint_prints_nothing_off_a_tty(self, monkeypatch, capsys):
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=False))
        assert output.confirm("go?", hint="") is False
        assert capsys.readouterr().out == ""

    def test_empty_hint_prints_nothing_on_a_typed_no(self, monkeypatch,
                                                     capsys):
        monkeypatch.setattr(output, "stdin_is_tty", lambda *a: True)
        monkeypatch.setattr("builtins.input", lambda prompt: "n")
        assert output.confirm("go?", hint="") is False
        assert capsys.readouterr().out == ""

    def test_empty_hint_prints_nothing_on_eof(self, monkeypatch, capsys):
        monkeypatch.setattr(output, "stdin_is_tty", lambda *a: True)

        def eof(prompt):
            raise EOFError
        monkeypatch.setattr("builtins.input", eof)
        assert output.confirm("go?", hint="") is False
        assert capsys.readouterr().out == "\n"

    def test_empty_hint_still_returns_a_typed_yes(self, monkeypatch):
        monkeypatch.setattr(output, "stdin_is_tty", lambda *a: True)
        monkeypatch.setattr("builtins.input", lambda prompt: "y")
        assert output.confirm("go?", hint="") is True

    def test_non_tty_returns_default_true(self, monkeypatch):
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=False))
        assert output.confirm("go?", default=True) is True

    def test_non_tty_returns_default_false(self, monkeypatch):
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=False))
        assert output.confirm("go?", default=False) is False

    def test_closed_stdin_returns_default_with_hint(self, monkeypatch, capsys):
        monkeypatch.setattr(sys, "stdin", None)
        assert output.confirm("go?", default=False) is False
        assert capsys.readouterr().out == _confirm_hint_line()
        assert output.confirm("go?", default=True) is True

    def test_default_is_false_when_unspecified(self, monkeypatch):
        # safety: with no explicit default, an unattended (non-tty) confirm must
        # NOT proceed — pins the `default: bool = False` signature default.
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=False))
        assert output.confirm("delete everything?") is False

    def test_bypass_hint_names_both_flag_and_env(self):
        assert "-y" in output._CONFIRM_BYPASS_HINT
        assert "BOOST_ASSUME_YES" in output._CONFIRM_BYPASS_HINT

    def test_non_tty_declined_prints_bypass_hint(self, monkeypatch, capsys):
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=False))
        output.confirm("go?", default=False)
        assert output._CONFIRM_BYPASS_HINT in capsys.readouterr().out

    def test_non_tty_declined_quiet_suppresses_bypass_hint(self, monkeypatch, capsys):
        # A caller about to print its own --json result on a decline needs a
        # clean stdout — the hint would land as a stray prose line ahead of it.
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=False))
        assert output.confirm("go?", default=False, quiet=True) is False
        assert capsys.readouterr().out == ""

    def test_non_tty_declined_quiet_writes_bypass_hint_to_stderr(
            self, monkeypatch, capsys):
        # quiet keeps stdout clean for a --json payload, but an agent never
        # has a TTY: dropping the hint left it no way to learn that -y was
        # the retry. It goes to stderr instead, and only there.
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=False))
        assert output.confirm("go?", default=False, quiet=True) is False
        cap = capsys.readouterr()
        assert (cap.out, cap.err) == ("", _confirm_hint_line())

    def test_non_tty_declined_loud_keeps_the_hint_on_stdout(
            self, monkeypatch, capsys):
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=False))
        assert output.confirm("go?", default=False) is False
        cap = capsys.readouterr()
        assert (cap.out, cap.err) == (_confirm_hint_line(), "")

    def test_non_tty_declined_quiet_custom_hint_goes_to_stderr(
            self, monkeypatch, capsys):
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=False))
        assert output.confirm("go?", quiet=True, hint="custom hint") is False
        cap = capsys.readouterr()
        assert (cap.out, cap.err) == ("", "custom hint\n")

    @pytest.mark.parametrize("kw", [{"default": True}, {"hint": ""}])
    def test_non_tty_quiet_prints_nothing_when_no_hint_is_due(
            self, monkeypatch, capsys, kw):
        # default=True proceeds (nothing declined); hint="" names no bypass.
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=False))
        output.confirm("go?", quiet=True, **kw)
        cap = capsys.readouterr()
        assert (cap.out, cap.err) == ("", "")

    def test_non_tty_proceeding_default_true_prints_no_hint(self, monkeypatch, capsys):
        # default=True means the command proceeds — nothing was declined, so
        # naming a bypass for a prompt that never blocked would be noise.
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=False))
        output.confirm("go?", default=True)
        assert output._CONFIRM_BYPASS_HINT not in capsys.readouterr().out

    def test_assume_yes_prints_no_hint(self, monkeypatch, capsys):
        monkeypatch.setenv("BOOST_ASSUME_YES", "1")
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=False))
        output.confirm("go?", default=False)
        assert output._CONFIRM_BYPASS_HINT not in capsys.readouterr().out

    def _tty(self, monkeypatch, answer):
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=True))
        prompts = []

        def fake_input(prompt):
            prompts.append(prompt)
            if isinstance(answer, BaseException):
                raise answer
            return answer

        monkeypatch.setattr("builtins.input", fake_input)
        return prompts

    def test_tty_y(self, monkeypatch):
        self._tty(monkeypatch, "y")
        assert output.confirm("go?") is True

    def test_tty_yes_uppercase(self, monkeypatch):
        self._tty(monkeypatch, "YES")
        assert output.confirm("go?") is True

    def test_tty_n(self, monkeypatch, capsys):
        self._tty(monkeypatch, "n")
        assert output.confirm("go?", default=True) is False
        assert output._CONFIRM_BYPASS_HINT in capsys.readouterr().out

    def test_tty_n_quiet_suppresses_bypass_hint(self, monkeypatch, capsys):
        self._tty(monkeypatch, "n")
        assert output.confirm("go?", default=True, quiet=True) is False
        assert output._CONFIRM_BYPASS_HINT not in capsys.readouterr().out

    def test_tty_eof_quiet_suppresses_bypass_hint(self, monkeypatch, capsys):
        self._tty(monkeypatch, EOFError())
        assert output.confirm("go?", default=True, quiet=True) is False
        out = capsys.readouterr().out
        assert out.startswith("\n")  # the newline after ^D still prints
        assert output._CONFIRM_BYPASS_HINT not in out

    @pytest.mark.parametrize("answer", ["n", EOFError()])
    def test_tty_decline_prints_the_custom_hint(self, monkeypatch, capsys,
                                                answer):
        self._tty(monkeypatch, answer)
        assert output.confirm("go?", hint="custom hint") is False
        out = capsys.readouterr().out
        assert out.endswith("custom hint\n")
        assert output._CONFIRM_BYPASS_HINT not in out

    def test_tty_gibberish_is_no(self, monkeypatch):
        self._tty(monkeypatch, "maybe")
        assert output.confirm("go?", default=True) is False

    def test_tty_empty_returns_default(self, monkeypatch, capsys):
        self._tty(monkeypatch, "")
        assert output.confirm("go?", default=True) is True
        assert output._CONFIRM_BYPASS_HINT not in capsys.readouterr().out
        assert output.confirm("go?", default=False) is False
        assert output._CONFIRM_BYPASS_HINT in capsys.readouterr().out

    def test_tty_y_prints_no_hint(self, monkeypatch, capsys):
        self._tty(monkeypatch, "y")
        output.confirm("go?", default=False)
        assert output._CONFIRM_BYPASS_HINT not in capsys.readouterr().out

    def test_tty_eof_is_false(self, monkeypatch, capsys):
        self._tty(monkeypatch, EOFError())
        assert output.confirm("go?", default=True) is False
        out = capsys.readouterr().out
        assert out.startswith("\n")  # prints a newline after ^D
        assert output._CONFIRM_BYPASS_HINT in out

    def test_tty_keyboard_interrupt_is_false(self, monkeypatch, capsys):
        self._tty(monkeypatch, KeyboardInterrupt())
        assert output.confirm("go?", default=True) is False
        assert output._CONFIRM_BYPASS_HINT in capsys.readouterr().out

    def test_interrupts_raises_ctrl_c_again_but_not_eof(self, monkeypatch,
                                                        capsys):
        self._tty(monkeypatch, KeyboardInterrupt())
        with pytest.raises(KeyboardInterrupt):
            output.confirm("go?", interrupts=True)
        assert output._CONFIRM_BYPASS_HINT in capsys.readouterr().out
        self._tty(monkeypatch, EOFError())
        assert output.confirm("go?", interrupts=True) is False

    def test_prompt_suffix_reflects_default(self, monkeypatch):
        prompts = self._tty(monkeypatch, "y")
        output.confirm("Proceed", default=True)
        output.confirm("Proceed", default=False)
        assert prompts == ["Proceed [Y/n] ", "Proceed [y/N] "]


class TestDeclineReason:
    """The `reason` a --json payload gives for a confirm that said no."""

    NOT_A_TTY = ("stdin is not a terminal — pass -y or set "
                 "BOOST_ASSUME_YES=1 to skip this prompt")

    def test_non_tty_names_the_bypass(self, monkeypatch):
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=False))
        assert output.decline_reason() == self.NOT_A_TTY

    def test_closed_stdin_is_not_a_terminal_either(self, monkeypatch):
        monkeypatch.setattr(sys, "stdin", None)
        assert output.decline_reason() == self.NOT_A_TTY

    def test_tty_says_the_person_declined(self, monkeypatch):
        # Someone typed `n`: "stdin is not a terminal" would be false.
        monkeypatch.setattr(sys, "stdin", FakeStream(tty=True))
        assert output.decline_reason() == "declined at the prompt"

    def test_the_wording_is_the_hint_confirm_prints(self):
        assert self.NOT_A_TTY.endswith(output._CONFIRM_BYPASS_HINT)


class TestRoleNamesAreReal:
    """Every semantic role name the command layer uses must exist in ROLES.

    `out.role()` indexes ROLES *after* the color-off early return, so a typo'd
    role name is invisible with NO_COLOR (which conftest sets for the whole
    suite) and a KeyError on a real terminal. That is exactly how
    `provenance.INVALID -> "err"` survived in quality.py: reachable only with
    color on, and nothing here ever turned color on.
    """

    def _assert_renders(self, names):
        for name in sorted(set(names)):
            assert name in output.ROLES, "unknown role %r" % name
            # render it for real with color forced on — the KeyError path
            os.environ["BOOST_COLOR"] = "always"
            try:
                assert output.role("x", name)
            finally:
                os.environ.pop("BOOST_COLOR", None)

    def test_provenance_style_roles_exist(self):
        from boost_cli.commands import quality
        self._assert_renders(quality._PROVENANCE_STYLE.values())

    def test_audit_severity_roles_exist(self):
        from boost_cli.commands import safety
        self._assert_renders(safety._SEV_ROLE.values())
        self._assert_renders(safety._TRUST_ROLE.values())


class TestMeterHue:
    """The search screen's one gradient moment: magnitude rides the Aurora
    ramp. The thresholds are the contract — a drifted boundary silently
    re-tints every result row."""

    def test_top_third_is_cyan(self):
        assert output.meter_hue(1.0) == "cyan"
        assert output.meter_hue(0.66) == "cyan"

    def test_middle_third_is_violet(self):
        assert output.meter_hue(0.659) == "violet"
        assert output.meter_hue(0.33) == "violet"

    def test_bottom_third_is_pink(self):
        assert output.meter_hue(0.329) == "pink"
        assert output.meter_hue(0.0) == "pink"

    def test_out_of_range_clamps_to_the_ends(self):
        assert output.meter_hue(7.5) == "cyan"
        assert output.meter_hue(-1.0) == "pink"

    def test_every_hue_is_an_aurora_token(self):
        for frac in (0.0, 0.33, 0.66, 1.0):
            assert output.meter_hue(frac) in output.TOKENS


class TestKindLabel:
    """One vocabulary for what a catalog kind is called, shared by search
    rows and browse badges — the surfaces can never disagree."""

    def test_the_three_kinds_verbatim(self):
        assert output.kind_label("skill") == "[skill]"
        assert output.kind_label("rule") == "[rule]"
        assert output.kind_label("workflow") == "[workflow]"

    def test_unknown_kind_is_bracketed_verbatim(self):
        assert output.kind_label("agent") == "[agent]"

    def test_missing_kind_defaults_to_skill(self):
        assert output.kind_label("") == "[skill]"

    def test_browse_badges_share_the_vocabulary(self):
        from boost_cli.commands import discovery
        e = {"name": "x", "version": "1.0.0", "tap": "a/b", "kind": "workflow"}
        assert discovery._row_badges(e, {})[0][0] == output.kind_label("workflow")


class TestSearchLayout:
    NAMES = ("commit-messages", "tdd-workflow", "safe-refactors")
    KINDS = ("skill", "workflow", "rule")
    TAPS = ("anthropics/skills", "obra/superpowers", "sdi/agent-rules")

    def test_the_drop_order_boundaries_are_exact(self):
        # Backfilled while touching search_layout: every threshold below had
        # a surviving off-by-one mutant. A 32-cell name, `[skill]`, a 20-cell
        # tap: at 98 columns the description gets exactly the 24 cells that
        # keep the tap; one column less and the tap goes.
        names, kinds, taps = ["n" * 32], ["skill"], ["t" * 20]
        lay = output.search_layout(98, names, kinds, taps)
        assert (lay.tap_w, lay.desc_w) == (20, 24)
        assert output.search_layout(99, names, kinds, taps).desc_w == 25
        assert output.search_layout(97, names, kinds, taps).tap_w == 0
        # The name cap steps 32 -> 24 -> 16 -> 12 as the pane narrows.
        assert output.search_layout(40, names, kinds, taps).name_w == 16
        assert output.search_layout(34, names, kinds, taps).name_w == 12

    def test_no_pane_plans_nothing_to_fit(self):
        # A pipe (pane_width() is None): the caps and drops exist to fit a
        # pane, and there is none. The tap and name are grep/info targets.
        tap = "sickn33/antigravity-awesome-skills"          # 34 cells
        name = "n" * 40
        lay = output.search_layout(None, [name, "x"], ["workflow", "skill"],
                                   [tap, "a/b"])
        assert (lay.name_w, lay.kind_w, lay.tap_w) == (40, 10, 34)
        assert lay.desc_w >= 10 ** 6
        row = output.format_search_row(name, "d" * 500, "skill", tap, 1.0,
                                       curated=False, installed=False, lay=lay)
        assert tap in row and name in row and "d" * 500 in row
        assert "…" not in row

    def test_no_pane_with_nothing_shown_keeps_the_empty_columns_empty(self):
        lay = output.search_layout(None, [], [], [])
        assert (lay.name_w, lay.kind_w, lay.tap_w) == (1, 0, 0)

    def test_name_column_fits_the_widest_shown_name(self):
        lay = output.search_layout(100, self.NAMES, self.KINDS, self.TAPS)
        assert lay.name_w == len("commit-messages")

    def test_name_column_is_whole_when_the_description_keeps_24(self):
        # 120 cols, a 60-cell name: 120 - 2 - 7 - 62 - 9 - 5 = 35 cells of
        # prose remain, so the copy target is shown whole, not clipped to 32.
        lay = output.search_layout(120, ["x" * 60], ["skill"], ["a/b"])
        assert (lay.name_w, lay.tap_w, lay.desc_w) == (60, 3, 35)

    def test_name_column_caps_at_32_when_whole_would_starve_the_description(self):
        # 100 cols: whole, the 60-cell name would leave 15 cells of prose.
        lay = output.search_layout(100, ["x" * 60], ["skill"], ["a/b"])
        assert (lay.name_w, lay.desc_w) == (32, 43)

    def test_kind_column_fits_the_widest_kind_shown(self):
        lay = output.search_layout(100, self.NAMES, self.KINDS, self.TAPS)
        assert lay.kind_w == len("[workflow]")

    def test_an_all_skill_page_pays_only_for_skill(self):
        lay = output.search_layout(100, self.NAMES, ["skill"] * 3, self.TAPS)
        assert lay.kind_w == len("[skill]")

    def test_tap_appears_at_84_columns_and_not_below(self):
        wide = output.search_layout(84, self.NAMES, self.KINDS, self.TAPS)
        narrow = output.search_layout(83, self.NAMES, self.KINDS, self.TAPS)
        assert wide.tap_w > 0
        assert narrow.tap_w == 0

    def test_tap_drops_before_the_description_starves(self):
        # 90 cols, a 32-char name and a 20-char tap: keeping the tap would
        # leave the description under 24 columns, so provenance goes first.
        lay = output.search_layout(90, ["x" * 32], ["workflow"], ["o" * 20])
        assert lay.tap_w == 0
        assert lay.desc_w >= 24

    def test_kind_drops_below_48_columns(self):
        assert output.search_layout(47, self.NAMES, self.KINDS, self.TAPS).kind_w == 0
        assert output.search_layout(48, self.NAMES, self.KINDS, self.TAPS).kind_w > 0

    def test_name_tightens_stepwise_before_desc_starves(self):
        lay = output.search_layout(55, ["x" * 32], ["workflow"], ["a/b"])
        assert lay.name_w == 24
        assert lay.desc_w >= 8

    def test_name_never_tightens_below_12(self):
        for cols in range(40, 121):
            lay = output.search_layout(cols, ["x" * 40], ["workflow"], ["o" * 60])
            assert lay.name_w >= 12

    def test_desc_floor_is_8(self):
        for cols in range(40, 121):
            lay = output.search_layout(cols, ["x" * 40], ["workflow"], ["o" * 60])
            assert lay.desc_w >= 8

    def test_empty_inputs_degrade_to_minimal_columns(self):
        # The `default=` guards on the max() calls are contract, not
        # decoration: an empty screen plans 1-wide names and no kind column.
        lay = output.search_layout(80, [], [], [])
        assert (lay.name_w, lay.kind_w, lay.tap_w) == (1, 0, 0)
        assert lay.desc_w >= 8
        # …including on a terminal wide enough for the tap branch to run.
        assert output.search_layout(100, [], [], []).tap_w == 0

    def test_column_caps_are_exact(self):
        # kind caps at [workflow]'s 10 even for a stranger kind; a tap that
        # cannot be shown whole caps at 20.
        assert output.search_layout(100, ["a"], ["extra-long"], []).kind_w == 10
        assert output.search_layout(100, ["a"], ["skill"], ["x" * 60]).tap_w == 20

    def test_a_tap_over_20_is_whole_on_a_wide_pane(self):
        # The card's case: `boost info 'sickn33/antigravity…:doc-coauthoring'`
        # fails, so the qualifier has to be on screen whole to be copied.
        tap = "sickn33/antigravity-awesome-skills"          # 34 cells
        for cols in (120, 200, 300, 500):
            lay = output.search_layout(cols, ["doc-coauthoring"], ["skill"],
                                       [tap, "anthropics/skills"])
            assert lay.tap_w == 34, cols
            row = output.format_search_row(
                "doc-coauthoring", "d" * 600, "skill", tap, 1.0,
                curated=False, installed=False, lay=lay)
            assert tap in row and "sickn33/antigravity…" not in row

    def test_whole_or_capped_boundaries_are_exact(self):
        # A 54-cell name, `[skill]`, a 47-cell tap. Both whole from the first
        # pane that leaves the description 24 cells: 2 + 7 + 56 + 9 + 49 + 24
        # = 147. One column less the tap falls to its cap, not to 46 — a
        # clipped identifier is clipped at its cap, never in between.
        names, kinds, taps = ["n" * 54], ["skill"], ["t" * 47]
        at = output.search_layout(147, names, kinds, taps)
        assert (at.name_w, at.tap_w, at.desc_w) == (54, 47, 24)
        below = output.search_layout(146, names, kinds, taps)
        assert (below.name_w, below.tap_w, below.desc_w) == (54, 20, 50)
        # The name stays whole down to 2 + 7 + 56 + 9 + 22 + 24 = 120 ...
        assert output.search_layout(120, names, kinds, taps).name_w == 54
        # ... and one column less, both identifiers are at their caps.
        low = output.search_layout(119, names, kinds, taps)
        assert (low.name_w, low.tap_w, low.desc_w) == (32, 20, 45)

    def test_a_whole_tap_is_kept_when_only_the_name_must_cap(self):
        # An 80-cell name cannot be whole at 120 columns with any tap, but a
        # 34-cell tap can: 120 - 2 - 7 - 34 - 9 - 36 = 32 cells of prose.
        lay = output.search_layout(120, ["n" * 80], ["skill"], ["t" * 34])
        assert (lay.name_w, lay.tap_w, lay.desc_w) == (32, 34, 32)

    def test_a_dropped_tap_gives_its_room_back_to_the_name(self):
        # 90 cols, a 40-cell name, a 20-cell tap: the tap goes (it would
        # leave 16 cells of prose even at the name's cap), and without it the
        # name is whole with 30 cells to spare.
        lay = output.search_layout(90, ["n" * 40], ["skill"], ["t" * 20])
        assert (lay.name_w, lay.tap_w, lay.desc_w) == (40, 0, 30)

    def test_a_name_too_long_to_show_whole_falls_back_to_its_cap(self):
        # The last step: a 50-cell name will not fit whole even with the tap
        # gone, so it is capped at 32 and the room goes to the description.
        lay = output.search_layout(90, ["n" * 50], ["skill"], ["t" * 20])
        assert (lay.name_w, lay.tap_w, lay.desc_w) == (32, 0, 38)

    def test_capped_content_plans_exactly_as_before(self):
        # Names within 32 cells and taps within 20: every step of the
        # whole-or-capped rule is the same plan, so these tuples are the ones
        # the capped layout produced before the identifiers could grow.
        expected = {
            40: (15, 0, 0, 14), 48: (15, 10, 0, 10), 60: (15, 10, 0, 22),
            80: (15, 10, 0, 42), 84: (15, 10, 17, 27), 98: (15, 10, 17, 41),
            120: (15, 10, 17, 63), 200: (15, 10, 17, 143),
            300: (15, 10, 17, 243),
        }
        for cols, plan in expected.items():
            lay = output.search_layout(cols, self.NAMES, self.KINDS, self.TAPS)
            assert (lay.name_w, lay.kind_w, lay.tap_w, lay.desc_w) == plan, cols

    def test_an_identifier_is_whole_or_at_a_cap_never_between(self):
        name, tap = "n" * 70, "t" * 50
        for cols in range(40, 321):
            lay = output.search_layout(cols, [name], ["workflow"], [tap])
            assert lay.name_w in (70, 32, 24, 16, 12), cols
            assert lay.tap_w in (50, 20, 0), cols

    def test_desc_gets_every_remaining_cell_when_kind_drops(self):
        # Below 48 columns the kind column costs exactly nothing: at 44 cols
        # a 16-wide name leaves 44 - 2 - 7 - 16 - 2 = 17 cells of prose.
        lay = output.search_layout(44, ["x" * 16], ["skill"], [])
        assert (lay.name_w, lay.kind_w, lay.tap_w, lay.desc_w) == (16, 0, 0, 17)

    def test_name_column_sizes_by_display_width_not_codepoints(self):
        # A codepoint-counted name_w undersizes the column for a CJK name (each
        # char is 2 display cells), which then shrinks the description budget
        # by less than the name column actually costs on screen.
        cjk_name = "翻译助手"                          # 4 codepoints, 8 cells
        lay = output.search_layout(100, [cjk_name], ["skill"], ["a/b"])
        assert lay.name_w == output.visible_len(cjk_name)

    def test_cjk_heavy_row_still_fits_a_60_column_pane(self):
        # The audit's own repro: a CJK description measured 72 cells at
        # COLUMNS=60 because `truncate` clipped by codepoint count.
        lay = output.search_layout(60, ["prompt-optimizer"], ["skill"],
                                   ["fixture-tap"])
        row = output.format_search_row(
            "prompt-optimizer", "分析原始提示，识别意图和目标，制定详细的执行计划",
            "skill", "fixture-tap", 1.0, curated=False, installed=False,
            lay=lay)
        assert output.visible_len(row) + 2 <= 60

    def test_every_assembled_row_fits_the_terminal(self):
        """The property behind the pinned COLUMNS=60 clamp test: whatever the
        inputs, a row built from the layout measures within the terminal
        (2-column indent included) at every width from 40 up."""
        extremes = [
            ("x" * 40, "workflow", "o" * 60, "d" * 200),
            ("commit-messages", "skill", "fixture-tap", "short"),
            ("a", "rule", "", ""),
        ]
        for cols in range(40, 321):
            names = [n for n, _k, _t, _d in extremes]
            kinds = [k for _n, k, _t, _d in extremes]
            taps = [t for _n, _k, t, _d in extremes]
            lay = output.search_layout(cols, names, kinds, taps)
            for name, kind, tap, desc in extremes:
                for curated in (False, True):
                    row = output.format_search_row(
                        name, desc, kind, tap, 1.0,
                        curated=curated, installed=True, lay=lay)
                    assert output.visible_len(row) + 2 <= cols, (cols, name, curated)


class TestFormatSearchRow:
    DESC = "Conventional, atomic commit message discipline"

    def _lay(self, cols=60):
        return output.search_layout(
            cols, ["commit-messages", "tdd-workflow"],
            ["skill", "workflow"], ["fixture-tap", "fixture-tap"])

    def test_plain_row_exact_bytes(self):
        row = output.format_search_row(
            "commit-messages", self.DESC, "skill", "fixture-tap", 1.0,
            curated=False, installed=False, lay=self._lay(60))
        expected = ("▰▰▰▰   commit-messages  "
                    + "[skill]".ljust(len("[workflow]")) + "  "
                    + output.truncate(self.DESC, self._lay(60).desc_w))
        assert row == expected

    def test_tap_text_is_sanitised_before_it_is_measured(self):
        """Name, description and tap are a tap's text. A raw `\\x1b[31m` was
        also counted as zero cells by `visible_len`, so the row was laid out
        as if the escape were boost's own color."""
        lay = output.search_layout(None, ["raw[1Aansi"], ["skill"], ["tap"])
        row = output.format_search_row(
            "raw\x1b[1Aansi", "Clean \x1b]0;PWNED\x07\x1b[2Jend", "skill",
            "t\x07ap", 1.0, curated=False, installed=False, lay=lay)
        assert row == ("▰▰▰▰   raw[1Aansi  [skill]  tap  "
                       "Clean ]0;PWNED[2Jend")

    def test_curated_tail_is_verbatim_with_two_space_lead(self):
        row = output.format_search_row(
            "commit-messages", self.DESC, "skill", "fixture-tap", 1.0,
            curated=True, installed=False, lay=self._lay(60))
        assert row.endswith("  ★ curated")

    def test_curated_pays_for_its_tail_out_of_the_description(self):
        lay = self._lay(60)
        plainr = output.format_search_row(
            "commit-messages", self.DESC, "skill", "fixture-tap", 1.0,
            curated=False, installed=False, lay=lay)
        curated = output.format_search_row(
            "commit-messages", self.DESC, "skill", "fixture-tap", 1.0,
            curated=True, installed=False, lay=lay)
        assert output.visible_len(curated) <= output.visible_len(plainr) + len("  ★ curated")

    def test_installed_mark_fills_its_reserved_column(self):
        lay = self._lay(60)
        on = output.format_search_row(
            "commit-messages", self.DESC, "skill", "fixture-tap", 1.0,
            curated=False, installed=True, lay=lay)
        off = output.format_search_row(
            "commit-messages", self.DESC, "skill", "fixture-tap", 1.0,
            curated=False, installed=False, lay=lay)
        assert on[5] == "●" and off[5] == " "
        # the column is reserved either way, so names still align
        assert on.index("commit-messages") == off.index("commit-messages")

    def test_tap_column_present_at_100_columns(self):
        row = output.format_search_row(
            "commit-messages", self.DESC, "skill", "fixture-tap", 1.0,
            curated=False, installed=False, lay=self._lay(100))
        assert "fixture-tap" in row

    def test_tap_column_absent_at_60_columns(self):
        row = output.format_search_row(
            "commit-messages", self.DESC, "skill", "fixture-tap", 1.0,
            curated=False, installed=False, lay=self._lay(60))
        assert "fixture-tap" not in row

    def test_no_trailing_whitespace_ever(self):
        for curated in (False, True):
            row = output.format_search_row(
                "tdd-workflow", "", "workflow", "", 0.5,
                curated=curated, installed=False, lay=self._lay(60))
            assert row == row.rstrip()

    def test_color_state_never_changes_the_glyphs(self, monkeypatch):
        lay = self._lay(60)
        plainr = output.format_search_row(
            "commit-messages", self.DESC, "skill", "fixture-tap", 1.0,
            curated=True, installed=True, lay=lay)
        monkeypatch.setenv("BOOST_COLOR", "always")
        monkeypatch.setenv("COLORTERM", "truecolor")
        colored = output.format_search_row(
            "commit-messages", self.DESC, "skill", "fixture-tap", 1.0,
            curated=True, installed=True, lay=lay)
        assert output._ANSI_RE.sub("", colored) == plainr
        assert colored.count("▰") == plainr.count("▰")

    def test_wide_row_exact_bytes_with_kind_and_tap(self):
        # The 100-column shape end to end: a workflow's kind text, the tap
        # cell, and everything before them — one mangled cell breaks the row.
        lay = self._lay(100)
        row = output.format_search_row(
            "tdd-workflow", self.DESC, "workflow", "fixture-tap", 1.0,
            curated=False, installed=False, lay=lay)
        expected = ("▰▰▰▰   " + "tdd-workflow".ljust(lay.name_w) + "  "
                    + "[workflow]".ljust(lay.kind_w) + "  "
                    + "fixture-tap".ljust(lay.tap_w) + "  "
                    + output.truncate(self.DESC, lay.desc_w))
        assert row == expected.rstrip()

    def test_wide_color_row_strips_back_to_the_plain_row(self, monkeypatch):
        # Runs every colored cell (meter, mark, name, kind, tap) through its
        # role for real — a misnamed role raises here instead of shipping.
        lay = self._lay(100)
        plainr = output.format_search_row(
            "tdd-workflow", self.DESC, "workflow", "fixture-tap", 0.5,
            curated=True, installed=True, lay=lay)
        monkeypatch.setenv("BOOST_COLOR", "always")
        monkeypatch.setenv("COLORTERM", "truecolor")
        colored = output.format_search_row(
            "tdd-workflow", self.DESC, "workflow", "fixture-tap", 0.5,
            curated=True, installed=True, lay=lay)
        assert output._ANSI_RE.sub("", colored) == plainr

    def test_trailing_padding_is_actually_stripped(self):
        # A short kind cell ends the row in pad spaces before the rstrip; the
        # stripped row must end on the glyph, not the padding.
        row = output.format_search_row(
            "tdd-workflow", "", "skill", "", 0.5,
            curated=False, installed=False, lay=self._lay(60))
        assert row.endswith("[skill]")

    def test_curated_lead_boundary_exact_bytes(self):
        # The tail's lead shrinks to one space exactly when the description
        # budget cannot cover the 11-cell tail: two spaces at desc_w 10, one
        # at desc_w 9 — asserted as whole rows so the tail cannot detach.
        base = "▰▰▰▰   commit-messages  " + "[skill]".ljust(10)
        two = output.format_search_row(
            "commit-messages", "", "skill", "", 1.0, curated=True,
            installed=False,
            lay=output.SearchLayout(cols=60, name_w=15, kind_w=10, tap_w=0,
                                    desc_w=10))
        assert two == base + "  ★ curated"
        one = output.format_search_row(
            "commit-messages", "", "skill", "", 1.0, curated=True,
            installed=False,
            lay=output.SearchLayout(cols=60, name_w=15, kind_w=10, tap_w=0,
                                    desc_w=9))
        assert one == base + " ★ curated"

    def test_meter_is_tinted_by_magnitude_hue(self, monkeypatch):
        monkeypatch.setenv("BOOST_COLOR", "always")
        monkeypatch.setenv("COLORTERM", "truecolor")
        lay = self._lay(60)
        top = output.format_search_row(
            "a", "d", "skill", "", 1.0, curated=False, installed=False, lay=lay)
        low = output.format_search_row(
            "a", "d", "skill", "", 0.1, curated=False, installed=False, lay=lay)
        assert top.startswith(output.rgb(*output.TOKENS["cyan"]))
        assert low.startswith(output.rgb(*output.TOKENS["pink"]))


class TestWrap:
    """`wrap()` breaks prose to the pane without breaking a copyable command.

    The hints that overflow a narrow pane are prose ending in a backticked
    shell command — `pip install 'boost-skill-cli[rag]'`. A greedy word wrap
    splits that mid-command and the user copies something that does not run, so
    a code span is one atomic token here even though it contains spaces. That
    is the whole reason this is not two lines of `textwrap`.
    """

    def test_short_text_is_one_line_unchanged(self):
        assert output.wrap("a short hint", 40) == ["a short hint"]

    def test_empty_text_wraps_to_nothing(self):
        assert output.wrap("", 40) == []
        assert output.wrap("   ", 40) == []

    def test_exactly_at_the_width_does_not_break(self):
        # 40 columns of content at width 40: the boundary a mutant flipping
        # <= to < would split into two lines.
        text = " ".join(["abcd"] * 8)          # 8*4 + 7 == 39
        assert output.visible_len(text) == 39
        assert output.wrap(text + "z", 40) == [text + "z"]

    def test_one_column_over_breaks(self):
        text = " ".join(["abcd"] * 8) + "zz"   # 41
        assert output.visible_len(text) == 41
        assert len(output.wrap(text, 40)) == 2

    def test_every_line_fits_the_width(self):
        text = " ".join("word%d" % i for i in range(60))
        for line in output.wrap(text, 32):
            assert output.visible_len(line) <= 32

    def test_a_code_span_is_never_split(self):
        text = ("semantic search is off — install the extra: "
                "`pip install 'boost-skill-cli[rag]'`")
        lines = output.wrap(text, 40)
        assert any("`pip install 'boost-skill-cli[rag]'`" in ln for ln in lines)
        # and it is not spread across the break
        for ln in lines:
            assert ln.count("`") % 2 == 0

    def test_a_code_span_wider_than_the_pane_stays_whole(self):
        # Overflowing beats corrupting: a command the user can select and paste
        # is worth one long line; a command cut in half is worth nothing.
        span = "`" + "x" * 50 + "`"
        lines = output.wrap("run " + span + " now", 20)
        assert span in lines

    def test_a_single_word_longer_than_the_width_is_not_broken(self):
        lines = output.wrap("tiny " + "y" * 40, 20)
        assert "y" * 40 in lines

    def test_continuation_lines_carry_the_indent(self):
        text = " ".join(["word"] * 20)
        lines = output.wrap(text, 24, indent="    ")
        assert not lines[0].startswith(" ")
        assert all(ln.startswith("    ") for ln in lines[1:])
        assert all(output.visible_len(ln) <= 24 for ln in lines)

    def test_indent_wider_than_the_width_still_terminates(self):
        # A pathological pane must not loop or emit empty lines forever.
        lines = output.wrap("one two three", 3, indent="        ")
        assert lines
        assert all(ln.strip() for ln in lines)

    def test_width_defaults_to_the_terminal(self, monkeypatch):
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: 24)
        text = " ".join(["word"] * 20)
        assert all(output.visible_len(ln) <= 24 for ln in output.wrap(text))

    def test_it_measures_visible_columns_not_bytes(self, monkeypatch):
        monkeypatch.delenv("NO_COLOR", raising=False)
        monkeypatch.setattr(output, "use_color", lambda *a, **k: True)
        coloured = output.c("word", output.BOLD)
        assert len(coloured) > output.visible_len(coloured)
        lines = output.wrap(" ".join([coloured] * 6), 24)
        assert all(output.visible_len(ln) <= 24 for ln in lines)

    def test_newlines_and_runs_of_space_collapse(self):
        assert output.wrap("a\n\n  b\tc", 40) == ["a b c"]

    def test_no_content_is_lost(self):
        text = "keep every word of this hint including `a b c` intact"
        assert " ".join(output.wrap(text, 12)).split() == text.split()

    def test_glued_closing_punctuation_stays_attached_to_the_span(self):
        # The wrapper must not manufacture a space the source never had: a
        # paren glued directly against the closing backtick with no
        # whitespace between them stays glued.
        assert output.wrap("(see `x y`)", 40) == ["(see `x y`)"]

    def test_glued_leading_punctuation_stays_attached_to_the_span(self):
        assert output.wrap("prefix`a b`", 40) == ["prefix`a b`"]

    def test_span_with_glued_punctuation_still_wraps_as_one_token(self):
        # The glued span is still one unbreakable unit — it must land whole
        # on a line rather than being split at the punctuation boundary.
        span = "`" + "x" * 40 + "`"
        lines = output.wrap("run (" + span + ") now", 20)
        assert "(" + span + ")" in lines

    def test_a_long_glued_run_extends_in_linear_time(self):
        # The punctuation-absorbing scan must stay a bounded pair of index
        # walks, not a regex whose backtracking is polynomial in the length
        # of an unterminated glued run.
        text = "run `ok` " + "x" * 200_000
        start = time.perf_counter()
        output.wrap(text, 80)
        assert time.perf_counter() - start < 2.0

    def test_an_unterminated_glued_backtick_extends_in_linear_time(self):
        text = "`" + "x" * 200_000
        start = time.perf_counter()
        output.wrap(text, 80)
        assert time.perf_counter() - start < 2.0

    def test_a_bold_span_is_never_split(self):
        # Regression: `commands/info.py` wraps a line and colorizes each
        # wrapped chunk after, via a regex that only matches a `**...**` pair
        # inside the SAME chunk — a bold span split across the wrap boundary
        # left literal `**` markers in the rendered output.
        text = "before this a **very important warning** comes after"
        lines = output.wrap(text, 20)
        assert any("**very important warning**" in ln for ln in lines)
        for ln in lines:
            assert ln.count("**") % 2 == 0

    def test_a_bold_span_wider_than_the_pane_stays_whole(self):
        span = "**" + "x" * 50 + "**"
        lines = output.wrap("run " + span + " now", 20)
        assert span in lines

    def test_a_bold_span_and_a_code_span_are_each_kept_whole(self):
        text = "the **bold part** and the `code part` must both stay intact"
        lines = output.wrap(text, 15)
        assert any("**bold part**" in ln for ln in lines)
        assert any("`code part`" in ln for ln in lines)

    def test_glued_punctuation_stays_attached_to_a_bold_span(self):
        assert output.wrap("(see **x y**)", 40) == ["(see **x y**)"]

    def test_an_unterminated_bold_marker_wraps_as_ordinary_words(self):
        # A half-open `**` is a typo in the source, not a reason to refuse to
        # render it — it falls back to plain word-wrapping like an
        # unterminated backtick does.
        text = "this has an **unterminated bold marker with no close"
        assert " ".join(output.wrap(text, 12)).split() == text.split()

    def test_an_unterminated_glued_bold_marker_extends_in_linear_time(self):
        text = "**" + "x" * 200_000
        start = time.perf_counter()
        output.wrap(text, 80)
        assert time.perf_counter() - start < 2.0


class TestWrappingEmitters:
    """`warn`/`info`/`dim` wrap only when asked, and to their own prefix."""

    def _out(self, capsys, monkeypatch, fn, text, cols=40, **kw):
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: cols)
        fn(text, **kw)
        return capsys.readouterr().out.rstrip("\n").split("\n")

    LONG = " ".join(["word"] * 20)

    def test_warn_does_not_wrap_by_default(self, capsys, monkeypatch):
        lines = self._out(capsys, monkeypatch, output.warn, self.LONG)
        assert len(lines) == 1

    def test_info_does_not_wrap_by_default(self, capsys, monkeypatch):
        lines = self._out(capsys, monkeypatch, output.info, self.LONG)
        assert len(lines) == 1

    def test_dim_does_not_wrap_by_default(self, capsys, monkeypatch):
        lines = self._out(capsys, monkeypatch, output.dim, self.LONG)
        assert len(lines) == 1

    def test_warn_wrapped_fits_including_its_marker(self, capsys, monkeypatch):
        lines = self._out(capsys, monkeypatch, output.warn, self.LONG, wrap=True)
        assert len(lines) > 1
        assert all(output.visible_len(ln) <= 40 for ln in lines)
        assert lines[0].startswith("  ! ")

    def test_warn_continuations_align_under_the_message(self, capsys, monkeypatch):
        lines = self._out(capsys, monkeypatch, output.warn, self.LONG, wrap=True)
        assert all(ln.startswith("    ") for ln in lines[1:])
        assert not lines[1].startswith("    !")

    def test_info_wrapped_fits(self, capsys, monkeypatch):
        lines = self._out(capsys, monkeypatch, output.info, self.LONG, wrap=True)
        assert len(lines) > 1
        assert all(output.visible_len(ln) <= 40 for ln in lines)
        assert all(ln.startswith("  ") for ln in lines)

    def test_dim_wrapped_fits(self, capsys, monkeypatch):
        lines = self._out(capsys, monkeypatch, output.dim, self.LONG, wrap=True)
        assert len(lines) > 1
        assert all(output.visible_len(ln) <= 40 for ln in lines)

    def test_an_empty_wrapped_message_still_prints_a_blank_line(self, capsys,
                                                               monkeypatch):
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: 40)
        output.info("", wrap=True)
        assert capsys.readouterr().out == "\n"

    def test_wrapped_warn_reaches_the_requested_stream(self, capsys, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: 40)
        output.warn(self.LONG, stream=sys.stderr, wrap=True)
        cap = capsys.readouterr()
        assert cap.out == ""
        assert len(cap.err.rstrip("\n").split("\n")) > 1


class TestKvWrap:
    """A wrapped `kv` value folds under the value column, not under the key."""

    def _lines(self, capsys, monkeypatch, value, cols=40, **kw):
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: cols)
        output.kv("key", value, **kw)
        return capsys.readouterr().out.rstrip("\n").split("\n")

    LONG = " ".join(["value"] * 12)

    def test_it_does_not_wrap_by_default(self, capsys, monkeypatch):
        assert len(self._lines(capsys, monkeypatch, self.LONG)) == 1

    def test_wrapped_lines_fit_the_pane(self, capsys, monkeypatch):
        lines = self._lines(capsys, monkeypatch, self.LONG, wrap=True)
        assert len(lines) > 1
        assert all(output.visible_len(ln) <= 40 for ln in lines)

    def test_continuations_align_under_the_value(self, capsys, monkeypatch):
        lines = self._lines(capsys, monkeypatch, self.LONG, wrap=True)
        col = lines[0].index("value")
        assert col == 16                       # 2 indent + 14 key column
        for ln in lines[1:]:
            assert ln.index("value") == col

    def test_a_non_string_value_still_works(self, capsys, monkeypatch):
        # `boost impact` passes raw ints; wrapping must not reintroduce the
        # TypeError the str() call exists to prevent.
        assert self._lines(capsys, monkeypatch, 42, wrap=True) == [
            "  key           42"]


class TestDimMargin:
    """`dim` keeps a left margin on every line and pays for it when wrapping.

    Forty call sites write ``dim("  hint")`` because `dim` prints flush left;
    before the margin was a real parameter, ``wrap=True`` on one of them
    dropped the two spaces from line one and budgeted the full pane for lines
    printed two columns in.
    """

    def _lines(self, capsys, monkeypatch, msg, cols=20, **kw):
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.setattr(output, "term_width",
                            lambda default=80, stream=None: cols)
        output.dim(msg, **kw)
        return capsys.readouterr().out.rstrip("\n").split("\n")

    def test_an_unwrapped_line_is_byte_identical(self, capsys, monkeypatch):
        assert self._lines(capsys, monkeypatch, "  one two") == ["  one two"]

    def test_indent_draws_the_margin_without_wrap(self, capsys, monkeypatch):
        assert self._lines(capsys, monkeypatch, "one two", indent=3) == [
            "   one two"]

    def test_an_inline_margin_survives_the_first_wrapped_line(
            self, capsys, monkeypatch):
        lines = self._lines(capsys, monkeypatch,
                            "  aaaa bbbb cccc dddd eeee", wrap=True)
        assert lines == ["  aaaa bbbb cccc", "  dddd eeee"]

    def test_the_wrap_budget_pays_for_the_margin(self, capsys, monkeypatch):
        # 19 columns of text fit a 20-column pane flush left (next test), but
        # behind a 2-column margin only 18 remain, so the last word folds.
        lines = self._lines(capsys, monkeypatch, "aaaa bbbb cccc dddd",
                            wrap=True, indent=2)
        assert lines == ["  aaaa bbbb cccc", "  dddd"]
        assert all(len(ln) <= 20 for ln in lines)

    def test_a_flush_line_still_spends_the_whole_pane(self, capsys,
                                                      monkeypatch):
        lines = self._lines(capsys, monkeypatch, "aaaa bbbb cccc dddd",
                            wrap=True)
        assert lines == ["aaaa bbbb cccc dddd"]

    def test_inline_and_explicit_margins_add(self, capsys, monkeypatch):
        lines = self._lines(capsys, monkeypatch, "  aaaa bbbb cccc",
                            wrap=True, indent=2)
        assert lines == ["    aaaa bbbb cccc"]

    def test_a_code_span_moves_whole_under_the_margin(self, capsys,
                                                      monkeypatch):
        # The `boost schedule status` hint, which ran 61 columns at 60.
        msg = "  enable with `boost schedule enable --interval 6h|12h|daily`"
        lines = self._lines(capsys, monkeypatch, msg, cols=60, wrap=True)
        assert lines == ["  enable with",
                         "  `boost schedule enable --interval 6h|12h|daily`"]
        wide = self._lines(capsys, monkeypatch, msg, cols=120, wrap=True)
        assert wide == [msg]

    def test_the_margin_is_inside_the_muted_span(self, capsys, monkeypatch):
        monkeypatch.setattr(output, "use_color", lambda stream=None: True)
        monkeypatch.setattr(output, "term_width",
                            lambda default=80, stream=None: 20)
        output.dim("  aaaa bbbb cccc dddd", wrap=True)
        out = capsys.readouterr().out
        assert out == (output.role("  aaaa bbbb cccc", "muted") + "\n"
                       + output.role("  dddd", "muted") + "\n")


class TestWrapBoundaries:
    """The two distinctions the shape of `wrap()` turns on."""

    def test_the_first_line_is_not_charged_for_the_indent(self):
        # Four 4-char words plus three spaces is 19. At width 19 with a 6-column
        # indent they all fit line one only if the indent is charged to the
        # *continuations* — charging it up front would break after three.
        text = "aaaa bbbb cccc dddd"
        assert output.visible_len(text) == 19
        assert output.wrap(text, 19, indent="      ") == [text]

    def test_a_coloured_indent_costs_its_columns_not_its_bytes(self, monkeypatch):
        # `wrap` is public and the indent is a caller's string, so it is
        # measured the way every other width in this module is. A plain len()
        # here charges the escape bytes and wraps far short of the pane.
        monkeypatch.delenv("NO_COLOR", raising=False)
        monkeypatch.setattr(output, "use_color", lambda *a, **k: True)
        indent = output.c("  ", output.DIM)
        assert len(indent) > output.visible_len(indent)
        plain = output.wrap(" ".join(["word"] * 12), 20, indent="  ")
        tinted = output.wrap(" ".join(["word"] * 12), 20, indent=indent)
        assert [output.visible_len(x) for x in plain] == \
               [output.visible_len(x) for x in tinted]

    def test_two_code_spans_are_two_tokens_not_one(self):
        # A greedy `` `.*` `` would swallow the prose between them and wrap the
        # pair as a single unbreakable token.
        lines = output.wrap("run `alpha` between `beta` here", 16)
        assert len(lines) > 1
        assert "`alpha`" in " ".join(lines) and "`beta`" in " ".join(lines)
        # Under a greedy regex the two spans and the word between them are one
        # 21-column token, which cannot break and lands on a line of its own.
        assert not any("`alpha` between `beta`" in ln for ln in lines)
        assert all(output.visible_len(ln) <= 16 for ln in lines)


class TestErrorAndHintWrap:
    """A refusal folds to the pane, and its remedy stays runnable.

    The same free-path sentence `boost doctor` and `boost search` already fold
    reaches the user through `BoostError` on `boost update --shards` and
    `boost reindex --fetch-shards`, where it printed at 173 columns whatever
    the pane was. Wrapping is not opt-in here: every `err` line is chrome —
    the one line read before deciding what to do next.
    """

    HINT = ("`unset VOYAGE_API_KEY`, then `boost update --shards` loads the "
            "published vectors free — or keep the key, and `boost reindex "
            "--dense` embeds through voyage's paid API")
    MSG = ("published shards cannot serve this machine — published shards "
           "are local, this machine embeds with voyage")

    def _err(self, capsys, monkeypatch, msg, hint=None, cols=40):
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: cols)
        output.err(msg, hint)
        return capsys.readouterr().err.rstrip("\n").split("\n")

    def test_a_prose_message_folds_when_the_caller_says_so(self, capsys,
                                                            monkeypatch):
        # Opt-in, like `warn(wrap=True)`: a refusal that is a sentence folds
        # and its continuations align under the `Error: ` label.
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: 40)
        output.err(self.MSG, wrap=True)
        lines = capsys.readouterr().err.rstrip("\n").split("\n")
        assert len(lines) > 1
        assert all(output.visible_len(ln) <= 40 for ln in lines), lines
        assert lines[0].startswith("Error: ")
        assert all(ln.startswith(" " * len("Error: ")) for ln in lines[1:])
        assert not lines[1].startswith("Error:")

    def test_the_message_is_not_folded(self, capsys, monkeypatch):
        # A message is a label and its data — `no such directory: <path>` —
        # and folding moves the path off the label that names it. Data
        # overflows whole; only the remedy below it wraps.
        assert self._err(capsys, monkeypatch, self.MSG) == [
            "Error: " + self.MSG]

    @pytest.mark.parametrize("cols", [40, 60, 80])
    def test_the_hint_fits_the_pane(self, capsys, monkeypatch, cols):
        hint = self._err(capsys, monkeypatch, "short", self.HINT, cols=cols)[1:]
        assert len(hint) > 1
        assert all(output.visible_len(ln) <= cols for ln in hint), hint

    def test_a_command_in_the_hint_is_never_split(self, capsys, monkeypatch):
        lines = self._err(capsys, monkeypatch, "short", self.HINT)
        # More than one line, or this asserts nothing: an unwrapped hint
        # holds every span trivially.
        assert len(lines) > 2, lines
        for span in ("`unset VOYAGE_API_KEY`", "`boost update --shards`",
                     "`boost reindex --dense`"):
            assert any(span in ln for ln in lines), (span, lines)

    def test_a_path_stays_beside_the_label_that_names_it(self, capsys,
                                                          monkeypatch):
        # What the eleven tests across five files assert, in one place.
        path = "/srv/skills/" + "x" * 60
        assert self._err(capsys, monkeypatch, "no such directory: " + path) \
            == ["Error: no such directory: " + path]

    def test_continuations_align_under_the_hint_label(self, capsys,
                                                       monkeypatch):
        hint = self._err(capsys, monkeypatch, "short", self.HINT)[1:]
        # Without this the assertion below is `all([])` on an unwrapped hint.
        assert len(hint) > 1, hint
        assert hint[0].startswith("  hint: ")
        assert all(ln.startswith(" " * len("  hint: ")) for ln in hint[1:])

    def test_a_multi_line_hint_keeps_the_breaks_its_author_chose(
            self, capsys, monkeypatch):
        # gh's own failure text arrives with newlines in it; they are the
        # author's paragraph breaks, and wrapping must fold within them.
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: 80)
        output.err("failed", "first line\nsecond line")
        lines = capsys.readouterr().err.rstrip("\n").split("\n")
        assert lines[1] == "  hint: first line"
        assert lines[2] == "        second line"

    def test_a_token_wider_than_the_pane_overflows_whole(self, capsys,
                                                          monkeypatch):
        # CLAUDE.md's rule, on the half that wraps: a span wider than the
        # pane is not broken. A 64-character fingerprint must stay
        # comparable by eye even at 40 columns.
        digest = "a" * 64
        lines = self._err(capsys, monkeypatch, "digest mismatch",
                          "compare `%s` by eye" % digest)
        assert any(digest in ln for ln in lines), lines

    def test_a_blank_line_inside_a_hint_survives(self, capsys, monkeypatch):
        # A blank paragraph break is a line the author wrote, not an empty
        # wrap result to drop.
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: 80)
        output.err("boom", "first\n\nsecond")
        lines = capsys.readouterr().err.rstrip("\n").split("\n")
        assert lines[1:] == ["  hint: first", "        ", "        second"]

    def test_a_short_error_is_still_one_line(self, capsys, monkeypatch):
        assert self._err(capsys, monkeypatch, "no such skill: x") == [
            "Error: no such skill: x"]
