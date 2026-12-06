# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""A personal Claude Code skill hides a project skill of the same name.

Claude Code resolves a name two scopes share "Enterprise over personal, and
personal over project" (code.claude.com/docs/en/skills): with ``deploy`` in
both ``~/.claude/skills`` and the project's ``.claude/skills``, ``/deploy``
runs the personal one. `install --local` still said "commit … to share this
with the team" for a copy that never ran on this machine, and `doctor` said
"1 project skill intact". Both now name the personal copy when it differs.
"""
from __future__ import annotations

import json

import pytest

from boost_cli.core import foreign, projectlock


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    d = tmp_path / "shadow-repo"
    (d / ".git").mkdir(parents=True)
    monkeypatch.chdir(d)
    return d.resolve()


def _said(r):
    return " ".join((r.out + r.err).split())


def _personal(name="brainstorming"):
    return foreign.claude_home() / "skills" / name


def _write_foreign(name="brainstorming", body="My own brainstorming."):
    d = _personal(name)
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: %s\ndescription: mine\n---\n\n%s\n" % (name, body),
        encoding="utf-8")
    return d


class TestInstallLocal:
    def test_a_differing_personal_skill_is_named(self, boost, tapped, repo):
        _write_foreign()
        said = _said(boost("install", "--local", "brainstorming"))
        assert ("Claude Code runs your personal ~/.claude/skills/"
                "brainstorming instead of this project copy") in said
        # Not boost's: the remedy is the directory, not `boost uninstall`.
        assert "rename or remove ~/.claude/skills/brainstorming" in said
        assert "uninstall" not in said

    def test_a_boost_installed_personal_skill_gets_the_uninstall(
            self, boost, tapped, repo):
        boost("install", "brainstorming")
        md = _personal() / "SKILL.md"
        md.write_text(md.read_text(encoding="utf-8") + "\nmy edit\n",
                      encoding="utf-8")
        said = _said(boost("install", "--local", "brainstorming"))
        assert "instead of this project copy" in said
        assert "`boost uninstall brainstorming --global`" in said

    def test_a_refused_link_is_not_told_to_uninstall(self, boost, tapped,
                                                     repo):
        # The user's own dir was there first, so the user install's link
        # was refused: a lock row exists, yet `uninstall --global` would
        # unlink other agents and leave this dir in place.
        _write_foreign()
        boost("install", "brainstorming")
        said = _said(boost("install", "--local", "brainstorming"))
        assert "instead of this project copy" in said
        assert "rename or remove ~/.claude/skills/brainstorming" in said
        assert "boost uninstall brainstorming --global" not in said

    def test_an_identical_personal_skill_says_nothing(self, boost, tapped,
                                                      repo):
        # The same text runs either way, so there is nothing to act on.
        boost("install", "brainstorming")
        said = _said(boost("install", "--local", "brainstorming"))
        assert "instead of this project copy" not in said

    def test_no_personal_skill_says_nothing(self, boost, tapped, repo):
        said = _said(boost("install", "--local", "brainstorming"))
        assert "instead of this project copy" not in said
        assert "to share this with the team" in said


class TestDoctor:
    def test_a_shadowed_project_skill_is_a_note_not_an_issue(
            self, boost, tapped, repo):
        boost("install", "--local", "brainstorming")
        clean = json.loads(boost("doctor", "--json", expect=None).out)
        _write_foreign()
        r = boost("doctor", "--json", expect=None)
        data = json.loads(r.out)
        rows = [c for c in data["checks"] if c["name"] == "project-shadow"]
        assert len(rows) == 1
        assert rows[0]["status"] == "info"
        assert "~/.claude/skills/brainstorming" in rows[0]["message"]
        # Deliberate overrides are what personal-over-project is for, so the
        # exit code is untouched.
        assert data.get("issues") == clean.get("issues")
        text = _said(boost("doctor", expect=None))
        assert ("Claude Code runs your personal ~/.claude/skills/"
                "brainstorming instead of this project copy") in text


class TestCore:
    def test_the_personal_dir_is_returned(self, boost, tapped, repo):
        boost("install", "--local", "brainstorming")
        entry = projectlock.get_skill(repo, "brainstorming")
        assert foreign.personal_shadow("brainstorming", repo, entry) is None
        mine = _write_foreign()
        assert foreign.personal_shadow("brainstorming", repo, entry) == mine

    def test_a_row_with_no_claude_copy_is_never_shadowed(
            self, boost, tapped, repo):
        boost("install", "--local", "brainstorming")
        entry = projectlock.get_skill(repo, "brainstorming")
        _write_foreign()
        others = dict(entry, materializations=[
            m for m in entry["materializations"]
            if m.get("agent") != foreign.CLAUDE])
        assert foreign.personal_shadow("brainstorming", repo, others) is None

    def test_a_personal_dir_without_skill_md_is_not_a_skill(
            self, boost, tapped, repo):
        boost("install", "--local", "brainstorming")
        entry = projectlock.get_skill(repo, "brainstorming")
        _personal().mkdir(parents=True)
        (_personal() / "notes.txt").write_text("x", encoding="utf-8")
        assert foreign.personal_shadow("brainstorming", repo, entry) is None

    def test_a_project_at_home_is_its_own_personal_dir(self, boost, tapped,
                                                      repo):
        # A repo rooted at ~ has ~/.claude/skills as its project dir too.
        boost("install", "--local", "brainstorming")
        entry = projectlock.get_skill(repo, "brainstorming")
        project = repo / next(m["path"] for m in entry["materializations"]
                              if m.get("agent") == foreign.CLAUDE)
        _personal().parent.mkdir(parents=True, exist_ok=True)
        _personal().symlink_to(project)
        (project / "SKILL.md").write_text("changed\n", encoding="utf-8")
        assert foreign.personal_shadow("brainstorming", repo, entry) is None
