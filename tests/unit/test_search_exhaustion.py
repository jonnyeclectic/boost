# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: whether rows exist past a search page, from the engines.

``boost search`` and :func:`rag.retrieve_filtered` read a page shorter than
``k`` as the engines running out. A page loses rows after the engines answer,
to the byte-identical dedupe and to ``--collapse-near-duplicates``, so that
read was wrong on three paths: a dense-only page of mirrors (every non-ASCII
query), a hybrid page whose BM25 side had few matches and whose dense side was
their mirrors, and a collapsed page. ``retrieve_any(..., report=)`` now says
``more`` from the engines' own lengths.
"""
from __future__ import annotations

import pytest

from boost_cli.core import rag


def _hit(name: str, tap: str = "t") -> dict:
    return {"entry": {"name": name, "tap": tap, "kind": "skill",
                      "skill_md": "skills/%s/SKILL.md" % name},
            "score": 1.0, "snippet": ""}


def _wire(monkeypatch, bm25_n, dense_n, *, copies=1, bm25_ready=True,
          reach=None, dense_cap=None, dense_from=0):
    """BM25 holds ``bm25_n`` distinct rows. Dense holds ``dense_n`` rows that
    are ``copies`` mirror-tap copies of each body in turn, so ``copies`` > 1
    collapses its page. Each engine answers at most the k it is asked for,
    and dense at most ``dense_cap``. ``reach(k)`` is what dense reports about
    its KNN for that k; None reports nothing, as an old stub would. Dense
    starts at body ``dense_from``, so a positive one holds bodies BM25 lacks."""
    from boost_cli.core import dense as dense_mod
    bm25 = [_hit("s%04d" % i) for i in range(bm25_n)]
    dense_rows = [_hit("s%04d" % (dense_from + i // copies),
                       tap="m%d" % (i % copies)) for i in range(dense_n)]
    monkeypatch.setattr(rag, "ready", lambda: bm25_ready)
    monkeypatch.setattr(rag, "retrieve", lambda _q, k=60, **_kw: bm25[:k])
    monkeypatch.setattr(dense_mod, "ready", lambda: dense_n > 0)

    def fake_dense(_q, k=60, report=None, **_kw):
        if report is not None and reach is not None:
            report.update(reach(k))
        return dense_rows[:min(k, dense_cap or k)]
    monkeypatch.setattr(dense_mod, "retrieve", fake_dense)
    monkeypatch.setattr(rag, "content_hashes", lambda: {
        (tap, "skills/s%04d/SKILL.md" % i): "body-%04d" % i
        for i in range(max(bm25_n, dense_from + dense_n))
        for tap in ("t", *("m%d" % c for c in range(copies)))})


def _page(k, **kw):
    report: dict = {}
    hits, engine = rag.retrieve_any("q", k=k, report=report, **kw)
    return hits, engine, report["more"]


def _report(k, **kw):
    report: dict = {}
    hits, _engine = rag.retrieve_any("q", k=k, report=report, **kw)
    return len(hits), report


class TestMore:
    def test_a_full_page_may_have_more(self, monkeypatch):
        _wire(monkeypatch, 500, 0)
        hits, _engine, more = _page(60)
        assert (len(hits), more) == (60, True)

    def test_a_short_page_from_an_exhausted_engine_has_none(self, monkeypatch):
        _wire(monkeypatch, 30, 0)
        hits, _engine, more = _page(60)
        assert (len(hits), more) == (30, False)

    def test_a_dense_only_page_of_mirrors_has_more(self, monkeypatch):
        # BM25 is built and matches nothing: every non-ASCII query. Dense's
        # full pool of 60 is two copies of 30 bodies.
        _wire(monkeypatch, 0, 2000, copies=2)
        hits, engine, more = _page(60)
        assert engine == rag.DENSE_ONLY_ENGINE
        assert (len(hits), more) == (30, True)

    def test_a_dense_only_store_that_ran_out_has_none(self, monkeypatch):
        _wire(monkeypatch, 0, 40, copies=2)
        hits, _engine, more = _page(60)
        assert (len(hits), more) == (20, False)

    def test_few_bm25_matches_and_their_mirrors_have_more(self, monkeypatch):
        # BM25 knows 20 bodies; dense's full pool of 60 is three copies of
        # those same 20, so the fused page is 20 while dense holds more.
        _wire(monkeypatch, 20, 2000, copies=3)
        hits, engine, more = _page(60)
        assert "hybrid" in engine.lower()
        assert (len(hits), more) == (20, True)

    def test_a_collapsed_page_keeps_the_engines_answer(self, monkeypatch):
        from boost_cli.core import dense as dense_mod
        _wire(monkeypatch, 500, 0)
        monkeypatch.setattr(dense_mod, "ready", lambda: True)
        monkeypatch.setattr(dense_mod, "entry_vectors",
                            lambda keys: dict.fromkeys(keys, b"v"))
        monkeypatch.setattr(rag, "collapse_near_duplicate_hits",
                            lambda hits, _v, _k: hits[:10])
        hits, _engine, more = _page(60, collapse_near_duplicates=True)
        assert (len(hits), more) == (10, True)

    def test_a_full_page_from_two_short_engines_has_more(self, monkeypatch):
        # 40 BM25 bodies and 50 others from dense: neither engine filled its
        # pool of 60, but the page did, and 30 distinct rows sit past it.
        _wire(monkeypatch, 40, 50, dense_from=40)
        n, report = _report(60)
        assert (n, report) == (60, {"more": True, "widen": True})

    def test_the_page_is_measured_before_the_collapse(self, monkeypatch):
        from boost_cli.core import dense as dense_mod
        _wire(monkeypatch, 40, 50, dense_from=40)
        monkeypatch.setattr(dense_mod, "entry_vectors",
                            lambda keys: dict.fromkeys(keys, b"v"))
        monkeypatch.setattr(rag, "collapse_near_duplicate_hits",
                            lambda hits, _v, _k: hits[:45])
        n, report = _report(60, collapse_near_duplicates=True)
        assert (n, report) == (45, {"more": True, "widen": True})

    def test_no_index_reports_nothing_more(self, monkeypatch):
        _wire(monkeypatch, 0, 0, bm25_ready=False)
        report: dict = {}
        assert rag.retrieve_any("q", report=report) == (None, "")
        assert report == {"more": False, "widen": False}


class TestTheDenseReach:
    """What dense says about its KNN decides a short dense page."""

    def test_a_pool_clamped_at_the_knn_cap_is_not_the_end(self, monkeypatch):
        # 2,128 of a far larger store came back for a pool of 3,840: the
        # 4,096-chunk cap stopped it. A larger k adds nothing; rows remain.
        _wire(monkeypatch, 0, 10_000, dense_cap=2128,
              reach=lambda _k: {"end": False, "clamped": True})
        n, report = _report(3840)
        assert (n, report) == (2128, {"more": True, "widen": False})

    def test_a_short_pool_short_of_the_cap_widens(self, monkeypatch):
        # Each hit reduces from several chunks, so 480 chunks can be fewer
        # than 60 entries while the store holds more: a larger k fetches more.
        _wire(monkeypatch, 0, 10_000, dense_cap=45,
              reach=lambda _k: {"end": False, "clamped": False})
        n, report = _report(60)
        assert (n, report) == (45, {"more": True, "widen": True})

    def test_a_store_that_ended_has_nothing_more(self, monkeypatch):
        _wire(monkeypatch, 0, 45,
              reach=lambda _k: {"end": True, "clamped": False})
        n, report = _report(60)
        assert (n, report) == (45, {"more": False, "widen": False})

    def test_an_ended_store_beside_a_full_bm25_list_widens(self, monkeypatch):
        _wire(monkeypatch, 500, 45,
              reach=lambda _k: {"end": True, "clamped": False})
        n, report = _report(60)
        assert (n, report) == (60, {"more": True, "widen": True})

    def test_a_full_dense_page_widens_even_when_clamped(self, monkeypatch):
        # k=960 asks for 7,680 chunks and gets 4,096, which still reduce to
        # 960 entries: a larger k reduces the same chunks to more.
        _wire(monkeypatch, 0, 10_000,
              reach=lambda _k: {"end": False, "clamped": True})
        n, report = _report(960)
        assert (n, report) == (960, {"more": True, "widen": True})


class TestTheFilterWidensOnMore:
    def test_a_short_dense_only_page_still_widens(self, monkeypatch):
        # 1,000 bodies behind a non-ASCII query, two copies each, and every
        # 100th passes: 10 in all. Every page is half of k, which used to
        # stop the widening on its first round with 1 passing.
        _wire(monkeypatch, 0, 2000, copies=2)
        keep = (lambda e: int(e["name"][1:]) % 100 == 0)
        hits, _engine, k, more = rag.retrieve_filtered(
            "q", k=60, want=15, keep=keep)
        assert sum(1 for h in hits if keep(h["entry"])) == 10
        assert (k, more) == (3840, False)

    def test_a_clamped_dense_pool_stops_and_still_says_more(self, monkeypatch):
        # The non-ASCII `--tap` search: 2,128 rows at most, whatever k asks.
        _wire(monkeypatch, 0, 10_000, dense_cap=2128,
              reach=lambda k: {"end": False, "clamped": k * 8 > 4096})
        hits, _engine, k, more = rag.retrieve_filtered(
            "q", k=60, want=15, keep=lambda e: e["name"] == "s0007")
        assert (len(hits), k, more) == (2128, 3840, True)

    @pytest.mark.parametrize(("total", "rounds"), [(100, 240), (30, 60)])
    def test_it_stops_when_nothing_is_left(self, monkeypatch, total, rounds):
        _wire(monkeypatch, total, 0)
        _hits, _engine, k, more = rag.retrieve_filtered(
            "q", k=60, want=15, keep=lambda e: False)
        assert (k, more) == (rounds, False)


SCOPE = [_hit("s0001")["entry"]]


class TestAScopeTheGlobalPassMissed:
    """``entries`` narrows the corpus, and a dense pass that scored the whole
    store (dense.SCOPE_EXACT_MAX, or a store that is not quantized) filters
    its nearest pool down to the scope. That can leave nothing while the
    scope's rows sit further out: a larger k reaches them, so it widens. A
    BM25 that has nothing to say (every non-ASCII query) leaves dense alone."""

    def _wire(self, monkeypatch, reach, found_at=None):
        from boost_cli.core import dense as dense_mod
        monkeypatch.setattr(rag, "ready", lambda: True)
        monkeypatch.setattr(rag, "retrieve", lambda _q, k=60, **_kw: [])
        monkeypatch.setattr(dense_mod, "ready", lambda: True)

        def fake(_q, k=60, report=None, **_kw):
            if report is not None:
                report.update(reach)
            return [_hit("s0001")] if found_at and k >= found_at else []
        monkeypatch.setattr(dense_mod, "retrieve", fake)
        monkeypatch.setattr(rag, "content_hashes", lambda: {
            ("t", "skills/s0001/SKILL.md"): "body-0001"})

    @pytest.mark.parametrize(("reach", "want"), [
        ({"end": False, "clamped": False}, {"more": True, "widen": True}),
        ({"end": True, "clamped": False}, {"more": False, "widen": False}),
        ({"end": False, "clamped": True}, {"more": True, "widen": False}),
        ({}, {"more": False, "widen": False}),       # a stub that says nothing
    ])
    def test_an_empty_scoped_pass(self, monkeypatch, reach, want):
        self._wire(monkeypatch, reach)
        assert _report(60, entries=SCOPE) == (0, want)

    def test_the_whole_catalogue_is_unchanged(self, monkeypatch):
        """Unnarrowed, an empty dense list is a thin index, not a reason to
        widen (retrieve_any's empty-list comment)."""
        self._wire(monkeypatch, {"end": False, "clamped": False})
        assert _report(60) == (0, {"more": False, "widen": False})

    def test_the_filter_widens_until_it_reaches_them(self, monkeypatch):
        self._wire(monkeypatch, {"end": False, "clamped": False},
                   found_at=960)
        hits, _engine, k, _more = rag.retrieve_filtered(
            "q", k=60, want=1, keep=lambda e: True, entries=SCOPE)
        assert ([h["entry"]["name"] for h in hits], k) == (["s0001"], 960)

    def test_no_dense_ranking_is_not_a_reason_to_widen(self, monkeypatch):
        """None is no dense ranking at all (a MATCH this sqlite-vec build
        rejects), whatever it wrote to its reach before giving up: BM25
        answered alone, and BM25 dedupes its whole ranking."""
        from boost_cli.core import dense as dense_mod
        self._wire(monkeypatch, {})

        def gave_up(_q, k=60, report=None, **_kw):
            report.update(end=False, clamped=False)
        monkeypatch.setattr(dense_mod, "retrieve", gave_up)
        assert _report(60, entries=SCOPE) == (0, {"more": False,
                                                  "widen": False})

    @pytest.mark.parametrize("smart", [False, True])
    def test_mcp_search_widens_too(self, monkeypatch, smart):
        """MCP `boost_search` narrows through `rag.search(entries=)`, one
        `retrieve_any` call, so a scope the global pass missed answered
        nothing where `boost search --tap` widened and found it."""
        self._wire(monkeypatch, {"end": False, "clamped": False},
                   found_at=960)
        monkeypatch.setattr(rag, "rerank",
                            lambda _q, hits, limit, engine="": (
                                hits[:limit], engine))
        hits, _engine = rag.search("q", limit=10, smart=smart, entries=SCOPE)
        assert [h["entry"]["name"] for h in hits] == ["s0001"]

