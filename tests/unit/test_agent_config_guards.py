# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit: three agent rows boost used to read wrongly.

An agent dir that *is* the canonical store (``~/.cursor/skills ->
~/.agents/skills``) was treated as a linking agent, so every store skill read
as a stranger's directory "in the way" and boost told the user to delete it. A
relative ``dir`` resolved against the cwd, so each working directory grew its
own skills tree. And a hand-written ``"enabled": "false"`` was ``bool()``-ed
to True.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

from boost_cli.core import (
    agents,
    catalog,
    config,
    paths,
    registry,
    store,
    typedvalue,
    util,
)
from boost_cli.errors import BoostError

needs_symlinks = pytest.mark.skipif(sys.platform == "win32",
                                    reason="symlink semantics differ on Windows")


@pytest.fixture(autouse=True)
def _fresh_warnings():
    saved = (set(agents._WARNED_DIRLESS), set(agents._WARNED_FLAGS))
    agents._WARNED_DIRLESS.clear()
    agents._WARNED_FLAGS.clear()
    yield
    agents._WARNED_DIRLESS.clear()
    agents._WARNED_DIRLESS.update(saved[0])
    agents._WARNED_FLAGS.clear()
    agents._WARNED_FLAGS.update(saved[1])


def _tap(src, dest):
    shutil.copytree(src, dest)
    registry.add(str(dest))


def _patch_row(name, **fields):
    cfg = config.load()
    cfg["agents"].setdefault(name, {}).update(fields)
    config.save(cfg)


class TestStringBooleans:
    @pytest.mark.parametrize("raw", ["false", "False", " no ", "0", "off", 0])
    def test_false_words_disable_the_agent(self, sandbox, raw):
        _patch_row("cursor", enabled=raw)
        assert agents.known_agents()["cursor"]["enabled"] is False
        assert "cursor" not in agents.enabled_agents()
        assert "cursor" not in agents.linking_agents()
        assert agents.bad_flags() == []

    @pytest.mark.parametrize("raw", ["true", "YES", "1", "on", 1, True])
    def test_true_words_enable_it(self, sandbox, raw):
        _patch_row("cursor", enabled=raw)
        assert agents.known_agents()["cursor"]["enabled"] is True
        assert "cursor" in agents.linking_agents()

    def test_links_skills_string_false_keeps_gemini_native(self, sandbox):
        _patch_row("gemini", links_skills="true")
        assert "gemini" in agents.linking_agents()
        _patch_row("gemini", links_skills="false")
        assert "gemini" in agents.native_store_agents()
        assert "gemini" not in agents.linking_agents()
        assert "gemini" not in agents.unlinking_agents()

    @pytest.mark.parametrize("key", sorted(agents.FLAG_DEFAULTS))
    def test_every_flag_reads_the_word(self, sandbox, key):
        _patch_row("zed", dir="~/.zed/skills", **{key: "no"})
        assert agents.known_agents()["zed"][key] is False
        _patch_row("zed", **{key: "yes"})
        assert agents.known_agents()["zed"][key] is True

    def test_junk_reads_as_the_agent_s_own_default(self, sandbox):
        _patch_row("gemini", links_skills="nope")
        _patch_row("cursor", enabled=[1])
        known = agents.known_agents()
        # gemini's DEFAULTS row says False, so junk must not start linking.
        assert known["gemini"]["links_skills"] is False
        assert known["cursor"]["enabled"] is True
        assert agents.bad_flags() == [("cursor", "enabled", [1]),
                                      ("gemini", "links_skills", "nope")]

    def test_junk_warns_once_naming_the_key(self, sandbox, capsys):
        _patch_row("gemini", links_skills="nope")
        agents.known_agents()
        agents.known_agents()
        err = capsys.readouterr().err
        assert err.count("agents.gemini.links_skills expects") == 1
        assert "got 'nope'" in err
        assert "boost reads it as false" in err
        assert ("boost config set agents.gemini.links_skills <true|false>"
                in " ".join(err.split()))

    def test_claim_silences_the_warning(self, sandbox, capsys):
        _patch_row("gemini", links_skills="nope")
        assert agents.bad_flags(claim=True) == [("gemini", "links_skills",
                                                 "nope")]
        agents.known_agents()
        assert "links_skills" not in capsys.readouterr().err

    def test_unclaimed_bad_flags_keeps_the_warning(self, sandbox, capsys):
        _patch_row("gemini", links_skills="nope")
        agents.bad_flags()
        agents.known_agents()
        assert "agents.gemini.links_skills" in capsys.readouterr().err

    def test_flag_default(self):
        assert agents.flag_default("gemini", "links_skills") is False
        assert agents.flag_default("cursor", "links_skills") is True
        assert agents.flag_default("antigravity", "skills_only") is True
        assert agents.flag_default("zed", "enabled") is True
        assert agents.flag_default("zed", "dedupes_by_path") is False

    def test_bad_flags_skips_a_non_dict_row(self, sandbox):
        cfg = config.load()
        cfg["agents"]["zed"] = "oops"
        config.save(cfg)
        assert agents.bad_flags() == []

    def test_read_flag_reads_an_int_as_its_digit(self):
        assert agents._read_flag("x", "enabled", 0) is False
        assert agents._read_flag("x", "enabled", 1) is True
        with pytest.raises(typedvalue.ValueTypeError) as e:
            agents._read_flag("x", "enabled", 2)
        assert e.value.key == "agents.x.enabled"


