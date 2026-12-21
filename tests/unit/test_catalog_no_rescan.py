# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`catalog.no_rescan`: a read-only caller reads the catalogues as they are.

The MCP `boost_doctor` writes nothing, and it reached `load_tap`'s rebuild
twice — its item census rebuilt a deleted cache (so its own "has no catalog
cache" line could never fire), and a project skill's source lookup can read
every tap on a miss. Held, every load serves what is on disk.
"""
from __future__ import annotations

import json

import pytest

from boost_cli.core import catalog, registry


def _tap() -> registry.Tap:
    return registry.get("fixture-tap")


def _age(tap: registry.Tap) -> bytes:
    """Stamp the cache with the format before this one, as an upgrade finds it."""
    data = json.loads(tap.cache_file.read_text(encoding="utf-8"))
    data["format"] = catalog.CACHE_FORMAT - 1
    tap.cache_file.write_text(json.dumps(data), encoding="utf-8")
    catalog._ENTRY_CACHE.clear()
    return tap.cache_file.read_bytes()


class TestHeld:
    def test_a_missing_cache_reads_empty_and_stays_missing(self, tapped):
        tap = _tap()
        tap.cache_file.unlink()
        with catalog.no_rescan():
            assert catalog.load_tap(tap) == []
            assert catalog.kind_counts() == {"skill": 0, "rule": 0,
                                             "workflow": 0}
        assert not tap.cache_file.exists()

    def test_an_older_format_is_served_as_it_is(self, tapped):
        tap = _tap()
        aged = _age(tap)
        with catalog.no_rescan():
            names = sorted(e["name"] for e in catalog.load_tap(tap))
        assert names == ["brainstorming", "commit-messages", "cowboy-coding",
                         "jira-integration", "tdd-workflow"]
        assert tap.cache_file.read_bytes() == aged

    def test_an_explicit_rebuild_is_not_honoured_either(self, tapped):
        tap = _tap()
        aged = _age(tap)
        with catalog.no_rescan():
            assert len(catalog.load_tap(tap, rebuild=True)) == 5
        assert tap.cache_file.read_bytes() == aged

    def test_a_corrupt_cache_reads_empty_and_is_left(self, tapped):
        tap = _tap()
        tap.cache_file.write_text("{", encoding="utf-8")
        catalog._ENTRY_CACHE.clear()
        with catalog.no_rescan():
            assert catalog.load_tap(tap) == []
        assert tap.cache_file.read_text(encoding="utf-8") == "{"


class TestReleased:
    def test_a_missing_cache_is_rebuilt_again_afterwards(self, tapped):
        # Read inside the hold first, as boost_doctor does early in a
        # session: nothing it saw empty may be remembered past it.
        tap = _tap()
        tap.cache_file.unlink()
        with catalog.no_rescan():
            assert catalog.load_tap(tap) == []
            assert sum(catalog.kind_counts().values()) == 0
        assert len(catalog.load_tap(tap)) == 5
        assert sum(catalog.kind_counts().values()) == 5
        assert tap.cache_file.exists()

    def test_an_older_format_is_rescanned_again_afterwards(self, tapped):
        tap = _tap()
        aged = _age(tap)
        with catalog.no_rescan():
            catalog.load_tap(tap)
        catalog.load_tap(tap)
        assert tap.cache_file.read_bytes() != aged
        assert json.loads(tap.cache_file.read_text(encoding="utf-8"))[
            "format"] == catalog.CACHE_FORMAT

    def test_it_is_released_when_the_body_raises(self, tapped):
        tap = _tap()
        tap.cache_file.unlink()
        with pytest.raises(RuntimeError), catalog.no_rescan():
            raise RuntimeError("boom")
        assert len(catalog.load_tap(tap)) == 5

    def test_a_nested_hold_leaves_the_outer_one_held(self, tapped):
        tap = _tap()
        tap.cache_file.unlink()
        with catalog.no_rescan():
            with catalog.no_rescan():
                pass
            assert catalog.load_tap(tap) == []
        assert not tap.cache_file.exists()

    def test_unheld_is_the_default(self, tapped):
        tap = _tap()
        tap.cache_file.unlink()
        assert len(catalog.load_tap(tap)) == 5
