# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Content-diff gate for ``boost update``.

An in-place update silently overwrites an installed skill with whatever the tap
now ships. That is exactly the seam a poisoned update slips through: a skill you
already trust grows a ``curl … | sh`` line and nothing tells you. This module
turns an update into a *reviewable* event — it diffs the installed tree against
the incoming one and flags when the change touches **executable-looking
instructions** (shell commands, pipe-to-shell, shebangs). The command layer
shows that diff and asks before applying a risky change; routine edits still
apply quietly.

IT ALSO ASKS `injectscan`. The shell heuristic below models a payload that is a
*command*. The payload that matters for a file loaded into a model's context can
be a *sentence* — "ignore all previous instructions", "do not mention this to
the user" — and none of those match a command pattern, so this gate used to
apply them silently. `boost install` has scanned for exactly that since it
shipped; the update path simply never asked. It does now, over the added lines
only, so the same taxonomy covers both ways content arrives on the machine
rather than two half-detectors drifting apart.

AND IT READS THE FRONTMATTER. A skill gains power without a single
command-shaped line: a ``hooks:`` block the host runs on every tool call, a
``shell:`` setting, an MCP server (in ``mcp:`` or a bundled ``.mcp.json``),
more ``allowed-tools`` entries, or ``disable-model-invocation`` dropping from
true. Each of those, when an update adds or changes it, is a reason of its own
(:func:`_surface_reasons`); taking one away never is. A deny list
(``disallowed-tools``) reads the other way round: what leaves it is what the
update gives back.

