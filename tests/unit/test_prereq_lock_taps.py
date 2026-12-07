# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: `prereq.for_installed` / `required_by` read only the lock's taps.

`boost doctor` (and the MCP `boost_doctor`) and every `boost uninstall` read
`catalog.cached_entries()` — all 471 tap caches on a real install — to look
each installed item up *by the tap its lock row records*. Only the taps those
lock taps can select are read now; the whole catalogue is read only when an
installed item declares a prerequisite, which is resolved against every tap.

Equivalence first: each lock shape answers what the full read answered.
"""
from __future__ import annotations

import json
from itertools import chain

import pytest

from boost_cli.core import catalog, config, lockfile, paths, prereq, registry


def _entry(name, tap, requires=(), **extra):
    return {"name": name, "description": tap, "version": "1.0.0", "tap": tap,
            "curated": False, "rel_dir": name, "skill_md": name + "/SKILL.md",
            "kind": "skill", "meta": {"requires": list(requires)}, **extra}


TAPS = [
    ("acme/skills", [_entry("needy", "acme/skills", ["helper"]),
                     _entry("plain", "acme/skills"),
                     _entry("tailonly", "acme/skills", ["helper"])]),
    ("minio/skills", [_entry("needy", "minio/skills", ["other"]),
                      _entry("other", "minio/skills")]),
    # A local tap: exact for `skills`, while the two above match its tail.
    ("skills", [_entry("needy", "skills", ["local-helper"])]),
    # Ships the prerequisite and is named by no lock row.
    ("t9", [_entry("helper", "t9"), _entry("local-helper", "t9")]),
    ("zeta", [_entry("needy", "zeta", ["helper"])]),
]
ALL_TAPS = [name for name, _ in TAPS]


@pytest.fixture()
def corpus(sandbox):
    paths.ensure_dirs()
    cfg = config.load()
    cfg["taps"] = [{"name": n, "url": "https://example.test/" + n,
                    "curated": False} for n in ALL_TAPS]
    config.save(cfg)
    for n, rows in TAPS:
        registry.Tap(name=n, url="").cache_file.write_text(
            json.dumps({"skills": rows}), encoding="utf-8")


@pytest.fixture()
def asked(monkeypatch):
    """The taps whose caches `cached_entries` opened, in order."""
    seen: list[str] = []
    real = catalog._cached_tap

    def recording(tap):
        seen.append(tap.name)
        return real(tap)

    monkeypatch.setattr(catalog, "_cached_tap", recording)
    return seen


def _lock(monkeypatch, skills, project=None):
    installed = {"skill": skills, "rule": {}, "workflow": {}}
    monkeypatch.setattr(prereq.lockfile, "all_installed", lambda: installed)
    monkeypatch.setattr(prereq.projectlock, "installed",
                        lambda base: dict(project or {}))
    return installed


def _full_for_installed():
    """`for_installed` as it read before: every cache, one shared corpus."""
    entries = catalog.cached_entries()
    installed = lockfile.all_installed()
    have = frozenset(chain.from_iterable(installed.values()))
    picked = prereq.installed_entries(installed, entries)
    return prereq.for_entries(list(picked.values()), installed=have,
                              corpus=entries)


SHAPES = {
    "configured tap": {"needy": {"tap": "acme/skills"}},
    "another tap's homonym": {"needy": {"tap": "minio/skills"}},
    "tap differs in case": {"needy": {"tap": "ACME/Skills"}},
    "local-path tap beats the tails": {"needy": {"tap": "skills"}},
    "tail tier only": {"tailonly": {"tap": "skills"}},
    "qualified lock key": {"minio/skills:needy": {"tap": "acme/skills"}},
    "empty qualifier reads every tap": {":needy": {"tap": "acme/skills"}},
    "untapped": {"needy": {"tap": "gone/tap"}},
    "no tap recorded": {"needy": {"version": "1.0.0"}},
    "not a mapping": {"needy": "1.0.0"},
    "prerequisite installed": {"needy": {"tap": "acme/skills"},
                               "helper": {"tap": "t9"}},
    "several taps": {"needy": {"tap": "zeta"}, "other": {"tap": "minio/skills"},
                     "plain": {"tap": "acme/skills"}},
}


@pytest.mark.parametrize("skills", SHAPES.values(), ids=SHAPES.keys())
def test_for_installed_answers_what_the_full_read_did(corpus, monkeypatch,
                                                      skills):
    _lock(monkeypatch, skills)
    assert prereq.for_installed() == _full_for_installed()


def test_the_declaring_copy_is_the_lock_taps(corpus, monkeypatch):
    _lock(monkeypatch, SHAPES["another tap's homonym"])
    assert [(r.name, r.tap, [m.spec for m in r.unmet])
            for r in prereq.for_installed()] == [
        ("needy", "minio/skills", ["other"])]


def test_a_prerequisite_in_a_tap_no_lock_names_is_still_found(corpus,
                                                              monkeypatch):
    # The lookup is narrowed; the prerequisite's resolution is not. `helper`
    # lives only in t9, which no lock row names.
    _lock(monkeypatch, SHAPES["configured tap"])
    rows = prereq.for_installed()
    assert [(r.tap, [(m.spec, m.tap) for m in r.unmet]) for r in rows] == [
        ("acme/skills", [("helper", "t9")])]


REQUIRED = {
    # (lock, project, names, scope, expected)
    "dependent from the lock tap": (
        {"needy": {"tap": "acme/skills"}, "helper": {"tap": "t9"}}, None,
        ["helper"], None, {"helper": ["needy"]}),
    "homonym elsewhere requires it, the lock's copy does not": (
        {"needy": {"tap": "minio/skills"}, "helper": {"tap": "t9"}}, None,
        ["helper"], None, {}),
    "case variant": (
        {"needy": {"tap": "Acme/Skills"}, "helper": {"tap": "t9"}}, None,
        ["helper"], None, {"helper": ["needy"]}),
    "local tap": (
        {"needy": {"tap": "skills"}, "local-helper": {"tap": "t9"}}, None,
        ["local-helper"], None, {"local-helper": ["needy"]}),
    "qualified key": (
        {"acme/skills:needy": {"tap": "minio/skills"},
         "helper": {"tap": "t9"}}, None, ["helper"], None,
        {"helper": ["acme/skills:needy"]}),
    "empty qualifier": (
        {":needy": {"tap": "zz"}, "helper": {"tap": "t9"}}, None,
        ["helper"], None, {"helper": [":needy"]}),
    "untapped dependent": (
        {"needy": {"tap": "gone/tap"}, "helper": {"tap": "t9"}}, None,
        ["helper"], None, {}),
    "project dependent": (
        {}, {"needy": {"tap": "acme/skills"}, "helper": {"tap": "t9"}},
        ["helper"], "project", {"helper": ["needy"]}),
}


@pytest.mark.parametrize("skills, project, names, scope, expected",
                         REQUIRED.values(), ids=REQUIRED.keys())
def test_required_by_answers_what_the_full_read_did(
        corpus, monkeypatch, skills, project, names, scope, expected):
    _lock(monkeypatch, skills, project)
    got = prereq.required_by(names, scope=scope, pbase="/repo")
    assert got == expected
    real = catalog.cached_entries
    monkeypatch.setattr(catalog, "cached_entries",
                        lambda keep=None: real())
    assert prereq.required_by(names, scope=scope, pbase="/repo") == got


class TestOnlyTheLockTapsAreRead:
    def test_for_installed_with_nothing_declared(self, corpus, monkeypatch,
                                                 asked):
        _lock(monkeypatch, {"plain": {"tap": "acme/skills"}})
        assert prereq.for_installed() == []
        assert asked == ["acme/skills"]

    def test_the_whole_catalogue_only_for_a_declaration(self, corpus,
                                                        monkeypatch, asked):
        # The narrowed lookup first, then every cache for the prerequisite.
        _lock(monkeypatch, {"needy": {"tap": "minio/skills"}})
        assert prereq.for_installed()
        assert asked == ["minio/skills", *ALL_TAPS]

    def test_every_tap_a_lock_tap_selects(self, corpus, monkeypatch, asked):
        _lock(monkeypatch, {"plain": {"tap": "skills"},
                            "other": {"tap": "zeta"}})
        assert prereq.for_installed() == []
        assert asked == ["acme/skills", "minio/skills", "skills", "zeta"]

    def test_a_qualified_key_reads_its_qualifier_not_the_tap(
            self, corpus, monkeypatch, asked):
        _lock(monkeypatch, {"minio/skills:plain": {"tap": "acme/skills"}})
        prereq.for_installed()
        assert asked == ["minio/skills"]

    def test_an_empty_qualifier_reads_every_tap(self, corpus, monkeypatch,
                                                asked):
        _lock(monkeypatch, {":plain": {"tap": "acme/skills"}})
        prereq.for_installed()
        assert asked == ALL_TAPS

    def test_rows_with_no_tap_read_nothing(self, corpus, monkeypatch, asked):
        _lock(monkeypatch, {"needy": {}, "other": "1.0.0"})
        assert prereq.for_installed() == []
        assert asked == []

    def test_required_by_reads_the_user_and_project_lock_taps(
            self, corpus, monkeypatch, asked):
        _lock(monkeypatch, {"plain": {"tap": "zeta"}},
              {"other": {"tap": "minio/skills"}})
        prereq.required_by(["x"], pbase="/repo")
        assert sorted(set(asked)) == ["minio/skills", "zeta"]


class TestTheWholeCatalogueMemoIsLeftAlone:
    """The MCP server answers `boost_doctor` from one long-lived process:
    a narrowed corpus per call must not take a `_NAME_INDEX` slot."""

    def test_for_installed_and_required_by_write_no_slot(self, corpus,
                                                         monkeypatch):
        _lock(monkeypatch, {"needy": {"tap": "acme/skills"},
                            "plain": {"tap": "acme/skills"}})
        catalog._NAME_INDEX.clear()
        catalog.find("needy")
        before = dict(catalog._NAME_INDEX)
        for _ in range(catalog._NAME_INDEX_SLOTS + 1):
            prereq.for_installed()
            prereq.required_by(["helper"])
        assert dict(catalog._NAME_INDEX) == before
        assert [e["tap"] for e in catalog.find("needy")] == [
            "acme/skills", "minio/skills", "skills", "zeta"]

    def test_none_from_cold_either(self, corpus, monkeypatch):
        _lock(monkeypatch, {"plain": {"tap": "acme/skills"}})
        catalog._NAME_INDEX.clear()
        prereq.for_installed()
        prereq.required_by(["plain"])
        assert catalog._NAME_INDEX == {}


def test_a_handed_corpus_is_still_searched_through_the_memo(corpus):
    # `installplan` hands in `all_entries()`, whose index `install` has
    # usually built already: that path keeps using the shared memo.
    catalog._NAME_INDEX.clear()
    pool = catalog.all_entries()
    got = prereq.installed_entries({"skill": {"needy": {"tap": "zeta"}}}, pool)
    assert [e["tap"] for e in got.values()] == ["zeta"]
    assert id(pool) in catalog._NAME_INDEX


def test_a_handed_corpus_is_the_only_one_searched(corpus, asked):
    # Not the configured taps' caches: the rows handed in, and nothing read.
    pool = [_entry("needy", "zeta", ["handed"])]
    got = prereq.installed_entries({"skill": {"needy": {"tap": "zeta"}}}, pool)
    assert [e["meta"] for e in got.values()] == [{"requires": ["handed"]}]
    assert asked == []
