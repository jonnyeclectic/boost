# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: an incremental BM25 build carries postings instead of re-deriving them.

`build` used to invert every posting in the store into per-doc term
frequencies and invert them straight back, 19 s of a 20.7 s search on a
471-tap install whose only news was one cache's mtime. `_carry` splices the
kept docs' postings instead. The oracle for every case here is a forced full
build over the same document order (kept taps in their old order, re-indexed
taps appended), which is what the old path produced.

Every parity test also pins ``reused``: a `_carry` that gave up would fall
back to the full re-index, and the full re-index trivially equals the oracle.
"""
from __future__ import annotations

import json
import random
import sqlite3
from itertools import chain

import pytest

from boost_cli.core import rag

TAPS = {
    "acme/a": {"alpha-tests": "pytest fixtures for flaky tests",
               "alpha-docs": "write docs and changelogs"},
    "acme/b": {"beta-review": "code review for pull requests",
               "beta-lint": "lint python and fix tests",
               "beta-ship": "release notes and docs"},
    "acme/c": {"gamma-sql": "write sql migrations and review them"},
}
ORDER = ["acme/a", "acme/b", "acme/c"]


def _write(root, tap, items):
    entries = []
    for name, body in items.items():
        d = root / tap.replace("/", "__") / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text("---\nname: %s\n---\n\n%s\n" % (name, body),
                                    encoding="utf-8")
        entries.append({"name": name, "description": "", "tap": tap,
                        "kind": "skill", "skill_md": "%s/SKILL.md" % name,
                        "rel_dir": name})
    return entries


@pytest.fixture()
def world(tmp_path, monkeypatch, sandbox):
    roots = {tap: tmp_path / tap.replace("/", "__") for tap in TAPS}
    commits = {tap.replace("/", "__"): "c1" for tap in TAPS}
    monkeypatch.setattr(rag, "_tap_paths", lambda: dict(roots))
    monkeypatch.setattr(rag, "_tap_commits", lambda: dict(commits))
    entries = {tap: _write(tmp_path, tap, items) for tap, items in TAPS.items()}
    rag.build(entries=list(chain.from_iterable(entries.values())), force=True)
    rag._CACHE.clear()
    return {"entries": entries, "commits": commits, "roots": roots,
            "tmp": tmp_path}


def _index():
    rag._CACHE.clear()
    raw = json.loads(rag.index_path().read_text(encoding="utf-8"))
    con = sqlite3.connect(str(rag.postings_path()))
    rows = {}
    for term, df, last, blob in con.execute(
            "SELECT t.term, t.df, t.last, p.plist FROM postings p "
            "JOIN terms t ON p.term_id = t.id"):
        plist = rag._decode_plist(blob)
        assert df == len(plist), term
        assert last == plist[-1][0], term
        rows[term] = (blob, plist)
    con.close()
    return raw["docs"], raw["stats"], rows


def _oracle(ordered):
    """The index a forced full build over ``ordered`` writes."""
    rag.build(entries=ordered, force=True)
    return _index()


def _flat(world, taps):
    return [e for tap in taps for e in world["entries"][tap]]


def _build(world, taps=ORDER):
    rag._CACHE.clear()
    return rag.build(entries=_flat(world, taps))


def _consistent(world):
    """The store and the JSON on disk describe one index, whatever its order."""
    got = _index()
    order = list(dict.fromkeys(d["t"] for d in got[0]))
    assert got == _oracle(_flat(world, order))


def _sql(stmt, *args):
    con = sqlite3.connect(str(rag.postings_path()))
    con.execute(stmt, args)
    con.commit()
    con.close()


def _blob(term):
    con = sqlite3.connect(str(rag.postings_path()))
    (blob,) = con.execute("SELECT p.plist FROM postings p JOIN terms t "
                          "ON p.term_id = t.id WHERE t.term = ?",
                          (term,)).fetchone()
    con.close()
    return blob


def _set_blob(term, blob):
    _sql("UPDATE postings SET plist = ? WHERE term_id = "
         "(SELECT id FROM terms WHERE term = ?)", blob, term)


def _rewrite_as_old_writer():
    """Replace the store with the one boost before `last` wrote.

    An MCP server started before an upgrade keeps running the old code
    against the same index. Old `_write_postings` never alters a store: it
    fills a fresh temp file with this schema and swaps it in, so what new
    code meets afterwards has no `last` column at all — not a stale one.
    The DDL and inserts are e1a704e7's `_fill_postings`, verbatim.
    """
    con = sqlite3.connect(str(rag.postings_path()))
    postings = {term: rag._decode_plist(blob) for term, blob in con.execute(
        "SELECT t.term, p.plist FROM postings p JOIN terms t "
        "ON p.term_id = t.id ORDER BY t.id")}
    con.close()
    rag.postings_path().unlink()
    con = sqlite3.connect(str(rag.postings_path()))
    con.execute("CREATE TABLE terms (id INTEGER PRIMARY KEY, "
                "term TEXT NOT NULL, df INTEGER NOT NULL)")
    con.execute("CREATE TABLE postings (term_id INTEGER PRIMARY KEY, "
                "plist BLOB NOT NULL)")
    items = list(postings.items())
    con.executemany("INSERT INTO terms (id, term, df) VALUES (?, ?, ?)",
                    ((i, term, len(plist))
                     for i, (term, plist) in enumerate(items)))
    con.executemany("INSERT INTO postings (term_id, plist) VALUES (?, ?)",
                    ((i, rag._encode_plist(plist))
                     for i, (_term, plist) in enumerate(items)))
    con.execute("CREATE UNIQUE INDEX terms_term ON terms(term)")
    con.commit()
    con.close()


class TestIncrementalMatchesFullBuild:
    def test_a_moved_middle_tap_is_appended_and_the_rest_spliced(self, world):
        world["commits"]["acme__b"] = "c2"
        stats = _build(world)
        assert (stats["reindexed"], stats["reused"]) == (["acme/b"],
                                                          ["acme/a", "acme/c"])
        got = _index()
        assert got == _oracle(_flat(world, ["acme/a", "acme/c", "acme/b"]))

    def test_a_moved_first_tap(self, world):
        world["commits"]["acme__a"] = "c2"
        stats = _build(world)
        assert (stats["reindexed"], stats["reused"]) == (["acme/a"],
                                                          ["acme/b", "acme/c"])
        got = _index()
        assert got == _oracle(_flat(world, ["acme/b", "acme/c", "acme/a"]))

    def test_a_moved_last_tap(self, world):
        world["commits"]["acme__c"] = "c2"
        stats = _build(world)
        assert stats["reused"] == ["acme/a", "acme/b"]
        assert _index() == _oracle(_flat(world, ORDER))

    def test_an_untapped_last_tap_is_cut_off_the_end(self, world):
        del world["commits"]["acme__c"]
        stats = _build(world, ["acme/a", "acme/b"])
        assert (stats["reindexed"], stats["reused"]) == ([],
                                                          ["acme/a", "acme/b"])
        got = _index()
        assert got == _oracle(_flat(world, ["acme/a", "acme/b"]))

    def test_an_untapped_middle_tap(self, world):
        del world["commits"]["acme__b"]
        stats = _build(world, ["acme/a", "acme/c"])
        assert (stats["reindexed"], stats["reused"]) == ([],
                                                          ["acme/a", "acme/c"])
        got = _index()
        assert got == _oracle(_flat(world, ["acme/a", "acme/c"]))

    def test_two_moved_taps_around_a_kept_one(self, world):
        world["commits"]["acme__a"] = "c2"
        world["commits"]["acme__c"] = "c2"
        stats = _build(world)
        assert (stats["reindexed"], stats["reused"]) == (["acme/a", "acme/c"],
                                                          ["acme/b"])
        got = _index()
        assert got == _oracle(_flat(world, ["acme/b", "acme/a", "acme/c"]))

    def test_a_new_tap_is_appended_to_unchanged_blobs(self, world):
        extra = _write(world["tmp"], "acme/d", {"delta-tests": "more tests"})
        world["roots"]["acme/d"] = world["tmp"] / "acme__d"
        world["commits"]["acme__d"] = "c1"
        world["entries"]["acme/d"] = extra
        order = [*ORDER, "acme/d"]
        stats = _build(world, order)
        assert (stats["reindexed"], stats["reused"]) == (["acme/d"], ORDER)
        got = _index()
        assert got == _oracle(_flat(world, order))

    def test_nothing_changed_rewrites_the_same_index(self, world):
        before = _index()
        stats = _build(world)
        assert (stats["reindexed"], stats["reused"]) == ([], ORDER)
        assert _index() == before

    def test_a_store_with_last_is_never_decoded(self, world, monkeypatch):
        # The whole saving: `last` is read, not derived, and `_splice`
        # walks only the stretch it re-encodes.
        decoded: list[bytes] = []
        real = rag._decode_plist

        def spy(blob):
            decoded.append(blob)
            return real(blob)
        monkeypatch.setattr(rag, "_decode_plist", spy)
        world["commits"]["acme__b"] = "c2"
        stats = _build(world)
        assert stats["reused"] == ["acme/a", "acme/c"]
        assert not decoded

    def test_reused_taps_with_no_documents(self, world):
        # Every reused tap is empty, so there is nothing to carry and nothing
        # to read: the build still counts them as reused.
        world["commits"]["acme__e"] = "c1"     # tapped, and holds nothing
        _build(world)
        for tap in ORDER:
            world["commits"][tap.replace("/", "__")] = "c2"
        stats = _build(world)
        assert (stats["reindexed"], stats["reused"]) == (ORDER, ["acme__e"])
        assert _index() == _oracle(_flat(world, ORDER))

    def test_reused_taps_with_no_documents_never_read_the_store(self, world):
        # A store `_carry` would refuse (a `last` past the documents) costs
        # nothing when no kept doc needs it: the store is replaced whole, and
        # the empty tap is still reused rather than sent to a re-index.
        world["commits"]["acme__e"] = "c1"
        _build(world)
        _sql("UPDATE terms SET last = 99 WHERE term = 'pytest'")
        for tap in ORDER:
            world["commits"][tap.replace("/", "__")] = "c2"
        stats = _build(world)
        assert (stats["reindexed"], stats["reused"]) == (ORDER, ["acme__e"])
        assert _index() == _oracle(_flat(world, ORDER))

    def test_a_chain_of_builds_stays_equal_to_a_full_one(self, world):
        for tap in ("acme__b", "acme__a", "acme__b", "acme__c"):
            world["commits"][tap] += "x"
            stats = _build(world)
            assert len(stats["reused"]) == 2
        _consistent(world)


class TestRandomChains:
    """Seeded chains of moves, untaps and new taps, each against the oracle."""

    WORDS = ("alpha", "beta", "gamma", "delta", "tests", "review", "docs",
             "lint", "sql", "write", "ship", "code", "flaky", "pull",
             "release", "notes", "fix", "python")

    @pytest.mark.parametrize("seed", range(6))
    def test_every_step_equals_a_full_build(self, seed, tmp_path,
                                            monkeypatch, sandbox):
        rnd = random.Random(seed)  # noqa: S311  seeded test data, not a secret
        roots: dict = {}
        commits: dict = {}
        entries: dict = {}
        monkeypatch.setattr(rag, "_tap_paths", roots.copy)
        monkeypatch.setattr(rag, "_tap_commits", commits.copy)

        def add(tap):
            items = {"%s-%d" % (tap[-2:], i): " ".join(
                rnd.choices(self.WORDS, k=rnd.randint(1, 8)))
                for i in range(rnd.randint(1, 4))}
            entries[tap] = _write(tmp_path, tap, items)
            roots[tap] = tmp_path / tap.replace("/", "__")
            commits[tap.replace("/", "__")] = "c%d" % rnd.randint(0, 9)

        order = ["o/t%02d" % i for i in range(6)]
        for tap in order:
            add(tap)
        rag.build(entries=[e for t in order for e in entries[t]], force=True)
        made = len(order)
        for _ in range(12):
            changed = set()
            for _ in range(rnd.randint(1, 3)):
                op = rnd.random()
                if op < 0.5:
                    tap = rnd.choice(order)
                    commits[tap.replace("/", "__")] += "x"
                    changed.add(tap)
                elif op < 0.75 and len(order) > 1:
                    gone = order.pop(rnd.randrange(len(order)))
                    del commits[gone.replace("/", "__")]
                    changed.discard(gone)
                else:
                    tap = "o/t%02d" % made
                    made += 1
                    add(tap)
                    order.append(tap)
                    changed.add(tap)
            rag._CACHE.clear()
            stats = rag.build(entries=[e for t in order for e in entries[t]])
            assert (stats["reindexed"], stats["reused"]) == (
                sorted(changed), sorted(set(order) - changed))
            got = _index()
            now = list(dict.fromkeys(d["t"] for d in got[0]))
            assert got == _oracle([e for t in now for e in entries[t]])


class TestCommitlessTap:
    """A tap with no commit (``boost/builtin``) is reused while its text holds."""

    @pytest.fixture()
    def local(self, world):
        world["entries"]["acme/local"] = _write(
            world["tmp"], "acme/local", {"local-one": "local notes on tests",
                                         "local-two": "more local review"})
        world["roots"]["acme/local"] = world["tmp"] / "acme__local"
        world["commits"]["acme__local"] = ""
        first = _build(world, [*ORDER, "acme/local"])
        assert first["reindexed"] == ["acme/local"]
        return world

    def test_an_unchanged_one_is_reused(self, local):
        stats = _build(local, [*ORDER, "acme/local"])
        assert (stats["reindexed"], stats["reused"]) == (
            [], [*ORDER, "acme/local"])
        raw = json.loads(rag.index_path().read_text(encoding="utf-8"))
        assert raw["commits"]["acme__local"].startswith("content:")
        assert raw["commits"]["acme__a"] == "c1"
        assert _index() == _oracle(_flat(local, [*ORDER, "acme/local"]))

    def test_a_changed_body_is_re_indexed(self, local):
        md = local["tmp"] / "acme__local" / "local-two" / "SKILL.md"
        md.write_text("---\nname: local-two\n---\n\nzanzibar\n",
                      encoding="utf-8")
        stats = _build(local, [*ORDER, "acme/local"])
        assert stats["reindexed"] == ["acme/local"]
        rag._CACHE.clear()
        hits = rag.retrieve("zanzibar",
                            entries=_flat(local, [*ORDER, "acme/local"]))
        assert [h["entry"]["name"] for h in hits] == ["local-two"]

    def test_a_changed_entry_is_re_indexed(self, local):
        local["entries"]["acme/local"][0]["description"] = "quokka"
        stats = _build(local, [*ORDER, "acme/local"])
        assert stats["reindexed"] == ["acme/local"]

    def test_a_changed_field_outside_the_text_is_re_indexed(self, local):
        # `kind` reaches the document (its "k") but not the text read for it.
        local["entries"]["acme/local"][0]["kind"] = "rule"
        stats = _build(local, [*ORDER, "acme/local"])
        assert stats["reindexed"] == ["acme/local"]
        assert _index()[0][-2]["k"] == "rule"

    def test_a_body_file_that_goes_missing_is_re_indexed(self, local):
        # An empty body reads as the same text as no file at all; only
        # `has_body` (the document's "m") tells them apart.
        local["entries"]["acme/local"] += _write(
            local["tmp"], "acme/local", {"local-three": ""})
        order = [*ORDER, "acme/local"]
        _build(local, order)
        (local["tmp"] / "acme__local" / "local-three" / "SKILL.md").unlink()
        stats = _build(local, order)
        assert stats["reindexed"] == ["acme/local"]
        assert _index()[0][-1].get("m") == 1

    def test_a_tap_that_gains_an_entry_is_re_indexed(self, local):
        local["entries"]["acme/local"] += _write(
            local["tmp"], "acme/local", {"local-three": "wombat"})
        stats = _build(local, [*ORDER, "acme/local"])
        assert stats["reindexed"] == ["acme/local"]

    def test_two_commitless_taps_are_told_apart(self, local):
        local["entries"]["acme/other"] = _write(
            local["tmp"], "acme/other", {"other-one": "local notes on tests"})
        local["roots"]["acme/other"] = local["tmp"] / "acme__other"
        local["commits"]["acme__other"] = ""
        order = [*ORDER, "acme/local", "acme/other"]
        assert _build(local, order)["reindexed"] == ["acme/other"]
        stats = _build(local, order)
        assert stats["reindexed"] == []
        raw = json.loads(rag.index_path().read_text(encoding="utf-8"))
        assert raw["commits"]["acme__local"] != raw["commits"]["acme__other"]


class TestMixedWriters:
    """Stores another boost wrote, read by this one's incremental build."""

    def test_a_store_the_old_writer_replaced_is_carried_and_gains_last(
            self, world):
        _rewrite_as_old_writer()
        world["commits"]["acme__b"] = "c2"
        stats = _build(world)
        assert stats["reused"] == ["acme/a", "acme/c"]
        got = _index()      # asserts `last` is back and right on every term
        assert got == _oracle(_flat(world, ["acme/a", "acme/c", "acme/b"]))

    def test_a_null_last_is_decoded_rather_than_trusted(self, world):
        # Nothing boost writes leaves one, but a NULL must read as unknown.
        _sql("UPDATE terms SET last = NULL")
        world["commits"]["acme__b"] = "c2"
        stats = _build(world)
        assert stats["reused"] == ["acme/a", "acme/c"]
        assert _index() == _oracle(_flat(world, ["acme/a", "acme/c",
                                                 "acme/b"]))

    def test_a_null_last_when_nothing_moved(self, world):
        _sql("UPDATE terms SET last = NULL")
        stats = _build(world)
        assert stats["reused"] == ORDER
        assert _index() == _oracle(_flat(world, ORDER))


