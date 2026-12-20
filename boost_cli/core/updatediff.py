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
import json
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import NamedTuple

from . import frontmatter, hostview, injectscan, mcpdecl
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

#: The item kind whose frontmatter no host reads for a grant.
_RULE = "rule"

#: How many names one reason lists before it counts the rest.
_NAMES_MAX = 5

#: How long a quoted launch command, a frontmatter line or one name may be
#: before it is shortened.
_SHOWN_MAX = 80

#: The tool-list keys, each with whether leaving it out grants every tool.
#: ``allowed-tools`` pre-approves what it names, so without it nothing is
#: pre-approved and a first list widens. A subagent's ``tools`` restricts it
#: to what it names, so without it the agent has every tool and a first list
#: narrows.
_TOOL_KEYS = (("allowed-tools", False), ("tools", True))

#: The key that keeps a skill out of the model's own choices.
_NO_MODEL_KEY = "disable-model-invocation"


def _shown(text: str) -> str:
    """``text`` made printable and cut to one short line."""
    shown = plain(text)
    if len(shown) > _SHOWN_MAX:
        shown = shown[:_SHOWN_MAX - 1] + "…"
    return shown


def _listed(shown: list[str]) -> str:
    """``a, b, c`` from names already shown, at most five of them."""
    more = len(shown) - _NAMES_MAX
    return ", ".join(shown[:_NAMES_MAX]) + (
        " and %d more" % more if more > 0 else "")


def _named(items: Iterable[str]) -> str:
    """``a, b, c`` from upstream text, each shortened, at most five of them.

    Each name is cut like a quoted line: one upstream tool entry 200,000
    characters long made a prompt line that long.
    """
    return _listed([_shown(i) for i in items])


#: A key between matching quotes, and what sits inside them.
_QUOTED = re.compile(r"""(['"])(.*)\1""", re.DOTALL)


def _key(raw: str) -> str:
    """A frontmatter key as YAML reads it: ``"tools"`` is ``tools``.

    For boost's own parser, which keeps the quotes. A double-quoted key is
    decoded, escapes and all: ``"allowed\\x2dtools"`` is ``allowed-tools``.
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


# ── frontmatter boost cannot read the way the host does ──────────────────

#: Why the update changes frontmatter the gate cannot account for.
_UNREAD = "changes frontmatter boost cannot fully read: %s"


def _nonblank(block: str) -> list[str]:
    """``block``'s lines that hold something, without trailing space."""
    return [ln.rstrip() for ln in block.splitlines() if ln.strip()]


def _cuts(text: str | None) -> tuple[str | None, str]:
    """The frontmatter as Claude Code cuts it, then as boost does."""
    if text is None:
        return None, ""
    return hostview.host_block(text), frontmatter.split(text)[0]


def _unread_reason(old_text: str | None, new_text: str | None) -> str | None:
    """Why boost cannot vouch for what the new frontmatter grants.

    Only when the update changes the frontmatter, byte for byte, as either
    reader cuts it: a file that has always held a block boost cannot read
    does not ask on every prose edit. Then either side counts. A new block
    outside :func:`hostview.plain_block` may be read otherwise by the host,
    and an old one leaves nothing to compare the new one against. So does a
    block the two cut at different lines (boost installs from its own cut).
    """
    if new_text is None:
        return None
    cuts = {"old": _cuts(old_text), "new": _cuts(new_text)}
    if cuts["old"] == cuts["new"]:
        return None
    for side, text in (("new", new_text), ("old", old_text)):
        if text is None:
            continue
        host, mine = cuts[side]
        if _nonblank(host or "") != _nonblank(mine):
            return _UNREAD % "Claude Code ends it at a different line"
        line = hostview.unplain_line(host or "")
        if line is not None:
            return _UNREAD % ("`%s`" % _shown(line.strip()))
    return None


def _read(text: str) -> dict | None:
    """What a file's frontmatter sets, as the host reads it; None if unsure.

    No block (none, empty, or a fence that never closes) sets nothing.
    """
    block = hostview.host_block(text)
    return {} if block is None else hostview.read_plain(block)


def _boost_reads(text: str) -> dict:
    """The frontmatter as boost's own installer reads it (``mcp:`` names)."""
    return _keys(frontmatter.parse(text)[0])


# ── what the update adds, on the values the host reads ───────────────────

def _canon(value) -> str:
    return json.dumps(value, sort_keys=True)


