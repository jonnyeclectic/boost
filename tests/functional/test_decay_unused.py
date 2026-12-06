# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Functional tests: `boost decay --unused` and doctor's `unused-skills` note.

Claude Code records skill use in ``~/.claude.json`` under ``skillUsage``. A
fresh install is always too new to judge, so each test backdates the lock's
``installed_at`` and plants that file in the sandbox HOME; the real one is
never read (the sandbox clears ``CLAUDE_CONFIG_DIR`` and moves ``HOME``).
"""
from __future__ import annotations

import json
import time

import pytest

from boost_cli.core import listing, lockfile, paths, util

DAY = 86_400_000
NO_DATA = ("no skill usage data: ~/.claude.json has no readable `skillUsage`, "
           "so no skill can be called unused")
HINT = ("`boost uninstall NAME` removes one; `disable-model-invocation: true` "
        "in its SKILL.md keeps it and leaves its description out of the listing")


def _now() -> int:
    return int(time.time() * 1000)


def _installed_days_ago(name: str, days: float) -> str:
    stamp = util.iso_from_epoch((_now() - days * DAY) / 1000)

    def fn(entry):
        entry["installed_at"] = stamp
    lockfile.update_skill(name, fn)
    return stamp


def _usage(sandbox, records: dict | None, **extra) -> None:
    data = {"oauthAccount": {"emailAddress": "secret@example.com"}, **extra}
    if records is not None:
        data["skillUsage"] = records
    (sandbox / ".claude.json").write_text(json.dumps(data), encoding="utf-8")


def _cost(name: str) -> int:
    found = listing.skill_cost(paths.home() / ".claude" / "skills" / name)
    assert found
    return found


def _said(r) -> str:
    return " ".join(r.out.split())


@pytest.fixture
def old(installed, sandbox):
    """brainstorming, installed 60 days ago; returns its lock stamp."""
    return _installed_days_ago(installed, 60)


class TestUnused:
    def test_without_usage_data_one_line_and_exit_0(self, boost, old, sandbox):
        r = boost("decay", "--unused")
        assert r.out.splitlines() == ["  " + NO_DATA]
        _usage(sandbox, None)
        assert boost("decay", "--unused").out.splitlines() == ["  " + NO_DATA]
        _usage(sandbox, {"brainstorming": {"usageCount": 0, "lastUsedAt": 1}})
        assert boost("decay", "--unused").out.splitlines() == ["  " + NO_DATA]

    def test_never_used_is_listed_with_its_cost(self, boost, old, sandbox):
        _usage(sandbox, {"plug:brainstorming": {"usageCount": 2,
                                                "lastUsedAt": _now()}})
        r = boost("decay", "--unused")
        cost = _cost("brainstorming")
        lines = r.out.splitlines()
        assert lines[0].split() == ["SKILL", "INSTALLED", "LAST", "USED",
                                    "LISTING"]
        assert lines[1].split() == ["brainstorming", "60d", "ago", "never",
                                    format(cost, ",")]
        said = _said(r)
        assert ("1 skill linked into Claude Code has no recorded use in 30 "
                "days: %s chars of its always-loaded skill listing"
                % format(cost, ",")) in said
        assert HINT in said
        assert "too new" not in said
        assert "secret@example.com" not in r.out + r.err

    def test_a_use_before_the_window_is_listed(self, boost, old, sandbox):
        _usage(sandbox, {"brainstorming": {"usageCount": 3,
                                           "lastUsedAt": _now() - 40 * DAY}})
        r = boost("decay", "--unused")
        assert r.out.splitlines()[1].split()[:5] == [
            "brainstorming", "60d", "ago", "5w", "ago"]

    def test_a_recent_use_is_not(self, boost, old, sandbox):
        _usage(sandbox, {"brainstorming": {"usageCount": 1,
                                           "lastUsedAt": _now() - DAY}})
        r = boost("decay", "--unused")
        assert _said(r) == ("○ no boost skill linked into Claude Code has "
                            "gone 30 days unused")

    def test_a_fresh_install_is_left_out_and_counted(self, boost, installed,
                                                     sandbox):
        _usage(sandbox, {})
        r = boost("decay", "--unused")
        assert _said(r) == (
            "○ no boost skill linked into Claude Code has gone 30 days unused "
            "1 skill installed in the last 30 days left out: too new to judge")

    def test_days_moves_both_windows(self, boost, installed, sandbox):
        _installed_days_ago(installed, 10)
        _usage(sandbox, {"brainstorming": {"usageCount": 1,
                                           "lastUsedAt": _now() - 8 * DAY}})
        assert "too new to judge" in _said(boost("decay", "--unused"))
        r = boost("decay", "--unused", "--days", "7")
        assert r.out.splitlines()[1].split()[:3] == ["brainstorming", "10d",
                                                     "ago"]
        assert "has no recorded use in 7 days" in _said(r)

    def test_a_skill_not_linked_into_claude_code_is_not_judged(
            self, boost, old, sandbox):
        (paths.home() / ".claude" / "skills" / "brainstorming").unlink()
        _usage(sandbox, {})
        r = boost("decay", "--unused")
        assert _said(r) == ("○ no boost skill linked into Claude Code has "
                            "gone 30 days unused")

    @pytest.mark.parametrize("argv", [("--days", "7"), ("--unused", "--days", "0"),
                                      ("--unused", "--days", "x")])
    def test_bad_flags_are_usage_errors(self, boost, sandbox, argv):
        r = boost("decay", *argv, expect=2)
        assert r.out == ""

    def test_json(self, boost, old, sandbox):
        last = _now() - 45 * DAY
        _usage(sandbox, {"brainstorming": {"usageCount": 7, "lastUsedAt": last}})
        data = json.loads(boost("decay", "--unused", "--json").out)
        cost = _cost("brainstorming")
        assert data == {
            "usage_data": True, "source": "~/.claude.json", "days": 30,
            "skills": [{"name": "brainstorming", "installed_at": old,
                        "last_used": util.iso_from_epoch(last / 1000),
                        "uses": 7, "chars": cost}],
            "total_chars": cost, "too_new": 0}

    def test_json_without_data_keeps_the_shape(self, boost, old, sandbox):
        data = json.loads(boost("decay", "--unused", "--json", "--days",
                                "9").out)
        assert data == {"usage_data": False, "source": "~/.claude.json",
                        "days": 9, "skills": [], "total_chars": 0,
                        "too_new": 0}

    def test_json_counts_the_too_new(self, boost, installed, sandbox):
        _usage(sandbox, {})
        data = json.loads(boost("decay", "--unused", "--json").out)
        assert (data["skills"], data["total_chars"], data["too_new"]) == (
            [], 0, 1)

    def test_a_relocated_claude_home_reads_its_own_file(
            self, boost, old, sandbox, tmp_path):
        from boost_cli.core import config
        home = tmp_path / "profile"
        (home / "skills").mkdir(parents=True)
        cfg = config.load()
        cfg["agents"]["claude-code"]["dir"] = str(home / "skills")
        config.save(cfg)
        boost("sync")
        _usage(sandbox, {})
        (home / ".claude.json").write_text(json.dumps({"skillUsage": {
            "brainstorming": {"usageCount": 1, "lastUsedAt": _now()}}}),
            encoding="utf-8")
        data = json.loads(boost("decay", "--unused", "--json").out)
        assert data["usage_data"] is True
        assert data["source"] == str(home / ".claude.json")
        assert data["skills"] == []

    def test_plain_decay_is_unchanged(self, boost, old, sandbox):
        _usage(sandbox, {})
        data = json.loads(boost("decay", "--json").out)
        assert list(data) == ["skills"]
        assert data["skills"][0]["name"] == "brainstorming"


def _doctor(boost):
    r = boost("doctor", "--json", expect=None)
    return r.rc, json.loads(r.out)


def _unused_checks(payload):
    return [c for c in payload["checks"] if c["name"] == "unused-skills"]


class TestDoctor:
    def test_a_note_when_one_qualifies(self, boost, old, sandbox):
        rc_before, before = _doctor(boost)
        _usage(sandbox, {})
        rc_after, after = _doctor(boost)
        cost = _cost("brainstorming")
        assert _unused_checks(after) == [{
            "name": "unused-skills", "status": "info",
            "message": "1 skill linked into Claude Code has no recorded use in "
                       "30 days (%s chars of listing) · `boost decay --unused`"
                       % format(cost, ","),
            "hint": None}]
        assert (rc_after, after["issues"], after["ok"]) == (
            rc_before, before["issues"], before["ok"])
        r = boost("doctor", expect=rc_before)
        assert "no recorded use in 30 days" in _said(r)

    def test_silent_without_data_or_when_used(self, boost, old, sandbox):
        assert _unused_checks(_doctor(boost)[1]) == []
        _usage(sandbox, {"brainstorming": {"usageCount": 1,
                                           "lastUsedAt": _now()}})
        assert _unused_checks(_doctor(boost)[1]) == []

    def test_silent_for_a_fresh_install(self, boost, installed, sandbox):
        _usage(sandbox, {})
        assert _unused_checks(_doctor(boost)[1]) == []
