# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: `output.table(compact=...)` and the FLAGS cells it carries.

A ``compact`` column is shown whole when it fits, never clipped, and in its
narrow form when the narrow cells fit beside every column the table shows
without it. Where they do not, it is *folded* — the table prints as it would
without the column — unless the ``keep`` columns alone overflow the pane,
where the narrow cells ride in the row anyway. ``table`` returns a
``Compacted`` saying which columns went narrow and which folded, so the
caller can say what they hold. ``core.listflags`` builds `boost list`'s forms
of the FLAGS cell.
"""
from __future__ import annotations

import pytest

from boost_cli.core import listflags, output, scopes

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
        assert got == output.Compacted()
        assert with_compact[1].endswith("quarantined #work")

    def test_letters_that_fit_beside_the_rest_take_the_columns_place(
            self, capsys, monkeypatch):
        # Without FLAGS: 5 + 2 + 7 + 2 + 40 = 56; the letters add 2 + 5.
        monkeypatch.setenv("COLUMNS", "63")
        got = output.table(ROWS, headers=HEADERS, keep=("NAME", "AGENTS"),
                           compact=COMPACT)
        lines = _lines(capsys)
        assert got == output.Compacted(narrowed=frozenset({3}))
        # Left-aligned like the words were, under a header kept whole
        # (VERSION's numbers right-align, as they always did).
        assert lines == ["NAME   VERSION  %-40s  FLAGS" % "AGENTS",
                         "alpha      1.0  %s  Q#" % AGENTS,
                         "beta       2.0  %s" % AGENTS]
        assert max(len(ln) for ln in lines) == 63

    def test_letters_that_would_cost_a_column_fold_instead(
            self, capsys, monkeypatch):
        # One cell short of room: the letters would have dropped VERSION,
        # which this pane shows without FLAGS. The table prints exactly as
        # it does without the compact column, and says it folded.
        monkeypatch.setenv("COLUMNS", "62")
        got = output.table(ROWS, headers=HEADERS, keep=("NAME", "AGENTS"),
                           compact=COMPACT)
        folded = _lines(capsys)
        output.table(ROWS, headers=HEADERS, keep=("NAME", "AGENTS"))
        assert folded == _lines(capsys)
        assert got == output.Compacted(folded=frozenset({3}))
        assert folded[0].split() == ["NAME", "VERSION", "AGENTS"]

    def test_letters_never_push_a_fitting_table_past_its_pane(
            self, capsys, monkeypatch):
        # 47 is NAME and AGENTS exactly: they fit, so the letters fold
        # rather than overflow a pane the table fitted.
        monkeypatch.setenv("COLUMNS", "47")
        got = output.table(ROWS, headers=HEADERS, keep=("NAME", "AGENTS"),
                           compact=COMPACT)
        lines = _lines(capsys)
        assert got == output.Compacted(folded=frozenset({3}))
        assert max(len(ln) for ln in lines) == 47

    def test_a_pane_the_kept_columns_overflow_gets_the_letters_in_the_row(
            self, capsys, monkeypatch):
        # One cell narrower and NAME + AGENTS overflow whatever goes: the
        # row is long anyway, and the letters are the narrowest FLAGS there
        # is, so they ride in it.
        monkeypatch.setenv("COLUMNS", "46")
        got = output.table(ROWS, headers=HEADERS, keep=("NAME", "AGENTS"),
                           compact=COMPACT)
        lines = _lines(capsys)
        assert got == output.Compacted(narrowed=frozenset({3}))
        assert lines == ["NAME   %-40s  FLAGS" % "AGENTS",
                         "alpha  %s  Q#" % AGENTS,
                         "beta   %s" % AGENTS]

    def test_a_shrinkable_column_gives_way_to_the_letters_but_stays(
            self, capsys, monkeypatch):
        # Without FLAGS, TAP shows whole: 5 + 2 + 20 + 2 + 40 = 69. The
        # letters need 7 more, which TAP gives by clipping, not by going.
        monkeypatch.setenv("COLUMNS", "70")
        rows = [("alpha", "t" * 20, AGENTS, "quarantined #work"),
                ("beta", "u" * 20, AGENTS, "")]
        got = output.table(rows, headers=("NAME", "TAP", "AGENTS", "FLAGS"),
                           keep=("NAME", "AGENTS"), compact=COMPACT)
        lines = _lines(capsys)
        assert got == output.Compacted(narrowed=frozenset({3}))
        assert lines[1] == "alpha  %s…  %s  Q#" % ("t" * 13, AGENTS)
        assert max(len(ln) for ln in lines) == 70

    def test_a_column_shrunk_past_its_floor_does_not_count_as_room(
            self, capsys, monkeypatch):
        # TAP may clip only to 7: at 62 the letters would need it at 6, so
        # they fold, and TAP stays as wide as it was without them.
        monkeypatch.setenv("COLUMNS", "62")
        rows = [("alpha", "t" * 20, AGENTS, "quarantined #work"),
                ("beta", "u" * 20, AGENTS, "")]
        got = output.table(rows, headers=("NAME", "TAP", "AGENTS", "FLAGS"),
                           keep=("NAME", "AGENTS"), compact=COMPACT)
        lines = _lines(capsys)
        assert got == output.Compacted(folded=frozenset({3}))
        assert lines[1] == "alpha  %s…  %s" % ("t" * 12, AGENTS)

    def test_without_compact_the_same_pane_drops_the_column(
            self, capsys, monkeypatch):
        monkeypatch.setenv("COLUMNS", "60")
        assert output.table(ROWS, headers=HEADERS,
                            keep=("NAME", "AGENTS")) == output.Compacted()
        assert "FLAGS" not in capsys.readouterr().out

    def test_a_compact_column_is_never_clipped(self, capsys, monkeypatch):
        # Would fit clipped to `quarantin…`: that hides a word, so narrow it.
        monkeypatch.setenv("COLUMNS", "70")
        got = output.table(ROWS, headers=HEADERS, keep=("NAME", "AGENTS"),
                           compact=COMPACT)
        out = capsys.readouterr().out
        assert "…" not in out
        assert got == output.Compacted(narrowed=frozenset({3}))

    def test_an_empty_compact_column_still_goes(self, capsys, monkeypatch):
        monkeypatch.setenv("COLUMNS", "60")
        rows = [(n, v, a, "") for n, v, a, _f in ROWS]
        got = output.table(rows, headers=HEADERS, keep=("NAME", "AGENTS"),
                           compact={"FLAGS": ["", ""]})
        assert got == output.Compacted()
        assert "FLAGS" not in capsys.readouterr().out

    def test_no_pane_means_no_fitting_and_the_words(self, capsys, monkeypatch):
        monkeypatch.delenv("COLUMNS", raising=False)
        got = output.table(ROWS, headers=HEADERS, keep=("NAME", "AGENTS"),
                           compact=COMPACT)
        assert got == output.Compacted()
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

    @pytest.mark.parametrize(("cols", "want"), [
        ("63", output.Compacted(narrowed=frozenset({3}))),
        ("60", output.Compacted(folded=frozenset({3})))])
    def test_compact_by_index_works_like_by_header(self, capsys, monkeypatch,
                                                   cols, want):
        monkeypatch.setenv("COLUMNS", cols)
        assert output.table(ROWS, headers=HEADERS, keep=(0, 2),
                            compact={3: ["Q#", ""]}) == want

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
        assert got == output.Compacted(narrowed=frozenset({2}))
        assert _lines(capsys)[1] == "alpha  %s  Q" % ("d" * 30)

    def test_a_cell_count_is_checked_even_where_nothing_is_narrowed(
            self, monkeypatch):
        monkeypatch.delenv("COLUMNS", raising=False)
        with pytest.raises(ValueError):
            output.table(ROWS, headers=HEADERS, compact={"FLAGS": []})

    def test_a_row_short_of_the_compact_column_is_left_short(
            self, capsys, monkeypatch):
        # Rows may be ragged; a row with no FLAGS cell gets none.
        monkeypatch.setenv("COLUMNS", "63")
        rows = [ROWS[0], ("gamma", "3.0", AGENTS)]
        got = output.table(rows, headers=HEADERS, keep=("NAME", "AGENTS"),
                           compact={"FLAGS": ["Q#", "X"]})
        assert got == output.Compacted(narrowed=frozenset({3}))
        assert _lines(capsys)[1:] == ["alpha      1.0  %s  Q#" % AGENTS,
                                      "gamma      3.0  %s" % AGENTS]

    def test_a_column_with_data_only_in_a_long_row_still_narrows(
            self, capsys, monkeypatch):
        monkeypatch.setenv("COLUMNS", "63")
        rows = [("gamma", "3.0", AGENTS), ROWS[0]]
        got = output.table(rows, headers=HEADERS, keep=("NAME", "AGENTS"),
                           compact={"FLAGS": ["", "Q#"]})
        assert got == output.Compacted(narrowed=frozenset({3}))
        assert _lines(capsys)[2] == "alpha      1.0  %s  Q#" % AGENTS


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

    def test_kind_flags_are_pinned_quarantined_and_where(self, monkeypatch):
        monkeypatch.setattr(scopes, "project_label",
                            lambda e: e.get("where"))
        monkeypatch.setattr(scopes, "stranded", lambda e: e.get("gone", False))
        assert listflags.kind_flags({}) == []
        assert listflags.kind_flags({"pinned": True, "quarantined": True,
                                     "where": "~/p"}) == [
            ("pinned", "pinned"), ("quarantined", "quarantined"),
            ("project", "project:~/p")]
        assert listflags.kind_flags({"where": "~/p (gone)", "gone": True}) \
            == [("stranded", "project:~/p (gone)")]

    def test_a_project_and_a_stranded_rule_never_share_a_letter(self):
        assert listflags.compact_cell([("project", "project:~/p")]) == "L"
        assert listflags.compact_cell([("stranded", "project:~/q (gone)")]) \
            == "X"
        assert listflags.full_cell([("pinned", "pinned"),
                                    ("stranded", "project:~/q (gone)")]) == (
            "pinned project:~/q (gone)")
        assert listflags.legend([[("pinned", "pinned"),
                                  ("project", "project:~/p")],
                                 [("stranded", "project:~/q (gone)")]]) == [
            "flags: P pinned · L project · X stranded"]

    def test_kind_flags_read_the_real_scope_fields(self, tmp_path):
        base = tmp_path / "repo"
        base.mkdir()
        e = {"scope": scopes.SCOPE_PROJECT, "base": str(base)}
        assert [s for s, _w in listflags.kind_flags(e)] == ["project"]
        e = {"scope": scopes.SCOPE_PROJECT, "base": str(tmp_path / "gone")}
        assert [s for s, _w in listflags.kind_flags(e)] == ["stranded"]
        assert listflags.kind_flags({"scope": "user"}) == []

    def test_flagged_pairs_each_flagged_row_with_its_letters(self):
        rows = [listflags.skill_flags({"quarantined": True, "tags": ["w"]}),
                [],
                listflags.skill_flags({"pinned": True}, modified=True)]
        names = ["brainstorming", "healthy", "commit-messages"]
        assert listflags.flagged(names, rows) == [
            "flagged: brainstorming Q# · commit-messages MP"]
        # 25 is exactly "flagged: brainstorming Q#".
        assert listflags.flagged(names, rows, 25) == [
            "flagged: brainstorming Q#", "         commit-messages MP"]
        assert listflags.flagged(names, rows, 46) == [
            "flagged: brainstorming Q# · commit-messages MP"]
        assert listflags.flagged(names, rows, 45) == [
            "flagged: brainstorming Q#", "         commit-messages MP"]

    def test_flagged_of_nothing_is_no_lines(self):
        assert listflags.flagged(["a", "b"], [[], []]) == []

    def test_flagged_refuses_names_and_rows_out_of_step(self):
        with pytest.raises(ValueError):
            listflags.flagged(["a"], [[], [("pinned", "pinned")]])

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