def _gains(old, new) -> bool:
    """True if ``new`` holds something ``old`` does not.

    A mapping gains with a key ``old`` lacks or a value that gains; a list
    with an item (compared whole) no item of ``old`` equals; a scalar by
    differing. Removing something, or reordering a list, never gains:
    but a hook that moved under another event, or whose command changed,
    is an item the old list does not hold.
    """
    if new is None:
        return False
    if isinstance(new, list):
        had = {_canon(x) for x in old} if isinstance(old, list) else set()
        return any(_canon(x) not in had for x in new)
    if isinstance(new, dict):
        was = old if isinstance(old, dict) else {}
        return any(k not in was or _gains(was[k], v) for k, v in new.items())
    return _canon(new) != _canon(old)


def _shown_value(value) -> str:
    """A scalar setting as one printable line; a nested one as nothing."""
    if value is None or isinstance(value, (dict, list)):
        return ""
    return plain(value)


def _hooks_reason(old: dict, new: dict) -> str | None:
    """``adds|changes hooks[: EVENTS]`` when the hooks gain anything."""
    before, after = old.get("hooks"), new.get("hooks")
    if not _gains(before, after):
        return None
    was = before if isinstance(before, dict) else {}
    events = ([e for e, v in after.items() if _gains(was.get(e), v)]
              if isinstance(after, dict) else [])
    verb = "adds" if "hooks" not in old else "changes"
    return "%s hooks: %s" % (verb, _named(events)) if events else "%s hooks" % verb


#: Claude Code's skill loader (2.1.337, ``bqi``) loads a skill with no hooks
#: and no allowed-tools when a hook sits where it should not: one of these
#: events as a top-level key (``E$i``), a hook nested in a top-level key it
#: scans (``hye``/``Gwt``, three levels down), or a ``hooks`` block it
#: refuses (``ZEe`` and the hooks schema).
_GUARD_EVENTS = frozenset({"PreToolUse", "PermissionRequest",
                           "PreSkillShellCommand"})
_GUARD_UNSCANNED = frozenset({"metadata", "mcpServers", "lspServers"})


def _events_at_top(value) -> bool:
    """``E$i``: a guard event key holding something."""
    return isinstance(value, dict) and any(
        k in _GUARD_EVENTS and v is not None and v != []
        for k, v in value.items())


def _matcher_like(value) -> bool:
    """``BYe``, leaving out its exemption for keys named after events (so it
    trips at least as often as the host's)."""
    if not isinstance(value, dict):
        return False
    hooks = value.get("hooks")
    if isinstance(hooks, list):
        return bool(hooks)
    return isinstance(hooks, dict) and (
        "matcher" in value or isinstance(hooks.get("type"), str))


def _holds_hook(value, depth: int = 3) -> bool:
    """``Gwt`` with every matcher counted: a hook within ``depth`` levels.

    Counting every matcher makes its hook-entry exemption moot: the
    mapping whose ``hooks`` list holds the entry already counts.
    """
    if _events_at_top(value) or _matcher_like(value):
        return True
    if depth == 0:
        return False
    if isinstance(value, list):
        return any(_holds_hook(v, depth - 1) for v in value)
    return isinstance(value, dict) and any(
        k not in _GUARD_UNSCANNED and _holds_hook(v, depth - 1)
        for k, v in value.items())


def _guarded_by(meta: dict) -> dict:
    """The top-level values that may trip the loader's guard.

    Exact for the keys outside ``hooks`` (``hye``, with every matcher
    counted). A ``hooks`` value counts when JS reads it as true, since
    ``bqi`` skips only a falsy one: any list (``[]`` included) and any
    other value that is not a mapping fail the hooks record schema, and
    a mapping may, which porting ``ZEe`` and the schema to decide is not
    worth what it would certify.
    """
    return {k: v for k, v in meta.items() if v is not None and (
        (k == "hooks" and (isinstance(v, (list, dict)) or bool(v)))
        or (k in _GUARD_EVENTS and v != [])
        or (k != "hooks" and k not in _GUARD_UNSCANNED and _holds_hook(v)))}


def _unordered(value):
    """``value`` with each list's items made a sorted set of their JSON.

    So comparing two of them ignores the order and repeats of list items,
    which no reader of the guard counts, and nothing else: an empty list
    and an empty mapping stay apart (``_gains`` sees no gain either way).
    """
    if isinstance(value, dict):
        return {k: _unordered(v) for k, v in value.items()}
    if isinstance(value, list):
        return sorted({_canon(_unordered(v)) for v in value})
    return value


