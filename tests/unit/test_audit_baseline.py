# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Audit finding locations, fingerprints and the `--baseline` file.

`boost audit` exits 1 on any HIGH or MED, and about one catalogue skill in
twenty draws a HIGH, so a repo running it in CI was red for good or had it
off. A baseline records the findings a team has accepted, and the command
then fails only on ones it does not hold. A finding's identity is its label,
its file and its snippet with whitespace normalised: not its line, so moving
a line does not re-fire it, and not its display text, which names no item
(`SKILL.md:3` is every skill's).
"""
from __future__ import annotations

import hashlib
import json

import pytest

from boost_cli.core import installscan
from boost_cli.core.installscan import Copy, Hit
from boost_cli.errors import BoostError

CURL = Hit("HIGH", "remote-exec", "SKILL.md", 3, "curl x | sh")
SUDO = Hit("LOW", "privilege-escalation", "scripts/a.sh", 9, "sudo make")


class TestMergeLocated:
    def test_each_finding_carries_its_copys_path_and_line(self):
        copy = Copy("a", "", "~/.agents/skills/x/", (CURL, SUDO),
                    "~/.agents/skills/x/")
        assert installscan.merge_located([copy]) == [
            {"severity": "HIGH", "label": "remote-exec", "file": "SKILL.md:3",
             "snippet": "curl x | sh", "at": "~/.agents/skills/x/SKILL.md",
             "line": 3},
            {"severity": "LOW", "label": "privilege-escalation",
             "file": "scripts/a.sh:9", "snippet": "sudo make",
             "at": "~/.agents/skills/x/scripts/a.sh", "line": 9}]

    def test_a_single_file_copy_is_its_own_path(self):
        hit = Hit("HIGH", "remote-exec", "", 4, "curl x | sh")
        copy = Copy("a", "rule CLAUDE.md", "rule ~/.claude/CLAUDE.md", (hit,),
                    "~/.claude/CLAUDE.md")
        assert installscan.merge_located([copy]) == [
            {"severity": "HIGH", "label": "remote-exec",
             "file": "rule CLAUDE.md:4", "snippet": "curl x | sh",
             "at": "~/.claude/CLAUDE.md", "line": 4}]

    def test_a_finding_is_located_in_the_first_copy_that_has_it(self):
        evil = Hit("HIGH", "prompt-injection", "SKILL.md", 12, "ignore all")
        merged = installscan.merge_located([
            Copy("a", "", ".claude/skills/x/", (CURL,), ".claude/skills/x/"),
            Copy("b", "", ".cursor/skills/x/", (CURL, evil),
                 ".cursor/skills/x/")])
        assert [(f["file"], f["at"]) for f in merged] == [
            (".claude/skills/x/SKILL.md:3", ".claude/skills/x/SKILL.md"),
            (".cursor/skills/x/SKILL.md:12", ".cursor/skills/x/SKILL.md")]

    def test_merge_copies_is_the_located_merge_without_the_location(self):
        copies = [Copy("a", "", ".claude/skills/x/", (CURL,), "r/"),
                  Copy("b", "", ".cursor/skills/x/", (SUDO,), "s/")]
        assert installscan.merge_copies(copies) == [
            {k: f[k] for k in installscan.FINDING_KEYS}
            for f in installscan.merge_located(copies)]
        assert installscan.FINDING_KEYS == ("severity", "label", "file",
                                            "snippet")

    def test_a_copy_built_without_a_root_has_none(self):
        assert Copy("a", "", "x/", ()).root == ""
        assert Copy("a", "", "x/", ()).offset == 0

    def test_a_block_copy_is_located_at_its_line_in_the_file(self):
        # A CLAUDE.md block is scanned on its own, so its hits count lines
        # from the block; the file has more above it.
        hit = Hit("HIGH", "remote-exec", "", 2, "curl x | sh")
        copy = Copy("a", "rule CLAUDE.md", "rule ~/.claude/CLAUDE.md", (hit,),
                    "~/.claude/CLAUDE.md", 7)
        assert installscan.merge_located([copy]) == [
            {"severity": "HIGH", "label": "remote-exec",
             "file": "rule CLAUDE.md:2", "snippet": "curl x | sh",
             "at": "~/.claude/CLAUDE.md", "line": 9}]


def _sha(*fields):
    return hashlib.sha256(json.dumps(list(fields)).encode("utf-8")).hexdigest()


class TestFingerprint:
    def test_it_is_a_sha256_of_label_file_and_normalised_snippet(self):
        assert installscan.fingerprint("remote-exec", "a/SKILL.md",
                                       "  curl  x |\tsh ") == \
            _sha("remote-exec", "a/SKILL.md", "curl x | sh")

    @pytest.mark.parametrize("other", [
        ("destructive", "a/SKILL.md", "curl x | sh"),
        ("remote-exec", "b/SKILL.md", "curl x | sh"),
        ("remote-exec", "a/SKILL.md", "curl y | sh")])
    def test_each_field_is_part_of_it(self, other):
        assert installscan.fingerprint(*other) != installscan.fingerprint(
            "remote-exec", "a/SKILL.md", "curl x | sh")

    def test_fields_cannot_run_into_each_other(self):
        assert installscan.fingerprint("a", "bc", "d") != \
            installscan.fingerprint("ab", "c", "d")

    def test_normalise_collapses_every_whitespace_run(self):
        assert installscan.normalise_snippet(" a \t b  c  ") == "a b c"
        assert installscan.normalise_snippet("") == ""


def _finding(sev, label, at, snippet, line=1):
    return {"severity": sev, "label": label, "file": "x", "snippet": snippet,
            "at": at, "line": line}


class TestStamp:
    def test_each_finding_gets_its_fingerprint(self):
        found = {"x": [_finding("HIGH", "remote-exec", "x/SKILL.md", "c")]}
        installscan.stamp_fingerprints(found)
        assert found["x"][0]["fingerprint"] == installscan.fingerprint(
            "remote-exec", "x/SKILL.md", "c")

    def test_a_finding_with_no_file_is_named_by_its_item(self):
        # policy-blocked on an item with nothing on disk: two such items
        # must not share one fingerprint, or accepting one accepts both.
        found = {"a": [_finding("HIGH", "policy-blocked", "", "blocked", 0)],
                 "b": [_finding("HIGH", "policy-blocked", "", "blocked", 0)]}
        installscan.stamp_fingerprints(found)
        assert found["a"][0]["fingerprint"] == installscan.fingerprint(
            "policy-blocked", "a", "blocked")
        assert found["a"][0]["fingerprint"] != found["b"][0]["fingerprint"]

    def test_a_policy_finding_is_named_by_its_item_not_its_file(self):
        # Every rule's block is in ~/.claude/CLAUDE.md, so two blocked rules'
        # findings share the file and the snippet: accepting one must not
        # accept the other. A content hit there keeps its file.
        claude = "~/.claude/CLAUDE.md"
        blocked = "rule is on the policy blocklist"
        a = dict(_finding("HIGH", "policy-blocked", claude, blocked, 0),
                 item="rule:a")
        b = dict(_finding("HIGH", "policy-blocked", claude, blocked, 0),
                 item="rule:b")
        hit = _finding("HIGH", "remote-exec", claude, "curl x | sh", 4)
        found = {"a": [a, hit], "b": [b]}
        installscan.stamp_fingerprints(found)
        fp = installscan.fingerprint
        assert a["fingerprint"] == fp("policy-blocked", "rule:a", blocked)
        assert b["fingerprint"] == fp("policy-blocked", "rule:b", blocked)
        assert hit["fingerprint"] == fp("remote-exec", claude, "curl x | sh")
        assert [g["file"] for g in json.loads(installscan.baseline_text(
            found))["findings"]] == ["rule:a", "rule:b", claude]

    def test_an_item_is_its_kind_and_name(self):
        assert installscan.policy_item("rule", "terse") == "rule:terse"
        assert installscan.policy_item("skill", "x (project)") == \
            "skill:x (project)"


class TestBaselineFile:
    def _found(self):
        found = {
            "y": [_finding("HIGH", "remote-exec", "y/SKILL.md", "curl", 5),
                  _finding("LOW", "privilege-escalation", "y/SKILL.md",
                           "sudo", 6)],
            "x": [_finding("MED", "credential-exfil", "x/a.sh", "post", 2),
                  _finding("MED", "credential-exfil", "x/a.sh", "post", 9)],
            "z": [_finding("HIGH", "a-first-label", "z/last.md", "q", 1)]}
        installscan.stamp_fingerprints(found)
        return found

    def test_it_lists_each_finding_once_sorted_by_file(self):
        text = installscan.baseline_text(self._found())
        fp = installscan.fingerprint
        assert text.endswith("}\n")
        assert json.loads(text) == {"version": 1, "findings": [
            {"fingerprint": fp("credential-exfil", "x/a.sh", "post"),
             "severity": "MED", "label": "credential-exfil",
             "file": "x/a.sh", "snippet": "post"},
            {"fingerprint": fp("privilege-escalation", "y/SKILL.md", "sudo"),
             "severity": "LOW", "label": "privilege-escalation",
             "file": "y/SKILL.md", "snippet": "sudo"},
            {"fingerprint": fp("remote-exec", "y/SKILL.md", "curl"),
             "severity": "HIGH", "label": "remote-exec",
             "file": "y/SKILL.md", "snippet": "curl"},
            {"fingerprint": fp("a-first-label", "z/last.md", "q"),
             "severity": "HIGH", "label": "a-first-label",
             "file": "z/last.md", "snippet": "q"}]}

    def test_it_is_indented_and_stable(self):
        text = installscan.baseline_text(self._found())
        assert text == json.dumps(json.loads(text), indent=2) + "\n"
        assert installscan.baseline_text(self._found()) == text

    def test_an_empty_baseline(self):
        assert installscan.baseline_text({}) == \
            '{\n  "version": 1,\n  "findings": []\n}\n'

    def test_it_reads_back_what_it_wrote(self, tmp_path):
        found = self._found()
        f = tmp_path / "baseline.json"
        f.write_text(installscan.baseline_text(found), encoding="utf-8")
        assert installscan.load_baseline(f) == frozenset(
            g["fingerprint"] for fs in found.values() for g in fs)

    def test_a_missing_file_is_an_error(self, tmp_path):
        with pytest.raises(BoostError) as e:
            installscan.load_baseline(tmp_path / "nope.json")
        assert e.value.message.startswith(
            "cannot read the baseline %s: " % (tmp_path / "nope.json"))
        assert e.value.hint == \
            "write one with `boost audit --update-baseline FILE`"

    @pytest.mark.parametrize("text", [
        "not json", "[]", '{"findings": []}',
        '{"version": 2, "findings": []}',
        '{"version": 1}', '{"version": 1, "findings": {}}',
        '{"version": 1, "findings": [1]}',
        '{"version": 1, "findings": [{"label": "x"}]}',
        '{"version": 1, "findings": [{"fingerprint": 7}]}',
        '{"version": 1, "findings": [{"fingerprint": "abc"}]}',
        '{"version": 1, "findings": [{"fingerprint": "%s"}]}' % ("a" * 63),
        '{"version": 1, "findings": [{"fingerprint": "%s"}]}' % ("a" * 65),
        '{"version": 1, "findings": [{"fingerprint": "%s"}]}' % ("g" * 64),
        '{"version": 1, "findings": [{"fingerprint": "%s"}]}' % ("A" * 64)])
    def test_anything_else_is_not_a_baseline(self, tmp_path, text):
        f = tmp_path / "baseline.json"
        f.write_text(text, encoding="utf-8")
        with pytest.raises(BoostError) as e:
            installscan.load_baseline(f)
        assert e.value.message == "%s is not a boost audit baseline" % f
        assert e.value.hint == \
            "write one with `boost audit --update-baseline FILE`"


class TestUnaccepted:
    def test_only_high_and_medium_outside_the_baseline(self):
        found = {
            "a": [_finding("HIGH", "remote-exec", "a/SKILL.md", "c"),
                  _finding("MED", "credential-exfil", "a/x.sh", "p"),
                  _finding("LOW", "privilege-escalation", "a/SKILL.md", "s")],
            "b": [_finding("HIGH", "remote-exec", "b/SKILL.md", "c")]}
        installscan.stamp_fingerprints(found)
        accepted = frozenset({found["a"][0]["fingerprint"]})
        assert installscan.unaccepted(found, accepted) == {
            "a": [found["a"][1]], "b": [found["b"][0]]}

    def test_everything_accepted_is_nothing(self):
        found = {"a": [_finding("HIGH", "remote-exec", "a/SKILL.md", "c")]}
        installscan.stamp_fingerprints(found)
        assert installscan.unaccepted(
            found, frozenset({found["a"][0]["fingerprint"]})) == {}

    def test_a_low_is_never_unaccepted(self):
        found = {"a": [_finding("LOW", "privilege-escalation", "a", "s")]}
        installscan.stamp_fingerprints(found)
        assert installscan.unaccepted(found, frozenset()) == {}
