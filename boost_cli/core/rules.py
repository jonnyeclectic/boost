# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Rule materialization: turn a catalog rule into each agent's native format.

Skills copy into a canonical store and symlink into every enabled agent dir.
Rules can't do that — there is no single cross-agent rules folder:

  * Cursor / Windsurf / Cline read a rules DIRECTORY (``*.mdc`` / ``*.md``).
  * Claude Code has **no** rules folder; its standing rules live in ``CLAUDE.md``.

So a rule materializes per agent: a verbatim file drop for the rules-dir agents
(their frontmatter is native metadata and must be preserved), and an idempotent
managed *block* merged into ``CLAUDE.md`` for Claude. This module is the pure
logic — where a rule lands and how the CLAUDE.md block is spliced; ``store`` owns
the filesystem writes and the lock record so uninstall can reverse them.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from ..errors import BoostError
from . import config, paths, util

# Name-scoped managed-block markers for CLAUDE.md. Stable + per-rule so install
# is idempotent (a re-install replaces the block) and uninstall strips exactly
# the one block it wrote, never a hand-authored neighbour.
BLOCK_START = "<!-- boost:rule:%s start -->"
BLOCK_END = "<!-- boost:rule:%s end -->"

# File extension when an agent reads a rules directory. Claude is deliberately
# absent — it uses the CLAUDE.md merge path, not a file drop.
RULE_DIR_EXT = {"cursor": ".mdc", "windsurf": ".md", "cline": ".md"}
DEFAULT_RULE_EXT = ".md"

# Agents with no rules folder: a rule becomes a managed block in the agent's
# *context file* — the standing-instructions Markdown it reads every turn.
# Claude Code reads CLAUDE.md; Gemini CLI reads GEMINI.md; Codex reads
# AGENTS.md.
#
# The value is ``(user_filename, project_filename)``. They differ for Claude
# because it documents a personal ``CLAUDE.local.md`` for the per-repo case,
# and installing a rule into the *committed* CLAUDE.md would rewrite a file
# the whole team reviews. Personal is not ignored: boost does not add the file
# to ``.gitignore`` or ``.git/info/exclude``, so ``git add -A`` commits it.
# It also counts as a CLAUDE.md to Claude Code 2.1.277 and later, which then
# stops reading the repo's ``AGENTS.md`` (:func:`hidden_agents_md`).
#
# Gemini CLI documents no ``.local`` variant — its project context file is
# just ``<repo>/GEMINI.md`` — so both entries are the same and the pair still
# expresses the choice explicitly.
#
# Codex is the same shape as Gemini for the same reason: verified against Codex
# CLI 0.156.1, the global `$CODEX_HOME/AGENTS.md` block is emitted first, then a
# `--- project-doc ---` separator, then the project `AGENTS.md` chain root-to-
# nested. There is no documented `.local` variant — the one override it has,
# `AGENTS.override.md`, *replaces* a directory's AGENTS.md rather than layering
# on it, which is the wrong shape for a personal overlay — so both entries are
# `AGENTS.md` and a project rule lands in the committed file, as it already
# does for Gemini. That is more consequential here than there: `AGENTS.md` is a
# cross-vendor convention, so a *project* rule installed for codex is also read
# by Cursor, and it is a file the team reviews. Say so; do not invent an
# unverified `.local` sibling to dodge it.
#
# The user-scope file is `$CODEX_HOME/AGENTS.md`, and the agent dir default is
# `${CODEX_HOME:-~/.codex}/skills` so `rule_target`'s `.parent` lands there even
# when Codex has been relocated — writing the default path would produce a file
# that CLI never opens, reported as installed.
CONTEXT_FILES = {
    "claude-code": ("CLAUDE.md", "CLAUDE.local.md"),
    "gemini": ("GEMINI.md", "GEMINI.md"),
    "codex": ("AGENTS.md", "AGENTS.md"),
}

# ``MODE_CLAUDE``'s *value* is written into every rule's lock record, so it is
# frozen at "claude" even though the mode now covers any context-file agent.
# Renaming the string would orphan the materializations of already-installed
# rules — uninstall matches on it (see store._uninstall_rule).
MODE_CLAUDE = "claude"
MODE_FILE = "file"


