# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Functional tests: `boost decay --unused` and doctor's `unused-skills` note.

Claude Code records skill use in its profile's ``.claude.json`` under
``skillUsage``. A skill is judged from the later of its lock's
``installed_at`` and the time its link was made, so each test that wants a
skill judged backdates both, and plants that file in the sandbox HOME; the
real one is never read (the sandbox clears ``CLAUDE_CONFIG_DIR`` and moves
``HOME``).
"""
from __future__ import annotations

import json
import os
import time

import pytest

from boost_cli.core import listing, lockfile, paths, util

DAY = 86_400_000
NO_DATA = ("no skill usage data: no readable `skillUsage` in ~/.claude.json, "
           "so no skill can be called unused")
NONE_UNUSED = ("○ no boost skill linked into Claude Code has gone 30 days "
               "unused")
NOT_LINKED = "○ no boost skill is linked into Claude Code"
HINT = ("`boost uninstall NAME` removes one from every agent and from the "
        "listing")


def _now() -> int:
    return int(time.time() * 1000)


def _other() -> dict:
    """Somebody else's skill, used just now: a usage map with data in it."""
    return {"some-other-skill": {"usageCount": 5, "lastUsedAt": _now()}}


def _installed_days_ago(name: str, days: float) -> str:
    stamp = util.iso_from_epoch((_now() - days * DAY) / 1000)

    def fn(entry):
        entry["installed_at"] = stamp
    lockfile.update_skill(name, fn)
    return stamp


def _profiles() -> list:
    home = paths.home()
    return [home / ".claude" / "skills", home / ".claude-personal" / "skills"]


def _link_time(link, when: float) -> None:
    """Set the link's own mtime; skip where the platform cannot (Windows)."""
    if os.utime not in os.supports_follow_symlinks:
        pytest.skip("cannot set a symlink's own mtime on this platform")
    os.utime(link, (when, when), follow_symlinks=False)


def _aged(name: str, days: float) -> str:
    """Backdate ``name``'s install and each of its links by ``days``."""
    stamp = _installed_days_ago(name, days)
    when = (_now() - days * DAY) / 1000
    for d in _profiles():
        link = d / name
        if os.path.islink(link):
            _link_time(link, when)
    return stamp


def _usage(where, records: dict | None, **extra) -> None:
    data = {"oauthAccount": {"emailAddress": "secret@example.com"}, **extra}
    if records is not None:
        data["skillUsage"] = records
    where.write_text(json.dumps(data), encoding="utf-8")


def _cost(name: str) -> int:
    found = listing.skill_cost(paths.home() / ".claude" / "skills" / name)
    assert found
    return found


def _said(r) -> str:
    return " ".join(r.out.split())


def _summary(n_skills: str, verb: str, days: int, chars: int) -> str:
    return ("%s linked into Claude Code %s no use in %d days in Claude Code's "
            "undocumented `skillUsage` record: %s chars of its always-loaded "
            "skill listing" % (n_skills, verb, days, format(chars, ",")))


@pytest.fixture
def old(installed, sandbox):
    """brainstorming, installed and linked 60 days ago; returns its stamp."""
    return _aged(installed, 60)


@pytest.fixture
def personal(boost, sandbox):
    """A second Claude Code profile, ``~/.claude-personal``, enabled."""
    home = sandbox / ".claude-personal"
    (home / "skills").mkdir(parents=True)
    _usage(home / ".claude.json", _other())
    boost("config", "set", "agents.claude-personal.dir", home / "skills")
    boost("config", "set", "agents.claude-personal.enabled", "true")
    return home


