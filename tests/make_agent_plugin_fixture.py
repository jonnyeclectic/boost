#!/usr/bin/env python3
# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Build a git repo laid out as Agent Plugins packages, for the install-note tests.

Usage:  python3 tests/make_agent_plugin_fixture.py dest_dir

A root 1.1.0 plugin (two MCP servers, three hooks), a nested 1.0.0 plugin
(one server), a plugin declaring nothing, and a plain skill. Run as a script,
as ``tests/make_fixture.py`` is, by ``tests/unit/test_store_agentplugin.py``
and ``tests/functional/test_agent_plugin_install.py``.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCHEMA = "https://agent-plugins.org/schemas/%s/%s.schema.json"


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _skill(root, name):
    _write(root / "skills" / name / "SKILL.md",
           "---\nname: %s\ndescription: %s is a skill shipped for this test\n"
           "---\n\n# %s\n\nBody.\n" % (name, name, name))


def plugin_tap_repo(dest):
    """A root 1.1.0 plugin (two servers, three hooks), a nested 1.0.0 plugin
    (one server), a plugin declaring nothing, and a plain skill."""
    _write(dest / "plugin.json", json.dumps(
        {"$schema": SCHEMA % ("1.1.0", "plugin"), "name": "demo-plugin"}))
    _write(dest / "mcp.json", json.dumps(
        {"$schema": SCHEMA % ("1.1.0", "mcp"), "mcpServers": {
            "validator": {"type": "stdio", "command": "./bin/validator",
                          "args": ["--root", "${PLUGIN_ROOT}"]},
            "deploy-api": {"type": "streamable-http",
                           "url": "https://deploy.example.com/mcp"}}}))
    _write(dest / "hooks.json", json.dumps(
        {"$schema": SCHEMA % ("1.1.0", "hooks"), "hooks": {
            "SessionStart": [{"command": "./hooks/start"}],
            "PreToolUse": [{"command": "./hooks/a"},
                           {"command": "./hooks/b"}]}}))
    _write(dest / "bin" / "validator", "#!/bin/sh\n")
    _skill(dest, "demo-skill")
    nested = dest / "plugins" / "nested"
    _write(nested / "plugin.json", json.dumps(
        {"$schema": SCHEMA % ("1.0.0", "plugin"), "name": "nested-plugin"}))
    _write(nested / "mcp.json", json.dumps(
        {"$schema": SCHEMA % ("1.0.0", "mcp"),
         "mcpServers": {"lookup": {"type": "stdio",
                                   "command": "lookup-server"}}}))
    _skill(nested, "nested-skill")
    quiet = dest / "plugins" / "quiet"
    _write(quiet / "plugin.json", json.dumps(
        {"$schema": SCHEMA % ("1.1.0", "plugin"), "name": "quiet-plugin"}))
    _skill(quiet, "quiet-skill")
    _skill(dest / "other", "plain-skill")
    for argv in (["init", "-q", "-b", "main"], ["add", "-A"],
                 ["-c", "user.email=t@t", "-c", "user.name=t", "commit",
                  "-qm", "plugin tap"]):
        subprocess.run(["git", *argv], cwd=dest, check=True,
                       capture_output=True)
    return dest


if __name__ == "__main__":
    plugin_tap_repo(Path(sys.argv[1]))
