# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Functional tests: Team & Collaboration commands, in-process.

cohort / profile / protocol / pulse / replay / who — deterministic rollout
hashing, profile switching, boost:// URLs, the journal feed, and lock-history
rollback (with a ticking fake clock so every write gets its own snapshot).
"""
from __future__ import annotations

import getpass
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest

from boost_cli.core import journal, lockfile, paths

USER = getpass.getuser()

# What a --json payload says when a prompt declined itself for want of a TTY.
NO_TTY = ("stdin is not a terminal — pass -y or set BOOST_ASSUME_YES=1 "
          "to skip this prompt")


class _FakeTtyStdin(io.StringIO):
    """Scripted stdin that claims to be a terminal, so prompts actually fire."""

    def isatty(self):
        return True


def _hand_made_skill(name):
    """A skill put in the store by hand, for `boost sync` to record."""
    d = paths.store_dir() / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("# %s\n" % name, encoding="utf-8")
    return d


def _member(cohort: str, percent: int) -> bool:
    """Reference implementation of the deterministic membership hash."""
    digest = hashlib.sha256(("%s:%s" % (USER, cohort)).encode()).hexdigest()
    return int(digest, 16) % 100 < percent


def _seed_rule(name="house-style", tap="rule-tap"):
    """A materialized rule in the lock, without a real tap behind it."""
    from boost_cli.core import rules
    cm = paths.home() / ".claude" / "CLAUDE.md"
    cm.parent.mkdir(parents=True, exist_ok=True)
    cm.write_text(rules.merge_block("", name, "Do the thing."), encoding="utf-8")
    lockfile.set_rule(name, {
        "kind": "rule", "version": "1.0.0", "tap": tap,
        "installed_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
        "materializations": [
            {"agent": "claude-code", "mode": "claude", "path": str(cm)}]})
    return cm


@pytest.fixture()
def tick_clock(monkeypatch):
    """Monotonic fake now_iso() so each lock write snapshots separately.

    Anchored an hour behind the REAL clock rather than on a literal date, and
    that is the whole point. `boost replay list` renders its WHEN column
    through `util.rel_time`, which switches from "Nw ago" to an absolute
    "YYYY-MM-DD" at eight weeks. This fixture used to pin every snapshot to
    2026-07-16, so eight weeks later the column started rendering a date —
    and "2026-07-16" contains "-1", which is what `test_list_shows_deltas`
    scanned each row for.

    It went off at 2026-09-10T00:00:06Z, exactly 604800 * 8 seconds after the
    pin, and reddened every required `tests` leg on every open PR for a reason
    no diff could explain: `main` was green at 55.9 days and red at 56.0. A
    fixture that pins the clock but compares against the real one is a test
    with an expiry date. `tests/unit/test_util.py` already had the right
    shape — its `iso_ago(seconds)` helper is relative to now — so this is that
    idea, kept monotonic.
    """
    counter = {"n": 0}
    base = datetime.now(UTC) - timedelta(hours=1)

    def fake_now():
        counter["n"] += 1
        return (base + timedelta(seconds=counter["n"])).strftime(
            "%Y-%m-%dT%H:%M:%SZ")

    monkeypatch.setattr("boost_cli.core.util.now_iso", fake_now)
    return fake_now


# ---------------------------------------------------------------- cohort

class TestCohort:
    def test_create_full_rollout_warns_on_unknown_skill(self, boost, tapped):
        r = boost("cohort", "create", "pilot",
                 "--skills", "brainstorming,ghost-skill", "--percent", "100")
        assert r.err == ("  ! skill 'ghost-skill' not found in any tap "
                         "(kept anyway)\n")
        assert "not found" not in r.out
        assert ("created cohort pilot (100% rollout, 2 skills) — "
                "you are IN") in r.out

    def test_create_json_with_unknown_skill_keeps_stdout_parseable(
            self, boost, tapped):
        # The warning used to land on stdout ahead of the object, so
        # `json.load` failed on line 1 of a successful create.
        r = boost("cohort", "create", "beta", "--skills", "nosuch-skill",
                 "--json")
        assert json.loads(r.out) == {"name": "beta", "percent": 100,
                                     "skills": ["nosuch-skill"],
                                     "updated": False,
                                     "member": _member("beta", 100)}
        assert "skill 'nosuch-skill' not found in any tap" in r.err

    @pytest.mark.parametrize("action", ["list", "status"])
    def test_name_narrows_list_and_status(self, boost, tapped, action):
        boost("cohort", "create", "pilot", "--skills", "brainstorming")
        boost("cohort", "create", "zero", "--skills", "commit-messages",
             "--percent", "0")
        data = json.loads(boost("cohort", action, "zero", "--json").out)
        assert data == [{"name": "zero", "skills": ["commit-messages"],
                         "percent": 0, "member": False,
                         "created": data[0]["created"]}]
        r = boost("cohort", action, "zero")
        assert [l.split()[0] for l in r.out.splitlines()
                if l.startswith(("pilot", "zero"))] == ["zero"]

    @pytest.mark.parametrize("extra", [[], ["--json"]])
    @pytest.mark.parametrize("action", ["list", "status"])
    def test_missing_name_is_rc1_not_every_cohort(self, boost, tapped,
                                                   action, extra):
        boost("cohort", "create", "pilot", "--skills", "brainstorming")
        r = boost("cohort", action, "nosuch", *extra, expect=1)
        # Never every cohort; under --json, the error itself as JSON.
        assert r.out == ("" if not extra else json.dumps(
            {"error": "no cohort named nosuch",
             "hint": "list cohorts with `boost cohort list`"}) + "\n")
        assert "Error: no cohort named nosuch" in r.err
        assert "list cohorts with `boost cohort list`" in r.err

    def test_create_singular_skill_agrees(self, boost, tapped):
        r = boost("cohort", "create", "solo",
                 "--skills", "brainstorming", "--percent", "100")
        assert ("created cohort solo (100% rollout, 1 skill) — "
                "you are IN") in r.out

    def test_list_membership_column_and_json_determinism(self, boost, tapped):
        boost("cohort", "create", "pilot", "--skills", "brainstorming",
             "--percent", "100")
        boost("cohort", "create", "zero", "--skills", "brainstorming",
             "--percent", "0")
        r = boost("cohort", "list")
        pilot = next(l for l in r.out.splitlines() if l.startswith("pilot"))
        zero = next(l for l in r.out.splitlines() if l.startswith("zero"))
        assert "100%" in pilot and "IN" in pilot
        assert "0%" in zero and "out" in zero
        assert "membership = sha256(user:cohort)" in r.out

        one = boost("cohort", "list", "--json")
        two = boost("cohort", "list", "--json")
        assert one.out == two.out  # deterministic across calls
        data = json.loads(one.out)
        assert data == [
            {"name": "pilot", "skills": ["brainstorming"], "percent": 100,
             "member": True, "created": data[0]["created"]},
            {"name": "zero", "skills": ["brainstorming"], "percent": 0,
             "member": False, "created": data[1]["created"]}]
        assert data[0]["member"] == _member("pilot", 100)
        assert data[1]["member"] == _member("zero", 0)

    def test_no_literal_double_percent_reaches_the_terminal(self, boost, tapped):
        """`%%` is printf escaping, and neither of these two strings is ever
        %-formatted — so both reached the terminal verbatim as `%%`. The
        membership assertion above stops one character short of the listing's
        occurrence, which is how it survived.
        """
        boost("cohort", "create", "pilot", "--skills", "brainstorming",
             "--percent", "50")
        listing = boost("cohort", "list")
        assert "%%" not in listing.out
        assert "sha256(user:cohort) % 100 < rollout" in listing.out

        helptext = boost("cohort", "--help")
        assert "%%" not in helptext.out
        assert "a 50% rollout" in helptext.out

    def test_zero_percent_creates_out_and_apply_skips(self, boost, tapped):
        r = boost("cohort", "create", "zero", "--skills", "brainstorming",
                 "--percent", "0")
        assert "you are OUT" in r.out
        r = boost("cohort", "apply", "zero")
        assert "zero: not in the 0% rollout — skipping" in r.out
        assert "applied: 0 installed, 0 already present" in r.out
        assert not (paths.store_dir() / "brainstorming").exists()

    def test_apply_installs_then_reports_already_installed(self, boost, tapped):
        boost("cohort", "create", "pilot",
             "--skills", "brainstorming,ghost-skill", "--percent", "100")
        r = boost("cohort", "apply", "pilot")
        assert "cohort pilot" in r.out
        assert "installed brainstorming → claude-code · windsurf · cursor" in r.out
        assert "ghost-skill not found in any tap — skipped" in r.out
        assert "applied: 1 installed, 0 already present" in r.out
        assert (paths.store_dir() / "brainstorming" / "SKILL.md").is_file()

        r = boost("cohort", "apply")  # no name -> all cohorts
        assert "brainstorming already installed" in r.out
        assert "applied: 0 installed, 1 already present" in r.out

    def test_reapply_sees_a_tap_qualified_member_as_installed(self, boost,
                                                               tapped):
        # The lock keys by the bare name, so `fixture-tap:brainstorming` was
        # never found: the second apply re-installed it, hit "already
        # installed" and exited 1 with the rest of the cohort unprocessed.
        boost("cohort", "create", "pilot", "--percent", "100",
             "--skills", "fixture-tap:brainstorming,tdd-workflow")
        r = boost("cohort", "apply")
        assert "applied: 2 installed, 0 already present" in r.out
        r = boost("cohort", "apply")
        assert "fixture-tap:brainstorming already installed" in r.out
        assert "tdd-workflow already installed" in r.out
        assert "applied: 0 installed, 2 already present" in r.out

    def test_a_mismatched_qualifier_skips_that_member_only(self, boost,
                                                           tapped):
        # `othertap:brainstorming` while brainstorming is installed from
        # fixture-tap: installed_name raises, which must not abort the apply.
        boost("install", "brainstorming")
        boost("cohort", "create", "pilot", "--percent", "100",
             "--skills", "othertap:brainstorming,tdd-workflow")
        r = boost("cohort", "apply")
        # The tap is what is missing, not the skill — fixture-tap ships it.
        assert ("! no tap named 'othertap' ('brainstorming' is shipped by: "
                "fixture-tap) —") in r.out
        assert "installed tdd-workflow" in r.out
        assert "applied: 1 installed, 0 already present, 1 not found" in r.out

    def test_apply_reports_missing_members_and_exits_nonzero_when_nothing_landed(
            self, boost, tapped):
        # The bug: a cohort whose only member is nowhere to be found reported
        # "0 installed, 0 already present" — the member accounted for nowhere
        # — and exited 0 as if the rollout had nothing to do.
        boost("cohort", "create", "ghost-only", "--skills", "nosuchskill-zzz",
             "--percent", "100")
        r = boost("cohort", "apply", "ghost-only", expect=1)
        assert "nosuchskill-zzz not found in any tap — skipped" in r.out
        assert "applied: 0 installed, 0 already present, 1 not found" in r.out

    def test_apply_mixed_cohort_counts_the_missing_member(self, boost, tapped):
        boost("cohort", "create", "mixed",
             "--skills", "brainstorming,nosuchskill-zzz", "--percent", "100")
        r = boost("cohort", "apply", "mixed")
        assert "applied: 1 installed, 0 already present, 1 not found" in r.out
        assert r.rc == 0  # something did land, so this is not a no-op failure

    def test_apply_journals_one_event_per_applied_cohort(self, boost, tapped):
        boost("cohort", "create", "pilot", "--skills",
             "brainstorming,nosuchskill-zzz", "--percent", "100")
        boost("cohort", "create", "zero", "--skills", "brainstorming",
             "--percent", "0")
        boost("cohort", "apply")
        events = journal.events(action="cohort", subject="pilot")
        applied = [e for e in events if e.get("op") == "apply"]
        assert len(applied) == 1
        assert applied[0]["installed"] == 1
        assert applied[0]["present"] == 0
        assert applied[0]["missing"] == 1
        # "zero" is never in the rollout, so applying it must not journal.
        assert not [e for e in journal.events(action="cohort", subject="zero")
                   if e.get("op") == "apply"]

    def test_apply_survives_a_policy_refused_member(self, boost, tapped):
        # One refused member used to abort the whole apply: c2 never ran,
        # nothing was printed to stdout and nothing was journaled.
        boost("policy", "set", "blocked_skills", "cowboy-coding")
        boost("cohort", "create", "c1", "--skills",
             "jira-integration,cowboy-coding", "--percent", "100")
        boost("cohort", "create", "c2", "--skills", "commit-messages",
             "--percent", "100")
        r = json.loads(boost("cohort", "apply", "--json", expect=1).out)
        by_name = {c["cohort"]: c for c in r["cohorts"]}
        assert by_name["c1"]["installed"] == ["jira-integration"]
        assert by_name["c1"]["failed"] == ["cowboy-coding"]
        assert by_name["c2"]["installed"] == ["commit-messages"]
        assert by_name["c2"]["failed"] == []
        assert (r["installed"], r["failed"]) == (2, 1)
        event = [e for e in journal.events(action="cohort", subject="c1")
                 if e.get("op") == "apply"]
        assert event[0]["failed"] == 1
        assert event[0]["installed"] == 1

    def test_apply_text_counts_the_refused_member(self, boost, tapped):
        boost("policy", "set", "blocked_skills", "cowboy-coding")
        boost("cohort", "create", "c1", "--skills",
             "jira-integration,cowboy-coding", "--percent", "100")
        r = boost("cohort", "apply", expect=1)
        flat = " ".join(r.out.split())
        assert ("cowboy-coding: policy blocks installing cowboy-coding: skill "
                "'cowboy-coding' is on the blocklist") in flat
        assert "applied: 1 installed, 0 already present, 1 failed" in flat

    def test_apply_skills_flag_can_be_repeated(self, boost, tapped):
        # --skills a --skills b used to replace rather than append, so only
        # the last occurrence's skills survived.
        r = boost("cohort", "create", "pilot", "--skills", "brainstorming",
                 "--skills", "commit-messages", "--percent", "100")
        assert "2 skills" in r.out
        data = json.loads(boost("cohort", "list", "--json").out)
        assert sorted(data[0]["skills"]) == ["brainstorming", "commit-messages"]

    def test_apply_does_not_reinstall_an_installed_rule(self, boost, tapped):
        # Membership checks the whole lock: a cohort item installed as a RULE
        # used to fail the skills-section check and get re-installed per apply.
        _seed_rule("house-style")
        boost("cohort", "create", "pilot", "--skills", "house-style",
             "--percent", "100")
        r = boost("cohort", "apply", "pilot")
        assert "house-style (rule) already installed" in r.out
        assert "applied: 0 installed, 1 already present" in r.out
        assert not (paths.store_dir() / "house-style").exists()

    def test_delete_declined_then_confirmed(self, boost, tapped, monkeypatch):
        boost("cohort", "create", "pilot", "--skills", "brainstorming")
        monkeypatch.delenv("BOOST_ASSUME_YES")
        r = boost("cohort", "delete", "pilot", expect=1)
        assert "cancelled" in r.out
        monkeypatch.setenv("BOOST_ASSUME_YES", "1")
        assert "pilot" in boost("cohort", "list").out  # survived the decline
        r = boost("cohort", "delete", "pilot")
        assert "deleted cohort pilot" in r.out
        assert "no cohorts defined" in boost("cohort", "list").out

    @pytest.mark.parametrize("argv, msg", [
        (("list", "--percent", "5"), "--percent only applies to `cohort create`"),
        (("status", "--percent", "100"),
         "--percent only applies to `cohort create`"),
        (("apply", "--skills", "a"), "--skills only applies to `cohort create`"),
        (("delete", "x", "--skills", "a", "--percent", "5"),
         "--skills/--percent only apply to `cohort create`"),
    ])
    def test_create_only_flags_on_another_action_rc2(self, boost, sandbox,
                                                      argv, msg):
        r = boost("cohort", *argv, expect=2)
        assert msg in r.err
        assert not paths.state_dir().joinpath("cohorts.json").exists()

    def test_errors_and_edge_cases(self, boost, tapped):
        r = boost("cohort", "create", "bad", "--skills", "x",
                 "--percent", "101", expect=2)
        assert "--percent must be 0-100" in r.err
        r = boost("cohort", "create", "bad", expect=2)
        assert "create needs --skills" in r.err
        r = boost("cohort", "create", "full", "--skills", "x")
        assert "(100% rollout, 1 skill)" in r.out
        boost("cohort", "delete", "full", "-y")
        r = boost("cohort", "delete", "ghost", expect=1)
        assert "no cohort named ghost" in r.err
        r = boost("cohort", "apply", "ghost", expect=1)
        assert "no cohort named ghost" in r.err
        r = boost("cohort", "apply")
        assert "no cohorts defined" in r.out

    def test_create_over_existing_updates_and_preserves_created(
            self, boost, tapped):
        first = boost("cohort", "create", "pilot", "--skills", "brainstorming",
                      "--percent", "50")
        assert "created cohort pilot" in first.out
        before = json.loads(boost("cohort", "list", "--json").out)[0]["created"]

        second = boost("cohort", "create", "pilot", "--skills",
                       "brainstorming,tdd-workflow", "--percent", "100")
        assert "updated cohort pilot (was 50% / 1 skill)" in second.out
        assert "now 100% rollout, 2 skills" in second.out
        assert "created cohort pilot" not in second.out

        after = json.loads(boost("cohort", "list", "--json").out)[0]
        assert after["created"] == before   # replacement, not a fresh cohort
        assert after["skills"] == ["brainstorming", "tdd-workflow"]
        assert after["percent"] == 100

    def test_create_json_reports_member_and_updated(self, boost, tapped):
        created = json.loads(boost("cohort", "create", "pilot",
                                   "--skills", "brainstorming",
                                   "--percent", "100", "--json").out)
        assert created == {"name": "pilot", "percent": 100,
                            "skills": ["brainstorming"], "updated": False,
                            "member": _member("pilot", 100)}
        updated = json.loads(boost("cohort", "create", "pilot",
                                   "--skills", "brainstorming,tdd-workflow",
                                   "--percent", "50", "--json").out)
        assert updated["updated"] is True
        assert updated["skills"] == ["brainstorming", "tdd-workflow"]

    def test_delete_json(self, boost, tapped, monkeypatch):
        boost("cohort", "create", "pilot", "--skills", "brainstorming")
        monkeypatch.delenv("BOOST_ASSUME_YES")
        cancelled = boost("cohort", "delete", "pilot", "--json", expect=1)
        assert json.loads(cancelled.out) == {
            "name": "pilot", "deleted": False, "cancelled": True,
            "reason": NO_TTY}
        assert "pass -y" in cancelled.err
        monkeypatch.setenv("BOOST_ASSUME_YES", "1")
        deleted = boost("cohort", "delete", "pilot", "--json")
        assert json.loads(deleted.out) == {"name": "pilot", "deleted": True}

    def test_apply_json_no_cohorts(self, boost, tapped):
        assert json.loads(boost("cohort", "apply", "--json").out) == {"cohorts": []}

    def test_apply_json_reports_per_cohort_outcomes(self, boost, tapped):
        boost("cohort", "create", "pilot",
             "--skills", "brainstorming,ghost-skill", "--percent", "100")
        boost("cohort", "create", "closed", "--skills", "brainstorming",
             "--percent", "0")
        first = json.loads(boost("cohort", "apply", "--json").out)
        assert first["installed"] == 1
        assert first["already_present"] == 0
        by_name = {c["cohort"]: c for c in first["cohorts"]}
        assert by_name["pilot"] == {
            "cohort": "pilot", "member": True,
            "installed": ["brainstorming"], "already_present": [],
            "not_found": ["ghost-skill"], "failed": []}
        assert by_name["closed"] == {
            "cohort": "closed", "member": False, "installed": [],
            "already_present": [], "not_found": [], "failed": []}
        assert first["failed"] == 0

        second = json.loads(boost("cohort", "apply", "pilot", "--json").out)
        assert second["cohorts"][0]["already_present"] == ["brainstorming"]
        assert second["installed"] == 0
        assert second["already_present"] == 1

    def test_empty_listing_hint_wraps_and_keeps_the_command_atomic(
            self, boost, tapped, monkeypatch):
        # The hint's backtick-quoted command is 62 columns by itself — wider
        # than a 60-column pane even alone, so it is the one line allowed to
        # overflow whole (out.wrap's documented law: an atomic token wider
        # than the line is emitted whole rather than split). What must be
        # true is: the message no longer runs 76 columns unwrapped, "no
        # cohorts defined" still wraps onto its own short line, and the
        # command is intact on one physical line rather than split in half.
        monkeypatch.setenv("COLUMNS", "60")
        r = boost("cohort", "list")
        lines = r.out.split("\n")
        assert any(ln.strip() == "○ no cohorts defined" for ln in lines)
        cmd = "`boost cohort create pilot --skills tdd-workflow --percent 50`"
        assert any(cmd in ln for ln in lines)
        # every OTHER line — i.e. not the one carrying the unbreakable
        # command — still fits the pane
        assert all(len(ln) <= 60 for ln in lines if cmd not in ln)


# ---------------------------------------------------------------- profile

class TestRecordedNamesAcrossTaps:
    """`cohort apply` and `profile use` installed `find()[0]` — the first
    tap's copy — for a name two taps ship, or whose recorded tap was gone."""

    # Each member gets the line `cohort apply` would otherwise only say later:
    # an ambiguous name, a qualified copy (resolves, so silent), a tap that is
    # not tapped and a name no tap ships (both the unchanged not-found line).
    CREATE_SKILLS = ("brainstorming,fixture-tap:brainstorming,"
                     "nosuch-tap:brainstorming,ghost-skill")
    CREATE_WARNINGS = (
        "  ! skill 'brainstorming' is ambiguous — 'brainstorming' exists in "
        "multiple taps: fixture-tap, rival-tap (qualify it, e.g. "
        "`fixture-tap:brainstorming`) (kept anyway)\n"
        "  ! skill 'nosuch-tap:brainstorming' not found in any tap "
        "(kept anyway)\n"
        "  ! skill 'ghost-skill' not found in any tap (kept anyway)\n")

    def test_cohort_create_warns_on_an_ambiguous_member(self, boost, rival_tap,
                                                        monkeypatch):
        # create used to check only that *some* tap shipped the name, so a
        # name two taps ship passed in silence and every apply after skipped it.
        monkeypatch.setenv("COLUMNS", "200")
        r = boost("cohort", "create", "pilot", "--percent", "100",
                  "--skills", self.CREATE_SKILLS)
        assert r.err == self.CREATE_WARNINGS
        assert "ambiguous" not in r.out
        assert ("created cohort pilot (100% rollout, 4 skills) — "
                "you are IN") in r.out

    def test_cohort_create_json_keeps_the_ambiguity_off_stdout(
            self, boost, rival_tap, monkeypatch):
        monkeypatch.setenv("COLUMNS", "200")
        r = boost("cohort", "create", "pilot", "--percent", "100",
                  "--skills", self.CREATE_SKILLS, "--json")
        assert json.loads(r.out) == {
            "name": "pilot", "percent": 100,
            "skills": ["brainstorming", "fixture-tap:brainstorming",
                       "nosuch-tap:brainstorming", "ghost-skill"],
            "updated": False, "member": True}
        assert r.err == self.CREATE_WARNINGS

    def test_cohort_apply_skips_an_ambiguous_member(self, boost, rival_tap,
                                                    monkeypatch):
        monkeypatch.setenv("COLUMNS", "200")
        boost("cohort", "create", "pilot", "--percent", "100",
              "--skills", "brainstorming")
        r = boost("cohort", "apply", expect=1)
        assert ("! 'brainstorming' exists in multiple taps: fixture-tap, "
                "rival-tap (qualify it, e.g. `fixture-tap:brainstorming`) — "
                "skipped") in r.out
        assert "applied: 0 installed, 0 already present, 1 not found" in r.out
        assert lockfile.get_skill("brainstorming") is None

    def test_profile_use_never_swaps_in_another_tap(self, boost, rival_tap,
                                                    monkeypatch):
        monkeypatch.setenv("COLUMNS", "200")
        boost("install", "rival-tap:brainstorming")
        boost("profile", "save", "p1")
        boost("uninstall", "brainstorming")
        boost("untap", "rival-tap")
        # A skipped member means this is not the profile: no "switched", rc 1.
        r = boost("profile", "use", "p1", expect=1)
        assert ("! brainstorming was recorded from tap rival-tap, which is no "
                "longer tapped (`boost tap` it again, or install it from: "
                "fixture-tap) — skipped") in r.out
        assert ("applied profile p1, but 1 skill not found — compare with "
                "`boost profile diff p1`") in r.out
        assert "switched to profile" not in r.out
        assert "tap has moved" not in r.out
        assert lockfile.get_skill("brainstorming") is None

    def test_rollback_never_restores_another_tap_s_copy(
            self, boost, rival_tap, tick_clock, monkeypatch):
        monkeypatch.setenv("COLUMNS", "200")
        boost("install", "rival-tap:brainstorming")
        boost("install", "tdd-workflow")
        snap_id = lockfile.history_list()[-1]["id"]   # holds brainstorming
        assert "brainstorming" in lockfile.history_read(snap_id)["skills"]
        boost("uninstall", "brainstorming")
        boost("untap", "rival-tap")
        r = boost("replay", "rollback", snap_id, expect=1)
        assert ("! brainstorming was recorded from tap rival-tap, which is no "
                "longer tapped (`boost tap` it again, or install it from: "
                "fixture-tap) — cannot restore") in r.out
        assert "finished with 1 skill not restored: brainstorming" in r.out
        assert lockfile.get_skill("brainstorming") is None

    def test_profile_use_restores_the_skill_beside_a_namesake_workflow(
            self, boost, sandbox, tmp_path, monkeypatch):
        """A profile keeps skills only, yet `find()[0]` brought back the
        tap's same-named workflow — and resolve_one alone refuses the pair."""
        monkeypatch.setenv("COLUMNS", "200")
        root = tmp_path / "pair-tap"
        (root / "skills" / "tdd").mkdir(parents=True)
        (root / "skills" / "tdd" / "SKILL.md").write_text(
            "---\nname: tdd\ndescription: The tdd skill\nversion: 1.0.0\n"
            "---\n\n# TDD\n\nRed, green, refactor.\n", encoding="utf-8")
        (root / "commands").mkdir()
        (root / "commands" / "tdd.md").write_text(
            "---\ndescription: A slash command running tdd\n---\n\nRun tdd.\n",
            encoding="utf-8")
        for argv in (("init", "-q"), ("config", "user.email", "p@boost.test"),
                     ("config", "user.name", "Pair"), ("add", "-A"),
                     ("commit", "-qm", "pair")):
            subprocess.run(("git", *argv), cwd=root, check=True,
                           capture_output=True)
        boost("tap", root)
        boost("install", "pair-tap:tdd", "--path", "skills/tdd")
        boost("profile", "save", "p1")
        boost("uninstall", "tdd")
        r = boost("profile", "use", "p1")
        assert "installed tdd" in r.out
        assert "skipped" not in r.out
        assert lockfile.get_skill("tdd")["version"] == "1.0.0"
        assert lockfile.find_any("tdd")[0] == "skill"