class TestCorruptionHeals:
    """A store a decode would reject still sends the build to a full re-index."""

    def _rebuilt(self, world):
        world["commits"]["acme__b"] = "c2"
        stats = _build(world)
        assert (stats["reindexed"], stats["reused"]) == (ORDER, [])
        rag._CACHE.clear()
        hits = rag.retrieve("review", entries=_flat(world, ORDER))
        assert sorted(h["entry"]["name"] for h in hits) == ["beta-review",
                                                            "gamma-sql"]
        assert _index() == _oracle(_flat(world, ORDER))

    def test_a_tail_ending_inside_a_varint_past_the_last_drop(self, world):
        # `review` is in b (dropped) and c (kept past the drop), so its tail
        # is the stretch `_splice` copies without decoding.
        _set_blob("review", _blob("review") + b"\x80")
        self._rebuilt(world)

    def test_a_tail_with_a_varint_more_than_df_says(self, world):
        _set_blob("review", _blob("review") + b"\x05")
        self._rebuilt(world)

    def test_a_tail_with_a_whole_extra_posting(self, world):
        _set_blob("review", _blob("review") + b"\x01\x01")
        self._rebuilt(world)

    def test_a_df_short_of_a_spliced_blob(self, world):
        _sql("UPDATE terms SET df = df - 1 WHERE term = 'review'")
        self._rebuilt(world)

    def test_a_corrupt_blob_below_every_drop(self, world):
        # `pytest` is only in a, below the drop: copied whole, after a check.
        _set_blob("pytest", _blob("pytest") + b"\x80")
        self._rebuilt(world)

    def test_a_df_that_disagrees_with_a_copied_blob(self, world):
        _sql("UPDATE terms SET df = df + 1 WHERE term = 'pytest'")
        self._rebuilt(world)

    def test_an_empty_blob(self, world):
        _set_blob("pytest", b"")
        self._rebuilt(world)

    def test_a_last_past_the_documents_the_index_holds(self, world):
        # A store ahead of its JSON half: the docs it names do not exist.
        _sql("UPDATE terms SET last = 99 WHERE term = 'pytest'")
        self._rebuilt(world)

    def test_a_last_past_the_documents_when_only_a_tap_is_added(self, world):
        # Nothing dropped, so every blob is copied and the new tap's postings
        # are appended after `last`: the bound is the only check that sees it.
        # One past the last doc id: the six docs are 0..5.
        _sql("UPDATE terms SET last = 6 WHERE term = 'tests'")
        world["entries"]["acme/d"] = _write(world["tmp"], "acme/d",
                                            {"delta-tests": "more tests"})
        world["roots"]["acme/d"] = world["tmp"] / "acme__d"
        world["commits"]["acme__d"] = "c1"
        stats = _build(world, [*ORDER, "acme/d"])
        assert stats["reused"] == []
        assert _index() == _oracle(_flat(world, [*ORDER, "acme/d"]))

    def test_a_null_last_over_an_empty_blob(self, world):
        _sql("UPDATE terms SET last = NULL WHERE term = 'pytest'")
        _set_blob("pytest", b"")
        self._rebuilt(world)

    def test_a_negative_last(self, world):
        _sql("UPDATE terms SET last = -1 WHERE term = 'pytest'")
        self._rebuilt(world)

    def test_a_spliced_last_past_the_documents(self, world):
        _sql("UPDATE terms SET last = 99 WHERE term = 'review'")
        self._rebuilt(world)

    def test_a_blob_ending_inside_a_varint_before_its_last(self, world):
        # Decoded by `_splice` (it reaches the drop), not copied.
        _set_blob("review", b"\x83")
        self._rebuilt(world)

    def test_a_corrupt_blob_when_nothing_moved(self, world):
        _set_blob("pytest", _blob("pytest") + b"\x80")
        stats = _build(world)
        assert stats["reused"] == []
        assert _index() == _oracle(_flat(world, ORDER))

    def test_an_unreadable_store(self, world):
        rag.postings_path().write_bytes(b"not a database at all" * 100)
        world["commits"]["acme__b"] = "c2"
        stats = _build(world)
        assert stats["reused"] == []
        assert _index() == _oracle(_flat(world, ORDER))

    def test_a_corrupt_tail_inside_the_dropped_run_is_never_read(self, world):
        # `review`'s last doc is c's, and c moved: the walk stops at the run
        # it ends in, so the damage is cut off with it instead of costing a
        # full re-index.
        _set_blob("review", _blob("review") + b"\x80")
        world["commits"]["acme__c"] = "c2"
        stats = _build(world)
        assert stats["reused"] == ["acme/a", "acme/b"]
        assert _index() == _oracle(_flat(world, ORDER))

    def test_a_healed_store_survives_the_next_build(self, world):
        _set_blob("review", _blob("review") + b"\x80")
        self._rebuilt(world)
        world["commits"]["acme__a"] = "c3"
        stats = _build(world)
        assert stats["reused"] == ["acme/b", "acme/c"]
        rag._CACHE.clear()
        hits = rag.retrieve("review", entries=_flat(world, ORDER))
        assert sorted(h["entry"]["name"] for h in hits) == ["beta-review",
                                                            "gamma-sql"]
        _consistent(world)


