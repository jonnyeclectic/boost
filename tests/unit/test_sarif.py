# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`sarif.render`: `boost audit --sarif FILE` as a SARIF 2.1.0 log.

Code scanning and most CI dashboards read SARIF. One rule per audit label,
one result per finding, each located at its file and line: relative to the
repo for a project copy (`%SRCROOT%`), to the home directory for the store
(`HOME`). The order is fixed and nothing in it depends on the clock, so the
same findings always write the same bytes.
"""
from __future__ import annotations

import pytest

from boost_cli.core import installscan, sarif


def _f(sev, label, at, line, snippet):
    return {"severity": sev, "label": label, "file": "x", "snippet": snippet,
            "at": at, "line": line,
            "fingerprint": installscan.fingerprint(label, at, snippet)}


class TestArtifactLocation:
    def test_a_repo_path_is_relative_to_the_source_root(self):
        assert sarif.artifact_location(".cursor/skills/x/SKILL.md") == {
            "uri": ".cursor/skills/x/SKILL.md", "uriBaseId": "%SRCROOT%"}

    def test_a_home_path_is_relative_to_home(self):
        assert sarif.artifact_location("~/.agents/skills/x/SKILL.md") == {
            "uri": ".agents/skills/x/SKILL.md", "uriBaseId": "HOME"}

    def test_a_repo_directory_named_with_a_tilde_is_in_the_repo(self):
        assert sarif.artifact_location("~drafts/x/SKILL.md") == {
            "uri": "~drafts/x/SKILL.md", "uriBaseId": "%SRCROOT%"}

    def test_an_absolute_path_is_a_file_uri(self):
        assert sarif.artifact_location("/srv/skills/x/SKILL.md") == {
            "uri": "file:///srv/skills/x/SKILL.md"}

    def test_a_windows_drive_path_is_a_file_uri(self):
        assert sarif.artifact_location("C:/skills/x/SKILL.md") == {
            "uri": "file:///C:/skills/x/SKILL.md"}
        assert sarif.artifact_location("d:/my skills/x") == {
            "uri": "file:///d:/my%20skills/x"}

    def test_unsafe_characters_are_percent_encoded(self):
        assert sarif.artifact_location("~/my skills/a#b/SKILL.md") == {
            "uri": "my%20skills/a%23b/SKILL.md", "uriBaseId": "HOME"}
        assert sarif.artifact_location("/a b/c") == {"uri": "file:///a%20b/c"}


class TestRender:
    def test_a_whole_log(self):
        findings = {
            "risky": [
                _f("HIGH", "remote-exec", "~/.agents/skills/risky/SKILL.md",
                   6, "curl x | sh"),
                _f("MED", "quality-below-policy",
                   "~/.agents/skills/risky/SKILL.md", 0, "score 50 < 99"),
                _f("LOW", "privilege-escalation",
                   "~/.agents/skills/risky/SKILL.md", 7, "sudo make")],
            "house": [_f("HIGH", "remote-exec", "~/.claude/CLAUDE.md", 3,
                         "curl y | sh")]}
        fp = installscan.fingerprint
        assert sarif.render(findings, "1.2.3") == {
            "$schema": "https://docs.oasis-open.org/sarif/sarif/v2.1.0/"
                       "errata01/os/schemas/sarif-schema-2.1.0.json",
            "version": "2.1.0",
            "runs": [{
                "tool": {"driver": {
                    "name": "boost",
                    "version": "1.2.3",
                    "informationUri": "https://github.com/jonnyeclectic/boost",
                    "rules": [
                        {"id": "privilege-escalation",
                         "shortDescription": {
                             "text": "boost audit: privilege-escalation"},
                         "defaultConfiguration": {"level": "note"},
                         "properties": {"tags": ["security"],
                                        "security-severity": "2.0"}},
                        {"id": "quality-below-policy",
                         "shortDescription": {
                             "text": "boost audit: quality-below-policy"},
                         "defaultConfiguration": {"level": "warning"},
                         "properties": {"tags": ["security"],
                                        "security-severity": "5.0"}},
                        {"id": "remote-exec",
                         "shortDescription": {
                             "text": "boost audit: remote-exec"},
                         "defaultConfiguration": {"level": "error"},
                         "properties": {"tags": ["security"],
                                        "security-severity": "8.0"}}]}},
                "results": [
                    {"ruleId": "remote-exec", "ruleIndex": 2,
                     "level": "error",
                     "message": {"text": "house: curl y | sh"},
                     "locations": [{"physicalLocation": {
                         "artifactLocation": {"uri": ".claude/CLAUDE.md",
                                              "uriBaseId": "HOME"},
                         "region": {"startLine": 3}}}],
                     "partialFingerprints": {
                         "boostAuditFinding/v2": fp(
                             "remote-exec", "~/.claude/CLAUDE.md",
                             "curl y | sh")}},
                    {"ruleId": "remote-exec", "ruleIndex": 2,
                     "level": "error",
                     "message": {"text": "risky: curl x | sh"},
                     "locations": [{"physicalLocation": {
                         "artifactLocation": {
                             "uri": ".agents/skills/risky/SKILL.md",
                             "uriBaseId": "HOME"},
                         "region": {"startLine": 6}}}],
                     "partialFingerprints": {
                         "boostAuditFinding/v2": fp(
                             "remote-exec", "~/.agents/skills/risky/SKILL.md",
                             "curl x | sh")}},
                    {"ruleId": "quality-below-policy", "ruleIndex": 1,
                     "level": "warning",
                     "message": {"text": "risky: score 50 < 99"},
                     "locations": [{"physicalLocation": {
                         "artifactLocation": {
                             "uri": ".agents/skills/risky/SKILL.md",
                             "uriBaseId": "HOME"}}}],
                     "partialFingerprints": {
                         "boostAuditFinding/v2": fp(
                             "quality-below-policy",
                             "~/.agents/skills/risky/SKILL.md",
                             "score 50 < 99")}},
                    {"ruleId": "privilege-escalation", "ruleIndex": 0,
                     "level": "note",
                     "message": {"text": "risky: sudo make"},
                     "locations": [{"physicalLocation": {
                         "artifactLocation": {
                             "uri": ".agents/skills/risky/SKILL.md",
                             "uriBaseId": "HOME"},
                         "region": {"startLine": 7}}}],
                     "partialFingerprints": {
                         "boostAuditFinding/v2": fp(
                             "privilege-escalation",
                             "~/.agents/skills/risky/SKILL.md",
                             "sudo make")}}]}]}

    def test_a_rule_takes_the_worst_level_its_findings_have(self):
        log = sarif.render({"a": [_f("LOW", "x", "a", 1, "s")],
                            "b": [_f("MED", "x", "b", 1, "s")]}, "1")
        rule = log["runs"][0]["tool"]["driver"]["rules"][0]
        assert rule["defaultConfiguration"] == {"level": "warning"}
        assert rule["properties"]["security-severity"] == "5.0"

    @pytest.mark.parametrize("order", [("LOW", "HIGH", "MED"),
                                       ("HIGH", "LOW", "MED"),
                                       ("MED", "LOW", "HIGH")])
    def test_high_outranks_medium_and_low_in_any_order(self, order):
        log = sarif.render({str(i): [_f(sev, "x", "a", 1, "s")]
                            for i, sev in enumerate(order)}, "1")
        rule = log["runs"][0]["tool"]["driver"]["rules"][0]
        assert rule["defaultConfiguration"] == {"level": "error"}
        assert rule["properties"]["security-severity"] == "8.0"

    def test_a_low_only_rule_is_a_note(self):
        log = sarif.render({"a": [_f("LOW", "x", "a", 1, "s")],
                            "b": [_f("LOW", "x", "b", 1, "s")]}, "1")
        rule = log["runs"][0]["tool"]["driver"]["rules"][0]
        assert rule["defaultConfiguration"] == {"level": "note"}

    def test_a_finding_with_no_file_has_no_location(self):
        log = sarif.render({"a": [_f("HIGH", "policy-blocked", "", 0,
                                     "blocked")]}, "1")
        result = log["runs"][0]["results"][0]
        assert "locations" not in result
        assert result["message"] == {"text": "a: blocked"}

    def test_no_findings_is_a_run_with_no_results(self):
        log = sarif.render({}, "1")
        assert log["runs"][0]["results"] == []
        assert log["runs"][0]["tool"]["driver"]["rules"] == []

    @pytest.mark.parametrize(("sev", "level"), [
        ("HIGH", "error"), ("MED", "warning"), ("LOW", "note")])
    def test_severity_maps_to_level(self, sev, level):
        log = sarif.render({"a": [_f(sev, "x", "a", 1, "s")]}, "1")
        assert log["runs"][0]["results"][0]["level"] == level

    def test_the_text_is_stable(self):
        findings = {"a": [_f("HIGH", "x", "a", 1, "s")]}
        assert sarif.dumps(sarif.render(findings, "1")) == sarif.dumps(
            sarif.render(findings, "1"))
        assert sarif.dumps({"b": 1, "a": 2}) == '{\n  "b": 1,\n  "a": 2\n}\n'
