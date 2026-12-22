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
                             other=".agents/skills/x", other_agent=None,
                             other_row=None)]

    @needs_symlinks
    def test_both_links_to_one_dir_are_still_a_duplicate(self, repo):
        """And the `.agents` copy is boost's own row reached again, so it
        is never called another installer's."""
        real = _skill(repo / "vendor" / "x")
        for d in (".gemini", ".agents"):
            (repo / d / "skills").mkdir(parents=True)
            (repo / d / "skills" / "x").symlink_to(real,
                                                   target_is_directory=True)
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", ".gemini/skills/x"))}) == [
            ProjectDuplicate("x", "gemini", ".gemini/skills/x",
                             ".agents/skills/x", "gemini",
                             ".gemini/skills/x")]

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
                             ".agents/skills/x", None, None)]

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

    @pytest.mark.parametrize("host", ["gemini", "codex"])
    def test_boosts_own_copy_gone_is_the_missing_lines_not_this(self, repo,
                                                                host):
        _skill(repo / ".agents" / "skills" / "x")
        (repo / (".%s" % host) / "skills" / "x").mkdir(parents=True)
        assert store.project_duplicates(
            repo, {"x": _entry((host, ".%s/skills/x" % host))}) == []


class TestCodex:
    """Every copy is listed, but one file reached twice is listed once."""

    def test_two_files_are_one_duplicate(self, repo):
        _skill(repo / ".codex" / "skills" / "x")
        _skill(repo / ".agents" / "skills" / "x")
        assert store.project_duplicates(
            repo, {"x": _entry(("codex", ".codex/skills/x"))}) == [
            ProjectDuplicate("x", "codex", ".codex/skills/x",
                             ".agents/skills/x", None, None)]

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
        monkeypatch.setattr(store, "read_skill_text", refuse)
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
                             ".agents/skills/a", None, None),
            ProjectDuplicate("a", "gemini", ".gemini/skills/a",
                             ".agents/skills/a", None, None),
            ProjectDuplicate("b", "codex", ".codex/skills/b",
                             ".agents/skills/b", None, None),
            ProjectDuplicate("b", "gemini", ".gemini/skills/b",
                             ".agents/skills/b", None, None)]


class TestBoostsOwnAgentsCopy:
    """`agents.<a>.project_dir = .agents` puts one of boost's own rows there."""

    def test_gemini_still_conflicts_with_boosts_codex_copy(self, repo):
        _skill(repo / ".gemini" / "skills" / "x")
        _skill(repo / ".agents" / "skills" / "x")
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", ".gemini/skills/x"),
                               ("codex", ".agents/skills/x"))}) == [
            ProjectDuplicate("x", "gemini", ".gemini/skills/x",
                             ".agents/skills/x", "codex",
                             ".agents/skills/x")]

    def test_codex_lists_boosts_gemini_copy_beside_its_own(self, repo):
        _skill(repo / ".codex" / "skills" / "x")
        _skill(repo / ".agents" / "skills" / "x")
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", ".agents/skills/x"),
                               ("codex", ".codex/skills/x"))}) == [
            ProjectDuplicate("x", "codex", ".codex/skills/x",
                             ".agents/skills/x", "gemini",
                             ".agents/skills/x")]

    def test_a_row_is_never_compared_with_itself(self, repo):
        _skill(repo / ".agents" / "skills" / "x")
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", ".agents/skills/x"),
                               ("codex", ".agents/skills/x"))}) == []


def _md(d: Path, text: str) -> Path:
    """A skill dir whose SKILL.md is ``text``, byte for byte."""
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_bytes(text.encode("utf-8"))
    return d


