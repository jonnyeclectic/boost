# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""The gate commands over a lock file that is missing or corrupt.

`lockfile.read()` hands every reader an empty skeleton when the lock is
missing or unparseable, so `test`, `audit`, `attest`, `lint` and `policy
check` iterated zero entries and answered rc 0 / "ok" over a store with real
skills in it, and `health` called that machine healthy. `verify` and `drift`
already refused it through `_require_lock_integrity()`; these are the same
rule applied to the rest of the gates.

Three states, pinned for each command:

* **fresh HOME** — no lock file, empty store: nothing installed, and that is
  the truth, so every gate still exits 0;
* **missing lock over a populated store** — the record vanished, the skills
  did not: rc 1 with the remedy;
* **corrupt lock** — rc 1 with the remedy, store populated or not.

The whole of stdout is parsed in `--json` mode, so a broken state must still
leave exactly one document there.
"""
from __future__ import annotations

import json

import pytest

from boost_cli.core import paths

MISSING = {"error": "lock file missing — the store has skills but nothing "
                    "is recorded",
           "hint": "run `boost sync`"}
# No history in these sandboxes, so the remedy is the rebuild, not `replay`
# (lockfile.remedy); the corrupt wording carries its remedy in `error`.
CORRUPT = {"error": "lock file is corrupt — rebuild it from the store with "
                    "`boost sync --rebuild-lock`",
           "hint": None}

# Every installed-items path of every gate, `--json` form.
GATES = [
    ("test", "--json"),
    ("audit", "--json"),
    ("audit", "--skills", "--json"),
    ("attest", "--json"),
    ("attest", "--verify", "--json"),
    ("lint", "--json"),
    ("policy", "check", "--json"),
]


def _ids(argv):
    return " ".join(a for a in argv if a != "--json")


def _corrupt_lock():
    lock = paths.lockfile_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text('{"version": 3, "skills": {', encoding="utf-8")


def _flat(text: str) -> str:
    """Stderr is wrapped to the pane; compare it as one line."""
    return " ".join(text.split())


class TestFreshHomeStaysGreen:
    @pytest.mark.parametrize("argv", GATES, ids=_ids)
    def test_no_lock_and_an_empty_store_exit_zero(self, boost, sandbox, argv):
        assert not paths.lockfile_path().exists()
        r = boost(*argv)
        doc = json.loads(r.out)
        assert "error" not in doc

    def test_health_is_healthy_and_says_the_lock_is_fine(self, boost, sandbox):
        doc = json.loads(boost("health", "--json").out)
        assert doc["ok"] is True
        assert doc["status"] == "healthy"
        assert doc["lock"] == {"ok": True, "error": None, "hint": None}

    def test_health_over_a_good_lock_reports_it_fine(self, boost, installed):
        doc = json.loads(boost("health", "--json").out)
        assert doc["ok"] is True
        assert doc["lock"] == {"ok": True, "error": None, "hint": None}


class TestMissingLockOverPopulatedStore:
    @pytest.mark.parametrize("argv", GATES, ids=_ids)
    def test_json_fails_with_one_error_document(self, boost, installed, argv):
        paths.lockfile_path().unlink()
        r = boost(*argv, expect=1)
        assert json.loads(r.out) == MISSING

    @pytest.mark.parametrize("argv", GATES, ids=_ids)
    def test_prose_names_the_fault_and_the_remedy(self, boost, installed,
                                                  argv):
        paths.lockfile_path().unlink()
        r = boost(*(a for a in argv if a != "--json"), expect=1)
        err = _flat(r.err)
        assert "Error: %s" % MISSING["error"] in err
        assert "hint: run `boost sync`" in err
        assert "no skills installed" not in r.out

    def test_a_named_lint_reports_the_lock_not_not_installed(self, boost,
                                                             installed):
        paths.lockfile_path().unlink()
        r = boost("lint", "brainstorming", "--json", expect=1)
        assert json.loads(r.out) == MISSING

    def test_health_needs_attention_and_names_the_lock(self, boost,
                                                       installed):
        paths.lockfile_path().unlink()
        r = boost("health", "--json")   # a dashboard: rc stays 0
        doc = json.loads(r.out)
        assert doc["ok"] is False
        assert doc["status"] == "needs attention"
        assert doc["lock"] == {"ok": False, **MISSING}

    def test_health_prose_says_needs_attention(self, boost, installed):
        paths.lockfile_path().unlink()
        r = boost("health")
        assert "● needs attention (run boost doctor)" in r.out
        assert "● healthy" not in r.out


class TestCorruptLock:
    @pytest.mark.parametrize("argv", GATES, ids=_ids)
    def test_json_fails_over_a_populated_store(self, boost, installed, argv):
        _corrupt_lock()
        r = boost(*argv, expect=1)
        assert json.loads(r.out) == CORRUPT

    @pytest.mark.parametrize("argv", GATES, ids=_ids)
    def test_json_fails_over_an_empty_store(self, boost, sandbox, argv):
        # The one state that separates the corrupt branch from the missing
        # one: an empty store excuses a missing lock, never a corrupt one.
        _corrupt_lock()
        r = boost(*argv, expect=1)
        assert json.loads(r.out) == CORRUPT

    @pytest.mark.parametrize("argv", GATES, ids=_ids)
    def test_prose_names_the_fault_and_the_remedy(self, boost, installed,
                                                  argv):
        _corrupt_lock()
        r = boost(*(a for a in argv if a != "--json"), expect=1)
        assert "Error: %s" % CORRUPT["error"] in _flat(r.err)

    def test_health_needs_attention_and_names_the_lock(self, boost,
                                                       installed):
        _corrupt_lock()
        doc = json.loads(boost("health", "--json").out)
        assert doc["ok"] is False
        assert doc["status"] == "needs attention"
        assert doc["lock"] == {"ok": False, **CORRUPT}

    def test_health_over_an_empty_store_needs_attention(self, boost, sandbox):
        _corrupt_lock()
        doc = json.loads(boost("health", "--json").out)
        assert doc["ok"] is False
        assert doc["lock"] == {"ok": False, **CORRUPT}


class TestPathsThatNeverReadTheLock:
    """The guard sits on the installed-items path only: a lint of a tap or a
    directory, and the policy subcommands that do not walk the lock, keep
    working over a corrupt one."""

    def test_lint_of_a_directory(self, boost, installed):
        _corrupt_lock()
        sdir = paths.store_dir() / "brainstorming"
        doc = json.loads(boost("lint", str(sdir), "--json").out)
        assert [s["name"] for s in doc["skills"]] == ["brainstorming"]

    def test_lint_of_a_tap(self, boost, installed):
        _corrupt_lock()
        doc = json.loads(boost("lint", "--tap", "fixture-tap", "--json").out)
        assert doc["skills"]

    def test_policy_list(self, boost, installed):
        _corrupt_lock()
        assert "min_quality_score" in json.loads(
            boost("policy", "list", "--json").out)
