# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`rag._tap_commits` and `rag._tap_formats` read catalog's memo.

A search that finds the index stale (after any `boost update`) loads every
tap through `catalog.all_entries`, and these two then parsed each of the 471
caches whole again for one field each: 0.35-0.45 s of a 2.1 s search with
every tap reused. They now take the raw values from the memo while it holds that exact
file and parse the file as before when it does not. The per-file parse is
the spec, so every answer below is compared with it.
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
from pathlib import Path

import pytest

from boost_cli.core import catalog, gitutil, paths, rag, registry


def _commits_by_parse():
    """`rag._tap_commits` before the memo, verbatim: the reference."""
    commits = {}
    for t in registry.list_taps():
        commit = ""
        with contextlib.suppress(OSError, ValueError):
            data = json.loads(t.cache_file.read_text(encoding="utf-8"))
            commit = str(data.get("commit") or "")
        if not commit and t.is_cloned:
            commit = gitutil.head_commit(t.path)
        commits[t.safe_name] = commit
    return commits


def _formats_by_parse():
    """`rag._tap_formats` before the memo, verbatim: the reference."""
    formats = {}
    for t in registry.list_taps():
        with contextlib.suppress(OSError, ValueError):
            data = json.loads(t.cache_file.read_text(encoding="utf-8"))
            fmt = data.get("format") if isinstance(data, dict) else None
            if isinstance(fmt, int) and not isinstance(fmt, bool):
                formats[t.safe_name] = fmt
    return formats


@pytest.fixture()
def tap(boost, tapped):
    return registry.get("fixture-tap")


@pytest.fixture()
def cache_reads(monkeypatch):
    """The tap cache files read whole, by anyone."""
    seen: list = []
    real = Path.read_text

    def counting(self, *a, **k):
        if self.parent == paths.cache_dir():
            seen.append(self.name)
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", counting)
    return seen


_DROP = object()


def _cache(tap, indent=1, **fields):
    """The tap's cache as `rebuild_tap` writes it, with ``fields`` changed
    (``_DROP`` removes one)."""
    data = json.loads(tap.cache_file.read_text(encoding="utf-8"))
    for key, value in fields.items():
        if value is _DROP:
            data.pop(key, None)
        else:
            data[key] = value
    data["skills"] = data.pop("skills")
    return json.dumps(data, indent=indent)


def _truncated(tap):
    """Cut inside the rows: the header parses, the file does not."""
    text = _cache(tap)
    return text[:text.index('"skills"') + 40]


#: Every shape a cache can take, as the text written over it.
SHAPES = {
    "as written": _cache,
    "compact": lambda t: _cache(t, indent=None),
    "no commit": lambda t: _cache(t, commit=_DROP),
    "blank commit": lambda t: _cache(t, commit=""),
    "null commit": lambda t: _cache(t, commit=None),
    "int commit": lambda t: _cache(t, commit=12345),
    "zero commit": lambda t: _cache(t, commit=0),
    "list commit": lambda t: _cache(t, commit=["a"]),
    "true commit": lambda t: _cache(t, commit=True),
    "no format": lambda t: _cache(t, format=_DROP),
    "true format": lambda t: _cache(t, format=True),
    "false format": lambda t: _cache(t, format=False),
    "string format": lambda t: _cache(t, format="8"),
    "float format": lambda t: _cache(t, format=8.0),
    "negative format": lambda t: _cache(t, format=-3),
    "empty object": lambda t: "{}",
    # `read_object` reads past a BOM and `json.loads` of a `utf-8` read
    # does not, so the memo holds a file the per-file parse refuses.
    "bom": lambda t: "\ufeff" + _cache(t, commit="3" * 40),
    "truncated rows": _truncated,
    "corrupt": lambda t: "{not json",
    "not utf-8": lambda t: b"\xff\xfe{}",
}


def _write(tap, text):
    tap.cache_file.write_bytes(text.encode("utf-8") if isinstance(text, str)
                               else text)
    catalog._ENTRY_CACHE.clear()