class TestNothingToReuse:
    """A build that keeps no tap never reads the old index's docs.

    `reindex --force` is the recovery path for an index nothing else can
    heal, so it must not depend on the index it replaces: with no tap to
    keep, `_carry` would still walk ``old["docs"]`` and a malformed one
    would make every forced build raise the same way.
    """

    @pytest.fixture(params=[None, [{"n": "x"}]], ids=["null", "no-tap"])
    def malformed(self, request, world):
        # Valid JSON at the current INDEX_VERSION, store untouched: `_load_raw`
        # still returns it, so the build has an `old` to (not) read.
        raw = json.loads(rag.index_path().read_text(encoding="utf-8"))
        raw["docs"] = request.param
        rag.index_path().write_text(json.dumps(raw), encoding="utf-8")
        rag._CACHE.clear()
        assert rag._load_raw()["docs"] == request.param
        return world

    def _rebuilt_then_carried(self, world, stats):
        assert (stats["reindexed"], stats["reused"]) == (ORDER, [])
        assert _index() == _oracle(_flat(world, ORDER))
        world["commits"]["acme__b"] = "c3"
        stats = _build(world)
        assert stats["reused"] == ["acme/a", "acme/c"]
        _consistent(world)

    def test_a_forced_build_over_malformed_docs(self, malformed):
        rag._CACHE.clear()
        stats = rag.build(entries=_flat(malformed, ORDER), force=True)
        self._rebuilt_then_carried(malformed, stats)

    def test_every_tap_moved_over_malformed_docs(self, malformed):
        for safe in malformed["commits"]:
            malformed["commits"][safe] = "c2"
        self._rebuilt_then_carried(malformed, _build(malformed))


