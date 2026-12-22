# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: boost_cli/core/agents.py — agent targets and symlink dirs."""
from __future__ import annotations

from pathlib import Path

import pytest

from boost_cli.core import agents, config
from boost_cli.errors import BoostError


class TestKnownAgents:
    def test_default_dirs_derive_from_sandbox_home(self, sandbox):
        known = agents.known_agents()
        assert list(known) == ["claude-code", "windsurf", "cursor", "gemini",
                               "antigravity", "codex"]
        assert known["claude-code"]["dir"] == sandbox / ".claude" / "skills"
        assert known["windsurf"]["dir"] == sandbox / ".windsurf" / "skills"
        assert known["cursor"]["dir"] == sandbox / ".cursor" / "skills"
        assert known["gemini"]["dir"] == sandbox / ".gemini" / "skills"
        assert (known["antigravity"]["dir"]
                == sandbox / ".gemini" / "antigravity-cli" / "skills")
        assert known["codex"]["dir"] == sandbox / ".codex" / "skills"
        assert all(spec["enabled"] is True for spec in known.values())

    def test_enabled_flag_honored_from_config(self, sandbox):
        cfg = config.load()
        cfg["agents"]["windsurf"]["enabled"] = False
        config.save(cfg)
        known = agents.known_agents()
        assert known["windsurf"]["enabled"] is False
        assert known["claude-code"]["enabled"] is True

    def test_custom_agent_enabled_defaults_true(self, sandbox):
        cfg = config.load()
        cfg["agents"]["aider"] = {"dir": "~/.aider/skills"}
        config.save(cfg)
        known = agents.known_agents()
        assert known["aider"]["enabled"] is True
        assert known["aider"]["dir"] == sandbox / ".aider" / "skills"


class TestEnabledAgents:
    def test_all_enabled_by_default(self, sandbox):
        assert agents.enabled_agents() == {
            "claude-code": sandbox / ".claude" / "skills",
            "windsurf": sandbox / ".windsurf" / "skills",
            "cursor": sandbox / ".cursor" / "skills",
            "gemini": sandbox / ".gemini" / "skills",
            "antigravity": sandbox / ".gemini" / "antigravity-cli" / "skills",
            "codex": sandbox / ".codex" / "skills",
        }

    def test_disabled_agent_filtered_out(self, sandbox):
        cfg = config.load()
        cfg["agents"]["cursor"]["enabled"] = False
        config.save(cfg)
        assert agents.enabled_agents() == {
            "claude-code": sandbox / ".claude" / "skills",
            "windsurf": sandbox / ".windsurf" / "skills",
            "gemini": sandbox / ".gemini" / "skills",
            "antigravity": sandbox / ".gemini" / "antigravity-cli" / "skills",
            "codex": sandbox / ".codex" / "skills",
        }