class TestProfile:
    def test_save_show_diff_use_lifecycle(self, boost, tapped):
        boost("install", "brainstorming")
        boost("install", "tdd-workflow")
        r = boost("profile", "save", "daily")
        assert "saved profile daily (2 skills)" in r.out
        r = boost("profile", "list")
        assert "daily" in r.out and "2" in r.out
        r = boost("profile", "show", "daily")
        assert "profile daily" in r.out
        assert "brainstorming" in r.out and "1.4.0" in r.out
        assert "tdd-workflow" in r.out and "3.0.1" in r.out
        r = boost("profile", "diff", "daily")
        assert "current setup matches profile daily" in r.out

        boost("uninstall", "tdd-workflow")
        r = boost("profile", "diff", "daily")
        assert "+ tdd-workflow" in r.out
        assert "(in profile, not installed)" in r.out
        r = boost("profile", "diff", "daily", "--json")
        assert json.loads(r.out) == {"missing": ["tdd-workflow"],
                                     "extras": [], "changed": [],
                                     "other_kind": {}, "sidelined": []}

        r = boost("profile", "use", "daily")
        assert "installed tdd-workflow → claude-code · windsurf · cursor" in r.out
        assert "switched to profile daily" in r.out
        assert "tdd-workflow" in json.loads(
            paths.lockfile_path().read_text(encoding="utf-8"))["skills"]

    def test_save_over_existing_reports_the_update_and_replaces(
            self, boost, tapped):
        boost("install", "brainstorming")
        first = boost("profile", "save", "daily")
        assert "saved profile daily (1 skill)" in first.out

        boost("install", "tdd-workflow")
        second = boost("profile", "save", "daily")
        assert "updated profile daily (was 1 skill, now 2 skills)" in second.out
        assert "saved profile daily" not in second.out
        assert json.loads(boost("profile", "show", "daily", "--json").out)[
            "skills"].keys() == {"brainstorming", "tdd-workflow"}

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="chmod can't make a directory unwritable on Windows")
    @pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                        reason="root ignores mode bits")
    def test_use_names_an_agent_dir_that_refused_the_install(self, boost,
                                                            tapped):
        # `use` printed only the agents it linked, so a refused one showed
        # only by being absent from the list.
        boost("install", "brainstorming")
        boost("profile", "save", "solo")
        boost("uninstall", "brainstorming")
        cursor = paths.home() / ".cursor" / "skills"
        cursor.mkdir(parents=True, exist_ok=True)
        cursor.chmod(0o500)
        try:
            r = boost("profile", "use", "solo")
        finally:
            cursor.chmod(0o700)
        out = " ".join(r.out.split())
        assert "installed brainstorming" in out
        assert "not linked: ~/.cursor/skills is not writable" in out

    def test_use_sidelines_then_prune_uninstalls_extras(self, boost, tapped):
        boost("install", "brainstorming")
        boost("profile", "save", "solo")
        boost("install", "cowboy-coding")
        r = boost("profile", "diff", "solo")
        assert "- cowboy-coding" in r.out
        assert "(installed, not in profile)" in r.out

        r = boost("profile", "use", "solo")
        assert ("sidelined 1 skill not in the profile (unlinked, still "
                "installed): cowboy-coding") in r.out
        link = paths.home() / ".claude" / "skills" / "cowboy-coding"
        assert not link.exists()
        assert not os.path.lexists(paths.store_dir() / "cowboy-coding")
        assert (paths.held_skills_dir() / "cowboy-coding").is_dir()

        r = boost("profile", "use", "solo", "--prune")
        assert "uninstalled cowboy-coding" in r.out
        assert not (paths.store_dir() / "cowboy-coding").exists()
        assert not os.path.lexists(paths.held_skills_dir() / "cowboy-coding")
        assert "cowboy-coding" not in json.loads(
            paths.lockfile_path().read_text(encoding="utf-8"))["skills"]

    def test_use_prune_declined_falls_through_to_sideline(
            self, boost, tapped, monkeypatch):
        # A declined --prune confirm used to leave cowboy-coding fully
        # installed and linked, then still print an unconditional "switched"
        # below — a checkmark for a state the machine was not in. It must
        # fall through to the same sideline extras get without --prune.
        boost("install", "brainstorming")
        boost("profile", "save", "solo")
        boost("install", "cowboy-coding")
        link = paths.home() / ".claude" / "skills" / "cowboy-coding"
        assert link.exists()

        monkeypatch.delenv("BOOST_ASSUME_YES")   # stdin not a tty -> "no"
        r = boost("profile", "use", "solo", "--prune")
        assert ("sidelined 1 skill not in the profile (unlinked, still "
                "installed): cowboy-coding") in r.out
        assert "kept extras installed" not in r.out
        assert "uninstalled cowboy-coding" not in r.out
        assert "switched to profile solo" in r.out
        assert not link.exists()
        assert not os.path.lexists(paths.store_dir() / "cowboy-coding")
        assert (paths.held_skills_dir() / "cowboy-coding").is_dir()

    def test_use_records_the_sideline_and_clears_it_on_return(self, boost, tapped):
        # `sidelined_by` is what stops `doctor`/`sync` from reading a
        # deliberate switch as damage — and `profile use` has to clear it
        # again when a skill it once sidelined comes back into scope, or the
        # flag would outlive the reason it was set.
        boost("install", "brainstorming")
        boost("profile", "save", "solo")
        boost("install", "cowboy-coding")
        boost("profile", "save", "duo")

        boost("profile", "use", "solo")
        assert lockfile.get_skill("cowboy-coding")["sidelined_by"] == "profile"

        r = boost("profile", "use", "duo")
        assert "switched to profile duo" in r.out
        assert "sidelined_by" not in lockfile.get_skill("cowboy-coding")
        assert (paths.home() / ".claude" / "skills" / "cowboy-coding").is_symlink()

    def test_version_drift_shows_changed(self, boost, installed):
        boost("profile", "save", "pin")
        p = paths.lockfile_path()
        lock = json.loads(p.read_text(encoding="utf-8"))
        lock["skills"]["brainstorming"]["version"] = "0.9.0"
        p.write_text(json.dumps(lock), encoding="utf-8")
        r = boost("profile", "diff", "pin")
        assert "~ brainstorming" in r.out and "(version differs)" in r.out
        r = boost("profile", "diff", "pin", "--json")
        assert json.loads(r.out) == {"missing": [], "extras": [],
                                     "changed": ["brainstorming"],
                                     "other_kind": {}, "sidelined": []}

    def test_use_warns_about_version_drift(self, boost, installed):
        # `diff` reported this drift; `use` used to discard it and switch
        # silently, so the one command meant to resolve the drift never
        # mentioned it.
        boost("profile", "save", "pin")
        p = paths.lockfile_path()
        lock = json.loads(p.read_text(encoding="utf-8"))
        lock["skills"]["brainstorming"]["version"] = "0.9.0"
        p.write_text(json.dumps(lock), encoding="utf-8")
        r = boost("profile", "use", "pin")
        assert "brainstorming (version differs)" in r.out
        # not "switched": the machine is not the profile
        assert "switched to profile" not in r.out
        assert ("applied profile pin, but 1 skill differs from it — compare "
                "with `boost profile diff pin`") in " ".join(r.out.split())

    def test_save_notes_uncaptured_rules_and_workflows(self, boost, installed):
        # Profiles carry skills only — with a rule and workflow installed the
        # save must say so out loud, not silently drop them from the snapshot.
        _seed_rule("house-style")
        lockfile.set_workflow("ship-it", {
            "kind": "workflow", "version": "1.0.0", "tap": "rule-tap",
            "slot": "commands", "materializations": []})
        r = boost("profile", "save", "daily")
        assert "saved profile daily (1 skill)" in r.out
        assert ("1 rule and 1 workflow not captured — profiles carry "
                "skills only") in r.out

    def test_diff_and_use_see_a_name_installed_as_a_rule(self, boost, installed):
        # A profile can hold a name that is installed as a RULE today (saved
        # before the item changed kind upstream). diff must not report it as a
        # missing skill, and use must not install a skill over it.
        boost("profile", "save", "daily")
        boost("uninstall", "brainstorming")
        _seed_rule("brainstorming")
        r = boost("profile", "diff", "daily")
        assert ("(in profile, installed as a rule — profiles carry skills "
                "only)") in r.out
        assert "(in profile, not installed)" not in r.out
        r = boost("profile", "diff", "daily", "--json")
        assert json.loads(r.out) == {"missing": [], "extras": [], "changed": [],
                                     "other_kind": {"brainstorming": "rule"},
                                     "sidelined": []}
        r = boost("profile", "use", "daily")
        assert ("brainstorming is installed as a rule — profiles carry skills "
                "only, leaving it as-is") in r.out
        assert "installed brainstorming" not in r.out
        assert lockfile.get_skill("brainstorming") is None
        assert lockfile.get_rule("brainstorming")["version"] == "1.0.0"

    def test_delete_with_closed_stdin_declines_cleanly(self, boost, installed,
                                                       monkeypatch):
        # out.confirm() under `<&-` (sys.stdin None) crashed with
        # AttributeError; it now answers its default, like a pipe.
        boost("profile", "save", "gone")
        monkeypatch.delenv("BOOST_ASSUME_YES")
        monkeypatch.setattr("sys.stdin", None)
        r = boost("profile", "delete", "gone", expect=1)
        assert "unexpected error" not in r.err
        assert "pass -y or set BOOST_ASSUME_YES=1" in r.out
        assert "deleted profile gone" not in r.out

    def test_assume_yes_zero_does_not_confirm_a_delete(self, boost, installed,
                                                       monkeypatch):
        # Any non-empty BOOST_ASSUME_YES used to count as yes, so `=0` —
        # the spelling of "off" — deleted the profile without asking.
        boost("profile", "save", "gone")
        monkeypatch.setenv("BOOST_ASSUME_YES", "0")
        monkeypatch.setattr("sys.stdin", None)
        r = boost("profile", "delete", "gone", expect=1)
        assert "pass -y or set BOOST_ASSUME_YES=1" in r.out
        assert "deleted profile gone" not in r.out
        assert "gone" in boost("profile", "list").out

    def test_delete_and_unknown(self, boost, installed):
        boost("profile", "save", "gone")
        r = boost("profile", "delete", "gone")
        assert "deleted profile gone" in r.out
        r = boost("profile", "show", "gone", expect=1)
        assert "no profile named gone" in r.err
        r = boost("profile", "list")
        assert "no profiles saved" in r.out
        r = boost("profile", "show", expect=2)
        assert "show needs a profile NAME" in r.err

    @pytest.mark.parametrize("action", ["save", "list", "show", "diff",
                                        "delete"])
    def test_prune_outside_use_rc2(self, boost, installed, action):
        # `profile save p3 --prune -y` reported "saved" and pruned nothing.
        r = boost("profile", action, "p3", "--prune", "-y", expect=2)
        assert "--prune only applies to `profile use`" in r.err
        assert r.out == ""
        assert not list(paths.profiles_dir().glob("*.json"))

    def test_list_and_show_json(self, boost, installed):
        boost("profile", "save", "daily")
        r = boost("profile", "list", "--json")
        data = json.loads(r.out)
        assert len(data) == 1
        assert data[0]["name"] == "daily" and data[0]["skills"] == 1
        r = boost("profile", "show", "daily", "--json")
        prof = json.loads(r.out)
        row = lockfile.get_skill("brainstorming")
        assert prof["skills"]["brainstorming"] == {
            "tap": "fixture-tap", "version": "1.4.0",
            "commit": row["commit"], "sha256": row["sha256"]}
        assert prof["user"] == USER

    def test_save_json(self, boost, installed):
        first = json.loads(boost("profile", "save", "daily", "--json").out)
        assert first == {"name": "daily", "updated": False, "was_skills": None,
                          "skills": 1, "sidelined_not_captured": [],
                          "rules_not_captured": 0,
                          "workflows_not_captured": 0}
        boost("install", "tdd-workflow")
        second = json.loads(boost("profile", "save", "daily", "--json").out)
        assert second["updated"] is True
        assert second["was_skills"] == 1
        assert second["skills"] == 2

    def test_a_name_that_is_not_a_slug_keeps_stdout_pure_json(self, boost,
                                                              installed):
        # The slug note used to land on stdout ahead of the object, so
        # json.loads failed at char 2 for every action but `list`.
        note = "  using profile name 'my-team' (from 'My Team')\n"
        r = boost("profile", "save", "My Team", "--json")
        assert json.loads(r.out)["name"] == "My Team"
        assert r.err == note
        for action in ("show", "diff", "use", "delete"):
            r = boost("profile", action, "My Team", "--json")
            assert json.loads(r.out), action
            assert r.err == note, action

    def test_use_json_reports_installs_and_sidelines(self, boost, tapped):
        boost("install", "brainstorming")
        boost("profile", "save", "solo")
        boost("install", "cowboy-coding")
        r = json.loads(boost("profile", "use", "solo", "--json").out)
        assert r == {"name": "solo", "installed": [], "not_found": [],
                     "failed": [],
                     "uninstalled": [], "sidelined": ["cowboy-coding"],
                     "kept_extras": False, "other_kind": {}, "differs": [],
                     "relinked": []}

        # cowboy-coding stays in the lock (sidelined, not uninstalled), so a
        # second `use --prune` still sees it as an extra to remove.
        r = json.loads(boost("profile", "use", "solo", "--prune",
                             "--json").out)
        assert r["uninstalled"] == ["cowboy-coding"]
        assert r["sidelined"] == []

    def test_use_prune_keeps_a_skill_whose_only_copy_is_the_store(
            self, boost, tapped, monkeypatch):
        # Recorded by `boost sync` where it was found, it has nowhere to come
        # back from, so switching profiles must not delete it on the way.
        boost("install", "brainstorming")
        boost("profile", "save", "solo")
        boost("install", "cowboy-coding")
        mine = _hand_made_skill("pr-me")
        boost("sync")
        monkeypatch.delenv("BOOST_ASSUME_YES")
        monkeypatch.setattr("sys.stdin", _FakeTtyStdin("n\n"))
        r = boost("profile", "use", "solo", "--prune")
        assert ("uninstall 1 skill not in the profile (cowboy-coding)? [y/N]"
                in r.out)
        monkeypatch.setenv("BOOST_ASSUME_YES", "1")
        r = boost("profile", "use", "solo", "--prune")
        flat = " ".join(r.out.split())
        assert "uninstalled cowboy-coding" in flat
        assert ("kept pr-me: the store holds its only copy — `boost uninstall "
                "pr-me` deletes it") in flat
        # The declined run above already set it aside, so this one does not
        # report sidelining it again.
        assert "sidelined" not in flat
        assert lockfile.get_skill("pr-me")["sidelined_by"] == "profile"
        # Its only copy is held aside, not deleted.
        assert not os.path.lexists(mine)
        assert (paths.held_skills_dir() / "pr-me" / "SKILL.md").is_file()
        assert not os.path.lexists(paths.home() / ".claude" / "skills" / "pr-me")
        # Already set aside by the run above, so a repeat sidelines nothing
        # new — it still names the only copy it keeps.
        r = json.loads(boost("profile", "use", "solo", "--prune", "--json").out)
        assert (r["uninstalled"], r["sidelined"]) == ([], [])
        assert r["only_copies"] == ["pr-me"] and r["kept_extras"] is False

    def test_use_json_declines_prune(self, boost, tapped, monkeypatch):
        boost("install", "brainstorming")
        boost("profile", "save", "solo")
        boost("install", "cowboy-coding")
        monkeypatch.delenv("BOOST_ASSUME_YES")
        res = boost("profile", "use", "solo", "--prune", "--json")
        r = json.loads(res.out)
        assert r["kept_extras"] is True
        assert r["uninstalled"] == []
        assert r["reason"] == NO_TTY
        assert "pass -y" in res.err

    def test_delete_json(self, boost, installed, monkeypatch):
        boost("profile", "save", "gone")
        monkeypatch.delenv("BOOST_ASSUME_YES")
        cancelled = boost("profile", "delete", "gone", "--json", expect=1)
        assert json.loads(cancelled.out) == {
            "name": "gone", "deleted": False, "cancelled": True,
            "reason": NO_TTY}
        assert "pass -y" in cancelled.err
        monkeypatch.setenv("BOOST_ASSUME_YES", "1")
        deleted = boost("profile", "delete", "gone", "--json")
        assert json.loads(deleted.out) == {"name": "gone", "deleted": True}

    def test_list_marks_a_corrupt_profile_unreadable_instead_of_hiding_it(
            self, boost, sandbox):
        paths.ensure_dirs()
        (paths.profiles_dir() / "broken.json").write_text(
            "{not json", encoding="utf-8")
        r = boost("profile", "list")
        assert "broken" in r.out
        assert "unreadable" in r.out

    def test_save_refuses_a_name_with_no_letters_or_digits(self, boost, installed):
        r = boost("profile", "save", "!!!", expect=1)
        assert "profile name has no letters or digits" in r.err
        assert not list(paths.profiles_dir().glob("*.json"))

    def test_save_prints_a_note_when_the_name_is_slugified(self, boost, installed):
        r = boost("profile", "save", "My Daily")
        assert "My Daily" in r.out
        # On stderr, so the same note cannot corrupt `--json` on stdout.
        assert r.err == "  using profile name 'my-daily' (from 'My Daily')\n"
        assert (paths.profiles_dir() / "my-daily.json").is_file()

    def test_list_sorts_by_the_displayed_name_not_the_slugged_filename(
            self, boost, installed):
        # "Cherry" and "banana" slug to filenames that sort the other way
        # around (banana.json < cherry.json) — glob order used to leak
        # through to the table, printing rows in an order that matched
        # nothing on screen.
        boost("profile", "save", "banana")
        boost("profile", "save", "Cherry")
        r = boost("profile", "list")
        lines = [ln for ln in r.out.splitlines() if "banana" in ln or "Cherry" in ln]
        assert len(lines) == 2
        assert lines[0].strip().startswith("Cherry")
        assert lines[1].strip().startswith("banana")

    def test_delete_removes_a_corrupt_profile_that_show_cannot_read(
            self, boost, sandbox):
        # `show`/`diff` need the content, so they still refuse; `delete` only
        # needs to know the file is there — a corrupt profile used to be
        # undeletable because its own existence check parsed it.
        paths.ensure_dirs()
        p = paths.profiles_dir() / "broken.json"
        p.write_text("{not json", encoding="utf-8")
        r = boost("profile", "show", "broken", expect=1)
        assert "unreadable" in r.err
        r = boost("profile", "delete", "broken")
        assert "deleted profile broken" in r.out
        assert not p.exists()


