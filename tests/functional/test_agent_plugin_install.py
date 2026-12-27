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
from boost_cli.core import gitutil, mcp, paths, registry, store, util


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


class TestBoostsOwnTapIsNotAClone:
    """boost's wheel tap is a plain directory under ``~/.boost/repos`` with
    no ``.git``. Asking git for a file there asked whatever repository
    encloses ``BOOST_HOME``, so with one kept in an Agent Plugins plugin's
    checkout, installing boost's own skill named that plugin's servers as
    its own, under ``tap boost/builtin``."""

    def test_its_skill_says_nothing_of_an_enclosing_plugin(self, boost,
                                                           sandbox):
        (sandbox / "plugin.json").write_text(
            '{"$schema": "https://agent-plugins.org/schemas/1.1.0/'
            'plugin.schema.json", "name": "outer"}', encoding="utf-8")
        (sandbox / "mcp.json").write_text(
            '{"mcpServers": {"outer-srv": {"command": "x"}}}',
            encoding="utf-8")
        for argv in (["init", "-q", "-b", "main"],
                     ["add", "plugin.json", "mcp.json"],
                     ["-c", "user.email=t@t", "-c", "user.name=t",
                      "-c", "commit.gpgsign=false", "commit", "-qm", "x"]):
            subprocess.run(["git", *argv], cwd=sandbox, check=True,
                           capture_output=True)

        res = boost("install", "boost-find-and-install")

        assert (paths.store_dir() / "boost-find-and-install"
                / "SKILL.md").is_file()
        assert "Agent Plugins" not in res.out + res.err
        assert "outer-srv" not in res.out + res.err