class TestLinkingAgents:
    """The linking/native split — which agents need a skill symlinked in.

    Gemini CLI implements the Agent Skills standard and reads
    ``~/.agents/skills`` (boost's canonical store) directly, so linking for it
    would put one skill in two of its discovery tiers. These assertions pin
    that the two sets partition the enabled agents exactly, because a bug in
    either direction is silent: a missing link makes a skill invisible, and a
    surplus one makes Gemini log a conflict for every skill, every session.
    """

    def test_native_store_agents_are_excluded_by_default(self, sandbox):
        assert agents.linking_agents() == {
            "claude-code": sandbox / ".claude" / "skills",
            "windsurf": sandbox / ".windsurf" / "skills",
            "cursor": sandbox / ".cursor" / "skills",
        }

    def test_antigravity_reads_the_store_like_its_predecessor(self, sandbox):
        # Antigravity CLI succeeds Gemini CLI and lives under ~/.gemini, and
        # since 1.5.16 it reads ~/.agents/skills too. So it is a NATIVE-STORE
        # agent — and its dir is still its own tier, not the shared one, so
        # an older agy configured back to linking never puts a skill where
        # Gemini would see it twice and log a conflict per skill per session.
        assert "antigravity" not in agents.linking_agents()
        assert "antigravity" in agents.native_store_agents()
        target = agents.native_store_agents()["antigravity"]
        assert target == sandbox / ".gemini" / "antigravity-cli" / "skills"
        assert target != sandbox / ".gemini" / "skills"

    def test_project_scope_excludes_antigravity(self, sandbox):
        # Project scope derives `<repo>/.claude/skills` from the agent's own
        # dotdir, which holds only when the skills dir sits one level under it.
        # Antigravity's sits two (~/.gemini/antigravity-cli/skills), so the
        # derivation would make a dotless `<repo>/antigravity-cli/` nothing
        # reads — and boost would report a coverage it does not have.
        assert list(agents.project_agents()) == ["claude-code", "windsurf",
                                                 "cursor", "gemini", "codex"]
        assert agents.agents_for_scope(None) == agents.enabled_agents()
        assert agents.agents_for_scope("/repo") == agents.project_agents()

    def test_rules_and_workflows_skip_a_skills_only_agent(self, sandbox):
        # A skill is a directory boost symlinks; a rule and a workflow are
        # files in a format the agent must already read. Antigravity's are
        # unverified, so writing a plausible one would claim coverage that does
        # not exist — its rules arrive through the gemini entry anyway, which
        # writes the ~/.gemini/GEMINI.md it reads.
        assert "antigravity" not in agents.materializing_agents()
        assert "antigravity" in agents.enabled_agents()

    def test_native_store_agents_is_the_complement(self, sandbox):
        assert agents.native_store_agents() == {
            "gemini": sandbox / ".gemini" / "skills",
            "antigravity": sandbox / ".gemini" / "antigravity-cli" / "skills",
            "codex": sandbox / ".codex" / "skills"}

    def test_the_two_sets_partition_enabled_agents(self, sandbox):
        linking, native = agents.linking_agents(), agents.native_store_agents()
        assert not set(linking) & set(native)
        assert {**linking, **native} == agents.enabled_agents()

    def test_links_skills_defaults_true_for_an_agent_that_omits_it(self, sandbox):
        # Only gemini, antigravity and codex set the key; none of the others
        # may be treated as native or their skills stop being linked anywhere.
        known = agents.known_agents()
        assert known["claude-code"]["links_skills"] is True
        assert known["gemini"]["links_skills"] is False
        assert known["antigravity"]["links_skills"] is False
        assert known["codex"]["links_skills"] is False

    def test_a_hand_added_agent_links_by_default(self, sandbox):
        cfg = config.load()
        cfg["agents"]["zed"] = {"dir": "~/.zed/skills", "enabled": True}
        config.save(cfg)
        assert "zed" in agents.linking_agents()
        assert "zed" not in agents.native_store_agents()

    def test_links_skills_is_configurable_back_on(self, sandbox):
        # The documented escape hatch if the ~/.agents/skills alias is ever
        # narrowed: flipping the flag restores the symlink.
        cfg = config.load()
        cfg["agents"]["gemini"]["links_skills"] = True
        cfg["agents"]["antigravity"]["links_skills"] = True
        cfg["agents"]["codex"]["links_skills"] = True
        config.save(cfg)
        assert "gemini" in agents.linking_agents()
        assert "antigravity" in agents.linking_agents()
        assert "codex" in agents.linking_agents()
        assert agents.native_store_agents() == {}

    def test_a_disabled_native_agent_is_in_neither_set(self, sandbox):
        cfg = config.load()
        cfg["agents"]["gemini"]["enabled"] = False
        config.save(cfg)
        assert "gemini" not in agents.linking_agents()
        assert "gemini" not in agents.native_store_agents()


class TestDisplayName:
    def test_known_names(self):
        assert agents.display_name("claude-code") == "Claude Code"
        assert agents.display_name("windsurf") == "Windsurf"
        assert agents.display_name("cursor") == "Cursor"
        assert agents.display_name("gemini") == "Gemini CLI"
        assert agents.display_name("codex") == "Codex"

    def test_every_default_agent_has_a_display_name(self, sandbox):
        # a new agent added to config DEFAULTS without a DISPLAY entry would
        # surface its raw config key ("gemini") in user-facing output.
        for name in agents.known_agents():
            assert agents.display_name(name) != name

    def test_unknown_passthrough(self):
        assert agents.display_name("aider") == "aider"