def _guard_reason(old: dict, new: dict, hooks_asked: bool,
                  agent: bool = False) -> str | None:
    """A change that may lift the loader's guard off hooks and allowed-tools.

    Asked only when the old version may have tripped it, what the guard
    reads changes (an order change does not count; ``[]`` becoming ``{}``
    does), and the new version has allowed-tools to turn on, or hooks the
    hooks reason did not already ask about: a removal is no gain to
    :func:`_hooks_reason`, but taking out the entry the loader refused
    re-enables everything it held off.

    An agent's copy (``agent``) asks whenever the guard may lift, unless the
    hooks reason already has: the agent loader runs the same guard (``ce``)
    and, when it trips, does not load the agent at all, so lifting it brings
    the whole agent, its MCP servers and every tool it does not restrict.
    """
    was, now = _guarded_by(old), _guarded_by(new)
    if not was or _canon(_unordered(was)) == _canon(_unordered(now)):
        return None
    if (hostview.tool_list(new.get("allowed-tools"))
            or (new.get("hooks") and not hooks_asked)):
        return ("may turn hooks and allowed-tools back on: Claude Code may "
                "have loaded the old version with neither")
    if agent and not hooks_asked:
        return ("may load an agent Claude Code refused: the old version's "
                "hooks may have kept it from loading at all")
    return None


def _shell_reason(old: dict, new: dict) -> str | None:
    """``adds|changes shell[: VALUE]`` when the setting gains anything.

    Any value counts, not only the two the host recognises: one it does
    not becomes bash, and boost does not second-guess that here.
    """
    if not _gains(old.get("shell"), new.get("shell")):
        return None
    verb = "adds" if "shell" not in old else "changes"
    what = _shown_value(new.get("shell"))
    return "%s shell: %s" % (verb, what) if what else "%s shell" % verb


def _tools_reason(key: str, absent_is_all: bool, old: dict, new: dict,
                  agent: bool = False) -> str | None:
    """``widens KEY: …`` naming the entries the update adds.

    Each list is read as Claude Code reads it (``Q``/``Bf``). An agent whose
    list the update removes inherits every tool, which widens it however
    short the list was.
    """
    if absent_is_all and (key not in old
                          or "*" in (hostview.tool_list(old[key]) or [])):
        # No list, or one naming `*` (which `spt` reads as none): the agent
        # already had every tool.
        return None
    if absent_is_all and agent and key not in new:
        return "widens %s: removes the list, so it inherits every tool" % key
    had = set(hostview.tool_list(old.get(key)) or [])
    gained = [t for t in dict.fromkeys(hostview.tool_list(new.get(key)) or [])
              if t not in had]
    return "widens %s: %s" % (key, _named(gained)) if gained else None


#: Where Claude Code (2.1.337) reads a deny list. A skill or a command reads
#: ``disallowed-tools ?? disallowedTools`` (``qUe``): the first unless it is
#: null. An agent reads ``disallowedTools`` alone, in each of its three
#: loaders (an agent file, a plugin's, ``--agents``), through ``spt``, which
#: drops a list holding ``*`` altogether.
_DENY_KEY, _AGENT_DENY_KEY = "disallowed-tools", "disallowedTools"


def _skill_denies(meta: dict) -> list[str]:
    """A skill's deny list, as ``qUe`` reads it."""
    value = meta.get(_DENY_KEY)
    if value is None:
        value = meta.get(_AGENT_DENY_KEY)
    return hostview.tool_list(value) or []


def _agent_denies(meta: dict) -> list[str]:
    """An agent's deny list, as ``spt`` reads it."""
    if _AGENT_DENY_KEY not in meta:
        return []
    got = hostview.tool_list(meta[_AGENT_DENY_KEY])
    return [] if got is None or "*" in got else got


def _deny_reason(old: dict, new: dict, agent: bool = False) -> str | None:
    """``re-allows tools: …`` naming the entries the update takes off.

    Read as a skill reads it, and, for a rule's or workflow's own copy, as
    an agent does too, since a copy may be either.
    """
    readers = (_skill_denies, _agent_denies) if agent else (_skill_denies,)
    gone: dict[str, None] = {}
    for read in readers:
        now = set(read(new))
        gone.update(dict.fromkeys(t for t in read(old) if t not in now))
    return "re-allows tools: %s" % _named(gone) if gone else None


