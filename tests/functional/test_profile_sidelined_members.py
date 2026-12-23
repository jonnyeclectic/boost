# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`profile diff` sees a profile member that is installed but sidelined.

`profile save` records the *active* set (`lockfile.split_sidelined`), and
`diff` counted a sidelined member as present: after `profile use lean` set a
skill aside, `profile diff full` and `profile diff lean` both printed "current
setup matches", while the skill `full` names was linked into no agent. Then
`profile use full` relinked it and reported nothing, in text or JSON.
"""
from __future__ import annotations

import json

import pytest

from boost_cli.core import agents, lockfile, paths


@pytest.fixture()
def lean(boost, tapped):
    """`full` = brainstorming + tdd-workflow; `lean` in use, which sidelined
    brainstorming."""
    boost("install", "brainstorming", "tdd-workflow")
    boost("profile", "save", "full")
    boost("uninstall", "brainstorming", "-y")
    boost("profile", "save", "lean")
    boost("install", "brainstorming")
    boost("profile", "use", "lean")
    assert lockfile.get_skill("brainstorming")["sidelined_by"] == "profile"


def test_diff_reports_a_sidelined_member(boost, lean):
    r = boost("profile", "diff", "full")
    assert "current setup matches" not in r.out
    assert ("~ brainstorming  (in profile, installed but sidelined by "
            "profile — unlinked)") in r.out
    assert json.loads(boost("profile", "diff", "full", "--json").out) == {
        "missing": [], "extras": [], "changed": [], "other_kind": {},
        "sidelined": ["brainstorming"]}


def test_the_profile_in_use_still_matches(boost, lean):
    # brainstorming is not a `lean` member, so being set aside is the match.
    assert "current setup matches profile lean" in boost(
        "profile", "diff", "lean").out
    assert json.loads(boost("profile", "diff", "lean", "--json").out)[
        "sidelined"] == []


def test_use_says_which_skills_it_relinked(boost, lean):
    r = boost("profile", "use", "full")
    assert ("relinked 1 sidelined skill the profile names: brainstorming"
            in r.out)
    assert "switched to profile full" in r.out
    assert (paths.home() / ".claude" / "skills" / "brainstorming").is_symlink()
    assert "current setup matches profile full" in boost(
        "profile", "diff", "full").out


def test_use_json_lists_the_relinked(boost, lean):
    r = json.loads(boost("profile", "use", "full", "--json").out)
    assert r["relinked"] == ["brainstorming"]
    # Once relinked it is part of the setup: a repeat relinks nothing.
    r = json.loads(boost("profile", "use", "full", "--json").out)
    assert r["relinked"] == []
    assert "relinked" not in boost("profile", "use", "full").out


def test_focus_sidelined_member_counts_too(boost, tapped):
    boost("install", "brainstorming", "tdd-workflow")
    boost("profile", "save", "full")
    boost("focus", "tdd-workflow")
    assert lockfile.get_skill("brainstorming")["sidelined_by"] == "focus"
    assert ("~ brainstorming  (in profile, installed but sidelined by "
            "focus — unlinked)") in boost("profile", "diff", "full").out


def test_a_member_no_agent_would_take_is_not_called_relinked(boost, lean):
    # Every linking agent's slot holds the user's own directory, so `use`
    # makes no link (each refusal is a warning on stderr) -- naming the
    # skill "relinked" claimed a link that is not there.
    for adir in agents.linking_agents().values():
        (adir / "brainstorming").mkdir(parents=True)
    r = json.loads(boost("profile", "use", "full", "--json").out)
    assert r["relinked"] == []
    assert not any((adir / "brainstorming").is_symlink()
                   for adir in agents.linking_agents().values())