def _ghost_profile(name, skills):
    """A profile file naming ``skills``, written by hand like a teammate's,
    at the version the fixture tap ships (``1.0.0`` for a name it lacks)."""
    from boost_cli.core import catalog

    def version(n):
        found = catalog.find(n)
        return str(found[0]["version"]) if found else "1.0.0"

    path = paths.profiles_dir() / ("%s.json" % name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "name": name, "saved": "2026-10-01T00:00:00Z", "user": "x",
        "skills": {n: {"tap": "fixture-tap", "version": version(n)}
                   for n in skills}}), encoding="utf-8")


class TestProfileUseSkippedMembers:
    """A switch that skipped members is not a switch: no checkmark, rc 1."""

    def test_nothing_resolvable_keeps_the_setup_linked(self, boost, tapped):
        boost("install", "brainstorming", "tdd-workflow")
        before = sorted(lockfile.installed())
        _ghost_profile("onlyghost", ["ghost-skill"])
        r = json.loads(boost("profile", "use", "onlyghost", "--json",
                             expect=1).out)
        assert r["not_found"] == ["ghost-skill"]
        assert r["failed"] == []
        assert r["sidelined"] == []
        assert r["left_linked"] == before
        assert not [n for n, e in lockfile.installed().items()
                    if e.get("sidelined_by")]
        assert (paths.home() / ".claude" / "skills" / "brainstorming").exists()

        r = boost("profile", "use", "onlyghost", expect=1)
        flat = " ".join(r.out.split())
        assert ("nothing in profile onlyghost could be installed — left %d "
                "skills linked: %s" % (len(before), ", ".join(before))) in flat
        assert ("applied profile onlyghost, but 1 skill not found — compare "
                "with `boost profile diff onlyghost`") in flat
        assert "switched to profile" not in flat
        assert "sidelined" not in flat

    def test_an_empty_profile_still_switches(self, boost, tapped):
        boost("install", "brainstorming")
        _ghost_profile("empty", [])
        r = json.loads(boost("profile", "use", "empty", "--json").out)
        assert r["sidelined"] == ["brainstorming"]
        assert "left_linked" not in r

    def test_mixed_profile_warns_instead_of_switching(self, boost, tapped):
        boost("install", "brainstorming")
        boost("profile", "save", "p1")
        path = paths.profiles_dir() / "p1.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["skills"]["ghost-skill"] = {"tap": "fixture-tap",
                                         "version": "1.0.0"}
        path.write_text(json.dumps(data), encoding="utf-8")
        boost("install", "cowboy-coding")
        r = boost("profile", "use", "p1", expect=1)
        flat = " ".join(r.out.split())
        assert "ghost-skill is in the profile but not in any tap — skipped" in flat
        assert ("applied profile p1, but 1 skill not found — compare with "
                "`boost profile diff p1`") in flat
        assert "switched to profile" not in flat
        # Something the profile names did resolve, so the extra is set aside.
        assert lockfile.get_skill("cowboy-coding")["sidelined_by"] == "profile"

    def test_a_refused_member_does_not_abort_the_switch(self, boost, tapped):
        # cowboy-coding sorts between the other two, so the member after the
        # refusal is the one the old abort never reached.
        _ghost_profile("pb", ["brainstorming", "cowboy-coding",
                              "tdd-workflow"])
        boost("install", "jira-integration")   # pulls in commit-messages
        boost("policy", "set", "blocked_skills", "cowboy-coding")
        r = json.loads(boost("profile", "use", "pb", "--json", expect=1).out)
        assert r["installed"] == ["brainstorming", "tdd-workflow"]
        assert r["failed"] == ["cowboy-coding"]
        assert r["not_found"] == []
        assert r["differs"] == []
        assert r["sidelined"] == ["commit-messages", "jira-integration"]
        assert lockfile.get_skill("cowboy-coding") is None
        assert [e for e in journal.events(action="profile", subject="pb")
                if e.get("op") == "use"]

    def test_a_refused_member_is_named_in_text(self, boost, tapped):
        _ghost_profile("pb", ["brainstorming", "cowboy-coding"])
        boost("policy", "set", "blocked_skills", "cowboy-coding")
        r = boost("profile", "use", "pb", expect=1)
        flat = " ".join(r.out.split())
        assert ("cowboy-coding: policy blocks installing cowboy-coding: skill "
                "'cowboy-coding' is on the blocklist") in flat
        assert ("applied profile pb, but 1 skill failed to install — compare "
                "with `boost profile diff pb`") in flat
        assert "switched to profile" not in flat
        assert lockfile.get_skill("brainstorming") is not None


