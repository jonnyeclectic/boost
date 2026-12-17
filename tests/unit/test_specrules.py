# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost lint --spec`: the Agent Skills reference validator's rules, in core.

`boost lint` passed `PDF--Tools_v2` in a directory called `my-tool`, with a
539-character `compatibility`, while `agentskills validate` (skills-ref)
rejected it five ways. These pin each rule `specrules.violations` mirrors
from skills-ref, on both sides of every boundary, and that keys outside the
spec are noted rather than failed.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from boost_cli.core import specrules

DESC = "Extract text and tables from PDF files. Use when working with PDFs."


def meta(**fields) -> dict:
    """A valid frontmatter, with ``fields`` laid over it (``_`` -> ``-``)."""
    out: dict = {"name": "pdf-tools", "description": DESC}
    out.update({k.replace("_", "-"): v for k, v in fields.items()})
    return out


def name_violations(name: str) -> list[str]:
    """The violations of a name alone, in a directory of the same name."""
    return specrules.violations(meta(name=name), name)


class TestValid:
    def test_a_valid_skill_has_no_violations(self):
        assert specrules.violations(meta(), "pdf-tools") == []

    @pytest.mark.parametrize("name", ["a", "a" * 64, "v2", "123", "pdf-tools",
                                      "a-b-c-d", "x9-y8"])
    def test_names_the_spec_allows(self, name):
        assert name_violations(name) == []

    def test_every_optional_spec_field_is_accepted(self):
        m = meta(license="MIT", compatibility="Python 3.12+",
                 metadata={"version": "1.0"}, allowed_tools="Bash Read")
        assert specrules.violations(m, "pdf-tools") == []
        assert specrules.key_warnings(m) == []


class TestName:
    def test_64_characters_passes_and_65_fails(self):
        assert name_violations("a" * 64) == []
        long = "a" * 65
        assert name_violations(long) == [
            "name %r is 65 characters, over the limit of 64" % long]

    def test_uppercase(self):
        assert name_violations("Pdf-tools") == [
            "name 'Pdf-tools' must be lowercase"]

    def test_all_uppercase_is_one_case_error_not_a_charset_one(self):
        assert name_violations("PDF") == ["name 'PDF' must be lowercase"]

    @pytest.mark.parametrize("name, found", [
        ("pdf_tools", "'_'"),
        ("pdf.tools", "'.'"),
        ("pdf tools", "' '"),
        ("café", "'é'"),
        ("a_b.c_d", "'_', '.'"),
    ])
    def test_characters_outside_a_z_0_9_hyphen(self, name, found):
        assert name_violations(name) == [
            "name %r may use only a-z, 0-9 and '-', not %s" % (name, found)]

    @pytest.mark.parametrize("name", ["-pdf", "pdf-", "-"])
    def test_leading_or_trailing_hyphen(self, name):
        assert name_violations(name) == [
            "name %r must not start or end with a hyphen" % name]

    def test_consecutive_hyphens(self):
        assert name_violations("pdf--tools") == [
            "name 'pdf--tools' must not contain consecutive hyphens"]

    def test_edge_and_doubled_hyphen_are_two_errors(self):
        assert name_violations("--pdf") == [
            "name '--pdf' must not start or end with a hyphen",
            "name '--pdf' must not contain consecutive hyphens"]

    def test_name_must_equal_its_directory(self):
        assert specrules.violations(meta(), "my-tool") == [
            "name 'pdf-tools' must match its directory 'my-tool'"]

    def test_directory_match_is_case_sensitive(self):
        assert specrules.violations(meta(), "PDF-Tools") == [
            "name 'pdf-tools' must match its directory 'PDF-Tools'"]

    def test_surrounding_whitespace_is_not_part_of_the_name(self):
        assert specrules.violations(meta(name="  pdf-tools "), "pdf-tools") == []

    def test_one_name_breaks_several_rules_at_once(self):
        # The finding's own fixture, in skills-ref's order.
        assert specrules.violations(meta(name="PDF--Tools_v2"), "my-tool") == [
            "name 'PDF--Tools_v2' must be lowercase",
            "name 'PDF--Tools_v2' must not contain consecutive hyphens",
            "name 'PDF--Tools_v2' may use only a-z, 0-9 and '-', not '_'",
            "name 'PDF--Tools_v2' must match its directory 'my-tool'"]

    def test_long_uppercase_name_reports_length_first(self):
        long = "A" * 65
        assert name_violations(long) == [
            "name %r is 65 characters, over the limit of 64" % long,
            "name %r must be lowercase" % long]

    @pytest.mark.parametrize("value, want", [
        (None, "missing required field: name"),
        ("", "missing required field: name"),
        ("   ", "missing required field: name"),
        (True, "`name` must be a string, not a boolean"),
        (12, "`name` must be a string, not a number"),
        (["a"], "`name` must be a string, not a list"),
    ])
    def test_a_missing_or_non_string_name_is_one_error(self, value, want):
        m = meta()
        if value is None:
            del m["name"]
        else:
            m["name"] = value
        # No format or directory rule runs on a name that is not there.
        assert specrules.violations(m, "pdf-tools") == [want]


