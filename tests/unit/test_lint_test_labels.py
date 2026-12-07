# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost lint` and `boost test` say why, not just that.

`boost lint REGISTRY` scored the repo root `0/100 missing SKILL.md` with no
word about the five skills below it, and `boost test` filed a SKILL.md that
parsed fine but had no `name` under the `parses` check. `catalog.skill_globs`
finds the skills below a directory and spells the glob that lints them;
`util.parse_check` keeps `parses` for a file that does not parse and gives a
missing name its own label.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from boost_cli.core import catalog, util

FM = "---\nname: %s\ndescription: d\n---\n\n# body\n"


def _skill(root: Path, rel: str, name: str = "x") -> Path:
    d = root / rel
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(FM % name, encoding="utf-8")
    return d


def _q(root: Path) -> str:
    return util.shell_arg(str(root))


class TestParseCheck:
    def test_missing_skill_md_is_parses(self, tmp_path):
        assert util.parse_check(tmp_path) == "parses"

    def test_missing_dir_is_parses(self, tmp_path):
        assert util.parse_check(tmp_path / "gone") == "parses"

    def test_unreadable_skill_md_is_parses(self, tmp_path):
        (tmp_path / "SKILL.md").mkdir()  # exists, and reading it raises
        assert util.parse_check(tmp_path) == "parses"

    def test_unclosed_fence_is_parses(self, tmp_path):
        (tmp_path / "SKILL.md").write_text(
            "---\nname: x\ndescription: d\nno close\n", encoding="utf-8")
        assert util.parse_check(tmp_path) == "parses"

    def test_parsed_without_name_is_name(self, tmp_path):
        (tmp_path / "SKILL.md").write_text(
            "---\ndescription: d\n---\n\n# body\n", encoding="utf-8")
        assert util.parse_check(tmp_path) == "name"

    def test_blank_name_is_name(self, tmp_path):
        (tmp_path / "SKILL.md").write_text(
            "---\nname: \"\"\ndescription: d\n---\n\nbody\n", encoding="utf-8")
        assert util.parse_check(tmp_path) == "name"

    def test_no_frontmatter_at_all_is_name(self, tmp_path):
        (tmp_path / "SKILL.md").write_text("# just a body\n", encoding="utf-8")
        assert util.parse_check(tmp_path) == "name"

    @pytest.mark.parametrize("name", ["ok-skill", "café-helper",
                                      "gsd:add-backlog"])
    def test_any_name_passes_this_check(self, tmp_path, name):
        # Whether the name is valid is lint's question, not this one's.
        (tmp_path / "SKILL.md").write_text(FM % name, encoding="utf-8")
        assert util.parse_check(tmp_path) is None