class TestCodexTarget:
    """Codex CLI (and the ChatGPT desktop app, the same binary) as a target.

    Verified against Codex CLI 0.156.1 with `codex debug prompt-input`, which
    renders the literal <skills_instructions> block including the skill-roots
    table. Two observations drive the whole entry: `$HOME/.agents/skills` is one
    of the roots, and two entries resolving to one path are listed once.
    """

    def test_codex_reads_the_store_and_is_never_linked(self, sandbox):
        # The reason for `links_skills: false`: boost's canonical store is
        # already a Codex skill root, so a symlink would be redundant work.
        assert "codex" in agents.native_store_agents()
        assert "codex" not in agents.linking_agents()

    def test_codex_takes_rules_but_not_workflows(self, sandbox):
        # AGENTS.md is verified; a slash-command format is not. `skills_only`
        # cannot say that — it would drop the rules surface too.
        assert "codex" in agents.materializing_agents()
        assert "codex" not in agents.workflow_agents()
        assert agents.known_agents()["codex"]["skills_only"] is False

    def test_workflows_defaults_true_so_every_other_agent_keeps_them(self,
                                                                     sandbox):
        # The other half of the flag: omitting the key must not silently strip
        # an agent of its commands dir.
        known = agents.known_agents()
        assert known["claude-code"]["workflows"] is True
        assert known["gemini"]["workflows"] is True
        assert known["codex"]["workflows"] is False
        assert set(agents.workflow_agents()) == {
            "claude-code", "cursor", "gemini"}

    def test_windsurf_takes_rules_but_not_workflows(self, sandbox):
        # Windsurf documents `.windsurf/workflows/` and
        # `~/.codeium/windsurf/global_workflows/`, never the `commands/` and
        # `agents/` slots boost writes, so a workflow there was reported as
        # installed and never loaded.
        assert agents.known_agents()["windsurf"]["workflows"] is False
        assert "windsurf" in agents.materializing_agents()
        assert "windsurf" in agents.materializing_agents("/repo")
        assert "windsurf" not in agents.workflow_agents()
        assert "windsurf" not in agents.workflow_agents("/repo")
        assert agents.materialization_skip_reason(
            "workflow", None, "windsurf") == agents.REASON_NO_COMMAND_FORMAT

    def test_workflows_flag_is_configurable_back_on(self, sandbox):
        cfg = config.load()
        cfg["agents"]["codex"]["workflows"] = True
        config.save(cfg)
        assert "codex" in agents.workflow_agents()

    def test_a_skills_only_agent_is_out_of_workflows_too(self, sandbox):
        # workflow_agents narrows materializing_agents rather than replacing
        # it, so `skills_only` still wins for antigravity.
        assert "antigravity" not in agents.workflow_agents()
        assert "antigravity" not in agents.materializing_agents()

    def test_workflow_agents_honors_project_scope(self, sandbox):
        # It must narrow the *scoped* set, not the user-scope one: antigravity
        # is out of project scope entirely, and codex stays in it.
        assert set(agents.workflow_agents("/repo")) == {
            "claude-code", "cursor", "gemini"}
        assert "codex" in agents.project_agents()

    def test_the_base_argument_actually_reaches_the_scoped_set(self, sandbox):
        # Under shipped defaults the scoped and unscoped workflow sets are
        # identical — the only `project_scope: False` agent is antigravity, and
        # it is `skills_only` too, so materializing_agents has already dropped
        # it. That makes "pass base through" untestable by comparison alone:
        # replacing the argument with None changes nothing. So make an agent
        # that differs on scope and nothing else.
        cfg = config.load()
        cfg["agents"]["gemini"]["project_scope"] = False
        config.save(cfg)
        assert "gemini" in agents.workflow_agents()
        assert "gemini" not in agents.workflow_agents("/repo")
        assert "gemini" in agents.materializing_agents()
        assert "gemini" not in agents.materializing_agents("/repo")

    def test_the_codex_project_dotdir_is_declared_not_derived(self, sandbox,
                                                              monkeypatch,
                                                              tmp_path):
        # `scopes.agent_root` derives the repo dotdir from the user dir, which
        # is right for every agent whose user dir is fixed. Codex's is not: a
        # relocated CODEX_HOME would put the project copy in a dotless
        # `<repo>/moved/skills`, which is not Codex's repo-scope root, and put
        # that machine-local name into the *committed* project lock.
        monkeypatch.setenv("CODEX_HOME", str(tmp_path / "moved"))
        sdir = agents.known_agents()["codex"]["dir"]
        assert sdir == tmp_path / "moved" / "skills"
        assert agents.project_dotdir("codex", sdir) == ".codex"

    def test_every_other_agent_still_derives_its_project_dotdir(self, sandbox):
        # The declaration is the exception, not the rule — an agent someone
        # adds by hand in config.json has no `project_dir` and must still land
        # under the name it uses at home.
        known = agents.known_agents()
        assert agents.project_dotdir("claude-code", known["claude-code"]["dir"]) \
            == ".claude"
        assert agents.project_dotdir("cursor", known["cursor"]["dir"]) == ".cursor"
        assert known["claude-code"]["project_dir"] == ""

    @pytest.mark.parametrize("bad", ["../../etc", "a/b", "/abs", ".", "..",
                                     "back\\slash"])
    def test_an_unsafe_declared_project_dir_falls_back_to_the_derived_name(
            self, sandbox, bad):
        # `config.json` is user-editable and the value is joined under the
        # project base, so a separator or a `..` would put the install outside
        # the repo. `scopes.ensure_in_base` catches an escape at install time,
        # but as a crash at the end of a command — and the sweeps that walk
        # project roots never reach it at all.
        cfg = config.load()
        cfg["agents"]["codex"]["project_dir"] = bad
        config.save(cfg)
        assert agents.project_dotdir(
            "codex", Path("/home/u/.codex/skills")) == ".codex"

    def test_a_safe_declared_project_dir_is_still_honoured(self, sandbox):
        # The validation must not swallow the feature it guards.
        cfg = config.load()
        cfg["agents"]["codex"]["project_dir"] = ".mycodex"
        config.save(cfg)
        assert agents.project_dotdir(
            "codex", Path("/opt/moved/skills")) == ".mycodex"

    def test_an_unknown_agent_falls_back_to_the_derived_name(self, sandbox):
        # Callers pass the name and the dir they already have; a name that is
        # not in the config must not raise, it must derive.
        assert agents.project_dotdir("zed", Path("/home/u/.zed/prompts")) == ".zed"

    def test_only_codex_dedupes_by_path(self, sandbox):
        # Gemini logs a conflict for a skill it sees twice; Codex collapses the
        # two entries on the resolved path and says nothing.
        assert agents.dedupes_by_path() == {"codex"}
        known = agents.known_agents()
        assert known["codex"]["dedupes_by_path"] is True
        assert known["gemini"]["dedupes_by_path"] is False

    def test_dedupes_by_path_is_configurable_off(self, sandbox):
        cfg = config.load()
        cfg["agents"]["codex"]["dedupes_by_path"] = False
        config.save(cfg)
        assert agents.dedupes_by_path() == set()

    def test_a_disabled_agent_does_not_dedupe(self, sandbox):
        # The set feeds a warning suppression, so a disabled agent leaking into
        # it would silence a warning for an agent that is not even a target.
        cfg = config.load()
        cfg["agents"]["codex"]["enabled"] = False
        config.save(cfg)
        assert agents.dedupes_by_path() == set()