class TestProfileDiffIgnoresSidelined:
    """`save` leaves sidelined skills out, so `diff` must not count them."""

    def test_save_diff_use_use_is_idempotent(self, boost, tapped):
        boost("install", "brainstorming", "tdd-workflow")
        boost("profile", "save", "p1")
        boost("install", "jira-integration")   # pulls in commit-messages
        r = boost("profile", "use", "p1")
        assert ("sidelined 2 skills not in the profile (unlinked, still "
                "installed): commit-messages, jira-integration") in r.out
        assert json.loads(boost("profile", "diff", "p1", "--json").out) == {
            "missing": [], "extras": [], "changed": [], "other_kind": {},
            "sidelined": []}

        boost("profile", "save", "p2")
        assert json.loads(boost("profile", "diff", "p2", "--json").out) == {
            "missing": [], "extras": [], "changed": [], "other_kind": {},
            "sidelined": []}
        r = boost("profile", "diff", "p2")
        assert "current setup matches profile p2" in r.out
        for _ in range(2):
            r = boost("profile", "use", "p2")
            assert "sidelined" not in r.out
            assert "switched to profile p2" in r.out
            js = json.loads(boost("profile", "use", "p2", "--json").out)
            assert js["sidelined"] == []
        assert lockfile.get_skill("jira-integration")["sidelined_by"] == "profile"

    def test_prune_still_removes_an_already_sidelined_extra(self, boost,
                                                            tapped):
        boost("install", "brainstorming")
        boost("profile", "save", "solo")
        boost("install", "cowboy-coding")
        boost("profile", "use", "solo")
        r = json.loads(boost("profile", "use", "solo", "--prune", "-y",
                             "--json").out)
        assert r["uninstalled"] == ["cowboy-coding"]
        assert r["sidelined"] == []
        assert lockfile.get_skill("cowboy-coding") is None


# ---------------------------------------------------------------- protocol

class TestProfileRestoresWhatItSaved:
    """`profile use` puts a missing skill back the way the profile recorded
    it — its agent scope and pin — and says so when the tap has moved."""

    def test_use_reinstalls_into_the_recorded_agents_with_the_pin(
            self, boost, tapped):
        boost("install", "tdd-workflow", "--agent", "cursor")
        boost("pin", "tdd-workflow")
        boost("profile", "save", "p1")
        saved = json.loads(boost("profile", "show", "p1", "--json").out)
        assert saved["skills"]["tdd-workflow"]["only_agents"] == ["cursor"]
        assert saved["skills"]["tdd-workflow"]["pinned"] is True
        boost("uninstall", "tdd-workflow")

        r = boost("profile", "use", "p1")
        assert "installed tdd-workflow → cursor" in r.out
        assert "switched to profile p1" in r.out
        row = lockfile.get_skill("tdd-workflow")
        assert row["only_agents"] == ["cursor"]
        assert row["pinned"] is True
        assert (paths.home() / ".cursor" / "skills" / "tdd-workflow").is_symlink()
        assert not (paths.home() / ".claude" / "skills" / "tdd-workflow").exists()
        assert boost("profile", "diff", "p1").out.strip().endswith(
            "current setup matches profile p1")

    def test_a_skill_the_tap_moved_is_not_reported_switched(
            self, boost, fixture_tap_src, tmp_path):
        src = tmp_path / "moving-tap"
        shutil.copytree(fixture_tap_src, src)
        boost("tap", src)
        boost("install", "brainstorming")
        old_commit = lockfile.get_skill("brainstorming")["commit"]
        boost("profile", "save", "p1")
        boost("uninstall", "brainstorming")
        md = src / "skills" / "brainstorming" / "SKILL.md"
        md.write_text(md.read_text(encoding="utf-8").replace(
            "version: 1.4.0", "version: 1.5.0"), encoding="utf-8")
        subprocess.run(["git", "-C", str(src), "commit", "-aqm", "bump"],
                       check=True, capture_output=True)
        boost("update")

        r = boost("profile", "use", "p1")
        new_commit = lockfile.get_skill("brainstorming")["commit"]
        flat = " ".join(r.out.split())
        assert ("brainstorming (version differs): profile has v1.4.0 @%s, "
                "installed v1.5.0 @%s — its tap has moved since the profile "
                "was saved" % (old_commit[:7], new_commit[:7])) in flat
        assert "switched to profile" not in r.out
        assert ("applied profile p1, but 1 skill differs from it — compare "
                "with `boost profile diff p1`") in flat
        # and `diff` agrees with what `use` just said
        assert "~ brainstorming  (version differs)" in boost(
            "profile", "diff", "p1").out
        js = json.loads(boost("profile", "use", "p1", "--json").out)
        assert js["differs"] == ["brainstorming"]

    def test_a_commit_that_moved_under_one_version_is_a_difference(
            self, boost, installed):
        boost("profile", "save", "p1")

        def move(row):
            row["commit"] = "f" * 40
            row["sha256"] = "e" * 64
        lockfile.update_skill("brainstorming", move)
        r = boost("profile", "diff", "p1")
        assert "~ brainstorming  (commit differs)" in r.out
        assert json.loads(boost("profile", "diff", "p1", "--json").out)[
            "changed"] == ["brainstorming"]

    def test_unequal_digests_at_one_commit_are_no_difference(
            self, boost, installed):
        # A row from before hashing ignored line endings holds the raw-byte
        # digest, and a reinstall at the same commit records the normalized
        # one (util.sha256_matches accepts both): unequal strings over the
        # same bytes. A digest may clear a commit difference, never make one.
        boost("profile", "save", "p1")
        lockfile.update_skill("brainstorming",
                              lambda row: row.update(sha256="e" * 64))
        assert "current setup matches profile p1" in boost(
            "profile", "diff", "p1").out
        assert json.loads(boost("profile", "diff", "p1", "--json").out)[
            "changed"] == []
        r = boost("profile", "use", "p1")
        assert "differs" not in r.out
        assert "switched to profile p1" in r.out

    def test_a_profile_without_digests_still_compares_commits(
            self, boost, installed):
        # Saved before profiles recorded sha256: the commit is all it has.
        boost("profile", "save", "p1")
        path = paths.profiles_dir() / "p1.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["skills"]["brainstorming"]["sha256"] == (
            lockfile.get_skill("brainstorming")["sha256"])
        del data["skills"]["brainstorming"]["sha256"]
        path.write_text(json.dumps(data), encoding="utf-8")
        lockfile.update_skill("brainstorming",
                              lambda row: row.update(commit="f" * 40))
        assert "~ brainstorming  (commit differs)" in boost(
            "profile", "diff", "p1").out

    def test_a_tap_that_moved_for_other_skills_is_no_difference(
            self, boost, fixture_tap_src, tmp_path):
        # `commit` is the tap's HEAD at install: a reinstall after a commit
        # that touched only another skill records a new one over the same
        # bytes, and `use` and `diff` called that drift forever.
        src = tmp_path / "moving-tap"
        shutil.copytree(fixture_tap_src, src)
        boost("tap", src)
        boost("install", "tdd-workflow", "commit-messages")
        saved = lockfile.get_skill("tdd-workflow")
        boost("profile", "save", "p1")
        boost("uninstall", "tdd-workflow")
        md = src / "skills" / "brainstorming" / "SKILL.md"
        md.write_text(md.read_text(encoding="utf-8") + "\nMore.\n",
                      encoding="utf-8")
        subprocess.run(["git", "-C", str(src), "commit", "-aqm", "other"],
                       check=True, capture_output=True)
        boost("update")

        r = boost("profile", "use", "p1")
        now = lockfile.get_skill("tdd-workflow")
        assert now["commit"] != saved["commit"]
        assert now["sha256"] == saved["sha256"]
        assert "differs" not in r.out
        assert "switched to profile p1" in r.out
        assert "current setup matches profile p1" in boost(
            "profile", "diff", "p1").out

    def test_an_older_profile_without_the_new_fields_still_switches(
            self, boost, installed):
        boost("profile", "save", "p1")
        path = paths.profiles_dir() / "p1.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["skills"] = {"brainstorming": {"tap": "fixture-tap",
                                            "version": "1.4.0"}}
        path.write_text(json.dumps(data), encoding="utf-8")
        boost("uninstall", "brainstorming")
        r = boost("profile", "use", "p1")
        assert "switched to profile p1" in r.out
        assert lockfile.get_skill("brainstorming").get("only_agents") is None