#: The variable Claude Code reads its configuration home from.
CLAUDE_CONFIG_ENV = "CLAUDE_CONFIG_DIR"

#: The config.json key boost records that dir under (:func:`claude_config_dir`).
CLAUDE_CONFIG_KEY = "claude_config_dir"

#: The line the run that records it prints (:func:`record_claude_config_dir`).
_RECORDED = ("recorded %s = %s, from %s: boost now keeps Claude Code's "
             "user-scope rules for that dir, whatever a later shell sets — "
             "undo it with `boost config unset %s` from a shell without the "
             "variable")


def shell_claude_config_dir(env: Mapping[str, str] | None = None
                            ) -> Path | None:
    """The dir an absolute ``CLAUDE_CONFIG_DIR`` in ``env`` names, or None.

    ``env`` is the process environment by default. Only an absolute value
    counts, read raw with :func:`os.path.isabs` as :func:`mcphost.config_home`
    reads it -- never through :func:`paths.expand` or ``expanduser``, so
    ``~/x`` stays relative. Claude Code 2.1.283 refuses a relative value
    outright ("the configuration home (CLAUDE_CONFIG_DIR) is not an absolute
    path", measured). The 2.1.352 changelog says a ``~`` value "isn't
    expanded, so each project gets its own config folder", which reads as a
    newer build resolving it against the working directory instead; that is
    unmeasured here, and ignoring the value is right either way: a dir that
    differs per project is no single user-scope file boost could write.
    """
    value = (os.environ if env is None else env).get(CLAUDE_CONFIG_ENV)
    return Path(value) if value and os.path.isabs(value) else None


def absolute_dir(value: object) -> bool:
    """Whether ``value`` is a string naming an absolute path, as Claude Code
    requires of ``CLAUDE_CONFIG_DIR`` and so boost of its record
    (`config.check_value`). A plain bool on purpose: an inline isinstance
    there narrowed the value for the checks after it."""
    return isinstance(value, str) and os.path.isabs(value)


def recorded_claude_config_dir() -> Path | None:
    """The absolute dir config.json records under :data:`CLAUDE_CONFIG_KEY`,
    or None: nothing recorded, or a hand-edited value that is not an
    absolute path (``boost config set`` refuses one)."""
    value = config.get(CLAUDE_CONFIG_KEY)
    return Path(value) if isinstance(value, str) and os.path.isabs(value) \
        else None


def claude_config_dir() -> Path | None:
    """The dir a user-scope claude-code rule's ``CLAUDE.md`` goes in, when
    it is not the one beside the row's skills dir; else None.

    Claude Code 2.1.347 (2026-12-14) stopped loading ``~/.claude``
    instructions when ``CLAUDE_CONFIG_DIR`` is set: the user's ``CLAUDE.md``
    is then the one in that dir (code.claude.com/docs/en/changelog and
    /docs/en/memory). So a rule written beside the row's skills dir was
    reported installed and never loaded.

    It is the dir boost *recorded* (:func:`recorded_claude_config_dir`),
    never the running shell's: boost runs from terminals that export the
    variable and from ones that do not, and from launchd and cron with
    neither, and reading each run's own environment moved every block back
    and forth between the two files. :func:`record_claude_config_dir` makes
    the record.

    None too while another enabled agent row writes rules into that dir's
    ``rules/`` (:func:`_rules_dir_row_reads`) -- a Claude Code profile added
    by hand, which Claude Code reads there: a second copy in the
    ``CLAUDE.md`` beside it loaded every rule twice, where the row beside
    the skills dir had loaded each once.
    """
    recorded = recorded_claude_config_dir()
    if recorded is None or _rules_dir_row_reads(recorded):
        return None
    return recorded


