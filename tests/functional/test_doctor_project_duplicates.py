# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost doctor` names a project skill Gemini CLI or Codex reads twice.

Another installer (`gh skill`, `npx skills`) writes ``.agents/skills/<name>``.
Gemini CLI and Codex read that dir beside the ``.gemini/skills`` and
``.codex/skills`` copies `boost install --local` writes. So one skill reaches
each of them twice, and doctor called the repo healthy. The duplicate is an
issue and exits 1, like the user-scope ``duplicate-discovery``. Without the
other copy the report is the one it always was, byte for byte.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    d = tmp_path / "proj"
    d.mkdir()
    subprocess.run(["git", "init", "-q", str(d)], check=True)
    monkeypatch.chdir(d)
    return d


def _theirs(repo) -> None:
    d = repo / ".agents" / "skills" / "brainstorming"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: brainstorming\ndescription: another installer's\n---\n"
        "body\n", encoding="utf-8")


def test_another_installers_copy_is_an_issue_and_only_while_it_is_there(
        boost, tapped, repo):
    boost("install", "--local", "brainstorming")
    clean = boost("doctor")
    clean_json = boost("doctor", "--json")

    _theirs(repo)
    res = boost("doctor", expect=1)
    flat = " ".join(res.out.split())
    assert ("! project skill brainstorming is in two dirs Gemini CLI reads, "
            "boost's .gemini/skills/brainstorming and "
            ".agents/skills/brainstorming — Gemini CLI loads the .agents copy "
            "and warns \"Skill conflict detected\" each session; no boost "
            "command removes only its Gemini CLI copy, so keep boost's and "
            "remove .agents/skills/brainstorming with the installer that "
            "wrote it: that copy is the installer's, not boost's") in flat
    assert ("! project skill brainstorming is in two dirs Codex reads, "
            "boost's .codex/skills/brainstorming and "
            ".agents/skills/brainstorming — Codex lists both copies to the "
            "model; no boost command removes only its Codex copy, so keep "
            "boost's and remove .agents/skills/brainstorming with the "
            "installer that wrote it: that copy is the installer's, not "
            "boost's") in flat
    checks = json.loads(boost("doctor", "--json", expect=1).out)["checks"]
    assert [c["status"] for c in checks
            if c["name"] == "project-duplicate"] == ["issue", "issue"]

    shutil.rmtree(repo / ".agents")
    again = boost("doctor")
    assert (again.rc, again.out, again.err) == (clean.rc, clean.out,
                                                clean.err)
    assert boost("doctor", "--json").out == clean_json.out


def test_doctor_writes_nothing_into_agents_skills(boost, tapped, repo):
    """Detect only: the other installer's copy is left as it was."""
    boost("install", "--local", "brainstorming")
    _theirs(repo)
    md = repo / ".agents" / "skills" / "brainstorming" / "SKILL.md"
    before = md.read_bytes(), sorted(p.name for p in md.parent.parent.iterdir())
    boost("doctor", expect=1)
    assert (md.read_bytes(),
            sorted(p.name for p in md.parent.parent.iterdir())) == before