class TestProtocol:
    def test_status_lists_url_forms(self, boost, sandbox, monkeypatch):
        monkeypatch.setattr("boost_cli.commands.team.platform.system",
                            lambda: "Darwin")
        r = boost("protocol", "status")
        assert "Darwin" in r.out
        # Darwin's `register` never calls Launch Services (see below) — a
        # bare "handler" key that shows the script path once written would
        # read as "registered" though a boost:// link still does nothing
        # until Boost.app exists. So Darwin gets two keys, neither of which
        # is the generic "handler"/"not registered" pair other platforms use.
        assert not any(line.strip().startswith("handler") for line in r.out.splitlines())
        assert "script" in r.out and "not written" in r.out
        assert "registered" in r.out and "no — build Boost.app" in r.out
        # One form per row now, not a `·`-joined run: the run was 100 columns
        # and wrapping it stranded a bare `·` at the start of a line.
        for form in ("boost://install/<skill>", "boost://install/<tap>:<skill>",
                     "boost://tap/<owner>/<repo>"):
            assert form in r.out
        assert "·" not in r.out
        assert "try it: boost protocol open boost://install/brainstorming" in r.out

    def test_open_installs(self, boost, tapped):
        r = boost("protocol", "open", "boost://install/brainstorming")
        assert "copied to" in r.out
        assert "linked → claude-code · windsurf · cursor · antigravity" in r.out
        assert "lock updated (.skill-lock.json)" in r.out
        assert "quality score" in r.out
        assert (paths.store_dir() / "brainstorming" / "SKILL.md").is_file()
        ev = journal.events(action="install")[0]
        assert ev["subject"] == "brainstorming"
        assert ev["via"] == "protocol"

    def test_open_qualified_tap_skill(self, boost, tapped):
        boost("protocol", "open", "boost://install/fixture-tap:brainstorming")
        assert (paths.store_dir() / "brainstorming" / "SKILL.md").is_file()

    def test_bad_urls(self, boost, tapped):
        r = boost("protocol", "open", "http://x/y", expect=1)
        assert "not a boost:// URL" in r.err
        r = boost("protocol", "open", "boost://frobnicate/x", expect=1)
        assert "cannot parse boost://frobnicate/x" in r.err
        assert "boost://install/<tap>:<skill>" in r.err
        r = boost("protocol", "open", "boost://install/", expect=1)
        assert "cannot parse boost://install/" in r.err
        r = boost("protocol", "open", expect=2)
        assert "open needs a boost:// URL" in r.err

    @pytest.mark.parametrize("argv, msg", [
        (("status", "--gui"), "--gui only applies to `protocol open`"),
        (("register", "--gui"), "--gui only applies to `protocol open`"),
        (("status", "boost://install/x"),
         "a URL only applies to `protocol open`"),
    ])
    def test_open_only_arguments_elsewhere_rc2(self, boost, sandbox, argv, msg):
        r = boost("protocol", *argv, expect=2)
        assert msg in r.err
        assert r.out == ""

    def test_declined_install_and_tap(self, boost, tapped, monkeypatch):
        monkeypatch.delenv("BOOST_ASSUME_YES")
        r = boost("protocol", "open", "boost://install/brainstorming", expect=1)
        assert "cancelled" in r.out
        assert not (paths.store_dir() / "brainstorming").exists()
        r = boost("protocol", "open", "boost://tap/owner/repo", expect=1)
        assert "cancelled" in r.out

    def test_declined_hint_names_a_flag_that_parses(self, boost, tapped,
                                                    monkeypatch):
        # The decline prints "pass -y …"; `protocol open -y` used to be an
        # argparse error (rc 2), so the hint named a flag that did not run.
        monkeypatch.delenv("BOOST_ASSUME_YES")
        r = boost("protocol", "open", "boost://install/brainstorming", expect=1)
        assert "pass -y or set BOOST_ASSUME_YES=1" in r.out
        r = boost("protocol", "open", "-y", "boost://install/brainstorming")
        assert (paths.store_dir() / "brainstorming" / "SKILL.md").is_file()
        assert "cancelled" not in r.out

    def test_yes_does_not_register_a_declared_mcp_server(
            self, boost, sandbox, fixture_tap_src, tmp_path, monkeypatch):
        # `-y` answers "install mcp-needer?". Registering its server with
        # every agent CLI, for every project on the machine, is a separate
        # default-No question, and confirm() used to approve it too by
        # reading -y off sys.argv — which is why argv carries it here.
        tap = tmp_path / "mcp-tap"
        shutil.copytree(fixture_tap_src, tap)
        skill = tap / "skills" / "mcp-needer"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            "---\nname: mcp-needer\ndescription: needs an MCP server\n"
            "version: 1.0.0\n---\n\n# mcp-needer\n\nBody.\n",
            encoding="utf-8")
        (skill / ".mcp.json").write_text(json.dumps(
            {"mcpServers": {"ghx": {"command": "npx",
                                    "args": ["-y", "ghx-server"]}}}),
            encoding="utf-8")
        subprocess.run(["git", "-C", str(tap), "add", "-A"],
                       check=True, capture_output=True)
        subprocess.run(["git", "-C", str(tap), "commit", "-qm", "add"],
                       check=True, capture_output=True)
        boost("tap", tap)
        monkeypatch.delenv("BOOST_ASSUME_YES")
        registered = []
        monkeypatch.setattr(
            "boost_cli.commands.pkg._register_mcp_server",
            lambda name, spec, **kw: registered.append(name))
        url = "boost://install/mcp-needer"
        monkeypatch.setattr("sys.argv", ["boost", "protocol", "open", url, "-y"])
        r = boost("protocol", "open", url, "-y")
        assert (paths.store_dir() / "mcp-needer" / "SKILL.md").is_file()
        assert registered == []
        assert "skipped — registering is machine-wide; ask the user before running these:" in r.out
        assert "BOOST_ASSUME_YES" not in r.out
        assert "pass -y" not in r.out

    def test_yes_and_gui_are_exclusive(self, boost, tapped):
        r = boost("protocol", "open", "-y", "--gui",
                  "boost://install/brainstorming", expect=2)
        assert "not allowed with argument" in r.err

    def _dialog(self, monkeypatch, rc, stdout=""):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, rc, stdout, "")
        self._fake_desktop(monkeypatch, run=run,
                           which=lambda c: "/usr/bin/zenity" if c == "zenity" else None)
        return calls

    @staticmethod
    def _fake_desktop(monkeypatch, which, run=None):
        # Through ask()'s own seams, not by patching shutil.which itself:
        # that is one module object, and install needs the real one for git.
        from boost_cli.core import dialog
        real = dialog.ask
        monkeypatch.setattr("boost_cli.commands.team.platform.system",
                            lambda: "Linux")
        monkeypatch.setattr(
            "boost_cli.core.dialog.ask",
            lambda prompt, ok, system: real(prompt, ok, system, which=which,
                                            run=run, env={"DISPLAY": ":0"}))

    def test_gui_installs_after_the_dialog_says_yes(self, boost, tapped,
                                                    monkeypatch):
        calls = self._dialog(monkeypatch, 0)
        boost("protocol", "open", "--gui", "boost://install/brainstorming")
        assert (paths.store_dir() / "brainstorming" / "SKILL.md").is_file()
        assert calls == [[
            "zenity", "--question", "--no-markup", "--title=boost",
            "--ok-label=Install", "--cancel-label=Cancel", "--timeout=120",
            "--text=A boost:// link asks to install brainstorming from "
            "fixture-tap?"]]

    def test_gui_ignores_assume_yes_and_honours_a_decline(self, boost, tapped,
                                                          monkeypatch):
        # BOOST_ASSUME_YES is set by the sandbox: the handler mode must still
        # ask, because the person who clicked is the only one who can say yes.
        calls = self._dialog(monkeypatch, 1)
        r = boost("protocol", "open", "--gui", "boost://install/brainstorming",
                  expect=1)
        assert len(calls) == 1
        assert "cancelled" in r.out
        assert not (paths.store_dir() / "brainstorming").exists()
        r = boost("protocol", "open", "--gui", "boost://tap/owner/repo",
                  expect=1)
        assert calls[1][4] == "--ok-label=Tap"
        assert calls[1][-1] == "--text=A boost:// link asks to tap owner/repo?"
        assert "cancelled" in r.out

    def test_gui_with_no_dialog_changes_nothing_and_names_the_command(
            self, boost, tapped, monkeypatch):
        self._fake_desktop(monkeypatch, which=lambda c: None)
        r = boost("protocol", "open", "--gui",
                  "boost://install/brainstorming", expect=1)
        assert "no terminal and no dialog tool to ask with — nothing was changed" in r.out
        assert ("to go ahead, run in a terminal:" in r.out)
        assert ("`boost protocol open "
                "boost://install/brainstorming`") in r.out
        assert "cancelled" in r.out
        assert not (paths.store_dir() / "brainstorming").exists()

    def test_status_flags_a_handler_written_before_the_dialog(
            self, boost, sandbox, monkeypatch):
        monkeypatch.setattr("boost_cli.commands.team.platform.system",
                            lambda: "Linux")
        paths.ensure_dirs()
        script = paths.state_dir() / "boost-protocol-handler.sh"
        script.write_text('#!/usr/bin/env bash\nexec boost protocol open "$1"\n',
                          encoding="utf-8")
        r = boost("protocol", "status")
        assert "re-run `boost protocol register`" in r.out
        monkeypatch.setattr("boost_cli.commands.team.shutil.which", lambda c: None)
        boost("protocol", "register")
        assert "re-run" not in boost("protocol", "status").out

    def test_open_tap_refreshes_the_completion_cache(self, boost, sandbox,
                                                      fixture_tap_src,
                                                      monkeypatch):
        from boost_cli.core import complete
        monkeypatch.setattr(
            "boost_cli.core.gitutil.clone_shallow",
            lambda url, dest: shutil.copytree(fixture_tap_src, dest))
        complete.refresh_names()
        assert "brainstorming" not in complete._cached_names()
        r = boost("protocol", "open", "boost://tap/owner/repo")
        assert "tapped owner/repo" in r.out
        # "items", not "skills" — matches what `boost tap` itself prints for
        # the same count (a tap can carry rules and workflows too).
        assert "(5 items)" in r.out
        assert "skills)" not in r.out
        assert "brainstorming" in complete._cached_names()

    def test_register_unregister_darwin(self, boost, sandbox, monkeypatch):
        monkeypatch.setattr("boost_cli.commands.team.platform.system",
                            lambda: "Darwin")
        monkeypatch.setattr("boost_cli.core.paths.shutil.which",
                            lambda c: None)
        r = boost("protocol", "register")
        script = paths.state_dir() / "boost-protocol-handler.sh"
        assert "wrote handler script ~/.boost/state/boost-protocol-handler.sh" in r.out
        if sys.platform != "win32":
            # Windows filesystems have no POSIX exec bit for chmod to set.
            assert script.stat().st_mode & stat.S_IEXEC
        body = script.read_text(encoding="utf-8")
        assert 'protocol open --gui "$1"' in body
        # Any page can open a boost:// link: the handler must never carry a
        # bypass, and must drop one inherited from the launching session.
        assert "unset BOOST_ASSUME_YES\n" in body
        assert " -y" not in body and "--yes" not in body
        assert "asks in a desktop dialog before it installs" in r.out
        assert str(paths.repo_root() / "boost") in body
        assert "Automator" in r.out  # macOS guidance
        r = boost("protocol", "status")
        assert "~/.boost/state/boost-protocol-handler.sh" in r.out

        r = boost("protocol", "unregister")
        assert "removed ~/.boost/state/boost-protocol-handler.sh" in r.out
        assert not script.exists()
        r = boost("protocol", "unregister")
        assert "nothing registered" in r.out
        status = boost("protocol", "status").out
        assert "not written" in status
        assert "no — build Boost.app" in status

    def test_register_script_carries_the_state_it_was_registered_under(
            self, boost, sandbox, monkeypatch):
        monkeypatch.setattr("boost_cli.commands.team.platform.system",
                            lambda: "Darwin")
        monkeypatch.setenv("BOOST_HOME", str(sandbox / "alt boost"))
        monkeypatch.setenv("BOOST_AGENTS_STORE", "~/st$re")
        shim = sandbox / "bin $x" / 'b"st'
        monkeypatch.setattr("boost_cli.core.paths.launcher", lambda: shim)
        boost("protocol", "register")
        script = sandbox / "alt boost" / "state" / "boost-protocol-handler.sh"
        assert script.read_text(encoding="utf-8") == (
            "#!/usr/bin/env bash\n"
            "# boost:// URL handler — invoked with the URL as $1\n"
            "unset BOOST_ASSUME_YES\n"
            "export BOOST_HOME='%s'\n"
            "export BOOST_AGENTS_STORE='%s'\n"
            "exec '%s' protocol open --gui \"$1\"\n"
            # str() of each Path, so the separator is the platform's own.
            % (sandbox / "alt boost", sandbox / "st$re", shim))

    @pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"),
                        reason="runs the bash handler")
    def test_register_script_runs_with_hostile_paths(self, boost, sandbox,
                                                     monkeypatch):
        monkeypatch.setattr("boost_cli.commands.team.platform.system",
                            lambda: "Darwin")
        monkeypatch.setenv("BOOST_AGENTS_STORE", str(sandbox / "s $(x) `y`"))
        bindir = sandbox / "bin $HOME `z`"
        bindir.mkdir()
        shim = bindir / "boost"
        shim.write_text('#!/bin/sh\nprintf "%s|%s|%s|%s" '
                        '"$BOOST_AGENTS_STORE" "${BOOST_HOME-unset}" "$3" "$4"\n',
                        encoding="utf-8")
        shim.chmod(0o755)
        monkeypatch.setattr("boost_cli.core.paths.launcher", lambda: shim)
        boost("protocol", "register")
        script = paths.state_dir() / "boost-protocol-handler.sh"
        env = {k: v for k, v in os.environ.items()
               if k not in ("BOOST_HOME", "BOOST_AGENTS_STORE")}
        got = subprocess.run(["bash", str(script), "boost://install/x"],
                             capture_output=True, text=True, encoding="utf-8",
                             env=env, check=True).stdout
        assert got == "%s|unset|--gui|boost://install/x" % (
            sandbox / "s $(x) `y`")

    def test_register_linux_and_other(self, boost, sandbox, monkeypatch):
        monkeypatch.setattr("boost_cli.commands.team.platform.system",
                            lambda: "Linux")
        monkeypatch.setattr("boost_cli.commands.team.shutil.which",
                            lambda c: None)
        r = boost("protocol", "register")
        desktop = (paths.home() / ".local" / "share" / "applications" /
                   "boost-protocol.desktop")
        assert desktop.exists()
        assert "x-scheme-handler/boost" in desktop.read_text(encoding="utf-8")
        assert "xdg-mime not found — handler written but not registered" in r.out
        assert "neither zenity nor kdialog found" in r.out
        r = boost("protocol", "status")
        assert "boost-protocol.desktop" in r.out
        boost("protocol", "unregister")
        assert not desktop.exists()

        monkeypatch.setattr("boost_cli.commands.team.platform.system",
                            lambda: "Windows")
        r = boost("protocol", "register")
        assert "no automatic registration on Windows" in r.out


