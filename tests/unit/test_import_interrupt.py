# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""An import interrupted after its copy and links must not strand the skill.

Measured before this fix: `store.install_from_path` rolled back only its copy
and link steps, and six more ran before the lock row was written (the
quality score, the declared MCP servers, the linked-agents read, the digest,
the exec bits and the row write itself). A real Ctrl-C during `boost import
DIR --all` left one complete, linked skill with no lock row in 5 of 21
trials. The rerun refused it ("already in the store ... the lock file does
not record it", rc 1, and `-y` could not get past that), and doctor called it
"added outside boost". tests/unit/test_install_interrupt.py pins the same
rollback for `boost install`.
"""
from __future__ import annotations

import os
import shutil

import pytest

from boost_cli.core import lockfile, store, util
from boost_cli.errors import BoostError


def _skill(tmp_path, name: str = "s007", version: str = "1.0.7"):
    d = tmp_path / "src" / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: %s\ndescription: a skill to import\nversion: %s\n---\n"
        "\n# %s\n" % (name, version, name), encoding="utf-8")
    return d


def _boom(*_a, **_k):
    raise KeyboardInterrupt


REFUSED = ("^s007 is already in the store at ~/.agents/skills/s007, and the "
           "lock file does not record it$")


# Every step between the links and the lock row, by the module it is read
# from in install_from_path.
AFTER_THE_LINKS = pytest.mark.parametrize("where,step", [
    (util, "score_skill"),
    (store, "declared_mcp_servers"),
    (store, "linked_agents"),
    (util, "sha256_dir"),
    (util, "exec_bits"),
    (store, "record_rebuilt"),
], ids=lambda v: v if isinstance(v, str) else v.__name__.rsplit(".", 1)[-1])


class TestInterruptedImport:
    @AFTER_THE_LINKS
    def test_rolls_a_fresh_import_back_and_the_rerun_finishes(
            self, sandbox, tmp_path, monkeypatch, where, step):
        src = _skill(tmp_path)
        real = getattr(where, step)
        monkeypatch.setattr(where, step, _boom)
        with pytest.raises(KeyboardInterrupt):
            store.install_from_path(src)
        assert not os.path.lexists(store.skill_store_dir("s007"))
        assert lockfile.get_skill("s007") is None
        # Put back only the patched step: `monkeypatch.undo()` would also undo
        # the sandbox's $HOME and point the rerun at the real one.
        monkeypatch.setattr(where, step, real)
        assert store.linked_agents("s007") == []
        store.install_from_path(src)
        row = lockfile.get_skill("s007")
        assert row is not None
        assert row["version"] == "1.0.7"
        assert row["source_dir"] == str(src.absolute())
        assert store.skill_store_dir("s007").is_dir()

    @AFTER_THE_LINKS
    def test_an_interrupted_reimport_keeps_the_copy_and_its_row(
            self, sandbox, tmp_path, monkeypatch, where, step):
        # The rollback is for a copy nothing recorded: a skill already in
        # the lock keeps its store dir, its links and its row.
        src = _skill(tmp_path)
        store.install_from_path(src)
        before = lockfile.get_skill("s007")
        links = store.linked_agents("s007")
        real = getattr(where, step)
        monkeypatch.setattr(where, step, _boom)
        with pytest.raises(KeyboardInterrupt):
            store.install_from_path(src)
        monkeypatch.setattr(where, step, real)
        assert (store.skill_store_dir("s007") / "SKILL.md").is_file()
        assert lockfile.get_skill("s007") == before
        assert store.linked_agents("s007") == links

    @AFTER_THE_LINKS
    def test_another_error_after_the_links_leaves_the_copy_as_it_did(
            self, sandbox, tmp_path, monkeypatch, where, step):
        # Past the links only an interrupt is rolled back. Any other error
        # leaves the copy unrecorded, as it always did, and the rerun refuses
        # it as it always did (TestAnOrphanAlreadyOnDisk).
        src = _skill(tmp_path)
        real = getattr(where, step)

        def fails(*_a, **_k):
            raise OSError(5, "Input/output error")
        monkeypatch.setattr(where, step, fails)
        with pytest.raises(OSError, match="Input/output"):
            store.install_from_path(src)
        monkeypatch.setattr(where, step, real)
        md = store.skill_store_dir("s007") / "SKILL.md"
        ino = md.stat().st_ino
        assert lockfile.get_skill("s007") is None
        with pytest.raises(BoostError, match=REFUSED):
            store.install_from_path(src)
        assert md.stat().st_ino == ino
        assert lockfile.get_skill("s007") is None

    @AFTER_THE_LINKS
    def test_an_interrupted_forced_import_keeps_a_copy_it_did_not_create(
            self, sandbox, tmp_path, monkeypatch, where, step):
        # --force over an unrecorded store dir: the dir was there before the
        # import began, so it is not this import's to delete.
        src = _skill(tmp_path)
        dest = store.skill_store_dir("s007")
        dest.mkdir(parents=True)
        (dest / "SKILL.md").write_text("# put here by hand\n",
                                       encoding="utf-8")
        real = getattr(where, step)
        monkeypatch.setattr(where, step, _boom)
        with pytest.raises(KeyboardInterrupt):
            store.install_from_path(src, force=True)
        monkeypatch.setattr(where, step, real)
        assert (dest / "SKILL.md").is_file()
        assert lockfile.get_skill("s007") is None

    def test_a_row_written_before_the_interrupt_keeps_the_import(
            self, sandbox, tmp_path, monkeypatch):
        # Ctrl-C after the row landed: the import happened, so nothing is
        # rolled back -- deleting it would leave a row with no copy.
        src = _skill(tmp_path)
        real = store.record_rebuilt

        def record_then_interrupt(name, row):
            real(name, row)
            raise KeyboardInterrupt
        monkeypatch.setattr(store, "record_rebuilt", record_then_interrupt)
        with pytest.raises(KeyboardInterrupt):
            store.install_from_path(src)
        assert lockfile.get_skill("s007") is not None
        assert (store.skill_store_dir("s007") / "SKILL.md").is_file()


def _orphan(src, name: str = "s007"):
    """What an import cut short before this fix left: a linked copy, no row."""
    dest = store.skill_store_dir(name)
    shutil.copytree(src, dest)
    store.link_agents(name)
    assert lockfile.get_skill(name) is None
    return dest


class TestAnOrphanAlreadyOnDisk:
    # Left by boost <= 1.2.275, a SIGKILL or a power cut: the rollback above
    # never ran. A copy the lock does not record is refused, whatever it
    # holds, as it always was: boost cannot tell it from one a user placed
    # there by hand. `boost sync` then `boost import -y` is the way out
    # (tests/functional/test_import_orphan_rerun.py).
    def test_an_identical_copy_is_refused_and_left(self, sandbox, tmp_path):
        src = _skill(tmp_path)
        dest = _orphan(src)
        links = store.linked_agents("s007")
        inodes = (dest.stat().st_ino, (dest / "SKILL.md").stat().st_ino)
        with pytest.raises(BoostError, match=REFUSED):
            store.install_from_path(src)
        assert (dest.stat().st_ino, (dest / "SKILL.md").stat().st_ino) == inodes
        assert store.linked_agents("s007") == links
        assert lockfile.get_skill("s007") is None

    def test_a_copy_that_differs_is_still_refused(self, sandbox, tmp_path):
        src = _skill(tmp_path)
        dest = _orphan(src)
        (dest / "SKILL.md").write_text("# edited in the store\n",
                                       encoding="utf-8")
        with pytest.raises(BoostError, match="does not record it"):
            store.install_from_path(src)
        assert (dest / "SKILL.md").read_text(
            encoding="utf-8") == "# edited in the store\n"
        assert lockfile.get_skill("s007") is None

    def test_a_copy_with_an_extra_file_is_still_refused(self, sandbox,
                                                        tmp_path):
        src = _skill(tmp_path)
        dest = _orphan(src)
        (dest / "notes.md").write_text("mine\n", encoding="utf-8")
        with pytest.raises(BoostError, match="does not record it"):
            store.install_from_path(src)
        assert (dest / "notes.md").is_file()

    def test_a_copy_holding_a_repo_is_still_refused(self, sandbox, tmp_path):
        # The hash does not see .git, and the re-copy would not carry it.
        src = _skill(tmp_path)
        dest = _orphan(src)
        (dest / ".git").mkdir()
        (dest / ".git" / "HEAD").write_text("ref: refs/heads/main\n",
                                            encoding="utf-8")
        with pytest.raises(BoostError, match="does not record it"):
            store.install_from_path(src)
        assert (dest / ".git" / "HEAD").is_file()

    @pytest.mark.skipif(os.name == "nt", reason="no exec bit")
    def test_a_copy_whose_modes_differ_is_still_refused(self, sandbox,
                                                        tmp_path):
        src = _skill(tmp_path)
        (src / "run.sh").write_text("echo hi\n", encoding="utf-8")
        dest = _orphan(src)
        (dest / "run.sh").chmod(0o755)
        with pytest.raises(BoostError, match="does not record it"):
            store.install_from_path(src)
        assert (dest / "run.sh").stat().st_mode & 0o100

    @pytest.mark.skipif(os.name == "nt", reason="symlinks")
    def test_a_link_to_an_identical_dir_is_still_refused(self, sandbox,
                                                         tmp_path):
        # A second path to a skill kept elsewhere: the link is left alone.
        src = _skill(tmp_path)
        elsewhere = tmp_path / "kept" / "s007"
        shutil.copytree(src, elsewhere)
        link = store.skill_store_dir("s007")
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(elsewhere, target_is_directory=True)
        with pytest.raises(BoostError, match="does not record it"):
            store.install_from_path(src)
        assert link.is_symlink()


class TestAfterSyncRecordedIt:
    # `boost doctor` names `boost sync` for such a copy, and sync records it
    # as kept in the store. The import after that asks "the store holds the
    # only copy ... replaces it for good", as it always did, whatever the
    # dir being imported holds; -y answers it.
    @pytest.fixture()
    def adopted(self, sandbox, tmp_path):
        src = _skill(tmp_path)
        _orphan(src)
        store.unlink_agents("s007")
        store.adopt_unrecorded("s007")
        assert store.only_copy("s007", lockfile.get_skill("s007"))
        return src

    def test_an_identical_dir_replaces_the_only_copy(self, adopted):
        assert store.replaces_only_copy("s007", adopted)

    def test_a_dir_that_differs_does(self, adopted):
        (adopted / "SKILL.md").write_text("# changed\n", encoding="utf-8")
        assert store.replaces_only_copy("s007", adopted)

    def test_a_store_copy_holding_a_repo_does(self, adopted):
        (store.skill_store_dir("s007") / ".git").mkdir()
        assert store.replaces_only_copy("s007", adopted)

    def test_a_row_whose_source_is_gone_does(self, sandbox, tmp_path):
        # Not kept in the store: imported from a dir since moved. The import
        # of the moved dir re-points it, and asks first, as it always did.
        src = _skill(tmp_path)
        store.install_from_path(src)
        moved = tmp_path / "moved"
        shutil.move(str(src), str(moved))
        assert store.replaces_only_copy("s007", moved)
