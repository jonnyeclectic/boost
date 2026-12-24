# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`profiles.sidelined_members`: the profile members installed but set aside."""
from __future__ import annotations

from boost_cli.core import profiles


def test_names_only_sidelined_members_sorted():
    current = {"b": {"sidelined_by": "profile"},
               "a": {"sidelined_by": "focus"},
               "c": {},
               "extra": {"sidelined_by": "profile"}}
    assert profiles.sidelined_members({"c": {}, "b": {}, "a": {}},
                                      current) == ["a", "b"]


def test_a_missing_member_is_not_sidelined():
    assert profiles.sidelined_members(["gone"], {}) == []


def test_a_quarantined_member_is_left_to_quarantine():
    # `profile use` never relinks a quarantined skill, so listing one would
    # promise a relink that does not come.
    current = {"q": {"sidelined_by": "profile", "quarantined": True},
               "s": {"sidelined_by": "context", "quarantined": False}}
    assert profiles.sidelined_members(["q", "s"], current) == ["s"]


def test_an_empty_flag_is_not_a_sideline():
    assert profiles.sidelined_members(["x"], {"x": {"sidelined_by": ""}}) == []
