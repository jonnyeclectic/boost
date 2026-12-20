# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Functional tests: a command looking up an INSTALLED item reads its lock's tap.

``catalog.find_installed`` is unit-tested in ``tests/unit/test_find_installed``,
but a unit test cannot see a command that stops calling it: put
``catalog.find(name)`` back at any of the call sites (info, stats, the
three reinstall branches, ``audit --skills``; below, info on a rule or a
workflow, MCP ``boost_info`` and the two repair lookups) and every unit test
still passes, while the command goes back to parsing every catalogue on the
machine (471 on a real install, ~0.4 s) to keep one tap's rows. So each command runs here as a
user runs it, on two taps that both ship the installed name, with
``catalog.load_tap`` -- which every catalogue read goes through, the
whole-corpus ``all_entries`` included -- recording the taps it is asked for.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from boost_cli.core import catalog, util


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


# Two taps shipping one rule, one workflow and one skill under the same names.
# `first-tap` is tapped first, so its rows lead the whole-corpus find, at a
# louder version and in other words: a lookup that kept the wrong row shows it.
_HOMONYMS = {
    "rules/house.mdc":
        "---\nname: house-style\ndescription: %s house style\n"
        "version: %s\n---\n\nUse tabs.\n",
    "commands/ship-it.md":
        "---\nname: ship-it\ndescription: %s release\nversion: %s\n---\n\n"
        "Ship $ARGUMENTS.\n",
    "skills/pair-review/SKILL.md":
        "---\nname: pair-review\ndescription: %s review\nversion: %s\n---\n\n"
        "# Pair review\n\nRead it twice.\n",
}


@pytest.fixture()
def homonyms(boost, sandbox, tmp_path):
    """``first-tap`` and ``lock-tap`` both ship all three names; everything is
    installed from ``lock-tap``, which then publishes a v2, so each card has
    an update and a ``latest`` to report. Returns the lock tap's source."""
    roots = {}
    for tap, who, ver in (("first-tap", "Another tap's", "9.9.9"),
                          ("lock-tap", "The installed", "1.0.0")):
        root = roots[tap] = tmp_path / tap
        for rel, text in _HOMONYMS.items():
            _write(root, rel, text % (who, ver))
        for argv in (["init", "-q"],
                     ["config", "user.email", "homonym@boost.test"],
                     ["config", "user.name", "Homonym Tap"],
                     ["add", "-A"], ["commit", "-qm", "three items"]):
            subprocess.run(["git", "-C", str(root), *argv], check=True,
                           capture_output=True)
        boost("tap", root)
    for name in ("house-style", "ship-it", "pair-review"):
        boost("install", "lock-tap:" + name)
    for rel, text in _HOMONYMS.items():
        _commit(roots["lock-tap"], rel,
                (text % ("The upstream", "2.0.0")) + "\nAnd again.\n")
    boost("update", "--taps-only")
    return roots["lock-tap"]


def _write(root, rel, content):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")


def _bytes(result):
    """What a user sees of a CLI result (rc, stdout, stderr), or an MCP reply."""
    if hasattr(result, "rc"):
        return result.rc, result.out, result.err
    return result


def _as_before(monkeypatch):
    """Put the whole-corpus ``find`` back where ``find_installed`` now reads."""
    monkeypatch.setattr(catalog, "find_installed",
                        lambda name, lock: catalog.find(name))


class TestRulesWorkflowsAndRepairsReadOnlyTheLockTap:
    """The four sites #1466 left on ``catalog.find(name)`` + a lock-tap filter:
    `info` on a rule or workflow, MCP ``boost_info``, and the two repair
    lookups `heal` and `sync` plan from. Each answer is the one the whole
    find gave -- captured with that find put back -- and only ``lock-tap``,
    never its homonym ``first-tap``, is read for it."""

    def _same(self, monkeypatch, reads, run):
        # `installed 3s ago` must not tick between the two runs.
        monkeypatch.setattr(util, "rel_time", lambda iso, now=None: "then")
        with monkeypatch.context() as m:
            _as_before(m)
            before = run()
        seen = reads()
        after = run()
        assert _bytes(after) == _bytes(before)
        _only(seen, "lock-tap")
        return after

    @pytest.mark.parametrize("name", ["house-style", "ship-it"])
    def test_info(self, boost, homonyms, reads, monkeypatch, name):
        r = self._same(monkeypatch, reads,
                       lambda: boost("info", name))
        assert "update available" in r.out
        assert "2.0.0" in r.out
        assert "9.9.9" not in r.out and "Another tap's" not in r.out

    @pytest.mark.parametrize("name", ["house-style", "ship-it"])
    def test_info_json(self, boost, homonyms, reads, monkeypatch, name):
        r = self._same(monkeypatch, reads,
                       lambda: boost("info", name, "--json"))
        data = json.loads(r.out)
        assert (data["tap"], data["latest"], data["update_available"]) == (
            "lock-tap", "2.0.0", True)
        assert data["upstream_description"].startswith("The upstream")

    @pytest.mark.parametrize("name", ["house-style", "ship-it",
                                      "pair-review"])
    def test_mcp_boost_info(self, boost, homonyms, reads, monkeypatch,
                            name):
        from boost_cli.commands import configuration
        text, is_error = self._same(
            monkeypatch, reads,
            lambda: configuration._mcp_tool("boost_info", {"name": name}))
        assert is_error is False
        assert "tap: lock-tap" in text and "latest: 2.0.0" in text
        assert "9.9.9" not in text and "Another tap's" not in text

    def test_sync_preview_of_a_missing_store_dir(self, boost, homonyms,
                                                 reads, monkeypatch):
        from boost_cli.core import paths
        util.rmtree(paths.store_dir() / "pair-review")
        r = self._same(monkeypatch, reads,
                       lambda: boost("heal", "--dry-run", expect=None))
        assert "would reinstall pair-review from lock-tap" in r.out

    def test_sync_preview_of_missing_workflow_files(self, boost, homonyms,
                                                    reads, monkeypatch):
        from boost_cli.core import lockfile
        for m in lockfile.get_workflow("ship-it")["materializations"]:
            Path(m["path"]).unlink()
        r = self._same(monkeypatch, reads,
                       lambda: boost("heal", "--dry-run", expect=None))
        assert "would re-materialize workflow ship-it from lock-tap" in r.out

    def test_heal_preview_of_a_project_skill(self, boost, homonyms, reads,
                                             monkeypatch, tmp_path):
        from boost_cli.core import integrity, projectlock
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        boost("install", "--local", "lock-tap:pair-review")
        entry = projectlock.get_skill(repo, "pair-review")
        for d in integrity.project_skill_dirs(entry, repo):
            util.rmtree(d)
        r = self._same(monkeypatch, reads,
                       lambda: boost("heal", "--dry-run", expect=None))
        assert "would re-materialize project skill pair-review" in r.out
        assert "from lock-tap" in r.out
