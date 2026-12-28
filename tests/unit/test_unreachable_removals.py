# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""A removal refuses a file it may not look at; it never reads it as gone.

With an agent's directory at mode 000, `boost quarantine` of a rule crashed
up to Python 3.13, where `Path.exists` raises there. From 3.14 it answers
False: boost said the rule was withheld, exited 0, and left its text live in
CLAUDE.md. Every case runs both ways, whichever Python runs the suite.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from boost_cli.core import (
    catalog,
    lockfile,
    paths,
    projectlock,
    registry,
    store,
    util,
)
from boost_cli.errors import BoostError

posix_modes = pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="chmod 000 does not stop root, and Windows ignores the mode")

RULE, WORKFLOW = "team-conventions", "ship-it"


@pytest.fixture(params=[False, True], ids=["raises", "answers-false"])
def either_python(request, monkeypatch):
    """The `Path` probes as they are here, and as Python 3.14 made them."""
    if request.param:
        for name, probe in (("exists", os.path.exists),
                            ("is_file", os.path.isfile),
                            ("is_dir", os.path.isdir)):
            monkeypatch.setattr(Path, name,
                                lambda self, _probe=probe, **_: _probe(self))
        monkeypatch.setattr(Path, "is_symlink", os.path.islink)


@pytest.fixture()
def tap(sandbox, fixture_tap_src):
    t = registry.add(str(fixture_tap_src))
    catalog.rebuild_tap(t)
    return t


@pytest.fixture()
def lock():
    made = []

    def make(d):
        made.append((d, d.stat().st_mode & 0o777))
        d.chmod(0)

    yield make
    for d, mode in made:
        if os.path.lexists(d):
            d.chmod(mode)


@pytest.fixture()
def refuse_stat(monkeypatch):
    """Make looking at one path a PermissionError, on any platform."""
    def make(target):
        real = Path.stat

        def stat(self, **kw):
            if self == target:
                raise PermissionError(13, "Permission denied", str(target))
            return real(self, **kw)
        monkeypatch.setattr(Path, "stat", stat)
    return make


FILES = {"rule": ("rules/%s.mdc" % RULE, "Always write tests first.\n"),
         "workflow": ("commands/%s.md" % WORKFLOW, "Run the release.\n")}


def _install(tap, kind, name):
    rel, body = FILES[kind]
    src = tap.path / rel
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text("---\ndescription: d\n---\n\n" + body, encoding="utf-8")
    store.install({"name": name, "kind": kind, "tap": tap.name,
                   "version": "1.0.0", "rel_dir": rel.split("/")[0],
                   "skill_md": rel, "description": "d", "curated": False,
                   "source": "x", "category": "test"})


def _entry(kind, name):
    return (lockfile.get_rule if kind == "rule"
            else lockfile.get_workflow)(name)


def _claude_files(kind, name):
    return [Path(m["path"]) for m in _entry(kind, name)["materializations"]
            if m.get("agent") == "claude-code"]


@pytest.mark.parametrize("kind,name", [("rule", RULE), ("workflow", WORKFLOW)])
class TestQuarantine:
    @posix_modes
    def test_a_locked_agent_dir_refuses_before_any_change(
            self, tap, lock, either_python, kind, name):
        _install(tap, kind, name)
        entry = _entry(kind, name)
        before = {m["path"]: Path(m["path"]).read_bytes()
                  for m in entry["materializations"]}
        d = paths.home() / ".claude"
        lock(d)
        with pytest.raises(BoostError) as ei:
            store.quarantine_materialized(kind, name, entry)
        d.chmod(0o755)
        assert ei.value.message == (
            "cannot quarantine %s: ~/.claude is not searchable" % name)
        assert ei.value.hint == "`chmod u+wx ~/.claude`, then quarantine again"
        assert not _entry(kind, name).get("quarantined")
        assert {p: Path(p).read_bytes() for p in before} == before

    def test_a_refused_look_is_never_already_gone(self, tap, refuse_stat, kind,
                                                  name):
        _install(tap, kind, name)
        f = _claude_files(kind, name)[0]
        before = f.read_bytes()
        refuse_stat(f)
        with pytest.raises(BoostError, match="^cannot quarantine %s: " % name):
            store.quarantine_materialized(kind, name, _entry(kind, name))
        assert not _entry(kind, name).get("quarantined")
        assert f.read_bytes() == before

    def test_a_file_already_gone_is_still_no_obstacle(self, tap, kind, name):
        _install(tap, kind, name)
        f = _claude_files(kind, name)[0]
        f.unlink()
        store.quarantine_materialized(kind, name, _entry(kind, name))
        assert _entry(kind, name)["quarantined"] is True

    @posix_modes
    def test_an_interrupted_one_is_not_called_done(
            self, tap, lock, boost, either_python, kind, name):
        """The stash is saved, the file is still live and out of reach: a
        re-run said "already quarantined" and exited 0, or crashed."""
        _install(tap, kind, name)
        f = _claude_files(kind, name)[0]
        live = f.read_bytes()
        store.quarantine_materialized(kind, name, _entry(kind, name))
        f.parent.mkdir(exist_ok=True)
        f.write_bytes(live)
        d = paths.home() / ".claude"
        lock(d)
        r = boost("quarantine", name, expect=1)
        assert "cannot quarantine %s: ~/.claude is not searchable" % name in r.err
        assert "already quarantined" not in r.out + r.err
        d.chmod(0o755)
        r = boost("quarantine", name)
        assert "finished an interrupted quarantine" in r.out
        assert "already quarantined" in boost("quarantine", name).out


