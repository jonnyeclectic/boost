# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`sync` and `heal` keep the lock row of a skill whose tap has no clone.

With a skill's store dir and its tap's clone both gone, and the re-clone
failing (offline, say), `heal --dry-run` promised "would reinstall", and the
run dropped the row with "store dir missing, source gone" -- `sync` too, and
with exit 0. Once the network was back, `update` re-cloned the tap and `heal`
said "nothing to heal": the skill was gone for good. A tap still configured
says nothing about the source, which sits in a clone boost has not got, so
the row stays and the line names the remedy. A row still drops when its tap
is no longer configured, or when a clone that is there lacks the file.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from boost_cli.core import catalog, lockfile, paths, registry, store

REMEDY = "run `boost update`, then `boost heal`"
KEPT = " — %s (its lock row is kept)" % REMEDY
NO_CLONE = ("brainstorming not restored: tap fixture-tap is not cloned"
            + KEPT)


@pytest.fixture()
def src(sandbox, fixture_tap_src, tmp_path):
    """A copy of the fixture repo: the session one is shared, read-only."""
    dest = tmp_path / "up" / "fixture-tap"
    shutil.copytree(fixture_tap_src, dest, symlinks=True)
    return dest


@pytest.fixture()
def tap(src):
    t = registry.add(str(src))
    catalog.rebuild_tap(t)
    return t


@pytest.fixture()
def missing(tap):
    """brainstorming installed, then its store dir deleted by hand."""
    store.install(catalog.resolve_one("brainstorming"))
    shutil.rmtree(paths.store_dir() / "brainstorming")
    return lockfile.get_skill("brainstorming")


def _offline(tap, src):
    """The clone deleted and its upstream unreachable; returns the restorer."""
    shutil.rmtree(tap.path)
    away = src.with_name("away")
    src.rename(away)
    return lambda: away.rename(src)


def _not_restored(applied):
    return [a for a in applied if a.startswith("brainstorming not restored")]


class TestCloneFails:
    def test_preview_promises_the_reinstall_and_the_run_keeps_the_row(
            self, missing, tap, src):
        _offline(tap, src)
        plan = store.sync_plan()

        assert store.sync_preview(plan) == [
            "would reinstall brainstorming from fixture-tap"]
        applied = store.sync_apply(plan)

        [line] = _not_restored(applied)
        assert line.startswith("brainstorming not restored: git clone failed")
        assert line.endswith(KEPT)
        assert store.is_unrepaired(line)
        assert not any(a.startswith("dropped") for a in applied)
        assert lockfile.get_skill("brainstorming") == missing
        assert not tap.is_cloned

    def test_once_the_upstream_answers_the_next_run_restores_it(
            self, missing, tap, src):
        back = _offline(tap, src)
        store.sync_apply(store.sync_plan())
        back()

        applied = store.sync_apply(store.sync_plan())

        assert "reinstalled missing brainstorming from fixture-tap" in applied
        assert (paths.store_dir() / "brainstorming" / "SKILL.md").is_file()

    def test_rules_and_workflows_keep_their_rows_too(self, tap, src):
        (tap.path / "rules").mkdir()
        (tap.path / "rules" / "team.mdc").write_text(
            "---\nname: Team Conventions\n---\n\nWrite tests first.\n",
            encoding="utf-8")
        (tap.path / "commands").mkdir()
        (tap.path / "commands" / "ship-it.md").write_text(
            "---\nname: ship-it\ndescription: release helper\n---\n\n"
            "Run the release.\n", encoding="utf-8")
        catalog.rebuild_tap(tap)
        store.install(catalog.resolve_one("team-conventions"))
        store.install(catalog.resolve_one("ship-it"))
        (paths.home() / ".cursor" / "rules" / "team-conventions.mdc").unlink()
        (paths.home() / ".claude" / "commands" / "ship-it.md").unlink()
        _offline(tap, src)

        applied = store.sync_apply(store.sync_plan())

        said = [a for a in applied if "not re-materialized" in a]
        assert len(said) == 2 and all(store.is_unrepaired(a) for a in said)
        assert lockfile.get_rule("team-conventions") is not None
        assert lockfile.get_workflow("ship-it") is not None


