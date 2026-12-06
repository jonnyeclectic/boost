# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: every row `boost search` prints can be read before installing.

Measured on a real 471-tap install: 1,744 (tap, name) keys ship one name as
genuinely different items, and the piped search's own next step printed
`boost cat affaan-m/ECC:e2e-runner`, which answered "matches 9 different
workflows". MCP's search line already carried the ``path`` that picks a copy;
these pin the CLI's twin of that decision and the hint that names it.
"""
from __future__ import annotations

import json
import sys

import pytest

from boost_cli.core import catalog, config, paths, registry, store
from boost_cli.core import output as out
from boost_cli.errors import BoostError


def _e(name, tap, desc="", rel_dir="."):
    return {"name": name, "description": desc, "version": "1.0.0", "tap": tap,
            "rel_dir": rel_dir, "skill_md": rel_dir.rstrip("/") + "/SKILL.md",
            "meta": {}}


def _fake_taps(*specs):
    """Configured taps with pre-baked caches and no clone."""
    paths.ensure_dirs()
    cfg = config.load()
    cfg["taps"] = [{"name": n, "url": "https://example.test/" + n,
                    "curated": False} for n, _ in specs]
    config.save(cfg)
    for n, entries in specs:
        if entries is not None:
            registry.Tap(name=n, url="").cache_file.write_text(
                json.dumps({"skills": entries}), encoding="utf-8")


class TestSameTapPaths:
    """The batch decision MCP's search line and the CLI footer share."""

    def test_genuine_twins_each_name_their_own_dir(self):
        a, b = _e("twin", "t", "python", "a/twin"), _e("twin", "t", "rust",
                                                         "b/twin")
        assert catalog.same_tap_paths([b, a], [a, b]) == ["b/twin", "a/twin"]

    def test_a_name_the_tap_ships_once_names_nothing(self):
        a = _e("twin", "t", "python", "a/twin")
        assert catalog.same_tap_paths([a], [a, _e("other", "t", "x", "o")]) \
            == [None]

    def test_vendored_identical_copies_name_nothing(self):
        # resolve_one picks the canonical copy itself, so no --path is needed.
        a, b = _e("twin", "t", "same", "a/twin"), _e("twin", "t", "same",
                                                       "b/twin")
        assert catalog.same_tap_paths([a, b], [a, b]) == [None, None]

    def test_another_taps_namesake_is_not_a_twin(self):
        a, b = _e("twin", "t", "python", "a/twin"), _e("twin", "u", "rust",
                                                         "b/twin")
        assert catalog.same_tap_paths([a, b], [a, b]) == [None, None]

    def test_only_the_ambiguous_hit_gets_a_path(self):
        a, b = _e("twin", "t", "python", "a/twin"), _e("twin", "t", "rust",
                                                         "b/twin")
        solo = _e("solo", "t", "one", "s/solo")
        assert catalog.same_tap_paths([solo, a], [a, b, solo]) == [None,
                                                                   "a/twin"]

    def test_a_copy_at_the_tap_root_is_named_dot(self):
        a, b = _e("twin", "t", "python", "."), _e("twin", "t", "rust", "b/twin")
        assert catalog.same_tap_paths([a], [a, b]) == ["."]

    def test_a_row_without_rel_dir_names_nothing(self):
        a = {"name": "twin", "tap": "t", "description": "python"}
        b = _e("twin", "t", "rust", "b/twin")
        assert catalog.same_tap_paths([a], [a, b]) == [None]

    def test_no_hits_no_paths(self):
        assert catalog.same_tap_paths([], [_e("twin", "t", "x", "a")]) == []


class TestSameTapPath:
    """One row, judged against its own tap's cache only."""

    def test_a_twin_names_its_dir(self, sandbox):
        rows = [_e("twin", "t", "python", "a/twin"),
                _e("twin", "t", "rust", "b/twin")]
        _fake_taps(("t", rows))
        assert catalog.same_tap_path(rows[1]) == "b/twin"

    def test_a_namesake_in_another_tap_names_nothing(self, sandbox):
        a, b = _e("twin", "t", "python", "a/twin"), _e("twin", "u", "rust",
                                                         "b/twin")
        _fake_taps(("t", [a]), ("u", [b]))
        assert catalog.same_tap_path(a) is None

    def test_a_tap_no_longer_configured_names_nothing(self, sandbox):
        _fake_taps(("t", [_e("x", "t", "x", "x")]))
        assert catalog.same_tap_path(_e("twin", "gone", "p", "a/twin")) is None

    def test_a_tap_without_a_cache_names_nothing(self, sandbox):
        _fake_taps(("t", None))
        assert catalog.same_tap_path(_e("twin", "t", "p", "a/twin")) is None


class TestSearchNextStepPath:
    def test_both_commands_carry_the_path(self):
        assert out.search_next_step("twin", "t", "a/twin") == (
            "read one: boost cat t:twin --path a/twin · install: boost "
            "install t:twin --path a/twin (--local for this repository only)")

    @pytest.mark.parametrize("path", [None, ""])
    def test_no_path_is_the_old_line_exactly(self, path):
        assert out.search_next_step("docx", "anthropics/skills", path) == (
            "read one: boost cat anthropics/skills:docx · install: boost "
            "install anthropics/skills:docx (--local for this repository "
            "only)")

    def test_a_meaning_only_twin_keeps_its_path_and_drops_install(self):
        # The two halves of the train meet here: a top row no keyword
        # matched gets no install half, and a twin still needs --path for
        # the read half to run.
        assert out.search_next_step("twin", "t", "a/twin",
                                    install=False) == (
            "read one: boost cat t:twin --path a/twin")

    def test_the_root_dir_is_still_named(self):
        # `--path .` selects the root copy; dropping it would print the
        # ambiguous command again.
        assert out.search_next_step("twin", "t", ".") == (
            "read one: boost cat t:twin --path . · install: boost install "
            "t:twin --path . (--local for this repository only)")

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell quoting")
    def test_a_path_with_a_space_is_quoted(self):
        assert out.search_next_step("twin", "t", "a b/twin") == (
            "read one: boost cat t:twin --path 'a b/twin' · install: boost "
            "install t:twin --path 'a b/twin' (--local for this repository "
            "only)")

    def test_a_taps_path_is_made_plain(self):
        line = out.search_next_step("twin", "t", "a\x1b[2J/twin")
        assert "\x1b" not in line
        assert line.count("a[2J/twin") == 2


class TestTheAmbiguityHintOffersTheReadForm:
    def test_read_and_install_are_both_named(self, sandbox):
        _fake_taps(("t", [_e("dbg", "t", "python", "a/dbg"),
                          _e("dbg", "t", "rust", "b/dbg")]))
        with pytest.raises(catalog.SameTapAmbiguity) as excinfo:
            catalog.resolve_one("dbg")
        assert excinfo.value.hint == (
            "that registry ships one name twice — read one with `boost cat "
            "t:dbg --path <one of the above>`, or install one with `boost "
            "install t:dbg --path <one of the above>` and retry; raise it "
            "with the tap")


class TestTheStoreGuardStays:
    """`info` stopped asking the store about a workflow; the guard did not
    loosen (path-traversal-unsanitized-rule-workflow-name)."""

    @pytest.mark.parametrize("name", ["git/pr-review", "../x", "a\\b", "t:x"])
    def test_unsafe_names_are_refused(self, sandbox, name):
        with pytest.raises(BoostError) as excinfo:
            store.skill_store_dir(name)
        assert excinfo.value.message == "invalid skill name %r" % name
