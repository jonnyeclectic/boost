# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: a stale-cache rescan says so, once.

The first command after an upgrade that bumps ``CACHE_FORMAT`` rescans every
tap, reading each item file once. On a copy of a 471-tap install that was
168 s inside the first ``boost search``, with nothing on screen.
"""
from __future__ import annotations

import json
import shutil

import pytest

from boost_cli.core import catalog, registry

NOTICE = "rescanning tap catalogues written by an older boost"


@pytest.fixture()
def fresh_flag(monkeypatch):
    monkeypatch.setattr(catalog, "_RESCAN_SAID", False)


def _stale(tap) -> None:
    data = json.loads(tap.cache_file.read_text(encoding="utf-8"))
    data["format"] = 0
    tap.cache_file.write_text(json.dumps(data), encoding="utf-8")


def test_a_stale_cache_rescan_says_so_once(sandbox, fixture_tap_src, capsys,
                                           fresh_flag):
    tap = registry.add(str(fixture_tap_src))
    catalog.rebuild_tap(tap)
    capsys.readouterr()
    _stale(tap)
    catalog.load_tap(tap)
    first = capsys.readouterr()
    assert first.err.count(NOTICE) == 1
    assert NOTICE not in first.out
    _stale(tap)
    catalog.load_tap(tap)
    assert NOTICE not in capsys.readouterr().err


def test_a_current_cache_says_nothing(sandbox, fixture_tap_src, capsys,
                                      fresh_flag):
    tap = registry.add(str(fixture_tap_src))
    catalog.rebuild_tap(tap)
    catalog.load_tap(tap)
    assert NOTICE not in capsys.readouterr().err


def test_a_missing_cache_is_not_an_upgrade(sandbox, fixture_tap_src, capsys,
                                           fresh_flag):
    tap = registry.add(str(fixture_tap_src))
    catalog.rebuild_tap(tap)
    tap.cache_file.unlink()
    catalog.load_tap(tap)
    assert NOTICE not in capsys.readouterr().err


def test_a_stale_cache_without_its_clone_is_served_silently(
        sandbox, fixture_tap_src, capsys, fresh_flag):
    tap = registry.add(str(fixture_tap_src))
    entries = catalog.rebuild_tap(tap)
    _stale(tap)
    shutil.rmtree(tap.path)
    assert [e["name"] for e in catalog.load_tap(tap)] == [
        e["name"] for e in entries]
    assert NOTICE not in capsys.readouterr().err
