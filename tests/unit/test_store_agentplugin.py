# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: ``store`` finds a tap skill's Agent Plugins plugin at install.

:func:`store.plugin_declared` resolves the plugin root from the catalog's
``rel_dir`` and reads the root: from disk, or for a file an older clone's
cone left out, from the clone's HEAD in git's object store. ``install``
reads none of it: it keeps the entry on ``InstallResult.plugin_entry``, and
:func:`store.plugin_lines` looks the plugin up when a report is about to say
it, so a caller that prints no note never pays for the lookup. It is
best-effort, and a refresh (``update``, ``reinstall``) keeps no entry because
its report never says it.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from boost_cli.core import agentplugin, catalog, gitutil, journal, registry, store
from boost_cli.core.agentplugin import Declared
from boost_cli.errors import BoostError


def plugin_tap_repo(dest):
    """``tests/make_agent_plugin_fixture.py``'s repo at ``dest``."""
    subprocess.run([sys.executable,
                    str(Path(__file__).resolve().parents[1]
                        / "make_agent_plugin_fixture.py"), str(dest)],
                   check=True, capture_output=True)
    return dest


@pytest.fixture()
def plugin_tap(boost, sandbox, tmp_path):
    boost("tap", plugin_tap_repo(tmp_path / "plugin-tap"))
    return registry.get("plugin-tap")


@pytest.fixture()
def project(tmp_path, monkeypatch):
    repo = tmp_path / "proj"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.chdir(repo)
    return repo


def _demo(tap):
    return Declared(plugin="demo-plugin", root=".",
                    servers=("validator", "deploy-api"), hooks=3,
                    source=tap.name)


class TestInstallCarriesThePlugin:
    @pytest.mark.parametrize("scope", ["user", "project"])
    def test_a_plugin_skill(self, plugin_tap, project, scope):
        res = store.install(catalog.resolve_one("demo-skill"), scope=scope)
        assert store.plugin_lines(res) == agentplugin.note_lines(
            "demo-skill", _demo(plugin_tap))
        # Never offered or recorded as the skill's own servers.
        assert res.mcp_servers == []
        assert not (project / ".mcp.json").exists()

    @pytest.mark.parametrize("scope", ["user", "project"])
    @pytest.mark.parametrize("name", ["plain-skill", "quiet-skill"])
    def test_any_other_skill_says_nothing(self, plugin_tap, project, scope,
                                          name):
        res = store.install(catalog.resolve_one(name), scope=scope)
        assert store.plugin_lines(res) == []

    def test_a_plugin_that_declares_nothing_is_still_found(self, plugin_tap):
        res = store.install(catalog.resolve_one("quiet-skill"))
        assert store.plugin_declared(res.plugin_entry) == Declared(
            plugin="quiet-plugin", root="plugins/quiet", servers=(), hooks=0,
            source=plugin_tap.name)

    def test_a_result_without_the_field_says_nothing(self):
        class Bare:
            name = "x"
        assert store.plugin_lines(Bare()) == []

    @pytest.mark.parametrize("scope", ["user", "project"])
    def test_install_never_looks_it_up_the_report_does(
            self, plugin_tap, project, monkeypatch, scope):
        """The lookup costs an `ls-files`, and on an old clone a fetch: an
        install whose caller prints no note must not pay it. Run by the
        report, it also comes after every write the install owns, so an
        interrupt during its fetch finds the journal row written."""
        seen: list = []
        real = store.plugin_declared

        def spy(entry):
            seen.append([e["subject"] for e in
                         journal.events(action="install")])
            return real(entry)
        monkeypatch.setattr(store, "plugin_declared", spy)
        entry = catalog.resolve_one("demo-skill")

        res = store.install(entry, scope=scope)

        assert seen == []
        assert res.plugin_entry is entry
        assert store.plugin_lines(res) == agentplugin.note_lines(
            "demo-skill", _demo(plugin_tap))
        assert seen == [["demo-skill"]]