# ---------------------------------------------------------------- pulse

class TestPulse:
    def test_empty_journal(self, boost, sandbox):
        r = boost("pulse")
        assert ("no activity yet — events appear as you install and manage "
                "skills") in r.out

    def test_empty_journal_fits_a_narrow_pane(self, boost, sandbox,
                                              monkeypatch):
        monkeypatch.setenv("COLUMNS", "60")
        r = boost("pulse")
        for ln in r.out.split("\n"):
            assert len(ln) <= 60, ln

    def test_feed_newest_first_with_user(self, boost, installed):
        r = boost("pulse")
        rows = [l for l in r.out.splitlines() if USER in l]
        assert len(rows) == 2
        assert "install" in rows[0] and "brainstorming" in rows[0]
        assert "tap" in rows[1] and "fixture-tap" in rows[1]
        assert "tap=fixture-tap version=1.4.0" in rows[0]  # extras rendered
        assert "local journal · share it with your team via `boost onboard`" in r.out

    def test_limit_and_action_filter(self, boost, installed):
        r = boost("pulse", "-n", "1")
        rows = [l for l in r.out.splitlines() if USER in l]
        assert len(rows) == 1 and "install" in rows[0]
        r = boost("pulse", "--action", "tap")
        rows = [l for l in r.out.splitlines() if USER in l]
        assert len(rows) == 1 and "fixture-tap" in rows[0]

    def test_negative_or_zero_limit_rejected(self, boost, installed):
        r = boost("pulse", "-n", "-1", expect=2)
        assert "argument -n: must be >= 1" in r.err
        r = boost("pulse", "-n", "0", expect=2)
        assert "argument -n: must be >= 1" in r.err

    def test_json_purity(self, boost, installed):
        r = boost("pulse", "--json")
        events = json.loads(r.out)
        assert len(events) == 2
        assert events[0]["action"] == "install"
        assert events[0]["subject"] == "brainstorming"
        assert events[0]["user"] == USER
        assert events[0]["tap"] == "fixture-tap"
        assert events[0]["version"] == "1.4.0"
        assert events[1]["action"] == "tap"
        assert events[1]["subject"] == "fixture-tap"

    def test_filter_matching_nothing_names_the_filter_not_empty_journal(
            self, boost, installed):
        # The bug: a filter matching zero events used to print the identical
        # "no activity yet" line a truly empty journal gets, hiding that
        # events exist under other actions.
        r = boost("pulse", "--action", "nosuch")
        flat = " ".join(r.out.split())
        assert "no events with action 'nosuch'" in flat
        assert "2 events in the journal" in flat
        assert "install" in flat and "tap" in flat
        assert "no activity yet" not in r.out


# ---------------------------------------------------------------- replay

def _history_ops(boost):
    """tap + 4 lock writes -> 3 snapshots (first write has no predecessor)."""
    boost("install", "brainstorming")
    boost("install", "tdd-workflow")      # snapshot: {brainstorming}
    boost("uninstall", "brainstorming")   # snapshot: {brainstorming, tdd}
    boost("install", "cowboy-coding")     # snapshot: {tdd}


