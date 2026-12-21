# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: store.project_duplicates — a project skill a host reads twice.

Gemini CLI 0.61.0 reads ``<repo>/.gemini/skills`` then
``<repo>/.agents/skills``; one frontmatter ``name`` in both costs a "Skill
conflict detected" line every session, symlinks to one dir included. Codex
0.179.0 / 0.156.1 reads ``<repo>/.codex/skills`` and ``<repo>/.agents/skills``
and lists every copy to the model, collapsing only two paths to one file.

Each test asserts the whole record list, so a mutant that keeps the count
and changes a field still fails.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from boost_cli.core import store
from boost_cli.core.store import ProjectDuplicate

needs_symlinks = pytest.mark.skipif(os.name == "nt",
                                    reason="symlinks need privilege")


def _skill(d: Path, name: str | None = "x") -> Path:
    """A skill dir whose SKILL.md declares ``name`` (none when None)."""
    d.mkdir(parents=True, exist_ok=True)
    head = "name: %s\n" % name if name is not None else ""
    (d / "SKILL.md").write_text("---\n%sdescription: d\n---\nbody\n" % head,
                                encoding="utf-8")
    return d


def _entry(*rows: tuple[str, str]) -> dict:
    return {"materializations": [{"agent": a, "path": p} for a, p in rows]}


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    d = tmp_path / "repo"
    d.mkdir()
    return d


class TestGemini:
    """A name in both dirs warns, whatever the paths resolve to."""

    def test_one_name_in_both_dirs_is_one_duplicate(self, repo):
        _skill(repo / ".gemini" / "skills" / "x")
        _skill(repo / ".agents" / "skills" / "x")
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", ".gemini/skills/x"))}) == [
            ProjectDuplicate(name="x", agent="gemini", path=".gemini/skills/x",
                             other=".agents/skills/x", other_agent=None)]

    @needs_symlinks
    def test_both_links_to_one_dir_are_still_a_duplicate(self, repo):
        real = _skill(repo / "vendor" / "x")
        for d in (".gemini", ".agents"):
            (repo / d / "skills").mkdir(parents=True)
            (repo / d / "skills" / "x").symlink_to(real,
                                                   target_is_directory=True)
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", ".gemini/skills/x"))}) == [
            ProjectDuplicate("x", "gemini", ".gemini/skills/x",
                             ".agents/skills/x", None)]

    def test_another_frontmatter_name_is_no_duplicate(self, repo):
        _skill(repo / ".gemini" / "skills" / "x")
        _skill(repo / ".agents" / "skills" / "x", name="y")
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", ".gemini/skills/x"))}) == []

    def test_the_frontmatter_name_decides_not_the_lock_key(self, repo):
        """Gemini keys on what SKILL.md says, so a key that differs from it
        still collides."""
        _skill(repo / ".gemini" / "skills" / "x", name="Fancy X")
        _skill(repo / ".agents" / "skills" / "x", name="Fancy X")
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", ".gemini/skills/x"))}) == [
            ProjectDuplicate("x", "gemini", ".gemini/skills/x",
                             ".agents/skills/x", None)]

    def test_two_missing_names_never_match(self, repo):
        """Gemini CLI skips a SKILL.md with no name, so it loads neither."""
        _skill(repo / ".gemini" / "skills" / "x", name=None)
        _skill(repo / ".agents" / "skills" / "x", name=None)
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", ".gemini/skills/x"))}) == []

    def test_two_unclosed_frontmatters_never_match(self, repo):
        """Every field of an unclosed fence reads as absent, so neither
        declares a name to collide on."""
        for d in (".gemini", ".agents"):
            md = repo / d / "skills" / "x" / "SKILL.md"
            md.parent.mkdir(parents=True)
            md.write_text("---\nname: x\nbody\n", encoding="utf-8")
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", ".gemini/skills/x"))}) == []

    def test_an_agents_copy_with_no_skill_md_is_none(self, repo):
        _skill(repo / ".gemini" / "skills" / "x")
        (repo / ".agents" / "skills" / "x").mkdir(parents=True)
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", ".gemini/skills/x"))}) == []

    def test_boosts_own_copy_gone_is_the_missing_lines_not_this(self, repo):
        _skill(repo / ".agents" / "skills" / "x")
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", ".gemini/skills/x"))}) == []


class TestCodex:
    """Every copy is listed, but one file reached twice is listed once."""

    def test_two_files_are_one_duplicate(self, repo):
        _skill(repo / ".codex" / "skills" / "x")
        _skill(repo / ".agents" / "skills" / "x")
        assert store.project_duplicates(
            repo, {"x": _entry(("codex", ".codex/skills/x"))}) == [
            ProjectDuplicate("x", "codex", ".codex/skills/x",
                             ".agents/skills/x", None)]

    @needs_symlinks
    def test_one_file_reached_twice_is_none(self, repo):
        real = _skill(repo / "vendor" / "x")
        for d in (".codex", ".agents"):
            (repo / d / "skills").mkdir(parents=True)
            (repo / d / "skills" / "x").symlink_to(real,
                                                   target_is_directory=True)
        assert store.project_duplicates(
            repo, {"x": _entry(("codex", ".codex/skills/x"))}) == []

    @needs_symlinks
    def test_boosts_copy_linking_to_the_agents_one_is_none(self, repo):
        theirs = _skill(repo / ".agents" / "skills" / "x")
        (repo / ".codex" / "skills").mkdir(parents=True)
        (repo / ".codex" / "skills" / "x").symlink_to(
            theirs, target_is_directory=True)
        assert store.project_duplicates(
            repo, {"x": _entry(("codex", ".codex/skills/x"))}) == []

    def test_another_frontmatter_name_is_no_duplicate(self, repo):
        _skill(repo / ".codex" / "skills" / "x")
        _skill(repo / ".agents" / "skills" / "x", name="y")
        assert store.project_duplicates(
            repo, {"x": _entry(("codex", ".codex/skills/x"))}) == []