class TestConcurrentBuilder:
    """A second build that finishes while this one runs.

    Not a timing test: the second build runs synchronously from a hook, at
    the one point where this build's window would let it in.
    """

    def _nested_after_make_docs(self, monkeypatch, world, before=None):
        real = rag._make_docs
        fired: list[bool] = []

        def hooked(entries, tap_paths):
            out = real(entries, tap_paths)
            if not fired:
                fired.append(True)
                if before:
                    before()
                _build(world)
            return out
        monkeypatch.setattr(rag, "_make_docs", hooked)
        return fired

    def test_the_store_is_read_before_new_documents_are_made(
            self, world, monkeypatch):
        events: list[str] = []
        real_carry, real_make = rag._carry, rag._make_docs

        def carry(*a, **k):
            events.append("carry")
            return real_carry(*a, **k)

        def make(*a, **k):
            events.append("make")
            return real_make(*a, **k)
        monkeypatch.setattr(rag, "_carry", carry)
        monkeypatch.setattr(rag, "_make_docs", make)
        world["commits"]["acme__b"] = "c2"
        _build(world)
        assert events == ["carry", "make"]

    def test_a_failed_carry_makes_every_document_once(self, world,
                                                     monkeypatch):
        calls: list[list[str]] = []
        real = rag._make_docs

        def make(entries, tap_paths):
            calls.append(sorted({e["tap"] for e in entries}))
            return real(entries, tap_paths)
        monkeypatch.setattr(rag, "_make_docs", make)
        _set_blob("pytest", b"")
        world["commits"]["acme__b"] = "c2"
        _build(world)
        assert calls == [ORDER]

    def test_a_build_finishing_while_documents_are_made(self, world,
                                                        monkeypatch):
        world["commits"]["acme__b"] = "c2"
        fired = self._nested_after_make_docs(monkeypatch, world)
        _build(world)
        assert fired
        _consistent(world)

    def test_a_build_finishing_while_nothing_changed(self, world,
                                                     monkeypatch):
        # This build has nothing to drop or append, so it must still write
        # the postings its JSON half describes: the other build replaced them.
        def move():
            world["commits"]["acme__b"] = "c2"
        fired = self._nested_after_make_docs(monkeypatch, world, move)
        _build(world)
        assert fired
        _consistent(world)


