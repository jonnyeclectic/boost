# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: the bound on one `gh api` code search, and how its expiry reads.

gh's own HTTP deadline is 60 s, and boost's subprocess bound was 120 s, so on
a network that accepts and never answers it was gh's deadline that fired and
its Go error that the user read. :data:`discovery.GH_SEARCH_TIMEOUT` is
boost's bound now; it must sit under gh's, or it never fires.
"""
from __future__ import annotations

import subprocess
import types

import pytest

from boost_cli.commands import configuration
from boost_cli.commands import discovery as discovery_cmd
from boost_cli.core import discovery, output, util


def test_the_bound_is_twenty_seconds_and_under_ghs_own_deadline():
    assert discovery.GH_SEARCH_TIMEOUT == 20
    assert 0 < discovery.GH_SEARCH_TIMEOUT < discovery.GH_OWN_DEADLINE == 60


class TestTimeoutHint:
    def test_names_the_bound_and_the_likely_cause(self):
        assert discovery.gh_timeout_hint(20) == (
            "GitHub did not answer within 20s — check the network or proxy")

    def test_a_fractional_bound_is_not_rounded_away(self):
        assert discovery.gh_timeout_hint(0.5).startswith(
            "GitHub did not answer within 0.5s")

    def test_local_terms_add_the_command_that_skips_the_wait(self):
        assert discovery.gh_timeout_hint(20, local_terms=["code", "review"]) \
            == ("GitHub did not answer within 20s — check the network or "
                "proxy; `boost discover --local code review` answers from "
                "the local index without the wait")

    def test_local_terms_are_shell_quoted(self):
        hint = discovery.gh_timeout_hint(20, local_terms=["code review"])
        assert ("`boost discover --local %s`" % util.shell_arg("code review")
                in hint)
        assert util.shell_arg("code review") != "code review"

    def test_one_line(self):
        assert "\n" not in discovery.gh_timeout_hint(20, local_terms=["x"])

    @pytest.mark.parametrize("seconds", [20, 0.5, 7])
    def test_the_number_and_its_unit_never_wrap_apart(self, seconds):
        # A BoostError hint is word-wrapped to the pane; at 40 columns
        # "20 s" split into "… within 20" and "s — check …".
        hint = discovery.gh_timeout_hint(seconds, local_terms=["x"])
        for width in range(8, 120):
            lines = output.wrap(hint, width)
            assert not any(ln.rstrip().endswith("%g" % seconds)
                           for ln in lines), (width, lines)


@pytest.fixture()
def gh_present(monkeypatch):
    monkeypatch.setattr("boost_cli.commands.discovery.shutil.which",
                        lambda c: "/usr/bin/gh")
    monkeypatch.setattr("boost_cli.commands.configuration.shutil.which",
                        lambda c: "/usr/bin/gh")


def _expire(calls):
    def run(cmd, **kw):
        calls.append(kw)
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
    return run


class TestSearchUsesTheBound:
    def test_the_bound_is_read_when_the_search_runs(self, gh_present,
                                                    monkeypatch):
        calls: list[dict] = []
        monkeypatch.setattr(discovery, "GH_SEARCH_TIMEOUT", 7)
        monkeypatch.setattr("boost_cli.commands.discovery.subprocess.run",
                            _expire(calls))
        assert discovery_cmd.github_skill_search("x") is None
        assert calls[0]["timeout"] == 7

    def test_expiry_reads_as_the_plain_line(self, gh_present, monkeypatch):
        monkeypatch.setattr(discovery, "GH_SEARCH_TIMEOUT", 7)
        monkeypatch.setattr("boost_cli.commands.discovery.subprocess.run",
                            _expire([]))
        discovery_cmd.github_skill_search("x")
        assert discovery_cmd.github_skill_search_hint() == (
            "GitHub did not answer within 7s — check the network or proxy")
        assert discovery_cmd.github_skill_search_timed_out() == 7
        assert "Command" not in discovery_cmd.github_skill_search_error()

    def test_the_next_search_starts_clean(self, gh_present, monkeypatch):
        monkeypatch.setattr("boost_cli.commands.discovery.subprocess.run",
                            _expire([]))
        discovery_cmd.github_skill_search("x")
        monkeypatch.setattr(
            "boost_cli.commands.discovery.subprocess.run",
            lambda cmd, **kw: types.SimpleNamespace(
                returncode=1, stdout="", stderr="gh: Not Found (HTTP 404)"))
        assert discovery_cmd.github_skill_search("x") is None
        assert discovery_cmd.github_skill_search_timed_out() is None
        assert discovery_cmd.github_skill_search_hint() == \
            "gh: Not Found (HTTP 404)"

    def test_mcp_says_the_plain_line_and_no_cli_flag(self, sandbox,
                                                     gh_present, monkeypatch):
        # The MCP tool has no --local; its reply must not name one.
        monkeypatch.setattr(discovery, "GH_SEARCH_TIMEOUT", 7)
        monkeypatch.setattr("boost_cli.commands.discovery.subprocess.run",
                            _expire([]))
        text, is_err = configuration._mcp_tool("boost_discover_github",
                                               {"query": "x"})
        assert is_err is True
        assert text == ("GitHub code search failed — GitHub did not answer "
                        "within 7s — check the network or proxy")