class TestUnused:
    def test_without_usage_data_one_line_and_exit_0(self, boost, old, sandbox):
        r = boost("decay", "--unused")
        assert r.out.splitlines() == ["  " + NO_DATA]
        for records in (None, {"brainstorming": {"usageCount": 0,
                                                 "lastUsedAt": 1}}, {}):
            _usage(sandbox / ".claude.json", records)
            r = boost("decay", "--unused")
            assert r.out.splitlines() == ["  " + NO_DATA], records

    def test_never_used_is_listed_with_its_cost(self, boost, old, sandbox):
        _usage(sandbox / ".claude.json",
               {"plug:brainstorming": {"usageCount": 2, "lastUsedAt": _now()}})
        r = boost("decay", "--unused")
        cost = _cost("brainstorming")
        lines = r.out.splitlines()
        assert lines[0].split() == ["SKILL", "INSTALLED", "LAST", "USED",
                                    "LISTING"]
        assert lines[1].split() == ["brainstorming", "60d", "ago", "none",
                                    "recorded", format(cost, ",")]
        said = _said(r)
        assert _summary("1 skill", "has", 30, cost) in said
        assert HINT in said
        assert "too new" not in said and "left out" not in said
        assert "secret@example.com" not in r.out + r.err

    def test_a_use_before_the_window_is_listed(self, boost, old, sandbox):
        _usage(sandbox / ".claude.json",
               {"brainstorming": {"usageCount": 3,
                                  "lastUsedAt": _now() - 40 * DAY}})
        r = boost("decay", "--unused")
        assert r.out.splitlines()[1].split()[:5] == [
            "brainstorming", "60d", "ago", "5w", "ago"]

    def test_a_recent_use_is_not(self, boost, old, sandbox):
        _usage(sandbox / ".claude.json",
               {"brainstorming": {"usageCount": 1,
                                  "lastUsedAt": _now() - DAY}})
        assert _said(boost("decay", "--unused")) == NONE_UNUSED

    def test_a_fresh_install_is_left_out_and_counted(self, boost, installed,
                                                     sandbox):
        _usage(sandbox / ".claude.json", _other())
        r = boost("decay", "--unused")
        assert _said(r) == (
            NONE_UNUSED + " 1 skill installed or relinked in the last 30 days "
            "left out: too new to judge")

    def test_an_old_install_linked_just_now_is_too_new(self, boost, installed,
                                                       sandbox):
        # Quarantine and release, or claude-code re-enabled then `boost
        # sync`, keep installed_at and make the link fresh: the skill was
        # not in Claude Code's listing to be used until now.
        _installed_days_ago(installed, 90)
        _usage(sandbox / ".claude.json", _other())
        data = json.loads(boost("decay", "--unused", "--json").out)
        assert (data["skills"], data["too_new"]) == ([], 1)

    def test_a_quarantined_and_released_skill_is_too_new(self, boost, old,
                                                         sandbox):
        _usage(sandbox / ".claude.json", _other())
        boost("quarantine", "brainstorming")
        boost("quarantine", "--release", "brainstorming")
        data = json.loads(boost("decay", "--unused", "--json").out)
        assert (data["skills"], data["too_new"]) == ([], 1)

    def test_an_unreadable_stamp_falls_back_to_the_link(self, boost, installed,
                                                        sandbox):
        def fn(entry):
            entry["installed_at"] = "2026-12-06T10:17:29.123Z"
        lockfile.update_skill(installed, fn)
        _usage(sandbox / ".claude.json", _other())
        data = json.loads(boost("decay", "--unused", "--json").out)
        assert (data["skills"], data["too_new"]) == ([], 1)

    def test_days_moves_both_windows(self, boost, installed, sandbox):
        _aged(installed, 10)
        _usage(sandbox / ".claude.json",
               {"brainstorming": {"usageCount": 1,
                                  "lastUsedAt": _now() - 8 * DAY}})
        assert "too new to judge" in _said(boost("decay", "--unused"))
        r = boost("decay", "--unused", "--days", "7")
        assert r.out.splitlines()[1].split()[:3] == ["brainstorming", "10d",
                                                     "ago"]
        assert _summary("1 skill", "has", 7, _cost("brainstorming")) in _said(r)

    def test_nothing_linked_says_so(self, boost, old, sandbox):
        (paths.home() / ".claude" / "skills" / "brainstorming").unlink()
        _usage(sandbox / ".claude.json", _other())
        assert _said(boost("decay", "--unused")) == NOT_LINKED
        boost("config", "set", "agents.claude-code.enabled", "false")
        assert _said(boost("decay", "--unused")) == NOT_LINKED

    @pytest.mark.parametrize("argv", [("--days", "7"), ("--unused", "--days", "0"),
                                      ("--unused", "--days", "x")])
    def test_bad_flags_are_usage_errors(self, boost, sandbox, argv):
        r = boost("decay", *argv, expect=2)
        assert r.out == ""

    def test_help_names_the_source_as_undocumented(self, boost, sandbox):
        r = boost("decay", "--help")
        assert ("Claude Code's undocumented `skillUsage` record"
                in " ".join(r.out.split()))

    def test_json(self, boost, old, sandbox):
        last = _now() - 45 * DAY
        _usage(sandbox / ".claude.json",
               {"brainstorming": {"usageCount": 7, "lastUsedAt": last}})
        data = json.loads(boost("decay", "--unused", "--json").out)
        cost = _cost("brainstorming")
        since = data["skills"][0].pop("since")
        assert abs(util.epoch_from_iso(since) - util.epoch_from_iso(old)) <= 1
        assert data == {
            "usage_data": True, "sources": ["~/.claude.json"], "days": 30,
            "skills": [{"name": "brainstorming", "installed_at": old,
                        "last_used": util.iso_from_epoch(last / 1000),
                        "uses": 7, "chars": cost}],
            "total_chars": cost, "too_new": 0, "no_usage_data": 0}

    def test_json_without_data_keeps_the_shape(self, boost, old, sandbox):
        data = json.loads(boost("decay", "--unused", "--json", "--days",
                                "9").out)
        assert data == {"usage_data": False, "sources": ["~/.claude.json"],
                        "days": 9, "skills": [], "total_chars": 0,
                        "too_new": 0, "no_usage_data": 0}

    def test_json_counts_the_too_new(self, boost, installed, sandbox):
        _usage(sandbox / ".claude.json", _other())
        data = json.loads(boost("decay", "--unused", "--json").out)
        assert (data["skills"], data["total_chars"], data["too_new"]) == (
            [], 0, 1)

    def test_a_relocated_claude_home_reads_its_own_file(
            self, boost, old, sandbox, tmp_path):
        home = tmp_path / "profile"
        (home / "skills").mkdir(parents=True)
        boost("config", "set", "agents.claude-code.dir", home / "skills")
        boost("sync")
        _link_time(home / "skills" / "brainstorming", (_now() - 60 * DAY) / 1000)
        _usage(sandbox / ".claude.json", _other())
        _usage(home / ".claude.json", {})
        data = json.loads(boost("decay", "--unused", "--json").out)
        assert data["sources"] == [str(home / ".claude.json")]
        assert data["usage_data"] is False
        _usage(home / ".claude.json", _other())
        data = json.loads(boost("decay", "--unused", "--json").out)
        assert [s["name"] for s in data["skills"]] == ["brainstorming"]

    def test_plain_decay_is_unchanged(self, boost, old, sandbox):
        _usage(sandbox / ".claude.json", _other())
        data = json.loads(boost("decay", "--json").out)
        assert list(data) == ["skills"]
        assert data["skills"][0]["name"] == "brainstorming"