class TestRelativeDir:
    def test_config_set_refuses_it(self, sandbox):
        with pytest.raises(typedvalue.ValueTypeError) as e:
            config.set_value("agents.cursor.dir", "cursor-rel/skills")
        assert str(e.value) == (
            "agents.cursor.dir expects an absolute path, or one starting with "
            "~ or ${VAR} — a relative dir resolves against the working "
            "directory, got 'cursor-rel/skills'")
        assert config.get("agents.cursor.dir") == "~/.cursor/skills"

    @pytest.mark.parametrize("raw", ["~/.zed/skills", "${BOOST_TEST_REL_NOPE}/s",
                                     "${BOOST_TEST_REL_NOPE:-~/.z}/s"])
    def test_config_set_takes_home_var_and_absolute(self, sandbox, monkeypatch,
                                                    raw):
        monkeypatch.delenv("BOOST_TEST_REL_NOPE", raising=False)
        config.set_value("agents.zed.dir", raw)
        assert config.get("agents.zed.dir") == raw
        config.set_value("agents.zed.dir", str(sandbox / "abs" / "skills"))

    def test_only_the_dir_key_is_checked(self, sandbox):
        config.set_value("agents.cursor.project_dir", "rel")
        assert config.get("agents.cursor.project_dir") == "rel"

    @pytest.mark.parametrize("raw", [None, 3, "", "  ", "~/x",
                                     "${BOOST_TEST_REL_NOPE}/x"])
    def test_check_dir_passes(self, monkeypatch, raw):
        monkeypatch.delenv("BOOST_TEST_REL_NOPE", raising=False)
        assert agents.check_dir(raw) is None

    def test_check_dir_passes_an_absolute_path(self, tmp_path):
        assert agents.check_dir(str(tmp_path / "x")) is None

    @pytest.mark.parametrize("raw", ["rel", "./rel/skills", "../up/skills",
                                     "${BOOST_TEST_REL_NOPE:-rel}/skills"])
    def test_check_dir_refuses(self, monkeypatch, raw):
        monkeypatch.delenv("BOOST_TEST_REL_NOPE", raising=False)
        assert agents.check_dir(raw) == (
            "an absolute path, or one starting with ~ or ${VAR} — a relative "
            "dir resolves against the working directory")

    def test_hand_edited_row_is_named_and_refused(self, sandbox):
        _patch_row("cursor", dir="cursor-rel/skills")
        [(name, err)] = agents.check()
        assert name == "cursor"
        assert isinstance(err, agents.RelativeAgentDir)
        assert err.message == ("'cursor-rel/skills' is a relative path, which "
                               "would resolve against whatever directory "
                               "boost runs from")
        assert err.hint == ("use an absolute path, or one starting with ~ or "
                            "${VAR}")
        assert agents.dirless() == []
        with pytest.raises(BoostError) as e:
            agents.known_agents()
        assert e.value.message.startswith(
            "agents.cursor.dir: 'cursor-rel/skills' is a relative path")
        assert e.value.hint == err.hint

    @needs_symlinks
    def test_install_writes_nothing_under_any_cwd(self, sandbox,
                                                  fixture_tap_src, tmp_path):
        _tap(fixture_tap_src, tmp_path / "rel-dir-tap")
        _patch_row("cursor", dir="cursor-rel/skills")
        for w in ("w1", "w2"):
            cwd = tmp_path / w
            cwd.mkdir()
            os.chdir(cwd)
            with pytest.raises(BoostError):
                store.install(catalog.resolve_one("brainstorming"))
            assert list(cwd.iterdir()) == []
        assert not (paths.store_dir() / "brainstorming").exists()


