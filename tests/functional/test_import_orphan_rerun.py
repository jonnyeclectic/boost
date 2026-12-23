# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""A rerun of `boost import DIR --all` finishes over a copy an earlier run left.

Measured before this fix, with s002 copied and linked but never recorded (an
import cut short by boost <= 1.2.275, a SIGKILL or a power cut): the rerun
printed "! s002: ... the lock file does not record it" and exited 1, and so
did every rerun after it. `boost doctor` said "1 skill added outside boost
(s002) — `boost sync` records it"; `boost sync` recorded it as 0.0.0 with the
store as its source, and the import after that was cancelled off a terminal
with "the store holds the only copy of s002", though the dir being imported
held the same bytes. Only `-y` got through.
"""
from __future__ import annotations

import io
import shutil

import pytest

from boost_cli.core import lockfile, store


def _root(tmp_path):
    root = tmp_path / "imp"
    for i in (1, 2, 3):
        d = root / ("s00%d" % i)
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            "---\nname: s00%d\ndescription: skill %d\nversion: 1.0.%d\n---\n"
            "\n# s00%d\n" % (i, i, i, i), encoding="utf-8")
    return root


@pytest.fixture()
def orphaned(boost, sandbox, tmp_path):
    # Cut short at its second skill: s001 is recorded, s002 copied and linked.
    root = _root(tmp_path)
    boost("import", root / "s001")
    shutil.copytree(root / "s002", store.skill_store_dir("s002"))
    store.link_agents("s002")
    assert lockfile.get_skill("s002") is None
    return root


def _said(r) -> str:
    return r.out + r.err


def _recorded(root) -> dict:
    rows = {n: lockfile.get_skill(n) for n in ("s001", "s002", "s003")}
    assert all(rows.values()), rows
    return {n: (r["version"], r["source_dir"]) for n, r in rows.items()}


def _want(root) -> dict:
    return {"s00%d" % i: ("1.0.%d" % i, str(root / ("s00%d" % i)))
            for i in (1, 2, 3)}


class TestTheRerun:
    def test_finishes_and_records_the_real_version_and_source(
            self, boost, orphaned):
        assert "added outside boost (s002)" in _said(boost("doctor", expect=1))
        r = boost("import", orphaned, "--all")
        assert "does not record it" not in _said(r)
        assert "Imported 3 skills" in r.out
        assert _recorded(orphaned) == _want(orphaned)
        assert "added outside boost" not in _said(boost("doctor", expect=None))

    def test_a_copy_edited_since_is_still_refused(self, boost, orphaned):
        edited = store.skill_store_dir("s002") / "SKILL.md"
        edited.write_text("# my edit\n", encoding="utf-8")
        r = boost("import", orphaned, "--all", expect=1)
        assert ("! s002: s002 is already in the store at ~/.agents/skills/s002, "
                "and the lock file does not record it") in _said(r)
        assert edited.read_text(encoding="utf-8") == "# my edit\n"
        assert lockfile.get_skill("s002") is None


class TestAfterTheSyncDoctorNames:
    def test_the_import_finishes_off_a_terminal(self, boost, orphaned,
                                                 monkeypatch):
        assert "`boost sync` records it" in _said(boost("doctor", expect=1))
        assert "recorded s002 as a local skill" in _said(boost("sync"))
        assert "added outside boost" not in _said(boost("doctor",
                                                        expect=None))
        monkeypatch.delenv("BOOST_ASSUME_YES")
        monkeypatch.setattr("sys.stdin", io.StringIO(""))
        r = boost("import", orphaned, "--all")
        assert "only copy" not in _said(r)
        assert "cancelled" not in _said(r)
        assert "Imported 3 skills" in r.out
        assert _recorded(orphaned) == _want(orphaned)

    def test_a_copy_edited_since_still_asks(self, boost, orphaned,
                                            monkeypatch):
        boost("sync")
        edited = store.skill_store_dir("s002") / "SKILL.md"
        edited.write_text("# my edit\n", encoding="utf-8")
        monkeypatch.delenv("BOOST_ASSUME_YES")
        monkeypatch.setattr("sys.stdin", io.StringIO(""))
        r = boost("import", orphaned, "--all", expect=1)
        assert " ".join(r.err.split()) == (
            "! the store holds the only copy of s002, and importing replaces "
            "it for good")
        assert "cancelled" in r.out
        assert edited.read_text(encoding="utf-8") == "# my edit\n"
