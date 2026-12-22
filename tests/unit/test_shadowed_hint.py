# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`store.shadowed_hint`: drift's HINT for a skill an agent's own copy shadows."""
from __future__ import annotations

from pathlib import Path

from boost_cli.core import paths, store


def test_names_the_one_path_and_the_sync(sandbox):
    p = paths.home() / ".claude" / "skills" / "x"
    assert store.shadowed_hint([("claude-code", p)]) == (
        "move or delete ~/.claude/skills/x, then boost sync")


def test_names_every_path_in_order(sandbox):
    a = paths.home() / ".claude" / "skills" / "x"
    b = Path("/elsewhere/x")
    assert store.shadowed_hint([("claude-code", a), ("cursor", b)]) == (
        "move or delete ~/.claude/skills/x, /elsewhere/x, then boost sync")
