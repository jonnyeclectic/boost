# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""``core.boostfile`` — the Boostfile line grammar, parsed and rendered.

Exact values throughout: the grammar is a reproducibility contract, so a
parse that drops one option or a render that reorders one is the bug.
"""
from __future__ import annotations

import pytest

from boost_cli.core import boostfile
from boost_cli.errors import BoostError

SHA = "0123456789abcdef0123456789abcdef01234567"


class TestParseTap:
    @pytest.mark.parametrize("rest, want", [
        ("", ("", "")),
        ("  https://x/y  ", ("https://x/y", "")),
        ("/a path/with spaces", ("/a path/with spaces", "")),
        ("https://x/y --at %s" % SHA, ("https://x/y", SHA)),
        ("/a path/with spaces --at %s" % SHA, ("/a path/with spaces", SHA)),
        ("--at %s" % SHA, ("", SHA)),
        ("/p\t--at\t%s" % SHA, ("/p", SHA)),
    ])
    def test_url_and_pin(self, rest, want):
        assert boostfile.parse_tap(rest) == want

    def test_at_without_a_value(self):
        with pytest.raises(BoostError) as e:
            boostfile.parse_tap("https://x/y --at")
        assert e.value.message == "--at needs a commit SHA"

    def test_a_short_sha_is_refused(self):
        with pytest.raises(BoostError) as e:
            boostfile.parse_tap("https://x/y --at abc1234")
        assert e.value.message == ("--at needs a full 40-character commit "
                                   "SHA, got 'abc1234'")


class TestParseSkill:
    def test_a_bare_line(self):
        assert boostfile.parse_skill("t:n@1.0") == boostfile.SkillLine(
            tap="t", name="n", version="1.0")

    def test_owner_repo_and_no_version(self):
        line = boostfile.parse_skill("o/r:name")
        assert (line.tap, line.name, line.version) == ("o/r", "name", "")

    def test_unqualified(self):
        line = boostfile.parse_skill("name@2")
        assert (line.tap, line.name, line.version) == ("", "name", "2")

    def test_every_option(self):
        line = boostfile.parse_skill(
            "t:n@1", "--agent cursor --agent=claude-code --agent cursor --pin "
                     "--commit-pin %s --tag b --tag=#a" % SHA)
        assert line == boostfile.SkillLine(
            tap="t", name="n", version="1", local=False,
            agents=["cursor", "claude-code"], pin=True, commit_pin=SHA,
            tags=["a", "b"])

    def test_local_and_pin(self):
        line = boostfile.parse_skill("t:n", "--local --pin")
        assert (line.local, line.pin, line.agents) == (True, True, [])

    @pytest.mark.parametrize("spec, rest, message", [
        ("t:", "", "no skill name in 't:'"),
        ("t:@1", "", "no skill name in 't:@1'"),
        ("", "", "no skill name in ''"),
        ("t:n", "--locl", "unknown option '--locl'"),
        ("t:n", "-x", "unknown option '-x'"),
        ("t:n", "--local=yes", "unknown option '--local=yes'"),
        ("t:n", "stray", "unexpected 'stray'"),
        ("t:n", "--agent", "--agent needs a value"),
        ("t:n", "--agent=", "--agent needs a value"),
        ("t:n", "--tag", "--tag needs a value"),
        ("t:n", "--tag ##", "empty tag in '+##'"),
        ("t:n", "--commit-pin", "--commit-pin needs a value"),
        ("t:n", "--commit-pin abc",
         "--commit-pin needs a full 40-character commit SHA, got 'abc'"),
        ("t:n", "--local --tag x",
         "--tag applies to user-scope skills, not a --local one"),
        ("t:n", "--commit-pin %s --local" % SHA,
         "--commit-pin applies to user-scope skills, not a --local one"),
    ])
    def test_errors_name_the_token(self, spec, rest, message):
        with pytest.raises(BoostError) as e:
            boostfile.parse_skill(spec, rest)
        assert e.value.message == message


class TestRender:
    def test_tap_without_and_with_pin(self):
        assert boostfile.render_tap("t", "/p") == "tap t /p"
        assert boostfile.render_tap("t", "") == "tap t"
        assert boostfile.render_tap("t", "/p", SHA) == "tap t /p --at %s" % SHA

    def test_a_plain_skill(self):
        assert boostfile.render_skill({"tap": "t", "version": "1.0"}, "n") \
            == "skill t:n@1.0"
        assert boostfile.render_skill({"tap": "t"}, "n") == "skill t:n@0.0.0"

    def test_every_field_in_a_fixed_order(self):
        entry = {"tap": "t", "version": "1", "only_agents": ["cursor", "x"],
                 "pinned": True, "commit_pin": SHA, "tags": ["b", "a"]}
        assert boostfile.render_skill(entry, "n") == (
            "skill t:n@1 --agent cursor --agent x --pin --commit-pin %s "
            "--tag a --tag b" % SHA)

    def test_project_scope_carries_no_user_lock_fields(self):
        entry = {"tap": "t", "version": "1", "only_agents": ["cursor"],
                 "pinned": True, "commit_pin": SHA, "tags": ["a"]}
        assert boostfile.render_skill(entry, "n", local=True) == (
            "skill t:n@1 --local --agent cursor --pin")

    def test_unset_fields_write_nothing(self):
        entry = {"tap": "t", "version": "1", "only_agents": None,
                 "pinned": False, "commit_pin": "", "tags": []}
        assert boostfile.render_skill(entry, "n") == "skill t:n@1"

    @pytest.mark.parametrize("entry, local", [
        ({"tap": "t", "version": "1"}, False),
        ({"tap": "o/r", "version": "2.0", "only_agents": ["cursor"],
          "pinned": True, "commit_pin": SHA, "tags": ["a", "b"]}, False),
        ({"tap": "t", "version": "1", "only_agents": ["a", "b"],
          "pinned": True}, True),
    ])
    def test_render_then_parse_round_trips(self, entry, local):
        text = boostfile.render_skill(entry, "n", local=local)
        spec, _, rest = text.partition(" ")[2].partition(" ")
        line = boostfile.parse_skill(spec, rest)
        assert line == boostfile.SkillLine(
            tap=entry["tap"], name="n", version=entry["version"], local=local,
            agents=entry.get("only_agents") or [], pin=bool(entry.get("pinned")),
            commit_pin="" if local else entry.get("commit_pin", ""),
            tags=[] if local else entry.get("tags", []))


class TestRecordedSource:
    """A tap untapped since its skills were installed: the lock rows still
    say where it came from, and a `tap NAME` line with no URL cannot be
    replayed (`cannot parse tap spec`, or a same-named directory under the
    cwd tapped instead)."""

    OTHER = "fedcba9876543210fedcba9876543210fedcba98"

    def test_the_url_and_the_commit_every_row_shares(self):
        rows = [{"tap_url": "/src/fix", "commit": SHA},
                {"tap_url": "/src/fix", "commit": SHA}]
        assert boostfile.recorded_source(rows) == ("/src/fix", SHA)

    def test_rows_at_different_commits_pin_nothing(self):
        # No one tree holds every row; holding the tap at either would hold
        # it where the other skill was never installed from.
        rows = [{"tap_url": "/src/fix", "commit": SHA},
                {"tap_url": "/src/fix", "commit": self.OTHER}]
        assert boostfile.recorded_source(rows) == ("/src/fix", "")

    def test_a_row_without_a_commit_breaks_the_agreement(self):
        rows = [{"tap_url": "/src/fix", "commit": SHA}, {"tap_url": "/src/fix"}]
        assert boostfile.recorded_source(rows) == ("/src/fix", "")

    def test_the_first_recorded_url_wins_over_a_legacy_row(self):
        # A row written before `tap_url` existed has none to offer.
        rows = [{"commit": SHA}, {"tap_url": "https://x/a", "commit": SHA},
                {"tap_url": "https://x/b", "commit": SHA}]
        assert boostfile.recorded_source(rows) == ("https://x/a", SHA)

    def test_the_wheel_tap_is_not_a_url_a_boostfile_can_tap(self):
        rows = [{"tap_url": "builtin:boost", "commit": SHA}]
        assert boostfile.recorded_source(rows) == ("", "")

    def test_no_url_means_no_commit_either(self):
        # Rows from before `tap_url` was recorded: the line cannot be
        # replayed, and `tap NAME --at SHA` would check SHA out in whatever
        # directory under the cwd is called NAME.
        rows = [{"commit": SHA}, {"commit": SHA}]
        assert boostfile.recorded_source(rows) == ("", "")

    def test_a_short_commit_is_not_a_pin(self):
        # `--at` refuses anything but a full SHA on the way back in.
        rows = [{"tap_url": "/src/fix", "commit": "abc123"}]
        assert boostfile.recorded_source(rows) == ("/src/fix", "")

    def test_no_rows_no_source(self):
        assert boostfile.recorded_source([]) == ("", "")



class TestStateDrift:
    """A line whose skill is already installed: what it asks of the row
    (``--pin``, ``--commit-pin``, ``--tag``) that the row does not carry, each
    with the one command that puts it there. `bundle install` dropped all three
    and reported a clean reproduction."""

    OTHER = "fedcba9876543210fedcba9876543210fedcba98"

    def drift(self, rest, entry, **kw):
        return boostfile.state_drift(boostfile.parse_skill("t:n", rest),
                                     entry, **kw)

    def test_a_line_asking_nothing_never_drifts(self):
        assert self.drift("", {}) == []

    def test_a_pin_the_row_lacks(self):
        assert self.drift("--pin", {"pinned": False}) == [
            ("Boostfile pins it, installed copy is not pinned", "boost pin n")]
        assert self.drift("--pin", {}) == [
            ("Boostfile pins it, installed copy is not pinned", "boost pin n")]

    def test_a_pin_the_row_has(self):
        assert self.drift("--pin", {"pinned": True}) == []

    def test_the_scope_flag_rides_on_the_pin_commands(self):
        assert self.drift("--pin --local", {}, scope_flag="--local") == [
            ("Boostfile pins it, installed copy is not pinned",
             "boost pin n --local")]
        assert self.drift("--commit-pin %s" % SHA, {"commit": SHA},
                          scope_flag="--global") == [
            ("Boostfile commit-pins %s, installed copy is not commit-pinned"
             % SHA[:12], "boost pin --commit n --global")]

    def test_a_row_holding_more_than_the_line_is_not_drift(self):
        # The line states a floor: a pin or a tag the user added since is
        # theirs, and a line that does not mention it does not take it away.
        row = {"pinned": True, "commit_pin": SHA, "commit": SHA,
               "tags": ["a", "b"]}
        assert self.drift("", row) == []
        assert self.drift("--tag a", row) == []

    def test_a_commit_pin_the_installed_commit_can_take(self):
        assert self.drift("--commit-pin %s" % SHA, {"commit": SHA}) == [
            ("Boostfile commit-pins %s, installed copy is not commit-pinned"
             % SHA[:12], "boost pin --commit n")]

    def test_a_commit_pin_already_held(self):
        assert self.drift("--commit-pin %s" % SHA,
                          {"commit": SHA, "commit_pin": SHA}) == []

    def test_a_row_commit_pinned_elsewhere_says_where(self):
        assert self.drift("--commit-pin %s" % SHA,
                          {"commit": SHA, "commit_pin": self.OTHER}) == [
            ("Boostfile commit-pins %s, installed copy is commit-pinned at %s"
             % (SHA[:12], self.OTHER[:12]), "boost pin --commit n")]

    def test_a_commit_pin_naming_another_commit_has_no_command(self):
        # `boost pin --commit` freezes the commit installed, which is not the
        # one the line names; no command reaches it short of a reinstall.
        assert self.drift("--commit-pin %s" % SHA, {"commit": self.OTHER}) == [
            ("installed at %s, Boostfile commit-pins %s"
             % (self.OTHER[:12], SHA[:12]), "")]
        assert self.drift("--commit-pin %s" % SHA, {}) == [
            ("installed at no commit, Boostfile commit-pins %s" % SHA[:12],
             "")]

    def test_only_the_missing_tags_are_named(self):
        assert self.drift("--tag a --tag b --tag c", {"tags": ["b"]}) == [
            ("Boostfile tags it #a #c, installed copy does not carry them",
             "boost tag n +a +c")]
        assert self.drift("--tag team", {"tags": None}) == [
            ("Boostfile tags it #team, installed copy does not carry it",
             "boost tag n +team")]

    def test_tags_are_not_held_against_a_rule_or_workflow(self):
        # `boost tag` refuses anything but a skill, so the command it would
        # name could not run.
        for kind in ("rule", "workflow"):
            assert self.drift("--tag a", {}, kind=kind) == []
        assert self.drift("--tag a --pin", {}, kind="rule") == [
            ("Boostfile pins it, installed copy is not pinned", "boost pin n")]

    def test_every_gap_in_line_order(self):
        assert self.drift("--pin --commit-pin %s --tag a" % SHA,
                          {"commit": SHA}) == [
            ("Boostfile pins it, installed copy is not pinned", "boost pin n"),
            ("Boostfile commit-pins %s, installed copy is not commit-pinned"
             % SHA[:12], "boost pin --commit n"),
            ("Boostfile tags it #a, installed copy does not carry it",
             "boost tag n +a")]


class TestLineApplied:
    """The row a line leaves behind once it installs its skill, so a second
    line naming the same skill is held against what the first one wrote."""

    def test_the_line_state_lands_on_a_copy(self):
        entry = {"tap": "t", "tags": ["b"]}
        line = boostfile.parse_skill(
            "t:n", "--pin --commit-pin %s --tag a" % SHA)
        assert boostfile.line_applied(entry, line) == {
            "tap": "t", "pinned": True, "commit_pin": SHA, "tags": ["a", "b"]}
        assert entry == {"tap": "t", "tags": ["b"]}

    def test_a_line_asking_nothing_changes_nothing(self):
        entry = {"tap": "t", "pinned": False}
        assert boostfile.line_applied(entry, boostfile.parse_skill("t:n")) \
            == {"tap": "t", "pinned": False}

    def test_then_the_same_line_no_longer_drifts(self):
        line = boostfile.parse_skill("t:n", "--pin --commit-pin %s --tag a"
                                     % SHA)
        row = boostfile.line_applied({"commit": SHA}, line)
        assert boostfile.state_drift(line, row) == []


def test_the_grammar_constant_names_every_option():
    for opt in ("--at", "--local", "--agent", "--pin", "--commit-pin", "--tag"):
        assert opt in boostfile.GRAMMAR
