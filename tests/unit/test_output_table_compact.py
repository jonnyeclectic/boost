# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: `output.table(compact=...)` and the FLAGS cells it carries.

A ``compact`` column is shown whole when it fits and in its narrow form when
it does not — never dropped while it has data, never clipped — and ``table``
returns which columns it narrowed, so the caller can say what the letters
mean. ``core.listflags`` builds `boost list`'s two forms of the FLAGS cell.
"""
from __future__ import annotations

import pytest

from boost_cli.core import listflags, output

HEADERS = ("NAME", "VERSION", "AGENTS", "FLAGS")
AGENTS = "a" * 40
ROWS = [("alpha", "1.0", AGENTS, "quarantined #work"),
        ("beta", "2.0", AGENTS, "")]
COMPACT = {"FLAGS": ["Q#", ""]}


@pytest.fixture(autouse=True)
def plain(monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")


def _lines(capsys) -> list[str]:
    return capsys.readouterr().out.splitlines()


class TestCompactColumn:
    def test_a_column_that_fits_is_shown_whole_and_nothing_is_narrowed(
            self, capsys, monkeypatch):
        monkeypatch.setenv("COLUMNS", "200")
        got = output.table(ROWS, headers=HEADERS, keep=("NAME", "AGENTS"),
                           compact=COMPACT)
        with_compact = _lines(capsys)
        output.table(ROWS, headers=HEADERS, keep=("NAME", "AGENTS"))
        assert with_compact == _lines(capsys)
        assert got == frozenset()
        assert with_compact[1].endswith("quarantined #work")

    def test_a_column_that_would_be_dropped_is_narrowed_instead(
            self, capsys, monkeypatch):
        monkeypatch.setenv("COLUMNS", "60")
        got = output.table(ROWS, headers=HEADERS, keep=("NAME", "AGENTS"),
                           compact=COMPACT)
        lines = _lines(capsys)
        assert got == frozenset({3})
        # Left-aligned like the words were, under a header kept whole.
        assert lines == ["NAME   %-40s  FLAGS" % "AGENTS",
                         "alpha  %s  Q#" % AGENTS,
                         "beta   %s" % AGENTS]
        # The narrow form fits where the words did not: 5 + 2 + 40 + 2 + 5.
        assert max(len(ln) for ln in lines) <= 60

    def test_without_compact_the_same_pane_drops_the_column(
            self, capsys, monkeypatch):
        monkeypatch.setenv("COLUMNS", "60")
        assert output.table(ROWS, headers=HEADERS,
                            keep=("NAME", "AGENTS")) == frozenset()
        assert "FLAGS" not in capsys.readouterr().out

    def test_a_compact_column_is_never_clipped(self, capsys, monkeypatch):
        # Would fit clipped to `quarantin…`: that hides a word, so narrow it.
        monkeypatch.setenv("COLUMNS", "70")
        got = output.table(ROWS, headers=HEADERS, keep=("NAME", "AGENTS"),
                           compact=COMPACT)
        out = capsys.readouterr().out
        assert "…" not in out
        assert got == frozenset({3})

    def test_an_empty_compact_column_still_goes(self, capsys, monkeypatch):
        monkeypatch.setenv("COLUMNS", "60")
        rows = [(n, v, a, "") for n, v, a, _f in ROWS]
        got = output.table(rows, headers=HEADERS, keep=("NAME", "AGENTS"),
                           compact={"FLAGS": ["", ""]})
        assert got == frozenset()
        assert "FLAGS" not in capsys.readouterr().out

    def test_no_pane_means_no_fitting_and_the_words(self, capsys, monkeypatch):
        monkeypatch.delenv("COLUMNS", raising=False)
        got = output.table(ROWS, headers=HEADERS, keep=("NAME", "AGENTS"),
                           compact=COMPACT)
        assert got == frozenset()
        assert capsys.readouterr().out.splitlines()[1].endswith(
            "quarantined #work")

    def test_the_narrowed_column_keeps_its_place_and_the_rest_refit(
            self, capsys, monkeypatch):
        # VERSION comes back once FLAGS costs 5 cells instead of 17.
        monkeypatch.setenv("COLUMNS", "69")
        output.table(ROWS, headers=HEADERS, keep=("NAME", "AGENTS"),
                     compact=COMPACT)
        assert _lines(capsys)[0].split() == ["NAME", "VERSION", "AGENTS",
                                              "FLAGS"]

    def test_compact_by_index_works_like_by_header(self, capsys, monkeypatch):
        monkeypatch.setenv("COLUMNS", "60")
        assert output.table(ROWS, headers=HEADERS, keep=(0, 2),
                            compact={3: ["Q#", ""]}) == frozenset({3})

    def test_a_cell_count_that_does_not_match_the_rows_is_refused(
            self, monkeypatch):
        monkeypatch.setenv("COLUMNS", "60")
        with pytest.raises(ValueError,
                           match=r"^compact 'FLAGS' has 1 cells for 2 rows$"):
            output.table(ROWS, headers=HEADERS, keep=("NAME", "AGENTS"),
                         compact={"FLAGS": ["Q#"]})

    @pytest.mark.parametrize("whole", [("DESC",), (1,)],
                             ids=["by-header", "by-index"])
    def test_the_callers_whole_columns_stay_whole_beside_it(
            self, capsys, monkeypatch, whole):
        # DESC may not shrink, so FLAGS cannot fit as words and narrows;
        # were DESC shrinkable it would be clipped to make room instead.
        monkeypatch.setenv("COLUMNS", "45")
        got = output.table([("alpha", "d" * 30, "quarantined")],
                           headers=("NAME", "DESC", "FLAGS"), whole=whole,
                           compact={"FLAGS": ["Q"]})
        assert got == frozenset({2})
        assert _lines(capsys)[1] == "alpha  %s  Q" % ("d" * 30)

    def test_a_cell_count_is_checked_even_where_nothing_is_narrowed(
            self, monkeypatch):
        monkeypatch.delenv("COLUMNS", raising=False)
        with pytest.raises(ValueError):
            output.table(ROWS, headers=HEADERS, compact={"FLAGS": []})

    def test_a_row_short_of_the_compact_column_is_left_short(
            self, capsys, monkeypatch):
        # Rows may be ragged; a row with no FLAGS cell gets none.
        monkeypatch.setenv("COLUMNS", "60")
        rows = [ROWS[0], ("gamma", "3.0", AGENTS)]
        got = output.table(rows, headers=HEADERS, keep=("NAME", "AGENTS"),
                           compact={"FLAGS": ["Q#", "X"]})
        assert got == frozenset({3})
        assert _lines(capsys)[1:] == ["alpha  %s  Q#" % AGENTS,
                                      "gamma  %s" % AGENTS]

    def test_a_column_with_data_only_in_a_long_row_still_narrows(
            self, capsys, monkeypatch):
        monkeypatch.setenv("COLUMNS", "60")
        rows = [("gamma", "3.0", AGENTS), ROWS[0]]
        got = output.table(rows, headers=HEADERS, keep=("NAME", "AGENTS"),
                           compact={"FLAGS": ["", "Q#"]})
        assert got == frozenset({3})
        assert _lines(capsys)[2] == "alpha  %s  Q#" % AGENTS


class TestListFlags:
    def test_skill_flags_in_display_order(self):
        e = {"pinned": True, "quarantined": True, "sidelined_by": "x",
             "tags": ["work", "ml"]}
        assert listflags.skill_flags(e, missing=True, modified=True) == [
            ("missing", "missing"), ("modified", "modified"),
            ("pinned", "pinned"), ("quarantined", "quarantined"),
            ("sidelined", "sidelined:x"), ("tagged", "#work"),
            ("tagged", "#ml")]

    def test_a_healthy_skill_has_no_flags(self):
        assert listflags.skill_flags({}) == []
        assert listflags.skill_flags({"pinned": False, "tags": []}) == []

    def test_project_flags_are_modified_and_pinned_only(self):
        e = {"pinned": True, "quarantined": True, "tags": ["t"]}
        assert listflags.project_flags(e, modified=True) == [
            ("modified", "modified"), ("pinned", "pinned")]
        assert listflags.project_flags({}) == []

    def test_full_cell_spells_every_flag(self):
        flags = listflags.skill_flags({"pinned": True, "tags": ["work"]},
                                      modified=True)
        assert listflags.full_cell(flags) == "modified pinned #work"

    def test_compact_cell_is_one_letter_per_state_and_one_mark_for_tags(self):
        flags = listflags.skill_flags(
            {"pinned": True, "quarantined": True, "sidelined_by": "x",
             "tags": ["a", "b"]}, missing=True, modified=True)
        assert listflags.compact_cell(flags) == "!MPQS#"
        assert listflags.compact_cell([]) == ""

    def test_legend_names_only_the_letters_shown_in_a_fixed_order(self):
        rows = [listflags.skill_flags({"quarantined": True, "tags": ["w"]}),
                listflags.skill_flags({"pinned": True}, modified=True),
                []]
        assert listflags.legend(rows) == [
            "flags: M modified · P pinned · Q quarantined · # tagged"]
        assert listflags.legend([listflags.skill_flags(
            {"sidelined_by": "x"}, missing=True)]) == [
            "flags: ! missing · S sidelined"]

    def test_legend_of_nothing_is_no_lines(self):
        assert listflags.legend([[], []]) == []
        assert listflags.legend([[], []], 10) == []

    def test_legend_packs_whole_pairs_into_the_width(self):
        rows = [listflags.skill_flags({"pinned": True, "quarantined": True,
                                       "tags": ["w"]}, modified=True)]
        # 31 is exactly "       Q quarantined · # tagged".
        assert listflags.legend(rows, 31) == [
            "flags: M modified · P pinned",
            "       Q quarantined · # tagged"]
        assert listflags.legend(rows, 30) == [
            "flags: M modified · P pinned",
            "       Q quarantined",
            "       # tagged"]
        # 28 is exactly "flags: M modified · P pinned".
        assert listflags.legend(rows, 27)[:2] == [
            "flags: M modified", "       P pinned"]
        # A width no pair fits in still gives each pair its own whole line.
        assert listflags.legend(rows, 1) == [
            "flags: M modified", "       P pinned", "       Q quarantined",
            "       # tagged"]

    def test_colour_survives_in_both_forms(self, monkeypatch):
        monkeypatch.delenv("NO_COLOR", raising=False)
        monkeypatch.setenv("BOOST_COLOR", "always")
        flags = listflags.skill_flags({"pinned": True}, missing=True)
        full, short = listflags.full_cell(flags), listflags.compact_cell(flags)
        assert full != "missing pinned" and "\x1b[" in full
        assert output.visible_len(full) == len("missing pinned")
        assert output.visible_len(short) == 2 and "\x1b[" in short
        assert full.startswith(output.role("missing", "danger"))
        assert short.endswith(output.aurora("P", "yellow"))
