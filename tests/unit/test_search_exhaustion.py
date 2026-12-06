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


def _wire(monkeypatch, bm25_n, dense_n, *, copies=1, bm25_ready=True):
    """BM25 holds ``bm25_n`` distinct rows. Dense holds ``dense_n`` rows that
    are ``copies`` mirror-tap copies of each body in turn, so ``copies`` > 1
    collapses its page. Each engine answers at most the k it is asked for."""
    from boost_cli.core import dense as dense_mod
    bm25 = [_hit("s%04d" % i) for i in range(bm25_n)]
    dense_rows = [_hit("s%04d" % (i // copies), tap="m%d" % (i % copies))
                  for i in range(dense_n)]
    monkeypatch.setattr(rag, "ready", lambda: bm25_ready)
    monkeypatch.setattr(rag, "retrieve", lambda _q, k=60, **_kw: bm25[:k])
    monkeypatch.setattr(dense_mod, "ready", lambda: dense_n > 0)
    monkeypatch.setattr(dense_mod, "retrieve",
                        lambda _q, k=60, **_kw: dense_rows[:k])
    monkeypatch.setattr(rag, "content_hashes", lambda: {
        (tap, "skills/s%04d/SKILL.md" % i): "body-%04d" % i
        for i in range(max(bm25_n, dense_n))
        for tap in ("t", *("m%d" % c for c in range(copies)))})


def _page(k, **kw):
    report: dict = {}
    hits, engine = rag.retrieve_any("q", k=k, report=report, **kw)
    return hits, engine, report["more"]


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

    def test_no_index_reports_nothing_more(self, monkeypatch):
        _wire(monkeypatch, 0, 0, bm25_ready=False)
        report: dict = {}
        assert rag.retrieve_any("q", report=report) == (None, "")
        assert report == {"more": False}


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

    @pytest.mark.parametrize(("total", "rounds"), [(100, 240), (30, 60)])
    def test_it_stops_when_nothing_is_left(self, monkeypatch, total, rounds):
        _wire(monkeypatch, total, 0)
        _hits, _engine, k, more = rag.retrieve_filtered(
            "q", k=60, want=15, keep=lambda e: False)
        assert (k, more) == (rounds, False)