def _launch(spec) -> tuple:
    """What starts a server: its command, args and url."""
    if not isinstance(spec, dict):
        return (None, None, None)
    return (spec.get("command"), spec.get("args"), spec.get("url"))


def _server(name: str, spec) -> str:
    """``name (`command args`)``, or the url, or the bare name; each part
    shortened on its own."""
    shown = ""
    if isinstance(spec, dict):
        shown = _shown(mcpdecl.command_line(spec)
                       or str(spec.get("url") or "").strip())
    return "%s (`%s`)" % (_shown(name), shown) if shown else _shown(name)


def _servers_reason(verb: str, servers: list[str]) -> str | None:
    """``VERB MCP server(s): …`` for the servers listed (each already
    shown by :func:`_server`), or None for none."""
    if not servers:
        return None
    return "%s MCP server%s: %s" % (verb, "" if len(servers) == 1 else "s",
                                    _listed(servers))


#: Where an agent's own frontmatter lists the MCP servers it connects to:
#: Claude Code's key, then Gemini CLI's.
_AGENT_SERVER_KEYS = ("mcpServers", "mcp_servers")


def _server_entries(value) -> dict:
    """``{name: spec}`` for a servers value: a mapping, or a list of names
    (``- github``) and one-key mappings (``- github: {command: …}``)."""
    if isinstance(value, dict):
        return {str(k): v for k, v in value.items()}
    out: dict = {}
    for item in value if isinstance(value, list) else []:
        if isinstance(item, str):
            out[item] = None
        elif isinstance(item, dict) and len(item) == 1:
            out.update((str(k), v) for k, v in item.items())
    return out


def _agent_servers(old: dict, new: dict,
                   ) -> tuple[list[str], list[str], list[str]]:
    """``(added, changed, unnamed)`` for an agent's own servers.

    A new entry is an addition and one that gains anything a change. A
    value that gains where no entry has a name (a scalar, a list of
    mappings) gives ``adds|changes KEY`` instead.
    """
    added: list[str] = []
    changed: list[str] = []
    unnamed: list[str] = []
    for key in _AGENT_SERVER_KEYS:
        if not _gains(old.get(key), new.get(key)):
            continue
        was = _server_entries(old.get(key))
        names = [n for n, spec in _server_entries(new.get(key)).items()
                 if n not in was or _gains(was[n], spec)]
        added += [_shown(n) for n in names if n not in was]
        changed += [_shown(n) for n in names if n in was]
        if not names:
            unnamed.append("%s %s" % ("adds" if key not in old else "changes", key))
    return added, changed, unnamed