class TestLegacyInlineIndex:
    def test_inline_postings_are_still_reused_through_kept_docs(self, world):
        # An index from before the SQLite store carries its postings inline;
        # there is no store for `_carry` to read.
        raw = json.loads(rag.index_path().read_text(encoding="utf-8"))
        raw["postings"] = {term: plist for term, (_b, plist)
                           in _index()[2].items()}
        rag.index_path().write_text(json.dumps(raw), encoding="utf-8")
        rag.postings_path().unlink()
        world["commits"]["acme__b"] = "c2"
        stats = _build(world)
        assert stats["reused"] == ["acme/a", "acme/c"]
        assert _index() == _oracle(_flat(world, ["acme/a", "acme/c",
                                                 "acme/b"]))


class TestImportShards:
    """A shard import keeps the other taps' postings the way a build does."""

    def _shard(self, world, tap, commit):
        docs = rag._make_docs(world["entries"][tap], world["roots"])
        return {"format": rag.SHARD_FORMAT, "engine": rag.ENGINE,
                "index_version": rag.INDEX_VERSION, "tap": tap,
                "commit": commit, "docs": docs}

    def test_an_import_equals_a_full_build_in_the_same_order(self, world):
        res = rag.import_shards([(self._shard(world, "acme/b", "c2"), "c2")])
        assert [ok for _t, ok, _r in res] == [True]
        got = _index()
        assert got == _oracle(_flat(world, ["acme/a", "acme/c", "acme/b"]))

    def test_two_shards_in_one_import(self, world):
        rag.import_shards([(self._shard(world, "acme/a", "c2"), "c2"),
                           (self._shard(world, "acme/c", "c2"), "c2")])
        got = _index()
        assert got == _oracle(_flat(world, ["acme/b", "acme/a", "acme/c"]))

    def test_the_kept_postings_are_carried_not_decoded(self, world,
                                                      monkeypatch):
        decoded: list[bytes] = []
        real = rag._decode_plist

        def spy(blob):
            decoded.append(blob)
            return real(blob)
        monkeypatch.setattr(rag, "_decode_plist", spy)
        rag.import_shards([(self._shard(world, "acme/b", "c2"), "c2")])
        assert not decoded
        raw = json.loads(rag.index_path().read_text(encoding="utf-8"))
        assert [d["t"] for d in raw["docs"]][-3:] == ["acme/b"] * 3

    def test_a_store_without_last_is_carried(self, world):
        _rewrite_as_old_writer()
        rag.import_shards([(self._shard(world, "acme/b", "c2"), "c2")])
        assert _index() == _oracle(_flat(world, ["acme/a", "acme/c",
                                                 "acme/b"]))

    def test_a_corrupt_store_drops_the_other_taps(self, world):
        # As before carrying: a store the import cannot read keeps no docs
        # it could not score, and the next search re-indexes those taps.
        _set_blob("review", _blob("review") + b"\x80")
        rag.import_shards([(self._shard(world, "acme/b", "c2"), "c2")])
        rag._CACHE.clear()
        raw = rag._load_raw()
        assert {d["t"] for d in raw["docs"]} == {"acme/b"}
        assert set(raw["commits"]) == {"acme__b"}
        assert _index() == _oracle(_flat(world, ["acme/b"]))

    def test_an_inline_index_still_imports(self, world):
        raw = json.loads(rag.index_path().read_text(encoding="utf-8"))
        raw["postings"] = {term: plist for term, (_b, plist)
                           in _index()[2].items()}
        rag.index_path().write_text(json.dumps(raw), encoding="utf-8")
        rag.postings_path().unlink()
        rag._CACHE.clear()
        rag.import_shards([(self._shard(world, "acme/b", "c2"), "c2")])
        assert _index() == _oracle(_flat(world, ["acme/a", "acme/c",
                                                 "acme/b"]))


class TestSave:
    def test_carried_docs_need_no_term_frequencies(self, sandbox):
        docs = [{"n": "x", "t": "o/r", "f": "x/SKILL.md", "k": "skill",
                 "c": 0, "l": 2, "snip": ""},
                {"n": "y", "t": "o/r", "f": "y/SKILL.md", "k": "skill",
                 "c": 0, "l": 1, "snip": "", "tf": {"cat": 1}}]
        carried = {"cat": (rag._encode_plist([[0, 2]]), 1, 0),
                   "dog": (rag._encode_plist([[0, 1]]), 1, 0)}
        stats = rag._save(docs, {}, carried=(1, carried))
        assert stats["tokens"] == 3
        assert rag.read_postings(["cat", "dog"]) == {"cat": [[0, 2], [1, 1]],
                                                     "dog": [[0, 1]]}