#: SKILL.md files, and whether each host loads one: every row measured
#: 2026-12-21 with `gemini skills list --all` (Gemini CLI 0.61.0, trusted
#: folder) and `skills/list` over `codex app-server` (Codex 0.179.0). A host
#: that skips the file reads one copy at most, so two of them are no
#: duplicate for it.
LOADS = {
    "plain": ("---\nname: x\ndescription: d\n---\nbody\n", True, True),
    "no description": ("---\nname: x\nversion: 1.0.0\n---\nbody\n",
                       False, False),
    "empty description": ("---\nname: x\ndescription:\n---\nbody\n",
                          True, False),
    "quoted empty description": ('---\nname: x\ndescription: ""\n---\n'
                                 'body\n', True, False),
    "blank description": ('---\nname: x\ndescription: "   "\n---\nbody\n',
                          True, False),
    "map description": ("---\nname: x\ndescription:\n  en: d\n---\nbody\n",
                        True, False),
    "list description": ("---\nname: x\ndescription:\n  - d\n---\nbody\n",
                         True, False),
    "only a nested description": ("---\nname: x\nmetadata:\n  description: d"
                                  "\n---\nbody\n", True, False),
    "byte-order mark": ("﻿---\nname: x\ndescription: d\n---\nbody\n",
                        False, False),
    "opening fence with a trailing space": (
        "--- \nname: x\ndescription: d\n---\nbody\n", False, True),
    "indented opening fence": ("  ---\nname: x\ndescription: d\n---\nbody\n",
                               False, True),
    "closed by ...": ("---\nname: x\ndescription: d\n...\nbody\n",
                      False, False),
    "closed by ----": ("---\nname: x\ndescription: d\n----\nbody\n",
                       True, False),
    "indented closing fence": ("---\nname: x\ndescription: d\n  ---\nbody\n",
                               False, True),
    "CRLF": ("---\r\nname: x\r\ndescription: d\r\n---\r\nbody\r\n",
             True, True),
    "64-character name": ("---\nname: %s\ndescription: d\n---\nbody\n"
                          % ("n" * 64), True, True),
    "65-character name": ("---\nname: %s\ndescription: d\n---\nbody\n"
                          % ("n" * 65), True, False),
    "unclosed": ("---\nname: x\ndescription: d\nbody\n", False, False),
    "empty file": ("", False, False),
    "text before the fence": ("intro\n---\nname: x\ndescription: d\n---\n"
                              "body\n", False, False),
    "a name with a space": ("---\nname: Fancy X\ndescription: d\n---\n"
                            "body\n", True, True),
    # YAML boost's parser reads as text and Codex's refuses: "unknown
    # anchor", "unexpected end of stream", "duplicate field".
    "an alias for a description": ("---\nname: x\ndescription: *d\n---\n"
                                   "body\n", True, False),
    "an alias for a name": ("---\nname: *x\ndescription: d\n---\nbody\n",
                            True, False),
    "a quote left open": ('---\nname: x\ndescription: "d\n---\nbody\n',
                          True, False),
    "a key given twice": ("---\nname: x\ndescription: d\ndescription: e\n"
                          "---\nbody\n", True, False),
    "a single quote left open": ("---\nname: x\ndescription: 'd\n---\n"
                                 "body\n", True, False),
    "a quote left open across lines":('---\nname: x\ndescription: "d\n'
                                       '  e\n---\nbody\n', True, False),
    # "did not find expected key": the quote closes, in the next key.
    "a quote that closes in the next key's value": (
        '---\nname: x\ndescription: "d\nversion: "1.0"\n---\nbody\n',
        True, False),
    "a single quote that closes in the next key's value": (
        "---\nname: x\ndescription: 'd\nversion: '1.0'\n---\nbody\n",
        True, False),
    "a quoted name that closes in the next key": (
        '---\nname: "x\ndescription: "d"\n---\nbody\n', True, False),
    "quoted values then another key": (
        "---\nname: \"x\"\ndescription: 'd'\nversion: 1\n---\nbody\n",
        True, True),
    "a closed quote then a comment": (
        '---\nname: x\ndescription: "d" # c\n---\nbody\n', True, True),
    "an alias on the line after its key":("---\nname: x\ndescription:\n"
                                           "  *d\n---\nbody\n", True, False),
    # The same tests read off the value as written, not as boost's parser
    # leaves it: each of these loads in Codex, and 10 of 5,000 real files
    # have one of their shapes.
    "a quoted description that opens with **": (
        '---\nname: x\ndescription: "**d** e"\n---\nbody\n', True, True),
    "a quoted description that opens with an escaped quote": (
        '---\nname: x\ndescription: "\\"d\\" e"\n---\nbody\n', True, True),
    "a single-quoted description that opens with a double quote": (
        "---\nname: x\ndescription: '\"d\" e'\n---\nbody\n", True, True),
    "a folded description that opens with a quote": (
        '---\nname: x\ndescription: >\n  "d" e\n---\nbody\n', True, True),
    "a quote that closes on a later line": (
        '---\nname: x\ndescription: "d\n  e"\n---\nbody\n', True, True),
    "an escaped line break in a quote": (
        '---\nname: x\ndescription: "d\\\n  e"\n---\nbody\n', True, True),
    "two list items at the margin alike up to a colon": (
        "---\nname: x\ndescription: d\ntags:\n- a:b\n- a:c\n---\nbody\n",
        True, True),
    "a rule in the body": ("---\nname: x\ndescription: d\n---\nbody\n---\n"
                           "more\n", True, True),
}


