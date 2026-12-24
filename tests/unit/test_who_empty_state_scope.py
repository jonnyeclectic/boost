# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`journal.who_empty_state` names a project install as one.

``who`` on a skill committed with the repo, with no journal history on this
machine, said "is not installed"; once it is asked the project lock it must
say where the skill is installed, and the user-scope wording must not move.
"""
from __future__ import annotations

from boost_cli.core import journal

EVENTS = [{"action": "install", "subject": "other"},
          {"action": "install", "subject": "another"}]


def test_project_install_is_named_as_one():
    assert journal.who_empty_state("tdd", EVENTS, True, ["other"],
                                   project=True) == (
        "'tdd' is installed in this project but has no journal activity "
        "(2 events in the journal)")


def test_user_install_wording_is_unchanged():
    assert journal.who_empty_state("tdd", EVENTS, True, ["other"]) == (
        "'tdd' is installed but has no journal activity "
        "(2 events in the journal)")
    assert journal.who_empty_state("tdd", EVENTS[:1], True,
                                   project=False) == (
        "'tdd' is installed but has no journal activity "
        "(1 event in the journal)")


def test_project_flag_does_not_make_an_uninstalled_name_installed():
    assert journal.who_empty_state("tdd", EVENTS, False, ["other"],
                                   project=True) == (
        "'tdd' is not installed (2 events in the journal, none for it)")


def test_project_flag_keeps_the_empty_journal_generic():
    assert journal.who_empty_state("tdd", [], True,
                                   project=True) == journal.WHO_EMPTY
