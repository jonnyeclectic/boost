# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""A branded ArgumentParser.

Argparse's default failure output is a raw, unstyled ``usage:`` block with a
bare ``prog: error: …`` line — nothing like boost's branded top-level dispatch
(which routes through :func:`output.err` and offers a "did you mean"). This
subclass routes a parser's own errors through the same Aurora output layer, so
a wrong invocation looks as designed as a right one.

Adopt it via :func:`parser` in place of ``argparse.ArgumentParser``. Sub-parsers
created with ``add_subparsers()`` inherit this class automatically, so a single
top-level swap brands a command's whole tree.
"""
from __future__ import annotations

import argparse
import sys
from typing import NoReturn

from .core import output as out


class _BoostHelpFormatter(argparse.HelpFormatter):
    """Wraps help/description text the way :func:`output.wrap` does,
    keeping a backtick-quoted command atomic instead of splitting it across
    lines — the same rule every other long line in this CLI follows.

    argparse's own ``HelpFormatter`` wraps with plain ``textwrap``, which
    knows nothing about a backtick span (``doctor``/``search`` interpolate
    hints ending in a pasteable ``pip install '...'``-style command; several
    ``help=`` strings quote a ``boost`` invocation the same way) — so a
    narrow terminal could split one across two lines, handing the user a
    command that does not run. Only the two text-filling hooks are
    overridden; ``_format_usage``'s own line-splitting already treats a
    metavar as one atomic part and is left alone.
    """

    def _split_lines(self, text: str, width: int) -> list[str]:
        text = self._whitespace_matcher.sub(" ", text).strip()
        return out.wrap(text, width) or [text]

    def _fill_text(self, text: str, width: int, indent: str) -> str:
        text = self._whitespace_matcher.sub(" ", text).strip()
        lines = out.wrap(text, max(width - len(indent), 1)) or [text]
        return "\n".join(indent + ln for ln in lines)


#: argparse's own wording for a required argument (or required group) left
#: out. Matched as a prefix; under a translated locale it simply never
#: matches, which keeps argparse's message rather than guessing.
_REQUIRED_ERRORS = ("the following arguments are required",
                    "one of the arguments ")


class BoostArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        # add_subparsers() creates each sub-parser via type(self)(**kwargs)
        # without forwarding formatter_class, so defaulting it here (rather
        # than in parser() below) is what brands every subcommand's --help
        # too, not just the top-level one.
        kwargs.setdefault("formatter_class", _BoostHelpFormatter)
        if sys.version_info >= (3, 14):
            # 3.14's argparse paints its own usage and help, and decides
            # whether to by asking `_colorize.can_colorize()`, which defaults
            # to `sys.stdout` -- so `boost install 2>log` on a terminal wrote
            # escape sequences into the log, the same wrong question `error()`
            # below was fixed for. Worse, they nest: the usage goes out inside
            # `out.c(..., DIM)`, and argparse's own reset after "usage: " ends
            # the dim two words in. Boost paints this text itself, against the
            # stream it is written to, so argparse must not paint it first.
            #
            # Unlike `formatter_class` above, argparse *does* forward this one
            # down: `add_parser` fills `kwargs['color']` from the parent
            # (3.14's argparse.py:1252) before building the sub-parser. It is
            # still set here rather than in `parser()` because `add_parser`
            # builds through `type(self)`, so `__init__` is the one door every
            # parser comes through.
            kwargs.setdefault("color", False)
        super().__init__(*args, **kwargs)

    def parse_known_args(self, args=None, namespace=None):  # type: ignore[override]
        # Kept so `error()` can look at what was typed: argparse checks the
        # required arguments before it reports unknown ones, and by the time
        # it calls `error()` the argv is gone.
        self._boost_argv = list(sys.argv[1:] if args is None else args)
        return super().parse_known_args(args, namespace)

    def _unknown_options(self) -> list[str]:
        """The option-like tokens in the last argv that no option claims.

        A conservative re-statement of argparse's own test, not a call into
        ``_parse_optional`` — that one changed its return shape inside 3.12
        and calls ``error()`` itself on an ambiguous prefix. A token is
        *known* when its name (before any ``=``) is an option string, an
        unambiguous-enough ``--`` prefix of one (``allow_abbrev``), or a
        known short flag with a value or more flags glued on (``-n5``).
        Everything after ``--`` is positional, and so is a token holding a
        space (``--note "-not a flag"``), as argparse itself decides.
        """
        known = self._option_string_actions
        found: list[str] = []
        for tok in getattr(self, "_boost_argv", ()):
            if tok == "--":
                break
            if (len(tok) < 2 or tok[0] not in self.prefix_chars
                    or " " in tok
                    or (self._negative_number_matcher.match(tok)
                        and not self._has_negative_number_optionals)):
                continue
            name = tok.split("=", 1)[0]
            if name in known:
                continue
            if (self.allow_abbrev and name.startswith("--")
                    and any(o.startswith(name) for o in known)):
                continue
            if tok[1] not in self.prefix_chars and tok[:2] in known:
                continue
            found.append(tok)
        return found

    def error(self, message: str, hint: str | None = None) -> NoReturn:
        """Print a branded error + dimmed usage, then exit 2 (argparse's code).

        The one exit for "you called it wrong". ``hint`` carries the example
        a hand-rolled required-argument check used to attach to a
        ``BoostError`` — which exits 1, the code for "the operation failed",
        so a script could not tell a missing KEY from a refused write.

        argparse reports a missing required argument before an unknown one,
        so `boost install -x` said "arguments are required: NAME" about a
        typo. An unknown option is the likelier mistake and the one to name
        first, so a required-argument error is replaced by the unknown
        options when there are any.
        """
        if hint is None and message.startswith(_REQUIRED_ERRORS):
            unknown = self._unknown_options()
            if unknown:
                message = "unrecognized arguments: %s" % " ".join(unknown)
        out.err(message, hint=hint)
        sys.stderr.write(out.c(self.format_usage(), out.DIM,
                               stream=sys.stderr))
        self.exit(2)


def parser(*args, **kwargs) -> BoostArgumentParser:
    """Drop-in replacement for ``argparse.ArgumentParser(...)``."""
    return BoostArgumentParser(*args, **kwargs)


def keep_abbrevs(argv: list[str], pins: dict[str, str]) -> list[str]:
    """``argv`` with each prefix in ``pins`` spelled out as its option.

    argparse accepts a unique prefix of a long option, so adding an option
    can break a command that used to work: `boost lint --t TAP` meant
    ``--tap`` until ``--triggers`` made ``--t`` ambiguous. ``pins`` maps
    such a prefix to the option it named (``{"--t": "--tap"}``); the bare
    token and its ``--t=VALUE`` form are rewritten, everything after ``--``
    is positional and left alone, and ``argv`` itself is not changed.
    """
    out: list[str] = []
    for i, tok in enumerate(argv):
        if tok == "--":
            return out + argv[i:]
        name, eq, value = tok.partition("=")
        out.append(pins[name] + eq + value if name in pins else tok)
    return out


def add_scope_flags(ap: argparse.ArgumentParser, *, scope_help: str,
                    local_help: str, global_help: str) -> None:
    """The ``--scope {user,project} | --local | --global`` selector, one shape.

    ``install``, ``uninstall`` and ``reinstall`` all address the same two
    scopes, and a user who installed with one spelling reaches for the same
    spelling to undo it — so they share this group rather than each declaring
    whichever subset it happened to grow. ``args.scope`` is ``None`` when no
    flag is given, so each command keeps its own default.
    """
    from .core import scopes
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--scope", choices=scopes.SCOPES, default=None,
                       help=scope_help)
    group.add_argument("--local", dest="scope", action="store_const",
                       const=scopes.SCOPE_PROJECT, help=local_help)
    group.add_argument("--global", dest="scope", action="store_const",
                       const=scopes.SCOPE_USER, help=global_help)