class TestSplice:
    def test_matches_decode_remap_encode(self):
        rnd = random.Random(7)  # noqa: S311  seeded test data, not a secret
        for _ in range(3000):
            n = rnd.randint(1, 300)
            ids = sorted(rnd.sample(range(n), rnd.randint(1, min(n, 40))))
            plist = [[d, rnd.choice([1, 2, 200, 70000])] for d in ids]
            keep = sorted(rnd.sample(range(n), rnd.randint(1, n)))
            drops = rag._dropped_ranges(keep, n)
            if not drops:
                continue
            new = {old: i for i, old in enumerate(keep)}
            want = [[new[d], tf] for d, tf in plist if d in new]
            got = rag._splice(rag._encode_plist(plist), len(plist),
                              plist[-1][0], drops)
            if not want:
                assert got is None
                continue
            assert got == (rag._encode_plist(want), len(want), want[-1][0])

    def test_a_blob_below_every_drop_is_returned_as_is(self):
        blob = rag._encode_plist([[0, 1], [3, 2]])
        assert rag._splice(blob, 2, 3, [(5, 9)]) == (blob, 2, 3)

    def test_a_blob_that_ends_inside_a_varint_raises(self):
        with pytest.raises(ValueError, match="inside a varint"):
            rag._splice(b"\x00\x01\x05\x80", 2, 5, [(1, 2)])

    def test_a_blob_that_ends_inside_a_gap_raises(self):
        # Stops before reaching the first run, mid-varint where a gap was due.
        with pytest.raises(ValueError, match="inside a varint"):
            rag._splice(b"\x00\x01\x80", 1, 5, [(1, 2)])

    def test_the_tail_past_the_last_run_is_copied_not_re_encoded(self):
        # 0x81 0x00 is a valid but non-canonical varint for 1, which no
        # encoder writes: it survives only if the tail is copied verbatim.
        blob = rag._encode_plist([[0, 1], [2, 1], [4, 1]]) + b"\x81\x00\x01"
        got = rag._splice(blob, 4, 5, [(1, 2)])
        assert got is not None
        assert got[0].endswith(b"\x81\x00\x01")
        assert rag._decode_plist(got[0]) == [[0, 1], [1, 1], [3, 1], [4, 1]]
        assert got[1:] == (4, 4)

    def test_varints_counts_every_terminating_byte(self):
        assert rag._varints(bytes(range(256))) == 128
        assert rag._varints(b"") == 0

    def test_intact(self):
        assert rag._intact(rag._encode_plist([[0, 1], [127, 127]]), 2)
        assert not rag._intact(b"", 0)
        assert not rag._intact(b"\x00\x81", 1)
        assert not rag._intact(b"\x00\x01", 2)

    def test_a_blob_that_ends_inside_a_pair_raises(self):
        with pytest.raises(ValueError, match="inside a varint or a pair"):
            rag._splice(b"\x00\x01\x05", 2, 5, [(1, 2)])

    def test_a_blob_that_ends_before_its_last_raises(self):
        with pytest.raises(ValueError, match="before its recorded last"):
            rag._splice(rag._encode_plist([[0, 1]]), 1, 5, [(2, 3)])

    def test_dropped_ranges(self):
        assert not rag._dropped_ranges([0, 1, 2], 3)
        assert rag._dropped_ranges([1, 2, 5], 8) == [(0, 1), (3, 5), (6, 8)]
        assert rag._dropped_ranges([], 2) == [(0, 2)]

    def test_encode_continues_from_prev(self):
        head = rag._encode_plist([[2, 1], [9, 3]])
        tail = rag._encode_plist([[12, 1], [300, 2]], 9)
        assert rag._decode_plist(head + tail) == [[2, 1], [9, 3], [12, 1],
                                                  [300, 2]]


#: Values either side of a varint's byte-width boundaries (127/128 is one byte
#: to two, 16383/16384 is two to three), so a shift that moves an id across
#: one changes the width of the gap that is re-encoded.
_EDGES = (1, 2, 126, 127, 128, 129, 16383, 16384, 16385, 70000)


def _remapped(plist, drops):
    """Decode, drop, renumber, encode: what any splice must return."""
    kept = []
    for doc, tf in plist:
        if any(s <= doc < e for s, e in drops):
            continue
        below = sum(e - s for s, e in drops if e <= doc)
        kept.append([doc - below, tf])
    if not kept:
        return None
    return rag._encode_plist(kept), len(kept), kept[-1][0]


