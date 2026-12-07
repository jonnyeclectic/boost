# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Functional tests: what `boost outdated` and `boost update` say before any work.

Each of these answered wrongly on a fixture HOME before the fix:

- with the lock cut short, `outdated --exit-code` printed "everything up to
  date" at exit 0 (`--json`: ``[]``) and `update -y` did too while the
  installed skill stayed at its old version;
- with config.json cut short, `update`, `taps`, `search` and `install` sent
  the user to `boost quickstart`, and `update` exited 0;
- `boost update brainstorming` answered "no such tap";
- `boost outdated` rescanned a stale cache of a tap nothing installed came
  from.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from boost_cli.core import (
    catalog,
    config,
    gitutil,
    integrity,
    lockfile,
    paths,
    projectlock,
    registry,
    util,
)


def _git(cwd, *args):
    subprocess.run(["git", "-c", "user.email=t@t.test", "-c", "user.name=t",
                    *args], cwd=str(cwd), check=True, capture_output=True)


def _bump(src, name, old, new):
    md = src / "skills" / name / "SKILL.md"
    md.write_text(md.read_text(encoding="utf-8")
                  .replace("version: %s" % old, "version: %s" % new),
                  encoding="utf-8")
    _git(src, "commit", "-qam", "bump %s" % name)


def _said(r) -> str:
    return " ".join((r.out + r.err).split())


def _truncate_lock() -> None:
    p = paths.lockfile_path()
    p.write_bytes(p.read_bytes()[:-3])


def _installed_version(name: str) -> str:
    md = paths.store_dir() / name / "SKILL.md"
    return next(line.split(":", 1)[1].strip()
                for line in md.read_text(encoding="utf-8").splitlines()
                if line.startswith("version:"))


@pytest.fixture()
def src(boost, fixture_tap_src, tmp_path):
    """A tap this test may move upstream, with brainstorming installed."""
    copy = tmp_path / "entry-tap"
    shutil.copytree(fixture_tap_src, copy)
    boost("tap", copy)
    boost("install", "brainstorming")
    return copy


# ── (a) a lock boost cannot read ─────────────────────────────────────────


