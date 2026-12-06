# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: the registry's by-name and category views are derived once.

`catalog._cache_record` asks `config.registry_categories()` for a tap's
category on every cache file it parses — 471 times in one search on a real
install — and each call re-keyed all 686 bundled rows. The views are now
derived once per parse of `registries.json`: kept while the loader hands back
the same row objects, which `load_registry_catalog` does exactly as long as
the file's stat stamp holds. A rewritten file, or a loader swapped for other
rows, derives them again.
"""
from __future__ import annotations

import json
import os

import pytest

from boost_cli.core import config


def _write(path, rows):
    path.write_text(json.dumps({"registries": rows}), encoding="utf-8")


@pytest.fixture()
def registry_file(tmp_path, monkeypatch):
    f = tmp_path / "registries.json"
    _write(f, [{"name": "a/x", "category": "ai"},
               {"name": "b/y", "category": "infra", "formerly": ["old/y"]},
               {"name": "c/z"}])
    monkeypatch.setattr(config, "REGISTRY_CATALOG", f)
    return f


@pytest.fixture()
def derivations(monkeypatch):
    """How many times the views were derived from rows."""
    calls: list[int] = []
    real = config._rows_by_name

    def counting(rows):
        calls.append(len(rows))
        return real(rows)

    monkeypatch.setattr(config, "_rows_by_name", counting)
    return calls


class TestDerivedOncePerParse:
    def test_the_views_are_what_they_always_were(self, registry_file):
        by_name = config.registry_rows_by_name()
        assert sorted(by_name) == ["a/x", "b/y", "c/z", "old/y"]
        assert by_name["old/y"] is by_name["b/y"]
        assert config.registry_categories() == {
            "a/x": "ai", "b/y": "infra", "old/y": "infra"}

    def test_repeat_calls_derive_once(self, registry_file, derivations):
        for _ in range(3):
            config.registry_categories()
            config.registry_rows_by_name()
        assert derivations == [3]

    def test_a_rewritten_file_is_derived_again(self, registry_file,
                                               derivations):
        assert config.registry_categories()["a/x"] == "ai"
        _write(registry_file, [{"name": "a/x", "category": "security"}])
        assert config.registry_categories() == {"a/x": "security"}
        assert sorted(config.registry_rows_by_name()) == ["a/x"]
        assert derivations == [3, 1]

    def test_a_same_size_rewrite_with_a_new_mtime_is_derived_again(
            self, registry_file):
        assert config.registry_categories()["a/x"] == "ai"
        text = registry_file.read_text(encoding="utf-8").replace(
            '"ai"', '"ux"')
        registry_file.write_text(text, encoding="utf-8")
        st = registry_file.stat()
        os.utime(registry_file, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
        assert config.registry_categories()["a/x"] == "ux"

    def test_a_swapped_loader_is_honoured_even_at_the_same_length(
            self, registry_file, monkeypatch):
        assert config.registry_categories()["a/x"] == "ai"
        other = [{"name": "d/w", "category": "ui"}, {"name": "e/v"},
                 {"name": "f/u"}]
        monkeypatch.setattr(config, "load_registry_catalog",
                            lambda: list(other))
        assert config.registry_categories() == {"d/w": "ui"}
        assert sorted(config.registry_rows_by_name()) == ["d/w", "e/v", "f/u"]

    def test_an_empty_catalogue_is_empty_views(self, registry_file,
                                               monkeypatch):
        config.registry_categories()
        monkeypatch.setattr(config, "load_registry_catalog", lambda: [])
        assert config.registry_categories() == {}
        assert config.registry_rows_by_name() == {}


class TestCallersGetTheirOwnCopy:
    def test_mutating_the_categories_does_not_reach_the_next_caller(
            self, registry_file):
        cats = config.registry_categories()
        cats["zzz"] = "x"
        cats.pop("a/x")
        assert config.registry_categories() == {
            "a/x": "ai", "b/y": "infra", "old/y": "infra"}

    def test_mutating_the_by_name_view_does_not_reach_the_next_caller(
            self, registry_file):
        by_name = config.registry_rows_by_name()
        by_name.clear()
        assert sorted(config.registry_rows_by_name()) == [
            "a/x", "b/y", "c/z", "old/y"]
