# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost list` keeps FLAGS at every width it renders at.

With the six default agents the AGENTS cell is 48 characters, and below
about 107 columns the fitter dropped FLAGS first (or clipped it to
``modified pinn…`` in colour at 96-100), so a modified, pinned, quarantined
or tagged skill looked exactly like a healthy one. `boost pin list` even
tells the user to look for `pinned` in that column. A pane too narrow for the
words now gets the column in letters, and one line under the table says what
each letter means.
"""
from __future__ import annotations

import re

import pytest

from boost_cli.core import paths

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _plain(text: str) -> list[str]:
    return [_ANSI.sub("", ln).replace("│", " ") for ln in text.splitlines()]


def _row(lines: list[str], name: str) -> str:
    return next(ln for ln in lines if ln.split()[:1] == [name])


@pytest.fixture()
def flagged(boost, tapped):
    """brainstorming quarantined and tagged; commit-messages edited and
    pinned; tdd-workflow healthy."""
    for name in ("brainstorming", "commit-messages", "tdd-workflow"):
        boost("install", name)
    md = paths.store_dir() / "commit-messages" / "SKILL.md"
    md.write_text(md.read_text(encoding="utf-8") + "\nedited\n",
                  encoding="utf-8")
    boost("pin", "commit-messages")
    boost("tag", "brainstorming", "+work")
    boost("quarantine", "brainstorming")


@pytest.mark.parametrize("cols", ["80", "40"])
@pytest.mark.parametrize("color", ["never", "always"])
def test_a_narrow_pane_keeps_the_flags_in_letters(boost, flagged, monkeypatch,
                                                  cols, color):
    monkeypatch.setenv("BOOST_COLOR", color)
    monkeypatch.setenv("COLUMNS", cols)
    lines = _plain(boost("list", "--kind", "skill").out)
    head = next(ln for ln in lines if ln.split()[:1] == ["NAME"])
    assert head.split()[-1] == "FLAGS", head
    assert _row(lines, "brainstorming").split()[-1] == "Q#"
    assert _row(lines, "commit-messages").split()[-1] == "MP"
    # The healthy row ends with its AGENTS cell: no letter for no flag.
    assert _row(lines, "tdd-workflow").split()[-1] == "+codex·gemini"
    start = next(i for i, ln in enumerate(lines)
                 if ln.startswith("  flags: "))
    legend = [lines[start]] + [ln for ln in lines[start + 1:start + 4]
                               if ln.startswith("         ")]
    pairs = [p.strip() for ln in legend
             for p in ln.replace("flags:", "").split("·")]
    assert pairs == ["M modified", "P pinned", "Q quarantined", "# tagged"]
    if cols == "80":
        assert len(legend) == 1


def test_the_colour_pane_that_clipped_a_flag_shows_letters_instead(
        boost, flagged, monkeypatch):
    # At 100 in colour FLAGS used to survive clipped: `modified pinn…`.
    monkeypatch.setenv("BOOST_COLOR", "always")
    monkeypatch.setenv("COLUMNS", "100")
    lines = _plain(boost("list", "--kind", "skill").out)
    # TAP is chrome and may clip; a flag word may not.
    for row in ("brainstorming", "commit-messages"):
        assert "…" not in _row(lines, row).split()[-1]
    assert _row(lines, "commit-messages").split()[-1] == "MP"
    assert _row(lines, "brainstorming").split()[-1] == "Q#"


def test_a_wide_pane_still_spells_the_flags_out(boost, flagged, monkeypatch):
    monkeypatch.setenv("BOOST_COLOR", "never")
    monkeypatch.setenv("COLUMNS", "200")
    lines = _plain(boost("list", "--kind", "skill").out)
    assert _row(lines, "brainstorming").endswith("quarantined #work")
    assert _row(lines, "commit-messages").endswith("modified pinned")
    assert not [ln for ln in lines if ln.strip().startswith("flags:")]


def test_piped_output_is_unchanged(boost, flagged, monkeypatch):
    # No pane, no fitting: the words, as a script reading the pipe expects.
    monkeypatch.delenv("COLUMNS", raising=False)
    monkeypatch.setenv("BOOST_COLOR", "never")
    lines = _plain(boost("list", "--kind", "skill").out)
    assert _row(lines, "commit-messages").endswith("modified pinned")
    assert not [ln for ln in lines if ln.strip().startswith("flags:")]


def test_no_flags_means_no_column_and_no_legend_at_80(boost, installed,
                                                      monkeypatch):
    monkeypatch.setenv("BOOST_COLOR", "never")
    monkeypatch.setenv("COLUMNS", "80")
    out = boost("list").out
    assert "FLAGS" not in out
    assert "flags:" not in out


def test_the_project_table_keeps_its_flags_too(boost, tapped, tmp_path,
                                               monkeypatch):
    proj = tmp_path / "proj"
    (proj / ".git").mkdir(parents=True)
    monkeypatch.chdir(proj)
    boost("install", "brainstorming", "--local")
    boost("install", "tdd-workflow", "--local")
    boost("pin", "brainstorming", "--local")
    monkeypatch.setenv("BOOST_COLOR", "never")
    monkeypatch.setenv("COLUMNS", "40")
    lines = _plain(boost("list", "--kind", "skill").out)
    start = next(i for i, ln in enumerate(lines)
                 if ln.startswith("==> project skills"))
    table = lines[start:]
    head = next(ln for ln in table if ln.split()[:1] == ["NAME"])
    assert head.split()[-1] == "FLAGS", table
    assert _row(table, "brainstorming").split()[-1] == "P"
    assert "  flags: P pinned" in table
