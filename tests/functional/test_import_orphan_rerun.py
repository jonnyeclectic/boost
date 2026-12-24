# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""A store copy the lock does not record is refused, as it always was.

Such a copy is one a user put in the store by hand, another tool's, or one an
import cut short before its lock row left behind (boost <= 1.2.275 did not
roll an interrupted import back; tests/unit/test_import_interrupt.py pins
that it does now). Holding the same files as the dir being imported does not
make it boost's to replace: a branch of this fix redid such a copy, and with
it went the copy's CRLF line endings, its 0600 modes, a file symlink, its
``__pycache__`` and ``.DS_Store`` and an empty dir. The owner ruled that out,
so every import caller -- `boost import`, `boost create NAME --install` and
`boost absorb --install` (distill and infer share absorb's path) -- refuses
it as 803372d0 did and leaves it byte for byte, inode for inode.

The way out stays the one `boost doctor` names: `boost sync` records the copy
as kept in the store, and the import after that asks before replacing the
store's only copy; `-y` answers it.
"""
from __future__ import annotations

import io
import os
import shutil
import stat
import sys

import pytest

from boost_cli.core import lockfile, store

ALREADY = ("%s is already in the store at ~/.agents/skills/%s, and the lock "
           "file does not record it")
HINT = "hint: `boost sync` says whose it is, and records it if it is yours"

# Ways a hand-placed copy holds what the import writes by the lock's hash and
# exec bits, yet is not the bytes boost would write.
VARIATIONS = ["plain", "crlf", "mode600", "filelink", "pycache", "dsstore",
              "emptydir"]
POSIX_ONLY = {"mode600", "filelink"}


def _vary(d, how: str, aside) -> None:
    md = d / "SKILL.md"
    if how == "crlf":
        md.write_bytes(md.read_bytes().replace(b"\n", b"\r\n"))
    elif how == "mode600":
        md.chmod(0o600)
    elif how == "filelink":
        aside.mkdir(parents=True, exist_ok=True)
        kept = aside / "SKILL.md"
        shutil.copyfile(md, kept)
        md.unlink()
        md.symlink_to(kept)
    elif how == "pycache":
        (d / "__pycache__").mkdir()
        (d / "__pycache__" / "x.cpython-312.pyc").write_bytes(b"\x00")
    elif how == "dsstore":
        (d / ".DS_Store").write_bytes(b"\x00\x01")
    elif how == "emptydir":
        (d / "empty").mkdir()


def _variation(how: str):
    marks = []
    if how in POSIX_ONLY:
        marks.append(pytest.mark.skipif(sys.platform == "win32",
                                        reason="modes and symlinks"))
    return pytest.param(how, marks=marks, id=how)


VARIED = pytest.mark.parametrize("how", [_variation(v) for v in VARIATIONS])


def _snapshot(d) -> list:
    """Every entry under ``d``, not followed: kind, inode, mode, bytes."""
    seen = []
    for root, dirs, files in os.walk(d):
        dirs.sort()
        for n in sorted(dirs) + sorted(files):
            p = os.path.join(root, n)
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                body = os.readlink(p)
            elif stat.S_ISDIR(st.st_mode):
                body = None
            else:
                with open(p, "rb") as fh:
                    body = fh.read()
            seen.append((os.path.relpath(p, d), st.st_ino,
                         stat.S_IMODE(st.st_mode), stat.S_IFMT(st.st_mode),
                         body))
    top = os.lstat(d)
    return [("", top.st_ino, stat.S_IMODE(top.st_mode)), *seen]


def _said(r) -> str:
    return " ".join((r.out + r.err).split())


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


def _recorded(root) -> dict:
    rows = {n: lockfile.get_skill(n) for n in ("s001", "s002", "s003")}
    assert all(rows.values()), rows
    return {n: (r["version"], r["source_dir"]) for n, r in rows.items()}


def _want(root) -> dict:
    return {"s00%d" % i: ("1.0.%d" % i, str(root / ("s00%d" % i)))
            for i in (1, 2, 3)}


def _hand_place(name: str):
    """Take a just-installed skill's row and links away: its store dir is
    then exactly what the install wrote, and the lock does not record it."""
    store.unlink_agents(name)
    assert lockfile.remove_skill(name)
    assert store.linked_agents(name) == []
    return store.skill_store_dir(name)


class TestImport:
    @VARIED
    def test_refuses_the_copy_and_leaves_it(self, boost, orphaned, tmp_path,
                                            how):
        dest = store.skill_store_dir("s002")
        _vary(dest, how, tmp_path / "aside")
        links = store.linked_agents("s002")
        before = _snapshot(dest)
        r = boost("import", orphaned, "--all", expect=1)
        assert "! s002: " + ALREADY % ("s002", "s002") in _said(r)
        # The rest of the batch goes ahead, as it did.
        assert "Imported 2 skills" in r.out
        assert lockfile.get_skill("s003")["version"] == "1.0.3"
        assert _snapshot(dest) == before
        assert store.linked_agents("s002") == links
        assert lockfile.get_skill("s002") is None

    def test_the_sync_doctor_names_then_asks_before_the_only_copy(
            self, boost, orphaned, monkeypatch):
        assert ("1 skill added outside boost (s002) — `boost sync` records "
                "it") in _said(boost("doctor", expect=1))
        assert "recorded s002 as a local skill" in _said(boost("sync"))
        dest = store.skill_store_dir("s002")
        before = _snapshot(dest)
        monkeypatch.delenv("BOOST_ASSUME_YES")
        monkeypatch.setattr("sys.stdin", io.StringIO(""))
        r = boost("import", orphaned, "--all", expect=1)
        assert " ".join(r.err.split()) == (
            "! the store holds the only copy of s002, and importing replaces "
            "it for good")
        assert r.out.split("\n")[-2:] == ["  cancelled", ""]
        assert _snapshot(dest) == before
        assert lockfile.get_skill("s003") is None
        # -y answers the question, and the import converges on the real rows.
        r = boost("import", orphaned, "--all", "-y")
        assert "Imported 3 skills" in r.out
        assert _recorded(orphaned) == _want(orphaned)
        assert "added outside boost" not in _said(boost("doctor",
                                                        expect=None))


class TestCreateInstall:
    @VARIED
    def test_refuses_the_copy_and_leaves_it(self, boost, sandbox, tmp_path,
                                            how):
        boost("create", "cskill", "--description", "a c skill",
              "--dir", tmp_path / "first", "--install")
        dest = _hand_place("cskill")
        _vary(dest, how, tmp_path / "aside")
        before = _snapshot(dest)
        r = boost("create", "cskill", "--description", "a c skill",
                  "--dir", tmp_path / "again", "--install", "-y", expect=1)
        assert "Error: " + ALREADY % ("cskill", "cskill") in _said(r)
        assert HINT in _said(r)
        assert "installed cskill" not in r.out
        assert _snapshot(dest) == before
        assert store.linked_agents("cskill") == []
        assert lockfile.get_skill("cskill") is None


class TestAbsorbInstall:
    @VARIED
    def test_refuses_the_copy_and_leaves_it(self, boost, sandbox, tmp_path,
                                            how):
        f = tmp_path / "h.jsonl"
        f.write_text('{"display": "always run the full test suite before you '
                     'commit anything"}\n' * 5, encoding="utf-8")
        boost("absorb", "--history", f, "--install", "-y")
        dest = _hand_place("absorbed-patterns")
        _vary(dest, how, tmp_path / "aside")
        before = _snapshot(dest)
        r = boost("absorb", "--history", f, "--install", "-y", expect=1)
        assert ("! not installed: " + ALREADY % ("absorbed-patterns",
                                                 "absorbed-patterns")
                in _said(r))
        assert "generated skill saved to " in _said(r)
        assert "installed absorbed-patterns" not in r.out
        assert _snapshot(dest) == before
        assert store.linked_agents("absorbed-patterns") == []
        assert lockfile.get_skill("absorbed-patterns") is None