class TestDescription:
    def test_1024_characters_passes_and_1025_fails(self):
        assert specrules.violations(meta(description="d" * 1024), "pdf-tools") == []
        assert specrules.violations(meta(description="d" * 1025), "pdf-tools") == [
            "description is 1025 characters, over the limit of 1024"]

    def test_one_character_passes(self):
        assert specrules.violations(meta(description="d"), "pdf-tools") == []

    @pytest.mark.parametrize("value, want", [
        (None, "missing required field: description"),
        ("  ", "missing required field: description"),
        ({"en": "x"}, "`description` must be a string, not a map"),
        (False, "`description` must be a string, not a boolean"),
    ])
    def test_missing_or_non_string(self, value, want):
        m = meta()
        if value is None:
            del m["description"]
        else:
            m["description"] = value
        assert specrules.violations(m, "pdf-tools") == [want]


class TestCompatibility:
    def test_absent_is_fine(self):
        assert "compatibility" not in meta()
        assert specrules.violations(meta(), "pdf-tools") == []

    def test_null_is_absent(self):
        assert specrules.violations(meta(compatibility=None), "pdf-tools") == []

    def test_500_characters_passes_and_501_fails(self):
        assert specrules.violations(meta(compatibility="c" * 500), "pdf-tools") == []
        assert specrules.violations(meta(compatibility="c" * 501), "pdf-tools") == [
            "compatibility is 501 characters, over the limit of 500"]

    def test_a_number_is_measured_as_written(self):
        # The parser turns `compatibility: 123` into an int; skills-ref reads
        # it as the text "123". Neither may crash, and length still applies.
        assert specrules.violations(meta(compatibility=123), "pdf-tools") == []
        assert specrules.violations(meta(compatibility=10 ** 500), "pdf-tools") == [
            "compatibility is 501 characters, over the limit of 500"]

    @pytest.mark.parametrize("value, kind", [({"os": "linux"}, "a map"),
                                             (["linux"], "a list")])
    def test_a_map_or_list_is_an_error(self, value, kind):
        assert specrules.violations(meta(compatibility=value), "pdf-tools") == [
            "`compatibility` must be a string, not %s" % kind]


class TestKeys:
    def test_the_spec_allows_exactly_six_keys(self):
        # skills-ref's ALLOWED_FIELDS (validator.py).
        assert frozenset({
            "name", "description", "license", "allowed-tools", "metadata",
            "compatibility"}) == specrules.SPEC_KEYS

    def test_claude_code_keys_are_the_documented_ones(self):
        # code.claude.com/docs/en/skills, frontmatter reference, less the six.
        assert frozenset({
            "when_to_use", "argument-hint", "arguments",
            "disable-model-invocation", "user-invocable", "disallowed-tools",
            "model", "effort", "context", "agent", "background", "hooks",
            "paths", "shell"}) == specrules.CLAUDE_CODE_KEYS
        assert not specrules.CLAUDE_CODE_KEYS & specrules.SPEC_KEYS

    @pytest.mark.parametrize("key", sorted(
        {"when_to_use", "argument-hint", "disable-model-invocation", "model",
         "context", "shell"}))
    def test_a_claude_code_key_is_named_as_one(self, key):
        assert specrules.key_warnings({**meta(), key: "x"}) == [
            "`%s` is Claude Code only — not an Agent Skills field, so "
            "claude.ai uploads and the Skills API reject it" % key]

    def test_version_points_at_metadata(self):
        assert specrules.key_warnings(meta(version="1.0.0")) == [
            "`version` is not an Agent Skills field — the spec keeps it "
            "under `metadata`, as `metadata.version`"]

    def test_any_other_key_is_not_in_the_spec(self):
        assert specrules.key_warnings(meta(author="me")) == [
            "`author` is not an Agent Skills field — a host that checks "
            "the spec rejects it"]

    def test_warnings_follow_the_file_order(self):
        m = {"zeta": 1, "name": "n", "model": "x", "alpha": 2}
        assert [w.split("`")[1] for w in specrules.key_warnings(m)] == [
            "zeta", "model", "alpha"]

    def test_unknown_keys_are_never_violations(self):
        m = meta(author="me", model="x", version="1")
        assert specrules.violations(m, "pdf-tools") == []


