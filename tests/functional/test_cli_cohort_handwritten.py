# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost cohort create` over a hand-written cohort that has no `created`.

`cohort.shape_error` requires only `skills` and `percent`, and `list`/`status`
read `created` with `.get`, so a team-authored `cohorts.json` carrying just
those two fields lists and applies — and `create NAME` over it crashed with a
KeyError (exit 70 and a crash report), so it could never be updated.
"""
from __future__ import annotations

import json

import pytest

from boost_cli.core import paths

HANDWRITTEN = {"pilot": {"skills": ["brainstorming"], "percent": 50}}
NOW = "2026-12-22T00:00:00Z"


@pytest.fixture()
def handwritten(tapped, monkeypatch):
    p = paths.state_dir() / "cohorts.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(HANDWRITTEN), encoding="utf-8")
    monkeypatch.setattr("boost_cli.core.util.now_iso", lambda: NOW)
    return p


def _saved(p):
    return json.loads(p.read_text(encoding="utf-8"))


def test_listing_it_already_works(boost, handwritten):
    rows = json.loads(boost("cohort", "list", "--json").out)
    assert [(r["name"], r["created"]) for r in rows] == [("pilot", "")]


def test_create_updates_it_and_stamps_created(boost, handwritten):
    r = boost("cohort", "create", "pilot", "--skills", "tdd-workflow")
    assert "updated cohort pilot (was 50% / 1 skill)" in r.out
    assert "now 100% rollout, 1 skill" in r.out
    assert "unexpected error" not in r.err
    spec = _saved(handwritten)["pilot"]
    assert spec["skills"] == ["tdd-workflow"]
    assert spec["percent"] == 100
    assert spec["created"] == NOW


def test_create_json_reports_an_update(boost, handwritten):
    r = boost("cohort", "create", "pilot", "--skills", "tdd-workflow",
              "--percent", "50", "--json")
    data = json.loads(r.out)
    assert data["updated"] is True
    assert data["skills"] == ["tdd-workflow"]
    assert _saved(handwritten)["pilot"]["created"] == NOW


def test_a_handwritten_created_is_kept(boost, handwritten):
    handwritten.write_text(json.dumps({"pilot": dict(
        HANDWRITTEN["pilot"], created="2020-01-01T00:00:00Z")}),
        encoding="utf-8")
    boost("cohort", "create", "pilot", "--skills", "tdd-workflow")
    assert _saved(handwritten)["pilot"]["created"] == "2020-01-01T00:00:00Z"
