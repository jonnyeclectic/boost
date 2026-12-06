# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""A narrowed dense search scores its own scope, exactly.

`--tap`, `--owner` and MCP's ``tap``/``owner`` hand `dense.retrieve` the
scope's entries. It used to rank the whole store and filter the answer, so a
tap got whatever of it sat in the store's nearest pool: on a 2.7M-chunk store
`--tap JetBrains/skills "web design guidelines"` had 2 of the tap's rows in a
480-row pool and widened round after round, and a vector shared by more than
``MAX_PER_VECTOR`` chunks kept its three lowest ids, so a tap holding the
fourth had none. `_knn_scoped` scores the scope's own vectors.

Toy 8-d store, as in test_dense_quantized.py: 8 because ``bit[N]`` packs eight
dimensions to a byte.
"""
import math
import sqlite3

import pytest

from boost_cli.core import dense, embed, rag


def _vec_loadable() -> bool:
    con = sqlite3.connect(":memory:")
    try:
        import sqlite_vec
        con.enable_load_extension(True)
        sqlite_vec.load(con)
        con.enable_load_extension(False)
        con.execute("create virtual table t using vec0(embedding bit[8])")
        return True
    except Exception:
        return False
    finally:
        con.close()


pytestmark = pytest.mark.skipif(
    not _vec_loadable(), reason="sqlite-vec extension not loadable here")


def _vec_for(seed: int) -> list[float]:
    v = [math.sin(seed * 1.7 + i * 0.9) for i in range(8)]
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


NAMES = ["skill-%02d" % i for i in range(16)] + ["shared"]
VEC = {n: _vec_for(i) for i, n in enumerate(NAMES)}
# Taps sort a < b < c < z, and the store inserts in this order, so `shared`
# in z/skills is the highest chunk id of the four copies.
TAPS = {
    "a/skills": ["skill-%02d" % i for i in range(0, 8)] + ["shared"],
    "b/skills": ["skill-%02d" % i for i in range(4, 12)] + ["shared"],
    "c/skills": ["skill-%02d" % i for i in range(12, 16)] + ["shared"],
    "z/skills": ["skill-01", "skill-09", "skill-14", "shared"],
}


def _e(name, tap):
    return {"name": name, "tap": tap, "kind": "skill",
            "skill_md": "skills/%s/SKILL.md" % name}


ENTRIES = [_e(n, t) for t in sorted(TAPS) for n in TAPS[t]]


def _toy_embed(texts, input_type=None, timeout=60):
    return [VEC.get(t.split("\n", 1)[0].strip(), _vec_for(999)) for t in texts]


@pytest.fixture()
def store(sandbox, monkeypatch):
    monkeypatch.setattr(embed, "embed", _toy_embed)
    monkeypatch.setattr(embed, "provider", lambda: "openai")
    monkeypatch.setattr(embed, "model", lambda: "toy-8")
    monkeypatch.setattr(embed, "dimension", lambda: 8)
    monkeypatch.setattr(embed, "available", lambda: True)
    monkeypatch.setattr(rag, "_tap_paths", lambda: dict.fromkeys(TAPS, "/x"))
    monkeypatch.setattr(rag, "_tap_commits", lambda: {
        t.replace("/", "__"): "c1" for t in TAPS})
    monkeypatch.setattr(dense, "read_body", lambda e, tp=None: e["name"])
    dense.build(entries=ENTRIES, force=True)
    con = dense._connect()
    assert dense.quantized(con)
    yield con
    con.close()


def _q(name):
    return dense._load().serialize_float32(VEC[name])


def _where(con, rows):
    """``(tap, name)`` for each chunk row, in order."""
    ids = [cid for cid, _d, _k in rows]
    if not ids:
        return []
    meta = {cid: (tap, path.split("/")[1]) for cid, tap, path in con.execute(
        "SELECT id, tap, path FROM chunks WHERE id IN (%s)"  # noqa: S608  interpolates only `?` placeholders
        % ",".join("?" * len(ids)), ids)}
    return [meta[cid] for cid in ids]


def _cos(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True))


SCOPES = [["z/skills"], ["b/skills"], ["a/skills", "c/skills"]]


class TestTheOracle:
    @pytest.mark.parametrize("scope", SCOPES)
    @pytest.mark.parametrize("query", ["skill-01", "skill-09", "shared"])
    def test_every_row_of_the_scope_in_cosine_order(self, store, scope,
                                                     query):
        rows = dense._knn_scoped(store, _q(query), 1000, scope)
        got = _where(store, rows)
        want = sorted(((t, n) for t in scope for n in TAPS[t]),
                      key=lambda tn: -_cos(VEC[query], VEC[tn[1]]))
        assert sorted(got) == sorted(want)
        dists = [round(1 - _cos(VEC[query], VEC[n]), 5) for _t, n in got]
        assert dists == sorted(dists)
        assert [round(d, 5) for _c, d, _k in rows] == dists

    @pytest.mark.parametrize("scope", SCOPES)
    @pytest.mark.parametrize("query", ["skill-01", "skill-09", "shared"])
    def test_the_same_as_the_whole_store_filtered(self, store, scope, query,
                                                  monkeypatch):
        """On a store this small the global pass is exact too, so the two
        differ only where the cap or the pool cut the global one."""
        monkeypatch.setattr(dense, "MAX_PER_VECTOR", 99)
        rows = dense._knn(store, _q(query), 1000)
        whole = [w for w in _where(store, rows) if w[0] in scope]
        assert _where(store, dense._knn_scoped(store, _q(query), 1000,
                                               scope)) == whole


class TestASharedVectorKeepsTheScopesCopy:
    def test_the_whole_store_keeps_the_three_lowest_ids(self, store):
        got = [w for w in _where(store, dense._knn(store, _q("shared"), 1000))
               if w[1] == "shared"]
        assert [t for t, _n in got] == ["a/skills", "b/skills", "c/skills"]

    def test_the_scope_keeps_its_own(self, store):
        got = _where(store, dense._knn_scoped(store, _q("shared"), 1000,
                                              ["z/skills"]))
        assert got[0] == ("z/skills", "shared")

    def test_retrieve_finds_it(self, store):
        scope = [e for e in ENTRIES if e["tap"] == "z/skills"]
        hits = dense.retrieve("shared", k=10, entries=scope)
        assert (hits[0]["entry"]["tap"], hits[0]["entry"]["name"]) == (
            "z/skills", "shared")


class TestThePool:
    def test_it_stops_at_the_pool(self, store):
        rows = dense._knn_scoped(store, _q("skill-05"), 3, ["a/skills"])
        assert len(rows) == 3

    def test_the_cap_applies_within_the_scope(self, store, monkeypatch):
        monkeypatch.setattr(dense, "MAX_PER_VECTOR", 1)
        rows = dense._knn_scoped(store, _q("skill-05"), 1000,
                                 ["a/skills", "b/skills"])
        names = [n for _t, n in _where(store, rows)]
        assert len(names) == len(set(names))

    def test_identical_bytes_under_separate_ids_are_capped(self, store):
        """A store not yet deduplicated holds one vector row per copy, and
        the walk's per-embedding cap is what thins them: four byte-identical
        `shared` vectors, three kept, the freed slot to the next vector."""
        cids = [r[0] for r in store.execute(
            "SELECT id FROM chunks WHERE path LIKE '%/shared/%' ORDER BY id")]
        assert len(cids) == 4
        [(_vid, blob)] = store.execute(
            "SELECT r.id, r.embedding FROM vec_raw r JOIN chunks c "
            "ON c.vid = r.id WHERE c.id = ?", (cids[0],)).fetchall()
        top = store.execute("SELECT MAX(id) FROM vec_raw").fetchone()[0]
        for i, cid in enumerate(cids[1:], 1):
            store.execute("INSERT INTO vec_raw (id, embedding) VALUES (?, ?)",
                          (top + i, blob))
            store.execute("UPDATE chunks SET vid = ? WHERE id = ?",
                          (top + i, cid))
        store.commit()
        rows = dense._knn_scoped(store, _q("shared"), 4, list(TAPS))
        names = [n for _t, n in _where(store, rows)]
        assert names.count("shared") == dense.MAX_PER_VECTOR
        assert len(names) == 4

    def test_the_walk_crosses_hash_batches(self, store, monkeypatch):
        monkeypatch.setattr(dense, "_HASH_BATCH", 2)
        rows = dense._knn_scoped(store, _q("skill-05"), 1000, ["a/skills"])
        assert len(rows) == len(TAPS["a/skills"])


class TestReach:
    def test_a_scope_walked_to_its_end(self, store):
        reach: dict = {}
        dense._knn_scoped(store, _q("skill-05"), 1000, ["a/skills"], reach)
        assert reach == {"end": True, "clamped": False}

    def test_a_pool_that_filled_first(self, store):
        reach: dict = {}
        dense._knn_scoped(store, _q("skill-05"), 2, ["a/skills"], reach)
        assert reach == {"end": False, "clamped": False}

    def test_the_knn_cap_clamps_it(self, store, monkeypatch):
        """Every kept id is bound into an `IN`: unclamped, a 56k-chunk scope
        at a widened pool raised "too many SQL variables"."""
        monkeypatch.setattr(dense, "VEC0_K_MAX", 3)
        reach: dict = {}
        rows = dense._knn_scoped(store, _q("skill-05"), 10, ["a/skills"],
                                 reach)
        assert len(rows) == 3
        assert reach == {"end": False, "clamped": True}

    def test_a_pool_at_the_cap_is_not_clamped(self, store, monkeypatch):
        monkeypatch.setattr(dense, "VEC0_K_MAX", 3)
        reach: dict = {}
        dense._knn_scoped(store, _q("skill-05"), 3, ["a/skills"], reach)
        assert reach == {"end": False, "clamped": False}

    def test_a_widened_pool_binds_no_more_than_sqlite_allows(self, store,
                                                             monkeypatch):
        """The real limit, scaled down. One tap of nine vectors, hashed two
        at a time, so the widest `IN` is `_expand`'s: four ids clamped (plus
        the tap and the cap) fit in ten variables, nine unclamped do not."""
        monkeypatch.setattr(dense, "VEC0_K_MAX", 4)
        monkeypatch.setattr(dense, "_HASH_BATCH", 2)
        store.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 10)
        rows = dense._knn_scoped(store, _q("skill-05"), 1000, ["a/skills"])
        assert len(rows) == 4

    def test_a_pool_filled_by_the_last_row_is_the_end(self, store):
        reach: dict = {}
        n = len(TAPS["z/skills"])
        dense._knn_scoped(store, _q("skill-05"), n, ["z/skills"], reach)
        assert reach == {"end": True, "clamped": False}


class TestWhichPath:
    def _spy(self, monkeypatch):
        seen = []
        real_g, real_s = dense._knn, dense._knn_scoped
        monkeypatch.setattr(dense, "_knn", lambda *a, **k: (
            seen.append("global"), real_g(*a, **k))[1])
        monkeypatch.setattr(dense, "_knn_scoped", lambda *a, **k: (
            seen.append("scoped"), real_s(*a, **k))[1])
        return seen

    def test_entries_take_the_scoped_path(self, store, monkeypatch):
        seen = self._spy(monkeypatch)
        dense.retrieve("skill-01", k=5,
                       entries=[e for e in ENTRIES if e["tap"] == "b/skills"])
        assert seen == ["scoped"]

    def test_a_scope_of_the_whole_store_takes_the_global_one(
            self, store, monkeypatch):
        """`boost chat` passes every entry: nothing is narrowed."""
        seen = self._spy(monkeypatch)
        dense.retrieve("skill-01", k=5, entries=ENTRIES)
        assert seen == ["global"]

    def test_all_but_one_tap_is_narrowed(self, store, monkeypatch):
        seen = self._spy(monkeypatch)
        dense.retrieve("skill-01", k=5,
                       entries=[e for e in ENTRIES if e["tap"] != "c/skills"])
        assert seen == ["scoped"]

    def test_no_entries_take_the_global_one(self, store, monkeypatch):
        seen = self._spy(monkeypatch)
        dense.retrieve("skill-01", k=5)
        assert seen == ["global"]

    def test_a_scope_over_the_limit_takes_the_global_one(self, store,
                                                         monkeypatch):
        seen = self._spy(monkeypatch)
        n = len(TAPS["b/skills"])
        monkeypatch.setattr(dense, "SCOPE_EXACT_MAX", n - 1)
        dense.retrieve("skill-01", k=5,
                       entries=[e for e in ENTRIES if e["tap"] == "b/skills"])
        assert seen == ["global"]

    def test_a_scope_at_the_limit_is_scored_exactly(self, store, monkeypatch):
        seen = self._spy(monkeypatch)
        monkeypatch.setattr(dense, "SCOPE_EXACT_MAX", len(TAPS["b/skills"]))
        dense.retrieve("skill-01", k=5,
                       entries=[e for e in ENTRIES if e["tap"] == "b/skills"])
        assert seen == ["scoped"]

    def test_an_unquantized_store_takes_the_global_one(self, store,
                                                       monkeypatch):
        seen = self._spy(monkeypatch)
        monkeypatch.setattr(dense, "quantized", lambda con: False)
        dense.retrieve("skill-01", k=5,
                       entries=[e for e in ENTRIES if e["tap"] == "b/skills"])
        assert seen == ["global"]

    def test_an_empty_scope_answers_nothing(self, store):
        assert dense.retrieve("skill-01", k=5, entries=[]) == []


class TestScopeSize:
    def test_it_counts_the_taps_chunks(self, store):
        assert dense._scope_size(store, ["z/skills"], 100) == len(
            TAPS["z/skills"])
        assert dense._scope_size(store, ["a/skills", "c/skills"], 100) == (
            len(TAPS["a/skills"]) + len(TAPS["c/skills"]))

    def test_it_stops_at_the_cap(self, store):
        assert dense._scope_size(store, ["a/skills"], 3) == 3

    def test_no_taps_is_zero(self, store):
        assert dense._scope_size(store, [], 100) == 0


B_SCOPE = [e for e in ENTRIES if e["tap"] == "b/skills"]


class TestThroughRetrieve:
    @pytest.mark.parametrize(("k", "expect"), [
        (60, {"end": True, "clamped": False}),
        (513, {"end": True, "clamped": True}),
    ], ids=["under-the-cap", "over-the-cap"])
    def test_the_reach_is_passed_on(self, store, k, expect):
        """A pool of 8k: 480 is under VEC0_K_MAX, 4,104 is over it."""
        report: dict = {}
        hits = dense.retrieve("skill-05", k=k, entries=B_SCOPE, report=report)
        assert len(hits or ()) == len(B_SCOPE)
        assert report == expect

    def test_a_scope_with_no_vectors_answers_nothing(self, store):
        store.execute("DELETE FROM vec_raw")
        store.commit()
        reach: dict = {}
        assert dense._knn_scoped(store, _q("skill-05"), 60, ["b/skills"],
                                 reach) == []
        assert reach == {"end": True, "clamped": False}
        assert dense.retrieve("skill-05", k=5, entries=B_SCOPE) == []

    def test_it_runs_where_match_is_rejected(self, store, monkeypatch):
        """Some sqlite/sqlite-vec builds reject the vec0 MATCH shape, and the
        whole-store pass falls back to BM25 there (None). A scope scored
        exactly runs no MATCH, so it still answers."""
        real = dense._connect

        class _NoMatch:
            def __init__(self, con):
                self._con = con

            def execute(self, sql, *a, **k):
                if "MATCH" in sql:
                    raise sqlite3.OperationalError(
                        "a LIMIT or 'k = ?' constraint is required")
                return self._con.execute(sql, *a, **k)

            def close(self):
                self._con.close()
        monkeypatch.setattr(dense, "_connect", lambda: _NoMatch(real()))
        assert dense.retrieve("skill-05", k=5, entries=B_SCOPE)
        assert dense.retrieve("skill-05", k=5, entries=ENTRIES) is None


TWO = ["a/skills", "b/skills"]


class TestTheEndIsTheScopesEnd:
    """``end`` says the scope has no rows past this answer. A vector backs a
    chunk in each tap holding its text, and `_expand` cuts at ``pool``
    chunks, so a walk that reached the last vector can still leave rows."""

    def _counts(self, con):
        col = dense._vid_col(con)
        return con.execute(
            "SELECT COUNT(*), COUNT(DISTINCT %s) FROM chunks "  # noqa: S608  column name from _vid_col
            "WHERE tap IN (?, ?)" % col, TWO).fetchone()

    def test_rows_cut_by_the_pool_are_not_the_end(self, store):
        chunks, vectors = self._counts(store)
        assert chunks > vectors, "the scope must share vectors between taps"
        reach: dict = {}
        rows = dense._knn_scoped(store, _q("skill-05"), vectors, TWO, reach)
        assert len(rows) == vectors
        assert reach == {"end": False, "clamped": False}

    def test_every_row_is_the_end(self, store):
        chunks, _vectors = self._counts(store)
        reach: dict = {}
        rows = dense._knn_scoped(store, _q("skill-05"), chunks, TWO, reach)
        assert len(rows) == chunks
        assert reach == {"end": True, "clamped": False}


class _Vanishing:
    """A connection whose ``vec_raw`` loses one row between the scoring read
    and the blob read, as a concurrent `dense.build` or shard import deletes
    rows between two statements of a search."""

    def __init__(self, con, vid):
        self._con, self._vid = con, vid

    def __getattr__(self, name):
        return getattr(self._con, name)

    def execute(self, sql, *args):
        cur = self._con.execute(sql, *args)
        if "vec_distance_cosine" not in sql:
            return cur
        rows = cur.fetchall()
        self._con.execute("DELETE FROM vec_raw WHERE id = ?", (self._vid,))

        class _Rows:
            def fetchall(self):
                return rows
        return _Rows()


def test_a_row_deleted_mid_search_is_skipped(store):
    col = dense._vid_col(store)
    (vid,) = store.execute(
        "SELECT %s FROM chunks WHERE tap = 'z/skills' "  # noqa: S608  column name from _vid_col
        "AND path LIKE 'skills/skill-01/%%'" % col).fetchone()
    reach: dict = {}
    rows = dense._knn_scoped(_Vanishing(store, vid), _q("skill-01"), 60,
                             ["z/skills"], reach)
    names = [n for _t, n in _where(store, rows)]
    assert names and "skill-01" not in names

