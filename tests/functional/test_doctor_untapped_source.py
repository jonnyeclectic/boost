# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost doctor` reports what `boost health` sent the user there for.

With an installed item's tap untapped, `health` said "needs attention (run
boost doctor)" -- drift's ``source-missing`` -- and `doctor` said "● healthy",
or, with no tap left at all, "ready to set up", exit 0 either way: the user
was sent in a circle and given no fix. Only `boost drift` named the state.
"""
from __future__ import annotations

import json
import shutil

import pytest


@pytest.fixture()
def untapped(boost, tapped, tmp_path):
    """brainstorming + tdd-workflow from fixture-tap, which is then untapped
    while a second tap stays configured."""
    boost("install", "brainstorming")
    boost("install", "tdd-workflow")
    other = tmp_path / "fixture-two"
    shutil.copytree(tapped, other, symlinks=True)
    boost("tap", other)
    boost("untap", "fixture-tap", "-y")
    return tapped


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_doctor_names_the_untapped_source_and_its_fix(boost, untapped):
    r = boost("doctor")               # exit unchanged: a note, not an issue
    flat = _flat(r.out)
    assert ("2 items installed from fixture-tap, which is no longer tapped — "
            "they keep working but nothing updates them; `boost tap %s` "
            "restores their source: brainstorming, tdd-workflow"
            % untapped) in flat
    assert "● healthy" not in r.out
    assert ("● 2 items from a tap no longer tapped — see above") in flat


def test_doctor_json_carries_the_note_and_the_verdict(boost, untapped):
    d = json.loads(boost("doctor", "--json").out)
    [row] = [c for c in d["checks"] if c["name"] == "untapped-source"]
    assert row["status"] == "info"
    assert "fixture-tap, which is no longer tapped" in row["message"]
    assert d["verdict"] == "2 items from a tap no longer tapped — see above"
    assert d["issues"] == 0


def test_health_and_doctor_agree(boost, untapped):
    assert "needs attention (run boost doctor)" in boost("health").out
    assert "● healthy" not in boost("doctor").out
    assert "source-missing" in boost("drift").out


def test_no_tap_left_is_not_ready_to_set_up(boost, tapped):
    boost("install", "brainstorming")
    boost("untap", "fixture-tap", "-y")
    r = boost("doctor")
    flat = _flat(r.out)
    assert "ready to set up" not in r.out
    assert "● healthy" not in r.out
    assert "1 item installed from fixture-tap, which is no longer tapped" in flat
    assert "● 1 item from a tap no longer tapped — see above" in flat
    # The setup note itself still prints: nothing is searchable.
    assert "no registries tapped" in flat


def test_a_tapped_install_stays_healthy(boost, tapped):
    boost("install", "brainstorming")
    r = boost("doctor")
    assert "no longer tapped" not in r.out
    assert "● healthy" in r.out


def test_a_real_issue_still_owns_the_verdict(boost, untapped):
    from boost_cli.core import paths
    (paths.home() / ".claude" / "skills" / "brainstorming").unlink()
    r = boost("doctor", expect=1)
    assert "no longer tapped" in _flat(r.out)
    assert "issue needs attention" in _flat(r.out) or \
        "issues need attention" in _flat(r.out)


def test_both_notes_share_one_verdict(boost, sandbox):
    """An item loaded by nothing and one from a gone tap: neither verdict may
    hide the other."""
    from boost_cli.core import config, lockfile, paths
    rp = paths.home() / ".cursor" / "rules" / "house.mdc"
    lockfile.set_rule("house", {"kind": "rule", "tap": "gone-tap",
                                "materializations": [
                                    {"agent": "cursor", "mode": "file",
                                     "path": str(rp)}]})
    cfg = config.load()
    cfg["agents"]["cursor"]["enabled"] = False
    config.save(cfg)
    flat = _flat(boost("doctor").out)
    assert ("1 item installed from gone-tap, which is no longer tapped"
            in flat)
    assert ("● 1 item installed but loaded by nothing, 1 from a tap no "
            "longer tapped — see above") in flat