def _random_case(rnd):
    """A posting list and dropped runs shaped like the ones `_carry` meets.

    Runs come from boundary points paired off in order, so they are
    disjoint, ascending and never adjacent, as `_dropped_ranges` makes them;
    the points favour posting ids and their neighbours, so first-, last-
    and single-id drops are common.
    """
    doc, plist = -1, []
    for _ in range(rnd.randint(1, 60)):
        doc += rnd.choice((1, 1, 2, 3, 50, *_EDGES)) if plist else rnd.choice(
            (1, 0, *_EDGES)) + (doc < 0)
        plist.append([doc, rnd.choice((1, 1, 3, *_EDGES))])
    n = plist[-1][0] + rnd.randint(1, 3)
    ids = [d for d, _ in plist]
    pool = {0, n, *(rnd.randrange(n) for _ in range(3))}
    for d in rnd.sample(ids, min(len(ids), 6)):
        pool.update((d, d + 1, max(d - 1, 0)))
    points = sorted(p for p in pool if 0 <= p <= n)
    points = sorted(rnd.sample(points, rnd.randint(1, len(points)) // 2 * 2))
    drops = list(zip(points[::2], points[1::2], strict=True))
    return plist, drops


class TestSpliceCopy:
    """`_splice_copy` copies the kept stretches of a blob instead of walking it.

    The byte walk it replaces stays as `_splice_walk`, the fallback for a
    blob the copy cannot trust, so it is also the oracle here: the same
    bytes, the same df and the same last, for every input. These call the
    copy directly: `_splice` hands blobs whose dropped runs all end early to
    the walk, which would take most of these cases away from it.
    """

    @pytest.fixture
    def walks(self, monkeypatch):
        """Every call `_splice` makes to the walk, still answered by it."""
        calls = []
        real = rag._splice_walk

        def spy(*args):
            calls.append(args)
            return real(*args)

        monkeypatch.setattr(rag, "_splice_walk", spy)
        return calls

    def test_matches_a_decode_over_random_cases(self, walks):
        rnd = random.Random(15)  # noqa: S311  seeded test data, not a secret
        cases = emptied = multi_byte = 0
        for _ in range(4000):
            plist, drops = _random_case(rnd)
            if not drops:
                continue
            blob = rag._encode_plist(plist)
            got = rag._splice_copy(blob, len(plist), plist[-1][0], drops)
            assert got == _remapped(plist, drops), (plist, drops)
            cases += 1
            emptied += got is None
            multi_byte += any(b & 0x80 for b in blob)
        # Every case took the fast path, and the corpus reaches the shapes
        # it claims to: all-dropped terms and multi-byte varints.
        assert not walks
        assert cases > 3000
        assert emptied > 50
        assert multi_byte > 1000

    def test_agrees_with_the_walk_byte_for_byte(self):
        rnd = random.Random(16)  # noqa: S311  seeded test data, not a secret
        walk = rag._splice_walk
        for _ in range(3000):
            plist, drops = _random_case(rnd)
            if not drops:
                continue
            args = (rag._encode_plist(plist), len(plist), plist[-1][0], drops)
            assert rag._splice_copy(*args) == walk(*args), (plist, drops)

    def test_drops_from_kept_sets_like_carry_makes_them(self, walks):
        rnd = random.Random(17)  # noqa: S311  seeded test data, not a secret
        for _ in range(2000):
            n = rnd.randint(1, 400)
            ids = sorted(rnd.sample(range(n), rnd.randint(1, min(n, 40))))
            plist = [[d, rnd.choice(_EDGES)] for d in ids]
            keep = sorted(rnd.sample(range(n), rnd.randint(0, n)))
            drops = rag._dropped_ranges(keep, n)
            if not drops:
                continue
            args = (rag._encode_plist(plist), len(plist), plist[-1][0], drops)
            assert rag._splice_copy(*args) == _remapped(plist, drops)
        assert not walks

    def test_no_drops_returns_the_blob_unchanged(self, walks):
        blob = rag._encode_plist([[0, 1], [200, 128], [20000, 3]])
        assert rag._splice_copy(blob, 3, 20000, []) == (blob, 3, 20000)
        assert not walks

    def test_a_first_id_drop_shifts_every_id(self, walks):
        blob = rag._encode_plist([[0, 1], [129, 2], [300, 128]])
        got = rag._splice_copy(blob, 3, 300, [(0, 2)])
        # 129 -> 127 re-encodes a two-byte gap as one; 300 -> 298 keeps its
        # gap of 171 and its tf of 128, both copied as they were.
        assert got == (b"\x7f\x02\xab\x01\x80\x01", 2, 298)
        assert not walks

    def test_a_shift_across_the_two_to_three_byte_boundary(self, walks):
        blob = rag._encode_plist([[16384, 1], [16390, 16384]])
        assert blob == b"\x80\x80\x01\x01\x06\x80\x80\x01"
        got = rag._splice_copy(blob, 2, 16390, [(3, 4)])
        assert got == (b"\xff\x7f\x01\x06\x80\x80\x01", 2, 16389)
        assert not walks

    def test_a_last_id_drop(self, walks):
        blob = rag._encode_plist([[3, 1], [7, 1]])
        assert rag._splice_copy(blob, 2, 7, [(7, 8)]) == (b"\x03\x01", 1, 3)
        assert rag._splice_copy(blob, 2, 7, [(4, 8)]) == (b"\x03\x01", 1, 3)
        assert not walks

    def test_a_single_posting(self, walks):
        blob = rag._encode_plist([[5, 9]])
        assert rag._splice_copy(blob, 1, 5, [(1, 3)]) == (b"\x03\x09", 1, 3)
        assert rag._splice_copy(blob, 1, 5, [(5, 6)]) is None
        assert not walks

    def test_every_posting_dropped(self, walks):
        blob = rag._encode_plist([[1, 1], [2, 200], [9, 1]])
        assert rag._splice_copy(blob, 3, 9, [(0, 3), (9, 10)]) is None
        assert rag._splice_copy(blob, 3, 9, [(1, 10)]) is None
        assert not walks

    def test_runs_with_no_posting_in_them_still_shift(self, walks):
        blob = rag._encode_plist([[0, 5], [10, 1], [20, 1], [30, 1]])
        got = rag._splice_copy(blob, 4, 30, [(2, 4), (12, 15), (31, 40)])
        # 0 -> 0, 10 -> 8, 20 -> 15, 30 -> 25: gaps 0, 8, 7 and a copied 10.
        assert got == (b"\x00\x05\x08\x01\x07\x01\x0a\x01", 4, 25)
        assert not walks

    def test_drops_both_sides_of_a_kept_stretch(self, walks):
        plist = [[0, 1], [4, 2], [5, 300], [6, 1], [9, 1], [12, 7]]
        blob = rag._encode_plist(plist)
        got = rag._splice_copy(blob, 6, 12, [(0, 1), (8, 10)])
        assert got == (rag._encode_plist([[3, 2], [4, 300], [5, 1], [9, 7]]),
                       4, 9)
        assert not walks

    def test_a_blob_that_fails_intact_takes_the_walk(self, walks):
        # Three postings where the terms table says two: the walk counts
        # what df says, which `_carry`'s `_intact` check then refuses.
        blob = rag._encode_plist([[0, 1], [2, 1], [4, 1]])
        got = rag._splice_copy(blob, 2, 4, [(1, 2)])
        assert got == (b"\x00\x01\x01\x01\x02\x01", 2, 3)
        assert len(walks) == 1

    def test_a_recorded_last_below_the_real_one_takes_the_walk(self, walks):
        blob = rag._encode_plist([[0, 1], [3, 1], [9, 1]])
        got = rag._splice_copy(blob, 3, 3, [(1, 2)])
        # The walk trusts `last` (3 -> 2); the blob's own last is 9 -> 8.
        assert got == (b"\x00\x01\x02\x01\x06\x01", 3, 2)
        assert len(walks) == 1

    def test_a_recorded_last_past_the_real_one_takes_the_walk(self, walks):
        with pytest.raises(ValueError, match="before its recorded last"):
            rag._splice_copy(rag._encode_plist([[0, 1]]), 1, 5, [(2, 3)])
        assert len(walks) == 1

    def test_a_non_canonical_varint_takes_the_walk(self, walks):
        # `\x81\x00` spells 1 in two bytes. It sits in the stretch between
        # two runs, which the walk re-encodes, so only the walk gives the
        # bytes the walk always gave.
        blob = b"\x00\x01\x02\x01\x02\x81\x00\x02\x01"
        assert rag._decode_plist(blob) == [[0, 1], [2, 1], [4, 1], [6, 1]]
        got = rag._splice_copy(blob, 4, 6, [(1, 2), (5, 6)])
        assert got == (b"\x00\x01\x01\x01\x02\x01\x01\x01", 4, 4)
        assert len(walks) == 1

    def test_a_non_canonical_last_varint_takes_the_walk(self, walks):
        blob = rag._encode_plist([[0, 1], [3, 1]])[:-1] + b"\x81\x00"
        assert rag._decode_plist(blob) == [[0, 1], [3, 1]]
        rag._splice_copy(blob, 2, 3, [(1, 2)])
        assert len(walks) == 1

    def test_non_canonical_blobs_match_the_walk(self):
        rnd = random.Random(18)  # noqa: S311  seeded test data, not a secret
        walk = rag._splice_walk
        for _ in range(1500):
            plist, drops = _random_case(rnd)
            if not drops:
                continue
            # Respell one varint with a redundant zero group: same value,
            # one byte longer, the shape no encoder writes.
            blob = bytearray(rag._encode_plist(plist))
            end = rnd.choice([i for i, b in enumerate(blob) if b < 0x80])
            blob[end:end + 1] = bytes((blob[end] | 0x80, 0))
            assert rag._decode_plist(bytes(blob)) == plist
            args = (bytes(blob), len(plist), plist[-1][0], drops)
            assert rag._splice_copy(*args) == walk(*args), (plist, drops, end)

    def test_an_empty_blob_takes_the_walk(self, walks):
        with pytest.raises(ValueError, match="before its recorded last"):
            rag._splice_copy(b"", 0, 3, [(1, 2)])
        assert len(walks) == 1


class TestSpliceRoute:
    """`_splice` walks a blob whose dropped runs all end early, copies the rest.

    The walk reads up to the end of the last run at or below ``last``,
    re-encodes every kept posting from the first run on, and copies the rest
    unread; the copy decodes the whole blob before it copies anything. So the
    walk takes a blob when what it reads plus what it re-encodes stays under
    half of ``last``'s ids. Both give the same result, so only the route
    tells them apart.
    """

    @pytest.fixture
    def routes(self, monkeypatch):
        """The name of each splice `_splice` hands a blob to, in call order."""
        calls = []

        def spy(name, real):
            def call(*args):
                calls.append(name)
                return real(*args)
            return call

        for name in ("_splice_walk", "_splice_copy"):
            monkeypatch.setattr(rag, name, spy(name, getattr(rag, name)))
        return calls

    @staticmethod
    def _splice(plist, drops):
        return rag._splice(rag._encode_plist(plist), len(plist), plist[-1][0],
                           drops)

    def test_a_run_ending_under_half_of_last_walks(self, routes):
        plist = [[0, 1], [2, 5], [7, 2]]
        # The run ends at 3, and 2 * 3 < 7.
        assert self._splice(plist, [(2, 3)]) == (b"\x00\x01\x06\x02", 2, 6)
        assert routes == ["_splice_walk"]

    def test_a_run_ending_at_half_of_last_copies(self, routes):
        plist = [[0, 1], [2, 5], [6, 2]]
        assert self._splice(plist, [(2, 3)]) == (b"\x00\x01\x05\x02", 2, 5)
        assert routes == ["_splice_copy"]

    def test_a_run_ending_past_half_of_last_copies(self, routes):
        plist = [[0, 1], [3, 5], [7, 2]]
        assert self._splice(plist, [(3, 4)]) == (b"\x00\x01\x06\x02", 2, 6)
        assert routes == ["_splice_copy"]

    def test_the_last_run_at_or_below_last_decides(self, routes):
        plist = [[0, 1], [5, 1], [9, 1], [11, 1]]
        # Two early runs, then one ending at 10 of 11: the copy.
        got = self._splice(plist, [(1, 2), (3, 4), (9, 10)])
        assert got == (b"\x00\x01\x03\x01\x05\x01", 3, 8)
        assert routes == ["_splice_copy"]

    def test_runs_past_last_do_not_count(self, routes):
        plist = [[0, 1], [5, 1], [13, 1]]
        # Reads to 4 and re-encodes from 1 to 3: 2 * (4 + 2) < 13. The run
        # at 40 would send it to the copy.
        got = self._splice(plist, [(1, 2), (3, 4), (40, 50)])
        assert got == (b"\x00\x01\x03\x01\x08\x01", 3, 11)
        assert routes == ["_splice_walk"]

    def test_the_stretch_between_runs_counts(self, routes):
        # Reads to 6 and re-encodes from 1 to 5: 2 * (6 + 4) is not < 20,
        # though 2 * 6 alone is.
        plist = [[0, 1], [1, 1], [5, 1], [20, 1]]
        drops = [(1, 2), (5, 6)]
        assert self._splice(plist, drops) == _remapped(plist, drops)
        assert routes == ["_splice_copy"]

    def test_a_stretch_just_under_the_cutoff_walks(self, routes):
        plist = [[0, 1], [1, 1], [5, 1], [21, 1]]
        drops = [(1, 2), (5, 6)]
        assert self._splice(plist, drops) == _remapped(plist, drops)
        assert routes == ["_splice_walk"]

    @pytest.mark.parametrize(("last", "route"), [(28, "_splice_copy"),
                                                 (29, "_splice_walk")])
    def test_the_stretch_runs_from_the_first_run(self, routes, last, route):
        # Reads to 8 and re-encodes from 1 to 7: 2 * (8 + 6) = 28.
        plist = [[0, 1], [1, 2], [7, 3], [last, 1]]
        drops = [(1, 2), (5, 6), (7, 8)]
        assert self._splice(plist, drops) == _remapped(plist, drops)
        assert routes == [route]

    def test_a_run_starting_at_last_counts(self, routes):
        plist = [[0, 1], [5, 1], [11, 1]]
        assert self._splice(plist, [(1, 2), (11, 12)]) == (b"\x00\x01\x04\x01",
                                                           2, 4)
        assert routes == ["_splice_copy"]

    def test_no_drops_copies(self, routes):
        blob = rag._encode_plist([[0, 1], [200, 128]])
        assert rag._splice(blob, 2, 200, []) == (blob, 2, 200)
        assert routes == ["_splice_copy"]

    def test_every_run_past_last_copies(self, routes):
        blob = rag._encode_plist([[0, 1], [200, 128]])
        assert rag._splice(blob, 2, 200, [(201, 300)]) == (blob, 2, 200)
        assert routes == ["_splice_copy"]

    def test_both_routes_match_a_decode_over_random_cases(self, routes):
        rnd = random.Random(19)  # noqa: S311  seeded test data, not a secret
        multi_run_walks = 0
        for _ in range(3000):
            plist, drops = _random_case(rnd)
            last = plist[-1][0]
            # The same list again with only the runs in its first third,
            # the shape the walk is chosen for.
            early = [r for r in drops if 3 * r[1] <= last]
            for runs in (drops, early):
                if not runs:
                    continue
                before = len(routes)
                assert self._splice(plist, runs) == _remapped(plist, runs), (
                    plist, runs)
                multi_run_walks += (routes[before:] == ["_splice_walk"]
                                    and runs[1:2] != [] and runs[1][0] <= last)
        # Canonical blobs, so the copy never hands one on to the walk: each
        # call is one route, and the corpus takes both, the walk often with
        # several runs (1,778 walks, 949 of them multi-run, and 3,096 copies
        # for this seed).
        assert len(routes) > 4500
        assert routes.count("_splice_walk") > 1500
        assert routes.count("_splice_copy") > 2500
        assert multi_run_walks > 800
