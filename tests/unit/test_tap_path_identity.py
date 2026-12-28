# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: two taps whose clones would be one directory are one identity.

`Tap.safe_name` maps `/` to `__`, so a local directory called `acme__kit` and
the tap `acme/kit` share `repos/acme__kit`. The checks compared names, let the
second tap through, and it replaced the first one's clone and catalogue.
"""
from __future__ import annotations

import json
import subprocess

import pytest

from boost_cli.core import catalogbundle, config, gitutil, paths, registry, util
from boost_cli.errors import BoostError

KIT = {"name": "acme/kit", "url": "https://github.com/acme/kit",
       "curated": False}


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=str(cwd), check=True,
                   capture_output=True, text=True)


def _repo(path):
    path.mkdir(parents=True)
    _git("init", "-q", cwd=path)
    return path


def _rows(*rows):
    cfg = config.load()
    cfg["taps"] = list(rows)
    config.save(cfg)


@pytest.fixture()
def no_clone(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("must refuse before cloning")
    monkeypatch.setattr(gitutil, "clone_shallow", boom)


class TestDirKey:
    def test_slash_and_double_underscore_are_one_directory(self):
        assert registry.dir_key("Acme/Kit") == "acme__kit"
        assert registry.dir_key("acme__kit") == "acme__kit"

    def test_other_names_are_not(self):
        assert registry.dir_key("acme_kit") == "acme_kit"


class TestAConfiguredTapHoldsItsDirectory:
    def test_add_refuses_naming_both(self, sandbox, tmp_path, no_clone):
        _rows(KIT)
        src = _repo(tmp_path / "acme__kit")
        with pytest.raises(BoostError) as ei:
            registry.add(str(src))
        assert ei.value.message == (
            "tap acme__kit needs the same clone directory as tap acme/kit "
            "(https://github.com/acme/kit)")
        assert ei.value.hint == (
            "`boost untap acme/kit`, then `boost tap %s` to tap it in its "
            "place" % util.shell_arg(str(src.resolve())))
        assert config.get("taps") == [KIT]

    def test_the_other_way_round(self, sandbox, no_clone):
        _rows({"name": "acme__kit", "url": "/srv/acme__kit"})
        with pytest.raises(BoostError) as ei:
            registry.add("acme/kit")
        assert ei.value.message == (
            "tap acme/kit needs the same clone directory as tap acme__kit "
            "(/srv/acme__kit)")

    def test_add_many_refuses_with_the_same_words(self, sandbox, tmp_path,
                                                  no_clone):
        _rows(KIT)
        [res] = registry.add_many([str(_repo(tmp_path / "acme__kit"))])
        assert res["ok"] is False and "skipped" not in res
        assert res["error"] == (
            "tap acme__kit needs the same clone directory as tap acme/kit "
            "(https://github.com/acme/kit)")

    def test_a_config_already_holding_both_still_skips_each(
            self, sandbox, tmp_path, no_clone):
        src = _repo(tmp_path / "acme__kit")
        local = {"name": "acme__kit", "url": str(src.resolve())}
        for rows in ([KIT, local], [local, KIT]):
            _rows(*rows)
            plan = registry.plan_specs(["acme/kit", str(src)])
            assert [r["tapped_as"] for r in plan] == ["acme/kit", "acme__kit"]
            with pytest.raises(BoostError, match="tap acme/kit is already"):
                registry.add("acme/kit")


class TestOneBatch:
    def test_two_specs_for_one_directory_clone_once(self, sandbox, tmp_path):
        src = _repo(tmp_path / "acme__kit")
        first, second = registry.plan_specs(["acme/kit", str(src)])
        assert first["todo"] is True
        assert "todo" not in second and "skipped" not in second
        assert second["error"] == (
            "tap acme__kit needs the same clone directory as acme/kit (%s), "
            "also in this batch" % "https://github.com/acme/kit")


class TestAppendRows:
    def test_a_row_for_a_held_directory_is_not_added(self):
        cfg = {"taps": [dict(KIT)]}
        assert registry._append_rows(
            cfg, [{"name": "acme__kit", "url": "/x"}]) is False
        assert cfg == {"taps": [KIT]}

    def test_an_unusable_row_for_the_directory_is_replaced(self):
        cfg = {"taps": [{"name": "acme__kit", "url": 123}]}
        assert registry._append_rows(cfg, [dict(KIT)]) is True
        assert cfg == {"taps": [KIT]}


def test_a_bundle_adds_no_second_tap_for_a_held_directory(sandbox, tmp_path):
    _rows({"name": "acme__kit", "url": KIT["url"]})
    paths.ensure_dirs()
    (paths.cache_dir() / "acme__kit.json").write_text(
        json.dumps({"skills": []}), encoding="utf-8")
    bundle = tmp_path / "c.tgz"
    catalogbundle.export_bundle(bundle)
    _rows(KIT)
    assert catalogbundle.import_bundle(bundle)["added"] == 0
    assert config.get("taps") == [KIT]