class TestReplay:
    def test_list_shows_deltas(self, boost, tapped, tick_clock):
        _history_ops(boost)
        history = lockfile.history_list()
        assert [h["count"] for h in history] == [1, 2, 1]
        r = boost("replay", "list")
        rows = [l for l in r.out.splitlines()
                if any(l.startswith(h["id"]) for h in history)]
        assert len(rows) == 3
        # newest first: {tdd} (-1), {b,tdd} (+1), {b} (no predecessor).
        # Assert on the Δ COLUMN, which is what this test is about, not on the
        # row as a whole: WHEN renders through `util.rel_time`, so scanning the
        # whole row for "-1" also matches any date it decides to print.
        assert rows[0].startswith(history[2]["id"])
        assert rows[0].split()[-1] == "-1"
        assert rows[1].startswith(history[1]["id"])
        assert rows[1].split()[-1] == "+1"
        assert rows[2].startswith(history[0]["id"])
        # No predecessor, so no delta at all — the row ends at ITEMS.
        assert rows[2].split()[-1] == str(history[0]["count"])
        r = boost("replay", "list", "--json")
        assert [h["count"] for h in json.loads(r.out)] == [1, 2, 1]

    def test_show_diff_vs_current(self, boost, tapped, tick_clock):
        _history_ops(boost)
        snap_id = lockfile.history_list()[1]["id"]  # {brainstorming, tdd}
        r = boost("replay", "show", snap_id)
        assert "+ cowboy-coding" in r.out and "added since" in r.out
        assert "- brainstorming" in r.out and "removed since" in r.out
        r = boost("replay", "show", snap_id, "--json")
        assert json.loads(r.out) == {"id": snap_id, "since_snapshot": {
            "added": ["cowboy-coding"], "removed": ["brainstorming"],
            "changed": [],
            "rules": {"added": [], "removed": [], "changed": []},
            "workflows": {"added": [], "removed": [], "changed": []}}}

    def test_rollback_restores_and_removes(self, boost, tapped, tick_clock):
        _history_ops(boost)
        snap_id = lockfile.history_list()[1]["id"]
        r = boost("replay", "rollback", snap_id)
        assert "uninstall 1, install 1" in r.out
        assert "uninstalled cowboy-coding" in r.out
        assert "restored brainstorming → claude-code · windsurf · cursor" in r.out
        assert "rollback to %s complete" % snap_id in r.out
        skills = json.loads(paths.lockfile_path().read_text(encoding="utf-8"))["skills"]
        assert sorted(skills) == ["brainstorming", "tdd-workflow"]
        assert (paths.store_dir() / "brainstorming").is_dir()
        assert not (paths.store_dir() / "cowboy-coding").exists()
        ev = journal.events(action="replay")[0]
        assert ev["subject"] == snap_id and ev["op"] == "rollback"

        r = boost("replay", "rollback", snap_id)
        assert "already at this snapshot — nothing to do" in r.out

    def test_rollback_restores_recorded_scope_and_pins(self, boost, tapped,
                                                       tick_clock):
        # Regression: a removed skill came back from its tap with defaults —
        # linked into every agent, unpinned, and with no commit pin — while
        # rollback reported "complete" and `boost verify` passed.
        boost("install", "brainstorming", "--agent", "cursor")
        boost("pin", "brainstorming", "--commit")
        recorded = lockfile.get_skill("brainstorming")
        assert recorded["commit_pin"] == recorded["commit"]
        boost("install", "tdd-workflow")
        snap_id = lockfile.history_list()[-1]["id"]   # {brainstorming, tdd}
        assert "brainstorming" in lockfile.history_read(snap_id)["skills"]
        boost("uninstall", "brainstorming")

        r = boost("replay", "rollback", snap_id)
        assert "restored brainstorming → cursor" in r.out
        assert "verify` will flag" not in r.out
        assert "rollback to %s complete" % snap_id in r.out
        row = lockfile.get_skill("brainstorming")
        assert row["only_agents"] == ["cursor"]
        assert row["agents"] == ["cursor"]
        assert row["pinned"] is True
        assert row["commit_pin"] == recorded["commit_pin"]
        assert not os.path.lexists(
            paths.home() / ".claude" / "skills" / "brainstorming")
        assert (paths.home() / ".cursor" / "skills" / "brainstorming").is_symlink()
        boost("verify")

    def test_rollback_without_holds_restores_none(self, boost, tapped,
                                                  tick_clock):
        boost("install", "brainstorming")
        boost("install", "tdd-workflow")
        snap_id = lockfile.history_list()[-1]["id"]
        boost("uninstall", "brainstorming")
        boost("replay", "rollback", snap_id)
        row = lockfile.get_skill("brainstorming")
        assert not row.get("pinned")
        assert "commit_pin" not in row
        assert not row.get("only_agents")
        assert os.path.lexists(
            paths.home() / ".claude" / "skills" / "brainstorming")

    def test_rollback_keeps_a_skill_whose_only_copy_is_the_store(
            self, boost, tapped, tick_clock):
        # Recorded by `boost sync` where it was found, it has nowhere to come
        # back from: rolling back past it must not delete it.
        boost("install", "brainstorming")
        mine = _hand_made_skill("pr-me")
        boost("sync")                        # snapshot: {brainstorming}
        boost("install", "cowboy-coding")    # snapshot: {brainstorming, pr-me}
        snap_id = lockfile.history_list()[0]["id"]
        r = boost("replay", "rollback", snap_id)
        flat = " ".join(r.out.split())
        assert ("kept pr-me: the store holds its only copy — `boost uninstall "
                "pr-me` deletes it") in flat
        assert "uninstalled cowboy-coding" in flat
        assert (mine / "SKILL.md").is_file() and "pr-me" in lockfile.installed()
        assert "nothing else to roll back" in boost(
            "replay", "rollback", snap_id).out
        assert json.loads(boost("replay", "rollback", snap_id, "--json").out) == {
            "id": snap_id, "no_changes": True, "not_rolled_back": [],
            "only_copies": ["pr-me"]}

    def test_rollback_declined(self, boost, tapped, tick_clock, monkeypatch):
        _history_ops(boost)
        snap_id = lockfile.history_list()[1]["id"]
        monkeypatch.delenv("BOOST_ASSUME_YES")
        r = boost("replay", "rollback", snap_id, expect=1)
        assert "cancelled" in r.out
        assert "cowboy-coding" in json.loads(
            paths.lockfile_path().read_text(encoding="utf-8"))["skills"]

    def test_rollback_json(self, boost, tapped, tick_clock):
        _history_ops(boost)
        snap_id = lockfile.history_list()[1]["id"]
        r = json.loads(boost("replay", "rollback", snap_id, "--json").out)
        assert r == {"id": snap_id, "uninstalled": ["cowboy-coding"],
                     "restored": ["brainstorming"], "unrestorable": [],
                     "version_diffs": [], "not_rolled_back": []}
        again = json.loads(boost("replay", "rollback", snap_id, "--json").out)
        assert again == {"id": snap_id, "no_changes": True,
                         "not_rolled_back": []}

    def test_rollback_declined_json(self, boost, tapped, tick_clock, monkeypatch):
        _history_ops(boost)
        snap_id = lockfile.history_list()[1]["id"]
        monkeypatch.delenv("BOOST_ASSUME_YES")
        r = boost("replay", "rollback", snap_id, "--json", expect=1)
        assert json.loads(r.out) == {"id": snap_id, "cancelled": True,
                                     "reason": NO_TTY}
        assert "pass -y" in r.err

    def test_rollback_skill_gone_from_taps(self, boost, tapped, tick_clock):
        boost("install", "brainstorming")
        boost("install", "tdd-workflow")
        boost("uninstall", "brainstorming")  # snapshot holds both
        snap_id = lockfile.history_list()[-1]["id"]
        boost("untap", "fixture-tap", "--force")
        r = boost("replay", "rollback", snap_id)
        assert "brainstorming is gone from every tap — cannot restore" in r.out

    def test_rollback_reports_failure_and_then_converges(self, boost, tapped,
                                                          tick_clock):
        # Regression: rollback used to warn "gone from every tap" and then
        # unconditionally print "rollback ... complete", exit 0 — a false
        # success — and every later run of the same id repeated exactly that,
        # forever, since the un-restorable skill could never leave `removed`.
        boost("install", "brainstorming")
        boost("install", "tdd-workflow")
        boost("install", "cowboy-coding")     # snapshot: {brainstorming, tdd}
        snap_id = lockfile.history_list()[-1]["id"]
        boost("uninstall", "brainstorming")
        boost("uninstall", "tdd-workflow")
        boost("untap", "fixture-tap", "--force")  # both now unresolvable

        r = boost("replay", "rollback", snap_id, expect=1)
        assert "uninstalled cowboy-coding" in r.out
        assert "brainstorming is gone from every tap — cannot restore" in r.out
        assert "tdd-workflow is gone from every tap — cannot restore" in r.out
        assert ("finished with 2 skills not restored: "
                "brainstorming, tdd-workflow") in r.out
        assert "rollback to %s complete" % snap_id not in r.out

        # Nothing about the missing skills can change on a second run — it
        # must converge to a stable no-op instead of repeating the attempt
        # (and the false "complete") indefinitely.
        r = boost("replay", "rollback", snap_id)
        assert "brainstorming is gone from every tap — cannot restore" in r.out
        assert "tdd-workflow is gone from every tap — cannot restore" in r.out
        assert "already at this snapshot — nothing to do" in r.out

    def test_corrupt_snapshot_is_framed_not_raw_and_list_names_it(
            self, boost, tapped, tick_clock):
        # Two installs (no uninstall) is enough to produce one snapshot.
        boost("install", "brainstorming")
        boost("install", "tdd-workflow")
        history = lockfile.history_list()
        corrupt_id = history[0]["id"]
        (paths.lock_history_dir() / ("lock-%s.json" % corrupt_id)).write_text(
            "not json", encoding="utf-8")

        # show/rollback on the now-corrupt entry: a framed BoostError, not a
        # raw JSONDecodeError traceback and exit 70.
        r = boost("replay", "show", corrupt_id, expect=1)
        assert "unreadable" in r.err

        # list: the id doesn't just vanish — one line says how many were
        # dropped, alongside the entries that still parse.
        r = boost("replay", "list")
        assert "1 unreadable snapshot skipped" in r.out
        assert corrupt_id not in r.out

    def test_unknown_and_missing_id(self, boost, sandbox):
        r = boost("replay", "show", "99999999", expect=1)
        assert "no lock history entry 99999999" in r.err
        r = boost("replay", "show", expect=2)
        assert "show needs a history ID" in r.err
        r = boost("replay", "list")
        assert "no lock history yet" in r.out

    def test_empty_history_fits_a_narrow_pane(self, boost, sandbox,
                                              monkeypatch):
        monkeypatch.setenv("COLUMNS", "60")
        r = boost("replay", "list")
        for ln in r.out.split("\n"):
            assert len(ln) <= 60, ln

    def test_diffs_cover_rules_with_kind_labels(self, boost, tapped,
                                                tick_clock):
        # Snapshots hold all three lock sections; a rule that appeared since
        # the snapshot is a labeled difference, and rollback names it as out
        # of its reach instead of claiming "already at this snapshot".
        boost("install", "brainstorming")     # first write: no snapshot yet
        _seed_rule("house-style")             # snapshots the skills-only lock
        snap_id = lockfile.history_list()[0]["id"]

        r = boost("replay", "show", snap_id)
        assert "+ house-style (rule)" in r.out
        r = boost("replay", "show", snap_id, "--json")
        data = json.loads(r.out)["since_snapshot"]
        assert data["rules"]["added"] == ["house-style"]
        assert data["added"] == []            # no skill drift

        r = boost("replay", "rollback", snap_id)
        assert ("not rolled back (rollback restores skills only): "
                "rule house-style") in r.out
        assert "skills already match this snapshot — nothing to do" in r.out
        assert lockfile.get_rule("house-style") is not None   # untouched

        boost("uninstall", "brainstorming")   # snapshots the skill+rule lock
        history = lockfile.history_list()
        assert [h["count"] for h in history] == [1, 2]  # rule counted
        r = boost("replay", "list")
        newest = next(l for l in r.out.splitlines()
                      if l.startswith(history[1]["id"]))
        assert "+1" in newest                 # the rule the old delta missed

    def test_rollback_brings_a_quarantined_skill_back_quarantined(
            self, boost, tapped, tick_clock):
        # Regression: the reinstall reset the flag, so a skill the snapshot
        # recorded quarantined came back linked into every agent, "complete".
        boost("install", "brainstorming")
        boost("install", "tdd-workflow")
        boost("quarantine", "tdd-workflow")
        boost("uninstall", "tdd-workflow")
        snap_id = lockfile.history_list()[-1]["id"]
        assert lockfile.history_read(snap_id)["skills"]["tdd-workflow"][
            "quarantined"] is True
        r = boost("replay", "rollback", snap_id)
        assert ("restored tdd-workflow (quarantined, as the snapshot "
                "recorded)") in r.out
        assert "rollback to %s complete" % snap_id in r.out
        row = lockfile.get_skill("tdd-workflow")
        assert row["quarantined"] is True and row["agents"] == []
        assert (paths.held_skills_dir() / "tdd-workflow" / "SKILL.md").is_file()
        assert not (paths.store_dir() / "tdd-workflow").exists()
        for agent in (".claude", ".cursor", ".windsurf"):
            assert not os.path.lexists(
                paths.home() / agent / "skills" / "tdd-workflow")

    def test_rollback_restores_a_sideline(self, boost, tapped, tick_clock):
        boost("install", "brainstorming")
        boost("install", "tdd-workflow")
        from boost_cli.core import store
        store.sideline("tdd-workflow", "profile")
        boost("uninstall", "tdd-workflow")
        snap_id = lockfile.history_list()[-1]["id"]
        r = boost("replay", "rollback", snap_id)
        assert ("restored tdd-workflow (sidelined by `boost profile`, as the "
                "snapshot recorded)") in r.out
        row = lockfile.get_skill("tdd-workflow")
        assert row["sidelined_by"] == "profile" and row["agents"] == []
        assert not os.path.lexists(
            paths.home() / ".claude" / "skills" / "tdd-workflow")

    def test_a_pin_flip_is_a_difference_and_rollback_undoes_it(
            self, boost, tapped, tick_clock):
        # Regression: compared by version alone, `show` said "matches" and
        # rollback "nothing to do" while the pin the snapshot lacked stayed.
        boost("install", "brainstorming")
        boost("install", "tdd-workflow")
        boost("pin", "brainstorming")
        snap_id = lockfile.history_list()[-1]["id"]   # before the pin
        r = boost("replay", "show", snap_id)
        assert "~ brainstorming  pinned no → yes" in r.out
        assert "matches" not in r.out
        data = json.loads(boost("replay", "show", snap_id, "--json").out)
        assert data["since_snapshot"]["changed"] == ["brainstorming"]
        assert data["since_snapshot"]["differences"] == {
            "brainstorming": {"pinned": [False, True]}}
        r = boost("replay", "rollback", snap_id)
        assert "revisit 1 changed skill(s)" in r.out
        assert ("restored brainstorming's pinned as the snapshot recorded"
                in r.out)
        assert "rollback to %s complete" % snap_id in r.out
        assert "pinned" not in lockfile.get_skill("brainstorming")
        assert "current state matches this snapshot" in boost(
            "replay", "show", snap_id).out
        assert "already at this snapshot — nothing to do" in boost(
            "replay", "rollback", snap_id).out

    def test_a_tap_that_moved_for_other_files_is_no_difference(
            self, boost, tick_clock, fixture_tap_src, tmp_path):
        # Restored from a tap whose HEAD moved for a README: same bytes, new
        # commit. Rollback said "still differing", exited 1, and never
        # converged.
        src = tmp_path / "moving-tap"
        shutil.copytree(fixture_tap_src, src)
        boost("tap", src)
        boost("install", "tdd-workflow", "commit-messages")
        boost("uninstall", "commit-messages")
        snap_id = lockfile.history_list()[-1]["id"]   # before the uninstall
        recorded = lockfile.history_read(snap_id)["skills"]["commit-messages"]
        readme = src / "README.md"
        readme.write_text(readme.read_text(encoding="utf-8") + "# v4\n",
                          encoding="utf-8")
        subprocess.run(["git", "-C", str(src), "commit", "-aqm", "v4 readme"],
                       check=True, capture_output=True)
        boost("update")

        r = boost("replay", "rollback", snap_id, "-y")
        row = lockfile.get_skill("commit-messages")
        assert row["commit"] != recorded["commit"]
        assert row["sha256"] == recorded["sha256"]
        assert "differs" not in r.out
        assert "rollback to %s complete" % snap_id in r.out
        assert "already at this snapshot — nothing to do" in boost(
            "replay", "rollback", snap_id).out
        assert "current state matches this snapshot" in boost(
            "replay", "show", snap_id).out

    def test_rollback_reapplies_a_released_pin_json(self, boost, tapped,
                                                    tick_clock):
        boost("install", "brainstorming")
        boost("pin", "brainstorming")
        boost("install", "tdd-workflow")
        snap_id = lockfile.history_list()[-1]["id"]   # pinned, no tdd
        boost("unpin", "brainstorming")
        r = json.loads(boost("replay", "rollback", snap_id, "--json").out)
        assert r == {"id": snap_id, "uninstalled": ["tdd-workflow"],
                     "restored": [], "unrestorable": [], "version_diffs": [],
                     "not_rolled_back": [],
                     "holds_restored": ["brainstorming"]}
        assert lockfile.get_skill("brainstorming")["pinned"] is True

    def test_a_same_version_content_change_is_not_reported_as_matching(
            self, boost, fixture_tap_src, tmp_path, tick_clock):
        src = tmp_path / "rp-content"
        shutil.copytree(fixture_tap_src, src)
        boost("tap", src)
        boost("install", "brainstorming")
        boost("install", "tdd-workflow")
        md = src / "skills" / "tdd-workflow" / "SKILL.md"
        md.write_text(md.read_text(encoding="utf-8")
                      + "\n- Run the whole suite twice.\n", encoding="utf-8")
        subprocess.run(["git", "-c", "user.email=t@t.test", "-c",
                        "user.name=t", "commit", "-qam", "body"],
                       cwd=str(src), check=True, capture_output=True)
        before = lockfile.get_skill("tdd-workflow")
        boost("update")
        after = lockfile.get_skill("tdd-workflow")
        assert after["version"] == before["version"]
        assert after["commit"] != before["commit"]
        snap_id = lockfile.history_list()[-1]["id"]   # before the update
        line = ("~ tdd-workflow  commit %s → %s · sha256 %s → %s"
                % (before["commit"][:12], after["commit"][:12],
                   before["sha256"][:12], after["sha256"][:12]))
        r = boost("replay", "show", snap_id)
        assert line in r.out and "matches" not in r.out
        for _ in range(2):   # nothing a rerun does can change it
            r = boost("replay", "rollback", snap_id, expect=1)
            flat = " ".join(r.out.split()) + " " + " ".join(r.err.split())
            assert "tdd-workflow differs from the snapshot: commit" in flat
            assert ("finished with 1 skill still differing from the "
                    "snapshot: tdd-workflow") in flat
            assert "complete" not in flat and "nothing to do" not in flat
        r = json.loads(boost("replay", "rollback", snap_id, "--json",
                             expect=1).out)
        assert r["version_diffs"] == [{
            "skill": "tdd-workflow", "snapshot": before["version"],
            "current": after["version"], "fields": ["commit", "sha256"]}]
        assert r["restored"] == [] and r["uninstalled"] == []

    def test_rollback_refuses_to_delete_local_edits(self, boost, tapped,
                                                    tick_clock):
        # Regression: an edited skill installed since the snapshot was
        # uninstalled for good, and rolling forward brought the tap's copy.
        boost("install", "brainstorming")
        boost("install", "commit-messages")
        snap_id = lockfile.history_list()[-1]["id"]   # {brainstorming}
        md = paths.store_dir() / "commit-messages" / "SKILL.md"
        md.write_text(md.read_text(encoding="utf-8") + "MY LOCAL EDIT\n",
                      encoding="utf-8")
        r = boost("replay", "rollback", snap_id, expect=1)
        flat = " ".join((r.out + r.err).split())
        assert ("not rolled back: it would uninstall commit-messages, which "
                "has local edits nothing else holds — copy it aside, or "
                "`boost replay rollback %s --discard-edits` deletes them"
                % snap_id) in flat
        assert "MY LOCAL EDIT" in md.read_text(encoding="utf-8")
        assert "commit-messages" in lockfile.installed()
        assert json.loads(boost("replay", "rollback", snap_id, "--json",
                                expect=1).out) == {
            "id": snap_id, "refused": "local-edits",
            "edited": ["commit-messages"]}
        assert "MY LOCAL EDIT" in md.read_text(encoding="utf-8")
        r = boost("replay", "rollback", snap_id, "--discard-edits")
        assert "uninstalled commit-messages" in r.out
        assert "rollback to %s complete" % snap_id in r.out
        assert not md.exists()

    def test_snapshot_restore_can_itself_be_rolled_back(self, boost, tapped,
                                                        tick_clock):
        # Regression: the restore swapped the lock in with no history entry
        # for the state it replaced, and stamped with the archive's old
        # `updated` — so replay could not undo it, and ids collided.
        import re
        boost("install", "brainstorming")
        boost("install", "commit-messages")
        r = boost("snapshot", "save", "before-x")
        snap = re.search(r"saved (snap-[\w-]+)", r.out).group(1)
        boost("uninstall", "commit-messages")
        boost("install", "cowboy-coding")
        before = {h["id"] for h in lockfile.history_list()}
        boost("snapshot", "restore", snap, "-y")
        assert sorted(lockfile.installed()) == ["brainstorming",
                                                 "commit-messages"]
        history = lockfile.history_list()
        kept = [h for h in history if h["id"] not in before
                and "cowboy-coding" in lockfile.history_read(h["id"])["skills"]]
        assert len(kept) == 1
        # Chronological: nothing written before the restore sorts after it.
        assert [h["updated"] for h in history] == sorted(
            h["updated"] for h in history)
        assert lockfile.read()["updated"] > kept[0]["updated"]
        r = boost("replay", "rollback", kept[0]["id"])
        assert "rollback to %s complete" % kept[0]["id"] in r.out
        assert sorted(lockfile.installed()) == ["brainstorming",
                                                 "cowboy-coding"]


# A CI runner has no git identity, so a bare `git commit` exits 128 there.
_GIT_ID = ["-c", "user.name=boost-test", "-c", "user.email=test@boost.test"]


def _big_tap(root, n=60):
    """A local tap of ``n`` skills, big-1..big-n, in one commit."""
    for i in range(1, n + 1):
        d = root / "skills" / ("big-%d" % i)
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            "---\nname: big-%d\ndescription: big skill %d\nversion: 1.0.0\n"
            "---\n\n# Big %d\n" % (i, i, i), encoding="utf-8")
    for argv in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "init"]):
        subprocess.run(["git", "-C", str(root), *_GIT_ID, *argv], check=True,
                       capture_output=True)
    return root


def _history_holding(lock_bytes: bytes) -> list[str]:
    """The ids of history entries that are byte copies of ``lock_bytes``."""
    return [h["id"] for h in lockfile.history_list()
            if (paths.lock_history_dir() / ("lock-%s.json" % h["id"]))
            .read_bytes() == lock_bytes]


class TestHistoryOutlivesABigCommand:
    """A command writes the lock once per item, and history keeps 50: one
    install of a 60-skill tap used to evict every entry from before it, so
    `replay rollback` could no longer undo the command it had just run."""

    def _install_sixty(self, boost, tmp_path):
        boost("install", "brainstorming", "tdd-workflow", "commit-messages")
        src = _big_tap(tmp_path / "bigtap")
        boost("tap", src)
        before = paths.lockfile_path().read_bytes()
        rows = lockfile.installed()
        boost("install", "bigtap", "-y")
        assert len(lockfile.installed()) == 63
        return src, before, rows

    def test_rollback_undoes_an_install_of_sixty(
            self, boost, tapped, tick_clock, tmp_path):
        _src, before, rows = self._install_sixty(boost, tmp_path)
        listed = json.loads(boost("replay", "list", "--json").out)
        assert len(listed) == lockfile.HISTORY_KEEP
        pre = _history_holding(before)
        assert len(pre) == 1
        assert {"id": pre[0], "count": 3}.items() <= next(
            h for h in listed if h["id"] == pre[0]).items()

        r = boost("replay", "rollback", pre[0], "-y")
        assert "uninstall 60, install 0" in r.out
        assert "rollback to %s complete" % pre[0] in r.out
        assert lockfile.installed() == rows

    def test_an_update_of_sixty_keeps_the_lock_from_before_it(
            self, boost, tapped, tick_clock, tmp_path):
        src, _before, _rows = self._install_sixty(boost, tmp_path)
        for i in range(1, 61):
            md = src / "skills" / ("big-%d" % i) / "SKILL.md"
            md.write_text(md.read_text(encoding="utf-8") + "\nMore.\n",
                          encoding="utf-8")
        subprocess.run(["git", "-C", str(src), *_GIT_ID, "commit", "-qam", "v2"],
                       check=True, capture_output=True)
        before = paths.lockfile_path().read_bytes()
        assert "refreshed" in boost("update", "-y").out
        pre = _history_holding(before)
        assert len(pre) == 1
        listed = json.loads(boost("replay", "list", "--json").out)
        assert len(listed) == lockfile.HISTORY_KEEP
        assert pre[0] in [h["id"] for h in listed]


