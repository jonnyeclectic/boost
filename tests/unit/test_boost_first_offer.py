# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: the `boost-first` consent flow in commands/configuration.py.

`_offer_boost_first` proposes the most invasive thing boost ships — standing
text in a file the user reads every session, in every project. Four properties
make that defensible, and none of them were pinned before this file existed:
the body is printed **in full** before the question, the answer **defaults to
No**, the offer is **scoped** to hosts where boost actually registered, and
`BOOST_NO_RULE` is checked **before** `out.confirm`.

That last one is not a style preference. `out.confirm` returns True whenever
`BOOST_ASSUME_YES` is set — and
the test fixtures set exactly that, as does every unattended provisioning
script. Move the guard below the confirm and the offer stops being an offer:
every existing `boost mcp register` test, and every CI run that ever calls it,
silently writes a managed block into a real `CLAUDE.md`.
"""
from __future__ import annotations

import os
import pathlib
import sys

import pytest

from boost_cli.commands import configuration
from boost_cli.core import builtin, lockfile, paths, rules, store
from boost_cli.errors import BoostError

RULE = builtin.BUILTIN_RULES[0]


@pytest.fixture
def offering(sandbox, monkeypatch):
    """A sandbox with the suppression guard lifted, so the offer can run.

    `sandbox` sets BOOST_NO_RULE=1 precisely so the rest of the suite never
    trips this path; a test that means to exercise it has to say so.
    """
    monkeypatch.delenv(configuration.NO_RULE_ENV, raising=False)
    monkeypatch.setattr("sys.argv", ["boost", "mcp", "register"])
    return sandbox


def _body_lines():
    return (builtin.source_dir() / (RULE + ".mdc")).read_text(
        encoding="utf-8").splitlines()


class TestTheEnvGuardIsCheckedBeforeConfirm:
    """The ordering that keeps an offer an offer. See the module docstring."""

    def test_boost_no_rule_suppresses_the_offer_entirely(
            self, sandbox, monkeypatch, capsys):
        monkeypatch.setenv(configuration.NO_RULE_ENV, "1")
        configuration._offer_boost_first(["claude"])
        assert capsys.readouterr().out == ""
        assert lockfile.get_rule(RULE) is None

    def test_the_guard_wins_over_assume_yes(self, sandbox, monkeypatch, capsys):
        # Both are set — exactly the fixture/CI configuration. If the guard
        # ever moves below `out.confirm`, BOOST_ASSUME_YES makes confirm return
        # True and this installs standing text without anyone being asked.
        monkeypatch.setenv(configuration.NO_RULE_ENV, "1")
        monkeypatch.setenv("BOOST_ASSUME_YES", "1")
        configuration._offer_boost_first(["claude", "gemini"])
        assert lockfile.get_rule(RULE) is None
        assert capsys.readouterr().out == ""

    def test_an_empty_value_does_not_suppress(self, offering, monkeypatch,
                                              capsys):
        # `os.environ.get(...)` is falsy for "", so an exported-but-empty
        # BOOST_NO_RULE must still offer. Pins the guard to truthiness rather
        # than mere presence.
        monkeypatch.setenv(configuration.NO_RULE_ENV, "")
        monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
        configuration._offer_boost_first(["claude"])
        assert RULE in capsys.readouterr().out


class TestTheOfferIsScopedToHostsBoostRegistered:
    """Naming `boost_search` to an agent without it advertises a phantom."""

    def test_no_hosts_no_offer(self, offering, capsys):
        configuration._offer_boost_first([])
        assert capsys.readouterr().out == ""

    def test_a_host_boost_does_not_map_yields_no_offer(self, offering, capsys):
        # AGENT_FOR_HOST has no "cursor" key, so the target set is empty even
        # though cursor is an enabled agent with a rules dir.
        configuration._offer_boost_first(["cursor"])
        assert capsys.readouterr().out == ""

    def test_claude_names_the_claude_context_file_and_no_other(
            self, offering, monkeypatch, capsys):
        monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
        configuration._offer_boost_first(["claude"])
        out = capsys.readouterr().out
        assert "CLAUDE.md" in out
        assert ".cursor" not in out and ".windsurf" not in out
        assert "GEMINI.md" not in out

    def test_gemini_names_gemini_md(self, offering, monkeypatch, capsys):
        monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
        configuration._offer_boost_first(["gemini"])
        out = capsys.readouterr().out
        assert "GEMINI.md" in out
        assert "CLAUDE.md" not in out

    def test_both_hosts_name_both_targets(self, offering, monkeypatch, capsys):
        monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
        configuration._offer_boost_first(["claude", "gemini"])
        out = capsys.readouterr().out
        assert "CLAUDE.md" in out and "GEMINI.md" in out


class TestEveryRegisteredHostIsOffered:
    """`boost mcp register` registers four hosts and offered the rule to two.

    Measured on origin/main: `boost mcp register --dry-run --host all
    --no-seed` listed argv for Claude Code, Gemini CLI, Antigravity CLI and
    Codex CLI, then offered the rule for CLAUDE.md and GEMINI.md only. An
    agy-only machine got no offer at all.
    """

    def test_every_host_maps_to_an_agent_that_writes_rules(self, sandbox):
        from boost_cli.core import agents, mcphost
        writers = set(agents.materializing_agents())
        for host in mcphost.hosts():
            assert builtin.AGENT_FOR_HOST.get(host) in writers, host

    def test_codex_is_offered_its_agents_md(self, offering):
        targets = configuration._boost_first_targets(["codex"])
        assert len(targets) == 1
        assert targets[0].endswith(str(pathlib.Path(".codex") / "AGENTS.md"))

    def test_agy_is_offered_the_gemini_md_it_reads(self, offering):
        targets = configuration._boost_first_targets(["agy"])
        assert len(targets) == 1
        assert targets[0].endswith(str(pathlib.Path(".gemini") / "GEMINI.md"))

    def test_agy_and_gemini_name_one_file_once(self, offering):
        assert (configuration._boost_first_targets(["agy", "gemini"])
                == configuration._boost_first_targets(["gemini"]))

    def test_all_four_hosts_name_three_files(self, offering):
        names = sorted(pathlib.Path(t).name for t in
                       configuration._boost_first_targets(
                           ["claude", "gemini", "agy", "codex"]))
        assert names == ["AGENTS.md", "CLAUDE.md", "GEMINI.md"]

    def test_accepting_for_codex_writes_agents_md_and_nothing_else(
            self, offering, capsys):
        configuration._offer_boost_first(["codex"], yes=True)
        agents_md = paths.home() / ".codex" / "AGENTS.md"
        assert RULE in agents_md.read_text(encoding="utf-8")
        assert not (paths.home() / ".claude" / "CLAUDE.md").exists()
        assert not (paths.home() / ".gemini" / "GEMINI.md").exists()


class TestThePreviewIsBuiltFromTheRuleInstallSet:
    """The printed paths come from `agents.materializing_agents()`.

    `enabled_agents()` is the wrong set for a *rule*: `skills_only` exists so
    an agent can take skills and not standing text, and the preview naming a
    path the install then refuses is a promise boost does not keep.
    AGENT_FOR_HOST maps every host to claude-code, gemini or codex, and all
    three materialize rules, so this is only observable by flipping the flag.
    """

    @staticmethod
    def _skills_only(agent):
        from boost_cli.core import config
        cfg = config.load()
        cfg["agents"][agent]["skills_only"] = True
        config.save(cfg)

    def test_a_skills_only_agent_is_dropped_from_the_preview(
            self, offering, monkeypatch, capsys):
        monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
        self._skills_only("gemini")
        configuration._offer_boost_first(["claude", "gemini"])
        out = capsys.readouterr().out
        assert "CLAUDE.md" in out          # still offered for the agent that takes it
        assert "GEMINI.md" not in out

    def test_a_wholly_skills_only_scope_makes_no_offer_at_all(
            self, offering, monkeypatch, capsys):
        # `targets` empty returns before anything is printed and before
        # `store.install` runs — so nothing is "refused", the question is
        # simply never asked.
        monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
        self._skills_only("claude-code")
        configuration._offer_boost_first(["claude"])
        assert capsys.readouterr().out == ""
        assert lockfile.get_rule(RULE) is None


class TestConsentIsRealRatherThanProcedural:
    def test_the_whole_body_is_printed_before_the_question(
            self, offering, monkeypatch, capsys):
        monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
        configuration._offer_boost_first(["claude"])
        out = capsys.readouterr().out
        lines = _body_lines()
        assert lines, "the shipped rule must not be empty"
        for line in lines:
            assert ("  | %s" % line) in out
        # Every line, not merely the first few — a truncating mutant dies here.
        assert out.count("  | ") == len(lines)

    def test_the_default_answer_is_no(self, offering, monkeypatch, capsys):
        # No BOOST_ASSUME_YES, no --yes in argv, stdin is not a tty: confirm
        # returns its `default`. If that default flipped to True this installs.
        monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
        configuration._offer_boost_first(["claude"])
        assert lockfile.get_rule(RULE) is None
        assert "Not installed" in capsys.readouterr().out

    def test_declining_still_shows_how_to_install_later(
            self, offering, monkeypatch, capsys):
        monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
        configuration._offer_boost_first(["claude"])
        assert ("boost install %s" % RULE) in capsys.readouterr().out

    def test_accepting_installs_and_shows_the_reversal_command(
            self, offering, capsys):
        configuration._offer_boost_first(["claude"])   # ASSUME_YES still set
        out = capsys.readouterr().out
        assert lockfile.get_rule(RULE) is not None
        assert ("boost uninstall %s" % RULE) in out


class TestTheYesFlagIsExplicit:
    """`boost mcp register -y` is the flag the decline hint names.

    The hint said "pass -y" while `boost mcp` rejected -y with rc 2. Now the
    parsed flag is threaded in as ``yes`` — and nothing else answers for it.
    """

    def test_yes_installs_and_still_prints_the_body_first(
            self, offering, monkeypatch, capsys):
        monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
        configuration._offer_boost_first(["claude"], yes=True)
        out = capsys.readouterr().out
        assert lockfile.get_rule(RULE) is not None
        assert out.count("  | ") == len(_body_lines())
        assert "Not installed" not in out

    def test_a_y_in_argv_alone_does_not_install(
            self, offering, monkeypatch, capsys):
        monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
        monkeypatch.setattr("sys.argv", ["boost", "mcp", "register", "-y"])
        configuration._offer_boost_first(["claude"])
        assert lockfile.get_rule(RULE) is None
        out = capsys.readouterr().out
        assert "pass -y or set BOOST_ASSUME_YES=1 to skip this prompt" in out
        assert "Not installed" in out


class TestInstallScopeMatchesTheConsentTargets:
    """The write must land in exactly the agents named on the consent screen.

    `_offer_boost_first` used to print a scoped target list but then call
    `store.install` with no `only_agents`, so it materialized into *every*
    enabled agent regardless of which hosts the offer named — a Gemini-only
    offer silently also wrote CLAUDE.md, Cursor and Windsurf rule files.
    """

    def test_claude_only_offer_writes_only_claude_code(self, offering, capsys):
        configuration._offer_boost_first(["claude"])
        materialized = {m["agent"] for m in lockfile.get_rule(RULE)["materializations"]}
        assert materialized == {"claude-code"}

    def test_gemini_only_offer_writes_only_gemini(self, offering, capsys):
        configuration._offer_boost_first(["gemini"])
        materialized = {m["agent"] for m in lockfile.get_rule(RULE)["materializations"]}
        assert materialized == {"gemini"}

    def test_both_hosts_write_both_and_nothing_else(self, offering, capsys):
        configuration._offer_boost_first(["claude", "gemini"])
        materialized = {m["agent"] for m in lockfile.get_rule(RULE)["materializations"]}
        assert materialized == {"claude-code", "gemini"}


class TestItNeverAsksTwice:
    def test_an_installed_rule_is_not_re_offered(self, offering, capsys):
        configuration._offer_boost_first(["claude"])
        assert lockfile.get_rule(RULE) is not None
        capsys.readouterr()
        configuration._offer_boost_first(["claude"])
        assert capsys.readouterr().out == ""


class TestTheOfferIsNonFatalByConstruction:
    """The user asked to register an MCP server. An optional extra must not
    turn that into a failure."""

    @pytest.mark.parametrize("exc", [BoostError("nope"), OSError("disk")])
    def test_an_install_failure_warns_rather_than_raises(
            self, offering, monkeypatch, capsys, exc):
        def boom(*_a, **_k):
            raise exc
        monkeypatch.setattr(store, "install", boom)
        configuration._offer_boost_first(["claude"])       # must not raise
        out = capsys.readouterr().out
        assert "could not install %s" % RULE in out
        assert "boost uninstall" not in out               # no false success

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="chmod can't make a directory unwritable on Windows")
    @pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                        reason="root ignores mode bits")
    def test_a_refused_write_is_not_reported_as_installed(self, offering, capsys):
        # An unwritable dir is recorded on the result rather than raised, so
        # the old `except` no longer saw it and "installed" was printed over
        # a GEMINI.md that was never written.
        gemini = paths.home() / ".gemini"
        gemini.mkdir(parents=True, exist_ok=True)
        gemini.chmod(0o500)
        try:
            configuration._offer_boost_first(["gemini"])
        finally:
            gemini.chmod(0o700)
        out = " ".join(capsys.readouterr().out.split())
        assert not (gemini / "GEMINI.md").exists()
        assert "installed %s" % RULE not in out
        assert "%s was not written anywhere yet" % RULE in out
        assert "not written: ~/.gemini is not writable" in out

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="chmod can't make a directory unwritable on Windows")
    @pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                        reason="root ignores mode bits")
    def test_a_refused_write_still_names_the_way_back(self, offering, capsys):
        # The docstring promises the reversal on every branch. The all-refused
        # one named neither way out of a rule the lock now holds.
        gemini = paths.home() / ".gemini"
        gemini.mkdir(parents=True, exist_ok=True)
        gemini.chmod(0o500)
        try:
            configuration._offer_boost_first(["gemini"])
        finally:
            gemini.chmod(0o700)
        out = " ".join(capsys.readouterr().out.split())
        assert "`boost sync` finishes it" in out
        assert "`boost uninstall %s` drops it" % RULE in out

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="chmod can't make a directory unwritable on Windows")
    @pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                        reason="root ignores mode bits")
    def test_a_partly_refused_write_names_the_agent_it_missed(
            self, offering, capsys):
        gemini = paths.home() / ".gemini"
        gemini.mkdir(parents=True, exist_ok=True)
        gemini.chmod(0o500)
        try:
            configuration._offer_boost_first(["claude", "gemini"])
        finally:
            gemini.chmod(0o700)
        out = " ".join(capsys.readouterr().out.split())
        assert "installed %s" % RULE in out
        assert "not written: ~/.gemini is not writable" in out

    def test_a_rule_missing_from_the_wheel_is_skipped_silently(
            self, offering, monkeypatch, capsys):
        # A wheel built without the package-data glob has no .mdc. That is a
        # packaging bug, but for the user it must read as "no offer", not as a
        # traceback out of `boost mcp register`.
        monkeypatch.setattr(builtin, "rule_is_available", lambda: False)
        configuration._offer_boost_first(["claude"])
        assert capsys.readouterr().out == ""
        assert lockfile.get_rule(RULE) is None


class TestAHostRegisteredLaterIsOfferedTheRule:
    """The rule used to stay with whichever hosts were registered first.

    Measured on a sandbox HOME: `boost mcp register -y --no-seed` with only
    `claude` on PATH installed boost-first into CLAUDE.md with
    ``only_agents: ["claude-code"]``. With gemini, agy and codex added, the
    same command registered all four and made no offer -- "installed" ended
    it -- so GEMINI.md and AGENTS.md never existed, and `boost sync` said
    everything was in sync.
    """

    @staticmethod
    def _block_count(path) -> int:
        from boost_cli.core import rules
        return path.read_text(encoding="utf-8").count(
            rules.BLOCK_START % RULE)

    def test_only_the_missing_files_are_offered(self, offering):
        configuration._offer_boost_first(["claude"], yes=True)
        names = sorted(pathlib.Path(t).name for t in
                       configuration._boost_first_targets(
                           ["claude", "gemini", "agy", "codex"]))
        assert names == ["AGENTS.md", "GEMINI.md"]

    def test_accepting_widens_the_install(self, offering, capsys):
        configuration._offer_boost_first(["claude"], yes=True)
        configuration._offer_boost_first(["claude", "gemini", "codex"],
                                         yes=True)
        rec = lockfile.get_rule(RULE)
        assert rec["only_agents"] == ["claude-code", "codex", "gemini"]
        home = paths.home()
        for rel in (".claude/CLAUDE.md", ".gemini/GEMINI.md",
                    ".codex/AGENTS.md"):
            assert self._block_count(home / rel) == 1, rel
        assert "could not install" not in capsys.readouterr().out

    def test_the_offer_says_what_it_already_covers(self, offering, capsys,
                                                   monkeypatch):
        configuration._offer_boost_first(["claude"], yes=True)
        capsys.readouterr()
        monkeypatch.setattr(configuration.out, "confirm",
                            lambda *a, **kw: False)
        configuration._offer_boost_first(["claude", "gemini"])
        flat = " ".join(capsys.readouterr().out.split())
        assert ("`%s`, is installed for claude-code; it can also go into"
                % RULE) in flat
        assert "GEMINI.md" in flat and "CLAUDE.md" not in flat
        assert lockfile.get_rule(RULE)["only_agents"] == ["claude-code"]

    def test_the_hosts_it_covers_are_not_asked_again(self, offering, capsys):
        configuration._offer_boost_first(["claude", "gemini"], yes=True)
        capsys.readouterr()
        configuration._offer_boost_first(["gemini", "agy", "claude"])
        assert capsys.readouterr().out == ""

    def test_an_install_with_no_declared_scope_covers_every_agent(
            self, offering, capsys):
        # `boost install boost-first` with no `--agent` records no narrowing:
        # it already fans out to every agent that takes rules.
        from boost_cli.core import catalog
        store.install(catalog.resolve_one(RULE))
        assert configuration._boost_first_targets(
            ["claude", "gemini", "agy", "codex"]) == []

    @pytest.mark.parametrize("flag", ["pinned", "quarantined"])
    def test_a_frozen_record_is_left_alone(self, offering, flag):
        configuration._offer_boost_first(["claude"], yes=True)
        rec = lockfile.get_rule(RULE)
        rec[flag] = True
        lockfile.set_rule(RULE, rec)
        assert builtin.rule_offer_agents(["gemini", "codex"]) == []

    def test_a_project_scope_copy_makes_no_user_offer(self, offering):
        rec = {"kind": "rule", "scope": "project", "base": "/somewhere",
               "only_agents": ["claude-code"], "materializations": []}
        lockfile.set_rule(RULE, rec)
        assert builtin.rule_offer_agents(["gemini"]) == []


class TestRuleOfferAgents:
    def test_nothing_installed_offers_every_mapped_agent(self, sandbox):
        assert builtin.rule_offer_agents(["codex", "agy", "claude"]) == [
            "claude-code", "codex", "gemini"]

    def test_a_host_with_no_agent_is_dropped(self, sandbox):
        assert builtin.rule_offer_agents(["cursor", "gemini"]) == ["gemini"]

    def test_no_hosts_nothing(self, sandbox):
        assert builtin.rule_offer_agents([]) == []

    def test_a_declared_scope_is_subtracted(self, sandbox):
        lockfile.set_rule(RULE, {"kind": "rule", "scope": "user",
                                 "only_agents": ["gemini"],
                                 "materializations": []})
        assert builtin.rule_offer_agents(["agy", "codex"]) == ["codex"]


class TestTheOfferFollowsClaudeConfigDir:
    """Claude Code 2.1.347 reads ``$CLAUDE_CONFIG_DIR/CLAUDE.md`` when the
    variable is set, and the install writes there (`rules.rule_target`), so
    the offer names that file rather than ``~/.claude/CLAUDE.md``."""

    def test_claude_is_offered_the_file_claude_code_reads(self, offering,
                                                          monkeypatch):
        from boost_cli.core import config
        work = offering / ".claude-work"
        config.set_value(rules.CLAUDE_CONFIG_KEY, str(work))
        assert configuration._boost_first_targets(["claude"]) == [
            str(work / "CLAUDE.md")]
        configuration._offer_boost_first(["claude"], yes=True)
        assert RULE in rules.block_names(
            (work / "CLAUDE.md").read_text(encoding="utf-8"))
        assert not (offering / ".claude" / "CLAUDE.md").exists()