def _rules_dir_row_reads(cfg: Path) -> bool:
    """Whether an enabled agent row drops ``.md`` rule files into
    ``cfg/rules/``, which Claude Code loads under that config dir: no context
    file of its own, a ``.md`` rule (not cursor's ``.mdc``), and its skills
    dir's parent is ``cfg``. An agent table that does not resolve answers
    no: the commands that need it refuse it by name."""
    from . import agents
    try:
        rows = agents.materializing_agents()
    except BoostError:
        return False
    return any(name not in CONTEXT_FILES
               and RULE_DIR_EXT.get(name, DEFAULT_RULE_EXT) == ".md"
               and _same_dir(Path(d).parent, cfg) for name, d in rows.items())


def record_claude_config_dir(env: Mapping[str, str] | None = None
                             ) -> str | None:
    """Record this shell's absolute ``CLAUDE_CONFIG_DIR`` when config.json
    holds nothing under :data:`CLAUDE_CONFIG_KEY`; the line saying so, or
    None when nothing was written.

    The commands that write, move, check or remove user-scope Claude Code
    rules call it first (install, uninstall, reinstall, sync, heal, doctor).
    A record is never replaced, not even an unusable hand-edited one: that
    is the user's to change with ``boost config set``. A config.json that
    does not parse is left alone too -- saving over it would replace every
    setting in it with this one -- and one that cannot be written records
    nothing: the run goes on with the file beside the skills dir, as before.
    """
    found = shell_claude_config_dir(env)
    if found is None or config.check() is not None:
        return None

    def put(cfg: dict) -> bool:
        if CLAUDE_CONFIG_KEY in cfg:
            return False
        cfg[CLAUDE_CONFIG_KEY] = str(found)
        return True
    try:
        if not config.mutate(put):
            return None
    except (OSError, BoostError):
        return None
    return _RECORDED % (CLAUDE_CONFIG_KEY, paths.tilde(found),
                        CLAUDE_CONFIG_ENV, CLAUDE_CONFIG_KEY)


def config_dir_note(env: Mapping[str, str] | None = None) -> str | None:
    """`boost doctor`'s note when this shell's ``CLAUDE_CONFIG_DIR`` is not
    the recorded dir (unset included), or None.

    A note, not an issue: the record is what boost writes by, on purpose, and
    a shell without the variable is a normal place to run boost from. It
    names the recorded dir and the commands that change or drop it.
    """
    recorded = recorded_claude_config_dir()
    if recorded is None:
        return None
    raw = (os.environ if env is None else env).get(CLAUDE_CONFIG_ENV) or ""
    if os.path.isabs(raw) and _same_dir(raw, recorded):
        return None
    shell = ("this shell sets %s to %s" % (CLAUDE_CONFIG_ENV, raw) if raw
             else "this shell does not set %s" % CLAUDE_CONFIG_ENV)
    return ("%s, but boost keeps Claude Code's user-scope rules for the "
            "recorded %s, %s — change it with `boost config set %s <dir>`, "
            "or drop it with `boost config unset %s`"
            % (shell, CLAUDE_CONFIG_KEY, paths.tilde(recorded),
               CLAUDE_CONFIG_KEY, CLAUDE_CONFIG_KEY))


def _same_dir(a, b) -> bool:
    """Whether ``a`` and ``b`` name one dir, through links and trailing
    separators."""
    return (os.path.normcase(os.path.realpath(a))
            == os.path.normcase(os.path.realpath(b)))


def markers(name: str) -> tuple[str, str]:
    """The (start, end) CLAUDE.md marker comments for rule ``name``."""
    return BLOCK_START % name, BLOCK_END % name