@posix_modes
def test_a_context_file_linked_into_a_locked_dir_names_that_dir(
        tap, lock, either_python, tmp_path):
    real = paths.home() / "dotfiles" / "CLAUDE.md"
    real.parent.mkdir()
    real.write_text("notes\n", encoding="utf-8")
    link = paths.home() / ".claude" / "CLAUDE.md"
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(real)
    _install(tap, "rule", RULE)
    lock(real.parent)
    with pytest.raises(BoostError) as ei:
        store.quarantine_materialized("rule", RULE, lockfile.get_rule(RULE))
    assert ei.value.message == (
        "cannot quarantine %s: ~/dotfiles is not searchable" % RULE)
    assert not lockfile.get_rule(RULE).get("quarantined")


@posix_modes
class TestProjectUninstall:
    def test_a_locked_agent_dir_refuses_before_any_change(
            self, tap, lock, either_python, tmp_path):
        """From 3.14 every other copy went and the lock row with them, and the
        one in the locked directory stayed with nothing recording it."""
        repo = tmp_path / "repo"
        repo.mkdir()
        store.install(catalog.resolve_one("brainstorming"), scope="project",
                      base=repo)
        rows = projectlock.get_skill(repo, "brainstorming")["materializations"]
        copies = [repo / m["path"] for m in rows]
        assert len(copies) > 1
        d = repo / ".claude"
        lock(d)
        with pytest.raises(BoostError) as ei:
            store.uninstall_project("brainstorming", base=repo)
        d.chmod(0o755)
        assert ei.value.message == (
            "cannot uninstall brainstorming: %s is not searchable"
            % paths.tilde(d))
        assert all((c / "SKILL.md").is_file() for c in copies)
        assert projectlock.get_skill(repo, "brainstorming") is not None
        store.uninstall_project("brainstorming", base=repo)
        assert not any(c.exists() for c in copies)


class TestRemovePath:
    """Every delete goes through `util.remove_path`, whose False means "it was
    not there". From 3.14 it said that of a clone in a locked directory, and
    `boost untap` left the clone behind without a word."""

    @posix_modes
    def test_a_path_in_a_locked_dir_raises(self, tmp_path, lock,
                                           either_python):
        d = tmp_path / "held"
        (d / "clone").mkdir(parents=True)
        lock(d)
        with pytest.raises(PermissionError):
            util.remove_path(d / "clone")
        d.chmod(0o755)
        assert (d / "clone").is_dir()

    def test_a_path_under_a_file_is_not_there(self, tmp_path):
        (tmp_path / "f").write_text("x", encoding="utf-8")
        assert util.remove_path(tmp_path / "f" / "x") is False

    def test_a_name_no_file_can_have_is_not_there(self, tmp_path):
        assert util.remove_path(tmp_path / "a\0b") is False

    @posix_modes
    def test_untap_names_the_clone_it_left(self, tap, lock, boost,
                                           either_python):
        lock(paths.repos_dir())
        r = boost("untap", tap.name)
        assert ("! could not remove the clone for %s (Permission denied) — "
                "delete %s by hand" % (tap.name, paths.tilde(tap.path))
                in " ".join(r.err.split()))