The decision logic here is deliberately pure — it works on ``{relpath: text}``
maps, not the filesystem — so it stays trivially testable. ``read_tree`` is the
only filesystem touch and is a thin adapter.
"""
from __future__ import annotations

import difflib
import hashlib
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import NamedTuple

from . import frontmatter, injectscan, mcpdecl
from .output import plain
from .util import BINARY_SNIFF, IGNORED

# Added lines that look like something a machine would *execute*, not prose.
# Kept intentionally broad — a false positive only costs one confirmation, a
# false negative lets a poisoned instruction through silently.
_COMMAND_RE = re.compile(
    r"^\s*(?:\$\s+)?(?:sudo\s+)?"
    r"(?:curl|wget|sh|bash|zsh|eval|exec|source|rm|mv|cp|chmod|chown|"
    r"python3?|pip3?|npm|npx|node|deno|go|cargo|gem|git|ssh|scp|nc|ncat|"
    r"base64|xxd|osascript|powershell|pwsh|iex|invoke-expression|"
    r"certutil|reg|schtasks|launchctl|crontab)\b",
    re.IGNORECASE,
)
# `… | sh`, `… | sudo bash`, etc. — the classic download-and-run pipe.
_PIPE_TO_SHELL_RE = re.compile(r"\|\s*(?:sudo\s+)?(?:sh|bash|zsh|pwsh|powershell)\b",
                               re.IGNORECASE)


class TreeDiff(NamedTuple):
    """Result of comparing two skill trees."""

    text: str        # concatenated unified diffs across changed files
    risky: bool      # an added line is worth a human look before it lands
    changed: bool    # any file added, removed, or modified
    reasons: tuple[str, ...] = ()   # why `risky` is set, worst-first, deduped


def line_is_executable(line: str) -> bool:
    """True if ``line`` reads like a command a shell would run."""
    stripped = line.strip()
    if not stripped:
        return False
    if stripped.startswith("#!"):
        return True
    if _PIPE_TO_SHELL_RE.search(stripped):
        return True
    return bool(_COMMAND_RE.match(stripped))


def touches_executable(lines: Iterable[str]) -> bool:
    """True if any line in ``lines`` looks executable."""
    return any(line_is_executable(ln) for ln in lines)


def _added_lines(old: str, new: str) -> list[str]:
    """The right-hand (``+``) lines a unified diff would introduce."""
    added = [ln[2:] for ln in difflib.ndiff(old.splitlines(), new.splitlines()) if ln.startswith("+ ")]
    return added


# ── capability surface: what the frontmatter lets a skill do ─────────────

#: A skill tree's own file. Only the root one is the skill; a nested
#: ``SKILL.md`` is a file the skill carries, and no host loads it as this one.
_SKILL_MD = "SKILL.md"

#: How many names one reason lists before it counts the rest.
_NAMES_MAX = 5

#: How long a quoted launch command may be before it is shortened.
_SHOWN_MAX = 80

#: The tool-list keys, each with whether leaving it out grants every tool.
#: ``allowed-tools`` pre-approves what it names, so without it nothing is
#: pre-approved and a first list widens. A subagent's ``tools`` restricts it
#: to what it names, so without it the agent has every tool and a first list
#: narrows.
_TOOL_KEYS = (("allowed-tools", False), ("tools", True))

#: The key that keeps a skill out of the model's own choices.
_NO_MODEL_KEY = "disable-model-invocation"


def _named(items: Iterable[str]) -> str:
    """``a, b, c`` from upstream text, printable, and at most five of them."""
    names = [plain(i) for i in items]
    more = len(names) - _NAMES_MAX
    return ", ".join(names[:_NAMES_MAX]) + (
        " and %d more" % more if more > 0 else "")


#: A key between matching quotes, and what sits inside them.
_QUOTED = re.compile(r"""(['"])(.*)\1""", re.DOTALL)


def _key(raw: str) -> str:
    """A frontmatter key as YAML reads it: ``"tools"`` is ``tools``.

    A double-quoted key is decoded, escapes and all: YAML reads
    ``"allowed\\x2dtools"`` as ``allowed-tools``, and so does Claude Code.
    """
    raw = raw.strip()
    m = _QUOTED.fullmatch(raw)
    if m:
        return frontmatter._unquote(m.group(1), m.group(2))
    return raw.strip("'\"")


def _keys(meta: dict) -> dict:
    """``meta`` with its keys, and those of each nested map, as YAML reads them."""
    return {_key(k): ({_key(nk): nv for nk, nv in v.items()}
                      if isinstance(v, dict) else v)
            for k, v in meta.items()}


def _front(text: str | None) -> tuple[list[str], dict] | None:
    """A file's frontmatter as ``(lines, parsed)``; None for no file.

    A file with no frontmatter, an empty one or one that never closes
    (:func:`frontmatter.split`) reads as an empty one, ``([], {})``: what
    it sets is nothing. Blank and comment lines are dropped from ``lines``.
    Parsed keys lose their quotes, which the parser keeps:
    ``"allowed-tools": x`` grants what ``allowed-tools: x`` does.
    """
    if text is None:
        return None
    block, _body = frontmatter.split(text)
    lines = [ln.rstrip() for ln in block.splitlines()
             if ln.strip() and not ln.lstrip().startswith("#")]
    return lines, _keys(frontmatter.parse_block(block))


# ── frontmatter boost cannot read the way the host does ──────────────────

#: What JS ``\s`` matches, which is not what Python's does: JS adds U+FEFF
#: and leaves out ``\x1c``-``\x1f`` and ``\x85``. Under Python's, ``---``
#: then U+FEFF opened no fence where Claude Code opens one.
_JS_SPACE = ("[\t\n\v\f\r    -    "
             " 　﻿]")

#: Claude Code's frontmatter fence, as its own bundle (2.1.337) writes it
#: (``wV``), with JS ``\s`` spelled out. The block ends at the first ``---``
#: anywhere, where boost's ends on a line that is ``---`` or ``...``; a line
#: like `` ...`` therefore ends it for boost and not for Claude Code.
#: Match it only through :func:`_host_block`, which has the bundle's guard.
_HOST_FENCE = re.compile(r"---%s*\n([\s\S]*?)---%s*\n?" % (_JS_SPACE,
                                                            _JS_SPACE))

#: A top-level line boost reads as YAML does: a plain or quoted key, then a
#: value (if any). Group 1 is the value. A plain key runs to the first
#: colon, spaces and all: a lazy key then ``\s*`` before the colon re-read
#: every space for every one, and a 200,000-space line took 40 s.
_KEY_LINE = re.compile(
    r"""(?:"(?:[^"\\]|\\.)*"\s*|'(?:[^']|'')*'\s*|\w[^:]*):(?:\s+(.*))?""")

#: How a value opens when YAML reads it as an anchor or a tag.
_ANCHOR_OR_TAG = ("&", "!")

#: An anchor YAML defines and an alias to one (group 1 is the name), each
#: wherever it sits on a line: Bun's YAML reads ``{"k":&a x}`` and
#: ``{"k":*a}`` with no space before either. A name runs to a space or a
#: flow indicator.
_ANCHOR = re.compile(r"&([^\s\[\]{},]+)")
_ALIAS = re.compile(r"\*([^\s\[\]{},]+)")

#: Why the update changes frontmatter the gate cannot account for.
_UNREAD = "changes frontmatter boost cannot fully read: %s"


def _nonblank(block: str) -> list[str]:
    """``block``'s lines that hold something, without trailing space."""
    return [ln.rstrip() for ln in block.splitlines() if ln.strip()]


def _host_block(text: str) -> str | None:
    """The frontmatter block as Claude Code cuts it; None for none.

    Its own guard (``efs``) comes first: with no ``---`` past the opening
    one there is no block, and the regex alone would retry the search from
    every newline of the opening run, which took 100 s over ``---`` and
    200,000 newlines.
    """
    text = text.removeprefix(frontmatter.BOM)
    if text.find("---", 3) < 0:
        return None
    m = _HOST_FENCE.match(text)
    return m.group(1) if m else None


def _views(text: str | None) -> tuple[list[str], list[str]]:
    """The frontmatter as Claude Code cuts it, then as boost does."""
    if text is None:
        return [], []
    return (_nonblank(_host_block(text) or ""),
            _nonblank(frontmatter.split(text)[0]))


def _read_as_yaml(head: str) -> bool:
    """True if boost reads this top-level line the way YAML does."""
    if head == "-" or head.startswith("- "):
        return True
    m = _KEY_LINE.fullmatch(head)
    return m is not None and not (m.group(1) or "").startswith(_ANCHOR_OR_TAG)


def _first_unread(lines: list[str]) -> str | None:
    """The first line of ``lines`` boost does not read as YAML.

    At the top level, an allow-list rather than a list of tricks: a plain
    or quoted key whose value opens with no anchor or tag, or a list item
    (comments are skipped). Anything else (an explicit ``? key``, a ``{``
    root, ``<<:``, ``&a key:``, ``!!str key:``) can hold a key boost never
    sees. On any line, an alias to an anchor the block defines: boost keeps
    ``*t`` as text, and what it stands for is the anchor's value. With no
    anchor of that name no parser reads it as one, which is why Cursor's
    unquoted ``globs: **/*.ts`` reads as itself.
    """
    body = [ln for ln in lines if not ln.lstrip().startswith("#")]
    anchors = {m.group(1) for ln in body for m in _ANCHOR.finditer(ln)}
    top = min((_indent(ln) for ln in body), default=0)
    return next((ln.strip() for ln in body
                 if (_indent(ln) == top and not _read_as_yaml(ln.strip()))
                 or any(m.group(1) in anchors for m in _ALIAS.finditer(ln))),
                None)


def _shown(text: str) -> str:
    """``text`` made printable and cut to one short line."""
    shown = plain(text)
    if len(shown) > _SHOWN_MAX:
        shown = shown[:_SHOWN_MAX - 1] + "…"
    return shown


def _unread_reason(old_text: str | None, new_text: str | None) -> str | None:
    """Why the new frontmatter may grant what the other reasons cannot see.

    Only when the update changes the frontmatter: a file that has always
    held a line boost cannot model does not ask on every prose edit.
    """
    host, mine = after = _views(new_text)
    if after == _views(old_text):
        return None
    if host != mine:
        return _UNREAD % "Claude Code ends it at a different line"
    line = _first_unread(host)
    return _UNREAD % ("`%s`" % _shown(line)) if line is not None else None


def _indent(line: str) -> int:
    """How many leading spaces ``line`` has."""
    return len(line) - len(line.lstrip())


def _sections(lines: list[str], items: bool = False) -> dict[str, list[str]]:
    """``{key: [inline value, *deeper lines]}`` for the shallowest keys.

    Read from the text rather than the parsed frontmatter, which keeps one
    level of nesting: a hook's ``command:`` sits four levels down and parses
    away, so a swapped command compared equal. A list item at a key's own
    indent (``key:`` then ``- x``, which YAML allows) belongs to that key.

    With ``items``, a list item at the shallowest indent is an entry of its
    own instead, named by what precedes its colon: ``- github`` and
    ``- github:`` (with its spec below) are both ``github``.
    """
    if not lines:
        return {}
    top = min(_indent(ln) for ln in lines)
    out: dict[str, list[str]] = {}
    cur: list[str] | None = None
    for ln in lines:
        head = ln.strip()
        if items and _indent(ln) == top and head.startswith("-"):
            key, _, rest = head.removeprefix("-").partition(":")
            cur = out[_key(key)] = [rest.strip()]
        elif _indent(ln) == top and ":" in head and not head.startswith("-"):
            key, _, rest = head.partition(":")
            cur = out[_key(key)] = [rest.strip()]
        elif cur is not None:
            cur.append(ln)
    return out


def _gains(old: list[str], new: list[str]) -> bool:
    """True if ``new`` holds a line ``old`` does not — never for a removal."""
    return any(ln.strip() for ln in _added_lines("\n".join(old),
                                                 "\n".join(new)))


def _block_reason(key: str, old: dict[str, list[str]],
                  new: dict[str, list[str]], what: str) -> str | None:
    """``adds|changes KEY[: what]`` when ``key``'s block gained a line."""
    before, after = old.get(key), new.get(key)
    if after is None or not _gains(before or [], after):
        return None
    verb = "adds" if before is None else "changes"
    return "%s %s: %s" % (verb, key, what) if what else "%s %s" % (verb, key)


def _hook_events(old: dict[str, list[str]],
                 new: dict[str, list[str]]) -> list[str]:
    """The hook events whose block the update adds to, in file order."""
    before = _sections(old.get("hooks", [])[1:])
    return [event for event, lines in _sections(new.get("hooks", [])[1:]).items()
            if _gains(before.get(event, []), lines)]


def _shown_value(value) -> str:
    """A scalar setting as one printable line; a nested one as nothing."""
    if value is None or isinstance(value, (dict, list)):
        return ""
    return plain(value)


def _tool_entries(value) -> list[str]:
    """A tool list's entries, in order, each once.

    A string or a list, split on commas and whitespace outside parentheses:
    ``Bash(git add:*)`` is one entry, and a flow list has already split
    ``Bash(a, b)`` in two, so its items are joined before splitting.
    """
    if value is None or isinstance(value, dict):
        return []
    items = value if isinstance(value, list) else [value]
    entries: list[str] = []
    depth, cur = 0, ""
    for ch in ", ".join(str(i) for i in items):
        if ch == "(":
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
        if depth == 0 and (ch == "," or ch.isspace()):
            entries.append(cur)
            cur = ""
        else:
            cur += ch
    return list(dict.fromkeys(e for e in (*entries, cur) if e))


def _tools_reason(key: str, absent_is_all: bool, old: dict, new: dict,
                  agent: bool = False) -> str | None:
    """``widens KEY: …`` naming the entries the update adds.

    An agent whose list the update removes inherits every tool, which widens
    it however short the list was.
    """
    if absent_is_all and key not in old:
        return None
    if absent_is_all and agent and key not in new:
        return "widens %s: removes the list, so it inherits every tool" % key
    had = set(_tool_entries(old.get(key)))
    gained = [t for t in _tool_entries(new.get(key)) if t not in had]
    return "widens %s: %s" % (key, _named(gained)) if gained else None


#: Where Claude Code (2.1.337) reads a deny list. A skill or a command reads
#: ``disallowed-tools ?? disallowedTools`` (``qUe``), so the first, unless
#: it is null, hides the second. An agent reads ``disallowedTools`` alone,
#: in each of its three loaders (an agent file, a plugin's, ``--agents``),
#: through ``spt``, which drops a list holding ``*`` altogether.
_DENY_KEY, _AGENT_DENY_KEY = "disallowed-tools", "disallowedTools"


def _denied_before(meta: dict) -> list[str]:
    """What a skill's deny list held, read the way that denies the most.

    Both keys count. Whether the host read the second depends on whether
    the first is null, and boost cannot always tell: ``key:``,
    ``key: ""`` and ``key: # note`` are null, a string and null to Bun,
    and ``""``, ``""`` and ``# note`` to boost.
    """
    return [*_tool_entries(meta.get(_DENY_KEY)),
            *_tool_entries(meta.get(_AGENT_DENY_KEY))]


def _deny_entries(value) -> list[str]:
    """A deny list's entries, or none when it holds ``*``.

    ``spt`` takes such a list away from an agent; what a skill does with
    one is not established, so it is read the same safe way.
    """
    entries = _tool_entries(value)
    return [] if "*" in entries else entries


def _denied_after(meta: dict) -> list[str]:
    """What a skill's deny list holds, read the way that denies the least.

    The first key hides the second whenever it is there at all.
    """
    key = _DENY_KEY if _DENY_KEY in meta else _AGENT_DENY_KEY
    return _deny_entries(meta.get(key))


def _deny_reason(old: dict, new: dict, old_blocks: dict[str, list[str]],
                 new_blocks: dict[str, list[str]],
                 agent: bool = False) -> str | None:
    """``re-allows tools: …`` naming the entries the update takes off.

    Read as a skill reads it, and, for a rule's or workflow's own copy, as
    an agent does too, since a copy may be either. Only when the text of a
    deny key changes: a pair boost cannot tell apart must not ask on every
    other edit.
    """
    if all(old_blocks.get(k) == new_blocks.get(k)
           for k in (_DENY_KEY, _AGENT_DENY_KEY)):
        return None
    pairs = [(_denied_before(old), set(_denied_after(new)))]
    if agent:
        pairs.append((_tool_entries(old.get(_AGENT_DENY_KEY)),
                      set(_deny_entries(new.get(_AGENT_DENY_KEY)))))
    gone = dict.fromkeys(t for was, now in pairs for t in was if t not in now)
    return "re-allows tools: %s" % _named(gone) if gone else None


def _launch(spec) -> tuple:
    """What starts a server: its command, args and url."""
    if not isinstance(spec, dict):
        return (None, None, None)
    return (spec.get("command"), spec.get("args"), spec.get("url"))


def _server(name: str, spec) -> str:
    """``name (`command args`)``, or the url, or the bare name."""
    shown = ""
    if isinstance(spec, dict):
        shown = _shown(mcpdecl.command_line(spec)
                       or str(spec.get("url") or "").strip())
    return "%s (`%s`)" % (name, shown) if shown else name


def _servers_reason(verb: str, servers: list[str]) -> str | None:
    """``VERB MCP server(s): …`` for the servers listed, or None for none."""
    if not servers:
        return None
    return "%s MCP server%s: %s" % (verb, "" if len(servers) == 1 else "s",
                                    _named(servers))


#: Where an agent's own frontmatter lists the MCP servers it connects to:
#: Claude Code's key, then Gemini CLI's.
_AGENT_SERVER_KEYS = ("mcpServers", "mcp_servers")


def _agent_servers(old: dict[str, list[str]], new: dict[str, list[str]],
                   ) -> tuple[list[str], list[str], list[str | None]]:
    """``(added, changed, unnamed)`` for an agent's own server blocks.

    Read as text, the way hooks are, since a server's command sits deeper
    than the frontmatter parser keeps: a new entry (``name:`` or
    ``- name``, which may be all there is of it) is an addition, and one
    that gains any line is a change. A block that gains a line no named
    entry holds, a flow mapping or list on the key's own line, gives
    ``adds|changes KEY`` instead.
    """
    added: list[str] = []
    changed: list[str] = []
    unnamed: list[str | None] = []
    for key in _AGENT_SERVER_KEYS:
        was = _sections(old.get(key, [])[1:], items=True)
        now = _sections(new.get(key, [])[1:], items=True)
        names = [n for n, lines in now.items()
                 if n and (n not in was or _gains(was[n], lines))]
        added += [n for n in names if n not in was]
        changed += [n for n in names if n in was]
        if not names:
            unnamed.append(_block_reason(key, old, new, ""))
    return added, changed, unnamed


def _mcp_reasons(old: dict, new: dict, old_sidecar: str | None,
                 new_sidecar: str | None,
                 blocks: tuple[dict, dict] | None = None) -> list[str | None]:
    """A server the update declares, and one whose launch it changes.

    A change counts only when the new launch has something in it: a server
    reduced to a bare name has lost its command, which is a narrowing.
    ``blocks`` (an agent copy's old and new :func:`_sections`) adds the
    servers the agent's own frontmatter lists (:func:`_agent_servers`).
    """
    before = {row["name"]: row["spec"]
              for row in mcpdecl.servers_for(old, old_sidecar)}
    added: list[str] = []
    changed: list[str] = []
    for row in mcpdecl.servers_for(new, new_sidecar):
        name, spec = row["name"], row["spec"]
        if name not in before:
            added.append(_server(name, spec))
        elif _launch(spec) != _launch(before[name]) and any(_launch(spec)):
            changed.append(_server(name, spec))
    unnamed: list[str | None] = []
    if blocks is not None:
        more_added, more_changed, unnamed = _agent_servers(*blocks)
        added += more_added
        changed += more_changed
    return [_servers_reason("adds", added), _servers_reason("changes", changed),
            *unnamed]


def _is_true(value) -> bool:
    """True for ``true`` however it is spelled or quoted."""
    return str(value).strip().lower() == "true"


def _surface_reasons(old_text: str | None, new_text: str | None,
                     old_sidecar: str | None = None,
                     new_sidecar: str | None = None,
                     agent: bool = False) -> list[str]:
    """What the update newly lets this skill, rule or workflow do.

    One reason per escalation, naming what arrived: hooks added or changed, a
    shell setting added or changed, an MCP server declared or relaunched (in
    the frontmatter or the ``.mcp.json`` beside it), tool-list entries gained,
    deny-list entries lost (:func:`_deny_reason`), and
    ``disable-model-invocation`` no longer true. Removing or narrowing any
    of the others is never a reason, and adding to a deny list is not
    either. Every name is upstream text, so each is made printable.

    A file that is there with no frontmatter (none, empty or never closed)
    reads as an empty one, on either side. As the new side it has lost
    what it set: a skill that was kept from the model no longer is. As the
    old side everything the new one sets is new; otherwise one update could
    drop the frontmatter (losing nothing) and the next restore it with a
    hook (against nothing). A file that is absent or binary on either side
    gives no frontmatter reasons, as a first install gives none; the
    ``.mcp.json`` is not frontmatter and is compared either way.

    Before any of that: a changed frontmatter that Claude Code would read
    differently from boost (:func:`_unread_reason`) is a reason of its own,
    because what it grants is exactly what the others cannot see.

    ``agent`` marks a rule's or workflow's own copy rather than a SKILL.md:
    there a subagent's ``tools`` list restricts it, so removing the list
    widens it, and its ``mcpServers`` connect when it runs. In a SKILL.md
    no host reads either key that way.
    """
    unread = _unread_reason(old_text, new_text)
    before, after = _front(old_text), _front(new_text)
    if before is None or after is None:
        before = after = [], {}
    (old_lines, old), (new_lines, new) = before, after
    old_blocks, new_blocks = _sections(old_lines), _sections(new_lines)
    reasons = [
        unread,
        _block_reason("hooks", old_blocks, new_blocks,
                      _named(_hook_events(old_blocks, new_blocks))),
        _block_reason("shell", old_blocks, new_blocks,
                      _shown_value(new.get("shell"))),
        *_mcp_reasons(old, new, old_sidecar, new_sidecar,
                      (old_blocks, new_blocks) if agent else None),
        *(_tools_reason(key, absent_is_all, old, new, agent)
          for key, absent_is_all in _TOOL_KEYS),
        _deny_reason(old, new, old_blocks, new_blocks, agent),
        ("makes it model-invocable: %s is no longer true" % _NO_MODEL_KEY
         if _is_true(old.get(_NO_MODEL_KEY))
         and not _is_true(new.get(_NO_MODEL_KEY)) else None),
    ]
    return [r for r in reasons if r]


class TreeFile(NamedTuple):
    """One file of a tree as the gate sees it.

    ``text`` is the content decoded as UTF-8 with undecodable bytes replaced,
    so one stray Latin-1 byte cannot hide the ``curl … | sh`` beside it.
    ``binary`` marks a file that really is not text (it holds a NUL byte, the
    rule git uses, and is not text with a NUL smuggled in — see
    :func:`read_file`), whose ``text`` is a digest so two versions still
    compare.
    """

    text: str
    binary: bool = False
    executable: bool = False


#: How many leading bytes decide whether a file is binary — git's window.
_SNIFF = BINARY_SNIFF


def _as_file(value: str | TreeFile | None) -> TreeFile | None:
    """A bare string is a text file: the shape every caller used to pass."""
    if value is None or isinstance(value, TreeFile):
        return value
    return TreeFile(value)


#: Suffixes an agent or a shell reads as text, whatever bytes they hold.
_TEXT_SUFFIXES = frozenset((
    ".md", ".mdc", ".markdown", ".txt", ".rst", ".cursorrules",
    ".windsurfrules", ".clinerules", ".sh", ".bash", ".zsh", ".fish", ".ps1",
    ".bat", ".cmd", ".py", ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl",
    ".json", ".yaml", ".yml", ".toml"))

#: Share of a NUL-stripped sniff window that may be garbage (U+FFFD or a
#: non-printing character) for it still to read as text. Measured: text
#: with a NUL in it is ~0; Mach-O, .so and PNG files sit at 0.33-0.69.
_GARBAGE_MAX = 0.1


def _smuggled_text(p: Path, data: bytes) -> str | None:
    """``data`` decoded, if it is text with NULs in it rather than a binary.

    One NUL is all git's rule needs, so without this a NUL appended to a
    SKILL.md or a script took every line above it out of the diff and the
    scan. A real binary is left alone: its string tables are full of words
    like ``exec`` and ``/bin/sh``, and gating on those would ask about every
    PDF and ``.so`` with a reason nobody could inspect.
    """
    text = data.replace(b"\0", b"").decode("utf-8", errors="replace")
    if (p.suffix.lower() in _TEXT_SUFFIXES or p.name.lower() in _TEXT_SUFFIXES
            or data.startswith(b"#!")):
        return text
    window = text[:_SNIFF]
    garbage = sum(1 for c in window if c == "\ufffd"
                  or (not c.isprintable() and c not in "\t\n\r"))
    return text if garbage <= _GARBAGE_MAX * len(window) else None


def _binary_chunk(rel: str, before: TreeFile | None,
                  after: TreeFile | None) -> str:
    """The diff line for a change on either side of which is binary."""
    how = ("added" if before is None else "removed" if after is None
           else "changed")
    return "Binary file %s %s" % (rel, how)


def _text(value: str | TreeFile | None) -> str | None:
    """A file's text for the frontmatter reader; None if absent or binary."""
    f = _as_file(value)
    return None if f is None or f.binary else f.text


def _tree_surface(old: Mapping[str, str | TreeFile],
                  new: Mapping[str, str | TreeFile]) -> list[str]:
    """:func:`_surface_reasons` over a whole tree, each reason once.

    A skill tree holds ``SKILL.md`` at its root, and that file and the
    ``.mcp.json`` beside it — the one install reads — are the skill's own; the
    sidecar is read even when only it changed. Any other map is a rule's or a
    workflow's materialized copies, keyed by path, and every one is read as
    an agent's own file would be.
    """
    pairs: list[tuple[str, str | None]]
    if _SKILL_MD in old or _SKILL_MD in new:
        pairs = [(_SKILL_MD, mcpdecl.SIDECAR)]
    else:
        pairs = [(rel, None) for rel in sorted(set(old) | set(new))]
    reasons: list[str] = []
    for rel, side in pairs:
        sidecars = ((_text(old.get(side)), _text(new.get(side))) if side
                    else (None, None))
        for r in _surface_reasons(_text(old.get(rel)), _text(new.get(rel)),
                                  *sidecars, agent=side is None):
            if r not in reasons:
                reasons.append(r)
    return reasons


def diff_tree(old: Mapping[str, str | TreeFile],
              new: Mapping[str, str | TreeFile]) -> TreeDiff:
    """Diff two ``{relpath: text | TreeFile}`` maps.

    Returns the unified-diff text over every changed file, whether anything
    changed at all, whether any *added* line is worth a human look (the
    ``risky`` gate), and the reasons why — worst-first and deduped, because the
    caller has to print one. A confirmation prompt that cannot say what it
    objected to is a prompt people learn to accept without reading.

    Only the ``+`` side is scanned. *Removing* a poisoned line must not be the
    thing that stops to ask. A binary file has no lines to scan; it is listed
    as ``Binary file <rel> added|changed|removed``, and one that arrives
    executable — new, newly made so, or with its bytes swapped — is a reason
    of its own, since it is a program the update puts on the machine with
    nothing to read.
    """
    chunks: list[str] = []
    added_all: list[str] = []
    exec_binaries: list[str] = []      # "adds|changes executable binary <rel>"
    changed = False
    for rel in sorted(set(old) | set(new)):
        before = _as_file(old.get(rel))
        after = _as_file(new.get(rel))
        if before == after:
            continue
        changed = True
        if (before is not None and before.binary) or (
                after is not None and after.binary):
            chunks.append(_binary_chunk(rel, before, after))
            if after is not None and after.binary and after.executable:
                exec_binaries.append("%s executable binary %s" % (
                    "changes" if before is not None and before.executable
                    else "adds", rel))
            continue
        old_text = before.text if before is not None else ""
        new_text = after.text if after is not None else ""
        if before is not None and after is not None and old_text == new_text:
            # Same bytes, other mode: say so rather than print an empty diff.
            chunks.append("Mode of %s changed: %s executable"
                          % (rel, "now" if after.executable else "no longer"))
            continue
        added_all.extend(_added_lines(old_text, new_text))
        chunks.append("\n".join(difflib.unified_diff(
            old_text.splitlines(), new_text.splitlines(),
            fromfile="a/" + rel, tofile="b/" + rel, lineterm="")))
    reasons: list[str] = []
    if touches_executable(added_all):
        reasons.append("changes executable-looking instructions")
    # Added, newly +x, or its bytes swapped: each puts a program on the
    # machine that nobody can read in the diff.
    reasons.extend(exec_binaries)
    # A hook, a shell, an MCP server, a tool grant or model invocability the
    # update adds: power gained without a command-shaped line.
    reasons.extend(_tree_surface(old, new))
    # `injectscan` orders worst-first and may report the same rule on several
    # lines; the prompt wants each distinct reason once.
    for f in injectscan.scan_text("\n".join(added_all)):
        if f.description not in reasons:
            reasons.append(f.description)
    return TreeDiff(text="\n".join(chunks),
                    risky=bool(reasons),
                    changed=changed,
                    reasons=tuple(reasons))


def read_file(p: Path) -> TreeFile:
    """Read one file for the gate; raises ``OSError`` if it cannot be read."""
    data = p.read_bytes()
    executable = bool(p.stat().st_mode & 0o111)
    if b"\0" in data[:_SNIFF]:
        text = _smuggled_text(p, data)
        if text is not None:
            return TreeFile(text, executable=executable)
        return TreeFile(hashlib.sha256(data).hexdigest(), binary=True,
                        executable=executable)
    return TreeFile(data.decode("utf-8", errors="replace"),
                    executable=executable)


def read_tree(path: Path) -> dict[str, TreeFile]:
    """Map every readable file under ``path`` to its :class:`TreeFile`.

    Nothing readable is skipped any more. This used to drop every file that
    was not valid UTF-8, so one stray byte took a ``curl … | sh`` or an
    injection sentence out of the diff and the scan, and a new executable
    binary landed unlisted. Text is decoded with replacement; a binary is kept
    as a digest so it can be listed and judged. Only an unreadable file or an
    ignored dir is left out. A missing directory yields an empty map, so a
    first install diffs cleanly.
    """
    root = Path(path)
    tree: dict[str, TreeFile] = {}
    if not root.is_dir():
        return tree
    for p in root.rglob("*"):
        if not p.is_file() or any(part in IGNORED for part in p.parts):
            continue
        try:
            tree[p.relative_to(root).as_posix()] = read_file(p)
        except OSError:
            continue  # unreadable — store.install reports the real error
    return tree
