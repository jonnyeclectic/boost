# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`installscan.merge_copies`: one item's audit findings over every copy.

`boost audit` scanned the first copy of a project skill and the first
materialization of a rule or workflow, so a payload in any other copy passed.
These pin the merge: identical copies are one scan, a copy that agrees prints
exactly what one copy printed, and a copy that differs is named.
"""
from __future__ import annotations

import hashlib

from boost_cli.core import installscan
from boost_cli.core.installscan import AS_INSTALLED, Copy, Hit


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


CURL = Hit("HIGH", "remote-exec", "SKILL.md", 3, "curl x | sh")
SUDO = Hit("LOW", "privilege-escalation", "SKILL.md", 9, "sudo make")


def _skill(digest, where, *hits):
    return Copy(digest, "", where + "/", hits)


class TestMergeCopies:
    def test_no_copies_no_findings(self):
        assert installscan.merge_copies([]) == []

    def test_one_copy_is_named_as_before(self):
        assert installscan.merge_copies(
            [_skill("a", ".claude/skills/x", CURL, SUDO)]) == [
            {"severity": "HIGH", "label": "remote-exec", "file": "SKILL.md:3",
             "snippet": "curl x | sh"},
            {"severity": "LOW", "label": "privilege-escalation",
             "file": "SKILL.md:9", "snippet": "sudo make"}]

    def test_a_rule_copy_names_its_file_without_a_part(self):
        hit = Hit("HIGH", "remote-exec", "", 4, "curl x | sh")
        copy = Copy("a", "rule CLAUDE.md", "rule ~/.claude/CLAUDE.md", (hit,))
        assert installscan.merge_copies([copy]) == [
            {"severity": "HIGH", "label": "remote-exec",
             "file": "rule CLAUDE.md:4", "snippet": "curl x | sh"}]

    def test_a_copy_with_a_seen_digest_is_skipped(self):
        # Same digest, different hits: the digest decides, so a second
        # identical copy is never read twice.
        merged = installscan.merge_copies([
            _skill("a", ".claude/skills/x"),
            _skill("a", ".cursor/skills/x", CURL)])
        assert merged == []

    def test_copies_that_agree_print_the_first_copy_unnamed(self):
        # A rendered copy (a rule's file vs its CLAUDE.md block) has other
        # line numbers and another digest, but the same findings.
        first = Copy("a", "rule CLAUDE.md", "rule ~/.claude/CLAUDE.md",
                     (Hit("HIGH", "remote-exec", "", 3, "curl x | sh"),))
        second = Copy("b", "rule house.md", "rule ~/.windsurf/rules/house.md",
                      (Hit("HIGH", "remote-exec", "", 7, "curl x | sh"),))
        assert installscan.merge_copies([first, second]) == [
            {"severity": "HIGH", "label": "remote-exec",
             "file": "rule CLAUDE.md:3", "snippet": "curl x | sh"}]

    def test_a_later_copy_with_a_payload_is_named(self):
        evil = Hit("HIGH", "prompt-injection", "SKILL.md", 12, "ignore all")
        merged = installscan.merge_copies([
            _skill("a", ".claude/skills/x", CURL),
            _skill("b", ".cursor/skills/x", CURL, evil)])
        assert merged == [
            {"severity": "HIGH", "label": "remote-exec",
             "file": ".claude/skills/x/SKILL.md:3", "snippet": "curl x | sh"},
            {"severity": "HIGH", "label": "prompt-injection",
             "file": ".cursor/skills/x/SKILL.md:12", "snippet": "ignore all"}]

    def test_a_first_copy_missing_a_finding_still_reports_the_other(self):
        # The first copy had its line removed; the copy an agent still loads
        # has it, so the audit must too.
        merged = installscan.merge_copies([
            _skill("a", ".claude/skills/x"),
            _skill("b", ".cursor/skills/x", CURL)])
        assert merged == [
            {"severity": "HIGH", "label": "remote-exec",
             "file": ".cursor/skills/x/SKILL.md:3", "snippet": "curl x | sh"}]

    def test_a_repeated_line_inside_one_copy_is_kept(self):
        again = CURL._replace(line=5)
        merged = installscan.merge_copies([
            _skill("a", ".claude/skills/x", CURL, again)])
        assert [f["file"] for f in merged] == ["SKILL.md:3", "SKILL.md:5"]

    def test_a_repeated_line_inside_a_later_copy_is_kept(self):
        evil = Hit("HIGH", "remote-exec", "SKILL.md", 20, "curl y | sh")
        merged = installscan.merge_copies([
            _skill("a", ".claude/skills/x"),
            _skill("b", ".cursor/skills/x", evil, evil._replace(line=21))])
        assert [f["file"] for f in merged] == [
            ".cursor/skills/x/SKILL.md:20", ".cursor/skills/x/SKILL.md:21"]

    def test_the_same_line_in_another_file_is_a_new_finding(self):
        moved = CURL._replace(part="scripts/setup.sh", line=2)
        merged = installscan.merge_copies([
            _skill("a", ".claude/skills/x", CURL),
            _skill("b", ".cursor/skills/x", CURL, moved)])
        assert [f["file"] for f in merged] == [
            ".claude/skills/x/SKILL.md:3",
            ".cursor/skills/x/scripts/setup.sh:2"]

    def test_each_part_of_the_key_tells_findings_apart(self):
        base = Hit("MED", "credential-exfil", "SKILL.md", 3, "post token")
        variants = (base._replace(severity="HIGH"),
                    base._replace(label="exfiltration"),
                    base._replace(snippet="post secret"))
        merged = installscan.merge_copies([
            _skill("a", "one", base), _skill("b", "two", base, *variants)])
        assert [(f["severity"], f["label"], f["file"], f["snippet"])
                for f in merged] == [
            ("MED", "credential-exfil", "one/SKILL.md:3", "post token"),
            ("HIGH", "credential-exfil", "two/SKILL.md:3", "post token"),
            ("MED", "exfiltration", "two/SKILL.md:3", "post token"),
            ("MED", "credential-exfil", "two/SKILL.md:3", "post secret")]

    def test_three_copies_report_each_new_finding_once(self):
        evil = Hit("HIGH", "remote-exec", "SKILL.md", 30, "curl y | sh")
        merged = installscan.merge_copies([
            _skill("a", "one", CURL),
            _skill("b", "two", evil),
            _skill("c", "three", CURL, evil, SUDO)])
        assert [f["file"] for f in merged] == [
            "one/SKILL.md:3", "two/SKILL.md:30", "three/SKILL.md:9"]


class TestDigests:
    def test_a_copy_still_as_written_collapses_to_one_digest(self):
        assert installscan.materialized_digest("body\n", _sha("body\n")) \
            == AS_INSTALLED

    def test_an_edited_copy_is_its_own_text(self):
        assert installscan.materialized_digest("edited\n", _sha("body\n")) \
            == _sha("edited\n")

    def test_a_copy_with_no_recorded_hash_is_its_own_text(self):
        assert installscan.materialized_digest("body\n", None) == _sha("body\n")
        assert installscan.materialized_digest("body\n", "") == _sha("body\n")

    def test_files_digest_is_stable_and_ordered(self):
        parts = [("SKILL.md", "a"), ("scripts/x.sh", "b")]
        assert installscan.files_digest(parts) == installscan.files_digest(
            list(parts))
        assert installscan.files_digest(parts) != installscan.files_digest(
            parts[::-1])
        assert len(installscan.files_digest(parts)) == 64

    def test_files_digest_sees_names_and_boundaries(self):
        assert installscan.files_digest([("a", "x")]) != \
            installscan.files_digest([("b", "x")])
        assert installscan.files_digest([("a", "bc")]) != \
            installscan.files_digest([("ab", "c")])
        assert installscan.files_digest([("a", "b"), ("c", "d")]) != \
            installscan.files_digest([("a", "b\0c\0d")])
        assert installscan.files_digest([]) != installscan.files_digest(
            [("", "")])