def rule_target(agent: str, skills_dir: Path, name: str,
                base: Path | None = None,
                dotdir: str | None = None,
                follow_config_dir: bool = True) -> tuple[str, Path]:
    """Where rule ``name`` materializes for ``agent``.

    Returns ``(mode, path)``: ``MODE_CLAUDE`` writes/merges the agent's context
    file; ``MODE_FILE`` drops a file into the agent's ``rules/`` dir.

    ``base`` selects the scope:
      * ``None`` (user scope) — the agent's user config: the parent of its
        configured skills dir (``~/.cursor/skills`` -> ``~/.cursor``), and
        ``~/.claude/CLAUDE.md`` / ``~/.gemini/GEMINI.md`` for the context-file
        agents — except that claude-code's ``CLAUDE.md`` is in the dir
        boost recorded for ``CLAUDE_CONFIG_DIR`` (:func:`claude_config_dir`),
        unless ``follow_config_dir`` is False.
      * a directory (project scope) — that repo: ``<base>/.cursor/rules/…`` and,
        since those agents read per-repo memory from the root,
        ``<base>/CLAUDE.local.md`` or ``<base>/GEMINI.md`` (see
        :data:`CONTEXT_FILES`).

    ``dotdir`` overrides the derived repo-local directory name, for an agent
    whose user dir is not a fixed path — `agents.project_dotdir` is what
    computes it, and passing it here rather than calling it keeps this module a
    pure function of its arguments, as its unit tests rely on. Deriving is
    still right for every agent that does not declare one, and user scope never
    consults it: the answer there is the real parent of the real skills dir.
    """
    # `name` comes from tap-controlled frontmatter and is about to be joined
    # onto a directory, so it has to be a single component — otherwise
    # `../../../../.ssh/authorized_keys` escapes the rules dir entirely, and
    # under project scope it escapes into the victim's own repo.
    if not util.is_safe_component(name):
        raise BoostError("invalid rule name %r" % name)
    dotdir = dotdir or Path(skills_dir).parent.name   # ".claude" / ".cursor" / …
    context = CONTEXT_FILES.get(agent)
    if context is not None:
        user_name, project_name = context
        if base is not None:
            return MODE_CLAUDE, Path(base) / project_name
        # Instructions only: the skills dir, and so every link, stays where
        # the row says (`foreign.claude_home` says why the row wins there).
        home = (claude_config_dir()
                if agent == "claude-code" and follow_config_dir else None)
        if home is not None:
            return MODE_CLAUDE, home / user_name
        return MODE_CLAUDE, Path(skills_dir).parent / user_name
    root = (Path(base) / dotdir) if base is not None else Path(skills_dir).parent
    ext = RULE_DIR_EXT.get(agent, DEFAULT_RULE_EXT)
    return MODE_FILE, root / "rules" / (name + ext)


# What every block marker opens with, and what `neutralize_markers` turns it
# into. `block_span` finds markers by exact substring, so text that cannot
# contain this prefix cannot contain a marker either.
MARKER_PREFIX = BLOCK_START.split("%s")[0]
_MARKER_DEFANGED = "&lt;" + MARKER_PREFIX[1:]


def neutralize_markers(text: str) -> str:
    """``text`` with every block-marker prefix defanged (``<`` → ``&lt;``).

    A rule body is tap-controlled, and one carrying its own
    ``<!-- boost:rule:NAME end -->`` closed its block early: `block_span` stops
    at the first end marker, so uninstall removed only the head of the rule
    and left the rest standing in the user's CLAUDE.md, while doctor reported
    healthy. Defanging keeps the prose readable and makes the block's only
    markers the two `merge_block` writes. Idempotent — the output holds no
    prefix left to defang.
    """
    return text.replace(MARKER_PREFIX, _MARKER_DEFANGED)


def render_claude_body(title: str, body: str) -> str:
    """The block body for CLAUDE.md: a title header + the rule prose.

    Frontmatter is already stripped by the caller — CLAUDE.md is plain Markdown,
    not a frontmatter-carrying rule file, so only the human-readable rule text
    belongs here. Marker text in either part is neutralised
    (`neutralize_markers`), so what verify hashes is what merge_block writes.
    """
    title = title.strip()
    body = body.strip("\n")
    if body:
        return neutralize_markers("# %s\n\n%s" % (title, body))
    return neutralize_markers("# %s" % title)


def block_names(text: str) -> list[str]:
    """The rule names whose start marker ``text`` carries, in order, once each.

    Only names a rule could be installed under (:func:`util.is_safe_component`):
    a marker naming anything else is no block boost wrote.
    """
    head, tail = BLOCK_START.split("%s")
    found: list[str] = []
    at = text.find(head)
    while at != -1:
        end = text.find(tail, at + len(head))
        if end == -1:
            break
        name = text[at + len(head):end]
        if (util.is_safe_component(name) and "\n" not in name
                and name not in found):
            found.append(name)
        at = text.find(head, at + len(head))
    return found


