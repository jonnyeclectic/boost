# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`rag.snippets_by_key`: the passage each search row matched on.

`boost search --json` carries it as `snippet`, so a script can see why a row
ranked where it did. The rows it attaches to are reordered by `--smart` and
narrowed by filters, and one name can be several rows, so the map is keyed by
the row (`rag.entry_key`), never by position or name.
"""
from __future__ import annotations

from boost_cli.core import rag


def _hit(name, tap, skill_md, snippet):
    return {"entry": {"name": name, "tap": tap, "skill_md": skill_md},
            "score": 1.0, "snippet": snippet}


class TestSnippetsByKey:
    def test_each_passage_is_keyed_by_its_row(self):
        hits = [_hit("a", "t/one", "a/SKILL.md", "alpha passage"),
                _hit("b", "t/two", "b/SKILL.md", "beta passage")]
        assert rag.snippets_by_key(hits) == {
            ("t/one", "a/SKILL.md"): "alpha passage",
            ("t/two", "b/SKILL.md"): "beta passage",
        }

    def test_two_rows_sharing_a_name_keep_their_own_passages(self):
        hits = [_hit("twin", "t/x", "a/twin/SKILL.md", "first copy"),
                _hit("twin", "t/x", "b/twin/SKILL.md", "second copy")]
        found = rag.snippets_by_key(hits)
        assert found[("t/x", "a/twin/SKILL.md")] == "first copy"
        assert found[("t/x", "b/twin/SKILL.md")] == "second copy"

    def test_line_breaks_and_runs_of_space_collapse_to_one_space(self):
        hits = [_hit("a", "t", "a.md", "  # Title\n\nKeep it\t in   step.\n")]
        assert rag.snippets_by_key(hits) == {("t", "a.md"): "# Title Keep it in step."}

    def test_a_hit_with_no_passage_has_no_key(self):
        hits = [_hit("a", "t", "a.md", ""),
                _hit("b", "t", "b.md", None),
                _hit("c", "t", "c.md", " \n\t "),
                {"entry": {"name": "d", "tap": "t", "skill_md": "d.md"},
                 "score": 1.0}]
        assert rag.snippets_by_key(hits) == {}

    def test_no_hits_is_an_empty_map(self):
        assert rag.snippets_by_key([]) == {}