def write_skill(root: Path, dirname: str, frontmatter: str) -> Path:
    d = root / dirname
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("---\n%s---\n# T\n\nbody\n" % frontmatter,
                                encoding="utf-8")
    return d


class TestCheck:
    def test_reads_the_skill_dir(self, tmp_path):
        d = write_skill(tmp_path, "my-tool",
                        "name: PDF_x\ndescription: d\nmodel: opus\n")
        assert specrules.check(d) == (
            ["name 'PDF_x' must be lowercase",
             "name 'PDF_x' may use only a-z, 0-9 and '-', not '_'",
             "name 'PDF_x' must match its directory 'my-tool'"],
            ["`model` is Claude Code only — not an Agent Skills field, so "
             "claude.ai uploads and the Skills API reject it"])

    def test_known_errors_are_not_repeated(self, tmp_path):
        d = write_skill(tmp_path, "x", "name: x\n")
        assert specrules.check(d) == (["missing required field: description"], [])
        assert specrules.check(
            d, ["missing required field: description"]) == ([], [])

    def test_a_relative_dot_is_judged_by_the_real_directory(self, tmp_path,
                                                            monkeypatch):
        d = write_skill(tmp_path, "pdf-tools", "name: pdf-tools\ndescription: d\n")
        monkeypatch.chdir(d)
        assert specrules.check(Path(".")) == ([], [])
        monkeypatch.chdir(d / "..")
        assert specrules.check(Path("pdf-tools/../pdf-tools")) == ([], [])

    def test_an_explicit_dirname_replaces_the_directory_s_own(self, tmp_path):
        # A tap's root skill sits in boost's `owner__repo` clone directory,
        # a name its author never chose; the caller passes the repo's name.
        d = write_skill(tmp_path, "owner__pdf-tools",
                        "name: pdf-tools\ndescription: d\n")
        assert specrules.check(d) == (
            ["name 'pdf-tools' must match its directory 'owner__pdf-tools'"],
            [])
        assert specrules.check(d, dirname="pdf-tools") == ([], [])
        assert specrules.check(d, dirname="other") == (
            ["name 'pdf-tools' must match its directory 'other'"], [])

    def test_missing_skill_md_is_left_to_lint(self, tmp_path):
        assert specrules.check(tmp_path) == ([], [])

    def test_unclosed_fence_is_left_to_lint(self, tmp_path):
        d = tmp_path / "x"
        d.mkdir()
        (d / "SKILL.md").write_text("---\nname: Bad_Name\n", encoding="utf-8")
        assert specrules.check(d) == ([], [])

    def test_bytes_that_are_not_utf_8_are_still_judged(self, tmp_path):
        d = tmp_path / "x"
        d.mkdir()
        (d / "SKILL.md").write_bytes(
            b"---\nname: Bad\ndescription: d\xe9\n---\nbody \xff\n")
        assert specrules.check(d) == (
            ["name 'Bad' must be lowercase",
             "name 'Bad' must match its directory 'x'"], [])

    def test_a_newline_in_a_name_is_a_bad_character(self):
        assert name_violations("a\nb") == [
            "name 'a\\nb' may use only a-z, 0-9 and '-', not '\\n'"]


class TestCloneDirname:
    @pytest.mark.parametrize(("tap", "want"), [
        ("owner/pdf-tools", "pdf-tools"),
        ("group/sub/pdf-tools", "pdf-tools"),
        ("pdf-tools", "pdf-tools"),
    ])
    def test_is_the_last_segment_of_the_tap_name(self, tap, want):
        # What `git clone` makes for the repo, not boost's `owner__repo`.
        assert specrules.clone_dirname(tap) == want