def block_span(text: str, name: str) -> tuple[int, int] | None:
    """``(i, j)`` such that ``text[i:j]`` is rule ``name``'s managed block.

    None for both "no block" and a malformed one: a start marker with no end
    after it, or a second start marker before that end. The second shape is
    what an orphan start becomes after one more install — merge_block appends
    a whole block below it, and "first start to first end" then spans the
    user's own text in between. A body cannot forge an end marker: merge_block
    neutralises marker text before writing (`neutralize_markers`). Every
    reader and writer of the block goes through here so they agree on what
    the block is; `require_well_formed` tells the two Nones apart.
    """
    start, end = markers(name)
    i = text.find(start)
    if i == -1:
        return None
    j = text.find(end, i)
    if j == -1 or text.find(start, i + len(start), j) != -1:
        return None
    return i, j + len(end)


def block_spans(text: str, name: str) -> list[tuple[int, int]]:
    """Every clean block of rule ``name`` in ``text``, in order.

    The spans :func:`block_span` would find one after another, stopping at
    the first damaged start (which :func:`require_well_formed` refuses).
    Two clean blocks are legal — a dotfiles merge or two concatenated
    context files make them — and every writer has to act on all of them:
    `boost update` refreshed only the first and left the stale one live,
    and uninstall stripped only the first and left the second unrecorded.
    """
    start, end = markers(name)
    spans: list[tuple[int, int]] = []
    pos = 0
    while (i := text.find(start, pos)) != -1:
        j = text.find(end, i + len(start))
        if j == -1 or text.find(start, i + len(start), j) != -1:
            break
        pos = j + len(end)
        spans.append((i, pos))
    return spans


def require_well_formed(text: str, name: str,
                        path: Path | None = None) -> None:
    """Raise if any start marker for ``name`` in ``text`` is not a clean block.

    The refusal every write and removal takes before touching the file:
    guessing where a damaged block ends is guessing which of the user's lines
    to delete. *Every* start counts, not just the first: a clean block with a
    stray start below it passes `block_span`, so strip_block removed the clean
    one and uninstall dropped the lock row while the stray start stayed.
    Two clean blocks are not refused — each start has its own end.
    """
    start, end = markers(name)
    pos = 0
    damaged = False
    while (i := text.find(start, pos)) != -1:
        j = text.find(end, i + len(start))
        if j == -1 or text.find(start, i + len(start), j) != -1:
            damaged = True
            break
        pos = j + len(end)
    # Shown the way every other path in boost's output is (`paths.tilde`):
    # the raw WindowsPath printed `~\.claude\CLAUDE.md` in `boost heal`
    # beside doctor's `~/.claude/CLAUDE.md` for the same file.
    where = " in %s" % paths.tilde(path) if path is not None else ""
    if damaged:
        # The alternative takes the rule's text with the start marker, as
        # doctor's "delete the orphaned block" does: deleting the marker
        # alone left the text in the file as unmarked prose the agent kept
        # reading, with no command that could find it again.
        raise BoostError(
            "rule %s's managed block%s has no matching end marker, so boost "
            "cannot tell where its text stops and yours begins" % (name, where),
            hint="restore `%s` after the rule's text (or delete `%s` and the "
                 "rule's text below it), then run the command again"
                 % (end, start),
            wrap=True)
    if orphan_end(text, name):
        raise BoostError(
            "rule %s's managed block%s has an end marker with no start marker "
            "above it, so boost cannot tell where its text begins and yours "
            "ends" % (name, where),
            hint="restore `%s` above the rule's text (or delete the rule's "
                 "text and `%s`), then run the command again" % (start, end),
            wrap=True)