# ---------------------------------------------------------------- who

class TestWho:
    def test_user_aggregate_row(self, boost, installed):
        r = boost("who")
        row = next(l for l in r.out.splitlines() if l.startswith(USER))
        cols = row.split()
        assert cols[0] == USER
        assert cols[1] == "2"   # events: tap + install
        assert cols[2] == "1"   # distinct skills — tap isn't expertise
        assert cols[3] == "1"   # installs
        assert "USER" in r.out and "LAST ACTIVE" in r.out
        assert "based on the local journal" in r.out

    def test_an_update_is_not_counted_as_an_install(self, boost, installed):
        # `boost update`/`reinstall` journal "install" with via=update/
        # reinstall; INSTALLS must count what `boost trending` counts.
        journal.log("install", "brainstorming", via="update")
        journal.log("install", "brainstorming", via="reinstall")
        r = boost("who")
        cols = next(l for l in r.out.splitlines()
                    if l.startswith(USER)).split()
        assert cols[1] == "4"   # every event is still an event
        assert cols[3] == "1"   # but only one put the skill here
        assert json.loads(boost("who", "--json").out)[USER]["installs"] == 1

    def test_a_real_update_counts_one_install(
            self, boost, fixture_tap_src, tmp_path):
        import subprocess
        tap_dir = tmp_path / "who-tap"
        shutil.copytree(fixture_tap_src, tap_dir)
        boost("tap", tap_dir)
        boost("install", "brainstorming")
        md = tap_dir / "skills" / "brainstorming" / "SKILL.md"
        md.write_text(md.read_text(encoding="utf-8").replace("1.4.0", "1.5.0"),
                      encoding="utf-8")
        subprocess.run(["git", "-c", "user.email=t@t.test", "-c", "user.name=t",
                        "commit", "-qam", "bump"], cwd=str(tap_dir),
                       check=True, capture_output=True)
        assert "upgraded brainstorming" in boost("update").out
        assert json.loads(boost("who", "--json").out)[USER]["installs"] == 1

    def test_aggregate_json(self, boost, installed):
        r = boost("who", "--json")
        data = json.loads(r.out)
        assert set(data) == {USER}
        assert data[USER]["events"] == 2
        assert data[USER]["installs"] == 1
        # tap isn't an expertise action, so its subject isn't a "skill"
        assert data[USER]["skills"] == ["brainstorming"]
        assert data[USER]["last_active"]

    def test_aggregate_skills_excludes_cohort_and_reindex_subjects(
            self, boost, installed):
        # Repro from the audit: a cohort name and a reindex summary are
        # journal subjects but not skills, and must not inflate SKILLS.
        boost("cohort", "create", "pilot", "--skills", "brainstorming",
              "--percent", "100")
        journal.log("reindex", "10152 passages")
        r = boost("who", "--json")
        data = json.loads(r.out)
        assert data[USER]["skills"] == ["brainstorming"]
        assert data[USER]["events"] == 4   # tap + install + cohort + reindex
        row = next(l for l in boost("who").out.splitlines()
                   if l.startswith(USER))
        assert row.split()[2] == "1"       # SKILLS column agrees

    def test_per_skill_view(self, boost, installed):
        r = boost("who", "brainstorming")
        assert "brainstorming" in r.out
        assert "v1.4.0 from fixture-tap" in r.out
        assert "install" in r.out
        r = boost("who", "brainstorming", "--json")
        data = json.loads(r.out)
        assert data["skill"] == "brainstorming"
        assert data["installed"] is True
        assert data["events"][0]["action"] == "install"

    def test_reports_an_installed_rule_with_kind(self, boost, tapped):
        # `boost list` shows the rule; who answering "installed: false" for
        # the same name would read as data loss.
        _seed_rule("house-style")
        journal.log("install", "house-style", tap="rule-tap", version="1.0.0")
        r = boost("who", "house-style")
        assert "v1.0.0 from rule-tap (rule)" in r.out
        r = boost("who", "house-style", "--json")
        data = json.loads(r.out)
        assert data["installed"] is True
        assert data["kind"] == "rule"

    def test_per_skill_falls_back_to_all_events(self, boost, tapped):
        # only a "tap" event exists for this subject — not an expertise action
        r = boost("who", "fixture-tap")
        assert "tap" in r.out
        assert USER in r.out

    def test_unknown_skill_with_no_close_match(self, boost, installed):
        # The bug: an unknown skill used to print the identical generic
        # "no journal activity yet" line a truly empty journal gets.
        r = boost("who", "nosuchskill-zzz")
        flat = " ".join(r.out.split())
        assert "'nosuchskill-zzz' is not installed" in flat
        assert "2 events in the journal, none for it" in flat
        assert "did you mean" not in flat
        assert "no journal activity yet" not in flat

    def test_unknown_skill_with_a_close_match_suggests_it(self, boost, installed):
        r = boost("who", "brainstormin")
        assert "did you mean 'brainstorming'?" in " ".join(r.out.split())

    def test_installed_skill_with_no_history_names_the_event_count(
            self, boost, tapped):
        # `tapped` already logged one "tap" event for fixture-tap; seeding the
        # rule directly into the lock (no journal.log("install", ...)) means
        # house-style itself has no history, but the journal as a whole isn't
        # empty — the message must count the whole journal, not claim zero.
        _seed_rule("house-style")
        r = boost("who", "house-style")
        flat = " ".join(r.out.split())
        assert "installed but has no journal activity" in flat
        assert "1 event in the journal" in flat

    def test_installed_skill_with_no_history_counts_the_whole_journal(
            self, boost, installed):
        _seed_rule("house-style")
        r = boost("who", "house-style")
        flat = " ".join(r.out.split())
        assert "installed but has no journal activity" in flat
        assert "2 events in the journal" in flat

    def test_empty_journal(self, boost, sandbox):
        r = boost("who")
        assert "no journal activity yet" in r.out

    def test_empty_journal_json(self, boost, sandbox):
        # Verified live: this used to print the human empty-state prose even
        # under --json, unlike `pulse --json` which answers `[]`.
        assert json.loads(boost("who", "--json").out) == {}

    def test_empty_journal_per_skill_json(self, boost, sandbox):
        r = json.loads(boost("who", "ghost-skill", "--json").out)
        assert r == {"skill": "ghost-skill", "installed": False,
                     "kind": None, "scope": None, "events": []}

    def test_empty_journal_fits_a_narrow_pane(self, boost, sandbox,
                                              monkeypatch):
        # 89 columns unwrapped — the widest of this audit's empty-state finds.
        monkeypatch.setenv("COLUMNS", "60")
        r = boost("who")
        for ln in r.out.split("\n"):
            assert len(ln) <= 60, ln


# ------------------------------------------------- unusable team state files

_UNUSABLE = [
    pytest.param(b"[]", "expected a JSON object, found list", id="list"),
    pytest.param(b'{"a": "\xff\xfe"}', "not valid UTF-8", id="non-utf8"),
    pytest.param(b'{"a": 1,}', "invalid JSON", id="garbage"),
]


class TestUnusableTeamState:
    """Each reader refuses with rc 1 naming the file; each writer quarantines.

    These used to be rc 70 (AttributeError / UnicodeDecodeError / TypeError),
    and `cohort create` silently wrote one cohort over all of them.
    """

    @pytest.mark.parametrize("raw, why", [*_UNUSABLE,
        pytest.param(b'{"skills": {"a": "b"}}',
                     "'skills' entry 'a' is a str, not an object",
                     id="non-object-record")])
    @pytest.mark.parametrize("action", ["show", "diff", "use"])
    def test_profile_readers_refuse_cleanly(self, boost, sandbox, action,
                                            raw, why):
        paths.ensure_dirs()
        p = paths.profiles_dir() / "p1.json"
        p.write_bytes(raw)
        r = boost("profile", action, "p1", expect=1)
        assert r.err.startswith("Error: profile p1 is unreadable: %s: " % p)
        assert why in r.err
        assert "boost profile save p1" in r.err
        assert p.read_bytes() == raw

    @pytest.mark.parametrize("raw, why", [*_UNUSABLE,
        pytest.param(b'{"skills": 3}', "'skills' is a int, not an object",
                     id="non-object-skills")])
    def test_profile_save_replaces_and_keeps_the_bad_bytes(
            self, boost, installed, raw, why):
        paths.ensure_dirs()
        p = paths.profiles_dir() / "p1.json"
        p.write_bytes(raw)
        assert "unreadable" in boost("profile", "list").out
        r = boost("profile", "save", "p1")
        assert "saved profile p1 (1 skill)" in r.out
        assert "was corrupt and has been moved to" in r.err
        assert p.with_name("p1.json.corrupt").read_bytes() == raw
        assert list(json.loads(p.read_text(encoding="utf-8"))["skills"]) == [
            "brainstorming"]

    def test_profile_save_json_over_a_corrupt_profile_is_not_an_update(
            self, boost, installed):
        paths.ensure_dirs()
        (paths.profiles_dir() / "p1.json").write_bytes(b"[]")
        r = boost("profile", "save", "p1", "--json")
        data = json.loads(r.out)
        assert data["updated"] is False
        assert data["was_skills"] is None

    @pytest.mark.parametrize("raw, why", [*_UNUSABLE,
        pytest.param(b'{"c1": "x"}', "cohort 'c1' is a str, not an object",
                     id="non-object-cohort"),
        pytest.param(b'{"c1": {"skills": ["a"]}}',
                     "cohort 'c1' has no integer percent", id="no-percent")])
    @pytest.mark.parametrize("argv", [["list"], ["status"], ["apply"],
                                      ["delete", "c1"]])
    def test_cohort_readers_refuse_cleanly(self, boost, sandbox, argv, raw,
                                           why):
        paths.ensure_dirs()
        p = paths.state_dir() / "cohorts.json"
        p.write_bytes(raw)
        r = boost("cohort", *argv, expect=1)
        assert r.err.startswith("Error: cohorts are unreadable: %s: " % p)
        assert why in r.err
        assert p.read_bytes() == raw

    @pytest.mark.parametrize("raw, why", _UNUSABLE)
    def test_cohort_create_quarantines_instead_of_overwriting(
            self, boost, tapped, raw, why):
        paths.ensure_dirs()
        p = paths.state_dir() / "cohorts.json"
        p.write_bytes(raw)
        r = boost("cohort", "create", "c3", "--skills", "brainstorming")
        assert "created cohort c3" in r.out
        assert ("~/.boost/state/cohorts.json was corrupt and has been moved "
                "to ~/.boost/state/cohorts.json.corrupt before writing the "
                "new file") in r.err
        assert p.with_name("cohorts.json.corrupt").read_bytes() == raw
        assert list(json.loads(p.read_text(encoding="utf-8"))) == ["c3"]

    def test_cohort_create_over_a_good_file_keeps_the_rest(self, boost, tapped):
        boost("cohort", "create", "c1", "--skills", "brainstorming")
        r = boost("cohort", "create", "c2", "--skills", "brainstorming")
        assert "corrupt" not in r.err
        assert not (paths.state_dir() / "cohorts.json.corrupt").exists()
        assert sorted(json.loads((paths.state_dir() / "cohorts.json")
                                 .read_text(encoding="utf-8"))) == ["c1", "c2"]

    @pytest.mark.parametrize("snap", [{"version": 3, "skills": {"a": "b"}},
                                      {"version": 3, "skills": "x"}])
    @pytest.mark.parametrize("action", ["show", "rollback"])
    def test_replay_refuses_a_malformed_entry_before_acting(
            self, boost, installed, action, snap):
        paths.ensure_dirs()
        h = paths.lock_history_dir() / "lock-20200101T000000Z.json"
        h.write_text(json.dumps(snap), encoding="utf-8")
        before = paths.lockfile_path().read_bytes()
        r = boost("replay", action, "20200101T000000Z", expect=1)
        assert r.err.startswith(
            "Error: lock history entry 20200101T000000Z is unreadable: %s: "
            % h)
        assert paths.lockfile_path().read_bytes() == before


# ------------------------------------------- -y on every confirming action

class TestYesFlag:
    """The decline hint says "pass -y"; each of these used to reject it rc 2."""

    @pytest.fixture()
    def no_answer(self, monkeypatch):
        # No env bypass, and a non-tty stdin: confirm() alone would decline.
        monkeypatch.delenv("BOOST_ASSUME_YES")
        monkeypatch.setattr("sys.stdin", io.StringIO(""))

    @pytest.mark.parametrize("flag", ["-y", "--yes"])
    def test_cohort_delete(self, boost, tapped, no_answer, flag):
        boost("cohort", "create", "c1", "--skills", "brainstorming")
        r = boost("cohort", "delete", "c1", expect=1)
        assert "pass -y" in r.out + r.err
        r = boost("cohort", "delete", "c1", flag)
        assert "deleted cohort c1" in r.out
        assert "pass -y" not in r.out + r.err

    @pytest.mark.parametrize("flag", ["-y", "--yes"])
    def test_profile_delete(self, boost, installed, no_answer, flag):
        boost("profile", "save", "p1")
        boost("profile", "delete", "p1", expect=1)
        r = boost("profile", "delete", "p1", flag)
        assert "deleted profile p1" in r.out
        assert not (paths.profiles_dir() / "p1.json").exists()

    def test_profile_use_prune(self, boost, tapped, no_answer):
        boost("install", "brainstorming")
        boost("profile", "save", "solo")
        boost("install", "cowboy-coding")
        r = boost("profile", "use", "solo", "--prune", "-y")
        assert "uninstalled cowboy-coding" in r.out
        assert not (paths.store_dir() / "cowboy-coding").exists()

    def test_replay_rollback(self, boost, tapped, tick_clock, no_answer):
        _history_ops(boost)
        snap_id = lockfile.history_list()[1]["id"]
        boost("replay", "rollback", snap_id, expect=1)
        r = boost("replay", "rollback", snap_id, "-y")
        assert "rollback to %s complete" % snap_id in r.out
        assert "cowboy-coding" not in json.loads(
            paths.lockfile_path().read_text(encoding="utf-8"))["skills"]
