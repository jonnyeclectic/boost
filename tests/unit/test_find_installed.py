# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: a lookup for an *installed* item reads only its lock's tap.

`boost info`, `stats`, `reinstall` and `audit --skills` looked an installed
name up with a bare `catalog.find(name)`, which parses every tap catalogue on
the machine (471 on a real install, ~0.3 s), and then kept only the rows from
the tap the lock row already named. `catalog.find_installed` reads the taps
that lock tap can select and nothing else.

The contract is equivalence, so most of this file is one parametrised check:
for every lock-row shape, each call site's own filter over the helper's rows
equals the same filter over the full `find(name)` it used to make.
"""
from __future__ import annotations

import json
import unicodedata

import pytest

from boost_cli.core import builtin, catalog, config, paths, projectlock, registry


def _entry(name, tap, desc="", **extra):
    return {"name": name, "description": desc, "version": "1.0.0", "tap": tap,
            "curated": False, "rel_dir": name, "skill_md": name + "/SKILL.md",
            "meta": {}, **extra}


def _fake_taps(*specs):
    """Configure taps with pre-baked caches and no clone. ``None`` rows means
    a configured tap with no cache at all (a dead tap)."""
    paths.ensure_dirs()
    cfg = config.load()
    cfg["taps"] = [{"name": n, "url": url, "curated": False}
                   for n, url, _ in specs]
    config.save(cfg)
    for n, _url, entries in specs:
        if entries is not None:
            registry.Tap(name=n, url="").cache_file.write_text(
                json.dumps({"skills": entries}), encoding="utf-8")


BUILTIN_NAME = sorted(e["name"] for e in builtin.shipped_entries())[0]


def _corpus(with_builtin: bool):
    """Taps chosen so each lock shape below lands on a different branch."""
    gh = "https://example.test/"
    specs = [
        ("acme/skills", gh + "acme", [
            _entry("pr-review", "acme/skills", "acme"),
            _entry("pr-review", "acme/skills", "acme deeper",
                   rel_dir="plugins/p/pr-review"),
            _entry("pr-review", "acme/skills", "acme workflow",
                   kind="workflow", skill_md="commands/pr-review.md"),
            _entry("c--helper", "acme/skills", "slugged",
                   original_name="c++-helper")]),
        ("minio/skills", gh + "minio", [
            _entry("pr-review", "minio/skills", "minio"),
            _entry("other", "minio/skills", "only here")]),
        # A local-path tap: no owner, and its name is the tail of the two
        # above, so a lock naming `skills` selects all three.
        ("skills", "/srv/local-skills", [
            _entry("pr-review", "skills", "local")]),
        ("obra/superpowers", gh + "obra", [
            _entry("systematic-debugging", "obra/superpowers", "obra")]),
        # Configured, but its clone and cache are gone.
        ("dead/tap", gh + "dead", None),
        # Clone gone, cache left behind: served as it is.
        ("ghost/tap", gh + "ghost", [_entry("haunt", "ghost/tap", "ghost")]),
        ("zeta", gh + "zeta", [_entry(BUILTIN_NAME, "zeta", "homonym"),
                               _entry("pr-review", "zeta", "zeta")]),
    ]
    if with_builtin:
        specs.append((builtin.BUILTIN_TAP, gh + "builtin", [
            _entry(BUILTIN_NAME, builtin.BUILTIN_TAP, "registered")]))
    _fake_taps(*specs)


def _project_row(tmp_path, tap):
    """A lock row as `projectlock` writes and reads it back."""
    base = tmp_path / "repo"
    base.mkdir(exist_ok=True)
    projectlock.set_skill(base, "pr-review", {
        "tap": tap, "source_dir": "pr-review", "version": "1.0.0"})
    return projectlock.get_skill(base, "pr-review")


def _site_filters(lock):
    """What each caller keeps of the rows it is handed, spelled as it is."""
    lk = lock or {}

    def info(rows):                              # commands/info.py
        return (catalog.installed_row(rows, "skill", lk)
                or (None if lk.get("tap") else next(
                    (e for e in rows if (e.get("kind") or "skill") == "skill"),
                    None)))

    def stats(rows):                             # commands/discovery.py
        if lock is None and rows:
            return ("resolve_one", len(rows))
        return catalog.for_lock(rows, lock)

    def reinstall_skill(rows):                   # commands/pkg.py
        in_tap = [e for e in rows if e["tap"] == lk.get("tap")]
        return in_tap, [e for e in in_tap if e.get("kind", "skill") == "skill"]

    def reinstall_workflow(rows):                # commands/pkg.py, rule/workflow
        return [e for e in rows if e["tap"] == lk.get("tap")
                and e.get("kind", "skill") == "workflow"]

    def audit(rows):                             # commands/safety.py
        return [e for e in rows if e["tap"] == str(lk.get("tap") or "local")
                and e.get("kind", "skill") == "skill"]

    return {"info": info, "stats": stats, "reinstall": reinstall_skill,
            "reinstall-workflow": reinstall_workflow, "audit": audit}


SHAPES = [
    # (id, with_builtin, name, lock)
    ("configured tap", True, "pr-review",
     {"tap": "acme/skills", "source_dir": "plugins/p/pr-review"}),
    ("configured tap, workflow row", True, "pr-review",
     {"tap": "acme/skills", "source_file": "commands/pr-review.md"}),
    ("another configured tap", True, "pr-review", {"tap": "minio/skills"}),
    ("alias spelling", True, "c++-helper", {"tap": "acme/skills"}),
    ("name not in the lock's tap", True, "other", {"tap": "acme/skills"}),
    ("untapped", True, "pr-review", {"tap": "gone/tap"}),
    ("lock tap differs in case", True, "systematic-debugging",
     {"tap": "Obra/Superpowers"}),
    ("local-path tap", True, "pr-review", {"tap": "skills"}),
    ("builtin with a homonym", True, BUILTIN_NAME,
     {"tap": builtin.BUILTIN_TAP}),
    ("builtin not registered, homonym", False, BUILTIN_NAME,
     {"tap": builtin.BUILTIN_TAP}),
    ("qualified name", True, "minio/skills:pr-review",
     {"tap": "minio/skills"}),
    ("qualified name, other tap", True, "skills:pr-review",
     {"tap": "acme/skills"}),
    ("no tap recorded", True, "pr-review", {"version": "1.0.0"}),
    ("empty tap", True, "pr-review", {"tap": ""}),
    ("no lock", True, "pr-review", None),
    ("dead tap", True, "pr-review", {"tap": "dead/tap"}),
    ("dead tap, cache kept", True, "haunt", {"tap": "ghost/tap"}),
]


@pytest.mark.parametrize("with_builtin, name, lock",
                         [s[1:] for s in SHAPES], ids=[s[0] for s in SHAPES])
def test_every_call_site_keeps_what_the_full_find_gave_it(
        sandbox, with_builtin, name, lock):
    _corpus(with_builtin)
    full = catalog.find(name)
    got = catalog.find_installed(name, lock)
    for site, keep in _site_filters(lock).items():
        assert keep(got) == keep(full), site


def test_a_project_lock_row_keeps_what_the_full_find_gave_it(sandbox,
                                                              tmp_path):
    _corpus(True)
    lock = _project_row(tmp_path, "minio/skills")
    got = catalog.find_installed("pr-review", lock)
    full = catalog.find("pr-review")
    for site, keep in _site_filters(lock).items():
        assert keep(got) == keep(full), site


def test_the_builtin_wheel_still_answers_an_unregistered_builtin_lock(
        sandbox, monkeypatch):
    # No tap ships the name and boost/builtin is not registered: only the
    # whole-corpus find reaches the wheel fallback, and it must still.
    _fake_taps(("zeta", "https://example.test/zeta", [_entry("x", "zeta")]))
    got = catalog.find_installed(BUILTIN_NAME, {"tap": builtin.BUILTIN_TAP})
    assert [e["tap"] for e in got] == [builtin.BUILTIN_TAP]
    assert got == catalog.find(BUILTIN_NAME)


class TestReadsOnlyTheLockTap:
    @pytest.fixture()
    def loads(self, monkeypatch):
        seen: list[str] = []
        real = catalog.load_tap

        def recording(tap, rebuild=False):
            seen.append(tap.name)
            return real(tap, rebuild)

        monkeypatch.setattr(catalog, "load_tap", recording)
        return seen

    @pytest.fixture()
    def no_full_read(self, monkeypatch):
        def boom():
            raise AssertionError("read every tap's catalogue")
        monkeypatch.setattr(catalog, "all_entries", boom)

    def test_one_catalogue_for_a_configured_tap(self, sandbox, loads,
                                                 no_full_read):
        _corpus(True)
        got = catalog.find_installed("pr-review", {"tap": "minio/skills"})
        assert loads == ["minio/skills"]
        assert [(e["tap"], e["description"]) for e in got] == [
            ("minio/skills", "minio")]

    def test_a_project_lock_row_reads_its_one_catalogue(
            self, sandbox, tmp_path, loads, no_full_read):
        _corpus(True)
        lock = _project_row(tmp_path, "minio/skills")
        got = catalog.find_installed("pr-review", lock)
        assert loads == ["minio/skills"]
        assert [e["description"] for e in got] == ["minio"]

    def test_every_tap_the_lock_tap_can_select_in_config_order(
            self, sandbox, loads, no_full_read):
        # `for_lock` (stats) accepts any tier, so a lock naming `skills`
        # must see the tail-tier taps as well as the exact one.
        _corpus(True)
        got = catalog.find_installed("pr-review", {"tap": "skills"})
        assert loads == ["acme/skills", "minio/skills", "skills"]
        assert [e["description"] for e in got] == [
            "acme", "acme deeper", "acme workflow", "minio", "local"]

    def test_a_case_variant_selects_the_tap(self, sandbox, loads,
                                            no_full_read):
        _corpus(True)
        got = catalog.find_installed("systematic-debugging",
                                     {"tap": "OBRA/superpowers"})
        assert loads == ["obra/superpowers"]
        assert [e["description"] for e in got] == ["obra"]

    def test_an_alias_resolves_in_the_one_catalogue(self, sandbox, loads,
                                                    no_full_read):
        _corpus(True)
        got = catalog.find_installed("c++-helper", {"tap": "acme/skills"})
        assert [e["name"] for e in got] == ["c--helper"]
        assert loads == ["acme/skills"]

    def test_a_name_typed_in_nfd_meets_its_row(self, sandbox, loads,
                                               no_full_read):
        # Pasted from a macOS filename: `find` looks up in NFC, and so must
        # the one-catalogue read, or it misses and pays the full read.
        _fake_taps(("t", "https://example.test/t", [
            _entry("caf-helper", "t", "slugged", original_name="café helper")]),
            ("u", "https://example.test/u", [_entry("x", "u")]))
        typed = unicodedata.normalize("NFD", "café helper")
        got = catalog.find_installed(typed, {"tap": "t"})
        assert [e["name"] for e in got] == ["caf-helper"]
        assert loads == ["t"]

    def test_a_miss_in_the_lock_tap_falls_back_to_the_full_find(
            self, sandbox, loads):
        _corpus(True)
        got = catalog.find_installed("other", {"tap": "acme/skills"})
        assert got == catalog.find("other")
        assert [e["tap"] for e in got] == ["minio/skills"]
        assert "zeta" in loads

    def test_an_empty_catalogue_falls_back_to_the_full_find(self, sandbox,
                                                            loads):
        _corpus(True)
        got = catalog.find_installed("pr-review", {"tap": "dead/tap"})
        assert got == catalog.find("pr-review")
        assert loads[0] == "dead/tap" and "zeta" in loads

    @pytest.mark.parametrize("lock", [None, {}, {"tap": ""}],
                             ids=["none", "no tap", "empty tap"])
    def test_no_lock_tap_is_the_full_find(self, sandbox, lock):
        _corpus(True)
        assert catalog.find_installed("pr-review", lock) == \
            catalog.find("pr-review")

    def test_a_qualified_name_is_the_qualified_find(self, sandbox, loads,
                                                    no_full_read):
        # The qualifier, not the lock's tap, says which taps are read.
        _corpus(True)
        got = catalog.find_installed("skills:pr-review", {"tap": "acme/skills"})
        assert got == catalog.find("skills:pr-review")
        assert [e["description"] for e in got] == ["local"]
        assert set(loads) == {"acme/skills", "minio/skills", "skills"}

    def test_another_taps_stale_cache_is_not_rescanned(self, sandbox, loads,
                                                        no_full_read,
                                                        capsys):
        # The documented trade (`tap_entries`): a CACHE_FORMAT bump reaches
        # a tap only when something reads it.
        _corpus(True)
        catalog.find_installed("pr-review", {"tap": "minio/skills"})
        assert "zeta" not in loads
        assert catalog.RESCAN_NOTICE not in capsys.readouterr().err


class TestTheWholeCatalogueMemoIsLeftAlone:
    """`find_installed` builds its one-tap index and does not memoise it:
    a run of them in a long-lived process (MCP, `serve`) must not push the
    whole-catalogue index out of its few slots."""

    def test_the_memo_is_unchanged_by_narrowed_lookups(self, sandbox):
        _corpus(True)
        catalog._NAME_INDEX.clear()
        catalog.find("pr-review")
        before = dict(catalog._NAME_INDEX)
        corpus = catalog._ALL_ENTRIES
        for _ in range(catalog._NAME_INDEX_SLOTS + 1):
            assert catalog.find_installed("pr-review",
                                          {"tap": "minio/skills"})
        assert dict(catalog._NAME_INDEX) == before
        assert catalog._ALL_ENTRIES is corpus

    def test_no_memo_is_written_from_cold(self, sandbox):
        _corpus(True)
        catalog._NAME_INDEX.clear()
        catalog.find_installed("pr-review", {"tap": "acme/skills"})
        assert catalog._NAME_INDEX == {}

    def test_an_unqualified_find_afterwards_sees_every_tap(self, sandbox):
        _corpus(True)
        catalog.find_installed("pr-review", {"tap": "minio/skills"})
        assert [e["tap"] for e in catalog.find("pr-review")] == [
            "acme/skills", "acme/skills", "acme/skills", "minio/skills",
            "skills", "zeta"]


class TestSelectsAny:
    def test_any_tier_of_any_qualifier(self):
        keep = catalog.selects_any(["acme/skills", "OBRA/superpowers",
                                    "minio__tools", "local"])
        assert [t for t in ("acme/skills", "obra/superpowers", "minio/tools",
                            "me/local", "zeta", "acme/other")
                if keep(t)] == ["acme/skills", "obra/superpowers",
                                "minio/tools", "me/local"]

    def test_no_qualifier_selects_nothing(self):
        assert not catalog.selects_any([])("acme/skills")


class TestCachedEntriesKeep:
    def test_keep_reads_only_the_taps_it_accepts_in_config_order(
            self, sandbox, monkeypatch):
        _corpus(True)
        asked: list[str] = []
        real = catalog._cached_tap

        def recording(tap):
            asked.append(tap.name)
            return real(tap)

        monkeypatch.setattr(catalog, "_cached_tap", recording)
        got = catalog.cached_entries(lambda t: t in {"zeta", "acme/skills"})
        assert asked == ["acme/skills", "zeta"]
        assert [e["tap"] for e in got] == ["acme/skills"] * 4 + ["zeta"] * 2

    def test_no_keep_is_every_tap(self, sandbox):
        _corpus(True)
        assert catalog.cached_entries() == catalog.cached_entries(None)
        assert {e["tap"] for e in catalog.cached_entries()} == {
            "acme/skills", "minio/skills", "skills", "obra/superpowers",
            "ghost/tap", "zeta", builtin.BUILTIN_TAP}
