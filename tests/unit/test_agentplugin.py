# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: what an Agent Plugins skill's plugin declares beside it.

A skill under ``<plugin>/skills/<name>/`` installs as a skill, and its
plugin's ``mcp.json`` servers and ``hooks.json`` handlers do not come with
it: they run from the plugin root. :mod:`boost_cli.core.agentplugin` finds
that root, reads what it declares, and words the install note. Every branch
here decides whether the note is said at all, so each is pinned both ways.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from boost_cli.core import agentplugin
from boost_cli.core.agentplugin import Declared

SCHEMA = "https://agent-plugins.org/schemas/1.1.0/%s.schema.json"


def _plugin(root, *, manifest=None, mcp=None, hooks=None):
    root.mkdir(parents=True, exist_ok=True)
    if manifest is None:
        manifest = {"$schema": SCHEMA % "plugin", "name": "demo-plugin"}
    for name, doc in (("plugin.json", manifest), ("mcp.json", mcp),
                      ("hooks.json", hooks)):
        if doc is not None:
            text = doc if isinstance(doc, str) else json.dumps(doc)
            (root / name).write_text(text, encoding="utf-8")
    return root


def _mcp(*names):
    return {"$schema": SCHEMA % "mcp",
            "mcpServers": {n: {"type": "stdio", "command": "./bin/" + n}
                           for n in names}}


class TestRootOf:
    @pytest.mark.parametrize(("rel_dir", "root"), [
        ("skills/demo", "."),
        ("plugins/nested/skills/demo", "plugins/nested"),
        ("a/skills/demo/", "a"),
        ("/skills/demo", "."),
    ])
    def test_the_plugin_root_is_two_levels_above_the_skill(self, rel_dir,
                                                           root):
        assert agentplugin.root_of(rel_dir) == root

    @pytest.mark.parametrize("rel_dir", [
        ".", "", "demo", "skills", "tools/demo", "skills/demo/deeper",
        "skill/demo", "Skills/demo", "../skills/demo", "a/../skills/demo",
    ])
    def test_a_skill_not_directly_under_skills_has_no_plugin_root(
            self, rel_dir):
        assert agentplugin.root_of(rel_dir) is None


class TestIsManifest:
    @pytest.mark.parametrize("schema", [
        SCHEMA % "plugin",
        "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
    ])
    def test_an_agent_plugins_schema_with_a_name(self, schema):
        assert agentplugin.is_manifest({"$schema": schema, "name": "p"}) \
            is True

    @pytest.mark.parametrize("doc", [
        None, [], "plugin", {},
        {"name": "p"},
        {"$schema": 1, "name": "p"},
        {"$schema": "https://example.com/schemas/1.1.0/plugin.schema.json",
         "name": "p"},
        {"$schema": SCHEMA % "mcp", "name": "p"},
        {"$schema": "http://agent-plugins.org/schemas/1.1.0/"
                    "plugin.schema.json", "name": "p"},
        {"$schema": SCHEMA % "plugin"},
        {"$schema": SCHEMA % "plugin", "name": ""},
        {"$schema": SCHEMA % "plugin", "name": 7},
    ])
    def test_anything_else_is_not_one(self, doc):
        assert agentplugin.is_manifest(doc) is False


class TestServerNames:
    def test_in_file_order(self):
        assert agentplugin.server_names(_mcp("zeta", "alpha")) == (
            "zeta", "alpha")

    def test_a_remote_server_is_named_too(self):
        doc = {"mcpServers": {"api": {"type": "streamable-http",
                                      "url": "https://x.example/mcp"}}}
        assert agentplugin.server_names(doc) == ("api",)

    def test_an_entry_that_is_not_an_object_is_skipped(self):
        doc = {"mcpServers": {"ok": {}, "bad": "cmd", "": {}, "n": None}}
        assert agentplugin.server_names(doc) == ("ok",)

    @pytest.mark.parametrize("doc", [None, [], "x", {}, {"mcpServers": []},
                                     {"mcpServers": "a"}, {"servers": {"a": {}}}])
    def test_no_servers_object_names_none(self, doc):
        assert agentplugin.server_names(doc) == ()


class TestHookCount:
    def test_handlers_are_counted_across_events(self):
        doc = {"hooks": {"SessionStart": [{"command": "./a"}],
                         "PreToolUse": [{"command": "./b"},
                                        {"command": "./c"}]}}
        assert agentplugin.hook_count(doc) == 3

    def test_a_handler_that_is_not_an_object_is_not_counted(self):
        doc = {"hooks": {"Stop": [{"command": "./a"}, "./b", None],
                         "Bad": "./c", "Null": None, "Empty": []}}
        assert agentplugin.hook_count(doc) == 1

    @pytest.mark.parametrize("doc", [None, [], {}, {"hooks": []},
                                     {"hooks": "x"}])
    def test_no_hooks_object_counts_none(self, doc):
        assert agentplugin.hook_count(doc) == 0


