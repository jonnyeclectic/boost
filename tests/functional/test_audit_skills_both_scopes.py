# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost audit --skills` reports a `--local` skill, as `boost audit` does.

The trust report read the user lock alone, so in a repo whose skills were all
installed `--local` from an unsigned tap it printed "no skills installed" (or
"all N installed skills signed, current and conflict-free") while `boost
audit` beside it scanned them. Project rows are labelled "<name> (project)",
the way `outdated` and `decay` word them, and take part in conflict pairing.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

_UNSIGNED = {"severity": "LOW", "label": "unsigned-tap",
             "detail": "tap publishes no signature"}


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    d = tmp_path / "trust-repo"
    (d / ".git").mkdir(parents=True)
    monkeypatch.chdir(d)
    return d.resolve()


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True,
                   capture_output=True)


@pytest.fixture()
def conflict_tap(boost, sandbox, tmp_path):
    """A tap whose `alpha` declares a conflict with its `beta`, and whose
    `gamma` declares one with itself."""
    root = tmp_path / "conflict-tap"
    for name, extra in (("alpha", "conflicts: beta\n"), ("beta", ""),
                        ("gamma", "conflicts: gamma\n")):
        md = root / "skills" / name / "SKILL.md"
        md.parent.mkdir(parents=True)
        md.write_text("---\nname: %s\ndescription: the %s skill\n"
                      "version: 1.0.0\n%s---\n\n# %s\n\nDo the %s thing.\n"
                      % (name, name, extra, name, name), encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "conflict@boost.test")
    _git(root, "config", "user.name", "Conflict Tap")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "alpha and beta")
    boost("tap", root)
    return root


def _audit(boost, expect=0):
    return json.loads(boost("audit", "--skills", "--json", expect=expect).out)


class TestProjectRows:
    def test_a_project_skill_is_in_the_trust_report(self, boost, tapped, repo):
        boost("install", "--local", "cowboy-coding")
        assert _audit(boost) == {
            "skills_scanned": 1,
            "findings": {"cowboy-coding (project)": [
                _UNSIGNED | {"scope": "project"}]},
            "counts": {"HIGH": 0, "MED": 0, "LOW": 1}}
        r = boost("audit", "--skills")
        assert "trust audit — 1 skill\n" in r.out
        assert "  cowboy-coding (project)\n" in r.out
        assert "0 high · 0 medium · 1 low across 1 of 1 skill" in r.out

    def test_one_name_in_both_scopes_is_two_rows(self, boost, tapped, repo):
        boost("install", "brainstorming")
        boost("install", "--local", "brainstorming")
        assert _audit(boost) == {
            "skills_scanned": 2,
            "findings": {
                "brainstorming": [_UNSIGNED | {"scope": "user"}],
                "brainstorming (project)": [_UNSIGNED | {"scope": "project"}]},
            "counts": {"HIGH": 0, "MED": 0, "LOW": 2}}

    def test_a_project_skill_behind_its_tap(self, boost, fixture_tap_src,
                                            tmp_path, repo):
        tap_dir = shutil.copytree(fixture_tap_src, tmp_path / "behind-tap")
        boost("tap", tap_dir)
        boost("install", "--local", "brainstorming")
        md = tap_dir / "skills" / "brainstorming" / "SKILL.md"
        md.write_text(md.read_text(encoding="utf-8").replace(
            "version: 1.4.0", "version: 1.5.0"), encoding="utf-8")
        _git(tap_dir, "commit", "-aqm", "bump brainstorming")
        boost("update", "--taps-only")
        assert _audit(boost)["findings"] == {"brainstorming (project)": [
            {"severity": "LOW", "label": "behind-tap",
             "detail": "tap has a newer copy (version)", "scope": "project"},
            _UNSIGNED | {"scope": "project"}]}


class TestConflictsAcrossScopes:
    def test_a_user_skill_conflicting_with_a_project_one(self, boost,
                                                          conflict_tap, repo):
        boost("install", "alpha")
        boost("install", "--local", "beta")
        data = _audit(boost, expect=1)
        assert data["findings"] == {
            "alpha": [{"severity": "MED", "label": "conflict",
                       "detail": "declares a conflict with beta (project)",
                       "scope": "user"},
                      _UNSIGNED | {"scope": "user"}],
            "beta (project)": [_UNSIGNED | {"scope": "project"}]}
        r = boost("audit", "--skills", expect=1)
        assert "declares a conflict with beta (project)" in r.out

    def test_a_project_skill_conflicting_with_a_user_one(self, boost,
                                                          conflict_tap, repo):
        boost("install", "--local", "alpha")
        boost("install", "beta")
        data = _audit(boost, expect=1)
        assert data["findings"] == {
            "alpha (project)": [{"severity": "MED", "label": "conflict",
                                 "detail": "declares a conflict with beta",
                                 "scope": "project"},
                                _UNSIGNED | {"scope": "project"}],
            "beta": [_UNSIGNED | {"scope": "user"}]}

    def test_a_skill_does_not_conflict_with_its_other_scope(
            self, boost, conflict_tap, repo):
        # `gamma` names itself; the user and project rows of it are one
        # skill installed twice, not two skills in conflict.
        boost("install", "gamma")
        boost("install", "--local", "gamma")
        assert _audit(boost) == {
            "skills_scanned": 2,
            "findings": {
                "gamma": [_UNSIGNED | {"scope": "user"}],
                "gamma (project)": [_UNSIGNED | {"scope": "project"}]},
            "counts": {"HIGH": 0, "MED": 0, "LOW": 2}}