class TestASilentInstallNeverLooksThePluginUp:
    """``bundle install``, ``profile use``, ``cohort apply`` and ``replay
    rollback`` install through ``store.install`` and print no note, so they
    must not pay for the lookup either: a ``cat-file`` per skill, and on a
    clone older than the plugin names a blob fetch. The lookup belongs to
    the report that says it."""

    @pytest.fixture()
    def watch(self, monkeypatch):
        """Call to start recording every plugin lookup from here on."""
        from boost_cli.core import agentplugin
        seen: list = []

        def start():
            for owner, attr in ((store, "plugin_declared"),
                                (gitutil, "read_blob"),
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


#: The cone a tap was given before the Agent Plugins names joined it.
OLD_CONE = ("*.md", "*.mdc", ".cursorrules", ".windsurfrules", ".clinerules",
            "/.boost/*")
PLUGIN_NAMES = ("plugin.json", "mcp.json", "hooks.json")


def _old_clone(boost, src):
    """``src`` tapped, its clone then made again as a clone from before the
    three names joined the cone: blobless over ``file://`` (a path clone
    ignores ``--filter``), so a blob it never fetched is really missing."""
    subprocess.run(["git", "config", "uploadpack.allowFilter", "true"],
                   cwd=src, check=True, capture_output=True)
    boost("tap", src)
    tap = registry.get(src.name)
    util.rmtree(tap.path)
    gitutil.run(["clone", "--depth", "1", "--quiet", "--filter=blob:none",
                 "--sparse", "--no-checkout", src.as_uri(), str(tap.path)])
    gitutil.set_sparse_cone(tap.path, OLD_CONE)
    gitutil.run(["-C", str(tap.path), "checkout", "-q", "main"])
    return tap


def _missing(clone) -> set[str]:
    """The objects a partial clone has not downloaded."""
    out = gitutil.run(["-C", str(clone), "rev-list", "--objects",
                       "--missing=print", "--all"]).stdout
    return {line[1:] for line in out.splitlines() if line.startswith("?")}


def _plugin_blobs(clone) -> dict[str, str]:
    """``{blob: path}`` of every tracked Agent Plugins file at HEAD."""
    out = gitutil.run(["-C", str(clone), "ls-tree", "-r", "HEAD"]).stdout
    return {line.split()[2]: line.split("\t", 1)[1]
            for line in out.splitlines()
            if line.split("\t", 1)[1].rsplit("/", 1)[-1] in PLUGIN_NAMES}


def _on_disk(clone) -> list[str]:
    return sorted(f.relative_to(clone).as_posix() for f in clone.rglob("*")
                  if f.name in PLUGIN_NAMES and ".git" not in f.parts)


class TestAnOlderCloneIsReadNotWidened:
    """A tap cloned before the cone held the Agent Plugins files has none of
    them on disk. The install used to top the cone up with a repo-wide
    ``sparse-checkout add`` of the three names: it fetched every such file
    in the tap, wrote them into the clone and widened its cone, for a
    manifest of any schema. It reads the plugin's own files from git's
    object store instead: the manifest, and the two configs only once that
    is an Agent Plugins manifest. The cone and the working tree read as
    they did before the install."""

    @pytest.fixture()
    def old_tap(self, boost, sandbox, tmp_path):
        return _old_clone(boost, plugin_tap_repo(tmp_path / "plugin-tap"))

    def test_the_note_is_said_and_the_clone_is_left_alone(self, boost,
                                                          old_tap):
        clone = old_tap.path
        blobs = _plugin_blobs(clone)
        missing = _missing(clone)
        assert set(blobs) <= missing, "the clone is not blobless"

        flat = _flat(boost("install", "demo-skill").out)

        assert _demo_lines(old_tap)[0] in flat
        assert gitutil._sparse_list(clone) == {*OLD_CONE,
                                               "/skills/demo-skill/*"}
        assert _on_disk(clone) == []
        fetched = sorted(blobs[b] for b in missing - _missing(clone)
                         if b in blobs)
        assert fetched == ["hooks.json", "mcp.json", "plugin.json"]

    def test_a_nested_plugin_reads_only_its_own_files(self, boost, old_tap):
        clone = old_tap.path
        blobs = _plugin_blobs(clone)
        missing = _missing(clone)

        flat = _flat(boost("install", "nested-skill").out)

        assert "nested-skill: its Agent Plugins plugin nested-plugin" in flat
        fetched = sorted(blobs[b] for b in missing - _missing(clone)
                         if b in blobs)
        # A 1.0.0 plugin has no hooks.json: asked for, and not there.
        assert fetched == ["plugins/nested/mcp.json",
                           "plugins/nested/plugin.json"]
        assert _on_disk(clone) == []

    def test_another_tools_manifest_costs_one_blob(self, boost, sandbox,
                                                   tmp_path):
        """NeoLabHQ/context-engineering-kit's shape: a root plugin.json of
        another schema, beside configs at the root and deeper. Only the
        manifest is read, nothing is said, nothing lands in the clone."""
        src = tmp_path / "other-tap"
        files = {"plugin.json": '{"name": "antigravity-style"}',
                 "mcp.json": '{"mcpServers": {"a": {"command": "a"}}}',
                 "hooks.json": '{"hooks": {"Stop": [{"command": "x"}]}}',
                 "plugins/p/plugin.json": '{"name": "p"}',
                 "plugins/p/mcp.json": '{"mcpServers": {}}',
                 "skills/brainstorm/SKILL.md":
                     "---\nname: brainstorm\ndescription: d\n---\n\nBody.\n"}
        for rel, text in files.items():
            (src / rel).parent.mkdir(parents=True, exist_ok=True)
            (src / rel).write_text(text, encoding="utf-8")
        for argv in (["init", "-q", "-b", "main"], ["add", "-A"],
                     ["-c", "user.email=t@t", "-c", "user.name=t", "commit",
                      "-qm", "other"]):
            subprocess.run(["git", *argv], cwd=src, check=True,
                           capture_output=True)
        tap = _old_clone(boost, src)
        blobs = _plugin_blobs(tap.path)
        missing = _missing(tap.path)
        assert set(blobs) <= missing, "the clone is not blobless"

        res = boost("install", "brainstorm")

        assert "Agent Plugins" not in res.out + res.err
        fetched = [blobs[b] for b in missing - _missing(tap.path)
                   if b in blobs]
        assert fetched == ["plugin.json"]
        assert not set(PLUGIN_NAMES) & gitutil._sparse_list(tap.path)
        assert _on_disk(tap.path) == []

    def test_a_skill_with_no_plugin_at_its_root_reads_nothing(self, boost,
                                                              old_tap):
        """``other/skills/plain-skill``: under a skills/ whose root has no
        plugin.json. Its install fetches no plugin file and adds no
        pattern, so an offline install of it stays one."""
        clone = old_tap.path
        missing = _missing(clone)

        res = boost("install", "plain-skill")

        assert "Agent Plugins" not in res.out
        assert not set(_plugin_blobs(clone)) & (missing - _missing(clone))
        assert gitutil._sparse_list(clone) == {
            *OLD_CONE, "/other/skills/plain-skill/*"}

    def test_offline_the_install_succeeds_without_the_note(self, boost,
                                                           old_tap,
                                                           tmp_path):
        gitutil.run(["-C", str(old_tap.path), "remote", "set-url", "origin",
                     (tmp_path / "unreachable").as_uri()])

        res = boost("install", "demo-skill")

        assert "Agent Plugins" not in res.out + res.err
        assert (paths.store_dir() / "demo-skill" / "SKILL.md").is_file()
        assert _on_disk(old_tap.path) == []

    def test_a_credentialed_origin_stays_out_of_every_surface(
            self, boost, old_tap):
        """The read that fails here is git's own lazy fetch, whose error
        names the remote: the token must not ride it into the output, the
        tool reply or the log."""
        from boost_cli.core import config, logs
        gitutil.run(["-C", str(old_tap.path), "remote", "set-url", "origin",
                     "https://x-access-token:%s@127.0.0.1:9/o/r.git"
                     % SECRET])
        cfg = config.load()
        for row in cfg["taps"]:
            if row["name"] == old_tap.name:
                row["url"] = CREDENTIALED
        config.save(cfg)

        cli = boost("install", "demo-skill")
        text, is_err = _call("boost_install", name="nested-skill")

        assert is_err is False
        for said in (cli.out, cli.err, text):
            assert SECRET not in said
        logged = [f for f in paths.logs_dir().rglob("*") if f.is_file()]
        assert logs.log_path() in logged
        for f in logged:
            assert SECRET not in f.read_text(encoding="utf-8",
                                             errors="replace"), f

    def test_a_file_on_disk_is_never_read_from_git(self, boost, plugin_tap,
                                                   monkeypatch):
        """A clone whose cone holds the names has the files checked out,
        and git is never asked for them."""
        asked: list = []
        real = gitutil.read_blob

        def spy(repo, rev, path, *a, **k):
            asked.append(path)
            return real(repo, rev, path, *a, **k)
        monkeypatch.setattr(gitutil, "read_blob", spy)

        flat = _flat(boost("install", "demo-skill").out)

        assert _demo_lines(plugin_tap)[0] in flat
        assert [p for p in asked
                if p.rsplit("/", 1)[-1] in PLUGIN_NAMES] == []

    def test_an_unreadable_plugin_leaves_the_install_alone(self, boost,
                                                           plugin_tap,
                                                           monkeypatch):
        from boost_cli.core import agentplugin

        def unreadable(*a, **k):
            raise OSError("permission denied")
        monkeypatch.setattr(agentplugin, "read", unreadable)

        res = boost("install", "demo-skill")

        assert "Agent Plugins" not in res.out
        assert (paths.store_dir() / "demo-skill" / "SKILL.md").is_file()


def _quiet_git(clone, *argv) -> str:
    """``git -C clone argv`` that never lazily fetches a blob, so taking a
    snapshot of the clone cannot change what the clone holds."""
    env = gitutil.git_env()
    env["GIT_NO_LAZY_FETCH"] = "1"
    return subprocess.run(["git", "-C", str(clone), *argv], env=env,
                          capture_output=True, text=True, check=True).stdout


def _state(clone) -> dict:
    """What a user can see of a clone: its cone, every working-tree file,
    the index's skip-worktree flags, ``git status``, HEAD and the refs."""
    return {
        "cone": (clone / ".git" / "info" / "sparse-checkout").read_text(
            encoding="utf-8").splitlines(),
        "worktree": sorted(f.relative_to(clone).as_posix()
                           for f in clone.rglob("*")
                           if f.is_file() and ".git" not in
                           f.relative_to(clone).parts),
        "index": _quiet_git(clone, "ls-files", "-t"),
        "status": _quiet_git(clone, "status", "--porcelain=v1",
                             "--untracked-files=all"),
        "head": _quiet_git(clone, "rev-parse", "HEAD"),
        "refs": _quiet_git(clone, "for-each-ref"),
    }


#: Each surface that prints the note, installing ``demo-skill``.
SURFACES = {
    "cli": lambda boost: boost("install", "demo-skill").out,
    "local": lambda boost: boost("install", "demo-skill", "--local").out,
    "mcp": lambda boost: _call("boost_install", name="demo-skill")[0],
    "protocol": lambda boost: boost("protocol", "open", "-y",
                                    "boost://install/demo-skill").out,
}


class TestTheLookupLeavesAnOlderCloneAsItFoundIt:
    """On a clone made before the cone held the plugin names, the plugin
    lookup itself changes nothing a user can see in the clone, on every
    surface that says the note: the cone, the working tree, the index's
    flags and ``git status`` read the same either side of it, and the only
    objects it may download are the root's own manifest and configs. What
    the install as a whole leaves is what it left before the lookup
    existed: the skill's own directory materialized, nothing else."""

    @pytest.fixture()
    def old_tap(self, boost, sandbox, tmp_path, monkeypatch):
        project = tmp_path / "proj"
        (project / ".git").mkdir(parents=True)
        monkeypatch.chdir(project)
        return _old_clone(boost, plugin_tap_repo(tmp_path / "plugin-tap"))

    @pytest.fixture()
    def lookups(self, old_tap, monkeypatch):
        """Every plugin lookup: the clone's state either side of it, the
        objects it downloaded, and what it found."""
        seen: list = []
        real = store.plugin_declared

        def spy(entry):
            pre, missing = _state(old_tap.path), _missing(old_tap.path)
            found = real(entry)
            seen.append((pre, _state(old_tap.path),
                         missing - _missing(old_tap.path), found))
            return found
        monkeypatch.setattr(store, "plugin_declared", spy)
        return seen

    @pytest.mark.parametrize("surface", sorted(SURFACES))
    def test_the_lookup_changes_nothing_in_the_clone(self, boost, old_tap,
                                                     lookups, surface):
        clone = old_tap.path
        blobs = _plugin_blobs(clone)
        before = _state(clone)

        said = _flat(SURFACES[surface](boost))

        assert _demo_lines(old_tap)[0] in said
        [(pre, post, fetched, found)] = lookups
        assert found is not None and found.plugin == "demo-plugin"
        assert post == pre
        assert sorted(blobs.get(oid, oid) for oid in fetched) == [
            "hooks.json", "mcp.json", "plugin.json"]
        after = _state(clone)
        assert after["cone"] == [*OLD_CONE, "/skills/demo-skill/*"]
        assert after["worktree"] == before["worktree"]  # SKILL.md was in
        assert after["status"] == before["status"] == ""
        assert after["head"] == before["head"]

    @pytest.mark.parametrize("surface", ["cli", "mcp"])
    def test_offline_the_install_reads_as_it_did(self, boost, old_tap,
                                                 lookups, monkeypatch,
                                                 tmp_path, surface):
        """The origin refuses: the lookup's blob read fails at once, and
        the install's rc and every byte it says are what the same install
        says with no lookup at all, with no note and no traceback."""
        from boost_cli.core import logs
        gitutil.run(["-C", str(old_tap.path), "remote", "set-url", "origin",
                     (tmp_path / "unreachable").as_uri()])
        with monkeypatch.context() as m:
            m.setattr(store, "plugin_declared", lambda entry: None)
            without = SURFACES[surface](boost)
        boost("uninstall", "demo-skill")
        before = _state(old_tap.path)

        said = SURFACES[surface](boost)

        assert said == without
        assert "Agent Plugins" not in said
        [(pre, post, fetched, found)] = lookups
        assert found is None and fetched == set() and post == pre
        assert _state(old_tap.path) == before
        for f in paths.logs_dir().rglob("*"):
            if f.is_file() and f != logs.log_path():
                raise AssertionError("a crash report was written: %s" % f)
        assert "Traceback" not in logs.log_path().read_text(
            encoding="utf-8", errors="replace")