class TestWhichRowsAreAsked:
    def test_no_agents_dir_costs_no_row_work(self, repo, monkeypatch):
        """One stat for the dir, then nothing: no SKILL.md is stat'd or read
        and no row path is resolved."""
        _skill(repo / ".gemini" / "skills" / "x")
        _skill(repo / ".codex" / "skills" / "x")

        def refuse(*_a, **_k):
            raise AssertionError("a row was asked with no .agents/skills")
        monkeypatch.setattr(store.scopes, "resolve_in_base", refuse)
        monkeypatch.setattr(store, "read_skill_meta", refuse)
        monkeypatch.setattr(Path, "is_file", refuse)
        monkeypatch.setattr(os.path, "realpath", refuse)
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", ".gemini/skills/x"),
                               ("codex", ".codex/skills/x"))}) == []

    def test_a_file_where_the_agents_dir_belongs_is_none(self, repo):
        _skill(repo / ".gemini" / "skills" / "x")
        (repo / ".agents").mkdir()
        (repo / ".agents" / "skills").write_text("x", encoding="utf-8")
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", ".gemini/skills/x"))}) == []

    @pytest.mark.parametrize("agent", ["claude-code", "cursor", "windsurf",
                                       "antigravity", "extra"])
    def test_an_agent_reading_no_agents_dir_is_never_flagged(self, repo,
                                                             agent):
        """Claude Code does not read it, Cursor dedups silently, Windsurf is
        unverified, and a hand-added agent is no measured host."""
        _skill(repo / ".mine" / "skills" / "x")
        _skill(repo / ".agents" / "skills" / "x")
        assert store.project_duplicates(
            repo, {"x": _entry((agent, ".mine/skills/x"))}) == []

    def test_a_row_escaping_the_repo_is_not_followed(self, repo, tmp_path):
        _skill(tmp_path / "outside" / "x")
        _skill(repo / ".agents" / "skills" / "x")
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", "../outside/x"))}) == []

    @pytest.mark.parametrize("path", [None, "", 3, ".gemini/skills/.."])
    def test_a_row_naming_no_skill_dir_is_skipped(self, repo, path):
        """A committed path is input: ``..`` as its leaf would compare
        ``.gemini`` with ``.agents`` themselves, which both hold a SKILL.md
        here."""
        _skill(repo / ".agents" / "skills" / "x")
        _skill(repo / ".agents")
        _skill(repo / ".gemini" / "skills")
        _skill(repo / ".gemini")
        assert store.project_duplicates(
            repo, {"x": {"materializations": [
                {"agent": "gemini", "path": path}]}}) == []

    def test_an_entry_with_no_rows_is_none(self, repo):
        _skill(repo / ".agents" / "skills" / "x")
        assert store.project_duplicates(repo, {"x": {}}) == []
        assert store.project_duplicates(
            repo, {"x": {"materializations": None}}) == []

    def test_records_come_by_name_then_agent(self, repo):
        for name in ("b", "a"):
            for d in (".gemini", ".codex", ".agents"):
                _skill(repo / d / "skills" / name, name=name)
        skills = {n: _entry(("gemini", ".gemini/skills/%s" % n),
                            ("codex", ".codex/skills/%s" % n))
                  for n in ("b", "a")}
        assert store.project_duplicates(repo, skills) == [
            ProjectDuplicate("a", "codex", ".codex/skills/a",
                             ".agents/skills/a", None),
            ProjectDuplicate("a", "gemini", ".gemini/skills/a",
                             ".agents/skills/a", None),
            ProjectDuplicate("b", "codex", ".codex/skills/b",
                             ".agents/skills/b", None),
            ProjectDuplicate("b", "gemini", ".gemini/skills/b",
                             ".agents/skills/b", None)]


class TestBoostsOwnAgentsCopy:
    """`agents.<a>.project_dir = .agents` puts one of boost's own rows there."""

    def test_gemini_still_conflicts_with_boosts_codex_copy(self, repo):
        _skill(repo / ".gemini" / "skills" / "x")
        _skill(repo / ".agents" / "skills" / "x")
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", ".gemini/skills/x"),
                               ("codex", ".agents/skills/x"))}) == [
            ProjectDuplicate("x", "gemini", ".gemini/skills/x",
                             ".agents/skills/x", "codex")]

    def test_codex_lists_boosts_gemini_copy_beside_its_own(self, repo):
        _skill(repo / ".codex" / "skills" / "x")
        _skill(repo / ".agents" / "skills" / "x")
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", ".agents/skills/x"),
                               ("codex", ".codex/skills/x"))}) == [
            ProjectDuplicate("x", "codex", ".codex/skills/x",
                             ".agents/skills/x", "gemini")]

    def test_a_row_is_never_compared_with_itself(self, repo):
        _skill(repo / ".agents" / "skills" / "x")
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", ".agents/skills/x"),
                               ("codex", ".agents/skills/x"))}) == []