class TestUnreadableLock:
    def test_outdated_exit_code_refuses_instead_of_up_to_date(self, boost,
                                                              src):
        _bump(src, "brainstorming", "1.4.0", "1.5.0")
        boost("update", "--taps-only")
        assert boost("outdated", "--exit-code", expect=1).out.count(
            "brainstorming") == 1                       # the healthy answer
        _truncate_lock()
        r = boost("outdated", "--exit-code", expect=1)
        assert "up to date" not in _said(r)
        assert r.out == ""
        assert ("Error: lock file is corrupt — boost cannot tell what is "
                "installed") in _said(r)
        assert "hint: %s" % lockfile.remedy(lockfile.check()) in _said(r)
        # Without --exit-code it is still a failure, not a report.
        r = boost("outdated", expect=1)
        assert "up to date" not in _said(r)

    def test_outdated_json_gets_the_error_envelope(self, boost, src):
        _truncate_lock()
        r = boost("outdated", "--json", "--exit-code", expect=1)
        assert json.loads(r.out) == {
            "error": "lock file is corrupt — boost cannot tell what is "
                     "installed",
            "hint": lockfile.remedy(lockfile.check())}

    def test_a_newer_lock_names_the_upgrade(self, boost, src):
        p = paths.lockfile_path()
        lock = json.loads(p.read_text(encoding="utf-8"))
        lock["version"] = lockfile.SCHEMA_VERSION + 1
        p.write_text(json.dumps(lock), encoding="utf-8")
        r = boost("outdated", "--json", expect=1)
        assert json.loads(r.out)["hint"] == lockfile.UPGRADE
        r = boost("update", "-y", expect=1)
        assert "up to date" not in _said(r)
        assert lockfile.UPGRADE in _said(r)

    def test_update_refuses_before_any_tap_moves(self, boost, src):
        # Decided: the lock is checked before the pull. A refused run changes
        # nothing, so the remedy and one re-run are the whole fix.
        tap = registry.get("entry-tap")
        before = gitutil.head_commit(tap.path)
        _bump(src, "brainstorming", "1.4.0", "1.5.0")
        _truncate_lock()
        r = boost("update", "-y", expect=1)
        assert "up to date" not in _said(r)
        assert ("Error: lock file is corrupt — boost cannot tell what is "
                "installed") in _said(r)
        assert gitutil.head_commit(tap.path) == before
        assert _installed_version("brainstorming") == "1.4.0"
        # A named tap reaches the item phase too, so it is refused the same.
        boost("update", "entry-tap", expect=1)
        assert gitutil.head_commit(tap.path) == before

    def test_update_taps_only_still_refreshes_over_a_corrupt_lock(self, boost,
                                                                  src):
        # It never reads or writes the lock, so it is not refused.
        tap = registry.get("entry-tap")
        before = gitutil.head_commit(tap.path)
        _bump(src, "brainstorming", "1.4.0", "1.5.0")
        _truncate_lock()
        r = boost("update", "--taps-only")
        assert "entry-tap: %s → " % before[:7] in r.out
        assert gitutil.head_commit(tap.path) != before

    def test_a_fresh_home_is_unchanged(self, boost, sandbox):
        assert not paths.lockfile_path().exists()
        r = boost("outdated", "--exit-code")
        assert "✓ everything up to date" in r.out
        assert json.loads(boost("outdated", "--json", "--exit-code").out) == []
        r = boost("update")
        assert "○ no taps configured" in r.out
        assert "→ add the recommended registries with `boost quickstart`" \
            in r.out


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    """A project directory that looks like a git repo, cd'd into."""
    d = tmp_path / "entry-repo"
    (d / ".git").mkdir(parents=True)
    monkeypatch.chdir(d)
    return d.resolve()


@pytest.fixture()
def local_src(boost, fixture_tap_src, tmp_path, repo):
    """brainstorming installed `--local` into ``repo`` and nothing in the
    user lock — a CI runner's fresh HOME in a repo that commits its skills."""
    copy = tmp_path / "entry-ptap"
    shutil.copytree(fixture_tap_src, copy)
    boost("tap", copy)
    boost("install", "--local", "brainstorming")
    paths.lockfile_path().unlink(missing_ok=True)
    return copy


def _conflict_project_lock(repo) -> str:
    """Leave merge-conflict markers in the repo's lock; returns check()'s
    answer for it."""
    p = projectlock.lock_path(repo)
    text = p.read_text(encoding="utf-8")
    p.write_text("<<<<<<< HEAD\n%s=======\n%s>>>>>>> theirs\n" % (text, text),
                 encoding="utf-8")
    err = projectlock.check(repo)
    assert err is not None
    return err


