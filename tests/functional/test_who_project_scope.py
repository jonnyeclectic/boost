# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""``boost who SKILL`` sees a skill installed ``--local``, as list and info do.

A project skill is recorded only in the repo's own lock, and ``who`` read the
user lock alone: in the same repo where ``list`` showed the skill under
"project skills" and ``info`` said "[installed in this project]", ``who`` said
"is not installed" and ``--json`` gave ``installed: false``.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from boost_cli.core import paths


@pytest.fixture()
def project(boost, tapped, monkeypatch):
    proj = paths.home() / "code" / "proj"
    (proj / ".git").mkdir(parents=True)
    monkeypatch.chdir(proj)
    boost("install", "tdd-workflow", "--local")
    return proj


def _forget_journal(boost):
    """A cloned repo: the skill is committed, this machine never journaled it.

    One unrelated event stays, so the empty state is the "N events, none for
    it" branch rather than the generic empty journal.
    """
    paths.pulse_path().unlink()
    boost("install", "brainstorming")


def test_json_reports_a_project_install_as_installed(boost, project):
    data = json.loads(boost("who", "tdd-workflow", "--json").out)
    assert data["installed"] is True
    assert data["kind"] == "skill"
    assert data["scope"] == "project"
    assert [e["subject"] for e in data["events"]] == ["tdd-workflow"]


def test_text_view_has_the_installed_row(boost, project):
    r = boost("who", "tdd-workflow")
    assert re.search(r"installed\s+v\S+ from fixture-tap \(in this project\)",
                     r.out), r.out


def test_no_journal_activity_reads_installed_in_this_project(boost, project):
    _forget_journal(boost)
    said = " ".join(boost("who", "tdd-workflow").out.split())
    assert ("'tdd-workflow' is installed in this project but has no journal "
            "activity (1 event in the journal)") in said
    assert "not installed" not in said
    data = json.loads(boost("who", "tdd-workflow", "--json").out)
    assert (data["installed"], data["kind"], data["scope"], data["events"]) == (
        True, "skill", "project", [])


def test_user_install_keeps_its_wording_and_says_user(boost, tapped):
    boost("install", "tdd-workflow")
    data = json.loads(boost("who", "tdd-workflow", "--json").out)
    assert (data["installed"], data["kind"], data["scope"]) == (
        True, "skill", "user")
    r = boost("who", "tdd-workflow")
    assert re.search(r"installed\s+v\S+ from fixture-tap\n", r.out), r.out


def test_not_installed_has_no_scope(boost, tapped):
    boost("install", "brainstorming")
    data = json.loads(boost("who", "tdd-workflow", "--json").out)
    assert (data["installed"], data["kind"], data["scope"]) == (
        False, None, None)


def test_a_tap_qualified_name_reads_as_it_did(boost, tapped):
    # `who` filters the journal by the name as typed, so a qualified name
    # matches no events; resolving it as installed is not this fix's to make.
    boost("install", "brainstorming")
    data = json.loads(boost("who", "fixture-tap:brainstorming", "--json").out)
    assert (data["installed"], data["kind"], data["scope"], data["events"]) == (
        False, None, None, [])


@pytest.fixture()
def local_rule(boost, sandbox, fixture_tap_src, tmp_path, monkeypatch):
    dest = tmp_path / "rule-tap"
    shutil.copytree(fixture_tap_src, dest)
    (dest / "rules").mkdir()
    (dest / "rules" / "tidy.mdc").write_text(
        "---\ndescription: Keep it tidy.\n---\n\n- keep it tidy\n",
        encoding="utf-8")
    for argv in (["add", "-A"], ["commit", "-qm", "rule"]):
        subprocess.run(["git", "-C", str(dest), *argv], check=True,
                       capture_output=True)
    boost("tap", dest)
    proj = paths.home() / "code" / "proj"
    (proj / ".git").mkdir(parents=True)
    monkeypatch.chdir(proj)
    boost("install", "tidy", "--local")
    return proj


@pytest.mark.parametrize("inside", [True, False])
def test_a_local_rule_has_the_scope_info_prints(boost, local_rule, inside,
                                                monkeypatch):
    if not inside:
        monkeypatch.chdir(paths.home())
    info = " ".join(boost("info", "tidy").out.split())
    assert "scope project" in info
    data = json.loads(boost("who", "tidy", "--json").out)
    assert (data["installed"], data["kind"], data["scope"]) == (
        True, "rule", "project")