class TestCheck:
    """`agents.check` names every unresolvable agent dir without raising.

    `known_agents` raises on the first one, which is what stops an install
    landing in `./skills`; doctor needs the list instead, keyed by agent so it
    can name the `agents.<name>.dir` key to edit.
    """

    def _set_dir(self, agent, value):
        cfg = config.load()
        cfg["agents"].setdefault(agent, {})["dir"] = value
        config.save(cfg)

    def test_defaults_resolve(self, sandbox, monkeypatch):
        # Codex's default is `${CODEX_HOME:-~/.codex}/skills`: a fallback is
        # present, so an unset CODEX_HOME must not count as broken.
        monkeypatch.delenv("CODEX_HOME", raising=False)
        assert agents.check() == []

    def test_unset_var_without_fallback_is_named_by_agent(self, sandbox,
                                                          monkeypatch):
        monkeypatch.delenv("BOOST_TEST_NOPE", raising=False)
        self._set_dir("cursor", "${BOOST_TEST_NOPE}/skills")
        bad = agents.check()
        assert [n for n, _e in bad] == ["cursor"]
        err = bad[0][1]
        assert "BOOST_TEST_NOPE is not set" in err.message
        assert err.hint and "${BOOST_TEST_NOPE:-" in err.hint
        # ...and it is the same row known_agents refuses on.
        with pytest.raises(BoostError):
            agents.known_agents()

    def test_a_set_var_or_a_fallback_resolves(self, sandbox, monkeypatch):
        monkeypatch.setenv("BOOST_TEST_SET", str(sandbox / "x"))
        monkeypatch.delenv("BOOST_TEST_NOPE", raising=False)
        self._set_dir("cursor", "${BOOST_TEST_SET}/skills")
        self._set_dir("windsurf", "${BOOST_TEST_NOPE:-~/.windsurf}/skills")
        assert agents.check() == []

    def test_every_bad_row_in_config_order(self, sandbox, monkeypatch):
        monkeypatch.delenv("BOOST_TEST_A", raising=False)
        monkeypatch.delenv("BOOST_TEST_B", raising=False)
        self._set_dir("windsurf", "${BOOST_TEST_A}/skills")
        self._set_dir("aider", "${BOOST_TEST_B}/skills")
        bad = agents.check()
        assert [n for n, _e in bad] == ["windsurf", "aider"]
        assert "BOOST_TEST_A" in bad[0][1].message
        assert "BOOST_TEST_B" in bad[1][1].message

    def test_a_disabled_agent_still_counts(self, sandbox, monkeypatch):
        # known_agents expands every row, enabled or not, so a disabled one
        # blocks commands just the same and must be named just the same.
        monkeypatch.delenv("BOOST_TEST_NOPE", raising=False)
        cfg = config.load()
        cfg["agents"]["cursor"].update(dir="${BOOST_TEST_NOPE}/skills",
                                       enabled=False)
        config.save(cfg)
        assert [n for n, _e in agents.check()] == ["cursor"]


