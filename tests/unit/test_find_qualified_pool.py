# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: a tap-qualified `catalog.find` reads only the taps it names.

`boost info minio/skills:pr-review` spent 0.45 s of 0.48 s in
`catalog.all_entries`, parsing all 471 tap caches on a real machine to keep
one tap's rows (one tap: 0.9 ms, same answer). The qualifier already says
which taps can answer, so only theirs are read — and every tier, the
cross-tap ambiguity, the builtin fallback and the miss path stay as they were.
"""
from __future__ import annotations

import json
import unicodedata

import pytest

from boost_cli.core import builtin, catalog, config, paths, registry


def _entry(name, tap, desc="", **extra):
    return {"name": name, "description": desc, "version": "1.0.0", "tap": tap,
            "curated": False, "rel_dir": name, "skill_md": name + "/SKILL.md",
            "meta": {}, **extra}


def _fake_taps(*specs):
    """Configure taps + pre-baked caches with no git clone at all."""
    paths.ensure_dirs()
    cfg = config.load()
    cfg["taps"] = [{"name": n, "url": "https://example.test/" + n,
                    "curated": False} for n, _ in specs]
    config.save(cfg)
    for n, entries in specs:
        registry.Tap(name=n, url="").cache_file.write_text(
            json.dumps({"skills": entries}), encoding="utf-8")


def _no_full_read(*_a, **_k):
    raise AssertionError("a qualified find read every tap's catalog")


@pytest.fixture()
def loads(monkeypatch):
    """The tap names `load_tap` is asked for, in order."""
    seen: list[str] = []
    real = catalog.load_tap

    def recording(tap, rebuild=False):
        seen.append(tap.name)
        return real(tap, rebuild)

    monkeypatch.setattr(catalog, "load_tap", recording)
    return seen


@pytest.fixture()
def three_taps(sandbox):
    _fake_taps(("minio/skills", [_entry("pr-review", "minio/skills", "minio"),
                                 _entry("other", "minio/skills")]),
               ("acme/tools", [_entry("pr-review", "acme/tools", "acme")]),
               ("zeta", [_entry("pr-review", "zeta", "zeta")]))


class TestQualifiedFindReadsOnlyItsTaps:
    def test_a_qualified_find_never_reads_every_tap(self, three_taps,
                                                     monkeypatch):
        monkeypatch.setattr(catalog, "all_entries", _no_full_read)
        got = catalog.find("minio/skills:pr-review")
        assert [(e["tap"], e["description"]) for e in got] == [
            ("minio/skills", "minio")]

    def test_the_tap_keyword_is_the_same_narrowing(self, three_taps,
                                                    monkeypatch):
        monkeypatch.setattr(catalog, "all_entries", _no_full_read)
        got = catalog.find("pr-review", tap="acme/tools")
        assert [(e["tap"], e["description"]) for e in got] == [
            ("acme/tools", "acme")]

    def test_only_the_selected_taps_caches_are_loaded(self, three_taps, loads):
        assert [e["tap"] for e in catalog.find("minio/skills:pr-review")] == [
            "minio/skills"]
        assert loads == ["minio/skills"]

    def test_every_tier_selects_the_tap(self, three_taps, monkeypatch, loads):
        monkeypatch.setattr(catalog, "all_entries", _no_full_read)
        for qualifier in ("minio/skills", "minio__skills", "skills",
                          "MINIO/Skills"):
            loads.clear()
            got = catalog.find("%s:pr-review" % qualifier)
            assert [e["description"] for e in got] == ["minio"], qualifier
            assert loads == ["minio/skills"], qualifier

    def test_a_miss_in_the_named_tap_is_empty_not_another_taps_row(
            self, three_taps, monkeypatch):
        monkeypatch.setattr(catalog, "all_entries", _no_full_read)
        assert catalog.find("minio/skills:nope") == []
        assert catalog.find("zeta:other") == []


class TestTiersStillDecideAmongTheSelectedTaps:
    def test_a_tap_matched_by_an_earlier_tier_does_not_hide_a_later_one(
            self, sandbox, monkeypatch, loads):
        # `skills` is a local tap (exact tier) that does not ship `x`;
        # `acme/skills` (tail tier) does. Tiering is over the rows that carry
        # the name, so the tail tier must still answer.
        _fake_taps(("skills", [_entry("y", "skills")]),
                   ("acme/skills", [_entry("x", "acme/skills", "tail")]),
                   ("zeta", [_entry("x", "zeta")]))
        monkeypatch.setattr(catalog, "all_entries", _no_full_read)
        got = catalog.find("skills:x")
        assert [(e["tap"], e["description"]) for e in got] == [
            ("acme/skills", "tail")]
        assert loads == ["skills", "acme/skills"]

    def test_an_exact_tap_still_beats_a_tail_when_both_ship_it(
            self, sandbox, monkeypatch):
        _fake_taps(("acme/skills", [_entry("x", "acme/skills", "tail")]),
                   ("skills", [_entry("x", "skills", "exact")]))
        monkeypatch.setattr(catalog, "all_entries", _no_full_read)
        assert [e["description"] for e in catalog.find("skills:x")] == [
            "exact"]

    def test_an_ambiguous_tail_returns_every_tap_in_config_order(
            self, sandbox, monkeypatch):
        _fake_taps(("microsoft/skills", [_entry("b", "microsoft/skills")]),
                   ("zeta", [_entry("b", "zeta")]),
                   ("angular/skills", [_entry("b", "angular/skills")]))
        monkeypatch.setattr(catalog, "all_entries", _no_full_read)
        assert [e["tap"] for e in catalog.find("skills:b")] == [
            "microsoft/skills", "angular/skills"]
        with pytest.raises(Exception, match="exists in multiple taps"):
            catalog.resolve_one("skills:b")

    def test_an_unsafe_original_spelling_still_resolves(self, sandbox,
                                                         monkeypatch):
        # The slugged name keeps what the tap wrote as an alias; a qualified
        # lookup by that spelling — typed in NFD, as pasted from a macOS
        # filename — must meet the same row the unqualified one does.
        row = _entry("caf-helper", "t", "slugged",
                     original_name="café helper")
        _fake_taps(("t", [row]), ("u", [_entry("x", "u")]))
        monkeypatch.setattr(catalog, "all_entries", _no_full_read)
        typed = "t:" + unicodedata.normalize("NFD", "café helper")
        assert [e["name"] for e in catalog.find(typed)] == ["caf-helper"]


class TestUnchangedWhereNoTapIsNamed:
    def test_an_unknown_qualifier_reads_every_tap_as_before(self, three_taps,
                                                            monkeypatch):
        calls = []
        real = catalog.all_entries

        def counting():
            calls.append(1)
            return real()

        monkeypatch.setattr(catalog, "all_entries", counting)
        assert catalog.find("gamma:pr-review") == []
        assert calls == [1]

    def test_an_empty_qualifier_is_unqualified(self, three_taps, monkeypatch):
        calls = []
        real = catalog.all_entries

        def counting():
            calls.append(1)
            return real()

        monkeypatch.setattr(catalog, "all_entries", counting)
        assert [e["tap"] for e in catalog.find(":pr-review")] == [
            "minio/skills", "acme/tools", "zeta"]
        assert calls == [1]

    def test_a_handed_corpus_is_still_the_only_one_searched(self, three_taps,
                                                            loads):
        pool = [_entry("pr-review", "minio/skills", "handed")]
        got = catalog.find("minio/skills:pr-review", entries=pool)
        assert [e["description"] for e in got] == ["handed"]
        assert loads == []

    def test_the_builtin_fallback_survives_a_registered_empty_tap(
            self, sandbox, monkeypatch):
        # The tap is configured, so the narrowing applies — and its cache does
        # not carry the item, so the wheel still answers.
        name = next(iter(sorted(e["name"] for e in builtin.shipped_entries())))
        _fake_taps((builtin.BUILTIN_TAP, []), ("zeta", [_entry(name, "zeta")]))
        monkeypatch.setattr(catalog, "all_entries", _no_full_read)
        got = catalog.find("%s:%s" % (builtin.BUILTIN_TAP, name))
        assert [(e["tap"], e["name"]) for e in got] == [
            (builtin.BUILTIN_TAP, name)]

    def test_a_qualified_miss_still_suggests_within_the_tap(self, three_taps):
        with pytest.raises(Exception) as err:
            catalog.resolve_one("minio/skills:pr-reviw")
        assert str(err.value) == "no skill named 'pr-reviw' in tap minio/skills"
        assert "pr-review" in (getattr(err.value, "hint", "") or "")


class TestQualifiedFindLeavesTheIndexMemoAlone:
    def test_qualified_finds_never_evict_the_whole_catalogue_index(
            self, three_taps):
        # A narrowed pool's index is built, not memoised: a run of
        # qualified lookups must not push the whole-catalogue index out of
        # its few slots and cost the next unqualified find a full rebuild.
        catalog._NAME_INDEX.clear()
        catalog.find("pr-review")
        before = dict(catalog._NAME_INDEX)
        for _ in range(catalog._NAME_INDEX_SLOTS + 1):
            catalog.find("minio/skills:pr-review")
        after = dict(catalog._NAME_INDEX)
        assert after == before
