# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""A rescan that finds what the cache already says leaves the file alone.

`rag.stale` is stat-only: a tap cache whose ``(mtime_ns, size)`` moved makes
the next search rebuild the whole BM25 index (21 s at 52k entries). `update`
and `heal` skip a tap whose cache `cache_is_fresh`, but the built-in tap has
no `.git`, so its HEAD is ``""`` and it is never fresh: every no-op `boost
update` rescanned it and rewrote its cache with nothing but a new `generated`
stamp. The write is now skipped when everything but `generated` matches, and
every other difference (an entry, the commit, the tap category) still lands.
"""
from __future__ import annotations

import json
import os
import sys

import pytest

from boost_cli.core import builtin, catalog, config, gitutil, paths, registry, util

#: A `generated` no real rebuild in this test run could stamp, so a rewrite
#: is visible in the bytes even inside the same wall-clock second.
LATER = "2099-01-01T00:00:00Z"
#: An mtime no write in this test run could leave behind.
OLD_NS = 1_000_000_000 * 10**9


@pytest.fixture()
def later(monkeypatch):
    monkeypatch.setattr(util, "now_iso", lambda: LATER)


def _age(tap):
    os.utime(tap.cache_file, ns=(OLD_NS, OLD_NS))
    catalog._ENTRY_CACHE.clear()


def _snapshot(tap):
    return tap.cache_file.read_bytes(), tap.cache_file.stat().st_mtime_ns


def _cache(tap):
    return json.loads(tap.cache_file.read_text(encoding="utf-8"))


def _edit(tap, change):
    """Rewrite the cache with one change, in the layout rebuild_tap writes, so
    the change is the only difference a rescan can find."""
    data = _cache(tap)
    change(data)
    tap.cache_file.write_text(json.dumps(data, indent=1), encoding="utf-8")
    _age(tap)


class TestAnUnchangedRescan:
    def test_leaves_a_git_taps_cache_bytes_and_mtime(self, tapped, later):
        tap = registry.get("fixture-tap")
        _age(tap)
        before = _snapshot(tap)
        entries = catalog.rebuild_tap(tap)
        assert _snapshot(tap) == before
        assert _cache(tap)["generated"] != LATER
        assert entries == _cache(tap)["skills"]

    def test_leaves_the_builtin_cache_whose_head_is_unresolvable(self, sandbox,
                                                                 later):
        tap = builtin.ensure_tap()
        catalog.rebuild_tap(tap)
        assert _cache(tap)["commit"] == gitutil.head_commit(tap.path) == ""
        _age(tap)
        before = _snapshot(tap)
        builtin.ensure_tap()                 # what `boost update` does to it
        entries = catalog.rebuild_tap(registry.get(builtin.BUILTIN_TAP))
        assert _snapshot(tap) == before
        assert [e["name"] for e in entries] == [
            e["name"] for e in _cache(tap)["skills"]]

    def test_still_drops_the_entry_memo(self, tapped, later):
        tap = registry.get("fixture-tap")
        catalog.load_tap(tap)
        assert str(tap.cache_file) in catalog._ENTRY_CACHE
        catalog.rebuild_tap(tap)
        assert str(tap.cache_file) not in catalog._ENTRY_CACHE


class TestAChangedRescanIsStillWritten:
    def test_a_changed_entry(self, tapped, later):
        tap = registry.get("fixture-tap")
        real = _cache(tap)["skills"][0]["description"]

        def stale_description(data):
            data["skills"][0]["description"] = "an older description"

        _edit(tap, stale_description)
        catalog.rebuild_tap(tap)
        data = _cache(tap)
        assert data["skills"][0]["description"] == real
        assert data["generated"] == LATER
        assert tap.cache_file.stat().st_mtime_ns != OLD_NS

    def test_a_changed_commit_with_the_same_entries(self, tapped, later):
        tap = registry.get("fixture-tap")
        head = gitutil.head_commit(tap.path)
        assert head

        def other_commit(data):
            data["commit"] = "0" * 40

        _edit(tap, other_commit)
        catalog.rebuild_tap(tap)
        data = _cache(tap)
        assert data["commit"] == head
        assert data["generated"] == LATER
        assert tap.cache_file.stat().st_mtime_ns != OLD_NS

    def test_a_changed_tap_category(self, tapped, later):
        # `tap_category` decides whether the cache is current at all
        # (`_cache_record`), so a skipped write here would leave it stale
        # for good.
        tap = registry.get("fixture-tap")

        def other_category(data):
            data["tap_category"] = "not-the-curated-one"

        _edit(tap, other_category)
        catalog.rebuild_tap(tap)
        data = _cache(tap)
        assert data["tap_category"] == config.registry_categories().get(
            tap.name, "")
        assert data["generated"] == LATER
        assert catalog.cache_is_fresh(tap) is True

    def test_a_cache_with_no_generated_stamp(self, tapped, later):
        tap = registry.get("fixture-tap")
        _edit(tap, lambda data: data.pop("generated"))
        catalog.rebuild_tap(tap)
        assert _cache(tap)["generated"] == LATER

    def test_a_corrupt_cache(self, tapped, later):
        tap = registry.get("fixture-tap")
        tap.cache_file.write_text("{not json", encoding="utf-8")
        catalog.rebuild_tap(tap)
        assert _cache(tap)["generated"] == LATER

    def test_a_missing_cache(self, tapped, later):
        tap = registry.get("fixture-tap")
        tap.cache_file.unlink()
        entries = catalog.rebuild_tap(tap)
        assert _cache(tap)["skills"] == entries
        assert _cache(tap)["generated"] == LATER

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="chmod can't make a directory unsearchable "
                               "on Windows")
    @pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                        reason="root ignores mode bits")
    def test_an_unsearchable_cache_dir_is_still_tried_and_warned(
            self, tapped, later, capsys):
        # `Path.exists` raises EACCES there instead of answering. The check
        # must not turn that into a crash (`reindex --force` exited 70), nor
        # into "unchanged": the write is tried, and its failure is the
        # warning the user is owed.
        tap = registry.get("fixture-tap")
        capsys.readouterr()
        paths.cache_dir().chmod(0o600)
        try:
            entries = catalog.rebuild_tap(tap)
        finally:
            paths.cache_dir().chmod(0o700)
        assert [e["name"] for e in entries] == [
            e["name"] for e in _cache(tap)["skills"]]
        err = " ".join(capsys.readouterr().err.split())
        assert "could not save the catalog cache for fixture-tap" in err
        assert _cache(tap)["generated"] != LATER
