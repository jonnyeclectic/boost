# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""The core answers `boost outdated` and `boost update` give before any work.

Four ways the entry of those two commands answered wrongly, measured on a
fixture HOME:

- a corrupt lock reads as an empty one, so `outdated --exit-code` printed
  "everything up to date" at exit 0 (`--json`: ``[]``), and `update -y` did
  too while the installed skill stayed at its old version;
- a corrupt config.json reads as no taps, so `update`, `taps`, `search` and
  `install` sent the user to `boost quickstart`, whose write moves the file
  aside — only `doctor` named the clones and the `boost tap` lines that
  re-add them;
- `boost update brainstorming`, with brainstorming installed, answered "no
  such tap" and pointed at `boost taps`;
- `boost outdated` read every tap's catalogue, so after an upgrade that bumps
  `CACHE_FORMAT` it rescanned taps nothing installed came from.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from boost_cli.core import (
    catalog,
    config,
    integrity,
    jsonstate,
    lockfile,
    paths,
    projectlock,
    registry,
    util,
)
from boost_cli.errors import BoostError

# ── lockfile.require_readable ────────────────────────────────────────────


def _write_lock(text: str) -> None:
    paths.ensure_dirs()
    paths.lockfile_path().write_text(text, encoding="utf-8")


class TestRequireReadable:
    def test_a_missing_lock_is_a_fresh_install(self, sandbox):
        assert not paths.lockfile_path().exists()
        assert lockfile.require_readable() is None

    def test_a_current_lock_passes(self, sandbox):
        _write_lock(json.dumps({"version": lockfile.SCHEMA_VERSION,
                                "skills": {}}))
        assert lockfile.require_readable() is None

    def test_an_older_lock_passes(self, sandbox):
        # No schema version is the oldest format; it migrates on the next write.
        _write_lock(json.dumps({"skills": {}}))
        assert lockfile.check().problem == "older"
        assert lockfile.require_readable() is None

    def test_bad_json_is_refused_with_the_remedy(self, sandbox):
        _write_lock('{"skills": {"a": {}}, TRAILING')
        with pytest.raises(BoostError) as ei:
            lockfile.require_readable()
        assert ei.value.message == ("lock file is corrupt — boost cannot "
                                    "tell what is installed")
        assert ei.value.hint == ("rebuild it from the store with "
                                 "`boost sync --rebuild-lock`")
        assert ei.value.wrap is True

    def test_a_bad_shape_is_refused(self, sandbox):
        _write_lock(json.dumps({"version": lockfile.SCHEMA_VERSION,
                                "skills": []}))
        with pytest.raises(BoostError) as ei:
            lockfile.require_readable()
        assert ei.value.message.startswith("lock file is corrupt")

    def test_with_history_the_remedy_is_replay(self, sandbox, monkeypatch):
        _write_lock("not json")
        monkeypatch.setattr(lockfile, "has_history", lambda: True)
        with pytest.raises(BoostError) as ei:
            lockfile.require_readable()
        assert ei.value.hint == "restore it with `boost replay`"

    def test_a_newer_lock_is_refused_with_the_upgrade(self, sandbox):
        _write_lock(json.dumps({"version": lockfile.SCHEMA_VERSION + 1,
                                "skills": {}}))
        with pytest.raises(BoostError) as ei:
            lockfile.require_readable()
        assert ei.value.message == (
            "lock file is schema v%d, newer than this boost's v%d — boost "
            "cannot tell what is installed"
            % (lockfile.SCHEMA_VERSION + 1, lockfile.SCHEMA_VERSION))
        assert ei.value.hint == lockfile.UPGRADE

    def test_an_unreadable_lock_is_refused(self, sandbox):
        # A directory on the name: the read itself fails, bytes unseen.
        paths.ensure_dirs()
        paths.lockfile_path().mkdir()
        with pytest.raises(BoostError) as ei:
            lockfile.require_readable()
        assert ei.value.message.startswith("lock file cannot be read (")
        assert ei.value.hint == lockfile.remedy(lockfile.check())

    def test_it_writes_no_backup(self, sandbox):
        # A read-only guard: refuse_corrupt's backup is a write's business.
        _write_lock("not json")
        with pytest.raises(BoostError):
            lockfile.require_readable()
        assert lockfile.corrupt_backups() == []


