# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Terminal output helpers — colors, symbols, tables.

Conventions used across all commands:
  ok("copied to ...")    ->  "  ✓ copied to ..."           (green check)
  warn("...")            ->  "  ! ..."                     (yellow)
  err("...")             ->  "Error: ..." on stderr        (red)
  info("...")            ->  plain indented line
  heading("...")         ->  bold section header
"""
from __future__ import annotations

import contextlib
import os
import re
import sys
import textwrap
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import NamedTuple

from . import typedvalue

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
RED = "\033[31m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
BLUE = "\033[34m"
MAGENTA = "\033[35m"
CYAN = "\033[36m"


def harden_console_encoding() -> None:
    """Reconfigure stdout/stderr to UTF-8.

    boost's own output uses non-ASCII (checkmarks, em dashes, arrows); a
    console whose codepage isn't UTF-8 — chiefly Windows' legacy codepages —
    raises UnicodeEncodeError on that output otherwise. reconfigure() is
    missing on some wrapped/piped streams (e.g. under certain test harnesses),
    so skip a stream that doesn't have it rather than fail startup over it.
    """
    for stream in (sys.stdout, sys.stderr):
        # getattr, not hasattr+call: same guard, but it also gives the type
        # checkers a concrete optional to narrow (TextIO has no `reconfigure`).
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(OSError, ValueError):
                reconfigure(encoding="utf-8", errors="replace")


_STDIN = object()   # "read sys.stdin at call time" — None means fd 0 closed


def stdin_is_tty(stream: object = _STDIN) -> bool:
    """True when standard input is an interactive terminal.

    The one test every "is someone there to answer?" check goes through.
    A bare ``sys.stdin.isatty()`` crashed with AttributeError when fd 0 was
    closed at launch (``boost uninstall x <&-``), because Python then sets
    ``sys.stdin`` to None; a stream closed or detached later raises
    ValueError/OSError instead. Every one of those means nobody is typing,
    so each answers False — the same as a pipe.

    ``stream`` lets a caller pass the stdin it already holds (a module that
    reads both streams off its own ``sys``); it defaults to ``sys.stdin``
    read at call time, not import time, so a swapped stdin is honoured.
    """
    if stream is _STDIN:
        stream = sys.stdin
    try:
        return bool(stream.isatty())  # type: ignore[attr-defined]
    except (AttributeError, ValueError, OSError):
        return False


def tolerate_undecodable_stdin(stream: object = _STDIN) -> None:
    """Make a line read from stdin replace bytes it cannot decode.

    Python 3.12–3.14 open a piped stdin with ``errors="strict"`` outside UTF-8
    mode, so one Latin-1 byte (``printf 'caf\\xe9' | boost chat``) raised
    UnicodeDecodeError out of ``input()`` and into the crash handler. A
    question with a U+FFFD in it is still a question. A stream that cannot be
    reconfigured (closed, already read, not a TextIOWrapper) is left alone.
    """
    if stream is _STDIN:
        stream = sys.stdin
    if getattr(stream, "errors", None) != "strict":
        return
    with contextlib.suppress(AttributeError, ValueError, OSError):
        stream.reconfigure(errors="replace")  # type: ignore[attr-defined]


def use_color(stream=None) -> bool:
    """True when ANSI color should be emitted on `stream` (default stdout).

    BOOST_COLOR=always/never is boost's explicit override and beats
    NO_COLOR, CLICOLOR_FORCE and the TTY check.
    """
    # BOOST_COLOR is boost's own explicit override and wins over everything
    # else (most-specific-wins): always/never force it on/off regardless of
    # NO_COLOR, CLICOLOR_FORCE or the TTY check. Anything else (incl. "auto")
    # falls through to the standard detection below.
    override = os.environ.get("BOOST_COLOR", "").lower()
    if override in ("never", "off", "0"):
        return False
    if override in ("always", "force", "1"):
        return True
    if os.environ.get("NO_COLOR"):
        return False
    if typedvalue.env_flag("CLICOLOR_FORCE"):
        return True
    # TERM=dumb (Emacs shell/compile buffers, some CI log viewers) is a TTY
    # that renders escapes as junk: no color, and — since color_level() and
    # the spinner build on this — no in-place animation either. Checked after
    # the explicit overrides, so BOOST_COLOR=always / CLICOLOR_FORCE still win.
    if os.environ.get("TERM") == "dumb":
        return False
    stream = stream or sys.stdout
    return hasattr(stream, "isatty") and stream.isatty()


def _span(code: str, text: str) -> str:
    """``code + text + RESET``, applied to each line on its own.

    One span across a newline opens the style on line 1 and closes it at the
    end of the last: a reader that stops early (``… 2>&1 | head -2``) is left
    inside an unterminated style, and lines 2+ carry no code of their own. A
    multi-line hint from `err` did exactly that. Every painter below routes
    through here, so no emitter can reintroduce it.
    """
    return "\n".join(code + line + RESET for line in text.split("\n"))


def c(text: str, *styles: str, stream=None) -> str:
    """Wrap text in the given SGR styles + RESET; plain when color is off.

    ``stream`` is the stream the painted text is about to be written to, and
    it is what decides whether to paint — the rule :func:`role` already
    follows. Defaulting to stdout is right for the emitters that print there
    and wrong for every one that does not, and each case got the other's
    answer: `boost … 2>log` on a terminal wrote five escape sequences into
    the log, while `boost … >out` printed `Error:` on the terminal with no
    colour at all. Keyword-only, because the styles are varargs.
    """
    if not styles or not use_color(stream):
        return text
    return _span("".join(styles), text)


# --------------------------------------------------------------------------- #
# Aurora palette — bring the web design system (style/boost.css :root) into the
# terminal as 24-bit truecolor, degrading to 16-color then to plain text.
# Everything below builds on use_color(), so NO_COLOR / non-TTY still win.
# --------------------------------------------------------------------------- #

def color_level(stream=None) -> int:
    """Terminal color support: 0 = none, 1 = basic (16), 2 = truecolor.

    Builds on use_color(); truecolor is claimed only when the terminal
    advertises it via COLORTERM (truecolor/24bit), or when color is forced.
    """
    if not use_color(stream):
        return 0
    env = os.environ.get("COLORTERM", "").lower()
    if "truecolor" in env or "24bit" in env:
        return 2
    if typedvalue.env_flag("CLICOLOR_FORCE"):
        return 2
    return 1


def rgb(r: int, g: int, b: int) -> str:
    """A 24-bit foreground SGR escape for the given color channels."""
    return "\033[38;2;%d;%d;%dm" % (r, g, b)


# Aurora palette — the single source of truth for boost's terminal colors.
# These RGB triples mirror the web design system's :root tokens in
# style/boost.css and must be kept in lockstep with it; everything else here
# (the gradient, brand tints, badges) is derived from them, never re-typed.
TOKENS = {
    "cyan":   (0x40, 0xcb, 0xe3),   # --cyan   #40cbe3
    "violet": (0xcc, 0x9e, 0xff),   # --violet #cc9eff
    "pink":   (0xf5, 0x8f, 0xd7),   # --pink   #f58fd7
    "green":  (0x4a, 0xde, 0x80),   # --green  #4ade80
    "yellow": (0xfa, 0xcc, 0x15),   # --yellow #facc15
}

# Each Aurora token pairs its truecolor value with a 16-color fallback, so the
# brand still reads on terminals without truecolor.
_AURORA = {
    "cyan":   (TOKENS["cyan"], CYAN),
    "violet": (TOKENS["violet"], MAGENTA),
    "pink":   (TOKENS["pink"], MAGENTA),
    "green":  (TOKENS["green"], GREEN),
    "yellow": (TOKENS["yellow"], YELLOW),
}

# The signature cyan -> violet -> pink gradient (style/boost.css --grad).
_GRAD_STOPS = (TOKENS["cyan"], TOKENS["violet"], TOKENS["pink"])


def aurora(text: str, name: str, stream=None) -> str:
    """Paint text in an Aurora brand color, degrading gracefully by level."""
    level = color_level(stream)
    if level == 0:
        return text
    triple, fallback = _AURORA[name]
    code = rgb(*triple) if level == 2 else fallback
    return _span(code, text)


# --------------------------------------------------------------------------- #
# Semantic color roles — name the *intent* (accent / brand / success / warn /
# danger / muted), never the raw code. Every surface resolves its color through
# this one table, so a re-theme is a single edit here instead of a repo-wide
# sweep, and each call site reads as meaning ("danger") rather than mechanics
# ("RED"). Brand hues resolve through the Aurora palette (truecolor -> 16-color
# -> plain); danger/muted map to base SGR attributes that have no Aurora token.
# --------------------------------------------------------------------------- #
ROLES = {
    "accent":  ("aurora", "cyan"),
    "brand":   ("aurora", "violet"),
    "success": ("aurora", "green"),
    "warn":    ("aurora", "yellow"),
    "danger":  ("sgr", RED),
    "muted":   ("sgr", DIM),
}


def role(text: str, name: str, bold: bool = False, stream=None) -> str:
    """Paint text by semantic role instead of a raw color code.

    Roles resolve through ROLES so re-theming is a one-file edit; they degrade
    truecolor -> 16-color -> plain exactly like the rest of this module. Pass
    bold=True for an emphasized variant (the weight, like color, is dropped
    when color is off).
    """
    if color_level(stream) == 0:
        return text
    kind, value = ROLES[name]
    painted = aurora(text, value, stream) if kind == "aurora" else _span(value, text)
    # Per line too: BOLD before line 1 alone would leave lines 2+ regular.
    return "\n".join(BOLD + ln for ln in painted.split("\n")) if bold else painted


def _lerp(a, b, t: float):
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def gradient(text: str, stream=None) -> str:
    """Paint text with the per-character Aurora gradient (cyan->violet->pink).

    Truecolor only; on 16-color terminals it falls back to a single brand
    color, and to plain text when color is off.
    """
    level = color_level(stream)
    if level == 0 or not text:
        return text
    if level == 1:
        return aurora(text, "violet", stream)
    stops = _GRAD_STOPS
    span = len(stops) - 1  # number of gradient segments
    n = len(text)
    out = []
    for i, ch in enumerate(text):
        t = i / (n - 1) if n > 1 else 0.0
        seg = min(int(t * span), span - 1)
        local = t * span - seg
        out.append(rgb(*_lerp(stops[seg], stops[seg + 1], local)) + ch)
    out.append(RESET)
    return "".join(out)


def _wrap_lines(msg: str, lead: int, stream=None) -> list[str]:
    """Wrap `msg` for an emitter whose own prefix costs `lead` columns.

    Returns at least one line so an emitter never silently prints nothing for a
    message it was given; the emitter decides what its prefix and continuation
    padding look like.

    ``stream`` is the one the emitter is about to print to, and it must be
    passed: a caller that omits it gets stdout's pane for a line that may not
    land there. None means stdout, which is the right default only for the
    emitters that have no other option.
    """
    return wrap(msg, term_width(stream=stream) - lead) or [msg]


def _stdout_first(stream) -> None:
    """Flush stdout before a line goes to any other stream.

    Into a pipe stdout is block-buffered and stderr is not, so `boost import
    many 2>&1 | cat` printed "Error: multiple skills found" above the listing
    it refers to — the table was still sitting in stdout's buffer. Every
    emitter that can write elsewhere calls this first, so callers never have
    to remember. A line bound for stdout itself needs no flush and gets none.

    A flush that fails (the reader closed the pipe) is swallowed: the line
    about to be written is usually the error, and losing it to a broken stdout
    helps nobody. The same failure still surfaces at the final flush in
    ``cli._route``, where it is handled. With fd 1 closed at launch
    (``boost … >&-``) Python sets ``sys.stdout`` to None: nothing is held, so
    there is nothing to flush.
    """
    if stream is None or sys.stdout is None or stream is sys.stdout:
        return
    with contextlib.suppress(OSError, ValueError):
        sys.stdout.flush()


def ok(msg: str) -> None:
    """Print msg as an indented success line with a green check mark."""
    print("  " + role("✓", "success") + " " + msg)


def warn(msg: str, stream=None, wrap: bool = False) -> None:
    """Print msg as an indented `!` warning line, all in the warn role.

    ``stream`` exists for the commands that also speak JSON on stdout: a notice
    about *which corpus answered* has to survive `--json`, and the old choice
    was between corrupting the JSON and suppressing the notice entirely. Passing
    ``sys.stderr`` keeps both.

    ``wrap`` is opt-in per call site rather than always-on, because not every
    long line is prose: `pulse`'s `source=` paths and `fingerprint`'s hash are
    data, and folding those destroys the information the line exists to carry.
    Prose hints pass it; data lines do not.

    Colour is decided by the stream the line is written to, not by stdout:
    `boost bundle dump > Boostfile` sends its notice to a terminal while
    stdout is a file, and `2>log` sends it to a file while stdout is a
    terminal. Asking stdout left the first plain and wrote escape codes into
    the second.
    """
    body = _wrap_lines(msg, 4, stream) if wrap else [msg]
    _stdout_first(stream)
    for i, line in enumerate(body):
        lead = "  " + role("!", "warn", stream=stream) + " " if i == 0 else "    "
        print(lead + role(line, "warn", stream=stream), file=stream)


def err(msg: str, hint: str | None = None, wrap: bool = False) -> None:
    """Print `Error: msg` to stderr, plus a dim hint line when given.

    A hint that carries its own newlines — gh's own multi-line failure text,
    passed through as-is — used to print continuation lines flush at column
    0, unindented and visually disconnected from the "hint:" label above
    them. Every line after the first is indented to align under it instead.

    **The hint always wraps; the message only when the caller says it is
    prose**, which is the chrome/data split CLAUDE.md draws, applied to a
    line that carries one of each. A hint is a remedy sentence by
    construction — the same strings `dense.fix_hint` hands `boost doctor`
    and `boost search`, which fold them — and one of those reached here
    through ``BoostError`` at 173 columns while the surfaces beside it
    printed it at 40. A message is *usually* a label and a path (`no such
    directory: /very/long/...`), and folding that moves the path off the
    label it names: eleven tests across five files assert the adjacency, and
    a user greps for it. So ``wrap`` is opt-in per call site, exactly as it
    is for :func:`warn`, :func:`info` and :func:`dim`; a message that is a
    sentence passes it, and everything else overflows whole, as an over-wide
    token does inside :func:`wrap`.

    Each line the caller supplied is wrapped on its own, so a multi-line
    hint keeps the breaks its author chose.
    """
    _stdout_first(sys.stderr)
    head = "Error: "
    body = _wrap_lines(msg, len(head), sys.stderr) if wrap else [msg]
    print(c(head, RED, BOLD, stream=sys.stderr) + body[0], file=sys.stderr)
    for line in body[1:]:
        print(" " * len(head) + line, file=sys.stderr)
    if hint:
        lead = "  hint: "
        lines: list[str] = []
        # `if hint` above guarantees splitlines() is non-empty.
        for para in hint.splitlines():
            lines.extend(
                _wrap_lines(para, len(lead), sys.stderr) if para else [""])
        print(c(lead + ("\n" + " " * len(lead)).join(lines), DIM,
                stream=sys.stderr),
              file=sys.stderr)


def info(msg: str = "", stream=None, wrap: bool = False) -> None:
    """Print msg indented two spaces; a blank line when msg is empty.

    ``stream`` as in :func:`warn` — so a hint can accompany a stderr notice.
    ``wrap`` as in :func:`warn`, and it never turns the empty message into no
    output at all: a caller printing a blank spacer still gets its blank line.
    """
    _stdout_first(stream)
    if wrap and msg:
        for line in _wrap_lines(msg, 2, stream):
            print("  " + line, file=stream)
        return
    print("  " + msg if msg else "", file=stream)


# C0 and C1 controls and DEL. ESC is the one that matters: `\x1b[1A\x1b[2K`
# moves the cursor up and erases, so a single crafted field can rewrite rows
# already printed above it; `\x1b]0;…\x07` retitles the window, `\x1b[8m`
# hides what follows, and C1 `\x9b` is a one-byte CSI on terminals that honor
# 8-bit controls. Tab and newline are matched separately so they can become a
# space rather than vanish — see `plain`.
#
# The Unicode bidi embeddings, overrides and isolates (U+202A-202E,
# U+2066-2069) and the directional marks (U+200E/U+200F, Arabic U+061C) go
# too. They are not terminal controls, but a bidi-aware terminal obeys them:
# an unclosed U+202E in a version cell renders the rest of the line right to
# left, the columns boost printed after it included. RTL *letters* are untouched — only the
# invisible formatting characters that reorder their neighbours are removed.
_CONTROL_RE = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_FOLD_RE = re.compile(r"[\t\n]")


def plain(text: object) -> str:
    """Make text boost did not author safe to print to a terminal.

    The one helper for every print path that echoes tap data: frontmatter
    name, description, version, tags and category, file and symlink names,
    and anything from a network response. Harmless as data, such text is
    executable-ish once rendered — the terminal, not boost, decides what an
    escape sequence means — so it is sanitised at the point of display and
    never at scan time, which would change what ``--json`` reports.

    The control *byte* is removed, not the whole sequence: every CSI/OSC/DCS
    needs its ESC (or C1) introducer, so dropping that one byte leaves the rest
    inert text (``]0;PWNED``, ``[31m``) and is not bypassable the way a parser
    of each terminator grammar would be. Tab and newline become one space
    rather than passing through: frontmatter decodes ``"a\\nb"`` in a quoted
    scalar, and a newline in a one-line field would let it start a fresh line
    that impersonates boost's own ``✓ installed`` output; a space keeps the
    word boundary either way. ``\r`` is a control like any other and goes.

    Apply it to the raw field *before* coloring, truncating or padding it —
    boost's own SGR codes must be the only escapes in the result.

    Typed ``object`` rather than ``str`` because the callers are feeding it
    parsed JSON — a field that is documented as a string is still whatever the
    remote sent, and coercing here beats a TypeError at render time.
    """
    return _CONTROL_RE.sub("", _FOLD_RE.sub(" ", str(text)))


def visible(text: object, fold: bool = False) -> str:
    """Show each control in tap text as its escape, for a reader inspecting it.

    :func:`plain`'s sibling for the commands whose job is to show a file as
    it is — ``boost cat`` and ``boost preview`` on a terminal, the read
    before an install. Dropping the control byte there would hide exactly
    what the reader is looking for, so each control in :func:`plain`'s set
    is spelled out instead: ``\\x1b`` for a C0 or C1 control or DEL,
    ``\\u202e`` for a bidi or directional mark. Every sequence then reads as
    inert text (``\\x1b]0;PWNED\\x07``) and nothing reaches the terminal to
    retitle the window, hide a line or erase one.

    Tab and newline stay, since a file's lines and indentation are its
    content; ``fold`` turns them into a space instead, as :func:`plain`
    does, for a field printed inside one line. Apply it before coloring,
    wrapping or padding, as with :func:`plain`.
    """
    s = str(text)
    if fold:
        s = _FOLD_RE.sub(" ", s)
    return _CONTROL_RE.sub(_spelled, s)


def _spelled(m: re.Match) -> str:
    """The escape that :func:`visible` prints for one control character."""
    code = ord(m.group())
    return "\\x%02x" % code if code < 0x100 else "\\u%04x" % code


def plain_fields(value):
    """:func:`plain` over every string inside a catalog entry or lock row.

    For a render path that reads many fields off one record (``boost info``,
    ``boost list``), where wrapping each read is how one gets missed. Dicts,
    lists and tuples are rebuilt with their strings sanitised, keys included;
    numbers, bools and None pass through untouched, so ``e.get("pinned")``
    still reads the same. Display copies only — never write one back.
    """
    if isinstance(value, str):
        return plain(value)
    if isinstance(value, dict):
        return {plain_fields(k): plain_fields(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(plain_fields(v) for v in value)
    return value


def dim(msg: str, wrap: bool = False, indent: int = 0) -> None:
    """Print msg in the muted role (dim when color is on).

    ``wrap`` as in :func:`warn`. ``indent`` is a left margin, in columns, that
    every line keeps — the first and each wrapped continuation alike — and
    that the wrap budget pays for, the way :func:`kv` pays for its key column.

    A leading run of spaces in ``msg`` is the same margin spelled inline, and
    is counted as one: forty call sites write ``dim("  hint")`` because `dim`
    otherwise prints flush left. Without that, ``wrap=True`` on such a line
    lost the margin from its first line (the tokenizer drops leading
    whitespace) and budgeted the full pane width for a line printed two
    columns in, overflowing by exactly the margin it then failed to draw.
    """
    body = msg.lstrip(" ")
    margin = " " * (indent + len(msg) - len(body))
    if not wrap:
        print(role(margin + body, "muted"))
        return
    for line in _wrap_lines(body, len(margin)):
        print(role(margin + line, "muted"))


def heading(msg: str, stream=None) -> None:
    """Print a bold section header led by the accent `==>` marker.

    ``stream`` as in :func:`warn` — a report header must follow its content
    off stdout when a caller's stdout carries something else (e.g. `absorb`
    without ``--install`` writes the generated SKILL.md there).
    """
    # Brand the section marker in the accent role (Aurora cyan — truecolor,
    # 16-color fallback, plain under NO_COLOR) so every command's headers read
    # as one system.
    _stdout_first(stream)
    print(role("==>", "accent", stream=stream) + " "
          + c(msg, BOLD, stream=stream), file=stream)


def verdict(ok: bool, msg: str) -> None:
    """A dashboard verdict line: a success dot + text when healthy, warn when
    not — both the dot and the message resolve through the same role so the
    line reads as one on-theme unit."""
    name = "success" if ok else "warn"
    print("  " + role("●", name) + " " + role(msg, name))


def _columns_env() -> int | None:
    """An explicit ``COLUMNS``, or None when it is unset or not a width.

    This is ``shutil``'s own rule written out, because the module now has to
    apply it in two places and used to apply two different ones: this path
    inherited ``int()`` from ``shutil`` while :func:`pane_width` asked
    ``.strip().isdigit()``, so ``COLUMNS=+100`` was a hundred-column pane for
    a table and no pane at all for a hint. A non-positive value is not a
    width and reads as unset, which is what ``shutil`` does with it too.
    """
    try:
        columns = int(os.environ["COLUMNS"])
    except (KeyError, ValueError):
        return None
    return columns if columns > 0 else None


def _tty_width(stream) -> int | None:
    """Columns of the terminal behind `stream`, or None when it has none.

    ``os.get_terminal_size`` rather than ``shutil``'s, because shutil's takes
    no stream: it reads ``sys.__stdout__`` and nothing else, which is the
    whole bug this function exists to fix. Each exception in the tuple is
    reachable — ``AttributeError`` when the stream is None (``boost … >&-``
    leaves ``sys.stdout`` None, as :func:`_stdout_first` already documents),
    ``ValueError``/``OSError`` from ``fileno()`` on a buffer that has no
    descriptor or from the ioctl on a file or pipe. ``or None`` folds a
    terminal claiming zero columns into "no terminal", as shutil does.
    """
    try:
        return os.get_terminal_size(stream.fileno()).columns or None
    except (AttributeError, ValueError, OSError):
        return None


def term_width(default: int = 80, stream=None) -> int:
    """Best-effort column count for `stream`; `default` when detached.

    ``stream`` defaults to stdout, which is right for the ~15 command-layer
    callers that print there. It exists because the emitters that write
    *elsewhere* were sizing their lines by stdout's pane: `boost install x
    >out` folded a hint on a 200-column terminal to 76 columns, because
    stdout was a file and the 80-column fallback applied, and `2>log` wrote
    the terminal's full width into the log. Colour already resolves per
    stream (:func:`use_color`, :func:`role`); width now does too.

    There is deliberately no second chance through ``sys.__stdout__`` when
    the stream cannot answer. Falling back to it would size a redirected
    stderr by the terminal again — the bug, restored.
    """
    return (_columns_env()
            or _tty_width(sys.stdout if stream is None else stream)
            or default)


def pane_width(stream=None) -> int | None:
    """The pane to fit *data* to, or None when there is no pane.

    :func:`term_width` always answers a number — 80 when stdout is detached —
    which is right for chrome and wrong for data. A pipe has no pane, so
    fitting a table to an assumed 80 columns clips the NAME column that
    ``boost list | grep`` is matching on and that `untap`/`update` take as an
    argument. An explicit ``COLUMNS`` is a deliberate answer about width and is
    honored either way, TTY or not.
    """
    columns = _columns_env()
    if columns:
        return columns
    stream = stream or sys.stdout
    if hasattr(stream, "isatty") and stream.isatty():
        return term_width(stream=stream)
    return None


def truncate(text: str, width: int, ellipsis: str = "…") -> str:
    """Collapse whitespace (including literal \\n / \\t escapes) to single
    spaces, then clip to at most `width` display *columns* with a trailing
    ellipsis.

    Keeps list output to one tidy line each — a 2,000-char blob becomes a
    scannable snippet instead of blowing up the pane. Clips by column width
    (delegating to :func:`_clip_visible`), not character count: a
    codepoint-counted clip let a CJK/emoji-heavy string (each cell 2 columns
    wide) overflow the pane it was meant to fit.
    """
    text = text.replace("\\n", " ").replace("\\t", " ").replace("\\r", " ")
    text = " ".join(text.split())
    if width <= 0:
        return ""
    if visible_len(text) <= width:
        return text
    if width <= len(ellipsis):
        return ellipsis[:width]
    return _clip_visible(text, width, ellipsis)


def badge(label: str, hue: str = "cyan") -> str:
    """A compact status pill for identity cards — an Aurora-tinted [label]
    (plain under NO_COLOR), echoing the web design system's .badge pills."""
    return aurora("[" + label + "]", hue)


_ANSI_RE = re.compile(r"\033\[[0-9;]*m")


def _char_width(ch: str) -> int:
    """Terminal display width of one character: 2 for wide/fullwidth CJK and
    most emoji, 0 for a combining mark, 1 otherwise.

    A pure-stdlib approximation of wcwidth via ``unicodedata`` — no dependency
    to earn just for column math, and the two classes it distinguishes
    (``unicodedata.east_asian_width`` returning "W"/"F") are exactly the ones
    that render two columns wide in every terminal this CLI targets.
    """
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def visible_len(s: str) -> int:
    """Column width of a string: ANSI escapes cost nothing, a wide character
    (CJK, most emoji) costs 2, everything else costs 1.

    ``len()`` alone undercounts any string holding a double-width character,
    which is what silently misaligned a table the moment a cell held an emoji
    or CJK text — the column budget was measured a codepoint short of what
    the terminal actually draws.

    ASCII skips the per-character walk: no ASCII codepoint is wide or
    combining, so its width *is* its length once escapes are gone. The walk
    through ``unicodedata`` was most of a non-TTY ``boost browse`` of a
    63k-row catalogue (752k calls here, 7.4M ``_char_width`` calls).
    """
    if s.isascii():
        return len(_ANSI_RE.sub("", s)) if "\033" in s else len(s)
    return sum(_char_width(ch) for ch in _ANSI_RE.sub("", s))


# One pattern, not a backtick scan and a bold scan merged afterward:
# `finditer` on a single alternation advances left-to-right through the same
# string, so a backtick span and a bold span can never be found to "overlap"
# — whichever one's opening delimiter comes first at a given position is the
# one that matches there. Two independent passes would have to re-derive
# that ordering by hand.
_ATOMIC_SPAN_RE = re.compile(r"`[^`]*`|\*\*[^*]+\*\*")


def _glued(text: str, i: int) -> bool:
    """True when `text[i]` exists, is not whitespace, and not a span delimiter."""
    return i < len(text) and not text[i].isspace() and text[i] not in "`*"


def _wrap_tokens(text: str) -> list[str]:
    """Split text into wrap units, keeping each `code span` or `**bold span**` whole.

    A backtick span is one token even though it contains spaces, because the
    spans in boost's hints are shell commands the user is meant to select and
    paste — `pip install "boost-skill-cli[rag]"`. A `**bold**` span is atomic
    for a different reason: `commands/info.py`'s `_render_markdown` wraps a
    line first and colorizes each wrapped chunk after, via the same regex
    `_inline()` uses (``\\*\\*([^*]+)\\*\\*``) — a span split across that wrap
    boundary lands its `**` markers in two different chunks, so neither chunk
    matches the regex and the literal asterisks leak into the rendered output
    instead of becoming bold text. Everything outside a span is split on
    whitespace, which collapses runs and newlines the way :func:`truncate`
    does; the span itself is copied verbatim, so a command that legitimately
    holds two spaces survives.

    Each span also absorbs punctuation glued directly against its delimiters
    with no whitespace between, so a source string like ``(see `x y`)``
    stays one token and `wrap()` never manufactures a space the source never
    had. That absorption is a pair of plain index scans (`_glued`), not a
    wider regex: a quantifier written to match it (``\\S*`[^`]*`\\S*``) lets
    the engine backtrack the leading run into the following literal backtick
    for every starting position, which is quadratic in the length of an
    unterminated glued run — worth avoiding even though nothing here reads
    from outside the process, since these are still user-composed strings
    (a skill name, a tap path) flowing into `out.warn`/`out.info`. The scan
    stops at a backtick or asterisk on either side for the same reason the
    regexes exclude them: an adjacent ``` `beta` ``` or ``**beta**`` must
    start its own span, not fold into the one before it, or two spans
    separated only by ordinary prose would bridge into one unbreakable token.

    An unterminated backtick or `**` simply never matches, and its text wraps
    as ordinary words. That is the right failure: a half-open span is a typo
    in the message, not a reason to refuse to render it.
    """
    parts: list[str] = []
    pos = 0
    for m in _ATOMIC_SPAN_RE.finditer(text):
        start, end = m.start(), m.end()
        if start < pos:
            continue  # already absorbed into the previous span's suffix
        while start > pos and _glued(text, start - 1):
            start -= 1
        while _glued(text, end):
            end += 1
        parts.extend(text[pos:start].split())
        parts.append(text[start:end])
        pos = end
    parts.extend(text[pos:].split())
    return parts


def wrap(text: str, width: int | None = None, indent: str = "") -> list[str]:
    """Greedy word-wrap to `width` visible columns, never splitting a code span.

    Returns one string per line: the first bare, the rest prefixed with
    `indent`, and every one measured with :func:`visible_len` so a coloured
    message is bounded by what the pane shows rather than by its byte count.
    ``width`` defaults to the live terminal.

    **A token wider than the line is emitted whole and overflows.** That is
    deliberate and it is the reason this is not `textwrap.wrap(break_long_words
    =True)`: the tokens that hit this case are the backticked commands, and a
    command chopped at column 80 is worse than useless — the user pastes it and
    it fails. One long line the terminal soft-wraps still yields the right text
    on a copy.

    Empty (or all-whitespace) text wraps to no lines at all, so a caller can
    tell "nothing to say" from "one blank line".
    """
    width = term_width() if width is None else width
    tokens = _wrap_tokens(text)
    if not tokens:
        return []
    pad = visible_len(indent)
    lines: list[str] = []
    cur = ""
    for tok in tokens:
        # The first line spends the full width; every later one pays for the
        # indent. No floor under the subtraction: a pane narrower than its own
        # indent yields a limit no token can meet, and each token lands on its
        # own line — which is the same answer a floor of 1 gives, because the
        # fit test below is never satisfiable below 3 columns anyway.
        limit = width if not lines else width - pad
        if cur and visible_len(cur) + 1 + visible_len(tok) <= limit:
            cur += " " + tok
        else:
            if cur:
                lines.append(cur)
            cur = tok
    lines.append(cur)
    return [lines[0]] + [indent + ln for ln in lines[1:]]



def wrap_columns(text: str, width: int) -> list[str]:
    """Wrap prose to ``width`` display columns, breaking inside a word when
    one word is wider than the line.

    The prose twin of :func:`wrap`. That one emits an over-wide token whole
    because its long tokens are commands; this one is for text a pane must
    hold, where nothing may run past the edge. ``textwrap.wrap`` counts
    codepoints, so 30 full-width characters were "30 wide" and drew across 60
    columns — over the frame and onto the pane beside it. And CJK prose has
    no spaces to break at, so it is split between characters, by column.

    ASCII text takes ``textwrap.wrap`` exactly: every ASCII character is one
    column, so the codepoint count is the right one and the output is the
    same lines as before, hyphen breaks included.
    """
    width = max(1, width)
    if text.isascii():
        return textwrap.wrap(text, width=width)
    lines: list[str] = []
    cur, cur_w = "", 0
    for word in text.split():
        word_w = visible_len(word)
        if cur and cur_w + 1 + word_w <= width:
            cur, cur_w = cur + " " + word, cur_w + 1 + word_w
            continue
        if cur:
            lines.append(cur)
            cur, cur_w = "", 0
        for ch in word:
            ch_w = _char_width(ch)
            if cur and cur_w + ch_w > width:
                lines.append(cur)
                cur, cur_w = "", 0
            cur, cur_w = cur + ch, cur_w + ch_w
    if cur:
        lines.append(cur)
    return lines

#: Alias for callers that take a ``wrap`` keyword argument of their own, which
#: would otherwise shadow the function inside their own body.
wrap_text = wrap


def panel(lines, title: str | None = None, hue: str = "cyan") -> str:
    """A rounded box around one or more lines, with an Aurora-tinted border and
    an optional title set into the top rule — the terminal echo of the web
    design system's .glass / .window surfaces. Plain box under NO_COLOR.
    """
    if isinstance(lines, str):
        lines = [lines]
    # The border costs four columns — "\u2502 " on the left, " \u2502" on the right —
    # so that is what the content may not exceed. Without this the box sized
    # itself to its content and sailed past the pane: `boost count` drew 108
    # columns into an 80-column terminal, and a box whose border wraps is the
    # worst-looking overflow the CLI has, because the shape itself breaks.
    #
    # Fitted to the *pane*, not `term_width()`: a pipe has none, and fitting
    # to an assumed 80 clipped `boost count | …`'s 110-column summary to 76,
    # dropping its tail — the one panel whose lines are data. As `table` does.
    avail = pane_width()
    if avail is not None:
        room = avail - 4
        if title:
            title = _clip_visible(title, room - 2)
        lines = [_clip_visible(x, room) for x in lines]
    widths = [visible_len(x) for x in lines]
    tw = visible_len(title) if title else 0
    # A titled rule needs a space each side, hence the +2 / -2. Clipping above
    # already bounds every width by `room`, so no second clamp is needed here.
    inner = max([*widths, tw + 2])

    def b(s: str) -> str:
        return aurora(s, hue)

    rows = []
    if title:
        rows.append(b("╭─ ") + c(title, BOLD) + b(" " + "─" * (inner - tw - 1) + "╮"))
    else:
        rows.append(b("╭" + "─" * (inner + 2) + "╮"))
    for x, xw in zip(lines, widths, strict=True):
        rows.append(b("│ ") + x + " " * (inner - xw) + b(" │"))
    rows.append(b("╰" + "─" * (inner + 2) + "╯"))
    return "\n".join(rows)


# macOS-style traffic-light dots (close/minimise/zoom), matching the web
# .window .bar dots — exact truecolor with a 16-color fallback each.
_TRAFFIC = ((0xff, 0x5f, 0x57, RED), (0xfe, 0xbc, 0x2e, YELLOW),
            (0x28, 0xc8, 0x40, GREEN))


def empty_state(message: str, hint: str | None = None, wrap: bool = False) -> str:
    """A standardized empty-state: a muted ○ bullet + message, with an optional
    dim → hint on the next line. One affordance so 'nothing here' always reads
    the same across commands.

    ``wrap`` as in :func:`warn`: opt-in, folding each block to the pane rather
    than always-on, so a call site with an atomic backtick-quoted command
    (e.g. cohort's create hint) still gets that command whole rather than
    split across lines. Both markers ("○ " / "→ ") are two visible columns,
    matching the module's other 4-column-lead emitters (2-space indent + a
    2-wide marker), so message and hint wrap to the same budget.
    """
    def _block(marker: str, text: str) -> list[str]:
        body = _wrap_lines(text, 4) if wrap else [text]
        return (["  " + c(marker + body[0], DIM)]
                + ["    " + c(ln, DIM) for ln in body[1:]])

    out_lines = _block("○ ", message)
    if hint:
        out_lines += _block("→ ", hint)
    return "\n".join(out_lines)


def titlebar(title: str) -> str:
    """A terminal window title bar: traffic-light dots + a bold title, the
    terminal echo of the web .window .bar. Plain dots under NO_COLOR."""
    level = color_level()
    if level == 0:
        dots = "● ● ●"
    else:
        dots = " ".join((rgb(r, g, bl) if level == 2 else fb) + "●" + RESET
                        for r, g, bl, fb in _TRAFFIC)
    return "  " + dots + "  " + c(title, BOLD)


def meter(fraction: float, width: int = 4) -> str:
    """A tiny proportional bar for a 0..1 fraction — filled ▰ vs empty ▱.

    Uncolored on purpose so callers can Aurora-tint it by magnitude.
    """
    if fraction < 0:
        fraction = 0.0
    elif fraction > 1:
        fraction = 1.0
    filled = round(fraction * width)
    return "▰" * filled + "▱" * (width - filled)


def meter_hue(frac: float) -> str:
    """Aurora tint name for a 0..1 relevance fraction.

    The search screen's one gradient moment: magnitude rides the brand ramp
    (cyan for the top third, violet for the middle, pink below), so the
    ranking itself is the gradient. Out-of-range fractions clamp to the ends.
    """
    if frac >= 0.66:
        return "cyan"
    if frac >= 0.33:
        return "violet"
    return "pink"


#: The fraction the page's weakest row is held at. An empty ``▱▱▱▱`` on a row
#: the ranker chose to show reads as "no match", which is a claim it never
#: made; one lit cell says "last on this page" instead.
METER_FLOOR = 0.25


def relevance_fractions(scores: Sequence[float]) -> list[float]:
    """Map one screen of scores onto meter fractions, in the order given.

    The bar reads as *standing on this page*: the best row fills it, the
    weakest keeps one lit cell at :data:`METER_FLOOR`, and the rest land in
    between. So the same row can draw a different bar under a different
    ``--limit`` — the honest reading, because nothing here knows what a "good"
    BM25 or RRF score is in the absolute.

    Dividing by the top score alone cannot say this. A retrieval engine's
    top-k scores are compressed by construction, and ``round(frac * 4)`` needs
    a 12.5% gap before one of four cells goes out, so a whole screen draws the
    same bar in the same hue. Stretching the page's own span adapts to
    whatever spread it has, rather than to a constant tuned to one engine on
    one corpus.

    Equal scores carry no ordering, so a page that is all ties — and a page of
    one row — fills every bar rather than inventing a loser.
    """
    if not scores:
        return []
    lo, hi = min(scores), max(scores)
    if hi <= lo:
        return [1.0] * len(scores)
    span = hi - lo
    return [METER_FLOOR + (1.0 - METER_FLOOR) * ((s - lo) / span)
            for s in scores]


def kind_label(kind: str) -> str:
    """Bracketed display text for a catalog kind — ``[skill]`` / ``[rule]`` /
    ``[workflow]``, an unknown kind bracketed verbatim, a missing one shown as
    the default kind. The single vocabulary both search rows and the browse
    badges render, so the two surfaces cannot drift apart.
    """
    return "[%s]" % (kind or "skill")


#: Fixed cells of a search row before the name column: the 4-glyph meter, a
#: space, the 1-column installed mark, a space.
_SEARCH_FIXED = 7
#: out.info's lead-in, which the row itself never contains but must budget for.
_SEARCH_INDENT = 2
#: Visible width of the pinned curated tail, "  ★ curated".
_CURATED_TAIL_W = 11


#: A width no line reaches: what an unfitted plan (a pipe) measures against.
_UNPANED = 10 ** 6


@dataclass(frozen=True)
class SearchLayout:
    """Column plan for one search-result screen, in visible cells.

    Frozen so every row of a screen is measured against the same plan — a
    per-row recomputation is how columns come to wander.
    """
    cols: int            # full terminal width the plan was built for
    name_w: int
    kind_w: int          # 0 = the kind column is dropped
    tap_w: int           # 0 = the tap column is dropped
    desc_w: int          # room for an uncurated row's description


def search_layout(cols: int | None, names: Sequence[str],
                  kinds: Sequence[str], taps: Sequence[str]) -> SearchLayout:
    """Plan the search-result columns for a ``cols``-wide terminal.

    ``cols=None`` means there is no pane at all (a pipe — see
    :func:`pane_width`): nothing is fitted, so no column is dropped, capped or
    truncated. The name and the tap are what ``grep owner/repo`` and ``boost
    info owner/repo:name`` need whole, and a 20-cell tap cap left
    ``sickn33/antigravity…`` in a pipe that has room for anything.

    Sizing: the kind column fits the widest shown kind label (capped at
    ``[workflow]``'s 10); the name and tap columns fit the widest shown name
    and tap, **whole** when the pane has room, and the description gets the
    remainder.

    The name and the tap are the two copy targets — ``boost info tap:name``
    is built from them — so the description gives way before either is
    clipped. The plan is the first of these that leaves the description at
    least 24 cells:

    1. name whole, tap whole;
    2. name whole, tap capped at 20;
    3. name capped at 32, tap whole;
    4. name capped at 32, tap capped at 20;
    5. tap dropped, name whole;
    6. tap dropped, name capped at 32.

    An identifier is shown whole or at its cap, never in between:
    ``sickn33/antigravity-awesome-ski…`` is exactly as useless to paste as
    ``sickn33/antigravity…``, so a longer clip would spend prose on nothing.
    When a page's names fit 32 cells and its taps 20, every step above is the
    same plan, and this is the capped layout unchanged at every width.

    Past step 6 — the narrow panes — provenance is the first luxury and prose
    the last: the tap is already gone (and never shows below 84 columns);
    then the description shrinks toward its floor of 8; then the name cap
    tightens 32 → 24 → 16 → 12; the kind column is dropped outright below 48
    columns. The meter, the mark column, the name and the curated tail are
    never dropped. Every row assembled from the plan measures within ``cols``
    (indent included) for any terminal 40 cells wide or more.
    """
    if cols is None:
        return SearchLayout(
            cols=_UNPANED, name_w=max((visible_len(n) for n in names), default=1),
            kind_w=max((visible_len(kind_label(k)) for k in kinds), default=0),
            tap_w=max((visible_len(t) for t in taps), default=0),
            desc_w=_UNPANED)
    avail = cols - _SEARCH_INDENT - _SEARCH_FIXED
    kind_w = 0
    if cols >= 48:
        kind_w = min(max((visible_len(kind_label(k)) for k in kinds), default=0), 10)

    def desc_room(nw: int, tw: int) -> int:
        return (avail - nw - 2 - (kind_w + 2 if kind_w else 0)
                - (tw + 2 if tw else 0))

    name_whole = max((visible_len(n) for n in names), default=1)
    tap_whole = 0
    if cols >= 84:
        tap_whole = max((visible_len(t) for t in taps), default=0)
    name_cap, tap_cap = min(name_whole, 32), min(tap_whole, 20)
    for name_w, tap_w in ((name_whole, tap_whole), (name_whole, tap_cap),
                          (name_cap, tap_whole), (name_cap, tap_cap),
                          (name_whole, 0), (name_cap, 0)):
        if desc_room(name_w, tap_w) >= 24:
            break
    for cap in (24, 16, 12):
        if desc_room(name_w, tap_w) >= 8:
            break
        name_w = min(name_w, cap)
    return SearchLayout(cols=cols, name_w=name_w, kind_w=kind_w, tap_w=tap_w,
                        desc_w=max(8, desc_room(name_w, tap_w)))


def format_search_row(name: str, desc: str, kind: str, tap: str, frac: float,
                      *, curated: bool, installed: bool,
                      lay: SearchLayout) -> str:
    """Assemble one search-result line (without the 2-space print indent).

    Everything resolves through roles, so the plain path (NO_COLOR, pipes) is
    byte-stable text and the colored path strips back to exactly it. The
    meter glyph count never varies with color state; the installed mark's
    column is reserved either way so names align; a curated row pays for its
    pinned ``  ★ curated`` tail out of its own description.

    ``name``, ``desc`` and ``tap`` are a tap's own text, so each goes through
    :func:`plain` before it is measured or colored.
    """
    name, desc, tap = plain(name), plain(desc), plain(tap)
    row = (aurora(meter(frac), meter_hue(frac)) + " "
           + (role("●", "success") if installed else " ") + " "
           + _pad(role(truncate(name, lay.name_w), "accent"), lay.name_w))
    if lay.kind_w:
        row += "  " + _pad(role(truncate(kind_label(kind), lay.kind_w),
                                "muted"), lay.kind_w)
    if lay.tap_w:
        row += "  " + _pad(role(truncate(tap, lay.tap_w), "muted"), lay.tap_w)
    dw = lay.desc_w - (_CURATED_TAIL_W if curated else 0)
    clipped = truncate(desc, dw)
    if clipped:
        row += "  " + clipped
    if curated:
        # At the description floor the 11-cell tail is one cell wider than
        # the 2 + desc_w budget it replaces, so its lead shrinks to a single
        # space there — the ★ and its word are pinned, the gutter is not.
        lead = "  " if clipped or lay.desc_w >= _CURATED_TAIL_W - 1 else " "
        row += lead + role("★ curated", "warn")
    return row.rstrip()


def search_next_step(name: str, tap: str = "", path: str | None = None,
                     install: bool = True) -> str:
    """The note a `boost search` with no terminal on either stream closes
    on: how to read its top hit, and how to install it.

    An agent in a shell -- the only route on Cursor and Windsurf, and on any
    host with no MCP server registered -- got the ranked rows and the match
    count, and nothing about reading one before choosing. The MCP reply
    points at `boost_read`; this is the same step in commands. The name is
    tap-qualified so the command runs even where several taps ship it
    (13 real skills are called `code-reviewer`).

    ``path`` is set when the hit's tap ships its name more than once
    (:func:`catalog.same_tap_path`, the test MCP's search line applies): the
    qualified name alone then answers "matches 9 different workflows", which
    is what `boost cat affaan-m/ECC:e2e-runner` printed for this very line.
    Both commands carry it. ``.`` (a copy at the tap root) is named too, since
    leaving it off prints the ambiguous command again.

    ``install=False`` keeps only the read half, for rows no keyword matched
    (:func:`meaning_only_footer`): `boost search "asdfghjkl qwertyuiop"` told
    an agent to install the nearest neighbour of a keyboard mash.
    """
    name, tap = plain(name), plain(tap)
    ref = "%s:%s" % (tap, name) if tap else name
    if path:
        # Deferred: util imports this module. Quoted, because a hint is
        # pasted into a shell and a tap's directory may hold a space.
        from .util import shell_arg
        ref += " --path " + shell_arg(plain(path))
    read = "read one: boost cat %s" % ref
    if not install:
        return read
    return ("%s · install: boost install %s "
            "(--local for this repository only)" % (read, ref))


def meaning_only_footer(query: str, shown: int, searchable: bool = True,
                        reranked_by: str = "") -> str:
    """`boost search`'s count line when no keyword matched the query.

    Said in place of "N matches · ranked by dense vectors": the BM25 index
    matched nothing, and k-NN returns its whole pool for any query, so the
    rows are the nearest by meaning, not matches, and the pool size is an
    artifact of ``k``. ``shown`` is the rows on screen. A typo can still land
    well (`kubernetes operator` misspelt in both words still finds
    `operating-kubernetes`), so the rows are
    kept and the line says what they are.

    ``searchable`` is False when the query held no indexed term at all
    (`how to`): the spelling is not why it matched nothing, so the line does
    not send the user to check it. ``reranked_by`` names a ``--smart`` rerank,
    since this line is the only place text output names its ranker.
    """
    if searchable:
        line = ("no keyword matched %r — nearest %d by meaning only; check "
                "the spelling" % (query, shown))
    else:
        line = ("no searchable keyword in %r — nearest %d by meaning only"
                % (query, shown))
    if reranked_by:
        line += " · ranked by %s" % reranked_by
    return line


def install_use_now(kind: str, name: str, skill_md: str) -> str:
    """How to use what `boost install` just wrote in the session that ran it.

    ``skill_md`` is the installed SKILL.md, as it should be printed. The
    install banner closed on ``next: boost info <name>`` alone, while
    `boost_install` says where the text is; whether a host loads a skill
    written after its session started depends on the host, so the text is
    the step that works everywhere. A rule or workflow is written into agent
    files, so its text comes from `boost cat`.
    """
    if kind == "skill":
        return ("use it now: read %s — the files it names by relative path "
                "sit beside it" % skill_md)
    return "use it now: boost cat %s" % plain(name)


def kv(key: str, value: str, width: int = 14, wrap: bool = False) -> None:
    """Print an indented key/value line: dim key padded to width, then value.

    ``wrap`` as in :func:`warn`, and the continuations align under the *value*
    rather than the key — a value folded back to column 0 reads as a new row.
    """
    # The str() is NOT redundant despite the annotation: callers pass raw ints
    # (e.g. `boost impact` prints files_touched), which would raise TypeError.
    text = str(value)  # noqa: FURB123
    if not wrap:
        print("  " + c(key.ljust(width), DIM) + text)
        return
    lead = 2 + width
    lines = wrap_text(text, term_width() - lead) or [text]
    print("  " + c(key.ljust(width), DIM) + lines[0])
    for line in lines[1:]:
        print(" " * lead + line)


def _pad(cell: str, width: int) -> str:
    """Left-justify by *visible* width, so ANSI-colored cells still align
    (str.ljust counts the invisible escape bytes and under-pads)."""
    return cell + " " * (width - visible_len(cell))


def _rpad(cell: str, width: int) -> str:
    """Right-justify by *visible* width — the numeric-column counterpart to
    _pad, so counts line up on their ones digit like tabular figures."""
    return " " * (width - visible_len(cell)) + cell


_NUMERIC_RE = re.compile(r"-?\d+(?:\.\d+)?")

# A count column's own "no data for this row" placeholder (e.g. `boost impact`'s
# COMMITS SINCE column when a skill's git activity is unavailable). Treated like
# a blank cell below so one placeholder row doesn't knock the whole column back
# to left-aligned text — the em dash would otherwise sit misaligned under the
# right-aligned numbers around it.
_NUMERIC_PLACEHOLDER = "—"


def _numeric_col(cells) -> bool:
    """True when every non-empty cell in a column is a plain number, so the
    column reads as a count and should be right-aligned. Blank cells and the
    "—" no-data placeholder are ignored; a column of only those is not
    numeric."""
    seen = False
    for cell in cells:
        v = _ANSI_RE.sub("", str(cell)).strip()
        if v in ("", _NUMERIC_PLACEHOLDER):
            continue
        seen = True
        if not _NUMERIC_RE.fullmatch(v):
            return False
    return seen


def _clip_visible(s: str, width: int, ellipsis: str = "…") -> str:
    """Truncate to `width` *visible* columns, preserving ANSI color runs and
    closing any open color with a RESET. A no-op when the cell already fits."""
    if visible_len(s) <= width:
        return s
    if width <= 0:
        return ""
    keep = width - len(ellipsis) if width > len(ellipsis) else 0
    out_chars, vis, i, had_escape = [], 0, 0, False
    while i < len(s) and vis < keep:
        m = _ANSI_RE.match(s, i)
        if m:
            out_chars.append(m.group(0))
            had_escape = True
            i = m.end()
            continue
        w = _char_width(s[i])
        if vis + w > keep:
            break  # a wide character never gets cut in half for the ellipsis
        out_chars.append(s[i])
        vis += w
        i += 1
    result = "".join(out_chars) + ellipsis
    if had_escape and not result.endswith(RESET):
        result += RESET
    return result


def _fit_widths(widths, numeric, avail: int, sep: int = 2, floor: int = 1,
                protected=()):
    """Shrink the widest non-numeric column one step at a time until the row
    fits `avail` columns (or nothing text-like is left to shrink). Numeric
    columns are never squeezed — a truncated number is a wrong number — and
    neither are the `protected` indexes, whose cells are identifiers rather
    than prose: :func:`table`'s ``keep`` and ``whole`` columns alike, which
    :func:`_fit_columns` passes in together. A narrow pane spends its
    shrinking on chrome first."""
    widths = list(widths)
    if not widths:
        return widths
    protected = set(protected)
    text_cols = [i for i, is_num in enumerate(numeric)
                 if not is_num and i not in protected]

    def total():
        return sum(widths) + sep * (len(widths) - 1)

    while total() > avail:
        shrinkable = [i for i in text_cols if widths[i] > floor]
        if not shrinkable:
            break
        widths[max(shrinkable, key=lambda i: widths[i])] -= 1
    return widths


#: The narrowest a squeezed column may get before it is dropped instead: six
#: visible characters and the ellipsis, which still carry a word.
#:
#: Why 7: piped at COLUMNS=66, `boost hooks list` fits all six of its columns
#: with `event` squeezed to 7 — six, as it showed before columns could be
#: dropped at all. At 8 that pane lost `matcher`, 8 wide and carrying real
#: data, to buy one cell, and the row measured 61 into a 66-wide pane.
#:
#: What it costs, on what boost actually prints: `boost taps` renders UPDATED
#: as YYYY-MM-DD (`_tap_updated_display`), so a date squeezed to the floor
#: reads "2026-0…" — the month is gone, and the cell is barely more than the
#: placeholder this function exists to stop printing. At 6 it would read
#: "2026-…"; at 8, "2026-09…". A URL at the floor ("https:…") says nothing.
_MIN_COL = 7


def _fit_columns(widths, numeric, avail: int, sep: int = 2, protected=(),
                 whole=(), blank=()):
    """Choose which columns an `avail`-wide pane shows, and how wide.

    Shrinking first (:func:`_fit_widths`, down to :data:`_MIN_COL`), then
    dropping: a column that cannot be shown at a legible width is removed
    **with its separator**, which is the only move that recovers the width
    when the dead columns are leading ones — `rstrip` cannot reach a gutter
    that has data to its right, so shrinking alone left `boost hooks list` 7
    columns over an 80-column pane having already destroyed five of its six
    columns.

    An empty column — header and every cell with nothing to show, like
    `boost taps`' curated column when no tap is curated — goes before anything
    is shrunk: it carries no data and still costs a gutter, and keeping it
    squeezed the real date beside it (piped at COLUMNS=57, "2026-0…" where 56
    gave "2026-09…"). Only when the row does not fit as it is: a table that
    fits is printed exactly as it always was.

    Drop order is right to left, skipping `protected` (:func:`table`'s
    ``keep``), which is never dropped, even when empty: these tables put the
    identifier the user acts on first and the chrome that repeats on every row
    last. The drop loop never removes the last column either — an empty table
    is not a better answer than an over-wide one — and once nothing more may
    go, the floor stops applying, so that column clips to the pane the way it
    always did. When every column is protected the row overflows whole,
    unchanged.

    `whole` columns (:func:`table`'s ``whole``) are the third class: never
    shrunk, and dropped in the same right-to-left order as any other column,
    empty ones first. The width a shrink would have taken from one comes off
    the shrinkable columns, or a column goes. A whole column that is the last
    one standing overflows rather than clipping, as a protected one does: a
    clipped identifier reads like data and is not.

    `blank` names columns whose body cells are all empty although the header
    is not: `boost list`'s FLAGS, when nothing is pinned or tagged, kept its
    5-cell header and a gutter and squeezed the AGENTS beside it to
    ``windsu…``. They go with the empty columns, header and all, but only
    when the row does not fit.

    Returns the surviving column indexes (ascending) and their widths.
    """
    blank = set(blank)
    protected = set(protected)
    unshrinkable = protected | set(whole)
    show = list(range(len(widths)))

    def total(ws) -> int:
        return sum(ws) + sep * (len(ws) - 1)

    if total(widths) > avail:
        show = [i for i in show if (widths[i] and i not in blank)
                or i in protected] or show
    order = [i for i in reversed(show) if i not in protected]

    def fit(floor: int):
        return _fit_widths([widths[i] for i in show],
                           [numeric[i] for i in show], avail, sep=sep,
                           floor=floor,
                           protected=[j for j, i in enumerate(show)
                                      if i in unshrinkable])

    while True:
        fitted = fit(_MIN_COL)
        if total(fitted) <= avail:
            return show, fitted
        if not order or len(show) <= 1:
            break
        show.remove(order.pop(0))
    return show, fit(1)


def _keep_indexes(keep, headers, ncols) -> set[int]:
    """Resolve `table`'s ``keep`` — column indexes, header names, or a mix —
    to indexes. An unknown name is ignored rather than raising: a call site
    naming a header it no longer emits should lose the protection, not the
    table."""
    names = {str(h): i for i, h in enumerate(headers or ())}
    out_idx = set()
    for item in keep:
        if isinstance(item, int) and not isinstance(item, bool):
            if 0 <= item < ncols:
                out_idx.add(item)
        elif item in names:
            out_idx.add(names[item])
    return out_idx


class Compacted(NamedTuple):
    """What :func:`table` did with its ``compact`` columns.

    ``narrowed``: printed in their narrow cells, in place. ``folded``: not
    printed, because even the narrow cells had no room beside the columns
    the table would have shown without them — the caller says what they
    hold under the table instead. Both empty when every compact column fit
    whole, was empty, or there was no pane to fit.
    """
    narrowed: frozenset[int] = frozenset()
    folded: frozenset[int] = frozenset()


def table(rows, headers=None, stream=None, keep=(), text=(),
          whole=(), compact=None) -> Compacted:
    """Print an aligned table. rows: list of tuples of strings.

    Column widths are measured by visible width (ignoring ANSI color codes),
    so colored cells line up the same as plain ones. The table is width-aware:
    numeric columns are right-aligned, and when a row would overflow the
    terminal the widest text column is shrunk (its cells clipped with an
    ellipsis) so wide catalogs stay on one line instead of wrapping.

    A text column is shrunk no narrower than :data:`_MIN_COL` (7 cells), and
    a column that cannot be shown at that floor is **dropped** — the column
    and its separator, in the header and the body alike — rather than rendered
    as a placeholder that costs ink and carries nothing. A column with nothing
    in it goes first; after that the order is right to left, skipping
    ``keep``; the last surviving column is never dropped and clips to the
    pane instead, unless it is ``keep`` or ``whole``, which overflow. See
    :func:`_fit_columns`, and :func:`search_layout` for the same shape on the
    search screen. Nothing is announced: a dropped column is a layout
    decision, not an event.

    On a color terminal, columns are joined by a dim ``│`` separator — the
    terminal cousin of the web stat blocks' hairline borders. Non-color output
    (pipes, NO_COLOR, tests) keeps the plain two-space gutter byte-for-byte,
    so scripts that parse table output never see the ornament.

    ``stream`` as in :func:`warn` — a report a caller needs off stdout (e.g.
    a table printed alongside generated content on stdout) can be redirected
    as a whole.

    Fitting only happens when there is a pane to fit (:func:`pane_width`):
    piped output is emitted whole, because a clipped NAME is not the name.
    ``keep`` names the columns — by index or header — whose cells are
    identifiers rather than prose (a snapshot ID, a digest, a hook command),
    so a narrow pane shrinks the chrome beside them instead.

    ``whole`` (same resolution) names columns that may be dropped but never
    shrunk: the handle a later command takes as an argument, like the NAME
    that `boost uninstall` wants or the hook name `hooks remove -n` wants.
    ``brainstorm…`` is not a name any command accepts, so such a column is
    shown whole or not at all. Use ``keep`` instead when dropping the column
    would lose the row's point: two ``keep`` columns can outgrow the pane
    with nothing left to give, and then the row overflows whole. That is
    deliberate where it is chosen — ``boost list`` (NAME, AGENTS) and ``tap
    --dry-run`` (NAME, URL) — because a long line costs less than a clipped
    or missing identifier.

    ``text`` names columns (same index-or-header resolution as ``keep``) that
    must never right-align as numeric, however their cells look: an all-digit
    minisign fingerprint or a purely numeric version string is an identifier,
    not a count, and :func:`_numeric_col`'s content sniff cannot tell the two
    apart on its own.

    ``compact`` maps a column (same resolution) to a narrower rendering of it,
    one cell per row, for a column that is state rather than chrome. `boost
    list`'s FLAGS is the case (:mod:`listflags`): dropped at 80 columns, a
    pinned or quarantined skill read as a healthy one. It is shown whole when
    it fits, and never clipped. Where it would be clipped or dropped, the
    table is first fitted as if the column were not there, and the narrow
    cells take its place only if they fit beside every column that fit
    showed — shrinking the shrinkable ones, never dropping one — so the
    narrow form costs no column and no width the table did not already
    have. Where they do not fit, the column is *folded*: the table prints
    as it would without it, and the caller says what it held. The one
    exception is a pane narrower than the ``keep`` columns alone, which
    overflows whatever is dropped: there the narrow cells are added anyway,
    in the row. A compact column with nothing in it still goes, as any empty
    column does. Returns a :class:`Compacted` naming the columns printed
    narrow and the ones folded.
    """
    rows = [[str(x) for x in r] for r in rows]
    for key, cells in (compact or {}).items():
        if len(cells) != len(rows):
            raise ValueError("compact %r has %d cells for %d rows"
                             % (key, len(cells), len(rows)))
    all_rows = ([list(map(str, headers))] if headers else []) + rows
    if not all_rows:
        return Compacted()
    ncols = max(len(r) for r in all_rows)
    narrow = {i: [str(c) for c in cells]
              for key, cells in (compact or {}).items()
              for i in _keep_indexes((key,), headers, ncols)}
    widths = [max(visible_len(r[i]) for r in all_rows if i < len(r))
              for i in range(ncols)]
    forced_text = _keep_indexes(text, headers, ncols)
    numeric = [_numeric_col([r[i] for r in rows if i < len(r)]) and i not in forced_text
               for i in range(ncols)]
    if use_color(stream):
        sep, sep_w = " " + DIM + "│" + RESET + " ", 3
    else:
        sep, sep_w = "  ", 2
    avail = pane_width(stream)
    show = list(range(ncols))
    narrowed: frozenset[int] = frozenset()
    folded: frozenset[int] = frozenset()
    if avail is not None:
        protected = _keep_indexes(keep, headers, ncols)
        # A compact column is shown whole or narrow, never clipped.
        whole_idx = _keep_indexes(whole, headers, ncols) | set(narrow)

        def has_data(i: int) -> bool:
            return any(i < len(r) and r[i].strip() for r in rows)

        def fit():
            return _fit_columns(widths, numeric, avail, sep=sep_w,
                                protected=protected, whole=whole_idx,
                                blank=[i for i in range(ncols)
                                       if rows and not has_data(i)])

        show, fitted = fit()
        missing = frozenset(i for i in narrow
                            if i not in show and has_data(i))
        if missing:
            # Alignment stays the full column's: the letters stand for it.
            for i in missing:
                for j, r in enumerate(rows):
                    if i < len(r):
                        r[i] = narrow[i][j]
                widths[i] = max(visible_len(r[i]) for r in all_rows
                                if i < len(r))
            beside = sorted(set(show) | missing)
            unshrinkable = protected | whole_idx
            room = _fit_widths([widths[i] for i in beside],
                               [numeric[i] for i in beside], avail,
                               sep=sep_w, floor=_MIN_COL,
                               protected=[j for j, i in enumerate(beside)
                                          if i in unshrinkable])
            if sum(room) + sep_w * (len(room) - 1) <= avail:
                show, fitted, narrowed = beside, room, missing
            elif sum(fitted) + sep_w * (len(fitted) - 1) <= avail:
                folded = missing
            else:
                protected |= missing
                show, fitted = fit()
                narrowed = missing
        for i, w in zip(show, fitted, strict=True):
            widths[i] = w

    def fmt(cell: str, i: int) -> str:
        cell = _clip_visible(cell, widths[i])
        return _rpad(cell, widths[i]) if numeric[i] else _pad(cell, widths[i])

    _stdout_first(stream)
    if headers:
        # Bold each header cell individually: a whole-line wrap would be
        # cancelled at the first separator's RESET on color terminals.
        cells = [c(fmt(str(headers[i]), i), BOLD, stream=stream)
                 for i in show if i < len(headers)]
        print(sep.join(cells).rstrip(), file=stream)
    for r in rows:
        print(sep.join(fmt(r[i], i) for i in show if i < len(r)).rstrip(),
              file=stream)
    return Compacted(narrowed, folded)


_CONFIRM_BYPASS_HINT = "pass -y or set BOOST_ASSUME_YES=1 to skip this prompt"


def confirm(prompt: str, default: bool = False, quiet: bool = False,
            hint: str | None = None, interrupts: bool = False) -> bool:
    """Ask a yes/no question and return the answer as a bool.

    BOOST_ASSUME_YES forces True; non-TTY stdin and an empty answer return
    `default`; EOF or Ctrl-C returns False.

    A command's own ``-y``/``--yes`` is NOT read here: each caller passes its
    parsed flag as ``args.yes or out.confirm(...)``. This used to scan
    ``sys.argv`` for either spelling, which made one flag answer every prompt
    a run reached — `protocol open -y` and `import -y`, whose -y means "skip
    this command's prompt", also said yes to the separate, default-No
    "register MCP servers for every project on this machine?" question. A
    prompt that needs its own consent can only get it from a caller that
    asks for it by name.

    Every path that resolves to a decline (as opposed to `default` being
    True) prints the bypass hint here, once, so callers inherit it instead
    of each command growing its own reminder — see the confirm-bypass-hints
    roadmap item. ``quiet`` keeps that hint off stdout — for a caller that is
    about to print its own machine-readable (``--json``) result on a decline,
    where the hint would land as a stray prose line ahead of it. On a non-TTY
    the hint then goes to stderr rather than nowhere: that decline is
    automatic, and the caller reading the JSON (an agent never has a TTY) has
    no other way to learn that -y was the retry. ``hint`` replaces
    the default wording, and ``hint=""`` prints none: for a prompt no flag
    answers, where any bypass line would name something that changes nothing
    or advertise a blanket yes the caller means to keep out of sight.

    ``interrupts`` raises Ctrl-C (or a SIGTERM) again once the hint is out,
    for a caller that goes on to do something after a "no".
    """
    if typedvalue.env_flag("BOOST_ASSUME_YES"):
        return True
    if hint is None:
        hint = _CONFIRM_BYPASS_HINT
    if not stdin_is_tty():
        if not default and hint:
            if quiet:
                _stdout_first(sys.stderr)
                print(role(hint, "muted", stream=sys.stderr), file=sys.stderr)
            else:
                dim(hint)
        return default
    suffix = " [Y/n] " if default else " [y/N] "
    try:
        answer = input(prompt + suffix).strip().lower()
    except (EOFError, KeyboardInterrupt) as e:
        print()
        if not quiet and hint:
            dim(hint)
        if interrupts and isinstance(e, KeyboardInterrupt):
            raise
        return False
    result = answer in ("y", "yes") if answer else default
    if not result and not quiet and hint:
        dim(hint)
    return result


def decline_reason() -> str:
    """Why a :func:`confirm` with the default hint said no, for a --json payload.

    A non-TTY decline is automatic, and the payload is all a caller without a
    terminal reads, so it names the bypass. A person at a terminal who typed
    no gets no such advice — "stdin is not a terminal" would be false there.
    """
    if stdin_is_tty():
        return "declined at the prompt"
    return "stdin is not a terminal — " + _CONFIRM_BYPASS_HINT