class TestProfiles:
    """A skill boost links into two Claude Code profiles is judged on both."""

    def test_a_use_in_the_second_profile_counts(self, boost, installed,
                                                sandbox, personal):
        boost("sync")
        assert os.path.islink(personal / "skills" / "brainstorming")
        _aged(installed, 60)
        _usage(sandbox / ".claude.json", _other())
        _usage(personal / ".claude.json",
               {"brainstorming": {"usageCount": 40,
                                  "lastUsedAt": _now() - 3_600_000}})
        data = json.loads(boost("decay", "--unused", "--json").out)
        assert data["sources"] == ["~/.claude.json",
                                   "~/.claude-personal/.claude.json"]
        assert (data["skills"], data["no_usage_data"]) == ([], 0)
        assert _said(boost("decay", "--unused")) == NONE_UNUSED

    def test_unused_in_both_is_listed_with_uses_merged(self, boost, installed,
                                                       sandbox, personal):
        boost("sync")
        _aged(installed, 60)
        a, b = _now() - 50 * DAY, _now() - 40 * DAY
        _usage(sandbox / ".claude.json",
               {"brainstorming": {"usageCount": 2, "lastUsedAt": a}})
        _usage(personal / ".claude.json",
               {"brainstorming": {"usageCount": 3, "lastUsedAt": b}})
        data = json.loads(boost("decay", "--unused", "--json").out)
        row = data["skills"][0]
        assert (row["name"], row["uses"], row["last_used"]) == (
            "brainstorming", 5, util.iso_from_epoch(b / 1000))

    def test_an_unreadable_profile_leaves_the_skill_out(self, boost, installed,
                                                        sandbox, personal):
        boost("sync")
        _aged(installed, 60)
        _usage(sandbox / ".claude.json", _other())
        (personal / ".claude.json").write_text("{", encoding="utf-8")
        data = json.loads(boost("decay", "--unused", "--json").out)
        assert (data["skills"], data["no_usage_data"]) == ([], 1)
        r = boost("decay", "--unused")
        assert _said(r) == (
            NONE_UNUSED + " 1 skill left out: linked into a Claude Code "
            "profile with no readable `skillUsage`")

    def test_a_profile_without_the_link_is_not_asked(self, boost, installed,
                                                     sandbox, personal):
        # Installed before the profile existed and never synced into it.
        _aged(installed, 60)
        _usage(sandbox / ".claude.json", _other())
        (personal / ".claude.json").write_text("{", encoding="utf-8")
        data = json.loads(boost("decay", "--unused", "--json").out)
        assert [s["name"] for s in data["skills"]] == ["brainstorming"]

    def test_doctor_counts_the_second_profile_too(self, boost, installed,
                                                  sandbox, personal):
        boost("sync")
        _aged(installed, 60)
        _usage(sandbox / ".claude.json", _other())
        _usage(personal / ".claude.json",
               {"brainstorming": {"usageCount": 1, "lastUsedAt": _now()}})
        assert _unused_checks(_doctor(boost)[1]) == []


