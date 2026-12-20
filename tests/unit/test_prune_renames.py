# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: whether the tap now ships an installed item under another
name or kind, the fact `boost update --prune` read as "renamed" and never
computed.

An item `git mv`ed upstream was uninstalled as "no longer in tap" while the
tap still shipped its exact bytes, and the message named no successor.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from boost_cli.core import catalog


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _row(root: Path, rel: str, text: str, name: str, kind: str,
         tap: str = "t") -> dict:
    """A catalogue row for ``rel`` under ``root``, written with ``text``."""
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    parsed = catalog._read(path)
    assert parsed is not None
    meta, body = parsed
    desc = catalog.describe(meta, body)
    return {"name": name, "kind": kind, "tap": tap, "skill_md": rel,
            "description": desc,
            "content": catalog._content_digest(name, desc, body)}


RULE = "---\ndescription: House style\n---\n\nUse tabs.\n"
SKILL = ("---\nname: {name}\ndescription: Think before building\n---\n\n"
         "# Brainstorm\n\nAsk questions first.\n")


class TestRenameSuccessorFile:
    """A rule or workflow: install recorded its source text's sha256."""

    def _lk(self, text=RULE, src="rules/style.mdc"):
        return {"tap": "t", "source_file": src, "sha256": _sha(text)}

    def test_the_same_bytes_under_another_name(self, tmp_path):
        rows = [_row(tmp_path, "rules/other.mdc", "Use spaces.\n", "other",
                     "rule"),
                _row(tmp_path, "rules/code-style.mdc", RULE, "code-style",
                     "rule")]
        assert catalog.rename_successor(
            self._lk(), "rule", "style", rows, tmp_path) is rows[1]

    def test_crlf_bytes_hash_as_install_read_them(self, tmp_path):
        # Install hashes `read_text`, which folds CRLF; so does this.
        path = tmp_path / "rules" / "code-style.mdc"
        path.parent.mkdir(parents=True)
        path.write_bytes(RULE.replace("\n", "\r\n").encode("utf-8"))
        row = {"name": "code-style", "kind": "rule", "tap": "t",
               "skill_md": "rules/code-style.mdc"}
        assert catalog.rename_successor(
            self._lk(), "rule", "style", [row], tmp_path) is row

    def test_other_bytes_are_no_successor(self, tmp_path):
        rows = [_row(tmp_path, "rules/code-style.mdc", RULE + "more\n",
                     "code-style", "rule")]
        assert catalog.rename_successor(
            self._lk(), "rule", "style", rows, tmp_path) is None

    def test_another_taps_copy_is_no_successor(self, tmp_path):
        rows = [_row(tmp_path, "rules/code-style.mdc", RULE, "code-style",
                     "rule", tap="u")]
        assert catalog.rename_successor(
            self._lk(), "rule", "style", rows, tmp_path) is None

    def test_a_row_without_a_digest_matches_nothing(self, tmp_path):
        # Two absences are not a match.
        # An unreadable file has no digest either.
        rows = [{"name": "gone", "kind": "rule", "tap": "t",
                 "skill_md": "rules/gone.mdc"},
                _row(tmp_path, "rules/code-style.mdc", RULE, "code-style",
                     "rule")]
        lk = {"tap": "t", "source_file": "rules/style.mdc"}
        assert catalog.rename_successor(lk, "rule", "style", rows,
                                        tmp_path) is None

    def test_bytes_that_are_not_utf8_hash_as_install_read_them(self,
                                                               tmp_path):
        raw = b"---\ndescription: x\n---\n\xff\xfe tabs\n"
        path = tmp_path / "rules" / "code-style.mdc"
        path.parent.mkdir(parents=True)
        path.write_bytes(raw)
        row = {"name": "code-style", "kind": "rule", "tap": "t",
               "skill_md": "rules/code-style.mdc"}
        lk = {"tap": "t", "source_file": "rules/style.mdc",
              "sha256": _sha(raw.decode("utf-8", errors="replace"))}
        assert catalog.rename_successor(lk, "rule", "style", [row],
                                        tmp_path) is row

    def test_a_row_recording_no_file_is_not_matched_by_bytes(self,
                                                              tmp_path):
        # A skill's `sha256` digests its directory, not a file's text.
        rows = [_row(tmp_path, "rules/code-style.mdc", RULE, "code-style",
                     "rule")]
        lk = {"tap": "t", "source_dir": "rules", "sha256": _sha(RULE)}
        assert catalog.rename_successor(lk, "rule", "style", rows,
                                        tmp_path) is None

    def test_a_skill_file_is_not_hashed(self, tmp_path):
        # Bytes are a rule's or a workflow's witness; a tap's thousands of
        # SKILL.md files are not read for one dropped rule.
        rows = [_row(tmp_path, "skills/a/SKILL.md", RULE, "a", "skill")]
        assert catalog.rename_successor(
            self._lk(), "rule", "style", rows, tmp_path) is None

    def test_a_row_without_a_kind_is_a_skill_and_not_hashed(self, tmp_path):
        row = _row(tmp_path, "skills/a/SKILL.md", RULE, "a", "skill")
        del row["kind"]
        assert catalog.rename_successor(
            self._lk(), "rule", "style", [row], tmp_path) is None

    def test_an_unreadable_candidate_is_skipped(self, tmp_path):
        rows = [{"name": "gone", "kind": "rule", "tap": "t",
                 "skill_md": "rules/gone.mdc"},
                _row(tmp_path, "rules/code-style.mdc", RULE, "code-style",
                     "rule")]
        assert catalog.rename_successor(
            self._lk(), "rule", "style", rows, tmp_path) is rows[1]

    def test_the_row_itself_is_no_successor(self, tmp_path):
        rows = [_row(tmp_path, "rules/style.mdc", RULE, "style", "rule")]
        assert catalog.rename_successor(
            self._lk(), "rule", "style", rows, tmp_path) is None

    def test_a_workflow_moved_under_another_name(self, tmp_path):
        text = "---\ndescription: Ship it\n---\nShip the change.\n"
        rows = [_row(tmp_path, "commands/ship.md", text, "ship", "workflow")]
        assert catalog.rename_successor(
            self._lk(text, "commands/ship-it.md"), "workflow", "ship-it",
            rows, tmp_path) is rows[0]

    def test_hashes_are_memoised_per_file(self, tmp_path, monkeypatch):
        rows = [_row(tmp_path, "rules/a.mdc", "a\n", "a", "rule"),
                _row(tmp_path, "rules/b.mdc", "b\n", "b", "rule"),
                {"name": "gone", "kind": "rule", "tap": "t",
                 "skill_md": "rules/gone.mdc"}]
        shas: dict = {}
        catalog.rename_successor(self._lk(), "rule", "style", rows, tmp_path,
                                 shas=shas)
        assert shas == {str(tmp_path / "rules" / "a.mdc"): _sha("a\n"),
                        str(tmp_path / "rules" / "b.mdc"): _sha("b\n"),
                        str(tmp_path / "rules" / "gone.mdc"): None}
        (tmp_path / "rules" / "a.mdc").write_text(RULE, encoding="utf-8")
        # Read from the memo, not the disk.
        assert catalog.rename_successor(self._lk(), "rule", "style", rows,
                                        tmp_path, shas=shas) is None