class TestFormerLinkDirs:
    """Dirs boost linked into before an agent's dir was repointed."""

    def _set_dir(self, agent, d):
        cfg = config.load()
        cfg["agents"][agent]["dir"] = str(d)
        config.save(cfg)

    def test_none_on_a_default_config(self, sandbox):
        assert agents.former_link_dirs() == []
        assert agents.sweep_dirs() == list(agents.unlinking_agents().values())

    def test_a_repointed_default_dir_is_former(self, sandbox):
        self._set_dir("cursor", sandbox / "elsewhere")
        assert agents.former_link_dirs() == [
            ("cursor", sandbox / ".cursor" / "skills")]

    def test_a_remembered_dir_is_former_once_left(self, sandbox):
        first, second = sandbox / "one", sandbox / "two"
        self._set_dir("cursor", first)
        agents.remember_link_dir("cursor", first)
        agents.remember_link_dir("cursor", first)      # recorded once
        assert agents._remembered_link_dirs() == {"cursor": [str(first)]}
        self._set_dir("cursor", second)
        assert ("cursor", first) in agents.former_link_dirs()
        assert ("cursor", second) not in agents.former_link_dirs()

    def test_a_native_store_agent_s_dir_is_never_former(self, sandbox):
        gemini = agents.known_agents()["gemini"]["dir"]
        agents.remember_link_dir("cursor", gemini)
        assert all(d != gemini for _a, d in agents.former_link_dirs())

    def test_an_unreadable_record_is_no_record(self, sandbox):
        f = agents.link_dirs_path()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("[1, 2]", encoding="utf-8")
        assert agents._remembered_link_dirs() == {}
        f.write_text("{not json", encoding="utf-8")
        assert agents._remembered_link_dirs() == {}
        f.write_text('{"cursor": "nope", "x": ["/a", 3]}', encoding="utf-8")
        assert agents._remembered_link_dirs() == {"x": ["/a"]}


class TestSkillLinkIsWritten:
    """A skill's link is asked the question a rule's row is, against the set
    its install writes: linking agents at user scope, project agents at
    project scope."""

    @staticmethod
    def _set(agent, **flags):
        cfg = config.load()
        cfg["agents"][agent].update(flags)
        config.save(cfg)

    def test_user_scope_is_the_linking_set(self, sandbox):
        assert agents.materialization_is_written("skill", None, "cursor")
        assert not agents.materialization_is_written("skill", None,
                                                     "antigravity")
        assert not agents.materialization_is_written("skill", None, "gemini")
        assert agents.materialization_is_written("skill", None, None)

    def test_project_scope_is_the_project_set(self, sandbox):
        assert agents.materialization_is_written("skill", "/repo", "gemini")
        assert not agents.materialization_is_written(
            "skill", "/repo", "antigravity")

    def test_a_disabled_agent_is_not_written_and_says_why(self, sandbox):
        self._set("cursor", enabled=False)
        assert not agents.materialization_is_written("skill", None, "cursor")
        assert not agents.materialization_is_written("skill", "/r", "cursor")
        assert agents.materialization_skip_reason(
            "skill", None, "cursor") == agents.REASON_DISABLED
        assert agents.materialization_skip_reason(
            "skill", None, "claude-code") is None

    def test_a_skills_only_agent_is_never_skipped_for_being_skills_only(
            self, sandbox):
        """antigravity takes skills; its project refusal is scope, not kind."""
        assert agents.materialization_skip_reason(
            "skill", "/repo", "antigravity") == agents.REASON_NO_PROJECT_SCOPE
        assert agents.materialization_skip_reason(
            "rule", "/repo", "antigravity") == agents.REASON_SKILLS_ONLY
        self._set("antigravity", enabled=False)
        assert agents.materialization_skip_reason(
            "skill", None, "antigravity") == agents.REASON_DISABLED

    def test_an_unknown_agent_is_unconfigured(self, sandbox):
        assert agents.materialization_skip_reason(
            "skill", None, "nope") == agents.REASON_UNCONFIGURED