@needs_symlinks
class TestDirAliasesTheStore:
    @pytest.fixture()
    def aliased(self, sandbox, fixture_tap_src, tmp_path):
        _tap(fixture_tap_src, tmp_path / "alias-tap")
        store.install(catalog.resolve_one("brainstorming"))
        cursor = sandbox / ".cursor" / "skills"
        util.rmtree(cursor)
        cursor.symlink_to(paths.store_dir())
        return cursor

    def test_aliases_store(self, sandbox, aliased, tmp_path):
        assert agents.aliases_store(aliased) is True
        assert agents.aliases_store(sandbox / ".agents" / "skills") is True
        assert agents.aliases_store(sandbox / ".claude" / "skills") is False
        assert agents.aliases_store(tmp_path / "nowhere" / "skills") is False

    def test_aliases_store_asks_by_inode(self, sandbox, tmp_path,
                                         monkeypatch):
        other = tmp_path / "Other"
        other.mkdir()
        monkeypatch.setattr(agents.os.path, "samefile", lambda a, b: True)
        assert agents.aliases_store(other) is True

    def test_aliases_store_samefile_error_is_false(self, sandbox, tmp_path,
                                                   monkeypatch):
        def boom(a, b):
            raise OSError("gone")
        monkeypatch.setattr(agents.os.path, "samefile", boom)
        assert agents.aliases_store(tmp_path) is False

    def test_aliases_store_resolve_error_is_false(self, sandbox, tmp_path,
                                                  monkeypatch):
        def boom(self, strict=False):
            raise RuntimeError("loop")
        monkeypatch.setattr(agents.Path, "resolve", boom)
        assert agents.aliases_store(tmp_path) is False

    def test_aliases_store_fails_closed(self, sandbox, tmp_path):
        loop = tmp_path / "loop"
        loop.symlink_to(loop)
        assert agents.aliases_store(loop) is False

    def test_reads_as_native_store(self, aliased):
        spec = agents.known_agents()["cursor"]
        assert spec["store_alias"] is True
        assert spec["links_skills"] is False
        assert agents.known_agents()["claude-code"]["store_alias"] is False
        assert "cursor" not in agents.linking_agents()
        assert "cursor" not in agents.unlinking_agents()
        assert "cursor" in agents.native_store_agents()
        assert aliased not in agents.sweep_dirs()

    def test_known_agents_resolves_the_store_once(self, aliased, monkeypatch):
        """One store resolve per table read, not one per row: the store is one
        path, and `boost doctor` resolved it 8,750 times for 1,248 reads."""
        calls = []
        real = paths.store_dir

        def counted():
            calls.append(1)
            return real()

        monkeypatch.setattr(agents.paths, "store_dir", counted)
        table = agents.known_agents()
        assert len(calls) == 1
        assert len(table) > 1
        assert [n for n, s in table.items() if s["store_alias"]] == ["cursor"]
        assert table["cursor"]["links_skills"] is False
        # Per call, never once per process: `boost mcp` outlives a store move.
        agents.known_agents()
        assert len(calls) == 2

    def test_former_dir_that_is_the_store_is_not_swept(self, sandbox, aliased):
        _patch_row("cursor", dir=str(sandbox / "elsewhere" / "skills"))
        assert agents.known_agents()["cursor"]["store_alias"] is False
        assert all(d != aliased for _a, d in agents.former_link_dirs())
        assert aliased not in agents.sweep_dirs()

    def test_install_sync_uninstall_leave_the_store_intact(self, sandbox,
                                                           aliased):
        res = store.install(catalog.resolve_one("tdd-workflow"))
        assert "cursor" not in (res.linked or [])
        assert "cursor" in res.native
        assert store.plan_issues(store.sync_plan()) == 0
        assert store.duplicate_discovery() == []
        store.uninstall("tdd-workflow")
        assert (sandbox / ".agents" / "skills" / "brainstorming").is_dir()
        assert not (sandbox / ".agents" / "skills" / "tdd-workflow").exists()
        assert (sandbox / ".claude" / "skills" / "brainstorming").is_symlink()
        assert store.plan_issues(store.sync_plan()) == 0


class TestStoreResolvedOncePerTable:
    """:func:`agents.known_agents` resolves the store once, at the first row
    that asks, and a store it cannot resolve reads as no row's dir."""

    @pytest.mark.parametrize("exc", [OSError, RuntimeError])
    def test_unresolvable_store_reads_every_row_as_not_the_store(
            self, sandbox, monkeypatch, exc):
        want = agents.known_agents()
        calls = []

        class Unresolvable:
            def resolve(self):
                calls.append(1)
                raise exc("symlink loop")

        monkeypatch.setattr(agents.paths, "store_dir", Unresolvable)
        table = agents.known_agents()
        assert table == want
        assert len(table) > 1
        assert not any(s["store_alias"] for s in table.values())
        assert len(calls) == 1

    def test_a_table_with_no_dir_never_asks_for_the_store(self, sandbox,
                                                           monkeypatch,
                                                           capsys):
        # A relative BOOST_AGENTS_STORE raises from store_dir(). A table
        # whose rows reach no alias check never asked it, so it must not
        # raise now: resolving before the loop would.
        names = list(config.get("agents"))
        for name in names:
            _patch_row(name, dir="")
        monkeypatch.setenv("BOOST_AGENTS_STORE", "rel")
        with pytest.raises(BoostError):
            paths.store_dir()
        assert agents.known_agents() == {}
        err = capsys.readouterr().err
        assert all("agents.%s has no dir" % n in err for n in names)