class TestRenameSuccessorKind:
    def test_the_same_name_as_another_kind(self, tmp_path):
        rows = [_row(tmp_path, "skills/style/SKILL.md", RULE, "style",
                     "skill")]
        assert catalog.rename_successor(
            {"tap": "t", "source_file": "rules/style.mdc"}, "rule", "style",
            rows, tmp_path) is rows[0]

    def test_a_tap_qualified_name_is_matched_bare(self, tmp_path):
        rows = [_row(tmp_path, "skills/style/SKILL.md", RULE, "style",
                     "skill")]
        assert catalog.rename_successor(
            {"tap": "t", "source_file": "rules/style.mdc"}, "rule",
            "t:style", rows, tmp_path) is rows[0]

    def test_a_row_without_a_kind_is_a_skill(self, tmp_path):
        # The scanner's oldest rows carry no `kind`; they were all skills,
        # so one named like the dropped skill is that skill, not a successor.
        row = _row(tmp_path, "skills/s/SKILL.md", SKILL.format(name="s"),
                   "s", "skill")
        del row["kind"]
        assert catalog.rename_successor(
            {"tap": "t", "source_dir": "skills/s"}, "skill", "s", [row],
            tmp_path) is None
        assert catalog.rename_successor(
            {"tap": "t", "source_file": "rules/s.mdc"}, "rule", "s", [row],
            tmp_path) is row

    def test_the_kind_change_outranks_a_byte_match(self, tmp_path):
        rows = [_row(tmp_path, "rules/code-style.mdc", RULE, "code-style",
                     "rule"),
                _row(tmp_path, "commands/style.md", "x\n", "style",
                     "workflow")]
        assert catalog.rename_successor(
            {"tap": "t", "source_file": "rules/style.mdc",
             "sha256": _sha(RULE)}, "rule", "style", rows,
            tmp_path) is rows[1]


