# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost evolve` on a SKILL.md with no frontmatter writes a real one.

Measured before this fix, heuristic path: the diff opened with `+---`, `+`,
`+---` -- an empty frontmatter block -- and added no version, and `--apply`
printed "evolved nofm-skill → v0.0.0" and wrote `---\\n\\n---` into the
store. The next evolve bumped nothing either, since `frontmatter.set_field`
has no block to splice a version into (and is pinned to leave such text
unchanged). A skill with frontmatter but no `version` got `version: 0.0.1`.
"""
from __future__ import annotations

from boost_cli.commands import intelligence
from boost_cli.core import frontmatter, lockfile, paths

BODY = "# NoFM\n\nUse pytest for every test.\n\n- Always run ruff.\n"


def _import(boost, tmp_path, name: str, text: str):
    d = tmp_path / name
    d.mkdir()
    (d / "SKILL.md").write_text(text, encoding="utf-8")
    boost("import", d)
    return paths.store_dir() / name / "SKILL.md"


class TestNoFrontmatter:
    def test_the_diff_adds_a_block_with_the_name_and_a_version(
            self, boost, sandbox, tmp_path):
        _import(boost, tmp_path, "nofm-skill", BODY)
        r = boost("evolve", "nofm-skill", "--feedback", "Prefer uv")
        lines = r.out.splitlines()
        start = next(i for i, line in enumerate(lines)
                     if line.startswith("@@ -1,5 "))
        assert lines[start + 1:start + 6] == [
            "+---", "+name: nofm-skill", "+version: 0.0.1", "+---", "+"]
        assert "+- Prefer uv." in lines

    def test_apply_writes_and_reports_the_version_it_wrote(
            self, boost, sandbox, tmp_path):
        skill_md = _import(boost, tmp_path, "nofm-skill", BODY)
        r = boost("evolve", "nofm-skill", "--apply", "--feedback", "Prefer uv")
        assert "evolved nofm-skill → v0.0.1" in r.out
        text = skill_md.read_text(encoding="utf-8")
        assert "---\n\n---" not in text
        assert text.startswith("---\nname: nofm-skill\nversion: 0.0.1\n---\n\n"
                               "# NoFM\n")
        assert lockfile.get_skill("nofm-skill")["version"] == "0.0.1"

    def test_the_next_evolve_bumps_again(self, boost, sandbox, tmp_path):
        skill_md = _import(boost, tmp_path, "nofm-skill", BODY)
        boost("evolve", "nofm-skill", "--apply", "--feedback", "Prefer uv")
        r = boost("evolve", "nofm-skill", "--apply", "--feedback", "Use ruff")
        assert "evolved nofm-skill → v0.0.2" in r.out
        meta, _ = frontmatter.parse(skill_md.read_text(encoding="utf-8"))
        assert meta == {"name": "nofm-skill", "version": "0.0.2"}

    def test_an_empty_block_an_earlier_evolve_wrote_is_filled(
            self, boost, sandbox, tmp_path):
        # What `evolve --apply` used to leave in the store; every evolve
        # after it then bumped nothing.
        skill_md = _import(boost, tmp_path, "fenced", BODY)
        skill_md.write_text("---\n\n---\n\n" + BODY, encoding="utf-8")
        r = boost("evolve", "fenced", "--apply", "--feedback", "Prefer uv")
        assert "evolved fenced → v0.0.1" in r.out
        text = skill_md.read_text(encoding="utf-8")
        assert text.startswith("---\nname: fenced\nversion: 0.0.1\n---\n\n"
                               "# NoFM\n")
        assert text.count("---") == 2


class TestWithFrontmatterNothingChanges:
    def test_a_block_without_a_version_gets_one_spliced_in(self):
        old = "---\nname: x\ndescription: \"d\"\n---\n\n# X\n"
        new = intelligence._evolve_append(old, "0.0.0", "be terser",
                                          name="x")
        assert new.startswith(
            "---\nname: x\ndescription: \"d\"\nversion: 0.0.1\n---\n\n# X\n\n"
            "## Feedback (")
        assert new.endswith(")\n\n- be terser.\n")

    def test_the_name_only_fills_a_missing_block(self):
        old = "---\nname: other\nversion: 1.2.3\n---\n\n# X\n"
        with_name = intelligence._evolve_append(old, "1.2.3", "a", name="x")
        assert with_name == intelligence._evolve_append(old, "1.2.3", "a")
        assert with_name.startswith("---\nname: other\nversion: 1.2.4\n---\n")
