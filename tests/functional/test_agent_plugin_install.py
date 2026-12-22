# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Installing a skill that ships inside an Agent Plugins package.

An Agent Plugins plugin (agent-plugins.org, 1.1.0) puts ``plugin.json``,
``mcp.json`` and ``hooks.json`` at its root and its skills under ``skills/``.
boost installs such a skill as a skill, and the plugin's servers and hooks
never came with it -- the install said "copied, linked, lock updated" and not
a word more, so an agent reported success over a skill whose server was
never wired. Both install surfaces now name what the plugin declares and say
boost registered none of it; any other skill's install reads as it did.
"""
from __future__ import annotations

import json
import subprocess

import pytest

from boost_cli.commands import configuration
from boost_cli.core import gitutil, mcp, paths, registry, store

SCHEMA = "https://agent-plugins.org/schemas/%s/%s.schema.json"


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _skill(root, name):
    _write(root / "skills" / name / "SKILL.md",
           "---\nname: %s\ndescription: %s is a skill shipped for this test\n"
           "---\n\n# %s\n\nBody.\n" % (name, name, name))


def _plugin_tap(dest):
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


@pytest.fixture()
def plugin_tap(boost, sandbox, tmp_path):
    src = _plugin_tap(tmp_path / "plugin-tap")
    boost("tap", src)
    return registry.get("plugin-tap")


def _flat(text):
    """The output with wrapping undone: the CLI folds to the pane."""
    return " ".join(text.split())


def _demo_lines(tap):
    return [
        "demo-skill: its Agent Plugins plugin demo-plugin declares 2 MCP "
        "servers (validator, deploy-api) and 3 hooks; boost installed the "
        "skill alone and did not register them",
        "to wire them, install the whole plugin (%s) in a host that loads "
        "Agent Plugins: they run from the plugin's root, not from this copy "
        "of the skill" % tap.url]


def _call(tool, **args):
    resp = mcp.handle_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": tool, "arguments": args}},
        version="test", registry=configuration.REGISTRY)
    res = resp["result"]
    return res["content"][0]["text"], res.get("isError", False)


class TestTheCliNamesWhatThePluginDeclares:
    def test_servers_and_hooks_are_named_and_not_registered(self, boost,
                                                            plugin_tap):
        res = boost("install", "demo-skill")
        flat = _flat(res.out)
        first, second = _demo_lines(plugin_tap)
        assert "! " + first in flat
        assert second in flat
        # Report only: no offer, no registration, nothing in a host config.
        assert "needs" not in flat and "mcp add" not in flat
        assert not (paths.home() / ".claude.json").exists()

    def test_the_note_comes_once_per_install(self, boost, plugin_tap):
        res = boost("install", "demo-skill")
        assert _flat(res.out).count("its Agent Plugins plugin") == 1

    def test_a_nested_plugin_names_its_own_root(self, boost, plugin_tap):
        flat = _flat(boost("install", "nested-skill").out)
        assert ("nested-skill: its Agent Plugins plugin nested-plugin "
                "declares 1 MCP server (lookup); boost installed the skill "
                "alone and did not register it") in flat
        assert ("install the whole plugin (plugins/nested in %s)"
                % plugin_tap.url) in flat

    def test_a_project_install_says_it_and_writes_no_mcp_json(
            self, boost, plugin_tap, tmp_path, monkeypatch):
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        flat = _flat(boost("install", "demo-skill", "--local").out)
        first, second = _demo_lines(plugin_tap)
        assert first in flat and second in flat
        assert not (repo / ".mcp.json").exists()


class TestTheToolReplySaysTheSame:
    def test_boost_install_carries_the_same_lines(self, plugin_tap):
        text, is_err = _call("boost_install", name="demo-skill")
        assert is_err is False
        lines = text.splitlines()
        first, second = _demo_lines(plugin_tap)
        at = lines.index(first)
        assert lines[at + 1] == second
        assert "needs MCP server" not in text
        assert not (paths.home() / ".claude.json").exists()

    def test_a_project_install_reply_too(self, plugin_tap, tmp_path,
                                         monkeypatch):
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        text, _ = _call("boost_install", name="demo-skill", scope="project")
        assert _demo_lines(plugin_tap)[0] in text.splitlines()
        assert not (repo / ".mcp.json").exists()


class TestEveryOtherSkillReadsAsItDid:
    """The note is the only change, and only for a plugin that declares
    something: an install that has none prints byte for byte what it did."""

    @pytest.mark.parametrize("name", ["plain-skill", "quiet-skill"])
    def test_the_cli_output_is_byte_identical(self, boost, plugin_tap,
                                              monkeypatch, name):
        with monkeypatch.context() as m:
            m.setattr(store, "plugin_declared", lambda entry: None)
            before = boost("install", name)
        boost("uninstall", name)
        after = boost("install", name)
        assert (after.out, after.err) == (before.out, before.err)
        assert "Agent Plugins" not in after.out

    @pytest.mark.parametrize("name", ["plain-skill", "quiet-skill"])
    def test_the_tool_reply_is_byte_identical(self, boost, plugin_tap,
                                              monkeypatch, name):
        with monkeypatch.context() as m:
            m.setattr(store, "plugin_declared", lambda entry: None)
            before = _call("boost_install", name=name)
        boost("uninstall", name)
        assert _call("boost_install", name=name) == before

    def test_the_result_carries_no_plugin(self, plugin_tap):
        from boost_cli.core import catalog
        res = store.install(catalog.resolve_one("plain-skill"))
        assert res.plugin is None
        assert store.plugin_lines(res) == []


class TestAnOlderCloneGetsTheFiles:
    """A tap cloned before the cone held the Agent Plugins files has none of
    them on disk. The install tops its cone up with `sparse-checkout add`,
    so the note is said there too and nothing already fetched is lost."""

    old_cone = ("*.md", "*.mdc", ".cursorrules", ".windsurfrules",
                ".clinerules", "/.boost/*")

    def test_the_install_fetches_them_and_says_the_note(self, boost,
                                                        plugin_tap):
        clone = plugin_tap.path
        gitutil.set_sparse_cone(clone, self.old_cone)
        gitutil.materialize(clone, "other/skills/plain-skill")
        assert not (clone / "plugin.json").exists()

        flat = _flat(boost("install", "demo-skill").out)

        assert _demo_lines(plugin_tap)[0] in flat
        for name in ("plugin.json", "mcp.json", "hooks.json"):
            assert (clone / name).is_file()
        cone = gitutil._sparse_list(clone)
        assert {"/other/skills/plain-skill/*", *self.old_cone} <= cone

    def test_a_failed_top_up_still_reads_what_is_on_disk(self, boost,
                                                         plugin_tap,
                                                         monkeypatch):
        from boost_cli.errors import BoostError

        def offline(repo):
            raise BoostError("could not fetch plugin.json from the tap")
        monkeypatch.setattr(gitutil, "complete_cone", offline)

        flat = _flat(boost("install", "demo-skill").out)

        assert _demo_lines(plugin_tap)[0] in flat

    def test_a_failed_top_up_leaves_the_install_alone(self, boost,
                                                      plugin_tap,
                                                      monkeypatch):
        from boost_cli.errors import BoostError

        def offline(repo):
            raise BoostError("could not fetch plugin.json from the tap")
        monkeypatch.setattr(gitutil, "complete_cone", offline)
        gitutil.set_sparse_cone(plugin_tap.path, self.old_cone)

        res = boost("install", "demo-skill")

        assert "Agent Plugins" not in res.out
        assert (paths.store_dir() / "demo-skill" / "SKILL.md").is_file()

    def test_an_unreadable_plugin_leaves_the_install_alone(self, boost,
                                                           plugin_tap,
                                                           monkeypatch):
        from boost_cli.core import agentplugin

        def unreadable(repo, root, source):
            raise OSError("permission denied")
        monkeypatch.setattr(agentplugin, "read", unreadable)

        res = boost("install", "demo-skill")

        assert "Agent Plugins" not in res.out
        assert (paths.store_dir() / "demo-skill" / "SKILL.md").is_file()


class TestARefreshDoesNotLookItUp:
    """`boost update` and `boost reinstall` go through `install` and never
    print the note, so they must not pay for it either: on a clone made
    before the cone held the plugin files, the lookup is a fetch."""

    @pytest.mark.parametrize("via", ["update", "reinstall"])
    @pytest.mark.parametrize("scope", ["user", "project"])
    def test_no_lookup_on_a_refresh(self, boost, plugin_tap, monkeypatch,
                                    tmp_path, via, scope):
        from boost_cli.core import catalog
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        entry = catalog.resolve_one("demo-skill")
        assert store.install(entry, scope=scope).plugin is not None

        def looked(entry):
            raise AssertionError("a refresh looked the plugin up")
        monkeypatch.setattr(store, "plugin_declared", looked)
        res = store.install(entry, force=True, scope=scope, via=via)
        assert res.plugin is None


class TestPluginDeclared:
    def test_an_unknown_tap_is_no_plugin(self, sandbox):
        assert store.plugin_declared(
            {"tap": "no-such-tap", "rel_dir": "skills/x"}) is None

    def test_a_skill_outside_a_skills_dir_is_not_looked_up(self, plugin_tap,
                                                           monkeypatch):
        def looked(*a):
            raise AssertionError("read a plugin for a skill with no root")
        monkeypatch.setattr(gitutil, "complete_cone", looked)
        assert store.plugin_declared(
            {"tap": plugin_tap.name, "rel_dir": "plugins/x"}) is None

    def test_an_entry_with_no_tap_is_no_plugin(self):
        assert store.plugin_declared({"rel_dir": "skills/x"}) is None

    def test_it_reads_at_the_root_the_rel_dir_names(self, plugin_tap):
        found = store.plugin_declared(
            {"tap": plugin_tap.name, "rel_dir": "plugins/nested/skills/x"})
        assert (found.plugin, found.root, found.servers, found.source) == (
            "nested-plugin", "plugins/nested", ("lookup",), plugin_tap.url)
