# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Functional tests: a command looking up an INSTALLED item reads its lock's tap.

``catalog.find_installed`` is unit-tested in ``tests/unit/test_find_installed``,
but a unit test cannot see a command that stops calling it: put
``catalog.find(name)`` back at any of the six call sites (info, stats, the
three reinstall branches, ``audit --skills``) and every unit test still passes,
while the command goes back to parsing every catalogue on the machine (471 on
a real install, ~0.4 s) to keep one tap's rows. So each command runs here as a
user runs it, on two taps that both ship the installed name, with
``catalog.load_tap`` -- which every catalogue read goes through, the
whole-corpus ``all_entries`` included -- recording the taps it is asked for.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from boost_cli.core import catalog


def _commit(tap_dir, relpath, content):
    p = tap_dir / relpath
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    for argv in (["add", "-A"], ["commit", "-qm", "add %s" % relpath]):
        subprocess.run(["git", "-C", str(tap_dir), *argv],
                       check=True, capture_output=True)


@pytest.fixture()
def reads(monkeypatch):
    """Start recording catalogue reads: ``reads()`` -> the live record.

    Called *after* the test's own installs, which read every tap by design.
    ``taps`` lists each ``load_tap`` by tap name; ``whole`` counts
    ``all_entries`` calls, the unqualified ``find``'s read.
    """
    def start():
        seen: dict = {"taps": [], "whole": 0}
        real_load_tap, real_all_entries = catalog.load_tap, catalog.all_entries

        def load_tap(tap, rebuild=False):
            seen["taps"].append(tap.name)
            return real_load_tap(tap, rebuild)

        def all_entries():
            seen["whole"] += 1
            return real_all_entries()

        monkeypatch.setattr(catalog, "load_tap", load_tap)
        monkeypatch.setattr(catalog, "all_entries", all_entries)
        return seen
    return start


def _only(seen, tap):
    assert seen["whole"] == 0, seen
    assert set(seen["taps"]) == {tap}, seen


class TestOnlyTheLockTapIsRead:
    """``rival_tap`` ships ``brainstorming`` too, so a whole read loads it."""

    def test_info(self, boost, rival_tap, reads):
        boost("install", "fixture-tap:brainstorming")
        seen = reads()
        r = boost("info", "brainstorming")
        assert "[installed]" in r.out
        assert "A rival ideation skill" not in r.out
        _only(seen, "fixture-tap")

    def test_info_json(self, boost, rival_tap, reads):
        boost("install", "fixture-tap:brainstorming")
        seen = reads()
        data = json.loads(boost("info", "brainstorming", "--json").out)
        assert data["tap"] == "fixture-tap"
        assert data["latest"] == "1.4.0"
        _only(seen, "fixture-tap")

    def test_stats(self, boost, rival_tap, reads):
        boost("install", "fixture-tap:brainstorming")
        seen = reads()
        data = json.loads(boost("stats", "brainstorming", "--json").out)
        assert data["name"] == "brainstorming"
        _only(seen, "fixture-tap")

    def test_reinstall_a_skill(self, boost, rival_tap, reads):
        boost("install", "fixture-tap:brainstorming")
        seen = reads()
        r = boost("reinstall", "brainstorming")
        assert "reinstalled brainstorming v1.4.0" in r.out
        _only(seen, "fixture-tap")

    def test_reinstall_a_project_skill(self, boost, rival_tap, reads,
                                       tmp_path, monkeypatch):
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        boost("install", "--local", "fixture-tap:brainstorming")
        seen = reads()
        r = boost("reinstall", "brainstorming")
        assert "reinstalled brainstorming" in r.out
        _only(seen, "fixture-tap")

    def test_reinstall_a_rule(self, boost, tapped, reads, fixture_tap_src,
                              tmp_path):
        # A second tap whose rule has a homonym in no other: the lock's tap
        # is still the one read, not every tap configured beside it.
        rules = shutil.copytree(fixture_tap_src, tmp_path / "rule-tap")
        _commit(rules, "rules/house.mdc",
                "---\nname: house-style\nversion: 1.0.0\n---\n\nUse tabs.\n")
        boost("tap", rules)
        boost("install", "house-style")
        seen = reads()
        r = boost("reinstall", "house-style")
        assert "reinstalled rule house-style v1.0.0" in r.out
        _only(seen, "rule-tap")

    def test_audit_skills(self, boost, rival_tap, reads):
        boost("install", "fixture-tap:brainstorming")
        seen = reads()
        r = boost("audit", "--skills", "--json", expect=None)
        assert json.loads(r.out)["skills_scanned"] == 1
        _only(seen, "fixture-tap")