def _mcp_reasons(readings: list[tuple[dict, dict]], old_sidecar: str | None,
                 new_sidecar: str | None,
                 agent: tuple[dict, dict] | None = None) -> list[str | None]:
    """A server the update declares, and one whose launch it changes.

    ``readings`` holds the old and new frontmatter once per reader: boost's
    own, which is what install offers to register from ``mcp:``, and the
    host's when the block is plain. A server either one finds counts.
    A change counts only when the new launch has something in it: a server
    reduced to a bare name has lost its command, which is a narrowing.
    ``agent`` (an agent copy's old and new frontmatter, as the host reads
    it) adds the servers the agent's own frontmatter lists.
    """
    added: list[str] = []
    changed: list[str] = []
    for old, new in readings:
        before = {row["name"]: row["spec"]
                  for row in mcpdecl.servers_for(old, old_sidecar)}
        for row in mcpdecl.servers_for(new, new_sidecar):
            name, spec = row["name"], row["spec"]
            if name not in before:
                into, shown = added, _server(name, spec)
            elif _launch(spec) != _launch(before[name]) and any(_launch(spec)):
                into, shown = changed, _server(name, spec)
            else:
                continue
            if shown not in into:
                into.append(shown)
    unnamed: list[str] = []
    if agent is not None:
        more_added, more_changed, unnamed = _agent_servers(*agent)
        added += more_added
        changed += more_changed
    return [_servers_reason("adds", added), _servers_reason("changes", changed),
            *unnamed]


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

    Each is decided on the values Claude Code reads (:mod:`hostview`): the
    block it cuts, read only when it is plain, through ports of its own
    value readers. A changed block that is not plain on either side is the
    one reason :func:`_unread_reason` gives instead, since what it grants
    is exactly what boost cannot see; the ``.mcp.json`` is still compared.

    A file that is there with no frontmatter (none, empty or never closed)
    reads as an empty one, on either side. As the new side it has lost
    what it set: a skill that was kept from the model no longer is. As the
    old side everything the new one sets is new; otherwise one update could
    drop the frontmatter (losing nothing) and the next restore it with a
    hook (against nothing). A file that is absent or binary on either side
    gives no frontmatter reasons, as a first install gives none; the
    ``.mcp.json`` is not frontmatter and is compared either way.

    ``agent`` marks a rule's or workflow's own copy rather than a SKILL.md:
    there a subagent's ``tools`` list restricts it, so removing the list
    widens it, and its ``mcpServers`` connect when it runs. In a SKILL.md
    no host reads either key that way.
    """
    unread = _unread_reason(old_text, new_text)
    old: dict | None = {}
    new: dict | None = {}
    mine: tuple[dict, dict] = ({}, {})
    if old_text is not None and new_text is not None:
        old, new = _read(old_text), _read(new_text)
        mine = (_boost_reads(old_text), _boost_reads(new_text))
    if old is None or new is None:
        return [r for r in (unread, *_mcp_reasons([mine], old_sidecar,
                                                  new_sidecar)) if r]
    hooks = _hooks_reason(old, new)
    reasons = [
        unread,
        hooks,
        _guard_reason(old, new, hooks is not None, agent),
        _shell_reason(old, new),
        *_mcp_reasons([mine, (old, new)], old_sidecar, new_sidecar,
                      (old, new) if agent else None),
        *(_tools_reason(key, absent_is_all, old, new, agent)
          for key, absent_is_all in _TOOL_KEYS),
        _deny_reason(old, new, agent),
        ("makes it model-invocable: %s is no longer true" % _NO_MODEL_KEY
         if hostview.truthy(old.get(_NO_MODEL_KEY))
         and not hostview.truthy(new.get(_NO_MODEL_KEY)) else None),
    ]
    return [r for r in reasons if r]


class TreeFile(NamedTuple):
    """One file of a tree as the gate sees it.

    ``text`` is the content decoded as UTF-8 with undecodable bytes replaced,
    so one stray Latin-1 byte cannot hide the ``curl … | sh`` beside it.
    ``binary`` marks a file that really is not text (it holds a NUL byte, the
    rule git uses, and is not text with a NUL smuggled in — see
    :func:`read_file`), whose ``text`` is a digest so two versions still
    compare. ``host`` is the text an agent reads, when it is not ``text``:
    the diff drops a smuggled NUL so the lines around it show, and Claude
    Code keeps it, so the frontmatter is read with it.
    """

    text: str
    binary: bool = False
    executable: bool = False
    host: str | None = None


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
    """A file's text as an agent reads it; None if absent or binary."""
    f = _as_file(value)
    if f is None or f.binary:
        return None
    return f.text if f.host is None else f.host


def _tree_surface(old: Mapping[str, str | TreeFile],
                  new: Mapping[str, str | TreeFile],
                  kind: str | None = None) -> list[str]:
    """:func:`_surface_reasons` over a whole tree, each reason once.

    A skill tree holds ``SKILL.md`` at its root, and that file and the
    ``.mcp.json`` beside it — the one install reads — are the skill's own; the
    sidecar is read even when only it changed. Any other map is a rule's or a
    workflow's materialized copies, keyed by path, and every one is read as
    an agent's own file would be.

    ``kind`` is the item's, as the caller installs it. A rule gives none of
    these reasons: no host reads hooks, tools, a shell or MCP servers from a
    rule's frontmatter (a Cursor ``.mdc``, a ``.windsurfrules``, a
    context-file block), so what boost cannot read there hides nothing, and
    Cursor's unquoted ``globs: *...`` alone made 140 of 359 rule blocks ask
    on every change. It is decided by the kind and never by the path, so a
    workflow copy that lands somewhere unexpected is still read; so is any
    kind boost does not know.
    """
    if kind == _RULE:
        return []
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
              new: Mapping[str, str | TreeFile],
              kind: str | None = None) -> TreeDiff:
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
    reasons.extend(_tree_surface(old, new, kind))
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
            return TreeFile(text, executable=executable,
                            host=data.decode("utf-8", errors="replace"))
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