class TestUnreadableProjectLock:
    def test_outdated_exit_code_refuses(self, boost, local_src, repo):
        _bump(local_src, "brainstorming", "1.4.0", "1.5.0")
        boost("update", "--taps-only")
        assert "brainstorming (project)" in boost(
            "outdated", "--exit-code", expect=1).out     # the healthy answer
        err = _conflict_project_lock(repo)
        r = boost("outdated", "--exit-code", expect=1)
        assert "up to date" not in _said(r)
        assert r.out == ""
        assert ("Error: project lock is corrupt — boost cannot tell what is "
                "installed") in _said(r)
        assert "hint: %s" % projectlock.remedy(repo, err) in _said(r)
        assert "up to date" not in _said(boost("outdated", expect=1))

    def test_outdated_json_gets_the_error_envelope(self, boost, local_src,
                                                   repo):
        err = _conflict_project_lock(repo)
        r = boost("outdated", "--json", "--exit-code", expect=1)
        assert json.loads(r.out) == {
            "error": "project lock is corrupt — boost cannot tell what is "
                     "installed (%s)" % err,
            "hint": projectlock.remedy(repo, err)}

    def test_update_refuses_before_any_tap_moves(self, boost, local_src,
                                                 repo):
        tap = registry.get("entry-ptap")
        before = gitutil.head_commit(tap.path)
        md = integrity.project_skill_dir(
            projectlock.get_skill(repo, "brainstorming"), repo) / "SKILL.md"
        _bump(local_src, "brainstorming", "1.4.0", "1.5.0")
        _conflict_project_lock(repo)
        r = boost("update", "-y", expect=1)
        assert "up to date" not in _said(r)
        assert ("Error: project lock is corrupt — boost cannot tell what is "
                "installed") in _said(r)
        assert gitutil.head_commit(tap.path) == before
        assert "version: 1.4.0" in md.read_text(encoding="utf-8")

    def test_update_taps_only_still_refreshes(self, boost, local_src, repo):
        tap = registry.get("entry-ptap")
        before = gitutil.head_commit(tap.path)
        _bump(local_src, "brainstorming", "1.4.0", "1.5.0")
        _conflict_project_lock(repo)
        boost("update", "--taps-only")
        assert gitutil.head_commit(tap.path) != before


# ── (b) a config.json boost cannot read ──────────────────────────────────


@pytest.fixture()
def broken_config(boost, src):
    """config.json cut short over one tap clone; returns its re-add line."""
    p = paths.config_path()
    p.write_bytes(p.read_bytes()[:40])
    return "re-add it with `boost tap %s`" % util.shell_arg(str(src))


class TestCorruptConfig:
    def test_update_names_the_clone_and_exits_1(self, boost, broken_config):
        r = boost("update", expect=1)
        assert broken_config in _said(r)
        assert "boost is running on defaults, so the 1 tap clone on disk " \
            "is not listed" in _said(r)
        assert "start with `boost quickstart`" not in _said(r)
        assert config.setup_hint() not in _said(r)

    def test_taps_names_the_clone(self, boost, broken_config):
        r = boost("taps")
        assert broken_config in _said(r)
        assert "start with `boost quickstart`" not in _said(r)
        assert config.setup_hint() not in _said(r)

    def test_search_names_the_clone(self, boost, broken_config):
        r = boost("search", "pdf", expect=1)
        assert "Error: no taps configured — nothing to search" in _said(r)
        assert broken_config in _said(r)
        assert "start with `boost quickstart`" not in _said(r)
        assert config.setup_hint() not in _said(r)

    def test_install_names_the_clone(self, boost, broken_config):
        r = boost("install", "tdd-workflow", expect=1)
        assert broken_config in _said(r)
        assert "start with `boost quickstart`" not in _said(r)
        assert config.setup_hint() not in _said(r)

    @pytest.mark.parametrize("argv", [("reindex",), ("reindex", "--fetch-index"),
                                      ("chat", "hello")])
    def test_the_other_no_taps_refusals_name_it_too(self, boost,
                                                    broken_config, argv):
        r = boost(*argv, expect=1)
        assert "no taps configured" in _said(r)
        assert broken_config in _said(r)

    @pytest.mark.parametrize("argv, refusal", [
        (("update", "--shards"),
         "Error: no taps configured — nothing to refresh"),
        (("reindex", "--fetch-shards"),
         "Error: no taps configured — nothing to fetch"),
        (("recommend",), "Error: no skills in any tap to recommend from"),
        (("browse",), "Error: no skills available to browse"),
    ])
    def test_the_shard_and_catalogue_refusals_name_it_too(
            self, boost, broken_config, argv, refusal):
        r = boost(*argv, expect=1)
        assert refusal in _said(r)
        assert broken_config in _said(r)
        assert "`boost quickstart` taps the" not in _said(r)
        assert config.setup_hint() not in _said(r)

    def test_trending_names_the_clone(self, boost, fixture_tap_src,
                                      tmp_path):
        # Its empty state is reached only with no install journalled.
        copy = tmp_path / "entry-tap"
        shutil.copytree(fixture_tap_src, copy)
        boost("tap", copy)
        p = paths.config_path()
        p.write_bytes(p.read_bytes()[:40])
        r = boost("trending")
        assert "no curated skills available" in _said(r)
        assert ("re-add it with `boost tap %s`" % util.shell_arg(str(copy))
                in _said(r))
        assert config.setup_hint() not in _said(r)

    def test_the_warning_says_any_write_moves_it_aside(self, boost,
                                                       broken_config):
        r = boost("taps")
        assert ("the next write (`boost tap`, `boost quickstart`, `boost "
                "config set`) will move it aside") in _said(r)
        assert "`config set`/`config unset`" not in _said(r)

    def test_doctor_says_the_same_sentence(self, boost, broken_config):
        sentence = registry.config_problem(config.check())
        assert broken_config in sentence
        assert sentence in _said(boost("doctor", expect=1))
        assert sentence in _said(boost("update", expect=1))


