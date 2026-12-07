# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Functional: a workflow an agent declined is named after the install too.

Install withholds a Gemini subagent the repair cannot make loadable and says
so once, then records the agent and the reason in the lock's ``declined``.
Nothing read that record afterwards: `boost doctor` called the workflow
"fully materialized for every agent boost writes", and `boost info` listed
the agents it was written for with no word about the one it was not.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from boost_cli.core import config

DECLINED = "Context7-Expert"
FINE = "reviewer"
EMPTY = "empty-grant"
# github/awesome-copilot's agents/context7.agent.md, trimmed to its shape.
CONTEXT7 = ("---\nname: Context7-Expert\n"
            "description: Expert in latest library versions using Context7.\n"
            "argument-hint: Ask about a library\n"
            "tools: ['read', 'search', 'web', 'context7/*', "
            "'agent/runSubagent']\n"
            "mcp-servers:\n  context7:\n    type: http\n"
            "---\n\nBody.\n")
WHY = ("grants `read`, `search`, `web`, `context7/*`, `agent/runSubagent`, "
       "which Gemini has no tool for")
NOTE = ("workflow Context7-Expert not written for gemini: Context7-Expert %s "
        "— fix it in the tap, then `boost reinstall Context7-Expert`" % WHY)


@pytest.fixture()
def wftap(boost, fixture_tap_src, tmp_path):
    """A tap holding two subagents Gemini declines and one it loads."""
    tap = tmp_path / "wftap"
    shutil.copytree(fixture_tap_src, tap)
    (tap / "agents").mkdir()
    (tap / "agents" / "context7.agent.md").write_text(CONTEXT7,
                                                      encoding="utf-8")
    (tap / "agents" / ("%s.md" % EMPTY)).write_text(
        "---\nname: %s\ndescription: d\ncolor: red\ntools: NULL\n---\n\nB.\n"
        % EMPTY, encoding="utf-8")
    (tap / "agents" / ("%s.md" % FINE)).write_text(
        "---\nname: %s\ndescription: reviews\ntools: Read, Grep\n---\n\n"
        "Review.\n" % FINE, encoding="utf-8")
    subprocess.run(["git", "-C", str(tap), "add", "-A"],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tap), "commit", "-qm", "agents"],
                   check=True, capture_output=True)
    boost("tap", tap)
    return boost


def _flat(text):
    return " ".join(text.split())


def _doctor(boost):
    """``(exit code, issue count, flattened prose)`` of one `boost doctor`."""
    doc = boost("doctor", "--json", expect=None)
    issues = json.loads(doc.out)["issues"]
    prose = boost("doctor", expect=doc.rc)
    return doc.rc, issues, _flat(prose.out)


def test_install_records_the_reason_doctor_and_info_read(wftap):
    out = _flat(wftap("install", DECLINED).out)
    assert ("not written for gemini: Context7-Expert %s — fix it in the tap, "
            "then `boost reinstall Context7-Expert`" % WHY) in out


def test_doctor_names_it_and_does_not_count_it_materialized(wftap):
    wftap("install", FINE)
    rc, issues, before = _doctor(wftap)
    assert "0 rules and 1 workflow fully materialized" in before
    wftap("install", DECLINED)
    rc_after, issues_after, out = _doctor(wftap)
    assert NOTE in out
    # Two installed, one of them not written for an agent boost writes.
    assert "0 rules and 1 workflow fully materialized" in out
    assert "2 workflows fully materialized" not in out
    # A note: the file is the tap's, and no boost command can clear it.
    assert (rc_after, issues_after) == (rc, issues)


def test_doctor_json_carries_the_note_uncounted(wftap):
    wftap("install", DECLINED)
    doc = json.loads(wftap("doctor", "--json", expect=None).out)
    notes = [c for c in doc["checks"] if c["message"] == NOTE]
    assert [c["status"] for c in notes] == ["info"]


def test_an_agent_disabled_since_is_not_named(wftap):
    wftap("install", FINE)
    wftap("install", DECLINED)
    assert NOTE in _doctor(wftap)[2]
    cfg = config.load()
    cfg["agents"]["gemini"]["enabled"] = False
    config.save(cfg)
    _rc, _issues, out = _doctor(wftap)
    assert "not written for gemini" not in out
    assert "0 rules and 2 workflows fully materialized" in out
    assert " declined " not in _flat(wftap("info", DECLINED).out)


def test_an_agent_the_install_leaves_out_is_not_named(wftap):
    wftap("install", FINE)
    wftap("install", DECLINED)
    wftap("install", DECLINED, "--force", "--agent", "claude-code",
          "--agent", "cursor")
    # `boost reinstall` replays the narrowing and never tries gemini, so the
    # remedy the note would name cannot clear it.
    wftap("reinstall", DECLINED)
    _rc, _issues, out = _doctor(wftap)
    assert "not written for gemini" not in out
    assert "0 rules and 2 workflows fully materialized" in out
    assert " declined " not in _flat(wftap("info", DECLINED).out)
    assert json.loads(wftap("info", DECLINED, "--json").out)["declined"] == []


def test_an_empty_grant_is_named_on_every_surface(wftap):
    # `tools: NULL` read as one entry: "grants `NULL`, which Gemini has no
    # tool for", in install, doctor and info alike.
    empty = "has an empty `tools`, which Gemini reads as null"
    out = _flat(wftap("install", EMPTY).out)
    assert "not written for gemini: %s %s" % (EMPTY, empty) in out
    assert ("workflow %s not written for gemini: %s %s"
            % (EMPTY, EMPTY, empty)) in _doctor(wftap)[2]
    assert "declined gemini — %s" % empty in _flat(wftap("info", EMPTY).out)


def test_a_quarantined_workflow_gets_no_reinstall_advice(wftap):
    wftap("install", DECLINED)
    assert NOTE in _doctor(wftap)[2]
    wftap("quarantine", DECLINED)
    _rc, _issues, out = _doctor(wftap)
    assert "not written for gemini" not in out


def test_info_names_the_declined_agent_and_its_reason(wftap):
    wftap("install", FINE)
    wftap("install", DECLINED)
    out = _flat(wftap("info", DECLINED).out)
    assert "materialized claude-code, cursor" in out
    assert "declined gemini — %s" % WHY in out
    doc = json.loads(wftap("info", DECLINED, "--json").out)
    assert doc["declined"] == [{"agent": "gemini", "slot": "agents",
                                "reason": WHY}]
    fine = _flat(wftap("info", FINE).out)
    assert "materialized claude-code, cursor, gemini" in fine
    assert " declined " not in fine
    assert json.loads(wftap("info", FINE, "--json").out)["declined"] == []
