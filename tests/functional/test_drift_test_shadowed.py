# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`drift` and `test` say a skill is shadowed when an agent loads another copy.

With ``~/.claude/skills/<name>`` swapped for a personal directory, Claude Code
loads that directory, and `verify`, `doctor`, `sync --diff` and `health` all
flag it. `drift` called the skill ``in-sync`` and `test` gave it PASS (exit 0),
so a CI gate on `boost test` or a script reading `drift --json` missed a skill
the agent no longer loads.
"""
from __future__ import annotations

import json

import pytest

from boost_cli.core import agents, paths

NAME = "brainstorming"


def _shadow(agent: str = "claude-code"):
    link = agents.linking_agents()[agent] / NAME
    link.unlink()
    link.mkdir()
    (link / "SKILL.md").write_text(
        "---\nname: %s\ndescription: my own copy\n---\n\nHaiku only.\n" % NAME,
        encoding="utf-8")
    return link


@pytest.fixture()
def shadowed(installed):
    return _shadow()


def test_drift_says_shadowed_with_the_remedy(boost, shadowed):
    r = boost("drift")
    assert "in-sync" not in r.out
    assert "shadowed" in r.out
    assert "move or delete ~/.claude/skills/brainstorming, then boost sync" \
        in r.out
    [row] = json.loads(boost("drift", "--json").out)["skills"]
    assert (row["name"], row["status"], row["hint"]) == (
        NAME, "shadowed",
        "move or delete ~/.claude/skills/brainstorming, then boost sync")


def test_drift_names_every_agent_that_is_shadowed(boost, shadowed):
    _shadow("cursor")
    [row] = json.loads(boost("drift", NAME, "--json").out)["skills"]
    assert row["status"] == "shadowed"
    assert row["hint"] == (
        "move or delete ~/.claude/skills/brainstorming, "
        "~/.cursor/skills/brainstorming, then boost sync")


def test_content_drift_outranks_the_shadow(boost, shadowed):
    from boost_cli.core import store
    with (store.skill_store_dir(NAME) / "SKILL.md").open(
            "a", encoding="utf-8") as f:
        f.write("edited\n")
    [row] = json.loads(boost("drift", "--json").out)["skills"]
    assert row["status"] == "local-edits"


def test_test_fails_a_shadowed_skill(boost, shadowed):
    r = boost("test", expect=1)
    flat = " ".join(r.out.split())
    assert "brainstorming FAIL shadowed" in flat
    assert ("brainstorming: replaced for claude-code — it loads "
            "~/.claude/skills/brainstorming, not the attested copy; move or "
            "delete it, then run `boost sync`") in flat
    assert "0 passed, 1 failed" in flat
    doc = json.loads(boost("test", "--json", expect=1).out)
    [res] = doc["skills"]
    assert (res["ok"], res["failed"]) == (False, ["shadowed"])
    assert res["replaced_links"] == [
        {"agent": "claude-code", "path": "~/.claude/skills/brainstorming"}]
    assert (doc["passed"], doc["failed"], doc["ok"]) == (0, 1, False)


def test_an_intact_install_still_passes_both(boost, installed):
    assert "in-sync" in boost("drift").out
    doc = json.loads(boost("test", "--json").out)
    assert doc["skills"][0]["failed"] == []
    assert "replaced_links" not in doc["skills"][0]


def test_the_remedy_clears_both(boost, shadowed):
    import shutil
    shutil.rmtree(shadowed)
    boost("sync")
    assert "in-sync" in boost("drift").out
    boost("test")


def test_a_project_row_does_not_answer_for_the_users_agent_dirs(
        boost, tapped, monkeypatch):
    proj = paths.home() / "code" / "proj"
    (proj / ".git").mkdir(parents=True)
    monkeypatch.chdir(proj)
    boost("install", NAME, "--local")
    (agents.linking_agents()["claude-code"] / NAME).mkdir(parents=True)
    doc = json.loads(boost("test", "--json").out)
    assert doc["skills"][0]["failed"] == []
    assert all(r["status"] != "shadowed"
               for r in json.loads(boost("drift", "--json").out)["skills"])


def _own_copy():
    """A personal dir in the slot of a skill boost unlinked on purpose."""
    link = agents.linking_agents()["claude-code"] / NAME
    assert not link.exists()
    link.mkdir()
    (link / "SKILL.md").write_text(
        "---\nname: %s\ndescription: mine\n---\n\nmine\n" % NAME,
        encoding="utf-8")


def _drift_row(boost) -> dict:
    return next(r for r in json.loads(boost("drift", "--json").out)["skills"]
                if r["name"] == NAME)


def _test_row(boost) -> dict:
    return next(r for r in json.loads(boost("test", "--json").out)["skills"]
                if r["name"] == NAME)


@pytest.mark.parametrize("set_aside", ["quarantine", "focus"])
def test_a_skill_set_aside_on_purpose_is_not_shadowed(boost, tapped,
                                                       set_aside):
    # Quarantine holds the copy aside and focus sidelines it: boost unlinked
    # it, doctor and `sync --diff` call the machine healthy, and sync will not
    # relink it -- so "move or delete it, then boost sync" only deleted the
    # user's own directory, and `boost test` failed the run for it.
    boost("install", NAME, "tdd-workflow")
    if set_aside == "quarantine":
        boost("quarantine", NAME)
    else:
        boost("focus", "tdd-workflow")
    before = _drift_row(boost)
    _own_copy()
    assert _drift_row(boost) == before
    assert before["status"] != "shadowed"
    row = _test_row(boost)
    assert (row["ok"], row["failed"]) == (True, [])
    assert "replaced_links" not in row
    assert "shadowed" not in boost("test").out
