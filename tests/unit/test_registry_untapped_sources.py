# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`registry.untapped_sources` / `untapped_line`: items whose tap is gone.

`boost health` keys "needs attention (run boost doctor)" on drift's
``source-missing``, and doctor had no check for the commonest cause -- the
item's tap was untapped -- so it answered "healthy" (or "ready to set up").
"""
from __future__ import annotations

from boost_cli.core import config, registry

GONE = {"old/tap", "other"}


def _tapped(name: str) -> bool:
    return name not in GONE


def test_groups_by_tap_with_the_recorded_url():
    rows = [("skill", "b", {"tap": "old/tap", "tap_url": "https://x/old"}),
            ("skill", "a", {"tap": "old/tap"}),
            ("rule", "r", {"tap": "other", "tap_url": "/p/other"}),
            ("skill", "kept", {"tap": "still/here"})]
    assert registry.untapped_sources(rows, tapped=_tapped) == [
        ("old/tap", "https://x/old", ["a", "b"]),
        ("other", "/p/other", ["r (rule)"])]


def test_a_local_import_has_no_tap_to_lose():
    # Asked of a predicate that calls every tap gone, so the skip is the only
    # thing keeping these rows out; the last row shows the predicate is heard.
    rows = [("skill", "imp", {"tap": "local", "source_dir": "/x"}),
            ("skill", "notap", {}),
            ("skill", "blank", {"tap": ""}),
            ("skill", "gone", {"tap": "old/tap"})]
    assert registry.untapped_sources(rows, tapped=lambda _t: False) == [
        ("old/tap", "", ["gone"])]


def test_quarantine_and_live_taps_are_not_counted():
    rows = [("skill", "q", {"tap": "old/tap", "quarantined": True}),
            ("workflow", "w", {"tap": "still/here"})]
    assert registry.untapped_sources(rows, tapped=_tapped) == []


def test_a_workflow_is_labelled_with_its_kind():
    rows = [("workflow", "ship", {"tap": "other"})]
    assert registry.untapped_sources(rows, tapped=_tapped) == [
        ("other", "", ["ship (workflow)"])]


def test_the_predicate_is_asked_once_per_tap():
    asked: list[str] = []

    def tapped(name: str) -> bool:
        asked.append(name)
        return False

    rows = [("skill", n, {"tap": "old/tap"}) for n in ("a", "b", "c")]
    registry.untapped_sources(rows, tapped=tapped)
    assert asked == ["old/tap"]


def test_line_names_the_count_the_tap_and_the_retap_command():
    assert registry.untapped_line("fix", "/p/fix", ["a", "b"]) == (
        "2 items installed from fix, which is no longer tapped — they keep "
        "working but nothing updates them; `boost tap /p/fix` restores "
        "their source: a, b")


def test_line_for_one_item_without_a_recorded_url():
    assert registry.untapped_line("fix", "", ["a"]) == (
        "1 item installed from fix, which is no longer tapped — it keeps "
        "working but nothing updates it; re-tap fix from its original "
        "source (its URL was not recorded): a")


def test_line_for_an_owner_repo_name_offers_the_name():
    assert registry.untapped_line("o/r", "", ["a"]).endswith(
        "`boost tap o/r` restores its source: a")


def test_default_predicate_reads_the_configured_taps(sandbox):
    config.save({"taps": [{"name": "acme/skills",
                           "url": "https://example.test/acme/skills"}]})
    assert [t.name for t in registry.list_taps()] == ["acme/skills"]
    rows = [("skill", "kept", {"tap": "acme/skills"}),
            ("skill", "a", {"tap": "nowhere"})]
    assert registry.untapped_sources(rows) == [("nowhere", "", ["a"])]


def test_boost_own_tap_is_left_out():
    # Its rows record `builtin:boost`, a URL no `boost tap` takes, so the note
    # could only say "re-tap it from its original source", and `boost health`
    # on that state stops at "no such tap" rather than sending anyone here.
    rows = [("skill", "boost-find-and-install",
             {"tap": "boost/builtin", "tap_url": "builtin:boost"}),
            ("skill", "gone", {"tap": "old/tap"})]
    assert registry.untapped_sources(rows, tapped=lambda _t: False) == [
        ("old/tap", "", ["gone"])]