# ── integrity.require_readable_locks ─────────────────────────────────────


@pytest.fixture()
def proj(sandbox, tmp_path, monkeypatch):
    """A project directory that looks like a git repo, cd'd into."""
    d = tmp_path / "rl-repo"
    (d / ".git").mkdir(parents=True)
    monkeypatch.chdir(d)
    return d.resolve()


def _write_project_lock(base: Path, text: str) -> None:
    p = projectlock.lock_path(base)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


_HEALTHY_PROJECT = json.dumps({"version": projectlock.SCHEMA_VERSION,
                               "skills": {}})


class TestRequireReadableLocks:
    """Both locks `outdated` and `update` walk: a CI runner has no user lock,
    and a merge conflict in the repo's committed one read as nothing
    installed, which `outdated --exit-code` answered at exit 0."""

    def test_no_locks_pass(self, proj):
        assert integrity.require_readable_locks() is None

    def test_healthy_locks_pass(self, proj):
        _write_lock(json.dumps({"version": lockfile.SCHEMA_VERSION,
                                "skills": {}}))
        _write_project_lock(proj, _HEALTHY_PROJECT)
        assert integrity.require_readable_locks() is None

    def test_a_corrupt_project_lock_is_refused(self, proj):
        _write_project_lock(proj, "<<<<<<< HEAD\n{}\n")
        err = projectlock.check(proj)
        assert err is not None
        assert not isinstance(err, jsonstate.Unreadable)
        with pytest.raises(BoostError) as ei:
            integrity.require_readable_locks()
        assert ei.value.message == ("project lock is corrupt — boost cannot "
                                    "tell what is installed (%s)" % err)
        assert ei.value.hint == projectlock.recover_hint(proj)
        assert ei.value.wrap is True

    def test_an_unreadable_project_lock_names_the_read(self, sandbox,
                                                       monkeypatch):
        # A directory on the name: the read itself fails, bytes unseen. The
        # repo sits under HOME so the path is shown the way doctor shows it.
        repo = Path(paths.home()) / "rl-repo"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        projectlock.lock_path(repo).mkdir(parents=True)
        err = projectlock.check(repo)
        assert isinstance(err, jsonstate.Unreadable)
        with pytest.raises(BoostError) as ei:
            integrity.require_readable_locks()
        assert ei.value.message == (
            "project lock ~/rl-repo/.boost/skill-lock.json cannot be read "
            "(%s) — boost cannot tell what is installed" % err.reason)
        assert ei.value.hint == jsonstate.read_remedy(err, paths.tilde)
        assert ei.value.wrap is True

    def test_a_corrupt_user_lock_is_refused_with_a_healthy_project_one(
            self, proj):
        _write_lock("not json")
        _write_project_lock(proj, _HEALTHY_PROJECT)
        with pytest.raises(BoostError) as ei:
            integrity.require_readable_locks()
        assert ei.value.message == ("lock file is corrupt — boost cannot "
                                    "tell what is installed")

    def test_the_user_lock_is_named_first(self, proj):
        _write_lock("not json")
        _write_project_lock(proj, "not json")
        with pytest.raises(BoostError) as ei:
            integrity.require_readable_locks()
        assert ei.value.message.startswith("lock file is corrupt")

    def test_with_no_project_only_the_user_lock_is_asked(self, sandbox,
                                                         monkeypatch):
        # Standing in $HOME there is no project, so a lock-shaped file there
        # is not one of the locks `outdated` reads.
        home = Path(paths.home())
        monkeypatch.chdir(home)
        _write_project_lock(home, "not json")
        assert integrity.require_readable_locks() is None


