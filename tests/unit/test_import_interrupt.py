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

import pytest

from boost_cli.core import lockfile, store, util


def _skill(tmp_path, name: str = "s007", version: str = "1.0.7"):
    d = tmp_path / "src" / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: %s\ndescription: a skill to import\nversion: %s\n---\n"
        "\n# %s\n" % (name, version, name), encoding="utf-8")
    return d


def _boom(*_a, **_k):
    raise KeyboardInterrupt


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
        assert store.linked_agents("s007") != []

    @AFTER_THE_LINKS
    def test_an_interrupted_reimport_keeps_the_copy_and_its_row(
            self, sandbox, tmp_path, monkeypatch, where, step):
        # The rollback is for a copy nothing recorded: a skill already in
        # the lock keeps its store dir, its links and its row.
        src = _skill(tmp_path)
        store.install_from_path(src)
        before = lockfile.get_skill("s007")
        links = store.linked_agents("s007")
        assert links != []
        real = getattr(where, step)
        monkeypatch.setattr(where, step, _boom)
        with pytest.raises(KeyboardInterrupt):
            store.install_from_path(src)
        monkeypatch.setattr(where, step, real)
        assert (store.skill_store_dir("s007") / "SKILL.md").is_file()
        assert lockfile.get_skill("s007") == before
        assert store.linked_agents("s007") == links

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