class TestEnvMadeTheDirRelative:
    """A relative value in the *environment* is not a bad config value: a
    relative CODEX_HOME is one Codex honours against the cwd, any other names
    the variable, and neither may block commands for a disabled agent."""

    def test_relative_codex_home_resolves_against_the_cwd(self, sandbox,
                                                          monkeypatch):
        monkeypatch.setenv("CODEX_HOME", "relcodex")
        want = Path(os.path.abspath("relcodex")) / "skills"
        assert agents._row_dir({"dir": "${CODEX_HOME:-~/.codex}/skills"}) \
            == want
        assert agents.known_agents()["codex"]["dir"] == want
        monkeypatch.setenv("CODEX_HOME", "./a/../relcodex")
        assert agents._row_dir({"dir": "${CODEX_HOME}/skills"}) == want

    def test_other_relative_var_is_named(self, sandbox, monkeypatch):
        monkeypatch.setenv("BOOST_TEST_REL_VAR", "relx")
        with pytest.raises(agents.RelativeAgentDir) as e:
            agents._row_dir({"dir": "${BOOST_TEST_REL_VAR:-~/x}/skills"})
        assert e.value.message == (
            "BOOST_TEST_REL_VAR='relx' is a relative path, so "
            "'${BOOST_TEST_REL_VAR:-~/x}/skills' would resolve against "
            "whatever directory boost runs from")
        assert e.value.hint == ("export BOOST_TEST_REL_VAR=/an/absolute/path "
                                "(or ~/path)")

    def test_a_relative_fallback_still_blames_the_dir(self, sandbox,
                                                      monkeypatch):
        monkeypatch.delenv("BOOST_TEST_REL_VAR", raising=False)
        with pytest.raises(agents.RelativeAgentDir) as e:
            agents._row_dir({"dir": "${BOOST_TEST_REL_VAR:-rel}/skills"})
        assert e.value.message.startswith(
            "'${BOOST_TEST_REL_VAR:-rel}/skills' is a relative path")

    def test_env_source(self, monkeypatch):
        monkeypatch.setenv("BOOST_TEST_SRC", "v")
        monkeypatch.delenv("BOOST_TEST_NOPE", raising=False)
        assert paths.env_source("${BOOST_TEST_SRC:-x}/y") == "BOOST_TEST_SRC"
        assert paths.env_source("${BOOST_TEST_NOPE:-x}/y") is None
        assert paths.env_source("~/x") is None
        monkeypatch.setenv("BOOST_TEST_SRC", "")
        assert paths.env_source("${BOOST_TEST_SRC:-x}/y") is None

    def test_disabled_agent_with_unusable_dir_is_skipped(self, sandbox,
                                                         capsys):
        _patch_row("cursor", dir="cursor-rel/skills", enabled=False)
        known = agents.known_agents()
        assert "cursor" not in known
        assert "claude-code" in known
        err = capsys.readouterr().err
        assert "agents.cursor is disabled and boost skips it: " \
               "'cursor-rel/skills' is a relative path" in " ".join(err.split())
        agents.known_agents()  # warned once per process
        assert capsys.readouterr().err == ""

    def test_disabled_agent_with_unset_var_is_skipped(self, sandbox,
                                                      monkeypatch):
        monkeypatch.delenv("BOOST_TEST_REL_NOPE", raising=False)
        _patch_row("cursor", dir="${BOOST_TEST_REL_NOPE}/skills",
                   enabled=False)
        assert "cursor" not in agents.known_agents()

    def test_enabled_agent_with_unset_var_still_raises(self, sandbox,
                                                       monkeypatch):
        monkeypatch.delenv("BOOST_TEST_REL_NOPE", raising=False)
        _patch_row("cursor", dir="${BOOST_TEST_REL_NOPE}/skills")
        with pytest.raises(BoostError) as e:
            agents.known_agents()
        assert not isinstance(e.value, agents.RelativeAgentDir)
        assert e.value.message.startswith("BOOST_TEST_REL_NOPE is not set")