# ── registry.NoSuchTap ───────────────────────────────────────────────────


def _rows(*names: str) -> None:
    config.mutate(lambda cfg: cfg.__setitem__(
        "taps", [{"name": n, "url": "https://example.com/%s" % n}
                 for n in names]))


class TestNoSuchTap:
    def test_a_miss_is_no_such_tap(self, sandbox):
        _rows("acme/skills")
        with pytest.raises(registry.NoSuchTap) as ei:
            registry.get("brainstorming")
        assert ei.value.message == "no such tap: brainstorming"
        assert ei.value.hint == "list taps with `boost taps`"
        assert isinstance(ei.value, BoostError)

    def test_an_ambiguous_name_is_not_a_miss(self, sandbox):
        _rows("acme/skills", "other/skills")
        with pytest.raises(BoostError) as ei:
            registry.get("skills")
        assert not isinstance(ei.value, registry.NoSuchTap)
        assert "ambiguous" in ei.value.message


# ── registry.config_problem / empty_state_hint ───────────────────────────


def _clone(src: Path, name: str, tmp_path: Path) -> Path:
    dest = tmp_path / name
    shutil.copytree(src, dest)
    return dest


@pytest.fixture()
def corrupt_config(sandbox):
    """config.json cut short: the read falls back to DEFAULTS, no taps."""
    def corrupt():
        paths.ensure_dirs()
        paths.config_path().write_text('{"taps": [', encoding="utf-8")
        err = config.check()
        assert err is not None and not isinstance(err, jsonstate.Unreadable)
        return err
    return corrupt


class TestConfigProblem:
    def test_corrupt_with_clones_names_each_re_add_line(
            self, boost, fixture_tap_src, tmp_path, corrupt_config):
        one = _clone(fixture_tap_src, "cp-one", tmp_path)
        two = _clone(fixture_tap_src, "cp-two", tmp_path)
        boost("tap", one)
        boost("tap", two)
        err = corrupt_config()
        assert registry.config_problem(err) == (
            "%s — boost is running on defaults, so the 2 tap clones on disk "
            "are not listed. Repair the file, or re-add them with `boost tap "
            "%s`, `boost tap %s`; the next write moves the bad file to "
            "config.json.corrupt" % (err, util.shell_arg(str(one)),
                                     util.shell_arg(str(two))))

    def test_corrupt_with_one_clone_is_singular(
            self, boost, fixture_tap_src, tmp_path, corrupt_config):
        one = _clone(fixture_tap_src, "cp-single", tmp_path)
        boost("tap", one)
        err = corrupt_config()
        assert registry.config_problem(err) == (
            "%s — boost is running on defaults, so the 1 tap clone on disk "
            "is not listed. Repair the file, or re-add it with `boost tap "
            "%s`; the next write moves the bad file to config.json.corrupt"
            % (err, util.shell_arg(str(one))))

    def test_corrupt_without_clones_says_re_add_your_taps(
            self, corrupt_config):
        err = corrupt_config()
        assert registry.config_problem(err) == (
            "%s — boost is running on defaults, so no taps or settings are "
            "read. Repair the file, or re-add your taps; the next write "
            "moves the bad file to config.json.corrupt" % err)

    def test_unreadable_names_the_permission_not_a_re_add(self, sandbox):
        # `save` refuses over an unreadable file, so `boost tap` would fail.
        paths.ensure_dirs()
        paths.config_path().mkdir()
        err = config.check()
        assert isinstance(err, jsonstate.Unreadable)
        assert registry.config_problem(err) == (
            "%s — boost is running on defaults, so no taps or settings are "
            "read; %s. boost will not write config.json until it can read it"
            % (err, jsonstate.read_remedy(err, paths.tilde)))


