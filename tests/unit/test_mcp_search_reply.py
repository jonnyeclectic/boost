# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""boost_search's two replies that read as something they are not.

A search narrowed by ``tap``/``owner`` that found nothing answered exactly as
a whole-catalogue miss does, and pointed at GitHub — while the taps the filter
left out, which may well hold the answer, were never read. And rows the dense
index returned alone (no keyword matched) came back under "(ranked by Claude
relevance)", the shape of a confident answer, when they are only the nearest
by meaning. `boost search` says both; these pin what boost_search says.
"""
from __future__ import annotations

import pytest

from boost_cli.core import mcp, rag

#: The unfiltered miss, unchanged by the filter branch.
MISS = ("no skills, rules or workflows match %s — call boost_discover_github "
        "with the same query to search GitHub for skill registries nobody "
        "here has tapped")

#: The line under a dense-only page.
MEANING = ("\n(no keyword in the query matched any item in the taps searched, "
           "so these rows are only the nearest by meaning, not matches — read "
           "one before acting on it, and treat the search as a miss if none "
           "fits.)")


class TestAFilteredMissNamesTheFilter:
    def test_a_tap_filter(self):
        assert mcp.no_results("magento", tapped=20, kept=1,
                              tap="anthropics/skills") == (
            "no skills, rules or workflows from tap 'anthropics/skills' match "
            "'magento' — the filter left 19 of 20 tapped registries "
            "unsearched; call boost_search again without \"tap\" to search "
            "the rest")

    def test_an_owner_filter(self):
        assert mcp.no_results("magento", tapped=4, kept=2,
                              owner="anthropics") == (
            "no skills, rules or workflows by owner 'anthropics' match "
            "'magento' — the filter left 2 of 4 tapped registries "
            "unsearched; call boost_search again without \"owner\" to search "
            "the rest")

    def test_both_filters_name_both_arguments(self):
        assert mcp.no_results("magento", tapped=3, kept=1, tap="skills",
                              owner="anthropics") == (
            "no skills, rules or workflows from tap 'skills' by owner "
            "'anthropics' match 'magento' — the filter left 2 of 3 tapped "
            "registries unsearched; call boost_search again without \"tap\" "
            "and \"owner\" to search the rest")

    def test_one_tapped_registry_is_singular(self):
        # kept 0: the filter selected only boost's own tap.
        assert mcp.no_results("q", tapped=1, kept=0, tap="boost/builtin") == (
            "no skills, rules or workflows from tap 'boost/builtin' match "
            "'q' — the filter left 1 of 1 tapped registry unsearched; call "
            "boost_search again without \"tap\" to search the rest")

    def test_it_does_not_send_the_agent_to_github(self):
        reply = mcp.no_results("magento", tapped=20, kept=1, tap="a/b")
        assert "boost_discover_github" not in reply
        assert "GitHub" not in reply

    def test_a_filter_that_kept_every_tap_is_a_plain_miss(self):
        # Nothing was left out, so "the rest" does not exist: the whole
        # catalogue was read, and GitHub is the next place to look.
        assert mcp.no_results("q", tapped=2, kept=2, tap="a") == MISS % "'q'"

    def test_no_filter_is_a_plain_miss(self):
        assert mcp.no_results("q", tapped=2) == MISS % "'q'"
        assert mcp.no_results("q", tapped=2, kept=None, tap=None) == \
            MISS % "'q'"

    def test_a_count_without_a_filter_is_a_plain_miss(self):
        assert mcp.no_results("q", tapped=2, kept=1) == MISS % "'q'"

    def test_a_filter_without_a_count_is_a_plain_miss(self):
        assert mcp.no_results("q", tapped=2, tap="a") == MISS % "'q'"

    def test_nothing_tapped_is_still_the_setup_state(self):
        reply = mcp.no_results("q", tapped=0, kept=0, tap="boost/builtin")
        assert reply == mcp.no_results("q", tapped=0)
        assert "boost tap --defaults" in reply

    @pytest.mark.parametrize("kw", [
        {"dropped": ["C++"]}, {"ignored": True},
        {"config_error": "config.json is not valid JSON"}])
    def test_nothing_searched_outranks_the_filter(self, kw):
        # Nothing was searched in those branches, so the filter is not why
        # the page is empty.
        plain = mcp.no_results("C++", tapped=4, **kw)
        assert mcp.no_results("C++", tapped=4, kept=1, tap="a/b", **kw) == plain

    def test_the_filter_values_are_bounded(self):
        huge = "x" * 100000
        reply = mcp.no_results("q", tapped=4, kept=1, tap=huge, owner=huge)
        assert len(reply) < 2 * mcp.QUERY_ECHO_CHARS + 400

    def test_the_query_is_bounded(self):
        reply = mcp.no_results("word " * 40000, tapped=4, kept=1, tap="a/b")
        assert len(reply) < mcp.QUERY_ECHO_CHARS + 400


class TestTheMeaningOnlyNote:
    def test_dense_alone_after_the_keyword_index_answered_nothing(self):
        assert mcp.meaning_only_note("asdfghjkl qwertyuiop",
                                     rag.DENSE_ONLY_ENGINE,
                                     keyword_index=True) == MEANING

    @pytest.mark.parametrize("engine", [
        "hybrid RRF (BM25 + dense)", "BM25 full-content", rag.LLM_RANKER, ""])
    def test_any_other_engine_says_nothing(self, engine):
        assert mcp.meaning_only_note("asdf", engine, keyword_index=True) == ""

    def test_no_keyword_index_says_nothing(self):
        # Dense answered alone because no BM25 index exists, not because no
        # keyword matched one: "no keyword matched" would be a claim about a
        # search that never ran.
        assert mcp.meaning_only_note("asdf", rag.DENSE_ONLY_ENGINE,
                                     keyword_index=False) == ""

    @pytest.mark.parametrize("query", ["代码审查", "R 代码", "kubernetes оператор"])
    def test_a_script_the_index_cannot_read_says_nothing(self, query):
        # BM25 keeps ASCII runs only, so such a query always reaches dense
        # alone, and its relevant top hit is no keyboard mash.
        assert mcp.meaning_only_note(query, rag.DENSE_ONLY_ENGINE,
                                     keyword_index=True) == ""

    def test_non_ascii_that_is_not_a_letter_still_gets_it(self):
        # A dash or a non-ASCII digit is not a word in a script.
        assert mcp.meaning_only_note("asdf — ٣", rag.DENSE_ONLY_ENGINE,
                                     keyword_index=True) == MEANING


class TestTheDescriptionNamesBothReplies:
    @pytest.mark.parametrize("ai_on", [True, False])
    def test_tools_list_names_them(self, ai_on):
        from boost_cli.commands import configuration
        desc = configuration._search_description(ai_on)
        assert ("Narrowed by \"tap\" or \"owner\", an empty reply says only "
                "those taps were read and which argument to drop to search "
                "the rest." in desc)
        assert ("When no keyword in the query matched anything in the taps "
                "searched, the rows that come back carry a line saying they "
                "are only the nearest by meaning, not matches." in desc)

    def test_the_registered_spec_carries_it(self):
        from boost_cli.commands import configuration
        spec = next(s for s in configuration.REGISTRY.specs()
                    if s["name"] == "boost_search")
        assert "nearest by meaning" in spec["description"]
        assert "which argument to drop" in spec["description"]


def _hit(name: str) -> dict:
    return {"entry": {"name": name, "kind": "skill", "description": "d",
                      "tap": "a/x"}, "score": 1.0, "snippet": ""}


class TestSearchReportsTheRetrievalEngine:
    """`rag.search` returns the rerank's label; the engine under it is what
    says whether any keyword matched, so it is reported beside it."""

    @pytest.fixture()
    def llm(self, sandbox, monkeypatch):
        monkeypatch.setenv("BOOST_NO_RERANK_CACHE", "1")
        monkeypatch.setattr(rag.ai, "available", lambda: True)
        monkeypatch.setattr(rag.ai, "ask", lambda *a, **k: '["b", "a"]')

    def test_unscoped_under_an_llm_rerank(self, llm, monkeypatch):
        monkeypatch.setattr(rag, "retrieve_any", lambda *a, **k: (
            [_hit("a"), _hit("b")], rag.DENSE_ONLY_ENGINE))
        seen: dict = {}
        result = rag.search("q", report=seen)
        assert result is not None
        hits, label = result
        assert label == rag.LLM_RANKER
        assert [h["entry"]["name"] for h in hits] == ["b", "a"]
        assert seen == {"engine": rag.DENSE_ONLY_ENGINE}

    def test_scoped_under_an_llm_rerank(self, llm, monkeypatch):
        monkeypatch.setattr(rag, "retrieve_filtered", lambda *a, **k: (
            [_hit("a")], "hybrid RRF (BM25 + dense)", 60, False))
        seen: dict = {}
        result = rag.search("q", entries=[_hit("a")["entry"]], report=seen)
        assert result is not None
        assert result[1] == rag.LLM_RANKER
        assert seen == {"engine": "hybrid RRF (BM25 + dense)"}

    def test_without_smart(self, sandbox, monkeypatch):
        monkeypatch.setattr(rag, "retrieve_any", lambda *a, **k: (
            [_hit("a")], "BM25 full-content"))
        seen: dict = {}
        result = rag.search("q", smart=False, report=seen)
        assert result is not None
        assert result[1] == "BM25 full-content"
        assert seen == {"engine": "BM25 full-content"}

    def test_no_index_reports_nothing(self, sandbox, monkeypatch):
        monkeypatch.setattr(rag, "retrieve_any", lambda *a, **k: (None, ""))
        seen: dict = {}
        assert rag.search("q", report=seen) is None
        assert seen == {}


class TestBoostSearchSaysNoKeywordMatched:
    """Through the registry's handler, as the server dispatches a call."""

    ENTRIES = (_hit("a"), _hit("b"))

    def _call(self, monkeypatch, *, engine, query="asdfghjkl qwertyuiop",
              llm=True, keyword_index=True):
        from boost_cli.commands import configuration
        monkeypatch.setenv("BOOST_NO_RERANK_CACHE", "1")
        if llm:
            monkeypatch.setattr(rag.ai, "available", lambda: True)
            monkeypatch.setattr(rag.ai, "ask", lambda *a, **k: '["b", "a"]')
        monkeypatch.setattr(configuration.rag, "ensure", lambda: keyword_index)
        monkeypatch.setattr(rag, "retrieve_any",
                            lambda *a, **k: (list(self.ENTRIES), engine))
        monkeypatch.setattr(
            configuration.registry, "list_taps",
            lambda: [configuration.registry.Tap(name="a/x",
                                                url="https://x/a/x")])
        monkeypatch.setattr(configuration.catalog, "load_tap", lambda _t: [])
        text, err = configuration.REGISTRY.call("boost_search",
                                                {"query": query})
        assert err is False
        assert text is not None
        return text

    def _reply(self, order, ranking, meaning=""):
        return "\n".join([
            *("%s — d (a/x)" % n for n in order),
            "\n(none of these are installed on this machine.)",
            ranking, *([meaning] if meaning else []),
            "\n" + mcp.reach_note(1)])

    def test_under_an_llm_rerank(self, sandbox, monkeypatch):
        # The finding itself: Claude ordered the rows, and nothing said that
        # no keyword had matched any of them.
        assert self._call(monkeypatch, engine=rag.DENSE_ONLY_ENGINE) == \
            self._reply(["b", "a"], "\n(ranked by Claude relevance)", MEANING)

    def test_without_ai(self, sandbox, monkeypatch):
        text = self._call(monkeypatch, engine=rag.DENSE_ONLY_ENGINE,
                          llm=False)
        from boost_cli.commands import configuration
        assert text == self._reply(
            ["a", "b"], configuration._ranking_note(rag.DENSE_ONLY_ENGINE),
            MEANING)

    def test_a_keyword_match_gets_no_line(self, sandbox, monkeypatch):
        assert self._call(monkeypatch, engine="hybrid RRF (BM25 + dense)") == \
            self._reply(["b", "a"], "\n(ranked by Claude relevance)")

    def test_no_keyword_index_gets_no_line(self, sandbox, monkeypatch):
        text = self._call(monkeypatch, engine=rag.DENSE_ONLY_ENGINE,
                          keyword_index=False)
        assert "nearest by meaning" not in text
        assert text == self._reply(["b", "a"], "\n(ranked by Claude relevance)")

    def test_a_query_in_another_script_gets_no_line(self, sandbox,
                                                    monkeypatch):
        text = self._call(monkeypatch, engine=rag.DENSE_ONLY_ENGINE,
                          query="代码审查")
        assert text == self._reply(["b", "a"], "\n(ranked by Claude relevance)")

    def test_a_filtered_search_claims_only_the_taps_it_read(self, sandbox,
                                                            monkeypatch):
        # With vectors built a filtered search is never empty, so it is this
        # line, not the filtered miss, that answers a keyword the taps left
        # out do hold — and it must not say the keyword matched nothing.
        from boost_cli.commands import configuration
        monkeypatch.setenv("BOOST_NO_RERANK_CACHE", "1")
        monkeypatch.setattr(rag.ai, "available", lambda: True)
        monkeypatch.setattr(rag.ai, "ask", lambda *a, **k: '["b", "a"]')
        monkeypatch.setattr(configuration.rag, "ensure", lambda: True)
        monkeypatch.setattr(rag, "retrieve_filtered", lambda *a, **k: (
            list(self.ENTRIES), rag.DENSE_ONLY_ENGINE, 60, False))
        monkeypatch.setattr(
            configuration.registry, "list_taps",
            lambda: [configuration.registry.Tap(name=n, url="https://x/" + n)
                     for n in ("a/x", "b/y")])
        monkeypatch.setattr(configuration.catalog, "load_tap", lambda _t: [])
        text, err = configuration.REGISTRY.call(
            "boost_search", {"query": "jira", "tap": "a/x"})
        assert err is False
        assert text == "\n".join([
            "b — d (a/x)", "a — d (a/x)",
            "\n(none of these are installed on this machine.)",
            "\n(ranked by Claude relevance)", MEANING,
            "\n" + mcp.reach_note(2, kept=1)])
        assert "in the taps searched" in MEANING
        assert mcp.reach_note(2, kept=1).startswith("searched 1 tapped ")
