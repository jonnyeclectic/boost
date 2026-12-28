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
from pathlib import PureWindowsPath
from types import SimpleNamespace

import pytest

from boost_cli.core import (
    catalog,
    catalogbundle,
    config,
    gitutil,
    installplan,
    lockfile,
    paths,
    registry,
    util,
)
from boost_cli.errors import BoostError

KIT = {"name": "acme/kit", "url": "https://github.com/acme/kit",
       "curated": False}
OLD = {"name": "acme/kit.git", "url": "https://github.com/acme/kit.git",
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


class TestTheGitSuffixIsNotPartOfTheName:
    """`owner/repo.git` is `owner/repo`, as the URL spellings already were."""

    def test_shorthand(self):
        assert registry.parse_spec("acme/kit.git") == (
            "acme/kit", "https://github.com/acme/kit")
        assert registry.parse_spec("acme/kit.git/") == (
            "acme/kit", "https://github.com/acme/kit")

    def test_only_a_trailing_suffix(self):
        assert registry.parse_spec("acme/my.github.io") == (
            "acme/my.github.io", "https://github.com/acme/my.github.io")

    def test_a_repo_that_is_only_the_suffix_is_refused(self):
        with pytest.raises(BoostError) as ei:
            registry.parse_spec("acme/.git")
        assert ei.value.message == "cannot parse tap spec 'acme/.git'"

    def test_after_the_plain_spelling_it_is_a_skip(self, sandbox, no_clone):
        _rows(KIT)
        [row] = registry.plan_specs(["acme/kit.git"])
        assert (row["name"], row["skipped"], row["tapped_as"]) == (
            "acme/kit", True, "acme/kit")
        with pytest.raises(BoostError, match="tap acme/kit is already"):
            registry.add("acme/kit.git")

    def test_both_spellings_in_one_batch_are_one(self, sandbox):
        first, second = registry.plan_specs(["acme/kit", "acme/kit.git"])
        assert first["todo"] is True
        assert second["skipped"] is True


class TestARepositoryHeldUnderAnotherName:
    """A config written when `acme/kit.git` was a name of its own."""

    @pytest.mark.parametrize("spec", ["acme/kit", "acme/kit.git",
                                      "git@github.com:acme/kit.git"])
    def test_every_spelling_still_skips(self, sandbox, no_clone, spec):
        _rows(OLD)
        [row] = registry.plan_specs([spec])
        assert row["skipped"] is True
        assert row["tapped_as"] == "acme/kit.git"
        assert "renamed" not in row
        with pytest.raises(BoostError) as ei:
            registry.add(spec)
        assert ei.value.message == "tap acme/kit.git is already configured"

    def test_the_command_says_which_tap_it_is(self, sandbox, boost):
        _rows(OLD)
        assert ("acme/kit already tapped as acme/kit.git"
                in boost("tap", "acme/kit").out)

    def test_a_row_for_both_answers_with_the_named_one(self, sandbox):
        for rows in ([OLD, KIT], [KIT, OLD]):
            _rows(*rows)
            [row] = registry.plan_specs(["acme/kit"])
            assert row["tapped_as"] == "acme/kit"

    def test_the_source_wins_over_the_name_it_would_take(self, sandbox):
        # acme/kit is another forge's repository here; the one asked for is
        # tapped already, so there is nothing to refuse.
        _rows({"name": "acme/kit", "url": "https://gitlab.com/acme/kit"},
              OLD)
        [row] = registry.plan_specs(["acme/kit"])
        assert row["tapped_as"] == "acme/kit.git"

    def test_another_repository_is_not_held(self, sandbox):
        _rows(OLD)
        [row] = registry.plan_specs(["acme/other"])
        assert row["todo"] is True


def test_a_boostfile_line_may_keep_the_git_suffix(boost, tapped, tmp_path):
    # `tap acme/kit.git` now taps `acme/kit`; the skill lines written against
    # the old name resolve to it, on a first run and on a repeat.
    [row] = config.load()["taps"]
    _rows(dict(row, name="acme/kit", url="https://github.com/acme/kit"))
    clone = registry.Tap(name=row["name"], url="").path
    clone.rename(registry.Tap(name="acme/kit", url="").path)
    boostfile = tmp_path / "Boostfile"
    boostfile.write_text("tap acme/kit.git\nskill acme/kit.git:brainstorming\n",
                         encoding="utf-8")
    res = boost("bundle", "install", str(boostfile))
    assert "Installed 1 " in res.out
    assert lockfile.get_skill("brainstorming")["tap"] == "acme/kit"
    assert boost("bundle", "install", str(boostfile)).rc == 0


class TestAQualifierMayKeepTheGitSuffix:
    """`acme/kit.git:x` names the tap `acme/kit`, and the reverse."""

    @pytest.mark.parametrize("held, asked", [
        ("acme/kit", "acme/kit.git"), ("acme/kit.git", "acme/kit"),
        ("Acme/Kit", "acme/kit.git")])
    def test_either_spelling_finds_the_tap(self, sandbox, held, asked):
        _rows({"name": held, "url": KIT["url"]})
        assert registry.get(asked).name == held
        assert catalog.tap_matches(held, asked) is True
        assert installplan.untapped_repo("%s:x" % asked) is None

    def test_another_repository_is_still_another(self, sandbox):
        _rows(KIT)
        assert catalog.tap_matches("acme/kit", "acme/kit2.git") is False
        assert installplan.untapped_repo("acme/new.git:x") == "acme/new.git"
        with pytest.raises(BoostError, match=r"no such tap: acme/new\.git"):
            registry.get("acme/new.git")

    def test_the_exact_name_wins_when_a_config_holds_both(self, sandbox):
        _rows(KIT, OLD)
        for name in ("acme/kit", "acme/kit.git"):
            assert registry.get(name).name == name

    def test_install_resolves_it(self, boost, tapped):
        [row] = config.load()["taps"]
        name = row["name"]
        boost("install", "%s.git:brainstorming" % name)
        assert lockfile.get_skill("brainstorming")["tap"] == name


class TestABoostfileTapLineRefusedForItsDirectory:
    """Its skill lines must not install from the tap that holds the place."""

    @pytest.fixture
    def held(self, boost, tapped):
        [row] = config.load()["taps"]
        clone = registry.Tap(name=row["name"], url="").path
        clone.rename(registry.Tap(name="acme/kit", url="").path)
        _rows(dict(row, **KIT))
        catalog.rebuild_tap(registry.get("acme/kit"))

    @pytest.mark.parametrize("tap, skill", [
        ("acme/kit.git https://gitlab.example/acme/kit.git",
         "acme/kit.git:brainstorming"),
        ("other/name https://gitlab.example/acme/kit.git", "brainstorming"),
        ("acme__kit {src}", "acme__kit:brainstorming")])
    @pytest.mark.parametrize("dry", [(), ("--dry-run",)])
    def test_nothing_is_installed(self, boost, held, tmp_path, tap, skill,
                                  dry):
        src = _repo(tmp_path / "src" / "acme__kit")
        bf = tmp_path / "Boostfile"
        bf.write_text("tap %s\nskill %s\n" % (tap.format(src=src), skill),
                      encoding="utf-8")
        r = boost("bundle", "install", *dry, str(bf), expect=1)
        said = " ".join((r.out + r.err).split())
        assert "brainstorming skipped" in said
        assert "would tap" not in said and "nstalled brainstorming" not in said
        assert lockfile.get_skill("brainstorming") is None
        assert config.get("taps")[0]["url"] == KIT["url"]

    def test_the_holders_own_lines_still_install(self, boost, held, tmp_path):
        src = _repo(tmp_path / "src" / "acme__kit")
        bf = tmp_path / "Boostfile"
        bf.write_text("tap acme/kit\ntap acme__kit %s\n"
                      "skill acme/kit:brainstorming\n" % src,
                      encoding="utf-8")
        boost("bundle", "install", str(bf), expect=1)
        assert lockfile.get_skill("brainstorming")["tap"] == "acme/kit"


def test_an_import_lands_on_the_tap_that_holds_the_directory(sandbox,
                                                             tmp_path):
    # `Acme/Kit` is the configured `acme/kit`, whose cache file is spelled its
    # way: under the bundle's spelling, ext4 kept a file no tap reads.
    _rows({"name": "Acme/Kit", "url": KIT["url"]})
    paths.ensure_dirs()
    (paths.cache_dir() / "Acme__Kit.json").write_text(
        json.dumps({"skills": []}), encoding="utf-8")
    bundle = tmp_path / "c.tgz"
    catalogbundle.export_bundle(bundle)
    (paths.cache_dir() / "Acme__Kit.json").unlink()
    _rows(KIT)
    assert catalogbundle.import_bundle(bundle)["files"] == 1
    assert [p.name for p in paths.cache_dir().iterdir()] == ["acme__kit.json"]
    assert config.get("taps") == [KIT]


def test_the_landing_spelling_is_the_taps_where_paths_ignore_case():
    # A Windows path equals itself in any case, so `target in held` answered
    # with the bundle's spelling there and with the tap's everywhere else.
    cache = PureWindowsPath("C:/cache")
    tap = SimpleNamespace(name="acme/kit", owns_cache_file=True,
                          cache_file=cache / "acme__kit.json")
    landed = catalogbundle._landing(cache / "Acme__Kit.json", [tap])
    assert landed.name == "acme__kit.json"


def test_a_landing_spelled_like_one_of_two_holders_is_that_one():
    cache = PureWindowsPath("C:/cache")
    taps = [SimpleNamespace(name=n, owns_cache_file=True,
                            cache_file=cache / f)
            for n, f in (("Acme/Kit", "Acme__Kit.json"),
                         ("acme/kit", "acme__kit.json"))]
    landed = catalogbundle._landing(cache / "acme__kit.json", taps)
    assert landed.name == "acme__kit.json"
