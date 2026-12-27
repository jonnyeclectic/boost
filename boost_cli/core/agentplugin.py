# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Agent Plugins packages: what a skill's plugin declares beside it.

Agent Plugins (https://agent-plugins.org/specification, 1.1.0 published
2026-12-16; 1.0.0 2026-08-06) packages skills, MCP servers and hooks in one
directory. ``plugin.json`` sits at the plugin root, with a ``$schema`` of
``https://agent-plugins.org/schemas/<version>/plugin.schema.json``. Skills are
the immediate children of ``skills/`` that hold a ``SKILL.md``. MCP servers
are in a root ``mcp.json`` (``{$schema, mcpServers}``) and, from 1.1.0, hooks
are in a root ``hooks.json`` (``{$schema, hooks: {event: [handler, ...]}}``).
A ``command`` starting with ``./`` resolves against the plugin root, and
``${PLUGIN_ROOT}`` expands in ``args``, ``env`` and ``cwd``.

boost installs such a skill as a skill: its directory, nothing above it. The
servers and hooks run from the plugin's own root, so a copy of the skill alone
cannot run them, and registering them with a host from boost's store would
launch commands that point at files that are not there. So boost names them at
install and registers none of them.
"""
from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from . import output

#: The manifest at a plugin root, and the two configs the install note reads.
MANIFEST = "plugin.json"
MCP_CONFIG = "mcp.json"
HOOKS_CONFIG = "hooks.json"

#: What a tap's sparse cone must check out for :func:`read` to see a plugin
#: (``gitutil.SPARSE_PATTERNS`` repeats these as bare names, so they match at
#: any depth; ``tests/unit/test_gitutil_sparse.py`` pins the two together).
FILES = (MANIFEST, MCP_CONFIG, HOOKS_CONFIG)

#: Every Agent Plugins manifest schema starts here and ends in
#: ``/plugin.schema.json``; the version between them is not checked, since
#: the note only reports and 1.0.0 plugins declare MCP servers too.
SCHEMA_BASE = "https://agent-plugins.org/schemas/"
MANIFEST_SCHEMA = "/plugin.schema.json"

#: The directory a plugin's skills sit in, one level each.
SKILLS_DIR = "skills"

#: Server names the note spells out before it counts the rest.
NAMES_SHOWN = 5

#: A config larger than this is not read. The three are a few hundred bytes
#: in practice; a tap's file is not a reason to load megabytes at install.
MAX_BYTES = 1 << 20

#: Seconds the store gives git to read one of the three from a clone's
#: object store (:func:`read`'s ``blob``). On a blobless clone that read is a
#: fetch, and it runs after an install that has already succeeded, so a
#: stalled remote must not hold that install for git's own 300 s.
READ_TIMEOUT = 30


@dataclass(frozen=True)
class Declared:
    """What one plugin declares that a skill install does not carry."""
    plugin: str                 # the manifest's ``name``
    root: str                   # repo-relative POSIX path, ``.`` for the root
    servers: tuple[str, ...]    # ``mcp.json`` server names, in file order
    hooks: int                  # ``hooks.json`` handlers, over every event
    source: str                 # the tap holding the plugin, by name


def root_of(rel_dir: str) -> str | None:
    """The plugin root a skill at ``rel_dir`` would belong to, or None.

    A plugin's skills are the immediate children of its ``skills/`` (the spec
    forbids searching deeper), so the skill's parent must be named exactly
    ``skills`` and the root is the directory above that: ``.`` for
    ``skills/x``, ``plugins/p`` for ``plugins/p/skills/x``. Read from the
    catalog's ``rel_dir``, never from the filesystem: an installed copy's
    parent is ``~/.agents/skills``, and a tap whose clone directory happened
    to be called ``skills`` would make the repos dir look like a plugin.
    """
    parts = PurePosixPath(rel_dir.strip("/") or ".").parts
    if len(parts) < 2 or parts[-2] != SKILLS_DIR or ".." in parts:
        return None
    return PurePosixPath(*parts[:-2]).as_posix()


def is_manifest(doc: object) -> bool:
    """True for an Agent Plugins ``plugin.json``: an object whose ``$schema``
    is one of agent-plugins.org's manifest schemas, with a ``name``.

    A manifest without a usable ``name`` is one a client must reject whole
    (spec section 5.3), so it declares nothing anyone would wire.
    """
    if not isinstance(doc, dict):
        return False
    schema, name = doc.get("$schema"), doc.get("name")
    return (isinstance(schema, str) and schema.startswith(SCHEMA_BASE)
            and schema.endswith(MANIFEST_SCHEMA)
            and isinstance(name, str) and bool(name))


def server_names(doc: object) -> tuple[str, ...]:
    """``mcp.json``'s server names in file order; none for anything that is
    not ``{"mcpServers": {name: {...}}}``. A remote server counts: it is
    still one boost did not register."""
    servers = doc.get("mcpServers") if isinstance(doc, dict) else None
    if not isinstance(servers, dict):
        return ()
    return tuple(str(k) for k, v in servers.items()
                 if k and isinstance(v, dict))


def hook_count(doc: object) -> int:
    """``hooks.json``'s handlers, summed over its events: what a host would
    run, which is what the note warns about, rather than how many events."""
    hooks = doc.get("hooks") if isinstance(doc, dict) else None
    if not isinstance(hooks, dict):
        return 0
    return sum(1 for handlers in hooks.values() if isinstance(handlers, list)
               for handler in handlers if isinstance(handler, dict))


def _parse(data: bytes | None) -> object:
    """:func:`_load`'s answer for bytes read from git rather than the disk:
    None for no bytes or more than :data:`MAX_BYTES`. Bytes that are not
    UTF-8 or not JSON, or nested deeper than the decoder recurses, raise
    what :func:`_load` turns into None. A blob is not a path, so there is no
    link to follow and no FIFO to open."""
    if data is None or len(data) > MAX_BYTES:
        return None
    return json.loads(data.decode("utf-8-sig"))


def _load(repo: Path, path: Path, rel: str,
          blob: Callable[[str], bytes | None] | None) -> object:
    """The JSON at ``path``, or None: absent, not a regular file, leading out
    of ``repo``, larger than :data:`MAX_BYTES`, unreadable, not JSON, or
    nested deeper than the decoder recurses.

    Nothing at all at ``path`` (not even a dangling link) and a ``blob``
    given: the file is ``blob(rel)``, ``rel`` being its repo-relative POSIX
    path, through :func:`_parse`. Anything on disk is the clone's answer,
    and a file refused there is not asked of git.

    Never raises over a file's content, from the disk or from ``blob``:
    this one ``except`` is the only place either is caught. What ``blob``
    raises beyond OSError (a BoostError when there is no git) reaches the
    caller, which says no note. The note is a report on an install that
    has already succeeded, and a tap's broken file is not a reason to fail
    it. The depth is the one way out that is neither OSError nor
    ValueError: 100 KB of ``[`` raises RecursionError, and that exited an
    install that had already written its lock row with status 70.
    """
    try:
        if blob is not None and not os.path.lexists(path):
            return _parse(blob(rel))
        real = Path(os.path.realpath(path))
        if not real.is_relative_to(os.path.realpath(repo)):
            return None
        if not real.is_file() or real.stat().st_size > MAX_BYTES:
            return None
        with real.open(encoding="utf-8-sig") as fh:
            return json.load(fh)
    except (OSError, ValueError, RecursionError):
        return None


def read(repo: Path, root: str, source: str,
         blob: Callable[[str], bytes | None] | None = None
         ) -> Declared | None:
    """What the plugin at ``root`` inside the clone ``repo`` declares, or
    None when ``root`` holds no Agent Plugins manifest.

    Each config is read on its own: a broken ``mcp.json`` does not hide the
    hooks, as a client disables one component and loads the rest.

    ``blob`` reads a file the working tree does not hold, by its
    repo-relative POSIX path: a clone made before the cone held the three
    names has none of them on disk (``gitutil.cone_patterns``). The two
    configs are asked for only once the manifest is an Agent Plugins one,
    so another tool's ``plugin.json`` costs one read.
    """
    base = Path(repo) / root

    def load(name: str) -> object:
        return _load(repo, base / name,
                     PurePosixPath(root, name).as_posix(), blob)
    manifest = load(MANIFEST)
    if not isinstance(manifest, dict) or not is_manifest(manifest):
        return None
    return Declared(plugin=manifest["name"], root=root,
                    servers=server_names(load(MCP_CONFIG)),
                    hooks=hook_count(load(HOOKS_CONFIG)),
                    source=source)


def _plural(n: int, noun: str) -> str:
    return "%d %s%s" % (n, noun, "" if n == 1 else "s")


def note_lines(skill: str, found: Declared | None) -> list[str]:
    """The install note: what the plugin declares, that boost registered
    none of it, and how it does get wired. Empty when there is nothing to
    say, so an install of any other skill reads exactly as it did.

    Wiring them is worded as the user's call, as a skill's own servers are
    (``boost_install`` is read by an agent): installing a plugin registers
    its commands with a host. No host command is printed: boost has verified
    no host's way of installing a plugin, and a guessed one is worse than
    none. Every name is tap text, so it is made plain.

    The tap is named by its name (``found.source``), as every other surface
    names one: its recorded URL is the spec as typed, and a private tap's
    carries its credential (``registry.parse_spec`` keeps the userinfo).
    """
    if found is None or not (found.servers or found.hooks):
        return []
    parts = []
    if found.servers:
        names = [output.plain(n) for n in found.servers[:NAMES_SHOWN]]
        more = len(found.servers) - NAMES_SHOWN
        if more > 0:
            names.append("+%d more" % more)
        parts.append("%s (%s)" % (_plural(len(found.servers), "MCP server"),
                                  ", ".join(names)))
    if found.hooks:
        parts.append(_plural(found.hooks, "hook"))
    one = len(found.servers) + found.hooks == 1
    them, they = ("it", "it runs") if one else ("them", "they run")
    where = "tap %s" % output.plain(found.source)
    if found.root != ".":
        where = "%s in %s" % (output.plain(found.root), where)
    return ["%s: its Agent Plugins plugin %s declares %s; boost installed the "
            "skill alone and did not register %s"
            % (skill, output.plain(found.plugin), " and ".join(parts), them),
            "wiring %s is the user's call: a host that loads Agent Plugins "
            "does it when the whole plugin (%s) is installed there, since %s "
            "from the plugin's root, not from this copy of the skill"
            % (them, where, they)]
