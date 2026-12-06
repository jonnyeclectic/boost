# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: a stale-cache rescan says so, once.

The first command after an upgrade that bumps ``CACHE_FORMAT`` rescans every
tap, reading each item file once. On a copy of a 471-tap install that was
168 s inside the first ``boost search``, with nothing on screen.
"""
from __future__ import annotations

import io
import json
import shutil
import sys

import pytest

from boost_cli.core import catalog, registry

NOTICE = catalog.RESCAN_NOTICE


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


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.mark.parametrize(("tty", "color", "cleared"), [
    (True, 1, True),     # a spinner may own the line: blank it first
    (True, 0, False),    # no color, no spinner (spin.Spinner.active)
    (False, 1, False),   # piped: no spinner, no carriage returns in the log
])
def test_the_line_is_cleared_only_where_a_spinner_can_draw(
        monkeypatch, fresh_flag, tty, color, cleared):
    stream = _Tty() if tty else io.StringIO()
    monkeypatch.setattr(sys, "stderr", stream)
    monkeypatch.setattr(catalog.output, "color_level", lambda s=None: color)
    monkeypatch.setattr(catalog.output, "term_width",
                        lambda default=80, stream=None: 12)
    catalog._say_rescanning()
    text = stream.getvalue()
    assert text.startswith("\r" + " " * 12 + "\r") is cleared
    assert ("\r" in text) is cleared
    assert NOTICE in text