class TestCorruptWarning:
    def test_it_says_any_write_moves_the_file_aside(self, corrupt_config,
                                                    capsys):
        # `boost tap` and `boost quickstart` move it aside too, not only
        # `config set`/`config unset` as the line used to say.
        err = corrupt_config()
        config.load()
        assert capsys.readouterr().err.strip() == (
            "! %s — reading as empty for this command; the file on disk is "
            "left untouched, but the next write (`boost tap`, `boost "
            "quickstart`, `boost config set`) will move it aside to "
            "'<name>.corrupt' before writing a fresh one" % err)


class TestEmptyStateHint:
    def test_a_healthy_empty_config_names_quickstart_and_runs_no_git(
            self, sandbox, monkeypatch):
        def no_git():
            raise AssertionError("a healthy empty state ran git")
        monkeypatch.setattr(registry, "unlisted_clones", no_git)
        assert registry.empty_state_hint() == config.setup_hint()
        assert registry.empty_state_hint("start somewhere") == "start somewhere"

    def test_a_corrupt_config_gets_doctors_sentence(
            self, boost, fixture_tap_src, tmp_path, corrupt_config):
        one = _clone(fixture_tap_src, "esh-one", tmp_path)
        boost("tap", one)
        err = corrupt_config()
        want = registry.config_problem(err)
        assert "`boost tap %s`" % util.shell_arg(str(one)) in want
        assert registry.empty_state_hint() == want
        assert registry.empty_state_hint("start somewhere") == want

    def test_catalog_hints_follow_it(self, boost, fixture_tap_src, tmp_path,
                                     corrupt_config):
        one = _clone(fixture_tap_src, "esh-cat", tmp_path)
        boost("tap", one)
        err = corrupt_config()
        want = registry.config_problem(err)
        assert catalog.search_hint("x") == want
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("tdd-workflow")
        assert ei.value.hint == want

    def test_catalog_hints_unchanged_when_healthy(self, sandbox):
        assert catalog.search_hint("x") == catalog.NO_TAPS_HINT
        with pytest.raises(BoostError) as ei:
            catalog.resolve_one("tdd-workflow")
        assert ei.value.hint == catalog.NO_TAPS_HINT


# ── integrity.installed_not_tap ──────────────────────────────────────────


class TestInstalledNotTap:
    def test_not_installed_is_none(self, sandbox):
        assert integrity.installed_not_tap("nope") is None

    def test_a_user_skill_is_named_with_reinstall(self, sandbox):
        lockfile.set_skill("brainstorming", {"tap": "fx", "version": "1.4.0"})
        err = integrity.installed_not_tap("brainstorming")
        assert isinstance(err, BoostError)
        assert err.message == "brainstorming is an installed skill, not a tap"
        assert err.hint == (
            "`boost reinstall brainstorming` upgrades it alone to what its "
            "tap holds now; `boost update` pulls every tap and upgrades "
            "everything")

    def test_a_rule_and_a_workflow_are_named_by_kind(self, sandbox):
        lockfile.set_rule("house", {"kind": "rule", "tap": "fx"})
        lockfile.set_workflow("ship", {"kind": "workflow", "tap": "fx"})
        assert integrity.installed_not_tap("house").message == (
            "house is an installed rule, not a tap")
        assert integrity.installed_not_tap("ship").message == (
            "ship is an installed workflow, not a tap")

    def test_a_qualified_name_hints_the_bare_one(self, sandbox):
        lockfile.set_skill("brainstorming", {"tap": "fx", "version": "1"})
        err = integrity.installed_not_tap("fx:brainstorming")
        assert err.message == ("fx:brainstorming is an installed skill, not "
                               "a tap")
        assert err.hint.startswith("`boost reinstall brainstorming` ")

    def test_a_project_skill_hints_local(self, sandbox):
        projectlock.set_skill(Path.cwd(), "p1", {"tap": "fx", "version": "2"})
        err = integrity.installed_not_tap("p1")
        assert err.message == "p1 is an installed skill, not a tap"
        assert err.hint.startswith("`boost reinstall p1 --local` upgrades")

    def test_an_odd_name_is_quoted(self, sandbox):
        lockfile.set_skill("a b", {"tap": "fx", "version": "1"})
        # The platform's own quoting: single quotes on POSIX, double on
        # Windows, where a single-quoted name is not an argument cmd.exe
        # reads as one.
        quoted = util.shell_arg("a b")
        assert quoted != "a b"
        assert integrity.installed_not_tap("a b").hint.startswith(
            "`boost reinstall %s` " % quoted)


