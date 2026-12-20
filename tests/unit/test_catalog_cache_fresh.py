# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`catalog.cache_is_fresh` and `catalog.name_index`.

`update` and `heal` ask `cache_is_fresh` before rescanning a tap, so every way
a cache can be stale must answer False (or the CACHE_FORMAT backfill and a
moved tap stop reaching disk), and a current cache must answer True (or both
commands rescan everything and invalidate the search index on a no-op run).
"""
from __future__ import annotations

import json
import os
import sys

import pytest

from boost_cli.core import catalog, config, gitutil, paths, registry, util


def _tap(boost, tapped):
    return registry.get("fixture-tap")


def _rewrite(tap, **fields):
    data = json.loads(tap.cache_file.read_text(encoding="utf-8"))
    data.update(fields)
    tap.cache_file.write_text(json.dumps(data), encoding="utf-8")
    catalog._ENTRY_CACHE.clear()


def test_a_cache_just_rebuilt_is_fresh(boost, tapped):
    tap = _tap(boost, tapped)
    catalog.rebuild_tap(tap)
    assert catalog.cache_is_fresh(tap) is True


def test_a_missing_cache_is_not_fresh(boost, tapped):
    tap = _tap(boost, tapped)
    tap.cache_file.unlink()
    assert catalog.cache_is_fresh(tap) is False


def test_a_corrupt_cache_is_not_fresh(boost, tapped):
    tap = _tap(boost, tapped)
    tap.cache_file.write_text("{not json", encoding="utf-8")
    catalog._ENTRY_CACHE.clear()
    assert catalog.cache_is_fresh(tap) is False


def test_an_older_format_is_not_fresh_even_at_head(boost, tapped):
    # The backfill path: an old-format cache at the right commit must still
    # be rescanned, or a CACHE_FORMAT bump never reaches it.
    tap = _tap(boost, tapped)
    _rewrite(tap, format=catalog.CACHE_FORMAT - 1)
    assert catalog.cache_is_fresh(tap) is False
    _rewrite(tap, format=catalog.CACHE_FORMAT)
    assert catalog.cache_is_fresh(tap) is True


def test_a_cache_scanned_at_another_commit_is_not_fresh(boost, tapped):
    tap = _tap(boost, tapped)
    _rewrite(tap, commit="0" * 40)
    assert catalog.cache_is_fresh(tap) is False


def test_an_explicit_head_is_compared_without_asking_git(boost, tapped,
                                                         monkeypatch):
    tap = _tap(boost, tapped)
    head = gitutil.head_commit(tap.path)
    calls = []
    monkeypatch.setattr(gitutil, "head_commit",
                        lambda p: calls.append(p) or head)
    assert catalog.cache_is_fresh(tap, head) is True
    assert catalog.cache_is_fresh(tap, "f" * 40) is False
    assert calls == []
    assert catalog.cache_is_fresh(tap) is True
    assert calls == [tap.path]


def test_a_star_changed_since_the_scan_is_not_fresh(boost, tapped):
    # Each entry stamps the tap's ★ at scan time; `heal` unstarring a tap
    # relies on the rescan that this answer triggers.
    tap = _tap(boost, tapped)
    assert tap.curated is False
    data = json.loads(tap.cache_file.read_text(encoding="utf-8"))
    for e in data["skills"]:
        e["curated"] = True
    tap.cache_file.write_text(json.dumps(data), encoding="utf-8")
    catalog._ENTRY_CACHE.clear()
    assert catalog.cache_is_fresh(tap) is False
    for e in data["skills"]:
        e["curated"] = False
    tap.cache_file.write_text(json.dumps(data), encoding="utf-8")
    catalog._ENTRY_CACHE.clear()
    assert catalog.cache_is_fresh(tap) is True


def test_a_category_moved_since_the_scan_is_not_fresh(boost, tapped,
                                                      monkeypatch):
    # Entries inherit the tap's curated category at scan time, so `update`
    # and `heal` must rescan a tap recategorised in registries.json — at the
    # same commit and format, or the move never reaches a tapped machine.
    tap = _tap(boost, tapped)
    _rewrite(tap, tap_category="backend")
    assert catalog.cache_is_fresh(tap) is False
    monkeypatch.setattr(config, "registry_categories",
                        lambda: {tap.name: "backend"})
    catalog._ENTRY_CACHE.clear()
    assert catalog.cache_is_fresh(tap) is True
    _rewrite(tap, tap_category="general")
    assert catalog.cache_is_fresh(tap) is False


def test_an_empty_cache_at_head_is_fresh(boost, tapped):
    tap = _tap(boost, tapped)
    _rewrite(tap, skills=[])
    assert catalog.cache_is_fresh(tap) is True


def test_two_unknown_commits_are_not_a_match(boost, tapped):
    # A cache that recorded no commit and a HEAD git cannot resolve: equal
    # strings, but nothing proves the tree is the one that was scanned.
    tap = _tap(boost, tapped)
    _rewrite(tap, commit="")
    assert catalog.cache_is_fresh(tap, "") is False
    _rewrite(tap, commit=None)
    assert catalog.cache_is_fresh(tap, "") is False


def test_a_non_string_commit_reads_as_unknown(boost, tapped):
    tap = _tap(boost, tapped)
    _rewrite(tap, commit=12345)
    assert catalog._cache_record(tap)[2] == ""


def test_cached_tap_keeps_its_two_field_shape(boost, tapped):
    tap = _tap(boost, tapped)
    skills, current = catalog._cached_tap(tap)
    assert current is True
    assert {e["name"] for e in skills} >= {"brainstorming"}


def test_name_index_groups_in_order():
    a1 = {"name": "a", "tap": "t1"}
    b = {"name": "b", "tap": "t1"}
    a2 = {"name": "a", "tap": "t2"}
    idx = catalog.name_index([a1, b, a2])
    assert idx == {"a": [a1, a2], "b": [b]}
    assert idx["a"][0] is a1 and idx["a"][1] is a2
    assert catalog.name_index([]) == {}


def test_a_tap_whose_clone_is_gone_is_not_fresh(boost, tapped, monkeypatch):
    # No clone means no HEAD to compare against, and git must not be asked
    # about a directory that is not there.
    tap = _tap(boost, tapped)
    calls = []
    monkeypatch.setattr(gitutil, "head_commit",
                        lambda p: calls.append(p) or "x")
    util.rmtree(tap.path)            # read-only git objects on Windows
    assert tap.is_cloned is False
    assert catalog.cache_is_fresh(tap) is False
    assert calls == []


# ── stale_commit: the staleness load_tap does not repair by itself ─────────
def test_stale_commit_names_both_commits(boost, tapped):
    tap = _tap(boost, tapped)
    head = gitutil.head_commit(tap.path)
    assert catalog.stale_commit(tap) is None
    _rewrite(tap, commit="0" * 40)
    assert catalog.stale_commit(tap) == ("0" * 40, head)
    assert catalog.stale_commit(tap, head="1" * 40) == ("0" * 40, "1" * 40)
    assert catalog.stale_commit(tap, head="0" * 40) is None


def test_stale_commit_needs_both_sides_known(boost, tapped):
    # Two unknowns are not a mismatch, and neither is one: an unrecorded
    # commit (an old cache) or an unresolvable HEAD says nothing either way.
    tap = _tap(boost, tapped)
    assert catalog.stale_commit(tap, head="") is None
    _rewrite(tap, commit="")
    assert catalog.stale_commit(tap) is None
    _rewrite(tap, commit=None)
    assert catalog.stale_commit(tap) is None
    tap.cache_file.unlink()
    catalog._ENTRY_CACHE.clear()
    assert catalog.stale_commit(tap) is None


def test_stale_commit_ignores_an_old_format(boost, tapped):
    # load_tap rescans an old format on its own, so the format is not this
    # fault: the answer turns on the commit alone, whatever the format says.
    tap = _tap(boost, tapped)
    head = gitutil.head_commit(tap.path)
    _rewrite(tap, format=catalog.CACHE_FORMAT - 1)
    assert catalog.cache_is_fresh(tap) is False
    assert catalog.stale_commit(tap) is None
    _rewrite(tap, commit="0" * 40)
    assert catalog.stale_commit(tap) == ("0" * 40, head)


def test_stale_commit_hint_names_the_tap_and_heal(boost, tapped):
    tap = _tap(boost, tapped)
    assert catalog.stale_commit_hint() is None
    _rewrite(tap, commit="0" * 40)
    assert catalog.stale_commit_hint() == (
        "the catalog of fixture-tap was scanned at an older commit than its "
        "clone — `boost heal` rescans it")


def test_join_hints():
    assert catalog.join_hints(None, None) is None
    assert catalog.join_hints("", None) is None
    assert catalog.join_hints("a", None) == "a"
    assert catalog.join_hints(None, "b") == "b"
    assert catalog.join_hints("a", "b") == "a; b"


# ── stale_commit's header read (_cache_commit) ─────────────────────────────
# Doctor asks stale_commit of every tap, and base parsed each whole cache for
# its one `commit` field. The header can clear a tap; only the whole file may
# convict one, so every answer below is the one the full parse gives.
_ROWS = ',\n "skills": '


def _canonical(tap, text=None, **fields):
    """Write the cache as :func:`catalog.rebuild_tap` does (``indent=1``,
    ``skills`` last), with ``fields`` changed, and drop the memo."""
    if text is None:
        data = json.loads(tap.cache_file.read_text(encoding="utf-8"))
        data.update(fields)
        data["skills"] = data.pop("skills")
        text = json.dumps(data, indent=1)
    tap.cache_file.write_bytes(text.encode("utf-8"))
    catalog._ENTRY_CACHE.clear()
    return text


def _truncated(tap, **fields):
    """Cut a canonical cache off inside its rows, so its header parses and
    the file does not -> the whole text it was cut from."""
    text = _canonical(tap, **fields)
    _canonical(tap, text=text[:text.index(_ROWS) + len(_ROWS) + 40])
    return text


@pytest.fixture()
def full_reads(monkeypatch):
    """The cache files :func:`catalog._cache_record` parsed whole."""
    seen: list = []
    real = catalog.jsonstate.read_object

    def counting(path, *a, **k):
        if path.parent == paths.cache_dir():
            seen.append(path.name)
        return real(path, *a, **k)

    monkeypatch.setattr(catalog.jsonstate, "read_object", counting)
    return seen


@pytest.fixture()
def heads(monkeypatch):
    """The clones :func:`gitutil.head_commit` was asked about."""
    seen: list = []
    real = gitutil.head_commit
    monkeypatch.setattr(gitutil, "head_commit",
                        lambda p: seen.append(p) or real(p))
    return seen


class TestCacheCommit:
    def test_the_header_names_the_commit_without_the_rows(self, boost, tapped,
                                                          full_reads):
        tap = _tap(boost, tapped)
        head = gitutil.head_commit(tap.path)
        _canonical(tap)
        assert catalog._cache_commit(tap) == head
        assert full_reads == []
        assert str(tap.cache_file) not in catalog._ENTRY_CACHE

    def test_the_memo_answers_while_its_stamp_holds(self, boost, tapped,
                                                    full_reads):
        tap = _tap(boost, tapped)
        _canonical(tap, commit="1" * 40)
        st = tap.cache_file.stat()
        stamp = (st.st_mtime_ns, st.st_size)
        key = str(tap.cache_file)
        catalog._ENTRY_CACHE[key] = (stamp, [], True, "2" * 40, "2" * 40, 1)
        assert catalog._cache_commit(tap) == "2" * 40
        catalog._ENTRY_CACHE[key] = ((stamp[0] + 1, stamp[1]), [], True,
                                     "2" * 40, "2" * 40, 1)
        assert catalog._cache_commit(tap) == "1" * 40
        catalog._ENTRY_CACHE[key] = ((stamp[0], stamp[1] + 1), [], True,
                                     "2" * 40, "2" * 40, 1)
        assert catalog._cache_commit(tap) == "1" * 40
        assert full_reads == []

    def test_a_header_without_a_commit_cannot_say(self, boost, tapped,
                                                  full_reads):
        # `commit` could still follow `skills` in a file boost did not write.
        tap = _tap(boost, tapped)
        text = _canonical(tap)
        data = json.loads(text)
        del data["commit"]
        data["skills"] = data.pop("skills")
        _canonical(tap, text=json.dumps(data, indent=1))
        assert catalog._cache_commit(tap) is None
        assert full_reads == []

    @pytest.mark.parametrize("value", [None, 12345, ["a"]])
    def test_a_non_string_commit_reads_as_unrecorded(self, boost, tapped,
                                                     value):
        tap = _tap(boost, tapped)
        _canonical(tap, commit=value)
        assert catalog._cache_commit(tap) == ""
        assert catalog._cache_record(tap)[2] == ""      # the full read agrees

    def test_a_compact_cache_cannot_say(self, boost, tapped):
        tap = _tap(boost, tapped)
        _rewrite(tap)                                    # json.dumps, no indent
        assert catalog._cache_commit(tap) is None

    def test_a_crlf_cache_cannot_say_and_the_full_read_answers(
            self, boost, tapped, full_reads):
        """What the non-atomic fallback write leaves on Windows, where
        ``write_text`` translates newlines: no rows key, so the whole file
        is read, and it is still valid JSON with a commit to compare."""
        tap = _tap(boost, tapped)
        head = gitutil.head_commit(tap.path)
        text = _canonical(tap, commit="0" * 40)
        _canonical(tap, text=text.replace("\n", "\r\n"))
        assert catalog._cache_commit(tap) is None
        assert catalog.stale_commit(tap) == ("0" * 40, head)
        assert full_reads == [tap.cache_file.name]

    def test_a_bom_is_read_past_as_the_full_read_does(self, boost, tapped):
        tap = _tap(boost, tapped)
        text = _canonical(tap, commit="3" * 40)
        _canonical(tap, text="﻿" + text)
        assert catalog._cache_commit(tap) == "3" * 40
        assert catalog._cache_record(tap)[2] == "3" * 40

    @staticmethod
    def _rows_key_ending_at(tap, end: int) -> str:
        """A canonical cache whose rows key's last byte is byte ``end``
        (1-based), padded through ``url``."""
        text = _canonical(tap, url="", commit="4" * 40)
        pad = end - (text.encode("utf-8").index(_ROWS.encode()) + len(_ROWS))
        assert pad >= 0
        return _canonical(tap, url="u" * pad, commit="4" * 40)

    def test_a_rows_key_inside_the_first_8_kb_is_found(self, boost, tapped):
        tap = _tap(boost, tapped)
        text = self._rows_key_ending_at(tap, 8192)
        assert text.index(_ROWS) + len(_ROWS) == 8192
        assert catalog._cache_commit(tap) == "4" * 40

    def test_a_rows_key_past_the_first_8_kb_cannot_say(self, boost, tapped):
        tap = _tap(boost, tapped)
        text = self._rows_key_ending_at(tap, 8193)
        assert text.index(_ROWS) + len(_ROWS) == 8193
        assert catalog._cache_commit(tap) is None

    def test_a_character_split_at_8_kb_past_the_header_is_not_decoded(
            self, boost, tapped):
        # Only the bytes before the rows key are decoded, so a multibyte
        # character the 8 KB read cuts in two is never looked at. (boost
        # writes ASCII, `ensure_ascii`; a hand-edited cache need not be.)
        tap = _tap(boost, tapped)
        text = _canonical(tap, commit="5" * 40)
        data = json.loads(text)
        data["skills"] = [{"name": "x", "description": "é" * 6000}]
        for lead in range(2):
            data["skills"][0]["name"] = "x" * (1 + lead)
            raw = json.dumps(data, indent=1, ensure_ascii=False).encode()
            if raw[8191] == 0xC3:                 # the first byte of an é
                break
        assert raw[8191] == 0xC3
        _canonical(tap, text=raw.decode("utf-8"))
        assert catalog._cache_commit(tap) == "5" * 40

    def test_a_reserved_name_s_file_is_never_read(self, boost, tapped):
        tap = _tap(boost, tapped)
        text = _canonical(tap)
        own = registry.Tap(name="rag_index", url="")
        assert own.owns_cache_file is False
        own.cache_file.write_text(text, encoding="utf-8")
        assert catalog._cache_commit(own) is None

    def test_a_missing_cache_cannot_say(self, boost, tapped):
        tap = _tap(boost, tapped)
        tap.cache_file.unlink()
        catalog._ENTRY_CACHE.clear()
        assert catalog._cache_commit(tap) is None

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="chmod cannot make a file unreadable on Windows")
    @pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                        reason="root ignores mode bits")
    def test_an_unreadable_cache_cannot_say(self, boost, tapped):
        tap = _tap(boost, tapped)
        _canonical(tap)
        tap.cache_file.chmod(0)
        try:
            assert catalog._cache_commit(tap) is None
            assert catalog.stale_commit(tap, head="9" * 40) is None
        finally:
            tap.cache_file.chmod(0o600)


class TestStaleCommitReadsTheHeader:
    def test_a_header_at_head_clears_the_tap_without_the_rows(
            self, boost, tapped, full_reads):
        tap = _tap(boost, tapped)
        _canonical(tap)
        assert catalog.stale_commit(tap) is None
        assert full_reads == []

    def test_a_header_off_head_is_confirmed_by_the_whole_file(
            self, boost, tapped, full_reads):
        tap = _tap(boost, tapped)
        head = gitutil.head_commit(tap.path)
        _canonical(tap, commit="0" * 40)
        assert catalog.stale_commit(tap) == ("0" * 40, head)
        assert catalog.stale_commit(tap, head="1" * 40) == ("0" * 40, "1" * 40)
        assert catalog.stale_commit(tap, head="0" * 40) is None
        assert full_reads == [tap.cache_file.name]      # then memoized

    @pytest.mark.parametrize("head", [None, "1" * 40])
    def test_a_truncated_body_is_not_stale_whatever_its_header_says(
            self, boost, tapped, full_reads, head):
        """The full read is the spec: a cache that does not parse records no
        commit, so the tap is not reported stale. Its header alone named
        another commit, which reported it stale and sent the user to
        `boost heal`."""
        tap = _tap(boost, tapped)
        _truncated(tap, commit="0" * 40)
        assert catalog._cache_commit(tap) == "0" * 40
        assert catalog._cache_record(tap) is None
        catalog._ENTRY_CACHE.clear()
        full_reads.clear()
        assert catalog.stale_commit(tap, head=head) is None
        assert full_reads == [tap.cache_file.name]

    def test_a_truncated_body_at_head_is_not_stale(self, boost, tapped):
        tap = _tap(boost, tapped)
        _truncated(tap)
        assert catalog.stale_commit(tap) is None

    def test_an_unrecorded_header_commit_asks_nothing_more(
            self, boost, tapped, full_reads, heads):
        tap = _tap(boost, tapped)
        _canonical(tap, commit="")
        assert catalog.stale_commit(tap) is None
        assert (full_reads, heads) == ([], [])

    def test_an_unresolvable_head_reads_no_rows(self, boost, tapped,
                                                full_reads):
        tap = _tap(boost, tapped)
        _canonical(tap, commit="0" * 40)
        assert catalog.stale_commit(tap, head="") is None
        assert full_reads == []

    def test_a_head_passed_in_is_not_asked_of_git(self, boost, tapped, heads):
        tap = _tap(boost, tapped)
        _canonical(tap, commit="0" * 40)
        assert catalog.stale_commit(tap, head="0" * 40) is None
        assert catalog.stale_commit(tap, head="1" * 40) == ("0" * 40, "1" * 40)
        assert heads == []

    def test_a_header_with_no_clone_behind_it_asks_no_git(
            self, boost, tapped, heads, full_reads):
        tap = _tap(boost, tapped)
        _canonical(tap, commit="0" * 40)
        util.rmtree(tap.path)            # read-only git objects on Windows
        assert tap.is_cloned is False
        assert catalog.stale_commit(tap) is None
        assert (heads, full_reads) == ([], [])

    def test_the_install_miss_hint_agrees_with_the_full_read(self, boost,
                                                            tapped):
        """`stale_commit_hint` asks stale_commit of every cloned tap: a
        truncated cache is not named there either, and a stale one is."""
        tap = _tap(boost, tapped)
        whole = _truncated(tap, commit="0" * 40)
        assert catalog.stale_commit_hint() is None
        _canonical(tap, text=whole)
        assert catalog.stale_commit_hint() == (
            "the catalog of fixture-tap was scanned at an older commit than "
            "its clone — `boost heal` rescans it")