class TestCloneAndCatalogGone:
    def test_both_tenses_keep_the_row(self, missing, tap):
        # No clone and no catalogue: nothing to plan a reinstall from, and
        # nothing that says the source has gone either.
        shutil.rmtree(tap.path)
        tap.cache_file.unlink()
        plan = store.sync_plan()

        assert store.sync_preview(plan) == [NO_CLONE]
        applied = store.sync_apply(plan)

        assert NO_CLONE in applied
        assert store.is_unrepaired(NO_CLONE)
        assert not any(a.startswith("dropped") for a in applied)
        assert lockfile.get_skill("brainstorming") == missing


class TestStillDropsOrRestores:
    def test_a_reachable_upstream_is_cloned_and_reinstalled(self, missing, tap):
        shutil.rmtree(tap.path)

        applied = store.sync_apply(store.sync_plan())

        assert "reinstalled missing brainstorming from fixture-tap" in applied
        assert tap.is_cloned
        assert (paths.store_dir() / "brainstorming" / "SKILL.md").is_file()

    def test_a_clone_made_without_the_skill_drops_it(self, missing, tap, src):
        # The re-clone lands, and the skill is not in it: that clone is the
        # evidence the source has gone.
        shutil.rmtree(tap.path)
        git = ["git", "-C", str(src), "-c", "user.name=t",
               "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
        subprocess.run([*git, "rm", "-rq", "skills/brainstorming"], check=True)
        subprocess.run([*git, "commit", "-qm", "drop it"], check=True)
        plan = store.sync_plan()

        applied = store.sync_apply(plan)

        assert ("dropped brainstorming from lock (store dir missing, source "
                "gone)") in applied
        assert _not_restored(applied) == []
        assert lockfile.get_skill("brainstorming") is None

    def test_an_unconfigured_tap_drops_in_both_tenses(self, missing, tap):
        registry.remove(tap.name)
        plan = store.sync_plan()

        assert store.sync_preview(plan) == [
            "would drop brainstorming from the lock (store dir missing, "
            "source gone)"]
        assert ("dropped brainstorming from lock (store dir missing, source "
                "gone)") in store.sync_apply(plan)
        assert lockfile.get_skill("brainstorming") is None


class TestTapUncloned:
    def test_each_shape(self, tap):
        assert not store._tap_uncloned(tap.name)
        assert not store._tap_uncloned("no-such-tap")
        shutil.rmtree(tap.path)
        assert store._tap_uncloned(tap.name)


class TestCommandsExitOverAKeptRow:
    def test_heal_dry_run_and_run_agree_and_exit_1(
            self, boost, missing, tap, src):
        back = _offline(tap, src)

        r = boost("heal", "--dry-run", expect=1)
        assert "would reinstall brainstorming from fixture-tap" in r.out
        r = boost("heal", expect=1)
        said = " ".join((r.out + r.err).split())
        assert "brainstorming not restored: git clone failed" in said
        assert KEPT in said
        assert "source gone" not in said
        assert lockfile.get_skill("brainstorming") == missing

        back()
        boost("update", expect=None)
        r = boost("heal", expect=0)
        assert "reinstalled missing brainstorming from fixture-tap" in r.out

    def test_sync_exits_1_and_json_names_the_line(
            self, boost, missing, tap, src):
        _offline(tap, src)

        r = boost("sync", "--json", expect=1)

        data = json.loads(r.out)
        [line] = data["unrepaired"]
        assert line.startswith("brainstorming not restored: git clone failed")
        assert line.endswith(KEPT)
        assert lockfile.get_skill("brainstorming") == missing

    def test_sync_prints_it_as_a_warning(self, boost, missing, tap, src):
        _offline(tap, src)
        r = boost("sync", expect=1)
        assert KEPT in " ".join((r.out + r.err).split())
