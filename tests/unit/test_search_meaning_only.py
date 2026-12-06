# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: a query no keyword matches must not read as a confident match.

Measured on a real 470-tap install with dense vectors built: `boost search
"asdfghjkl qwertyuiop" -k 3` printed three rows, "59 matches · ranked by dense
vectors", and -- piped, as an agent reads it -- "install: boost install
affaan-m/ECC:windows-desktop-e2e". `rag.retrieve_any` labels a result "dense
vectors" exactly when the BM25 index, which `cmd_search` always builds first,
matched nothing; k-NN then returns its whole pool whatever the query was.

BM25 returns zero rows for none of the 141 golden queries and for every
keyboard-mash query tried, so that label is a threshold-free signal. A typo
can still land well (`kubernets operater` finds `operating-kubernetes`), so
the rows stay: only the count line and the agent's next step change.
"""
from __future__ import annotations

import json

import pytest

from boost_cli.core import catalog, rag
from boost_cli.core import dense as dense_mod
from boost_cli.core import output as out

#: A query the fixture's BM25 index matches nothing for.
NONSENSE = "zzqxqzzqx"


def _hit(name: str, score: float = 1.0, tap: str = "t") -> dict:
    return {"entry": {"name": name, "tap": tap, "kind": "skill",
                      "skill_md": "skills/%s/SKILL.md" % name},
            "score": score, "snippet": ""}


class TestTheWording:
    def test_a_query_with_keywords_is_told_to_check_the_spelling(self):
        assert out.meaning_only_footer("asdfghjkl qwertyuiop", 3) == (
            "no keyword matched 'asdfghjkl qwertyuiop' — nearest 3 by "
            "meaning only; check the spelling")

    def test_a_query_with_nothing_searchable_is_not_told_to_respell(self):
        # `how to` reaches dense alone too: BM25 indexes neither word, so the
        # spelling is not what kept it from matching.
        assert out.meaning_only_footer("how to", 2, searchable=False) == (
            "no searchable keyword in 'how to' — nearest 2 by meaning only")

    def test_a_rerank_is_still_named(self):
        # The count line is the only place text output names its ranker; a
        # `--smart` rerank of a meaning-only pool must not lose it.
        assert out.meaning_only_footer(
            "q", 1, reranked_by="AI relevance (claude CLI)") == (
            "no keyword matched 'q' — nearest 1 by meaning only; check the "
            "spelling · ranked by AI relevance (claude CLI)")

    def test_the_next_step_can_drop_the_install_half(self):
        assert out.search_next_step("docx", "anthropics/skills",
                                    install=False) == (
            "read one: boost cat anthropics/skills:docx")

    def test_the_next_step_still_offers_install_by_default(self):
        assert out.search_next_step("docx", "anthropics/skills") == (
            "read one: boost cat anthropics/skills:docx · install: boost "
            "install anthropics/skills:docx (--local for this repository "
            "only)")


class TestTheLabelIsTheSignal:
    """`cmd_search` keys on the label, so the label must mean exactly this."""

    @staticmethod
    def _wire(monkeypatch, bm25, dense_hits, bm25_ready=True):
        monkeypatch.setattr(rag, "ready", lambda: bm25_ready)
        monkeypatch.setattr(rag, "retrieve", lambda *_a, **_k: list(bm25))
        monkeypatch.setattr(dense_mod, "ready", lambda: True)
        monkeypatch.setattr(dense_mod, "retrieve",
                            lambda *_a, **_k: list(dense_hits))

    def test_a_built_index_that_matched_nothing_leaves_dense_alone(
            self, monkeypatch):
        # Unpinned until now: the dense-alone test elsewhere has no BM25
        # index at all, which is the case `cmd_search` never reaches.
        self._wire(monkeypatch, [], [_hit("d")])
        hits, label = rag.retrieve_any("q")
        assert [h["entry"]["name"] for h in hits] == ["d"]
        assert label == rag.DENSE_ONLY_ENGINE == "dense vectors"

    def test_a_keyword_match_is_never_labelled_dense_alone(self, monkeypatch):
        self._wire(monkeypatch, [_hit("b")], [_hit("d")])
        _hits, label = rag.retrieve_any("q")
        assert label != rag.DENSE_ONLY_ENGINE


def _dense_answers(monkeypatch, hits: list[dict]) -> None:
    """A built dense store, without sqlite-vec: k-NN answers ``hits``."""
    monkeypatch.setattr(dense_mod, "ready", lambda: True)
    monkeypatch.setattr(dense_mod, "retrieve",
                        lambda *_a, **_k: [dict(h) for h in hits])


def _fixture_hits() -> list[dict]:
    """Every fixture entry as a k-NN neighbour, best first."""
    return [{"entry": e, "score": 0.7 - i / 100, "snippet": ""}
            for i, e in enumerate(catalog.all_entries())]


@pytest.fixture
def knn(tapped, monkeypatch):
    """The fixture tap with a dense store answering every entry."""
    monkeypatch.setattr(catalog, "_ALL_ENTRIES", None)
    hits = _fixture_hits()
    assert 2 <= len(hits) < 60, "the under-cap cases need a small pool"
    _dense_answers(monkeypatch, hits)
    return hits


class TestTheSearch:
    def test_no_keyword_match_says_so_instead_of_counting(self, boost, knn):
        r = boost("search", NONSENSE)
        shown = min(15, len(knn))
        assert ("no keyword matched %r — nearest %d by meaning only; check "
                "the spelling" % (NONSENSE, shown)) in " ".join(r.out.split())
        assert "matches ·" not in r.out
        assert "ranked by" not in r.out
        # The rows and the discover line are unchanged.
        assert knn[0]["entry"]["name"] in r.out
        assert "`boost discover <terms>`" in " ".join(r.out.split())

    def test_the_agent_is_told_to_read_not_to_install(self, boost, knn):
        r = boost("search", NONSENSE)
        top = knn[0]["entry"]
        assert ("  read one: boost cat %s:%s" % (top["tap"], top["name"])
                in r.err.splitlines())
        assert "install:" not in r.err

    def test_a_full_pool_is_not_called_top_of_retrieved(self, boost, tapped,
                                                        monkeypatch):
        # k-NN fills the pool, so the cap branch is the common one on a real
        # install (`zzqxqzzqx`: "top 3 of 60+ retrieved"). It is replaced too.
        _dense_answers(monkeypatch, [_hit("n%02d" % i, 1 - i / 100,
                                          tap="fixture-tap")
                                     for i in range(60)])
        r = boost("search", NONSENSE, "-k", "3")
        assert ("no keyword matched %r — nearest 3 by meaning only; check "
                "the spelling" % NONSENSE) in " ".join(r.out.split())
        assert "retrieved" not in r.out
        assert "install:" not in r.err

    def test_a_script_the_index_cannot_read_keeps_the_count_and_install(
            self, boost, knn):
        # BM25 keeps ASCII runs only, so a Chinese query always reaches dense
        # alone. That is the index's blind spot, not a sign nothing matched:
        # `小红书笔记` got a relevant top hit, so it keeps today's count line
        # and the install half of the hint.
        r = boost("search", "小红书笔记")
        flat = " ".join(r.out.split())
        assert "by meaning only" not in flat
        assert "matches" in flat or "retrieved" in flat
        assert "install:" in r.err

    def test_a_query_of_common_words_is_not_told_to_respell(self, boost, knn):
        r = boost("search", "how", "to")
        flat = " ".join(r.out.split())
        assert "no searchable keyword in 'how to' — nearest" in flat
        assert "check the spelling" not in flat

    def test_a_rerank_keeps_its_name(self, boost, knn, monkeypatch):
        from boost_cli.core import ai
        names = [h["entry"]["name"] for h in knn[:2]][::-1]

        def ask(*_a, **_k):
            ai._last_route = "gemini CLI"
            return json.dumps(names)
        monkeypatch.delenv("BOOST_NO_AI", raising=False)
        monkeypatch.setattr("boost_cli.core.ai.available", lambda: True)
        monkeypatch.setattr("boost_cli.core.ai.has_cli", lambda: True)
        monkeypatch.setattr("boost_cli.core.ai.ask", ask)
        r = boost("search", NONSENSE, "--smart")
        flat = " ".join(r.out.split())
        assert "by meaning only; check the spelling · ranked by AI " \
               "relevance (gemini CLI)" in flat

    def test_the_line_fits_a_narrow_pane(self, boost, knn, monkeypatch):
        monkeypatch.setenv("COLUMNS", "40")
        r = boost("search", NONSENSE)
        lines = r.out.splitlines()
        # Whole lines, indent included: `out.info` adds two columns that the
        # wrap has to budget for.
        start = next(i for i, ln in enumerate(lines) if "no keyword" in ln)
        assert "check the spelling" not in lines[start], \
            "the fixture line must actually wrap at 40 columns"
        for line in lines[start:start + 3]:
            assert out.visible_len(line) <= 40, line

    def test_json_is_unchanged(self, boost, knn):
        r = boost("search", NONSENSE, "--json")
        data = json.loads(r.out)
        assert [d["name"] for d in data] == [
            h["entry"]["name"] for h in knn[:15]]
        assert {d["ranker"] for d in data} == {"dense vectors"}
        assert r.err == ""

    def test_a_keyword_match_keeps_the_count_and_the_install(self, boost,
                                                             knn):
        # The same dense store, a query BM25 matches: fused, counted, and
        # the agent is offered the install as before.
        r = boost("search", "commit")
        assert "· ranked by hybrid RRF (BM25 + dense)" in r.out
        assert "no keyword matched" not in r.out
        assert "install: boost install fixture-tap:" in r.err
