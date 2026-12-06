# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: `dense.retrieve` reads only the catalogues its candidates name.

`dense.retrieve(entries=None)` built its `live` filter from
`catalog.all_entries()` — every tap cache on the machine, 213 ms of a ~0.95 s
hybrid search over 471 taps — to check a KNN pool that spans 56-98 of them.

The filter itself is load-bearing and stays: the dense store only syncs on a
dense build, so it can hold rows for a file since removed and for a tap since
untapped, and both must still be dropped while the walk carries on to the
next live candidate. Only *where the live rows come from* changes: the
configured taps among the candidates', nothing else.

Most of this runs against a plain sqlite `chunks` table with `_knn` canned, so
it needs no sqlite-vec and keeps killing mutants on the zero-dependency
install; the last class drives a real `vec0` store end to end.
"""
from __future__ import annotations

import json
import math
import sqlite3
import struct

import pytest

from boost_cli.core import catalog, config, dense, embed, paths, rag, registry


def _row(name, tap, kind="skill"):
    return {"name": name, "tap": tap, "kind": kind, "description": name,
            "rel_dir": name, "skill_md": name + "/SKILL.md", "meta": {}}


def _fake_taps(*specs):
    """Configure taps + pre-baked caches with no git clone at all."""
    paths.ensure_dirs()
    cfg = config.load()
    cfg["taps"] = [{"name": n, "url": "https://example.test/" + n,
                    "curated": False} for n, _ in specs]
    config.save(cfg)
    for n, entries in specs:
        registry.Tap(name=n, url="").cache_file.write_text(
            json.dumps({"skills": entries}), encoding="utf-8")


def _no_full_read(*_a, **_k):
    raise AssertionError("dense.retrieve read every tap's catalog")


class _FakeVec:
    @staticmethod
    def serialize_float32(vec):
        return b"".join(struct.pack("<f", x) for x in vec)


#: (chunk id, tap, path, kind, cosine distance) — nearest first, the order
#: `_knn` hands them back in.
_POOL = [
    (1, "gone/tap", "ghost/SKILL.md", "skill", 0.00),      # untapped
    (2, "acme/skills", "removed/SKILL.md", "skill", 0.05),  # file gone
    (3, "acme/skills", "jest/SKILL.md", "skill", 0.10),
    (4, "other/tap", "lint/SKILL.md", "rule", 0.15),
    (5, "other/tap", "x/SKILL.md", "skill", 0.20),
]


@pytest.fixture()
def store(sandbox, tmp_path, monkeypatch):
    """A `chunks` table holding `_POOL`, and a `_knn` that returns it."""
    dbfile = tmp_path / "vectors.sqlite"
    con = sqlite3.connect(str(dbfile))
    con.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, tap TEXT, "
                "path TEXT, kind TEXT, snip TEXT)")
    con.executemany("INSERT INTO chunks VALUES (?, ?, ?, ?, ?)",
                    [(cid, tap, path, kind, "snip %d" % cid)
                     for cid, tap, path, kind, _d in _POOL])
    con.commit()
    con.close()
    monkeypatch.setattr(dense, "ready", lambda: True)
    monkeypatch.setattr(dense, "_load", lambda: _FakeVec)
    monkeypatch.setattr(dense, "_connect", lambda: sqlite3.connect(str(dbfile)))
    monkeypatch.setattr(embed, "embed", lambda texts, **_k: [[1.0, 0.0]])
    # A distinct vector key per row, so the per-vector cap never fires.
    monkeypatch.setattr(dense, "_knn", lambda _con, _q, _pool, _reach=None: [
        (cid, dist, b"v%d" % cid) for cid, _t, _p, _k, dist in _POOL])
    _fake_taps(("acme/skills", [_row("jest", "acme/skills")]),
               ("idle/tap", [_row("y", "idle/tap")]),
               ("other/tap", [_row("lint", "other/tap", kind="rule"),
                              _row("x", "other/tap")]))
    return monkeypatch


@pytest.fixture()
def loads(monkeypatch):
    seen: list[str] = []
    real = catalog.load_tap

    def recording(tap, rebuild=False):
        seen.append(tap.name)
        return real(tap, rebuild)

    monkeypatch.setattr(catalog, "load_tap", recording)
    return seen


def _summary(hits):
    return [(h["entry"]["tap"], h["entry"]["name"], round(h["score"], 6),
             h["snippet"]) for h in hits]


class TestOnlyTheCandidatesTapsAreRead:
    def test_never_reads_every_catalogue(self, store):
        store.setattr(catalog, "all_entries", _no_full_read)
        assert _summary(dense.retrieve("q", k=10)) == [
            ("acme/skills", "jest", 0.9, "snip 3"),
            ("other/tap", "lint", 0.85, "snip 4"),
            ("other/tap", "x", 0.8, "snip 5")]

    def test_reads_the_configured_candidate_taps_once_each(self, store, loads):
        dense.retrieve("q", k=10)
        assert loads == ["acme/skills", "other/tap"]

    def test_hands_back_the_catalogues_own_rows(self, store):
        hits = dense.retrieve("q", k=10)
        by_tap = {t.name: catalog.load_tap(t) for t in registry.list_taps()}
        assert hits[0]["entry"] is by_tap["acme/skills"][0]
        assert hits[2]["entry"] is by_tap["other/tap"][1]

    def test_same_answer_as_the_whole_catalogue(self, store):
        lazy = dense.retrieve("q", k=10)
        full = dense.retrieve("q", k=10, entries=catalog.all_entries())
        assert _summary(lazy) == _summary(full)
        assert [h["entry"] for h in lazy] == [h["entry"] for h in full]


class TestNonLiveCandidatesAreStillDropped:
    def test_an_untapped_taps_row_is_dropped(self, store):
        names = [h["entry"]["name"] for h in dense.retrieve("q", k=10)]
        assert "ghost" not in names

    def test_a_removed_files_row_is_dropped_and_the_walk_carries_on(
            self, store):
        # The two nearest candidates are both dead; k=1 must still be filled
        # by the nearest live one rather than coming back empty.
        assert _summary(dense.retrieve("q", k=1)) == [
            ("acme/skills", "jest", 0.9, "snip 3")]

    def test_kind_still_filters_after_the_lazy_load(self, store):
        assert _summary(dense.retrieve("q", k=10, kind="rule")) == [
            ("other/tap", "lint", 0.85, "snip 4")]

    def test_no_configured_candidate_tap_is_an_empty_page(self, store, loads):
        store.setattr(dense, "_knn", lambda _c, _q, _p, _r=None: [(1, 0.0, b"v1")])
        assert dense.retrieve("q", k=10) == []
        assert loads == []

    def test_a_handed_corpus_is_still_the_live_set(self, store, loads):
        only = [_row("x", "other/tap")]
        assert _summary(dense.retrieve("q", k=10, entries=only)) == [
            ("other/tap", "x", 0.8, "snip 5")]
        assert loads == []


# --- a real vec0 store, end to end --------------------------------------

def _vec_loadable() -> bool:
    con = sqlite3.connect(":memory:")
    try:
        import sqlite_vec  # type: ignore
        con.enable_load_extension(True)
        sqlite_vec.load(con)
        con.execute("create virtual table t using vec0(embedding float[8])")
        con.execute("insert into t(rowid, embedding) values (1, ?)",
                    (sqlite_vec.serialize_float32([1.0] + [0.0] * 7),))
        con.execute("select rowid, distance from t where embedding match ? "
                    "order by distance limit ?",
                    (sqlite_vec.serialize_float32([1.0] + [0.0] * 7), 5)
                    ).fetchall()
        return True
    except Exception:
        return False
    finally:
        con.close()


_VOCAB = {"react": 0, "python": 1, "testing": 2}


def _toy_embed(texts, input_type=None, timeout=60):
    out = []
    for t in texts:
        v = [0.0] * 8
        for word, i in _VOCAB.items():
            if word in t.lower():
                v[i] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        out.append([x / norm for x in v])
    return out


def _e(name, body, tap):
    return {"name": name, "tap": tap, "kind": "skill", "description": name,
            "skill_md": "skills/%s/SKILL.md" % name, "_body": body}


@pytest.mark.skipif(not _vec_loadable(),
                    reason="sqlite-vec extension not loadable here")
class TestARealStore:
    def test_rows_for_an_untapped_tap_and_a_removed_file_are_dropped(
            self, sandbox, monkeypatch):
        monkeypatch.setattr(embed, "embed", _toy_embed)
        monkeypatch.setattr(embed, "provider", lambda: "openai")
        monkeypatch.setattr(embed, "model", lambda: "toy-8")
        monkeypatch.setattr(embed, "dimension", lambda: 8)
        monkeypatch.setattr(embed, "available", lambda: True)
        monkeypatch.setattr(rag, "_tap_paths", lambda: {})
        monkeypatch.setattr(rag, "_tap_commits", lambda: {})
        monkeypatch.setattr(dense, "read_body",
                            lambda e, tp=None: e["name"] + "\n" + e["_body"])
        ghost = _e("ghost", "react react", "gone/tap")
        removed = _e("removed", "react", "acme/skills")
        jest = _e("jest", "react testing", "acme/skills")
        pytest_ = _e("pytest", "python testing", "acme/skills")
        dense.build(entries=[ghost, removed, jest, pytest_], force=True)
        # What is configured now: gone/tap was untapped, `removed` deleted.
        _fake_taps(("acme/skills", [jest, pytest_]))
        monkeypatch.setattr(catalog, "all_entries", _no_full_read)
        hits = dense.retrieve("react", k=10)
        assert [h["entry"]["name"] for h in hits] == ["jest", "pytest"]
        assert [h["entry"]["tap"] for h in hits] == ["acme/skills"] * 2
