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

#: The manifest at a plugin root, and the two configs the install note reads.
MANIFEST = "plugin.json"
MCP_CONFIG = "mcp.json"
HOOKS_CONFIG = "hooks.json"

#: What a tap's sparse cone must check out for :func:`read` to see a plugin
#: (``gitutil.SPARSE_PATTERNS`` repeats these as bare names, so they match at
#: any depth; ``tests/unit/test_gitutil_sparse.py`` pins the two together).
FILES = (MANIFEST, MCP_CONFIG, HOOKS_CONFIG)