class TestOnlyWhatTheHostLoads:
    """A copy the host skips is not a second copy, whatever its ``name``."""

    @pytest.mark.parametrize("host", ["gemini", "codex"])
    @pytest.mark.parametrize("variant", sorted(LOADS))
    def test_two_copies_count_only_if_the_host_loads_them(self, repo, host,
                                                          variant):
        text, gemini, codex = LOADS[variant]
        for d in (".%s" % host, ".agents"):
            _md(repo / d / "skills" / "x", text)
        want = [ProjectDuplicate("x", host, ".%s/skills/x" % host,
                                 ".agents/skills/x", None, None)]
        loads = gemini if host == "gemini" else codex
        assert store.project_duplicates(
            repo, {"x": _entry((host, ".%s/skills/x" % host))}) == (
            want if loads else [])

    @pytest.mark.parametrize("host", ["gemini", "codex"])
    @pytest.mark.parametrize("ours_ok", [True, False])
    def test_one_copy_the_host_skips_is_none(self, repo, host, ours_ok):
        """`gh skill install` writes a skill boost's tap ships without a
        description, beside boost's own copy, or the other way round."""
        ok, bad = LOADS["plain"][0], LOADS["no description"][0]
        _md(repo / (".%s" % host) / "skills" / "x", ok if ours_ok else bad)
        _md(repo / ".agents" / "skills" / "x", bad if ours_ok else ok)
        assert store.project_duplicates(
            repo, {"x": _entry((host, ".%s/skills/x" % host))}) == []