class TestRenameSuccessorSkill:
    """A skill: its directory moves and its `name` changes, so no file
    hashes the same; its description and body still do."""

    def _installed(self, tmp_path, text=None):
        md = tmp_path / "store" / "brainstorming" / "SKILL.md"
        md.parent.mkdir(parents=True)
        md.write_text(text or SKILL.format(name="brainstorming"),
                      encoding="utf-8")
        return md

    def _lk(self):
        return {"tap": "t", "source_dir": "skills/brainstorming"}

    def test_the_same_text_under_a_new_name(self, tmp_path):
        clone = tmp_path / "clone"
        rows = [_row(clone, "skills/other/SKILL.md",
                     SKILL.format(name="other") + "Other.\n", "other",
                     "skill"),
                _row(clone, "skills/ideation/SKILL.md",
                     SKILL.format(name="ideation"), "ideation", "skill")]
        assert catalog.rename_successor(
            self._lk(), "skill", "brainstorming", rows, clone,
            installed=self._installed(tmp_path)) is rows[1]

    def test_another_body_is_no_successor(self, tmp_path):
        clone = tmp_path / "clone"
        rows = [_row(clone, "skills/ideation/SKILL.md",
                     SKILL.format(name="ideation") + "More.\n", "ideation",
                     "skill")]
        assert catalog.rename_successor(
            self._lk(), "skill", "brainstorming", rows, clone,
            installed=self._installed(tmp_path)) is None

    def test_another_description_is_no_successor(self, tmp_path):
        clone = tmp_path / "clone"
        text = SKILL.format(name="ideation").replace("Think", "Plan")
        rows = [_row(clone, "skills/ideation/SKILL.md", text, "ideation",
                     "skill")]
        assert catalog.rename_successor(
            self._lk(), "skill", "brainstorming", rows, clone,
            installed=self._installed(tmp_path)) is None

    def test_a_row_without_content_matches_nothing(self, tmp_path):
        clone = tmp_path / "clone"
        row = _row(clone, "skills/ideation/SKILL.md",
                   SKILL.format(name="ideation"), "ideation", "skill")
        del row["content"]
        assert catalog.rename_successor(
            self._lk(), "skill", "brainstorming", [row], clone,
            installed=self._installed(tmp_path)) is None

    def test_no_installed_copy_matches_nothing(self, tmp_path):
        clone = tmp_path / "clone"
        rows = [_row(clone, "skills/ideation/SKILL.md",
                     SKILL.format(name="ideation"), "ideation", "skill")]
        assert catalog.rename_successor(
            self._lk(), "skill", "brainstorming", rows, clone,
            installed=tmp_path / "missing" / "SKILL.md") is None
        assert catalog.rename_successor(
            self._lk(), "skill", "brainstorming", rows, clone) is None

    def test_another_taps_copy_is_no_successor(self, tmp_path):
        clone = tmp_path / "clone"
        rows = [_row(clone, "skills/ideation/SKILL.md",
                     SKILL.format(name="ideation"), "ideation", "skill",
                     tap="u")]
        assert catalog.rename_successor(
            self._lk(), "skill", "brainstorming", rows, clone,
            installed=self._installed(tmp_path)) is None