class TestRead:
    def test_a_root_plugin(self, tmp_path):
        _plugin(tmp_path, mcp=_mcp("validator", "deploy-api"), hooks={
            "$schema": SCHEMA % "hooks",
            "hooks": {"SessionStart": [{"command": "./h"}],
                      "Stop": [{"command": "./i"}, {"command": "./j"}]}})
        assert agentplugin.read(tmp_path, ".", "https://x.example/r") == \
            Declared(plugin="demo-plugin", root=".",
                     servers=("validator", "deploy-api"), hooks=3,
                     source="https://x.example/r")

    def test_a_nested_plugin_is_read_at_its_own_root(self, tmp_path):
        _plugin(tmp_path, mcp=_mcp("top"))
        _plugin(tmp_path / "plugins" / "n",
                manifest={"$schema": SCHEMA % "plugin", "name": "n"},
                mcp=_mcp("inner"))
        found = agentplugin.read(tmp_path, "plugins/n", "src")
        assert (found.plugin, found.root, found.servers, found.hooks) == (
            "n", "plugins/n", ("inner",), 0)

    def test_no_manifest_is_no_plugin(self, tmp_path):
        (tmp_path / "mcp.json").write_text(json.dumps(_mcp("a")),
                                           encoding="utf-8")
        assert agentplugin.read(tmp_path, ".", "src") is None

    def test_another_tools_manifest_is_no_plugin(self, tmp_path):
        _plugin(tmp_path, manifest={"name": "claude-style"}, mcp=_mcp("a"))
        assert agentplugin.read(tmp_path, ".", "src") is None

    def test_an_unparseable_manifest_is_no_plugin(self, tmp_path):
        _plugin(tmp_path, manifest="{not json", mcp=_mcp("a"))
        assert agentplugin.read(tmp_path, ".", "src") is None

    def test_a_bad_mcp_json_still_counts_the_hooks(self, tmp_path):
        _plugin(tmp_path, mcp="{nope", hooks={"hooks": {"Stop": [{}]}})
        found = agentplugin.read(tmp_path, ".", "src")
        assert (found.servers, found.hooks) == ((), 1)

    def test_a_bad_hooks_json_still_names_the_servers(self, tmp_path):
        _plugin(tmp_path, mcp=_mcp("a"), hooks="[1, 2")
        found = agentplugin.read(tmp_path, ".", "src")
        assert (found.servers, found.hooks) == (("a",), 0)

    # Nested deeper than the decoder's recursion limit, and 100 KB: far under
    # MAX_BYTES, so only the parse can refuse it. json raises RecursionError
    # here, which is neither OSError nor ValueError, and it escaped `read`
    # after the install it reports on had already succeeded.
    DEEP = "[" * 100_000

    def test_a_deeply_nested_manifest_is_no_plugin(self, tmp_path):
        _plugin(tmp_path, manifest=self.DEEP, mcp=_mcp("a"),
                hooks={"hooks": {"Stop": [{}]}})
        assert agentplugin.read(tmp_path, ".", "src") is None

    def test_a_deeply_nested_mcp_json_still_counts_the_hooks(self, tmp_path):
        _plugin(tmp_path, mcp=self.DEEP, hooks={"hooks": {"Stop": [{}]}})
        assert agentplugin.read(tmp_path, ".", "src") == Declared(
            plugin="demo-plugin", root=".", servers=(), hooks=1,
            source="src")

    def test_a_deeply_nested_hooks_json_still_names_the_servers(
            self, tmp_path):
        _plugin(tmp_path, mcp=_mcp("a"), hooks=self.DEEP)
        assert agentplugin.read(tmp_path, ".", "src") == Declared(
            plugin="demo-plugin", root=".", servers=("a",), hooks=0,
            source="src")

    def test_a_byte_order_mark_is_not_corruption(self, tmp_path):
        _plugin(tmp_path)
        (tmp_path / "mcp.json").write_text(
            "﻿" + json.dumps(_mcp("a")), encoding="utf-8")
        assert agentplugin.read(tmp_path, ".", "src").servers == ("a",)

    def test_a_directory_where_a_config_goes_is_skipped(self, tmp_path):
        _plugin(tmp_path, hooks={"hooks": {"Stop": [{}]}})
        (tmp_path / "mcp.json").mkdir()
        found = agentplugin.read(tmp_path, ".", "src")
        assert (found.servers, found.hooks) == ((), 1)

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
    def test_a_config_that_is_no_regular_file_is_never_opened(
            self, tmp_path, monkeypatch):
        """Opening a FIFO blocks until something writes to it, so an install
        whose plugin dir held one would hang rather than fail. The open is
        made to fail loudly here, so a regression fails instead of hanging."""
        _plugin(tmp_path, hooks={"hooks": {"Stop": [{}]}})
        os.mkfifo(tmp_path / "mcp.json")
        real_open = Path.open

        def guarded(self, *a, **k):
            if self.name == "mcp.json":
                raise AssertionError("opened a FIFO")
            return real_open(self, *a, **k)
        monkeypatch.setattr(Path, "open", guarded)
        found = agentplugin.read(tmp_path, ".", "src")
        assert (found.servers, found.hooks) == ((), 1)

    def test_an_oversized_config_is_not_read(self, tmp_path, monkeypatch):
        _plugin(tmp_path, mcp=_mcp("a"))
        size = (tmp_path / "mcp.json").stat().st_size
        monkeypatch.setattr(agentplugin, "MAX_BYTES", size)
        assert agentplugin.read(tmp_path, ".", "src").servers == ("a",)
        monkeypatch.setattr(agentplugin, "MAX_BYTES", size - 1)
        assert agentplugin.read(tmp_path, ".", "src").servers == ()

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
    def test_a_link_out_of_the_tap_is_not_followed(self, tmp_path):
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "mcp.json").write_text(json.dumps(_mcp("leak")),
                                          encoding="utf-8")
        tap = _plugin(tmp_path / "tap")
        (tap / "mcp.json").symlink_to(outside / "mcp.json")
        assert agentplugin.read(tap, ".", "src").servers == ()

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
    def test_a_link_inside_the_tap_is_read(self, tmp_path):
        tap = _plugin(tmp_path / "tap")
        (tap / "shared").mkdir()
        (tap / "shared" / "mcp.json").write_text(json.dumps(_mcp("ok")),
                                                 encoding="utf-8")
        (tap / "mcp.json").symlink_to(tap / "shared" / "mcp.json")
        assert agentplugin.read(tap, ".", "src").servers == ("ok",)


