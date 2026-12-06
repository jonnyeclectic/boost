# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""A content digest that drifted with its file unchanged is still installed.

The digest is the parser's reading of a file. A parser fix (a
``CACHE_FORMAT`` bump) changes it for every file it reads differently, with
no byte of the file changing: the quoted-description fix changed 3,722 of
52,023 real descriptions. Re-running `boost install` on such an item went
from "already installed" (rc 0) to an error (rc 1) that only `boost
reinstall` cleared, while `boost outdated` called it up to date. The refusal
now asks what `outdated` asks whenever the digests are all that differ.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from boost_cli.core import catalog, gitutil, lockfile, paths, registry, store
from boost_cli.errors import AlreadyInstalled, BoostError

DRIFTED = "0" * 16
ITEMS = {
    "skill": ("skills/plain/SKILL.md", "plain"),
    "rule": ("rules/house.mdc", "house"),
    "workflow": ("commands/ship.md", "ship"),
}
GET = {"skill": lockfile.get_skill, "rule": lockfile.get_rule,
       "workflow": lockfile.get_workflow}
SET = {"skill": lockfile.set_skill, "rule": lockfile.set_rule,
       "workflow": lockfile.set_workflow}


def _git(cwd: Path, *a: str) -> None:
    subprocess.run(["git", "-c", "user.email=t@t.test", "-c", "user.name=t",
                    *a], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def tap(sandbox, tmp_path):
    root = tmp_path / "tap"
    for rel, name in ITEMS.values():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(
            "---\nname: %s\ndescription: no version here\n---\n\n%s body\n"
            % (name, name), encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "items")
    t = registry.add(str(root))
    catalog.rebuild_tap(t)
    return t


def _entry(kind: str) -> dict:
    name = ITEMS[kind][1]
    [e] = [e for e in catalog.find(name) if e.get("kind") == kind]
    return e


def _drift(kind: str) -> None:
    """The lock row's digest, as an older parser computed it."""
    name = ITEMS[kind][1]
    row = GET[kind](name)
    SET[kind](name, {**row, "content": DRIFTED})


def _edit_upstream(tap, kind: str) -> dict:
    """Change the item's file in the tap and commit it: a real change."""
    rel = ITEMS[kind][0]
    f = tap.path / rel
    f.write_text(f.read_text(encoding="utf-8") + "a new line\n",
                 encoding="utf-8")
    _git(tap.path, "commit", "-qam", "edit")
    catalog.rebuild_tap(tap)
    return _entry(kind)


class TestReinstallASkill:
    """A skill is copied byte for byte, so its tree is what counts."""

    def test_a_drifted_digest_is_already_installed(self, tap):
        store.install(_entry("skill"))
        _drift("skill")
        with pytest.raises(AlreadyInstalled):
            store.install(_entry("skill"))

    def test_a_drifted_digest_after_the_tap_moved_is_already_installed(
            self, tap):
        store.install(_entry("skill"))
        _drift("skill")
        _git(tap.path, "commit", "-q", "--allow-empty", "-m", "elsewhere")
        with pytest.raises(AlreadyInstalled):
            store.install(_entry("skill"))

    def test_check_existing_says_the_same(self, tap):
        """`boost_install` (MCP) and `browse` decide on check_existing."""
        store.install(_entry("skill"))
        _drift("skill")
        with pytest.raises(AlreadyInstalled):
            store.check_existing(_entry("skill"))

    def test_nothing_is_written(self, tap):
        store.install(_entry("skill"))
        _drift("skill")
        _git(tap.path, "commit", "-q", "--allow-empty", "-m", "elsewhere")
        row = lockfile.get_skill("plain")
        cone = tap.path / ".git" / "info" / "sparse-checkout"
        before = cone.read_bytes() if cone.exists() else None
        with pytest.raises(AlreadyInstalled):
            store.install(_entry("skill"))
        assert lockfile.get_skill("plain") == row
        assert (cone.read_bytes() if cone.exists() else None) == before


@pytest.mark.parametrize("kind", ["rule", "workflow"])
class TestARuleOrWorkflowStillRefuses:
    """Rendered from its parsed frontmatter, so a changed reading is a
    changed install even with its file untouched: `boost reinstall` is the
    remedy, and the refusal keeps naming it."""

    def test_a_drifted_digest_is_refused(self, tap, kind):
        store.install(_entry(kind))
        _drift(kind)
        with pytest.raises(BoostError) as ei:
            store.install(_entry(kind))
        assert type(ei.value) is BoostError
        assert "boost reinstall" in (ei.value.hint or "")

    def test_check_existing_refuses_too(self, tap, kind):
        store.install(_entry(kind))
        _drift(kind)
        with pytest.raises(BoostError) as ei:
            store.check_existing(_entry(kind))
        assert type(ei.value) is BoostError


@pytest.mark.parametrize("kind", sorted(ITEMS))
class TestStillRefused:
    def test_a_changed_file(self, tap, kind):
        store.install(_entry(kind))
        changed = _edit_upstream(tap, kind)
        with pytest.raises(BoostError) as ei:
            store.install(changed)
        assert type(ei.value) is BoostError

    def test_a_row_without_a_digest(self, tap, kind):
        store.install(_entry(kind))
        name = ITEMS[kind][1]
        row = GET[kind](name)
        del row["content"]
        SET[kind](name, row)
        with pytest.raises(BoostError) as ei:
            store.install(_entry(kind))
        assert type(ei.value) is BoostError


def test_the_same_name_from_another_directory_is_refused(sandbox, tmp_path):
    """One tap, one name, two directories, two bodies: installing the second
    is not "already installed" because the first is."""
    root = tmp_path / "two"
    for rel, body in (("skills/a/x", "first"), ("plugins/p/skills/x", "second")):
        (root / rel).mkdir(parents=True)
        (root / rel / "SKILL.md").write_text(
            "---\nname: x\ndescription: same name\n---\n\n%s\n" % body,
            encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "x")
    catalog.rebuild_tap(registry.add(str(root)))
    by_dir = {e["rel_dir"]: e for e in catalog.find("x")}
    store.install(by_dir["skills/a/x"])
    with pytest.raises(BoostError) as ei:
        store.install(by_dir["plugins/p/skills/x"])
    assert type(ei.value) is BoostError


@pytest.mark.skipif(sys.platform == "win32",
                    reason="symlinks need Developer Mode on Windows")
def test_a_link_out_of_the_cone_is_never_fetched(boost, tmp_path):
    """A link the read would check out first (here a directory, which is
    always named) keeps the refusal, and the clone's cone is untouched."""
    src = tmp_path / "linktap"
    for name in ("a", "b"):
        (src / "skills" / name).mkdir(parents=True)
        (src / "skills" / name / "SKILL.md").write_text(
            "---\nname: %s\ndescription: %s\n---\n\n%s\n" % (name, name, name),
            encoding="utf-8")
    (src / "skills" / "b" / "run.sh").write_text("echo b\n", encoding="utf-8")
    (src / "skills" / "a" / "peer").symlink_to("../b")
    _git(src, "init", "-q")
    _git(src, "add", "-A")
    _git(src, "commit", "-qm", "links")
    boost("tap", src)
    boost("install", "a")
    clone = paths.repos_dir() / "linktap"
    # What `boost compact` leaves: the Markdown cone and the skill's own dir.
    gitutil.set_sparse_cone(clone)
    gitutil.materialize(clone, "skills/a")
    row = lockfile.get_skill("a")
    lockfile.set_skill("a", {**row, "content": DRIFTED, "commit": "f" * 40})
    cone = (clone / ".git" / "info" / "sparse-checkout").read_bytes()
    [entry] = catalog.find("a")
    with pytest.raises(BoostError) as ei:
        store.install(entry)
    assert type(ei.value) is BoostError
    assert (clone / ".git" / "info" / "sparse-checkout").read_bytes() == cone


def test_a_versioned_item_is_still_decided_by_its_version(sandbox, tmp_path):
    """The fallback only rescues a refusal: a versioned item whose body
    changed upstream under the same version stays "already installed"."""
    root = tmp_path / "vtap"
    (root / "skills" / "v").mkdir(parents=True)
    (root / "skills" / "v" / "SKILL.md").write_text(
        "---\nname: v\ndescription: versioned\nversion: 1.0.0\n---\n\nv\n",
        encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "v")
    t = registry.add(str(root))
    catalog.rebuild_tap(t)
    [entry] = catalog.find("v")
    store.install(entry)
    f = t.path / "skills" / "v" / "SKILL.md"
    f.write_text(f.read_text(encoding="utf-8") + "changed\n", encoding="utf-8")
    _git(t.path, "commit", "-qam", "edit")
    catalog.rebuild_tap(t)
    [changed] = catalog.find("v")
    assert changed["content"] != entry["content"]
    with pytest.raises(AlreadyInstalled):
        store.install(changed)


BASE = {"tap": "t", "version": "0.0.0", "content": "a" * 16,
        "source_dir": "skills/x"}
ENTRY = {"tap": "t", "version": "0.0.0", "content": "b" * 16,
         "rel_dir": "skills/x"}


class TestOnlyTheDigestDiffers:

    @pytest.mark.parametrize(("entry", "want"), [
        (ENTRY, True),
        ({**ENTRY, "kind": "skill"}, True),
        ({**ENTRY, "content": "a" * 16}, False),           # nothing differs
        ({**ENTRY, "content": ""}, False),                 # absent: not a difference
        ({**ENTRY, "version": "1.0.0"}, False),
        ({**ENTRY, "tap": "other"}, False),
        ({**ENTRY, "rel_dir": "plugins/p/skills/x"}, False),  # another copy
        ({k: v for k, v in ENTRY.items() if k != "rel_dir"}, False),
        ({**ENTRY, "kind": "rule"}, False),
        ({**ENTRY, "kind": "workflow"}, False),
    ])
    def test_it(self, entry, want):
        assert store.only_the_digest_differs(entry, dict(BASE)) is want

    def test_a_row_without_a_digest(self):
        row = {k: v for k, v in BASE.items() if k != "content"}
        assert store.only_the_digest_differs(dict(ENTRY), row) is False

    def test_a_root_skill(self):
        """`source_dir` "." is how a skill at the tap's root is recorded."""
        row = {**BASE, "source_dir": "."}
        entry = {k: v for k, v in ENTRY.items() if k != "rel_dir"}
        assert store.only_the_digest_differs({**entry, "rel_dir": "."},
                                             row) is True


class TestUpstreamUnchanged:
    """Each branch that cannot verify the source answers False."""

    def _installed(self, kind="skill"):
        store.install(_entry(kind))
        return GET[kind](ITEMS[kind][1])

    def test_the_tap_at_the_installed_commit(self, tap):
        row = self._installed()
        assert store.upstream_unchanged(_entry("skill"), row) is True

    def test_an_unconfigured_tap(self, tap):
        row = self._installed()
        assert store.upstream_unchanged(
            _entry("skill"), {**row, "tap": "no-such-tap"}) is False

    def test_an_uncloned_tap(self, tap, monkeypatch):
        row = self._installed()
        monkeypatch.setattr(registry.Tap, "is_cloned", property(lambda s: False))
        assert store.upstream_unchanged(_entry("skill"), row) is False

    def test_a_tap_naming_another_repository(self, tap, monkeypatch):
        row = self._installed()
        monkeypatch.setattr(registry, "source_changed", lambda lk, t: True)
        assert store.upstream_unchanged(_entry("skill"), row) is False

    def test_an_unknown_head(self, tap, monkeypatch):
        row = self._installed()
        monkeypatch.setattr(gitutil, "head_commit", lambda p: "")
        assert store.upstream_unchanged(_entry("skill"), row) is False

    def test_a_moved_tap_whose_source_cannot_be_read(self, tap, monkeypatch):
        row = self._installed()
        _git(tap.path, "commit", "-q", "--allow-empty", "-m", "elsewhere")

        def unreadable(entry):
            raise BoostError("gone")
        monkeypatch.setattr(store, "skill_source_sha", unreadable)
        assert store.upstream_unchanged(_entry("skill"), row) is False

    def test_a_moved_tap_whose_exec_bits_changed(self, tap, monkeypatch):
        row = self._installed()
        _git(tap.path, "commit", "-q", "--allow-empty", "-m", "elsewhere")
        monkeypatch.setattr(store, "source_exec_changed",
                            lambda entry, lk, copy: True)
        assert store.upstream_unchanged(_entry("skill"), row) is False

    def test_a_moved_tap_whose_skill_is_not_on_disk_reads_nothing(
            self, tap, monkeypatch):
        """After `boost compact` the skill's tree is outside the cone, and
        reading it would fetch: the refusal stands without a read."""
        row = self._installed()
        _git(tap.path, "commit", "-q", "--allow-empty", "-m", "elsewhere")
        asked = []
        monkeypatch.setattr(gitutil, "is_materialized",
                            lambda repo, rel: asked.append((repo, rel)) or False)

        def no_read(entry):
            raise AssertionError("read a tree that is not on disk")
        monkeypatch.setattr(store, "skill_source_sha", no_read)
        assert store.upstream_unchanged(_entry("skill"), row) is False
        assert asked == [(tap.path, _entry("skill")["rel_dir"])]

    def test_a_moved_tap_with_the_same_source(self, tap):
        row = self._installed()
        _git(tap.path, "commit", "-q", "--allow-empty", "-m", "elsewhere")
        assert store.upstream_unchanged(_entry("skill"), row) is True

    def test_a_higher_version_is_not_unchanged(self, tap):
        row = self._installed()
        assert store.upstream_unchanged(
            {**_entry("skill"), "version": "9.0.0"}, row) is False

    def test_the_tap_at_the_installed_commit_reads_no_source(
            self, tap, monkeypatch):
        row = self._installed()

        def unreadable(entry):
            raise BoostError("gone")
        monkeypatch.setattr(store, "skill_source_sha", unreadable)
        assert store.upstream_unchanged(_entry("skill"), row) is True


class TestTheCopyAsked:
    """The copy whose exec bits stand in for a row that recorded none is the
    one `boost outdated` reads: the store copy for a user install, the
    project's own copy for a --local one."""

    @pytest.mark.parametrize("local", [False, True])
    def test_it(self, tap, tmp_path, monkeypatch, local):
        kw = {}
        if local:
            repo = tmp_path / "repo"
            repo.mkdir()
            kw = {"scope": "project", "base": str(repo)}
        store.install(_entry("skill"), **kw)
        seen = []

        def spy(entry, existing, copy=None):
            seen.append(copy)
            return True
        monkeypatch.setattr(store, "upstream_unchanged", spy)
        if local:
            from boost_cli.core import integrity, projectlock
            row = projectlock.get_skill(repo, "plain")
            projectlock.set_skill(repo, "plain", {**row, "content": DRIFTED})
            want = integrity.project_skill_dir(row, repo)
            assert want is not None and want != store.skill_store_dir("plain")
        else:
            _drift("skill")
            want = store.skill_store_dir("plain")
        with pytest.raises(AlreadyInstalled):
            store.install(_entry("skill"), **kw)
        assert seen == [want]