# ── integrity.installed_tap_entries ──────────────────────────────────────


@pytest.fixture()
def loads(monkeypatch):
    """Configured taps a..f (and one called `local`); records each load_tap."""
    seen: list[str] = []
    names = ["local", "a", "b", "c", "d", "e", "f"]
    taps = [registry.Tap(name=n, url="https://example.com/" + n)
            for n in names]
    monkeypatch.setattr(registry, "list_taps", lambda: list(taps))

    def load(tap, rebuild=False):
        seen.append(tap.name)
        return [{"name": "x-" + tap.name, "tap": tap.name}]

    monkeypatch.setattr(catalog, "load_tap", load)
    return seen


class TestInstalledTapEntries:
    def test_nothing_installed_reads_no_tap_and_is_a_list(self, sandbox,
                                                          loads):
        got = integrity.installed_tap_entries()
        assert got == [] and isinstance(got, list)
        assert loads == []

    def test_only_the_taps_lock_rows_name_in_config_order(self, sandbox,
                                                          loads):
        lockfile.set_skill("s1", {"tap": "d", "version": "1"})
        lockfile.set_skill("s2", {"tap": "local", "version": "1"})
        lockfile.set_skill("s3", {"version": "1"})          # an older lock
        lockfile.set_skill("s4", {"tap": "nowhere", "version": "1"})
        lockfile.set_skill("s5", {"tap": None, "version": "1"})
        lockfile.set_rule("r1", {"kind": "rule", "tap": "b"})
        lockfile.set_workflow("w1", {"kind": "workflow", "tap": "c"})
        projectlock.set_skill(Path.cwd(), "p1", {"tap": "a", "version": "1"})
        got = integrity.installed_tap_entries()
        assert loads == ["a", "b", "c", "d"]
        assert [e["tap"] for e in got] == ["a", "b", "c", "d"]

    def test_a_tap_named_local_is_never_read(self, sandbox, loads):
        lockfile.set_skill("s1", {"tap": "local", "version": "1"})
        lockfile.set_rule("r1", {"kind": "rule", "tap": "local"})
        assert integrity.installed_tap_entries() == []
        assert loads == []

    @pytest.mark.parametrize(("configured", "locked"), [
        ("Acme/Skills", "acme/skills"), ("acme/skills", "Acme/Skills")])
    def test_a_tap_spelled_in_another_case_is_read(self, sandbox, monkeypatch,
                                                   configured, locked):
        # One cache file on APFS/NTFS: its rows may carry the lock's
        # spelling under a configured tap spelled the other way, so that tap
        # is read, and the exact filter downstream decides.
        seen: list[str] = []
        taps = [registry.Tap(name=n, url="u") for n in (configured, "zz")]
        monkeypatch.setattr(registry, "list_taps", lambda: list(taps))
        monkeypatch.setattr(catalog, "load_tap", lambda tap, rebuild=False: (
            seen.append(tap.name) or [{"name": "s1", "tap": locked}]))
        lockfile.set_skill("s1", {"tap": locked, "version": "1"})
        assert integrity.installed_tap_entries() == [
            {"name": "s1", "tap": locked}]
        assert seen == [configured]

    def test_only_unconfigured_taps_is_an_empty_list(self, sandbox, loads):
        lockfile.set_skill("s1", {"tap": "gone", "version": "1"})
        got = integrity.installed_tap_entries()
        assert got == [] and got is not None
        assert loads == []