@needs_symlinks
class TestTheOwnerIsFoundByResolvedPath:
    """``.agents/skills`` linked to another dir boost writes is boost's copy.

    Linking ``.agents/skills`` to ``../.claude/skills`` is a common way to
    hand Claude Code's skills to other hosts. Matched by spelling, boost's
    claude-code copy read as another installer's, and deleting it as told
    deleted boost's own.
    """

    @staticmethod
    def _link(repo: Path, at: str, to: str) -> None:
        (repo / at).parent.mkdir(parents=True, exist_ok=True)
        (repo / at).symlink_to(to, target_is_directory=True)

    def test_agents_skills_linked_to_claudes_is_boosts_claude_copy(self,
                                                                   repo):
        for d in (".claude", ".gemini", ".codex"):
            _skill(repo / d / "skills" / "x")
        self._link(repo, ".agents/skills", "../.claude/skills")
        skills = {"x": _entry(("claude-code", ".claude/skills/x"),
                              ("gemini", ".gemini/skills/x"),
                              ("codex", ".codex/skills/x"))}
        assert store.project_duplicates(repo, skills) == [
            ProjectDuplicate("x", "codex", ".codex/skills/x",
                             ".agents/skills/x", "claude-code",
                             ".claude/skills/x"),
            ProjectDuplicate("x", "gemini", ".gemini/skills/x",
                             ".agents/skills/x", "claude-code",
                             ".claude/skills/x")]

    def test_a_link_to_the_judged_rows_own_copy_is_that_row(self, repo):
        """``.agents/skills -> ../.gemini/skills``: Gemini CLI reads boost's
        one copy twice, and no other row is it."""
        _skill(repo / ".gemini" / "skills" / "x")
        self._link(repo, ".agents/skills", "../.gemini/skills")
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", ".gemini/skills/x"))}) == [
            ProjectDuplicate("x", "gemini", ".gemini/skills/x",
                             ".agents/skills/x", "gemini",
                             ".gemini/skills/x")]

    def test_boosts_dir_linked_into_agents_skills_is_boosts(self, repo):
        """``.gemini/skills -> ../.agents/skills``, made after the install:
        the `.agents` copy is boost's gemini copy, which Codex lists beside
        its own."""
        _skill(repo / ".agents" / "skills" / "x")
        _skill(repo / ".codex" / "skills" / "x")
        self._link(repo, ".gemini/skills", "../.agents/skills")
        skills = {"x": _entry(("gemini", ".gemini/skills/x"),
                              ("codex", ".codex/skills/x"))}
        assert store.project_duplicates(repo, skills) == [
            ProjectDuplicate("x", "codex", ".codex/skills/x",
                             ".agents/skills/x", "gemini",
                             ".gemini/skills/x"),
            ProjectDuplicate("x", "gemini", ".gemini/skills/x",
                             ".agents/skills/x", "gemini",
                             ".gemini/skills/x")]

    def test_another_row_is_preferred_to_the_judged_one(self, repo):
        _skill(repo / ".claude" / "skills" / "x")
        self._link(repo, ".gemini/skills", "../.claude/skills")
        self._link(repo, ".agents/skills", "../.claude/skills")
        skills = {"x": _entry(("gemini", ".gemini/skills/x"),
                              ("claude-code", ".claude/skills/x"))}
        assert store.project_duplicates(repo, skills) == [
            ProjectDuplicate("x", "gemini", ".gemini/skills/x",
                             ".agents/skills/x", "claude-code",
                             ".claude/skills/x")]

    def test_a_link_out_of_boosts_rows_is_nobodys(self, repo):
        _skill(repo / ".gemini" / "skills" / "x")
        _skill(repo / "vendor" / "x")
        self._link(repo, ".agents/skills/x", "../../vendor/x")
        assert store.project_duplicates(
            repo, {"x": _entry(("gemini", ".gemini/skills/x"))}) == [
            ProjectDuplicate("x", "gemini", ".gemini/skills/x",
                             ".agents/skills/x", None, None)]

    def test_a_row_outside_the_repo_owns_nothing(self, repo):
        """A committed absolute path that happens to name the `.agents` copy
        is refused, as every lock path out of the repo is."""
        _skill(repo / ".gemini" / "skills" / "x")
        theirs = _skill(repo / ".agents" / "skills" / "x")
        skills = {"x": {"materializations": [
            {"agent": "gemini", "path": ".gemini/skills/x"},
            {"agent": "cursor", "path": str(theirs)},
            {"agent": "windsurf"}]}}
        assert store.project_duplicates(repo, skills) == [
            ProjectDuplicate("x", "gemini", ".gemini/skills/x",
                             ".agents/skills/x", None, None)]

    def test_a_row_whose_path_is_no_string_owns_nothing(self, repo):
        """A doctored lock can hold any JSON as a path: it owns nothing, and
        a list, which no dict can key, must not end the check."""
        _skill(repo / ".gemini" / "skills" / "x")
        _skill(repo / ".agents" / "skills" / "x")
        skills = {"x": {"materializations": [
            {"agent": "gemini", "path": ".gemini/skills/x"},
            {"agent": "cursor", "path": [".agents/skills/x"]}]}}
        assert store.project_duplicates(repo, skills) == [
            ProjectDuplicate("x", "gemini", ".gemini/skills/x",
                             ".agents/skills/x", None, None)]

    def test_each_row_is_resolved_once_per_call(self, repo, monkeypatch):
        """Both hosts read x twice, and the owner search resolves each of
        its three rows once, not once per duplicate. The main loop resolves
        each gemini and codex row for its own copy, so those are two."""
        from collections import Counter

        from boost_cli.core import scopes
        for d in (".claude", ".gemini", ".codex"):
            _skill(repo / d / "skills" / "x")
        self._link(repo, ".agents/skills", "../.claude/skills")
        asked: Counter = Counter()
        real = scopes.resolve_in_base

        def counting(base, rel):
            asked[rel] += 1
            return real(base, rel)

        monkeypatch.setattr(scopes, "resolve_in_base", counting)
        skills = {"x": _entry(("claude-code", ".claude/skills/x"),
                              ("gemini", ".gemini/skills/x"),
                              ("codex", ".codex/skills/x"))}
        assert len(store.project_duplicates(repo, skills)) == 2
        assert asked == {".claude/skills/x": 1, ".gemini/skills/x": 2,
                         ".codex/skills/x": 2}