def orphan_end(text: str, name: str) -> bool:
    """True when an end marker for ``name`` in ``text`` has no start marker
    between it and the end marker before it — its start was deleted.

    The mirror of :func:`unclosed_block`, and as invisible to `read_block`:
    with no start there is no block, so doctor called the rule missing, heal
    appended a whole second block under the remnant, and uninstall reported
    success with the old rule text still in the file. A body cannot forge an
    end marker (`neutralize_markers`), so one outside a block is damage.
    """
    start, end = markers(name)
    pos = 0
    while (at := text.find(end, pos)) != -1:
        if text.find(start, pos, at) == -1:
            return True
        pos = at + len(end)
    return False


def line_ending(text: str) -> str:
    """The line ending ``text`` mostly uses: ``"\\r\\n"`` or ``"\\n"``.

    A context file is the user's, and a Windows checkout of a committed
    ``AGENTS.md`` is CRLF. The block boost inserts takes the file's own
    ending, so an install adds lines in the style already there instead of
    a mix git reports on every line it touches. A tie, an empty file and a
    file with no newline at all are ``"\\n"``.
    """
    crlf = text.count("\r\n")
    return "\r\n" if crlf > text.count("\n") - crlf else "\n"


def _ends_with_newline(text: str) -> bool:
    return text.endswith("\n")


def _cut_trailing_newline(text: str) -> tuple[str, bool]:
    """``text`` less one trailing line ending (either style), and whether
    there was one."""
    for eol in ("\r\n", "\n"):
        if text.endswith(eol):
            return text[:-len(eol)], True
    return text, False


def _cut_leading_newline(text: str) -> tuple[str, bool]:
    """``text`` less one leading line ending (either style), and whether
    there was one."""
    for eol in ("\r\n", "\n"):
        if text.startswith(eol):
            return text[len(eol):], True
    return text, False


def merge_block(text: str, name: str, body: str) -> str:
    """Return ``text`` with rule ``name``'s managed block set to ``body``.

    Idempotent: if a block for ``name`` already exists only that span is
    replaced, and every byte around it is kept; otherwise the block is
    appended after one blank line. Nothing outside the block is rewritten —
    the block takes the file's own line ending (:func:`line_ending`), and a
    file that did not end in a newline still does not, so that
    :func:`strip_block` can hand back the original bytes exactly. A
    malformed block raises (`require_well_formed`) rather than appending a
    second block below the orphan start.
    """
    eol = line_ending(text)
    start, end = markers(name)
    lines = (neutralize_markers(body).replace("\r\n", "\n").strip("\n")
             .replace("\n", eol))
    block = start + eol + lines + eol + end
    require_well_formed(text, name)
    spans = block_spans(text, name)
    if spans:
        # One block afterwards, in the first one's place: the copies below
        # it come out the way uninstall takes a block out, so each one's gap
        # goes with it and the user's text between them stays.
        i, j = spans[0]
        return text[:i] + block + strip_block(text[j:], name)
    if not text:
        return block + eol
    if _ends_with_newline(text):
        return text + eol + block + eol
    # No final newline: the gap goes before the block and none after it, so
    # the file keeps the state it was in and the removal can tell this
    # shape from a file that did end in one.
    return text + eol + eol + block


def read_block(text: str, name: str) -> str | None:
    """Rule ``name``'s managed block body from ``text``, or None if absent.

    The inverse of `merge_block`, and the reason it exists is that an update
    needs something to diff *against*: the body sitting in the user's CLAUDE.md
    is the standing instruction about to be replaced. Without a way to read it
    back, a refresh could only be gated on the incoming half.

    Returns None for both "no block" and a malformed one (`block_span`) — the
    second, and `strip_block` already declines to guess there.
    """
    span = block_span(text, name)
    if span is None:
        return None
    return _span_body(text, name, span)


def block_line_offset(text: str, name: str) -> int:
    """How many lines of ``text`` come before the first line of rule
    ``name``'s block body (:func:`read_block`), 0 when there is no block.

    `boost audit` scans a CLAUDE.md block on its own, so its findings count
    lines from the body; this places one at its line in the file, for SARIF.
    """
    span = block_span(text, name)
    if span is None:
        return 0
    head = span[0] + len(markers(name)[0])
    raw = text[head:span[1]].replace("\r\n", "\n")
    lead = len(raw) - len(raw.lstrip("\n"))
    return text.count("\n", 0, head) + lead