class TestARefreshDoesNotLookItUp:
    """`boost update` and `boost reinstall` go through `install` and never
    print the note, so they must not pay for it either: on a clone made
    before the cone held the plugin files, the lookup is a fetch."""

    @pytest.mark.parametrize("via", ["update", "reinstall"])
    @pytest.mark.parametrize("scope", ["user", "project"])
    def test_no_lookup_on_a_refresh(self, plugin_tap, project, monkeypatch,
                                    via, scope):
        entry = catalog.resolve_one("demo-skill")
        assert store.plugin_lines(store.install(entry, scope=scope))

        def looked(entry):
            raise AssertionError("a refresh looked the plugin up")
        monkeypatch.setattr(store, "plugin_declared", looked)
        res = store.install(entry, force=True, scope=scope, via=via)
        assert res.plugin_entry is None
        assert store.plugin_lines(res) == []

    @pytest.mark.parametrize("scope", ["user", "project"])
    def test_any_other_via_looks_it_up(self, plugin_tap, project, scope):
        res = store.install(catalog.resolve_one("demo-skill"), scope=scope,
                            via="protocol")
        assert store.plugin_lines(res) == agentplugin.note_lines(
            "demo-skill", _demo(plugin_tap))


class TestPluginDeclared:
    def test_it_reads_at_the_root_the_rel_dir_names(self, plugin_tap):
        found = store.plugin_declared(
            {"tap": plugin_tap.name, "rel_dir": "plugins/nested/skills/x"})
        assert found == Declared(plugin="nested-plugin", root="plugins/nested",
                                 servers=("lookup",), hooks=0,
                                 source=plugin_tap.name)

    def test_a_skill_outside_a_skills_dir_is_not_looked_up(self, plugin_tap,
                                                           monkeypatch):
        def looked(*a):
            raise AssertionError("read a plugin for a skill with no root")
        monkeypatch.setattr(gitutil, "read_blob", looked)
        monkeypatch.setattr(agentplugin, "read", looked)
        assert store.plugin_declared(
            {"tap": plugin_tap.name, "rel_dir": "plugins/x"}) is None
        assert store.plugin_declared({"tap": plugin_tap.name}) is None

    def test_an_entry_with_no_tap_is_no_plugin(self):
        assert store.plugin_declared({"rel_dir": "skills/x"}) is None

    def test_an_unknown_tap_is_no_plugin(self, sandbox):
        assert store.plugin_declared(
            {"tap": "no-such-tap", "rel_dir": "skills/x"}) is None

    def test_a_file_on_disk_is_never_asked_of_git(self, plugin_tap,
                                                  monkeypatch):
        def asked(*a, **k):
            raise BoostError("git was asked for a file on disk")
        monkeypatch.setattr(gitutil, "read_blob", asked)
        assert store.plugin_declared(
            {"tap": plugin_tap.name, "rel_dir": "skills/demo-skill"}) == \
            _demo(plugin_tap)

    OLD_CONE = ("*.md", "*.mdc", ".cursorrules", ".windsurfrules",
                ".clinerules", "/.boost/*")

    @pytest.mark.parametrize(("rel_dir", "asked"), [
        ("skills/demo-skill", ["plugin.json", "mcp.json", "hooks.json"]),
        ("plugins/nested/skills/nested-skill",
         ["plugins/nested/plugin.json", "plugins/nested/mcp.json",
          "plugins/nested/hooks.json"]),
    ])
    def test_an_older_clone_is_read_from_its_head(
            self, plugin_tap, monkeypatch, rel_dir, asked):
        """A clone whose cone lacks the names: each file is read from the
        clone's HEAD in git's object store, within READ_TIMEOUT seconds,
        and the cone is not touched."""
        gitutil.set_sparse_cone(plugin_tap.path, self.OLD_CONE)
        cone = (plugin_tap.path / ".git" / "info"
                / "sparse-checkout").read_bytes()
        seen = []
        real = gitutil.read_blob

        def spy(repo, rev, path, **k):
            seen.append((repo, rev, path, k))
            return real(repo, rev, path, **k)
        monkeypatch.setattr(gitutil, "read_blob", spy)

        found = store.plugin_declared(
            {"tap": plugin_tap.name, "rel_dir": rel_dir})

        assert found is not None and found.source == plugin_tap.name
        assert seen == [(plugin_tap.path, "HEAD", p,
                         {"timeout": agentplugin.READ_TIMEOUT})
                        for p in asked]
        assert (plugin_tap.path / ".git" / "info"
                / "sparse-checkout").read_bytes() == cone

    @staticmethod
    def _inside_a_plugin_repo(tmp_path, monkeypatch, on_disk=False):
        """A tap directory with no ``.git`` of its own (boost's wheel tap
        is one), inside a git repository that is itself an Agent Plugins
        plugin, as a ``BOOST_HOME`` kept in a plugin's checkout is."""
        outer = tmp_path / "outer"
        outer.mkdir()
        manifest = ('{"$schema": "https://agent-plugins.org/schemas/1.1.0/'
                    'plugin.schema.json", "name": "outer"}')
        servers = '{"mcpServers": {"outer-srv": {"command": "x"}}}'
        (outer / "plugin.json").write_text(manifest, encoding="utf-8")
        (outer / "mcp.json").write_text(servers, encoding="utf-8")
        for argv in (["init", "-q", "-b", "main"], ["add", "-A"],
                     ["-c", "user.email=t@t", "-c", "user.name=t",
                      "-c", "commit.gpgsign=false", "commit", "-qm", "x"]):
            subprocess.run(["git", *argv], cwd=outer, check=True,
                           capture_output=True)
        tap_dir = outer / "repos" / "boost__builtin"
        (tap_dir / "skills" / "x").mkdir(parents=True)
        (tap_dir / "skills" / "x" / "SKILL.md").write_text(
            "---\nname: x\ndescription: d\n---\n", encoding="utf-8")
        if on_disk:
            (tap_dir / "plugin.json").write_text(manifest, encoding="utf-8")
            (tap_dir / "mcp.json").write_text(servers, encoding="utf-8")
        monkeypatch.setattr(registry, "get", lambda name: type(
            "T", (), {"path": tap_dir, "url": "builtin:",
                      "name": "boost/builtin"})())
        asked: list = []
        real = gitutil.read_blob

        def spy(*a, **k):
            asked.append(a)
            return real(*a, **k)
        monkeypatch.setattr(gitutil, "read_blob", spy)
        return asked

    def test_a_tap_with_no_git_of_its_own_is_never_asked_of_git(
            self, tmp_path, monkeypatch):
        """``git -C`` in a directory with no ``.git`` answers from the
        repository around it: the wheel tap's skill was said to belong to
        that repository's plugin."""
        asked = self._inside_a_plugin_repo(tmp_path, monkeypatch)
        assert store.plugin_declared(
            {"tap": "boost/builtin", "rel_dir": "skills/x"}) is None
        assert asked == []

    def test_a_tap_with_no_git_of_its_own_is_still_read_from_disk(
            self, tmp_path, monkeypatch):
        asked = self._inside_a_plugin_repo(tmp_path, monkeypatch,
                                           on_disk=True)
        assert store.plugin_declared(
            {"tap": "boost/builtin", "rel_dir": "skills/x"}) == Declared(
                plugin="outer", root=".", servers=("outer-srv",), hooks=0,
                source="boost/builtin")
        assert asked == []

    def test_the_wait_is_bounded_well_under_gits_own(self):
        """A stalled remote holds an install that has already succeeded:
        30 s per blob, not read_blob's 300 s default."""
        assert agentplugin.READ_TIMEOUT == 30

    def test_a_failed_git_read_is_no_plugin(self, plugin_tap, monkeypatch):
        gitutil.set_sparse_cone(plugin_tap.path, self.OLD_CONE)

        def no_git(*a, **k):
            raise BoostError("git is not installed")
        monkeypatch.setattr(gitutil, "read_blob", no_git)
        assert store.plugin_declared(
            {"tap": plugin_tap.name, "rel_dir": "skills/demo-skill"}) is None

    @pytest.mark.parametrize("exc", [OSError("denied"), BoostError("bad"),
                                     KeyError("tap")])
    def test_a_failed_read_is_no_plugin(self, plugin_tap, monkeypatch, exc):
        def broken(repo, root, source, blob=None):
            raise exc
        monkeypatch.setattr(agentplugin, "read", broken)
        assert store.plugin_declared(
            {"tap": plugin_tap.name, "rel_dir": "skills/demo-skill"}) is None

    @pytest.mark.parametrize("url", [
        "", "https://x-access-token:ghp_SECRET@github.com/o/r.git"])
    def test_the_tap_is_named_never_its_url(self, plugin_tap, monkeypatch,
                                            url):
        seen = []
        monkeypatch.setattr(agentplugin, "read",
                            lambda repo, root, source, blob=None:
                            seen.append(source))
        monkeypatch.setattr(registry, "get", lambda name: type(
            "T", (), {"path": plugin_tap.path, "url": url, "name": "named"})())
        store.plugin_declared({"tap": "x", "rel_dir": "skills/demo-skill"})
        assert seen == ["named"]
