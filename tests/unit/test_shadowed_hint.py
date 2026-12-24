# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`store.shadowed_hint` and `store.shadowed_links`: drift's and test's view of
a skill an agent's own copy shadows."""
from __future__ import annotations

from pathlib import Path

from boost_cli.core import agents, lockfile, paths, store

NAME = "brainstorming"


def test_names_the_one_path_and_the_sync(sandbox):
    p = paths.home() / ".claude" / "skills" / "x"
    assert store.shadowed_hint([("claude-code", p)]) == (
        "move or delete ~/.claude/skills/x, then boost sync")


def test_names_every_path_in_order(sandbox):
    a = paths.home() / ".claude" / "skills" / "x"
    b = Path("/elsewhere/x")
    assert store.shadowed_hint([("claude-code", a), ("cursor", b)]) == (
        "move or delete ~/.claude/skills/x, /elsewhere/x, then boost sync")


class TestShadowedLinks:
    """`store.shadowed_links`: `replaced_links` for a skill boost means an
    agent to load -- none for one it unlinked on purpose."""

    def _replace(self):
        link = agents.linking_agents()["claude-code"] / NAME
        link.unlink()
        link.mkdir()
        return link

    def test_an_active_skill_names_the_replaced_entry(self, installed):
        link = self._replace()
        entry = lockfile.installed()[NAME]
        assert store.shadowed_links(NAME, entry) == [("claude-code", link)]

    def test_an_intact_install_has_none(self, installed):
        assert store.shadowed_links(NAME, lockfile.installed()[NAME]) == []

    def test_a_quarantined_skill_has_none(self, installed):
        self._replace()
        entry = {**lockfile.installed()[NAME], "quarantined": True}
        assert store.shadowed_links(NAME, entry) == []

    def test_a_sidelined_skill_has_none(self, installed):
        self._replace()
        entry = {**lockfile.installed()[NAME], "sidelined_by": "focus"}
        assert store.shadowed_links(NAME, entry) == []

    def test_a_held_copy_has_none(self, installed):
        self._replace()
        entry = {**lockfile.installed()[NAME], store.HELD_KEY: "/held/x"}
        assert store.shadowed_links(NAME, entry) == []
