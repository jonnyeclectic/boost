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

import subprocess
import sys
from pathlib import Path

import pytest

from boost_cli.commands import configuration
from boost_cli.core import gitutil, mcp, paths, registry, store


def plugin_tap_repo(dest):
    """``tests/make_agent_plugin_fixture.py``'s repo at ``dest``."""
    subprocess.run([sys.executable,
                    str(Path(__file__).resolve().parents[1]
                        / "make_agent_plugin_fixture.py"), str(dest)],
                   check=True, capture_output=True)
    return dest


@pytest.fixture()
def plugin_tap(boost, sandbox, tmp_path):
    src = plugin_tap_repo(tmp_path / "plugin-tap")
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
        "wiring them is the user's call: a host that loads Agent Plugins "
        "does it when the whole plugin (tap %s) is installed there, since "
        "they run from the plugin's root, not from this copy of the skill"
        % tap.name]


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
        assert ("when the whole plugin (plugins/nested in tap %s) is "
                "installed" % plugin_tap.name) in flat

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


#: A credential as a private tap's recorded URL carries it.
SECRET = "ghp_SECRETTOKEN123"  # noqa: S105  (a fake, to be looked for)
CREDENTIALED = "https://x-access-token:%s@github.com/o/plugin-tap.git" % SECRET


class TestTheNoteNamesTheTapNeverItsUrl:
    """The second line said where the plugin lives by the tap's recorded
    URL, and `registry.parse_spec` records a URL's userinfo as given, so a
    private tap's token reached the terminal and the agent reading
    ``boost_install``. Every other surface names a tap by its name."""

    @pytest.fixture()
    def credentialed(self, plugin_tap):
        """The tap recorded with a credentialed URL. A real clone of one
        needs the network, so the URL is written where `boost tap` keeps
        it; `test_parse_spec_keeps_the_userinfo` pins that it would."""
        from boost_cli.core import config
        cfg = config.load()
        for row in cfg["taps"]:
            if row["name"] == plugin_tap.name:
                row["url"] = CREDENTIALED
        config.save(cfg)
        tap = registry.get(plugin_tap.name)
        assert tap.url == CREDENTIALED
        return tap

    def test_the_token_is_nowhere_the_install_writes(self, boost,
                                                     credentialed):
        from boost_cli.core import logs
        cli = boost("install", "demo-skill")
        text, is_err = _call("boost_install", name="nested-skill")

        assert "its Agent Plugins plugin demo-plugin" in _flat(cli.out)
        assert "nested-skill: its Agent Plugins plugin" in text
        assert is_err is False
        assert SECRET not in cli.out
        assert SECRET not in cli.err
        assert SECRET not in text
        logged = [f for f in paths.logs_dir().rglob("*") if f.is_file()]
        assert logs.log_path() in logged
        for f in logged:
            assert SECRET not in f.read_text(encoding="utf-8",
                                             errors="replace"), f

    def test_it_says_the_tap_by_name(self, boost, credentialed):
        flat = _flat(boost("install", "nested-skill").out)
        assert ("when the whole plugin (plugins/nested in tap %s) is "
                "installed there" % credentialed.name) in flat

    def test_parse_spec_keeps_the_userinfo(self):
        """Why the note may not print the URL: the tap's recorded URL is the
        spec as typed, credential and all, and only its name is clean."""
        name, url = registry.parse_spec(CREDENTIALED)
        assert url == CREDENTIALED
        assert SECRET not in name


class TestASilentInstallNeverLooksThePluginUp:
    """``bundle install``, ``profile use``, ``cohort apply`` and ``replay
    rollback`` install through ``store.install`` and print no note, so they
    must not pay for the lookup either: an ``ls-files`` per skill, and on a
    clone older than the plugin names a ``sparse-checkout add`` that
    fetches. The lookup belongs to the report that says it."""

    @pytest.fixture()
    def watch(self, monkeypatch):
        """Call to start recording every plugin lookup from here on."""
        from boost_cli.core import agentplugin
        seen: list = []

        def start():
            for owner, attr in ((store, "plugin_declared"),
                                (gitutil, "complete_cone"),
                                (agentplugin, "read")):
                real = getattr(owner, attr)

                def spy(*a, _real=real, _attr=attr, **k):
                    seen.append(_attr)
                    return _real(*a, **k)
                monkeypatch.setattr(owner, attr, spy)
            return seen
        return start

    @staticmethod
    def _landed():
        return (paths.store_dir() / "demo-skill" / "SKILL.md").is_file()

    def test_bundle_install(self, boost, plugin_tap, sandbox, watch):
        bf = sandbox / "Boostfile"
        bf.write_text("skill %s:demo-skill\n" % plugin_tap.name,
                      encoding="utf-8")
        seen = watch()
        res = boost("bundle", "install", bf)
        assert self._landed()
        assert seen == []
        assert "Agent Plugins" not in res.out + res.err

    def test_profile_use(self, boost, plugin_tap, watch):
        boost("install", "demo-skill")
        boost("profile", "save", "p")
        boost("uninstall", "demo-skill")
        seen = watch()
        res = boost("profile", "use", "p")
        assert self._landed()
        assert seen == []
        assert "Agent Plugins" not in res.out + res.err

    def test_cohort_apply(self, boost, plugin_tap, watch):
        boost("cohort", "create", "pilot", "--skills", "demo-skill",
              "--percent", "100")
        seen = watch()
        res = boost("cohort", "apply", "pilot")
        assert self._landed()
        assert seen == []
        assert "Agent Plugins" not in res.out + res.err

    def test_replay_rollback(self, boost, plugin_tap, watch, monkeypatch):
        from datetime import UTC, datetime, timedelta

        from boost_cli.core import lockfile
        tick = iter(range(1, 1000))
        base = datetime.now(UTC) - timedelta(hours=1)
        monkeypatch.setattr("boost_cli.core.util.now_iso", lambda: (
            base + timedelta(seconds=next(tick))).strftime(
                "%Y-%m-%dT%H:%M:%SZ"))
        boost("install", "demo-skill")
        boost("install", "plain-skill")        # snapshot: {demo-skill}
        boost("uninstall", "demo-skill")       # snapshot: {demo, plain}
        snap = next(h["id"] for h in lockfile.history_list()
                    if h["count"] == 2)
        seen = watch()
        res = boost("replay", "rollback", snap, "-y")
        assert self._landed()
        assert seen == []
        assert "Agent Plugins" not in res.out + res.err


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
        assert store.plugin_declared(res.plugin_entry) is None
        assert store.plugin_lines(res) == []