def block_bodies(text: str, name: str) -> list[str]:
    """The body of every clean block of rule ``name`` (:func:`block_spans`),
    each read as :func:`read_block` reads the first.

    What uninstall hashes before it strips: a second copy edited by hand is
    as much the user's text as an edited first one.
    """
    return [_span_body(text, name, span) for span in block_spans(text, name)]


def _span_body(text: str, name: str, span: tuple[int, int]) -> str:
    start, end = markers(name)
    i, j = span
    # LF whatever the file uses: the hash `boost verify` compares against was
    # taken over the rendered (LF) body, and a CRLF file read with
    # ``newline=""`` must read back as the same text.
    return (text[i + len(start):j - len(end)]
            .replace("\r\n", "\n").strip("\n"))


def unclosed_block(text: str, name: str) -> bool:
    """True when ``text`` has rule ``name``'s start marker and no end after it.

    The case `read_block` folds into "absent". `boost doctor` needs it apart:
    a start marker on its own read as a block that was there, and the remedy
    for it is a hand edit -- restore the end marker or delete the orphan --
    not the reinstall that answers a block that is gone.
    """
    start, end = markers(name)
    i = text.find(start)
    return i != -1 and text.find(end, i) == -1


def replaces_text(text: str, name: str, body: str) -> bool:
    """True when writing ``body`` as rule ``name``'s block in ``text`` would
    replace a clean block (:func:`block_bodies`) holding different text.

    ``body`` is compared as :func:`merge_block` would write it and
    :func:`read_block` would read it back, so a block boost wrote from the
    same source is no replacement. No block is none either.
    """
    want = neutralize_markers(body).replace("\r\n", "\n").strip("\n")
    return any(have != want for have in block_bodies(text, name))


#: The frontmatter keys Cursor reads to apply a rule without an @-mention.
_CURSOR_APPLY_KEYS = ("globs", "description")


def cursor_manual_only(source: str, meta: dict) -> bool:
    """Whether Cursor applies the rule file ``source`` only when @-mentioned.

    ``source`` is the tap file's name, ``meta`` its frontmatter. A rule is
    written to Cursor's rules dir byte for byte, as ``<name>.mdc``; an
    ``.mdc`` source carries Cursor's own frontmatter, but a ``.cursorrules``,
    ``.windsurfrules``, ``.clinerules`` or Copilot ``.instructions.md`` does
    not. Cursor's rules docs: with ``alwaysApply`` false or absent and
    neither ``globs`` nor ``description``, a rule is "included only when you
    @-mention the rule in chat" -- though a legacy ``.cursorrules`` was
    always on, and an ``applyTo`` rule was meant to attach by path.
    """
    if source.endswith(".mdc") or meta.get("alwaysApply") is True:
        return False
    return not any(meta.get(key) for key in _CURSOR_APPLY_KEYS)


#: Every file Claude Code (2.1.277 and later) counts as a CLAUDE.md when it
#: decides whether to read ``AGENTS.md``: one of these in the working
#: directory or above it, and ``AGENTS.md`` is not read.
CLAUDE_COUNTED = ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md")


def _repo_chain(base: Path) -> list[Path]:
    """``base`` and each directory above it up to its repo root, nearest
    first; ``base`` alone when no repo root is above it
    (:func:`scopes.project_root`). Nominal paths: the root is matched
    resolved, so a ``/var`` -> ``/private/var`` link does not end the walk
    early."""
    from . import scopes
    root = scopes.project_root(base)
    if root is None:
        return [base]
    chain: list[Path] = []
    for d in (base, *base.parents):
        chain.append(d)
        if d.resolve() == root:
            return chain
    return [base]