class TestHealthyEmptyStatesUnchanged:
    """A fresh HOME keeps each command's own setup advice, word for word."""

    @pytest.mark.parametrize("argv, rc, hint", [
        (("update", "--shards"), 1, "`boost quickstart` taps the starters "
         "and loads their vectors in one pass"),
        (("reindex", "--fetch-shards"), 1, "`boost quickstart` taps the "
         "defaults and fetches their vectors in one pass"),
        (("recommend",), 1, None),
        (("browse",), 1, None),
        (("trending",), 0, None),
    ])
    def test_the_setup_hint_is_unchanged(self, boost, sandbox, argv, rc,
                                         hint):
        r = boost(*argv, expect=rc)
        assert (hint or config.setup_hint()) in _said(r)
        assert "boost is running on defaults" not in _said(r)


# ── (c) an installed name where a tap goes ───────────────────────────────


class TestUpdateInstalledName:
    def test_an_installed_skill_is_named_with_reinstall(self, boost, src):
        _bump(src, "brainstorming", "1.4.0", "1.5.0")
        r = boost("update", "brainstorming", expect=1)
        assert "Error: brainstorming is an installed skill, not a tap" \
            in _said(r)
        assert ("hint: `boost reinstall brainstorming` upgrades it alone to "
                "what its tap holds now; `boost update` pulls every tap and "
                "upgrades everything") in _said(r)
        assert "no such tap" not in _said(r)

    def test_an_unknown_name_is_still_no_such_tap(self, boost, src):
        r = boost("update", "nonesuch", expect=1)
        assert "Error: no such tap: nonesuch" in _said(r)

    def test_a_tap_name_still_updates_the_tap(self, boost, src):
        r = boost("update", "entry-tap")
        assert "entry-tap: already up to date" in r.out


# ── (d) outdated reads only the taps installed items came from ───────────


class TestOutdatedReadsOnlyInstalledTaps:
    def test_an_unrelated_stale_tap_is_not_rescanned(self, boost, src,
                                                     fixture_tap_src,
                                                     tmp_path):
        other = tmp_path / "unrelated-tap"
        shutil.copytree(fixture_tap_src, other)
        boost("tap", other)
        tap = registry.get("unrelated-tap")
        data = json.loads(tap.cache_file.read_text(encoding="utf-8"))
        data["format"] = catalog.CACHE_FORMAT - 1
        tap.cache_file.write_text(json.dumps(data), encoding="utf-8")
        _bump(src, "brainstorming", "1.4.0", "1.5.0")
        boost("update", "--taps-only")
        data["format"] = catalog.CACHE_FORMAT - 1
        tap.cache_file.write_text(json.dumps(data), encoding="utf-8")
        r = boost("outdated")
        assert catalog.RESCAN_NOTICE not in _said(r)
        assert json.loads(tap.cache_file.read_text(
            encoding="utf-8"))["format"] == catalog.CACHE_FORMAT - 1
        assert "brainstorming" in r.out and "1.5.0" in r.out