class TestADeeplyNestedConfigLeavesTheInstallAlone:
    """A tap's ``mcp.json`` nested past the JSON decoder's recursion limit
    (100 KB, far under the size cap) raised RecursionError out of the lookup,
    after the lock and journal rows were written: the skill was installed
    while the CLI exited 70 with a crash report, ``boost_install`` replied
    isError, and a whole-tap install stopped after its first skill."""

    @pytest.fixture()
    def deep_tap(self, boost, sandbox, tmp_path):
        src = plugin_tap_repo(tmp_path / "plugin-tap")
        (src / "mcp.json").write_text("[" * 100_000, encoding="utf-8")
        for argv in (["add", "-A"],
                     ["-c", "user.email=t@t", "-c", "user.name=t", "commit",
                      "-qm", "deep mcp.json"]):
            subprocess.run(["git", *argv], cwd=src, check=True,
                           capture_output=True)
        boost("tap", src)
        return registry.get("plugin-tap")

    def test_the_cli_exits_0_and_still_counts_the_hooks(self, boost,
                                                         deep_tap):
        res = boost("install", "demo-skill")
        flat = _flat(res.out + res.err)
        assert ("demo-skill: its Agent Plugins plugin demo-plugin declares "
                "3 hooks; boost installed the skill alone and did not "
                "register them") in flat
        assert "unexpected error" not in flat
        assert (paths.store_dir() / "demo-skill" / "SKILL.md").is_file()

    def test_the_tool_reply_is_no_error(self, deep_tap):
        text, is_err = _call("boost_install", name="demo-skill")
        assert is_err is False
        assert ("demo-skill: its Agent Plugins plugin demo-plugin declares "
                "3 hooks; boost installed the skill alone and did not "
                "register them") in text.splitlines()

    def test_a_whole_tap_install_installs_every_skill(self, boost, deep_tap):
        from boost_cli.core import lockfile
        boost("install", "plugin-tap", "-y")
        assert sorted(lockfile.read()["skills"]) == [
            "demo-skill", "nested-skill", "plain-skill", "quiet-skill"]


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

    def test_a_skill_with_no_plugin_at_its_root_leaves_the_cone_alone(
            self, boost, plugin_tap, monkeypatch):
        """``other/skills/plain-skill``: under a skills/ whose root has no
        plugin.json. Its install fetches nothing and adds no pattern, so an
        old clone's cone reads as it did and an offline install stays one."""
        clone = plugin_tap.path
        gitutil.set_sparse_cone(clone, self.old_cone)
        gitutil.materialize(clone, "other/skills/plain-skill")
        cone_file = clone / ".git" / "info" / "sparse-checkout"
        before = cone_file.read_bytes()
        adds: list = []
        real_add = gitutil._sparse_add

        def spy(repo, patterns, what):
            adds.append(list(patterns))
            return real_add(repo, patterns, what)
        monkeypatch.setattr(gitutil, "_sparse_add", spy)

        res = boost("install", "plain-skill")

        assert adds == []
        assert cone_file.read_bytes() == before
        assert not (clone / "plugin.json").exists()
        assert "Agent Plugins" not in res.out

    def test_a_cone_without_the_provenance_files_does_not_gain_them(
            self, boost, plugin_tap):
        """The top-up adds the three Agent Plugins names and nothing else of
        SPARSE_PATTERNS: ``/.boost/*`` changes what a tap's signature check
        reports, and that is not an install note's to change."""
        clone = plugin_tap.path
        older = tuple(p for p in self.old_cone if p != "/.boost/*")
        gitutil.set_sparse_cone(clone, older)

        flat = _flat(boost("install", "demo-skill").out)

        assert _demo_lines(plugin_tap)[0] in flat
        cone = gitutil._sparse_list(clone)
        assert "/.boost/*" not in cone
        assert {"plugin.json", "mcp.json", "hooks.json", *older} <= cone

    def test_a_failed_top_up_still_reads_what_is_on_disk(self, boost,
                                                         plugin_tap,
                                                         monkeypatch):
        from boost_cli.errors import BoostError

        def offline(repo, patterns, wanted):
            raise BoostError("could not fetch plugin.json from the tap")
        monkeypatch.setattr(gitutil, "complete_cone", offline)

        flat = _flat(boost("install", "demo-skill").out)

        assert _demo_lines(plugin_tap)[0] in flat

    def test_a_failed_top_up_leaves_the_install_alone(self, boost,
                                                      plugin_tap,
                                                      monkeypatch):
        from boost_cli.errors import BoostError

        def offline(repo, patterns, wanted):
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