def hidden_agents_md(base, claude_local: Path,
                     adding: str | None = None) -> Path | None:
    """The ``AGENTS.md`` that ``claude_local`` stops Claude Code reading.

    Claude Code 2.1.277 and later reads ``AGENTS.md`` only while there is no
    file :data:`CLAUDE_COUNTED` names in the working directory or above it
    ("Because ``CLAUDE.local.md`` counts, adding one … in a project that
    relies on ``AGENTS.md`` stops Claude from reading ``AGENTS.md`` for
    you" — code.claude.com/docs/en/memory). So boost writing
    ``<base>/CLAUDE.local.md`` can take the team's instructions, or a rule
    installed for codex alone, out of this developer's Claude sessions.

    The walk is ``base`` up to its repo root. The answer is the nearest
    ``AGENTS.md`` holding text beyond the blocks Claude still gets from
    ``claude_local`` — those it holds now, and rule ``adding``, which an
    install is about to write there — when no counted file other than
    ``claude_local`` is there. Any other rule's block counts as text: a
    codex-only install, or one whose ``claude_local`` was deleted, lives
    only in ``AGENTS.md``. None otherwise: another CLAUDE file already hides
    it, or there is no such ``AGENTS.md``. Reads the disk; writes nothing.
    """
    chain = _repo_chain(Path(base))
    own = os.path.realpath(claude_local)
    try:
        repeated = set(block_names(claude_local.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError):
        repeated = set()   # absent (an install creating it), or unreadable
    if adding is not None:
        repeated.add(adding)
    for d in chain:
        for counted in CLAUDE_COUNTED:
            p = d / counted
            # ``os.path``: ``Path.is_file`` raises under a ``.claude`` with
            # no search bit on Python 3.12 and 3.13.
            if (os.path.isfile(p)  # noqa: FURB146
                    and os.path.realpath(p) != own):
                return None
    for d in chain:
        agents_md = d / "AGENTS.md"
        try:
            text = agents_md.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for name in repeated:
            text = strip_block(text, name)
        if text.strip():
            return agents_md
    return None


def agents_md_line(claude_local: Path, agents_md: Path) -> str:
    """What install and doctor say about :func:`hidden_agents_md`'s answer.

    The setting is Claude Code's own: "Project instructions" in ``/config``,
    whose ``claude-md-and-agents-md`` reads both files.
    """
    return ("%s stops Claude Code reading %s: Claude Code 2.1.277 and later "
            "reads AGENTS.md only while no CLAUDE.md or CLAUDE.local.md "
            "exists — set Project instructions to claude-md-and-agents-md in "
            "Claude Code's /config to read both"
            % (paths.tilde(claude_local), paths.tilde(agents_md)))


def strip_block(text: str, name: str) -> str:
    """Return ``text`` with rule ``name``'s managed block removed.

    The exact inverse of :func:`merge_block`'s append: the block, its line
    ending and the blank-line gap it introduced come out, and every other
    byte stays as it was — CRLF, a missing final newline, trailing blank
    lines. Install then uninstall leaves the file byte-identical. A file that
    held only the block collapses to ``""``. Every clean copy of the block
    comes out (:func:`block_spans`), not only the first.
    """
    while (span := block_span(text, name)) is not None:
        text = _strip_span(text, span)
    return text  # absent, or malformed: the rest is left untouched


def _strip_span(text: str, span: tuple[int, int]) -> str:
    """``text`` less the block at ``span``, and the gap it was appended
    after (see :func:`strip_block`)."""
    i, j = span
    before, after = text[:i], text[j:]
    after, terminated = _cut_leading_newline(after)
    if terminated and (not after or after[0] in "\r\n"):
        # Appended after a newline-terminated file: one blank line went in
        # above the block. Take it only if it is still there, so a user who
        # deleted the gap by hand keeps their own line ending — and only when
        # the block ended the file or a gap follows it (another block's): text
        # written straight under the block keeps the blank line above it
        # rather than being run into the paragraph before.
        trimmed, cut = _cut_trailing_newline(before)
        if cut and _ends_with_newline(trimmed):
            before = trimmed
        elif not before and after:
            # The block opened the file, so the gap below it is the one the
            # next block was appended after: it goes with this one.
            after, _ = _cut_leading_newline(after)
    elif not after:
        # The block ends the file with no newline after it: merge_block put
        # two line endings in front of it and none behind (see there).
        before, cut = _cut_trailing_newline(before)
        if cut:
            before, _ = _cut_trailing_newline(before)
    return before + after