def _doctor(boost):
    r = boost("doctor", "--json", expect=None)
    return r.rc, json.loads(r.out)


def _unused_checks(payload):
    return [c for c in payload["checks"] if c["name"] == "unused-skills"]


class TestDoctor:
    def test_a_note_when_one_qualifies(self, boost, old, sandbox):
        rc_before, before = _doctor(boost)
        _usage(sandbox / ".claude.json", _other())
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
        _usage(sandbox / ".claude.json", {})
        assert _unused_checks(_doctor(boost)[1]) == []
        _usage(sandbox / ".claude.json",
               {"brainstorming": {"usageCount": 1, "lastUsedAt": _now()}})
        assert _unused_checks(_doctor(boost)[1]) == []

    def test_silent_for_a_fresh_install(self, boost, installed, sandbox):
        _usage(sandbox / ".claude.json", _other())
        assert _unused_checks(_doctor(boost)[1]) == []


class TestMcpDoctor:
    """`boost_doctor` carries the note `boost doctor` prints, uncounted."""

    @staticmethod
    def _call():
        from boost_cli.commands import configuration
        from boost_cli.core import mcp
        resp = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "boost_doctor", "arguments": {}}},
            version="test", registry=configuration.REGISTRY)
        res = resp["result"]
        return res["content"][0]["text"], res.get("isError", False)

    def test_a_note_when_one_qualifies(self, boost, old, sandbox):
        before, err_before = self._call()
        _usage(sandbox / ".claude.json", _other())
        after, err_after = self._call()
        note = ("note: 1 skill linked into Claude Code has no recorded use in "
                "30 days (%s chars of listing) · `boost decay --unused`"
                % format(_cost("brainstorming"), ","))
        assert note in after.splitlines()
        assert note not in before.splitlines()
        assert err_after == err_before
        assert after.splitlines()[-1] == before.splitlines()[-1]

    def test_silent_when_used(self, boost, old, sandbox):
        _usage(sandbox / ".claude.json",
               {"brainstorming": {"usageCount": 1, "lastUsedAt": _now()}})
        assert "no recorded use" not in self._call()[0]