def _found(servers=(), hooks=0, root=".", plugin="demo-plugin",
           source="https://github.com/o/r"):
    return Declared(plugin=plugin, root=root, servers=tuple(servers),
                    hooks=hooks, source=source)


class TestNoteLines:
    def test_servers_and_hooks(self):
        assert agentplugin.note_lines(
            "demo-skill", _found(("validator", "deploy-api"), 3)) == [
            "demo-skill: its Agent Plugins plugin demo-plugin declares 2 MCP "
            "servers (validator, deploy-api) and 3 hooks; boost installed "
            "the skill alone and did not register them",
            "wiring them is the user's call: a host that loads Agent Plugins "
            "does it when the whole plugin (https://github.com/o/r) is "
            "installed there, since they run from the plugin's root, not "
            "from this copy of the skill"]

    def test_one_server_alone_is_it(self):
        lines = agentplugin.note_lines(
            "s", _found(("lookup",), 0, root="plugins/nested"))
        assert lines == [
            "s: its Agent Plugins plugin demo-plugin declares 1 MCP server "
            "(lookup); boost installed the skill alone and did not "
            "register it",
            "wiring it is the user's call: a host that loads Agent Plugins "
            "does it when the whole plugin (plugins/nested in "
            "https://github.com/o/r) is installed there, since it runs from "
            "the plugin's root, not from this copy of the skill"]

    def test_hooks_alone(self):
        assert agentplugin.note_lines("s", _found((), 1))[0] == (
            "s: its Agent Plugins plugin demo-plugin declares 1 hook; boost "
            "installed the skill alone and did not register it")
        assert agentplugin.note_lines("s", _found((), 2))[0].endswith(
            "declares 2 hooks; boost installed the skill alone and did not "
            "register them")

    def test_one_server_and_one_hook_are_them(self):
        assert agentplugin.note_lines("s", _found(("a",), 1))[0].endswith(
            "1 MCP server (a) and 1 hook; boost installed the skill alone "
            "and did not register them")

    def test_a_plugin_that_declares_nothing_says_nothing(self):
        assert agentplugin.note_lines("s", _found((), 0)) == []

    def test_no_plugin_says_nothing(self):
        assert agentplugin.note_lines("s", None) == []

    def test_a_long_server_list_is_cut(self):
        names = ["s%d" % i for i in range(agentplugin.NAMES_SHOWN + 2)]
        line = agentplugin.note_lines("k", _found(names))[0]
        shown = ", ".join(names[:agentplugin.NAMES_SHOWN])
        assert "7 MCP servers (%s, +2 more)" % shown in line
        exactly = names[:agentplugin.NAMES_SHOWN]
        assert "(%s)" % ", ".join(exactly) in agentplugin.note_lines(
            "k", _found(exactly))[0]

    def test_tap_text_is_made_plain(self):
        found = _found(("ev\x1b[31mil",), 0, plugin="p\x1b]0;x\x07",
                       source="src\x1b[2J")
        text = "\n".join(agentplugin.note_lines("k", found))
        assert "\x1b" not in text and "\x07" not in text
        assert "ev[31mil" in text and "src[2J" in text
