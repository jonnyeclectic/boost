# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost export` puts an archive at OUT only once the whole of it is written.

Measured before this fix, on 150 imported skills with one unreadable file in
the store: `Error: cannot write OUT: Permission denied` with the hint "check
the output path exists and is writable" -- the output path was writable; the
unreadable file was in the store and nothing named it. OUT was left holding
101 of the 150 skills. A zip of it passed `unzip -t`, its Boostfile listed all
150, and the rerun was refused with "already exists". With `--force` over a
good archive, a Ctrl-C left 14 of 30 skills where the complete one had been.
"""
from __future__ import annotations

import os
import sys
import tarfile
import zipfile

import pytest

from boost_cli.core import archive, paths

POSIX_PERMS = pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permission bits that apply to the running user")


def _skill(tmp_path, name: str):
    d = tmp_path / "src" / name
    (d / "refs").mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: %s\ndescription: a skill to export\nversion: 1.0.0\n---\n"
        "\n# %s\n" % (name, name), encoding="utf-8")
    for i in range(3):
        (d / "refs" / ("r%d.md" % i)).write_text("ref %d\n" % i,
                                                  encoding="utf-8")
    return d


@pytest.fixture()
def three(boost, sandbox, tmp_path):
    for name in ("alpha", "bravo", "charlie"):
        boost("import", _skill(tmp_path, name))
    return ["alpha", "bravo", "charlie"]


def _members(path) -> list[str]:
    if zipfile.is_zipfile(str(path)):
        with zipfile.ZipFile(str(path)) as zf:
            return sorted(zf.namelist())
    with tarfile.open(str(path)) as tf:
        return sorted(tf.getnames())


def _temps(folder) -> list[str]:
    return sorted(p.name for p in folder.iterdir()
                  if p.name.startswith(".boost-"))


FORMATS = pytest.mark.parametrize("flags,suffix", [
    ((), "tar.gz"), (("--zip",), "zip")], ids=["tar", "zip"])


@POSIX_PERMS
class TestAnUnreadableStoreFile:
    @FORMATS
    def test_leaves_nothing_at_out_and_names_the_file(
            self, boost, three, tmp_path, flags, suffix):
        bad = paths.store_dir() / "bravo" / "refs" / "r1.md"
        bad.chmod(0)
        try:
            dest = tmp_path / ("out.%s" % suffix)
            r = boost("export", *flags, "-o", dest, expect=1)
            assert not dest.exists()
            assert _temps(tmp_path) == []
            assert "cannot read %s" % paths.tilde(bad) in r.err
            assert "cannot write" not in r.err
            assert "check the output path" not in r.err
        finally:
            bad.chmod(0o644)
        # The rerun needs no --force: there was never anything at OUT.
        r = boost("export", *flags, "-o", dest)
        assert "exported 3 skills" in r.out
        assert "bravo/refs/r1.md" in _members(dest)

    @FORMATS
    def test_with_force_keeps_the_previous_archive(
            self, boost, three, tmp_path, flags, suffix):
        dest = tmp_path / ("good.%s" % suffix)
        boost("export", *flags, "-o", dest)
        before = dest.read_bytes()
        bad = paths.store_dir() / "bravo" / "SKILL.md"
        bad.chmod(0)
        try:
            boost("export", *flags, "-o", dest, "--force", expect=1)
        finally:
            bad.chmod(0o644)
        assert dest.read_bytes() == before
        assert _temps(tmp_path) == []


@POSIX_PERMS
class TestAReadOnlyOut:
    @FORMATS
    def test_force_refuses_it_and_leaves_it(self, boost, three, tmp_path,
                                            flags, suffix):
        # Opening it was refused; the swap replaced it (rc 0, mode 444 kept).
        dest = tmp_path / ("ro.%s" % suffix)
        dest.write_bytes(b"keep me")
        dest.chmod(0o444)
        r = boost("export", *flags, "-o", dest, "--force", expect=1)
        assert "cannot write %s: Permission denied" % paths.tilde(dest) in r.err
        assert dest.read_bytes() == b"keep me"
        assert dest.stat().st_mode & 0o777 == 0o444
        assert _temps(tmp_path) == []


class TestAnInterruptedExport:
    @staticmethod
    def _interrupt_at_second_skill(monkeypatch):
        seen: list[str] = []
        real_norm, real_write = (archive.normalize_tar_member,
                                 zipfile.ZipFile.write)

        def tick(name: str) -> None:
            if name.endswith("SKILL.md"):
                seen.append(name)
                if len(seen) == 2:
                    raise KeyboardInterrupt

        def norm(ti):
            tick(ti.name)
            return real_norm(ti)

        def write(self, filename, arcname=None, *a, **k):
            tick(str(arcname))
            return real_write(self, filename, arcname, *a, **k)
        monkeypatch.setattr(archive, "normalize_tar_member", norm)
        monkeypatch.setattr(zipfile.ZipFile, "write", write)

    @FORMATS
    def test_with_force_keeps_the_previous_archive(
            self, boost, three, tmp_path, monkeypatch, flags, suffix):
        dest = tmp_path / ("good.%s" % suffix)
        boost("export", *flags, "-o", dest)
        before = dest.read_bytes()
        self._interrupt_at_second_skill(monkeypatch)
        # cli.main turns the KeyboardInterrupt into Ctrl-C's exit status.
        boost("export", *flags, "-o", dest, "--force", expect=130)
        assert dest.read_bytes() == before
        assert _temps(tmp_path) == []

    @FORMATS
    def test_a_fresh_out_is_not_created_and_the_rerun_needs_no_force(
            self, boost, three, tmp_path, monkeypatch, flags, suffix):
        dest = tmp_path / ("fresh.%s" % suffix)
        real_norm, real_write = (archive.normalize_tar_member,
                                 zipfile.ZipFile.write)
        self._interrupt_at_second_skill(monkeypatch)
        boost("export", *flags, "-o", dest, expect=130)
        assert not dest.exists()
        assert _temps(tmp_path) == []
        # Only the two patched steps: monkeypatch.undo() would also restore
        # the sandbox's $HOME and point the rerun at the real one.
        monkeypatch.setattr(archive, "normalize_tar_member", real_norm)
        monkeypatch.setattr(zipfile.ZipFile, "write", real_write)
        r = boost("export", *flags, "-o", dest)
        assert "exported 3 skills" in r.out
        assert [m for m in _members(dest) if m.endswith("SKILL.md")] == [
            "alpha/SKILL.md", "bravo/SKILL.md", "charlie/SKILL.md"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX descriptors")
class TestADescriptor:
    @FORMATS
    def test_one_redirected_to_a_file_gets_the_archive(
            self, boost, three, tmp_path, flags, suffix):
        # `boost export -o /dev/stdout --force > out.tgz`, by descriptor
        # number so the test's own stdout stays the capture's.
        out = tmp_path / ("out.%s" % suffix)
        fd = os.open(str(out), os.O_WRONLY | os.O_CREAT, 0o644)
        try:
            dest = "/dev/fd/%d" % fd
            try:
                os.close(os.open(dest, os.O_WRONLY | os.O_APPEND))
            except PermissionError:
                pytest.skip("this sandbox refuses every open of /dev/fd")
            r = boost("export", *flags, "-o", dest, "--force")
        finally:
            os.close(fd)
        assert "exported 3 skills" in r.out
        assert "cannot write" not in r.err
        assert [m for m in _members(out) if m.endswith("SKILL.md")] == [
            "alpha/SKILL.md", "bravo/SKILL.md", "charlie/SKILL.md"]
        assert _temps(tmp_path) == []
