# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: `core.recommend.rank` scores each skill once, from its best copy.

One result per (kind, name). Its score is the score of its single strongest
copy (a copy scores what one row always scored: the sum of its keyword
matches, plus the curated bonus), so mirrors, vendored bundles and
translations under one name can no longer add up. The row shown — and the
install line printed for it — is that copy, and ``because`` is what that copy
matched. Equal copies keep the row recommend always showed: the first one
search returned.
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

    def test_same_name_without_digests_scores_once(self):
        # No digest to compare, and none needed: one name is one result,
        # scored by its best copy.
        a = _e("gen", "python advice", rel="x/gen")
        b = _e("gen", "python advice", rel="y/gen")
        alone = recommend.rank(["python"], [a])[0]["score"]
        assert alone > 0
        assert _scores(recommend.rank(["python"], [a, b])) == [("gen", alone)]

    def test_a_row_with_and_one_without_a_digest_score_once(self):
        a = _e("gen", "python advice", rel="x/gen", content="d1")
        b = _e("gen", "python advice", rel="y/gen")
        alone = recommend.rank(["python"], [a])[0]["score"]
        assert _scores(recommend.rank(["python"], [a, b])) == [("gen", alone)]


class TestOneRowPerName:
    def test_different_skills_sharing_a_name_do_not_add_up(self):
        # Translations differ in digest and share a name: the name scores
        # what its best one scores, however many languages it ships in.
        rows = [_e("py", "python advice %s" % lang, rel="docs/%s/py" % lang,
                   content="d-%s" % lang) for lang in ("en", "es", "ja")]
        each = [recommend.rank(["python"], [r])[0]["score"] for r in rows]
        assert min(each) > 0
        assert _scores(recommend.rank(["python"], rows)) == [("py", max(each))]

    def test_the_strongest_copy_is_scored_shown_and_explained(self):
        strong = _e("tool", "fastapi and pytest", rel="a/tool", content="d1")
        other = _e("tool", "python only", rel="b/tool", content="d2")
        kws = ["fastapi", "pytest", "python"]
        alone = recommend.rank(kws, [strong])[0]["score"]
        ranked = recommend.rank(kws, [other, strong])
        assert len(ranked) == 1
        assert ranked[0]["entry"] is strong
        assert ranked[0]["score"] == alone
        # What the shown copy matched, not what a copy it outscored did.
        assert ranked[0]["because"] == {"fastapi", "pytest"}

    def test_many_weak_copies_do_not_outrank_one_strong_skill(self):
        weak = [_e("gen", "python advice %d" % i, rel="v%d/gen" % i,
                   content="w%d" % i) for i in range(6)]
        strong = _e("fit", "fastapi with pytest in python", tap="t/b",
                    content="s1")
        ranked = recommend.rank(["fastapi", "pytest", "python"],
                                [*weak, strong])
        assert [r["entry"]["name"] for r in ranked] == ["fit", "gen"]
        assert ranked[1]["score"] == recommend.rank(
            ["fastapi", "pytest", "python"], weak[:1])[0]["score"]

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

    def test_ties_sort_by_name_across_keywords_too(self):
        # catalog.search already orders one keyword's ties by name; the sort
        # must also order names first found under different keywords.
        rows = [_e("zz", "python advice", content="d1"),
                _e("aa", "rust advice", content="d2")]
        ranked = recommend.rank(["python", "rust"], rows)
        assert ranked[0]["score"] == ranked[1]["score"]
        assert [r["entry"]["name"] for r in ranked] == ["aa", "zz"]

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
    """The row shown (and its JSON tap/rel_dir, and its install line) is the
    strongest copy; among equally strong copies, the one recommend always
    showed: the first row catalog.search returned for the name."""

    def test_the_first_copy_search_returns_is_shown(self):
        rows = [_e("gen", "python", rel=rel, content="d1")
                for rel in ("plugins/a/skills/gen", "skills/gen",
                            "plugins/b/skills/gen")]
        assert recommend.rank(["python"], rows)[0]["entry"] is rows[0]

    def test_a_curated_copy_is_shown_because_search_ranks_it_first(self):
        rows = [_e("gen", "python", tap="z/z", content="d1"),
                _e("gen", "python", tap="a/a", content="d1")]
        assert recommend.rank(["python"], rows)[0]["entry"] is rows[0]
        rows.append(_e("gen", "python", tap="m/m", content="d1", curated=True))
        assert recommend.rank(["python"], rows)[0]["entry"] is rows[2]

    def test_the_strongest_copy_wins_over_the_first_keywords_row(self):
        # `first` is what the first keyword's search returned; `late` scores
        # more, on two keywords, so `late` is the copy shown and installed.
        first = _e("tool", "fastapi", rel="a/tool", content="d1")
        late = _e("tool", "pytest and python", rel="b/tool", content="d2")
        kws = ["fastapi", "pytest", "python"]
        assert (recommend.rank(kws, [late])[0]["score"]
                > recommend.rank(kws, [first])[0]["score"])
        assert recommend.rank(kws, [late, first])[0]["entry"] is late
        assert recommend.rank(kws, [first, late])[0]["entry"] is late

    def test_equal_copies_keep_the_row_search_returned_first(self):
        # Equally strong copies: the one search returned first is shown, as
        # recommend always showed it, so the order the catalogue holds them
        # in decides, not anything about the copies.
        a = _e("tool", "fastapi pytest", rel="a/tool", content="d1")
        b = _e("tool", "fastapi pytest", rel="b/tool", content="d1")
        ranked = recommend.rank(["fastapi", "pytest"], [b, a])
        assert ranked[0]["entry"] is b
        assert recommend.rank(["fastapi", "pytest"], [a, b])[0]["entry"] is a

    def test_a_curated_copy_outscores_its_plain_twin(self):
        # The bonus is part of a copy's score, so the curated copy is the
        # strongest one: shown, and scored with the bonus once.
        plain = _e("gen", "python", tap="a/a", content="d1")
        cur = _e("gen", "python", tap="z/z", content="d1", curated=True)
        ranked = recommend.rank(["python"], [plain, cur])
        assert ranked[0]["entry"] is cur
        assert ranked[0]["score"] == recommend.rank(["python"],
                                                    [cur])[0]["score"]

    def test_a_skill_and_a_workflow_of_one_name_are_two_results(self):
        # One result per (kind, name): they install as two items in two
        # places (catalog.one_content), so neither stands in for the other.
        s = _e("gen", "python", kind="skill", content="d1")
        w = _e("gen", "python", kind="workflow", rel="agents", content="d1")
        ranked = recommend.rank(["python"], [w, s])
        assert sorted(r["entry"]["kind"] for r in ranked) == ["skill",
                                                              "workflow"]
        assert ranked[0]["score"] == ranked[1]["score"] > 0

    def test_equal_kinds_of_one_name_sort_by_kind(self):
        s = _e("gen", "python", kind="skill", content="d1")
        w = _e("gen", "python", kind="workflow", rel="agents", content="d1")
        r = _e("gen", "python", kind="rule", rel="rules", content="d1")
        for order in ([w, s, r], [r, w, s], [s, r, w]):
            assert [x["entry"]["kind"]
                    for x in recommend.rank(["python"], order)] == [
                "rule", "skill", "workflow"]

    def test_a_row_without_a_kind_is_a_skill(self):
        s = _e("gen", "python", kind="skill", content="d1")
        bare = _e("gen", "python advice for all", content="d2")
        del bare["kind"]
        ranked = recommend.rank(["python"], [s, bare])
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
    """Pins that a result is one copy, not a pool of them."""

    def test_copies_do_not_pool_what_their_frontmatter_matched(self):
        # Same name, description and body (one digest); frontmatter differs,
        # so each copy matches a different keyword. Neither copy matched
        # both, so the name scores one copy's match, not the two together.
        a = _e("tool", "general advice", rel="a/tool", content="d1",
               meta={"tags": ["fastapi"]})
        b = _e("tool", "general advice", rel="b/tool", content="d1",
               meta={"tags": ["pytest"]})
        each = {kw: recommend.rank([kw], [a, b])[0]["score"]
                for kw in ("fastapi", "pytest")}
        assert min(each.values()) > 0
        ranked = recommend.rank(["fastapi", "pytest"], [a, b])
        assert ranked[0]["score"] == max(each.values())
        assert ranked[0]["because"] in ({"fastapi"}, {"pytest"})

    def test_a_skill_and_a_workflow_each_score_their_own_match(self):
        s = _e("tool", "general advice", content="d1",
               meta={"tags": ["fastapi"]})
        w = _e("tool", "general advice", kind="workflow", rel="agents",
               content="d1", meta={"tags": ["pytest", "python"]})
        ranked = recommend.rank(["fastapi", "pytest", "python"], [s, w])
        got = {r["entry"]["kind"]: (r["score"], r["because"]) for r in ranked}
        assert got == {
            "skill": (recommend.rank(["fastapi"], [s])[0]["score"],
                      {"fastapi"}),
            "workflow": (recommend.rank(["pytest", "python"],
                                        [w])[0]["score"],
                         {"pytest", "python"})}
        assert [r["entry"]["kind"] for r in ranked] == ["workflow", "skill"]

    def test_a_row_that_does_not_mention_the_keyword_does_not_end_the_scan(
            self):
        # catalog.search ranks `pasta` (two substring hits for `ci`) first;
        # the honest match after it must still count.
        noise = _e("pasta", "recipes for decisions", content="d1")
        real = _e("zeta", "ci pipelines", content="d2")
        assert [r["entry"]["name"] for r in recommend.rank(["ci"],
                                                           [noise, real])] \
            == ["zeta"]

    def test_a_row_with_no_tap_does_not_raise(self):
        bare = _e("gen", "python", content="d1")
        del bare["tap"]
        tapped = _e("gen", "python", tap="0/x", content="d1")
        assert recommend.rank(["python"], [tapped, bare])[0]["entry"] is tapped
        assert recommend.rank(["python"], [bare, tapped])[0]["entry"] is bare
