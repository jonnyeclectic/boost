# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""boost CLI dispatcher — 81 commands across 8 groups.

Each command lives in boost_cli/commands/<module>.py as
    def cmd_<name_with_underscores>(argv: list[str]) -> int
Modules are imported lazily so `boost --help` stays instant.
"""
from __future__ import annotations

import contextlib
import difflib
import importlib
import os
import sys
import time

from . import PRODUCT, TAGLINE, __version__
from .core import interrupt, logs, nethttp, paths
from .core import output as out
from .errors import BoostError

# Global flags handled before dispatch, stripped from the command's own argv.
_GLOBAL_FLAGS = {
    "--verbose": "verbose", "-v": "verbose",
    "--debug": "debug",
    "--quiet": "quiet", "-q": "quiet",
}

# group key -> (icon token, title, description)
GROUPS = {
    "pkg":  ("pkg",  "Package Management",
             "Install, remove, update & move skills across agents"),
    "find": ("find", "Discovery & Search",
             "Find the right skill across taps and all of GitHub"),
    "info": ("info", "Skill Information",
             "Inspect, read, and explain what a skill does"),
    "tap":  ("tap",  "Registry (Taps)",
             "Add, remove, and inspect GitHub skill registries"),
    "ai":   ("ai",   "Intelligence",
             "AI-powered authoring, merging & behavior preview"),
    "chk":  ("chk",  "Quality & Health",
             "Validate, audit, and keep your setup healthy"),
    "cfg":  ("cfg",  "Configuration",
             "Config, scaffolding, policy & integrations"),
    "team": ("team", "Team & Collaboration",
             "Roll out, profile & coordinate skills across a team"),
}

# (name, group, module, summary) — the single source of truth for the
# command surface. docs/overview.html mirrors this list.
COMMANDS = [
    # Package Management (13)
    ("install",     "pkg", "pkg", "Install a skill from a tap registry"),
    ("uninstall",   "pkg", "pkg", "Remove an installed skill, rule, or workflow"),
    ("sync",        "pkg", "pkg", "Reconcile installed skills & symlinks against the lock file"),
    ("update",      "pkg", "pkg", "Sync taps or update installed skills"),
    ("reinstall",   "pkg", "pkg", "Reinstall a skill, rule or workflow (force)"),
    ("bundle",      "pkg", "pkg", "Export/install skill sets via a Boostfile"),
    ("import",      "pkg", "pkg", "Import skills from a GitHub URL or local path"),
    ("pin",         "pkg", "pkg", "Pin a skill, rule or workflow to its current version"),
    ("unpin",       "pkg", "pkg", "Allow a pinned skill, rule or workflow to update again"),
    ("snapshot",    "pkg", "pkg", "Save & restore whole skill environments"),
    ("export",      "pkg", "pkg", "Package skills as shareable zip/tar archives"),
    ("adapt",       "pkg", "pkg", "Render a skill as another framework's agent source (CrewAI, Agents SDK, LangGraph)"),
    ("run",         "pkg", "run", "Adapt a skill, wire tools & run it as a live agent"),
    # Discovery & Search (9)
    ("search",      "find", "discovery", "Search skills across tap registries (BM25; --smart reranks with Claude)"),
    ("reindex",     "find", "discovery", "Build/refresh the full-content search index"),
    ("discover",    "find", "discovery", "Search GitHub for skill repos you have not tapped yet"),
    ("recommend",   "find", "discovery", "Suggest skills based on your project's tech stack"),
    ("browse",      "find", "discovery", "Interactive full-screen TUI with fuzzy search"),
    ("index",       "find", "discovery", "Build the discovery registry via GitHub Code Search"),
    ("trending",    "find", "discovery", "Show trending items by install count"),
    ("stats",       "find", "discovery", "Install statistics & trend for a single skill"),
    ("count",       "find", "discovery", "Quick summary of installed / available / taps"),
    # Skill Information (10)
    ("list",        "info", "info", "List installed skills, rules and workflows"),
    ("info",        "info", "info", "Show detailed info about a skill"),
    ("cat",         "info", "info", "Print a skill or rule's contents"),
    ("edit",        "info", "info", "Open a skill's SKILL.md in your editor"),
    ("preview",     "info", "info", "Render a SKILL.md with rich formatting"),
    ("explain",     "info", "info", "Explain what a skill does in plain English"),
    ("log",         "info", "info", "Git log for a skill, or boost's activity log"),
    ("home",        "info", "info", "Open an item's GitHub page in the browser"),
    ("deps",        "info", "info", "Show dependency & conflict relationships"),
    ("tag",         "info", "info", "Custom labels for organizing skills"),
    # Registry (Taps) (5)
    ("tap",         "tap", "taps", "Add a git URL, GitHub repo, or local directory as a skill registry"),
    ("untap",       "tap", "taps", "Remove a registry tap"),
    ("taps",        "tap", "taps", "List all configured registry taps"),
    ("outdated",    "tap", "taps", "Show skills, rules & workflows with available updates"),
    ("catalog",     "tap", "taps", "Share the tapped catalogue so others skip the clone"),
    # Intelligence (9)
    ("chat",        "ai", "intelligence", "Ask about skills in plain language (RAG-grounded)"),
    ("distill",     "ai", "intelligence", "Merge multiple skills into one deduplicated skill"),
    ("simulate",    "ai", "intelligence", "Preview how a skill would change Claude's behavior"),
    ("infer",       "ai", "intelligence", "Generate a SKILL.md from your codebase patterns"),
    ("absorb",      "ai", "intelligence", "Turn recurring chat-history patterns into a skill"),
    ("evolve",      "ai", "intelligence", "Iteratively improve a skill from feedback"),
    ("context",     "ai", "intelligence", "Branch-aware skill activation"),
    ("focus",       "ai", "intelligence", "Temporarily prioritize skills for a work session"),
    ("impact",      "ai", "intelligence", "Correlate a skill's install date with repo activity"),
    # Quality & Health (15)
    ("doctor",      "chk", "quality", "Check installation health & report issues"),
    ("lint",        "chk", "quality", "Validate SKILL.md frontmatter & quality"),
    ("audit",       "chk", "safety", "Check installed skills against a safety blocklist"),
    ("verify",      "chk", "safety", "Validate skill quality & lock-file integrity"),
    ("drift",       "chk", "quality", "Detect installed skills diverging from source"),
    ("test",        "chk", "quality", "Validate installed skills against quality checks"),
    ("fingerprint", "chk", "quality", "Deterministic hash of the skill environment"),
    ("quarantine",  "chk", "safety", "Isolate a problematic skill, rule or workflow without uninstalling"),
    ("decay",       "chk", "quality", "Flag skills irrelevant to your current stack"),
    ("heal",        "chk", "quality", "Self-diagnose & repair the boost environment"),
    ("conflict",    "chk", "quality", "Detect contradictory rules between skills"),
    ("changelog",   "chk", "quality", "Show an item's upstream change history"),
    ("attest",      "chk", "safety", "Display/verify the install record for skills"),
    ("health",      "chk", "quality", "Dashboard of skill-environment health"),
    ("trust",       "chk", "quality", "Manage signing keys & verify tap provenance"),
    # Configuration (13)
    ("quickstart",  "cfg", "quickstart", "Tap the starter registries and index them for search"),
    ("config",      "cfg", "configuration", "Display or modify boost configuration"),
    ("clean",       "cfg", "configuration", "Clear stale caches & broken symlinks"),
    ("compact",     "cfg", "configuration", "Shrink tap clones to the files boost indexes"),
    ("create",      "cfg", "configuration", "Scaffold a new skill from a template"),
    ("policy",      "cfg", "configuration", "Manage & enforce skill governance policies"),
    ("onboard",     "cfg", "configuration", "Add skill-tracker telemetry to a repo (optionally open a PR with --pr)"),
    ("completions", "cfg", "configuration", "Generate shell tab-completion scripts"),
    ("schedule",    "cfg", "configuration", "Manage automatic skill-sync scheduling"),
    ("serve",       "cfg", "configuration", "Browse the catalogue in a browser: search, facets and a tap graph"),
    ("mcp",         "cfg", "configuration", "Register boost as an MCP server (Claude Code, Gemini CLI, Antigravity CLI, Codex CLI)"),
    ("hooks",       "cfg", "hooks", "Manage agent hooks (Claude Code, Gemini CLI, Codex CLI)"),
    ("bmad",        "cfg", "bmad", "BMAD Method autopilot — `bmad on` routes every task to a persona"),
    ("self-update", "cfg", "configuration", "Update boost itself to the latest version"),
    # Team & Collaboration (6)
    ("cohort",      "team", "team", "Controlled skill rollouts & team A/B testing"),
    ("profile",     "team", "team", "Named skill profiles for context switching"),
    ("protocol",    "team", "team", "Manage the boost:// one-click-install handler"),
    ("pulse",       "team", "team", "Team activity feed of skill-management events"),
    ("replay",      "team", "team", "View version history & roll back skills"),
    ("who",         "team", "team", "Discover who on the team has skill expertise"),
]

_BY_NAME = {name: (group, module, summary)
            for name, group, module, summary in COMMANDS}


def resolve(name: str):
    return _BY_NAME.get(name)


def print_version() -> None:
    print("%s %s" % (PRODUCT, __version__))


# Per-group accent hue — mirrors the roadmap's colored track-icons, cycling the
# Aurora palette so each command group carries its own brand color.
_GROUP_HUES = ("cyan", "violet", "pink", "green", "yellow")

# The width to lay out against when there is no pane at all: wider than any
# line boost composes, so every fit test passes and nothing is truncated.
_UNPANED = 10 ** 6


def print_help() -> None:
    """The command index, fitted to the pane.

    Every other screen in the CLI adapts — `search` drops the tap column and
    truncates at 60 columns — while this one emitted a fixed 105-column banner
    at every width and wrapped mid-word for anyone not running a wide
    terminal. Names are never clipped, because the help's whole job is to be
    an index you can copy a command out of; summaries are.

    A pipe has no pane, so nothing is fitted to one: `boost --help | grep
    install` must see the whole summary, not one clipped to an assumed 80
    columns.
    """
    cols = out.pane_width() or _UNPANED

    title_line = out.gradient(PRODUCT) + " — Homebrew for AI coding skills"
    stamp = "%s · v%s" % (TAGLINE, __version__)
    if out.visible_len(title_line) + out.visible_len(stamp) + 4 <= cols:
        print(title_line + out.c("  (%s)" % stamp, out.DIM))
    else:
        print(title_line)
        # The tagline is the first thing to go; the version never is, because
        # it is what a bug report needs.
        print(out.c(stamp if out.visible_len(stamp) <= cols
                    else "v%s" % __version__, out.DIM))
    print()

    usage = out.c("Usage:", out.BOLD) + "  boost <command> [args]"
    detail = out.c("boost help <command> for details", out.DIM)
    if out.visible_len(usage) + out.visible_len(detail) + 3 <= cols:
        print(usage + "   " + detail)
    else:
        print(usage)
        print("  " + detail)
    print(out.c(
        "Options:  -V/--version   -v/--verbose   --debug   -q/--quiet",
        out.DIM))
    out.dim("  -q/--quiet silences diagnostic log lines on the console; "
            "command output and the log file are unchanged.", wrap=True)
    _print_first_run_line(cols)

    width = max(len(n) for n, _, _, _ in COMMANDS)
    for idx, (gkey, (_icon, title, desc)) in enumerate(GROUPS.items()):
        cmds = [(n, s) for n, g, _m, s in COMMANDS if g == gkey]
        bullet = out.aurora("●", _GROUP_HUES[idx % len(_GROUP_HUES)])
        print()
        head = bullet + " " + out.c(title, out.BOLD)
        room = cols - len(title) - 6  # "● " + title + "  — "
        if room >= 8:
            print(head + out.c("  — %s" % out.truncate(desc, room), out.DIM))
        else:
            print(head)
        for n, s in cmds:
            # accent, not a raw 16-color CYAN: every other command-name
            # surface (search rows, info badges) resolves through this same
            # semantic role, which is Aurora truecolor cyan with the correct
            # 16-color/plain degradation — a raw CYAN here painted a visibly
            # different cyan on any truecolor terminal.
            print("  " + out.role(n.ljust(width + 2), "accent")
                  + out.truncate(s, max(0, cols - width - 4)))
    print()
    print(out.c("%d commands · %d groups" % (len(COMMANDS), len(GROUPS)), out.DIM))


def _print_first_run_line(cols: int) -> None:
    """Name where setup lives, but only on a machine that has none.

    This screen read no state at all, so it was byte-for-byte identical on a
    virgin machine and a working one, and a newcomer met 81 commands with
    `quickstart` sitting at line 80, in the same dim body type as the other 80.
    The pointer is one line, it appears only while `config.first_run()` holds,
    and it disappears the moment there is a tap: a permanent banner would be
    noise for every user past their first minute, which is the reason there
    wasn't one.

    Asked of `config`, which help has already loaded for its log level, so the
    question costs `boost --help` no module it was not importing anyway. Any
    failure is swallowed — a broken config must cost the user a hint, never
    their help screen.
    """
    with contextlib.suppress(Exception):
        from .core import config
        if not config.first_run():
            return
        print()
        # Wrap, then colour: `out.role` brackets its argument with a start code
        # and a reset, so colouring first and splitting after leaves line one
        # unterminated. The backtick span stays one atomic token, because a
        # `boost quickstart` folded across two lines is not copy-pasteable.
        for line in out.wrap(config.FIRST_RUN_HINT, max(cols, 20)):
            print(out.role(line, "muted"))


def print_command_help(name: str) -> int:
    # `main`'s own aliases (-h/--help, -V/--version/version, help itself)
    # never appear in COMMANDS, so `boost help --help` used to fall straight
    # into `_unknown` and get difflib-guessed at an unrelated command
    # (`--help` -> "heal", `version` -> "verify"). Resolve them the same way
    # `main` does before treating the name as an unrecognized command.
    if name in ("-h", "--help"):
        print_help()
        return 0
    if name in ("-V", "--version", "version"):
        print_version()
        return 0
    if name == "help":
        print(out.c("boost help [COMMAND]", out.BOLD)
              + " — show this index, or one command's own --help")
        return 0
    meta = resolve(name)
    if not meta:
        return _unknown(name)
    _group, _module, summary = meta
    print(out.c("boost %s" % name, out.BOLD) + " — " + summary)
    # delegate to the command's own --help for flags
    return _dispatch(name, ["--help"], soft=True)


def _crash_hint(report) -> str:
    where = ("a crash report was written to %s" % report if report
             else "set BOOST_DEBUG=1 to see the full traceback")
    return "%s — re-run with --debug for the traceback, or file it at %s" % (
        where, "https://github.com/jonnyeclectic/boost/issues")


def _unknown(name: str) -> int:
    # A dash-prefixed token is a mistyped flag, not a command guess — nothing
    # in _BY_NAME is a plausible correction for e.g. `--hepl`, and guessing
    # one anyway ("did you mean: heal?") reads as a wrong command suggestion
    # rather than what actually happened.
    if name.startswith("-"):
        out.err("unknown option: %s" % name, hint="see `boost --help`")
        return 2
    close = difflib.get_close_matches(name, ["help", *_BY_NAME], n=3)
    out.err("unknown command: %s" % name,
            hint=("did you mean: %s?" % ", ".join(close)) if close
            else "see `boost --help`")
    return 2


def _complete_candidates(argv: list[str]) -> int:
    """`boost __complete <words…>` — one candidate per line, for a shell.

    Runs on every TAB, so it never fails loudly: core.complete swallows its own
    errors and a traceback here would land in the line the user is typing.
    """
    from .core import complete
    for candidate in complete.candidates(argv.copy(), COMMANDS,
                                         frozenset(_GLOBAL_FLAGS)):
        print(candidate)
    return 0


_PLUMBING = {"__complete": _complete_candidates}


def _dispatch(name: str, argv: list[str], soft: bool = False) -> int:
    _group, module, _summary = _BY_NAME[name]
    mod = importlib.import_module("boost_cli.commands.%s" % module)
    func = getattr(mod, "cmd_%s" % name.replace("-", "_"), None)
    if func is None:
        if soft:
            return 0
        out.err("command %s is not implemented yet" % name)
        return 3
    # Imported here, not at the top: `boost --help` stays free of it.
    from .core import gitutil, lockfile
    lockfile.begin_invocation()
    gitutil.forget_stalled()
    rc = func(argv)
    return int(rc or 0)


def _extract_globals(argv: list[str]) -> tuple[dict, list[str]]:
    """Peel leading global flags (`boost --debug install …`) off argv.

    Only flags *before* the command name are treated as global, so a
    subcommand keeps its own `--verbose`/`-q` (e.g. `boost lint --verbose`).
    """
    opts = {"verbose": False, "debug": False, "quiet": False}
    i = 0
    while i < len(argv) and argv[i] in _GLOBAL_FLAGS:
        opts[_GLOBAL_FLAGS[argv[i]]] = True
        i += 1
    return opts, argv[i:]


def _seal_broken_stdout() -> None:
    """Stop CPython's own exit-time flush from re-raising BrokenPipeError.

    A downstream reader closing early (``boost --help | head``) does not
    raise the moment boost prints — small writes fit the pipe's kernel buffer
    and succeed silently, so the error only surfaces on the next explicit
    flush. Left unhandled it surfaces on the *interpreter's own* final flush
    of stdout at shutdown, which happens outside any of boost's try/except
    blocks: Python prints "Exception ignored on flushing sys.stdout:
    BrokenPipeError" straight to stderr and the process exits non-zero.
    Redirecting the fd to devnull means that final flush lands somewhere
    that cannot raise.
    """
    with contextlib.suppress(Exception):
        sys.stdout.flush()
    with contextlib.suppress(Exception):
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, sys.stdout.fileno())
        finally:
            os.close(devnull)


def wants_json(argv: list[str]) -> bool:
    """Whether a command's own argv asked for ``--json`` (before any ``--``),
    spelled out or abbreviated to at least ``--js``.

    Read off the argv rather than the parsed namespace because the error
    that needs it escaped the command before it returned one.
    """
    head = argv[:argv.index("--")] if "--" in argv else argv
    # argparse also accepts an unambiguous abbreviation (`--js`, `--jso`).
    return any(len(t) >= 4 and "--json".startswith(t) for t in head)


def emit_json_error(e: BoostError) -> None:
    """A ``--json`` invocation's failure, as JSON on stdout.

    ``boost info nonesuch --json`` printed only the human ``Error:`` line on
    stderr, so a script parsing stdout got an empty string and a JSON decode
    error instead of the reason. The exit code (1) and the stderr line are
    unchanged; this adds ``{"error": ..., "hint": ...}`` where the script is
    reading. One place, for every command that takes ``--json``.
    """
    import json
    sys.stdout.write(json.dumps({"error": e.message, "hint": e.hint}) + "\n")


def _route(argv: list[str]) -> int:
    try:
        if not argv or argv[0] in ("-h", "--help"):
            # `boost --help install` is `boost help install`, as in git and
            # brew — it used to print the index and drop the command unsaid.
            if len(argv) > 1:
                return print_command_help(argv[1])
            print_help()
            return 0
        if argv[0] in ("-V", "--version", "version"):
            print_version()
            return 0
        if argv[0] == "help":
            if len(argv) > 1:
                return print_command_help(argv[1])
            print_help()
            return 0
        name, rest = argv[0], argv[1:]
        if name in _PLUMBING:
            # Before the _BY_NAME guard (it is not a command) and before
            # log_invocation: this runs on every TAB, and logging a line per
            # keystroke would bury the diagnostic log in completion noise.
            return _PLUMBING[name](rest)
        if name not in _BY_NAME:
            return _unknown(name)
        logs.log_invocation([name, *rest])
        start = time.perf_counter()
        rc = 70  # assume the worst until a handler proves otherwise
        try:
            rc = _dispatch(name, rest)
            return rc
        except BoostError as e:
            logs.get_logger().info("BoostError: %s", e.message)
            rc = 1
            if wants_json(rest):
                emit_json_error(e)
            out.err(e.message, hint=e.hint, wrap=getattr(e, "wrap", False))
            return rc
        except KeyboardInterrupt as e:
            # A SIGTERM/SIGHUP arrives as interrupt.Terminated, a subclass,
            # so it reaches here having run the same rollbacks as Ctrl-C.
            rc = interrupt.exit_code(e)
            if isinstance(e, interrupt.Terminated):
                logs.get_logger().debug("terminated by signal %d", e.signum)
            else:
                logs.get_logger().debug("interrupted by user")
                print()
            return rc
        except BrokenPipeError:
            # Reclassify before `except Exception` below can mistake a
            # closed pipe for a crash and write a spurious crash report.
            rc = 0
            return rc
        except SystemExit as e:
            # argparse (--help, usage errors) exits via SystemExit, which is
            # a BaseException and so skips the `except Exception` below
            # entirely — left uncaught, the trail journaled the preset rc=70
            # for every benign --help and usage exit instead of the real 0
            # or 2.
            code = e.code
            rc = 0 if code is None else code if isinstance(code, int) else 1
            raise
        except Exception as e:
            report = logs.write_crash_report(e, [name, *rest])
            if logs.is_debug():
                raise
            out.err("boost hit an unexpected error: %s: %s"
                    % (type(e).__name__, e),
                    hint=_crash_hint(report))
            return 70  # EX_SOFTWARE
        finally:
            # Bookend every invocation with its exit code + duration, even
            # when the --debug path re-raises the traceback above.
            logs.log_completion([name, *rest], rc,
                                (time.perf_counter() - start) * 1000)
    finally:
        # Force any buffered output through now, still inside `main`'s own
        # BrokenPipeError handler below — a `--help`/`--version`/`count`
        # write that merely fit the pipe's buffer never raised above, and
        # would otherwise wait until the unhandled, uncatchable flush at
        # interpreter shutdown to report the broken pipe. With fd 1 closed at
        # launch (`>&-`) stdout is None and holds nothing.
        if sys.stdout is not None:
            sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    out.harden_console_encoding()
    # Fork safety: a host fork()s into `boost mcp --stdio` with whatever
    # environment it has, and registration deliberately writes no no_proxy
    # (it would override a user's HTTPS_PROXY), so with no proxy set the
    # process is one default getproxies() away from a macOS _scproxy SIGABRT.
    # Seed the guard for every invocation before any code path can trip it.
    nethttp.harden_fork_safety()
    opts, argv = _extract_globals(argv)
    # Not for plumbing: `__complete` runs on every TAB and logs nothing (see
    # `_route`), and configuring the file handler creates ~/.boost/logs — so
    # one TAB on a machine where boost never ran would create boost's state.
    if not (argv and argv[0] in _PLUMBING):
        # Before logs.configure: the log and the config both live under
        # BOOST_HOME, and this runs outside `_route`'s BoostError handler, so
        # a relative override would otherwise surface as a traceback.
        try:
            paths.check_env()
        except BoostError as e:
            out.err(e.message, hint=e.hint, wrap=True)
            return 1
        logs.configure(verbose=opts["verbose"], debug=opts["debug"],
                       quiet=opts["quiet"])
    try:
        # SIGTERM/SIGHUP raise like Ctrl-C for the whole run, so `timeout`, a
        # cancelled CI job or a closed terminal rolls a half-done install back
        # instead of killing it mid-write (core.interrupt).
        with interrupt.raising_on_termination():
            return _route(argv)
    except BrokenPipeError:
        # Covers the early-return paths above (`--help`, `--version`,
        # `help`, `__complete`) that have no try/except of their own, plus
        # the final flush in `_route`'s own `finally` surfacing a pipe error
        # the dispatch path's flush-free writes didn't.
        _seal_broken_stdout()
        return 0
    except interrupt.Terminated as e:
        # One that landed outside the dispatch handler (`--help`, plumbing):
        # nothing is mid-write there, so only the exit status is owed.
        return e.exit_code
