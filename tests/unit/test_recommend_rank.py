# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: `core.recommend.rank` scores each distinct skill once.

A distinct skill is one content digest (``entry["content"]``); a row without
one is only ever itself (CLAUDE.md, "two identities"). A name's row is its
best skill, never the sum of every skill that shares the name.
"""
from __future__ import annotations

import pytest

from boost_cli.core import recommend, util


def _e(name, desc, *, tap="t/a", rel=None, content="", curated=False,
       kind="skill", meta=None):
    rel = rel if rel is not None else "skills/%s" % name
    e = {"name": name, "description": desc, "tap": tap, "rel_dir": rel,
         "skill_md": rel + "/SKILL.md", "kind": kind, "version": "1.0",
         "meta": meta or {}}
    if content:
        e["content"] = content
    if curated:
        e["curated"] = True
    return e


def _scores(ranked):
    return [(r["entry"]["name"], r["score"]) for r in ranked]


class TestCopies:
    def test_five_copies_of_one_digest_score_as_one(self):
        one = [_e("gen", "python advice", content="d1")]
        five = [_e("gen", "python advice", rel=rel, content="d1")
                for rel in ("skills/gen", "p/a/skills/gen", "p/b/skills/gen",
                            "p/c/skills/gen", "p/d/skills/gen")]
        assert (_scores(recommend.rank(["python"], five))
                == _scores(recommend.rank(["python"], one)))

    def test_a_better_unique_match_outranks_a_mirrored_one(self):
        rows = [_e("gen", "python advice", rel="c%d/gen" % i, content="d1")
                for i in range(5)]
        rows.append(_e("fastapi-expert", "fastapi with pytest in python",
                       tap="t/b", content="d2"))
        ranked = recommend.rank(["fastapi", "pytest", "python"], rows)
        assert [r["entry"]["name"] for r in ranked] == ["fastapi-expert", "gen"]

    def test_copies_across_taps_are_one_skill_too(self):
        rows = [_e("gen", "python advice", tap="t/%s" % t, content="d1")
                for t in "abc"]
        single = recommend.rank(["python"], rows[:1])
        assert _scores(recommend.rank(["python"], rows)) == _scores(single)

    def test_a_copy_scoring_higher_sets_the_keyword_score(self):
        # catalog.search adds 3 for a curated row: a curated copy's score is
        # the unit's, not the sum of both copies.
        plain = _e("gen", "python advice", tap="t/a", content="d1")
        cur = _e("gen", "python advice", tap="t/b", content="d1", curated=True)
        alone = recommend.rank(["python"], [cur])[0]["score"]
        both = recommend.rank(["python"], [plain, cur])
        assert both[0]["score"] == alone
        assert both[0]["entry"] is cur


class TestDigestless:
    def test_two_rows_without_a_digest_never_merge(self):
        a = _e("alpha", "python advice", rel="skills/alpha")
        b = _e("beta", "python advice", rel="skills/beta")
        ranked = recommend.rank(["python"], [a, b])
        assert sorted(r["entry"]["name"] for r in ranked) == ["alpha", "beta"]
        assert ranked[0]["score"] == ranked[1]["score"] > 0

    def test_same_name_without_digests_is_its_best_row_not_the_sum(self):
        a = _e("gen", "python advice", rel="x/gen")
        b = _e("gen", "python advice", rel="y/gen")
        alone = recommend.rank(["python"], [a])[0]["score"]
        ranked = recommend.rank(["python"], [a, b])
        assert _scores(ranked) == [("gen", alone)]

    def test_a_missing_digest_does_not_join_a_present_one(self):
        # Two absences never match, and an absence never matches a digest:
        # the row with none stays its own skill.
        a = _e("gen", "python advice", rel="x/gen", content="d1")
        b = _e("gen", "python advice", rel="y/gen")
        alone = recommend.rank(["python"], [a])[0]["score"]
        assert _scores(recommend.rank(["python"], [a, b])) == [("gen", alone)]


class TestOneRowPerName:
    def test_homonyms_are_not_added_together(self):
        # A name shipped as three different skills (translations, say) is
        # as strong as its best one, not as three of them.
        rows = [_e("py", "python advice %s" % lang, rel="docs/%s/py" % lang,
                   content="d-%s" % lang) for lang in ("en", "es", "ja")]
        alone = recommend.rank(["python"], rows[:1])[0]["score"]
        assert _scores(recommend.rank(["python"], rows)) == [("py", alone)]

    def test_because_names_only_what_the_shown_skill_matched(self):
        strong = _e("tool", "fastapi and pytest", rel="a/tool", content="d1")
        other = _e("tool", "python only", rel="b/tool", content="d2")
        ranked = recommend.rank(["fastapi", "pytest", "python"],
                                [strong, other])
        assert len(ranked) == 1
        assert ranked[0]["entry"] is strong
        assert ranked[0]["because"] == {"fastapi", "pytest"}

    def test_scores_sum_across_keywords(self):
        e = _e("tool", "fastapi and pytest", content="d1")
        each = [recommend.rank([kw], [e])[0]["score"]
                for kw in ("fastapi", "pytest")]
        both = recommend.rank(["fastapi", "pytest"], [e])[0]["score"]
        assert both == sum(each) and min(each) > 0

    def test_a_keyword_the_row_does_not_mention_scores_nothing(self):
        # `ci` inside "recipes" is a substring hit for catalog.search and not
        # a reason: mentions_keyword filters it, as cmd_recommend always did.
        e = _e("pasta", "delicious recipes", content="d1")
        assert recommend.rank(["ci"], [e]) == []


class TestOrderAndBonus:
    def test_curated_adds_the_bonus_once(self):
        e = _e("gen", "python advice", content="d1")
        c = _e("gen", "python advice", content="d1", curated=True)
        base = recommend.rank(["python"], [c])[0]["score"]
        plain = recommend.rank(["python"], [e])[0]["score"]
        # +3 is catalog.search's own curated tiebreak, +10 recommend's bonus.
        assert base - plain == 3 + recommend.CURATED_BONUS
        assert recommend.CURATED_BONUS == 10

    def test_ties_sort_by_name(self):
        rows = [_e(n, "python advice", content="d-" + n) for n in ("b", "a", "c")]
        assert [r["entry"]["name"] for r in recommend.rank(["python"], rows)] \
            == ["a", "b", "c"]

    def test_higher_score_first(self):
        hi = _e("zz", "python with pytest", content="d1")
        lo = _e("aa", "python", content="d2")
        ranked = recommend.rank(["python", "pytest"], [lo, hi])
        assert [r["entry"]["name"] for r in ranked] == ["zz", "aa"]
        assert ranked[0]["score"] > ranked[1]["score"]

    def test_excluded_names_are_left_out(self):
        rows = [_e("a", "python", content="d1"), _e("b", "python", content="d2")]
        ranked = recommend.rank(["python"], rows, exclude=frozenset({"a"}))
        assert [r["entry"]["name"] for r in ranked] == ["b"]

    def test_no_keywords_no_rows(self):
        assert recommend.rank([], [_e("a", "python", content="d1")]) == []


class TestRepresentative:
    def test_the_shallowest_copy_in_a_tap_is_shown(self):
        rows = [_e("gen", "python", rel=rel, content="d1")
                for rel in ("plugins/a/skills/gen", "skills/gen",
                            "plugins/b/skills/gen")]
        assert recommend.rank(["python"], rows)[0]["entry"]["rel_dir"] \
            == "skills/gen"

    def test_equal_depth_breaks_on_the_path(self):
        rows = [_e("gen", "python", rel=rel, content="d1")
                for rel in ("z/gen", "a/gen")]
        assert recommend.rank(["python"], rows)[0]["entry"]["rel_dir"] == "a/gen"

    def test_across_taps_the_curated_copy_wins_then_the_tap_name(self):
        rows = [_e("gen", "python", tap="z/z", content="d1"),
                _e("gen", "python", tap="a/a", content="d1")]
        assert recommend.rank(["python"], rows)[0]["entry"]["tap"] == "a/a"
        rows.append(_e("gen", "python", tap="m/m", content="d1", curated=True))
        assert recommend.rank(["python"], rows)[0]["entry"]["tap"] == "m/m"

    def test_a_tie_between_homonyms_is_decided_the_same_way_every_run(self):
        a = _e("gen", "python", tap="t/b", content="d1")
        b = _e("gen", "python", tap="t/a", content="d2")
        for rows in ([a, b], [b, a]):
            assert recommend.rank(["python"], rows)[0]["entry"]["tap"] == "t/a"

    def test_kinds_with_one_digest_stay_two_items(self):
        # A skill and a workflow saying the same thing install as two kinds
        # (catalog.one_content); one name still shows one row.
        s = _e("gen", "python", kind="skill", content="d1")
        w = _e("gen", "python", kind="workflow", rel="agents", content="d1")
        ranked = recommend.rank(["python"], [w, s])
        assert len(ranked) == 1


@pytest.mark.parametrize("kw", ["python", "pytest"])
def test_a_row_is_counted_once_per_keyword(kw):
    # The same dict returned by two keyword searches is one row.
    e = _e("tool", "python with pytest", content="d1")
    single = recommend.rank([kw], [e])[0]["score"]
    assert recommend.rank([kw, kw], [e])[0]["score"] == single


class TestInstallArgs:
    """`install_args` names the row it is given, in words install accepts."""

    def test_a_name_only_one_row_has_is_bare(self):
        e = _e("solo", "x", content="d1")
        assert recommend.install_args(e, [e, _e("other", "y")]) == "solo"

    def test_identical_copies_in_one_tap_stay_bare(self):
        # resolve_one picks the shallowest of rows that render alike.
        rows = [_e("gen", "x", rel=rel, content="d1")
                for rel in ("plugins/a/skills/gen", "skills/gen")]
        assert recommend.install_args(rows[1], rows) == "gen"

    def test_a_deeper_identical_copy_is_named_by_path(self):
        # Bare `gen` installs skills/gen, which is not this row.
        rows = [_e("gen", "x", rel=rel, content="d1")
                for rel in ("plugins/a/skills/gen", "skills/gen")]
        assert recommend.install_args(rows[0], rows) == (
            "t/a:gen --path plugins/a/skills/gen")

    def test_one_digest_under_two_frontmatters_names_the_copy(self):
        # The fastapi-pro shape: install calls these "5 different skills".
        a = _e("fp", "x", rel="skills/fp", content="d1", meta={"risk": "low"})
        b = _e("fp", "x", rel="plugins/p/skills/fp", content="d1",
               meta={"metadata": {"aas-risk": "low"}})
        assert recommend.install_args(a, [a, b]) == "t/a:fp --path skills/fp"

    def test_one_digest_across_taps_is_bare_for_the_copy_install_picks(self):
        a = _e("gen", "x", tap="t/a", content="d1")
        b = _e("gen", "x", tap="t/b", content="d1")
        assert recommend.install_args(a, [a, b]) == "gen"
        # ...and qualified for the copy it does not pick.
        assert recommend.install_args(b, [a, b]) == "t/b:gen"

    def test_different_skills_in_two_taps_are_tap_qualified(self):
        a = _e("gen", "one", tap="t/a", content="d1")
        b = _e("gen", "two", tap="t/b", content="d2")
        assert recommend.install_args(a, [a, b]) == "t/a:gen"
        assert recommend.install_args(b, [a, b]) == "t/b:gen"

    def test_digestless_copies_in_two_taps_are_never_assumed_equal(self):
        a = _e("gen", "x", tap="t/a")
        b = _e("gen", "x", tap="t/b")
        assert recommend.install_args(a, [a, b]) == "t/a:gen"

    def test_both_ambiguities_at_once_take_tap_and_path(self):
        a = _e("gen", "one", tap="t/a", rel="skills/gen", content="d1")
        a2 = _e("gen", "one!", tap="t/a", rel="docs/es/gen", content="d3")
        b = _e("gen", "two", tap="t/b", content="d2")
        assert recommend.install_args(a2, [a, a2, b]) == (
            "t/a:gen --path docs/es/gen")

    def test_a_path_with_a_space_is_quoted(self):
        a = _e("gen", "one", rel="my skills/gen", content="d1")
        b = _e("gen", "two", rel="other/gen", content="d2")
        assert recommend.install_args(a, [a, b]) == (
            "t/a:gen --path " + util.shell_arg("my skills/gen"))
        assert util.shell_arg("my skills/gen") != "my skills/gen"

    def test_a_row_at_the_tap_root_is_named_with_a_dot(self):
        a = _e("gen", "one", rel="", content="d1")
        b = _e("gen", "two", rel="sub/gen", content="d2")
        assert recommend.install_args(a, [a, b]) == "t/a:gen --path ."

    def test_the_pool_decides_ambiguity_not_the_shown_rows(self):
        a = _e("gen", "one", tap="t/a", content="d1")
        b = _e("gen", "two", tap="t/b", content="d2")
        assert recommend.install_args(a, [a]) == "gen"
        assert recommend.install_args(a, [a, b]) == "t/a:gen"


class TestWhatOneSkillIs:
    """Pins that copies are collapsed by digest (and kind), not merely
    out-voted by the name: one skill's copies pool their keyword matches."""

    def test_copies_of_one_digest_pool_what_their_frontmatter_matched(self):
        # Same name, description and body (one digest); frontmatter differs,
        # so each copy's searchable text matches a different keyword.
        a = _e("tool", "general advice", rel="a/tool", content="d1",
               meta={"tags": ["fastapi"]})
        b = _e("tool", "general advice", rel="b/tool", content="d1",
               meta={"tags": ["pytest"]})
        each = [recommend.rank([kw], [a, b])[0]["score"]
                for kw in ("fastapi", "pytest")]
        ranked = recommend.rank(["fastapi", "pytest"], [a, b])
        assert ranked[0]["score"] == sum(each)
        assert ranked[0]["because"] == {"fastapi", "pytest"}

    def test_a_skill_and_a_workflow_of_one_digest_stay_two_items(self):
        s = _e("tool", "general advice", content="d1",
               meta={"tags": ["fastapi"]})
        w = _e("tool", "general advice", kind="workflow", rel="agents",
               content="d1", meta={"tags": ["pytest"]})
        best = max(recommend.rank(["fastapi"], [s])[0]["score"],
                   recommend.rank(["pytest"], [w])[0]["score"])
        ranked = recommend.rank(["fastapi", "pytest"], [s, w])
        assert [r["score"] for r in ranked] == [best]
        assert len(ranked[0]["because"]) == 1

    def test_a_row_that_does_not_mention_the_keyword_does_not_end_the_scan(
            self):
        # catalog.search ranks `pasta` (two substring hits for `ci`) first;
        # the honest match after it must still count.
        noise = _e("pasta", "recipes for decisions", content="d1")
        real = _e("zeta", "ci pipelines", content="d2")
        assert [r["entry"]["name"] for r in recommend.rank(["ci"],
                                                           [noise, real])] \
            == ["zeta"]

    def test_a_row_with_no_tap_sorts_first_and_does_not_raise(self):
        bare = _e("gen", "python", content="d1")
        del bare["tap"]
        tapped = _e("gen", "python", tap="0/x", content="d1")
        ranked = recommend.rank(["python"], [tapped, bare])
        assert "tap" not in ranked[0]["entry"]
