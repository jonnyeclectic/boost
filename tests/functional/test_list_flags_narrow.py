# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost list` keeps FLAGS at every width it renders at.

With the six default agents the AGENTS cell is 48 characters, and below
about 107 columns the fitter dropped FLAGS first (or clipped it to
``modified pinn…`` in colour at 96-100), so a modified, pinned, quarantined
or tagged skill looked exactly like a healthy one. `boost pin list` even
tells the user to look for `pinned` in that column. A pane too narrow for the
words now gets the column in letters, and one line under the table says what
each letter means. Where even the letters would cost a column the table
showed before (VERSION, TAP) or push a line past a pane it fitted, the table
stays as it was and the letters move under it, one ``name LETTERS`` pair per
flagged row. The rule and workflow tables do the same.
"""
from __future__ import annotations

import re
import shutil
import subprocess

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


def _legend(lines: list[str], head: str = "flags:") -> list[str]:
    """The ``head`` line under a table and its continuation lines, as pairs."""
    start = next(i for i, ln in enumerate(lines)
                 if ln.startswith("  %s " % head))
    block = [lines[start]] + [ln for ln in lines[start + 1:start + 4]
                              if ln.startswith(" " * (len(head) + 3))]
    return [p.strip() for ln in block
            for p in ln.replace(head, "").split("·")]


@pytest.mark.parametrize("color", ["never", "always"])
def test_a_pane_narrower_than_the_kept_columns_keeps_the_letter_column(
        boost, flagged, monkeypatch, color):
    # NAME and AGENTS overflow 40 columns whatever is dropped, so the
    # letters ride in the row, as the narrowest form there is.
    monkeypatch.setenv("BOOST_COLOR", color)
    monkeypatch.setenv("COLUMNS", "40")
    lines = _plain(boost("list", "--kind", "skill").out)
    head = next(ln for ln in lines if ln.split()[:1] == ["NAME"])
    assert head.split()[-1] == "FLAGS", head
    assert _row(lines, "brainstorming").split()[-1] == "Q#"
    assert _row(lines, "commit-messages").split()[-1] == "MP"
    # The healthy row ends with its AGENTS cell: no letter for no flag.
    # (Antigravity reads the shared store since train 25, so it is named.)
    assert _row(lines, "tdd-workflow").split()[-1] == \
        "+antigravity·codex·gemini"
    assert _legend(lines) == ["M modified", "P pinned", "Q quarantined",
                              "# tagged"]
    assert not [ln for ln in lines if ln.startswith("  flagged:")]


@pytest.mark.parametrize("color", ["never", "always"])
def test_at_80_version_stays_and_the_letters_move_under_the_table(
        boost, flagged, monkeypatch, color):
    # NAME 15 + VERSION 7 + AGENTS 48 and their gutters leave no room for
    # a FLAGS column at 80, and VERSION was on screen there: it stays.
    monkeypatch.setenv("BOOST_COLOR", color)
    monkeypatch.setenv("COLUMNS", "80")
    lines = _plain(boost("list", "--kind", "skill").out)
    head = next(ln for ln in lines if ln.split()[:1] == ["NAME"])
    assert head.split() == ["NAME", "VERSION", "AGENTS"], head
    assert max(len(ln) for ln in lines) <= 80
    assert _legend(lines, "flagged:") == ["brainstorming Q#",
                                          "commit-messages MP"]
    assert _legend(lines) == ["M modified", "P pinned", "Q quarantined",
                              "# tagged"]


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


# --- the whole of `boost list`, swept across widths -------------------------

_TABLES = ("installed skills", "project skills", "installed rules",
           "installed workflows")

#: What 803372d0 showed at 80 columns on the `everything_flagged` home,
#: measured on a clean export of it: the columns the fix may not take away.
_BASE_AT_80 = {
    "never": {"installed skills": {"NAME", "VERSION", "AGENTS"},
              "project skills": {"NAME", "VERSION", "TAP", "AGENTS", "FLAGS"},
              "installed rules": {"NAME", "VERSION", "TAP", "AGENTS",
                                  "FLAGS"},
              "installed workflows": {"NAME", "VERSION", "TAP", "AGENTS",
                                      "SLOT", "FLAGS"}},
    "always": {"installed skills": {"NAME", "VERSION", "AGENTS"},
               "project skills": {"NAME", "VERSION", "TAP", "AGENTS"},
               "installed rules": {"NAME", "VERSION", "TAP", "AGENTS",
                                   "FLAGS"},
               "installed workflows": {"NAME", "VERSION", "TAP", "AGENTS",
                                       "SLOT", "FLAGS"}},
}

#: Each table's flagged rows, as letters and as the words a wide pane shows.
_FLAGGED = {
    "installed skills": {"brainstorming": ("Q#", "quarantined #work"),
                         "commit-messages": ("MP", "modified pinned")},
    "project skills": {"brainstorming": ("P", "pinned"),
                       "tdd-workflow": ("M", "modified")},
    "installed rules": {"dep-mgmt": ("Q", "quarantined"),
                        "proj-rule": ("L", "project:"),
                        "style-guide": ("P", "pinned")},
    "installed workflows": {"deploy-check": ("Q", "quarantined"),
                            "release-notes": ("P", "pinned")},
}


def _commit_all(repo):
    for args in (["add", "-A"], ["commit", "-qm", "rules and workflows"]):
        subprocess.run(["git", "-c", "user.email=t@t.test", "-c",
                        "user.name=t", "-C", str(repo), *args], check=True,
                       capture_output=True)


@pytest.fixture()
def everything_flagged(boost, fixture_tap_src, tmp_path, monkeypatch):
    """User skills, project skills, rules and workflows, each table with a
    pinned row and a second state (quarantined, modified, tagged, or a rule
    installed into a project), listed from inside that project."""
    tap = tmp_path / "fixture-tap"
    shutil.copytree(fixture_tap_src, tap)
    for rel, text in (
            ("rules/style-guide.mdc", "---\nname: style-guide\nversion: "
             "1.2.0\ndescription: House style.\n---\n\nUse it.\n"),
            ("rules/dep-mgmt.mdc", "---\nname: dep-mgmt\nversion: 1.0.0\n"
             "description: Pin deps.\n---\n\nPin them.\n"),
            ("rules/proj-rule.mdc", "---\nname: proj-rule\nversion: 0.3.0\n"
             "description: Repo rule.\n---\n\nRepo rule body.\n"),
            ("commands/deploy-check.md", "---\nname: deploy-check\n"
             "description: Check a deploy.\n---\n\nCheck it.\n"),
            ("commands/release-notes.md", "---\nname: release-notes\n"
             "description: Draft release notes.\n---\n\nDraft them.\n")):
        (tap / rel).parent.mkdir(parents=True, exist_ok=True)
        (tap / rel).write_text(text, encoding="utf-8")
    _commit_all(tap)
    boost("tap", tap)
    for name in ("brainstorming", "commit-messages", "tdd-workflow",
                 "style-guide", "dep-mgmt", "deploy-check", "release-notes"):
        boost("install", name)
    md = paths.store_dir() / "commit-messages" / "SKILL.md"
    md.write_text(md.read_text(encoding="utf-8") + "\nedited\n",
                  encoding="utf-8")
    boost("pin", "commit-messages")
    boost("tag", "brainstorming", "+work")
    boost("quarantine", "brainstorming")
    boost("pin", "style-guide")
    boost("quarantine", "dep-mgmt")
    boost("quarantine", "deploy-check")
    boost("pin", "release-notes")
    proj = tmp_path / "proj"
    (proj / ".git").mkdir(parents=True)
    monkeypatch.chdir(proj)
    boost("install", "brainstorming", "--local")
    boost("install", "tdd-workflow", "--local")
    boost("pin", "brainstorming", "--local")
    pmd = proj / ".claude" / "skills" / "tdd-workflow" / "SKILL.md"
    pmd.write_text(pmd.read_text(encoding="utf-8") + "\nedited\n",
                   encoding="utf-8")
    boost("install", "proj-rule", "--local")


def _sections(lines: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    cur = None
    for ln in lines:
        if ln.startswith("==> "):
            cur = ln[4:].split(" (")[0]
            out[cur] = []
        elif cur:
            out[cur].append(ln)
    return out


def _kept_width(wide: list[str], table: str, sep: int) -> int:
    """The width of the columns a table never drops, read off a wide pane:
    NAME and AGENTS for the skill tables, NAME alone for the others."""
    head = next(ln for ln in wide if ln.split()[:1] == ["NAME"])
    name_w = head.index("VERSION") - 2
    if table not in ("installed skills", "project skills"):
        return name_w
    agents_w = head.index("FLAGS") - head.index("AGENTS") - 2
    return name_w + sep + agents_w


def _shows_flag(section: list[str], name: str, letters: str,
                words: str) -> bool:
    row = next(ln for ln in section if ln.split()[:1] == [name])
    if row.split()[-1] == letters or words in row:
        return True
    pairs = [p.strip() for ln in section
             if ln.startswith(("  flagged:", " " * 11))
             for p in ln.replace("flagged:", "").split("·")]
    return "%s %s" % (name, letters) in pairs


@pytest.mark.parametrize("table", _TABLES)
@pytest.mark.parametrize("color", ["never", "always"])
def test_every_width_keeps_flags_fits_where_it_fit_and_keeps_columns(
        boost, everything_flagged, monkeypatch, color, table):
    monkeypatch.setenv("BOOST_COLOR", color)
    monkeypatch.setenv("COLUMNS", "200")
    wide = _sections(_plain(boost("list").out))[table]
    kept = _kept_width(wide, table, 3 if color == "always" else 2)
    for cols in range(40, 141):
        monkeypatch.setenv("COLUMNS", str(cols))
        section = _sections(_plain(boost("list").out))[table]
        # No line past the pane unless the never-dropped columns alone are.
        if kept <= cols:
            over = [ln for ln in section if len(ln) > cols]
            assert not over, (cols, over)
        for name, (letters, words) in _FLAGGED[table].items():
            assert _shows_flag(section, name, letters, words), (cols, name,
                                                               section)
        if cols == 80:
            head = next(ln for ln in section if ln.split()[:1] == ["NAME"])
            shown = set(head.split())
            assert _BASE_AT_80[color][table] - {"FLAGS"} <= shown, head