class TestTheMemoAnswersAsTheFileDoes:
    @pytest.mark.parametrize("warm", [True, False], ids=["memo", "no-memo"])
    @pytest.mark.parametrize("shape", list(SHAPES.values()),
                             ids=list(SHAPES))
    def test_every_shape(self, tap, shape, warm):
        _write(tap, shape(tap))
        if warm:
            catalog._cache_record(tap)      # what `all_entries` does first
        assert rag._tap_commits() == _commits_by_parse()
        assert rag._tap_formats() == _formats_by_parse()

    def test_a_missing_cache(self, tap):
        catalog._cache_record(tap)
        tap.cache_file.unlink()
        assert rag._tap_commits() == _commits_by_parse() == {
            "fixture-tap": gitutil.head_commit(tap.path)}
        assert rag._tap_formats() == _formats_by_parse() == {}

    def test_a_cache_rewritten_since_the_memo_is_read_again(self, tap):
        _write(tap, _cache(tap, commit="1" * 40, format=5))
        catalog._cache_record(tap)
        text = _cache(tap, commit="2" * 40, format=6)
        tap.cache_file.write_text(text, encoding="utf-8")
        st = tap.cache_file.stat()
        os.utime(tap.cache_file, ns=(st.st_atime_ns, st.st_mtime_ns + 1))
        assert rag._tap_commits() == {"fixture-tap": "2" * 40}
        assert rag._tap_formats() == {"fixture-tap": 6}

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="chmod cannot make a file unreadable on Windows")
    @pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                        reason="root ignores mode bits")
    def test_a_cache_unreadable_since_the_memo_is_not_answered_from_it(
            self, tap):
        # The stamp still matches, but the per-file parse cannot open it.
        _write(tap, _cache(tap, commit="1" * 40, format=5))
        catalog._cache_record(tap)
        tap.cache_file.chmod(0)
        try:
            assert catalog.cache_fields(tap) == ("1" * 40, 5)
            assert rag._tap_commits() == _commits_by_parse() == {
                "fixture-tap": gitutil.head_commit(tap.path)}
            assert rag._tap_formats() == _formats_by_parse() == {}
        finally:
            tap.cache_file.chmod(0o600)

    def test_a_cache_that_is_not_an_object_fails_as_it_did(self, tap):
        # Not this change's to fix: `_tap_commits` never caught the
        # AttributeError a list raises, and the memo leaves it to the parse.
        _write(tap, "[1, 2]")
        assert catalog._cache_record(tap) is None
        with pytest.raises(AttributeError):
            _commits_by_parse()
        with pytest.raises(AttributeError):
            rag._tap_commits()
        assert rag._tap_formats() == _formats_by_parse() == {}

    def test_a_file_the_tap_does_not_own_is_parsed_as_before(
            self, tap, monkeypatch):
        own = registry.Tap(name="rag_index", url="")
        assert own.owns_cache_file is False
        own.cache_file.write_text(json.dumps({"commit": "c9", "format": 4}),
                                  encoding="utf-8")
        monkeypatch.setattr(registry, "list_taps", lambda: [tap, own])
        catalog.all_entries()
        assert rag._tap_commits() == _commits_by_parse()
        assert rag._tap_commits()["rag_index"] == "c9"
        assert rag._tap_formats() == _formats_by_parse()
        assert rag._tap_formats()["rag_index"] == 4


class TestNoCacheIsParsedTwice:
    def test_after_all_entries_neither_reads_a_cache(self, tap, cache_reads):
        _write(tap, _cache(tap, commit="7" * 40))
        cache_reads.clear()
        catalog.all_entries()
        assert cache_reads == [tap.cache_file.name]
        cache_reads.clear()
        assert rag._tap_commits() == {"fixture-tap": "7" * 40}
        assert rag._tap_formats() == {"fixture-tap": catalog.CACHE_FORMAT}
        assert cache_reads == []

    def test_without_the_memo_each_reads_the_file(self, tap, cache_reads):
        _write(tap, _cache(tap, commit="7" * 40))
        cache_reads.clear()
        assert rag._tap_commits() == {"fixture-tap": "7" * 40}
        assert rag._tap_formats() == {"fixture-tap": catalog.CACHE_FORMAT}
        assert cache_reads == [tap.cache_file.name] * 2
        # and neither fills the memo: holding every tap's entries is the
        # catalog's call, not a side effect of asking for a commit
        assert str(tap.cache_file) not in catalog._ENTRY_CACHE


class TestCacheFields:
    def test_nothing_until_the_file_is_parsed(self, tap):
        _write(tap, _cache(tap, commit="1" * 40))
        assert catalog.cache_fields(tap) is None
        catalog._cache_record(tap)
        assert catalog.cache_fields(tap) == ("1" * 40, catalog.CACHE_FORMAT)

    def test_values_come_back_as_written(self, tap):
        _write(tap, _cache(tap, commit=12345, format=True))
        catalog._cache_record(tap)
        assert catalog.cache_fields(tap) == (12345, True)
        _write(tap, _cache(tap, commit=_DROP, format=_DROP))
        catalog._cache_record(tap)
        assert catalog.cache_fields(tap) == (None, None)

    @pytest.mark.parametrize("dt", [(1, 0), (0, 1)], ids=["mtime", "size"])
    def test_a_stamp_that_moved_cannot_say(self, tap, dt):
        _write(tap, _cache(tap))
        catalog._cache_record(tap)
        key = str(tap.cache_file)
        stamp, *rest = catalog._ENTRY_CACHE[key]
        catalog._ENTRY_CACHE[key] = ((stamp[0] + dt[0], stamp[1] + dt[1]),
                                     *rest)
        assert catalog.cache_fields(tap) is None

    def test_a_missing_file_cannot_say(self, tap):
        catalog._cache_record(tap)
        tap.cache_file.unlink()
        assert catalog.cache_fields(tap) is None

    def test_a_file_the_tap_does_not_own_cannot_say(self, tap):
        own = registry.Tap(name="rag_index", url="")
        own.cache_file.write_text("{}", encoding="utf-8")
        st = own.cache_file.stat()
        catalog._ENTRY_CACHE[str(own.cache_file)] = (
            (st.st_mtime_ns, st.st_size), [], True, "c", "c", 4)
        assert catalog.cache_fields(own) is None