class TestSkillGlobs:
    def test_nothing_below(self, tmp_path):
        (tmp_path / "docs").mkdir()
        (tmp_path / "README.md").write_text("hi", encoding="utf-8")
        assert catalog.skill_globs(tmp_path) == (0, [])

    def test_one_parent_is_one_wildcard_glob(self, tmp_path):
        for n in ("a", "b", "c"):
            _skill(tmp_path, "skills/" + n)
        (tmp_path / "skills" / "README.md").write_text("x", encoding="utf-8")
        (tmp_path / "skills" / "notes").mkdir()
        assert catalog.skill_globs(tmp_path) == (
            3, [_q(tmp_path) + "/skills/*/SKILL.md"])

    def test_a_single_skill_is_named_literally(self, tmp_path):
        _skill(tmp_path, "skills/only")
        assert catalog.skill_globs(tmp_path) == (
            1, [_q(tmp_path) + "/skills/only/SKILL.md"])

    def test_skills_directly_below(self, tmp_path):
        _skill(tmp_path, "a")
        _skill(tmp_path, "b")
        assert catalog.skill_globs(tmp_path) == (2, [_q(tmp_path) + "/*/SKILL.md"])

    def test_varying_middle_component(self, tmp_path):
        _skill(tmp_path, "plugins/p1/skills/a")
        _skill(tmp_path, "plugins/p2/skills/b")
        assert catalog.skill_globs(tmp_path) == (
            2, [_q(tmp_path) + "/plugins/*/skills/*/SKILL.md"])

    def test_each_depth_gets_its_own_glob(self, tmp_path):
        _skill(tmp_path, "skills/a")
        _skill(tmp_path, "skills/b")
        _skill(tmp_path, "skills/group/c")
        _skill(tmp_path, "skills/group/d")
        assert catalog.skill_globs(tmp_path) == (4, sorted([
            _q(tmp_path) + "/skills/*/SKILL.md",
            _q(tmp_path) + "/skills/group/*/SKILL.md"]))

    def test_a_dot_dir_is_never_a_wildcard(self, tmp_path):
        # A shell `*` does not match `.claude`, so it stays literal.
        _skill(tmp_path, ".claude/skills/a")
        _skill(tmp_path, ".cursor/skills/b")
        _skill(tmp_path, "src/skills/c")
        assert catalog.skill_globs(tmp_path) == (3, sorted([
            _q(tmp_path) + "/.claude/skills/a/SKILL.md",
            _q(tmp_path) + "/.cursor/skills/b/SKILL.md",
            _q(tmp_path) + "/src/skills/c/SKILL.md"]))

    def test_literal_components_are_quoted(self, tmp_path):
        _skill(tmp_path, "my skills/a")
        _skill(tmp_path, "my skills/b")
        assert catalog.skill_globs(tmp_path) == (
            2, [_q(tmp_path) + "/" + util.shell_arg("my skills") + "/*/SKILL.md"])

    def test_the_root_is_quoted(self, tmp_path):
        root = tmp_path / "my reg"
        _skill(root, "skills/a")
        _skill(root, "skills/b")
        assert _q(root) != str(root)
        assert catalog.skill_globs(root) == (
            2, [_q(root) + "/skills/*/SKILL.md"])

    def test_globs_come_back_sorted_whatever_the_walk_order(self, tmp_path,
                                                             monkeypatch):
        def walk(root):
            yield str(root), ["z", "a"], []
            yield str(Path(root) / "z"), [], ["SKILL.md"]
            yield str(Path(root) / "a" / "b"), [], ["SKILL.md"]
        monkeypatch.setattr(catalog.os, "walk", walk)
        assert catalog.skill_globs(tmp_path) == (2, [
            _q(tmp_path) + "/a/b/SKILL.md", _q(tmp_path) + "/z/SKILL.md"])

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="Windows has no directory named *")
    def test_a_dir_named_star_is_quoted_not_a_wildcard(self, tmp_path):
        _skill(tmp_path, "*/only")
        assert catalog.skill_globs(tmp_path) == (
            1, [_q(tmp_path) + "/" + util.shell_arg("*") + "/only/SKILL.md"])

    def test_the_root_itself_is_not_below_it(self, tmp_path):
        _skill(tmp_path, ".")
        _skill(tmp_path, "nested/a")
        assert catalog.skill_globs(tmp_path) == (
            1, [_q(tmp_path) + "/nested/a/SKILL.md"])

    def test_ignored_dirs_are_not_walked(self, tmp_path):
        _skill(tmp_path, "__pycache__/a")
        _skill(tmp_path, ".git/b")
        assert catalog.skill_globs(tmp_path) == (0, [])

    def test_depth_limit(self, tmp_path):
        deep = "/".join("d%d" % i for i in range(catalog.GLOB_DEPTH))
        _skill(tmp_path, deep)
        _skill(tmp_path, deep + "/too-deep")
        assert catalog.skill_globs(tmp_path) == (
            1, [_q(tmp_path) + "/" + deep + "/SKILL.md"])

    def test_gives_up_past_the_budget(self, tmp_path, monkeypatch):
        _skill(tmp_path, "skills/a")
        _skill(tmp_path, "skills/b")
        # root, skills, a, b: four directories.
        monkeypatch.setattr(catalog, "GLOB_BUDGET", 4)
        assert catalog.skill_globs(tmp_path) == (
            2, [_q(tmp_path) + "/skills/*/SKILL.md"])
        monkeypatch.setattr(catalog, "GLOB_BUDGET", 3)
        assert catalog.skill_globs(tmp_path) == (0, [])

    def test_limits(self):
        assert catalog.GLOB_DEPTH == 5
        assert catalog.GLOB_BUDGET == 5000
