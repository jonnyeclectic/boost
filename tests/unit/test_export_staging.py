# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`archive.staged_output` and `archive.export_error`, the core of `boost export`.

The behaviour end to end is in tests/functional/test_export_atomic.py; these
pin the shapes of OUT that a temp-and-rename must not change -- its mode, a
symlink, a device, a directory that takes no new file -- and the wording that
tells a read failure from a write failure.
"""
from __future__ import annotations

import os
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from boost_cli.core import archive, paths, util
from boost_cli.errors import BoostError

POSIX = pytest.mark.skipif(sys.platform == "win32",
                           reason="POSIX modes, symlinks and devices")
NOT_ROOT = pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs permission bits that apply to the running user")


def _temps(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir()
                  if p.name.startswith(util.TEMP_PREFIX))


class TestStagedOutput:
    def test_the_block_writes_a_sibling_that_replaces_dest(self, tmp_path):
        dest = tmp_path / "out.bin"
        dest.write_bytes(b"old")
        with archive.staged_output(dest) as part:
            assert part != dest
            assert part.parent == tmp_path
            assert part.name.startswith(util.TEMP_PREFIX)
            assert part.name.endswith(".part")
            part.write_bytes(b"new")
            assert dest.read_bytes() == b"old"
        assert dest.read_bytes() == b"new"
        assert _temps(tmp_path) == []

    @pytest.mark.parametrize("exc", [KeyboardInterrupt, OSError, ValueError])
    def test_a_raising_block_leaves_dest_and_no_temp(self, tmp_path, exc):
        dest = tmp_path / "out.bin"
        dest.write_bytes(b"old")
        with pytest.raises(exc), archive.staged_output(dest) as part:
            part.write_bytes(b"half")
            raise exc()
        assert dest.read_bytes() == b"old"
        assert _temps(tmp_path) == []

    def test_a_raising_block_creates_no_dest(self, tmp_path):
        dest = tmp_path / "fresh.bin"
        with pytest.raises(KeyboardInterrupt), \
                archive.staged_output(dest) as part:
            part.write_bytes(b"half")
            raise KeyboardInterrupt
        assert not dest.exists()
        assert _temps(tmp_path) == []

    @POSIX
    @pytest.mark.parametrize("mode", [0o640, 0o604])
    def test_an_existing_dest_keeps_its_mode(self, tmp_path, mode):
        dest = tmp_path / "out.bin"
        dest.write_bytes(b"old")
        dest.chmod(mode)
        with archive.staged_output(dest) as part:
            part.write_bytes(b"new")
        assert dest.stat().st_mode & 0o777 == mode

    @POSIX
    @pytest.mark.parametrize("umask,mode", [(0o022, 0o644), (0o027, 0o640)])
    def test_a_new_dest_gets_the_umask_mode(self, tmp_path, umask, mode):
        dest = tmp_path / "fresh.bin"
        old = os.umask(umask)
        try:
            with archive.staged_output(dest) as part:
                part.write_bytes(b"new")
        finally:
            os.umask(old)
        assert dest.stat().st_mode & 0o777 == mode

    @POSIX
    def test_a_symlink_is_written_through(self, tmp_path):
        real = tmp_path / "real.bin"
        real.write_bytes(b"old")
        link = tmp_path / "link.bin"
        link.symlink_to(real)
        with archive.staged_output(link) as part:
            assert part.parent == tmp_path
            part.write_bytes(b"new")
        assert link.is_symlink()
        assert real.read_bytes() == b"new"

    @POSIX
    def test_a_device_is_written_where_it_is(self, tmp_path):
        with archive.staged_output(Path(os.devnull)) as part:
            assert part == Path(os.devnull)

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no fifos")
    def test_a_fifo_outside_dev_is_written_where_it_is(self, tmp_path,
                                                       monkeypatch):
        # Not a regular file, so there is nothing to swap it with: a temp
        # renamed over it would replace the pipe a reader is waiting on.
        fifo = tmp_path / "pipe"
        os.mkfifo(str(fifo))

        def no_temp(*_a, **_k):
            pytest.fail("a fifo has no file to stage beside")
        monkeypatch.setattr(archive.tempfile, "mkstemp", no_temp)
        with archive.staged_output(fifo) as part:
            assert part == fifo
        assert _temps(tmp_path) == []

    @POSIX
    def test_a_descriptor_holding_a_regular_file_is_written_where_it_is(
            self, tmp_path):
        # `boost export -o /dev/stdout --force > out.tgz`: the descriptor is a
        # regular file, so it read as one to stage beside -- in /dev/fd on
        # macOS, which takes no new file ("cannot write /dev/stdout: No such
        # file or directory"), and beside the redirect's file on Linux.
        out = tmp_path / "out.tgz"
        fd = os.open(str(out), os.O_WRONLY | os.O_CREAT, 0o644)
        try:
            dest = Path("/dev/fd/%d" % fd)
            with archive.staged_output(dest) as part:
                assert part == dest
        finally:
            os.close(fd)
        assert _temps(tmp_path) == []

    @POSIX
    @pytest.mark.parametrize("dest", [
        "/dev/stdout", "/dev/fd/1", "/proc/self/fd/1", "/dev"])
    def test_a_path_under_dev_or_proc_is_written_where_it_is(
            self, monkeypatch, dest):
        # Decided on the path as given: resolving it first is what sent a
        # pipe on Linux (/proc/<pid>/fd/pipe:[N], which does not exist) and
        # a file on macOS (/dev/fd/1) to be staged beside.
        def no_temp(*_a, **_k):
            pytest.fail("a descriptor has no directory to stage in")
        monkeypatch.setattr(archive.tempfile, "mkstemp", no_temp)
        with archive.staged_output(Path(dest)) as part:
            assert part == Path(dest)

    @POSIX
    def test_a_link_that_resolves_under_dev_is_written_where_it_is(
            self, tmp_path, monkeypatch):
        link = tmp_path / "out.tgz"
        monkeypatch.setattr(archive.util, "user_file_target",
                            lambda _p: Path("/dev/fd/1"))

        def no_temp(*_a, **_k):
            pytest.fail("a descriptor has no directory to stage in")
        monkeypatch.setattr(archive.tempfile, "mkstemp", no_temp)
        with archive.staged_output(link) as part:
            assert part == link

    @pytest.mark.parametrize("name", ["devices", "dev2", "procs"])
    def test_a_name_that_only_starts_like_dev_is_staged(self, tmp_path,
                                                        monkeypatch, name):
        monkeypatch.chdir(tmp_path)
        (tmp_path / name).mkdir()
        dest = Path(name) / "out.bin"
        with archive.staged_output(dest) as part:
            assert part != dest
            part.write_bytes(b"new")
        assert (tmp_path / name / "out.bin").read_bytes() == b"new"

    @NOT_ROOT
    def test_an_unwritable_dest_in_a_writable_dir_is_refused(self, tmp_path):
        # Opening it, as export did, was refused; a swap would replace it.
        dest = tmp_path / "out.bin"
        dest.write_bytes(b"old")
        dest.chmod(0o444)
        with pytest.raises(PermissionError) as exc, \
                archive.staged_output(dest):
            pytest.fail("the block must not run")
        assert exc.value.filename == str(dest)
        assert dest.read_bytes() == b"old"
        assert dest.stat().st_mode & 0o777 == 0o444
        assert _temps(tmp_path) == []

    @NOT_ROOT
    def test_a_dir_that_takes_no_new_file_overwrites_in_place(self, tmp_path):
        folder = tmp_path / "ro"
        folder.mkdir()
        dest = folder / "out.bin"
        dest.write_bytes(b"old")
        folder.chmod(0o555)
        try:
            with archive.staged_output(dest) as part:
                assert part == dest
                part.write_bytes(b"new")
        finally:
            folder.chmod(0o755)
        assert dest.read_bytes() == b"new"

    def test_a_temp_that_fails_for_another_reason_is_not_in_place(
            self, tmp_path, monkeypatch):
        # A full disk is no reason to truncate OUT in place: only a directory
        # that refuses a new file (PermissionError) takes that path.
        dest = tmp_path / "out.bin"
        dest.write_bytes(b"old")

        def full(*_a, **_k):
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(archive.tempfile, "mkstemp", full)
        with pytest.raises(OSError, match="No space"), \
                archive.staged_output(dest):
            pytest.fail("the block must not run")
        assert dest.read_bytes() == b"old"

    @NOT_ROOT
    def test_no_room_for_a_temp_and_no_dest_raises(self, tmp_path):
        folder = tmp_path / "ro"
        folder.mkdir()
        folder.chmod(0o555)
        try:
            with pytest.raises(PermissionError), \
                    archive.staged_output(folder / "out.bin"):
                pytest.fail("the block must not run")
        finally:
            folder.chmod(0o755)

    @NOT_ROOT
    def test_no_room_for_a_temp_and_an_unwritable_dest_raises(self, tmp_path):
        folder = tmp_path / "ro"
        folder.mkdir()
        dest = folder / "out.bin"
        dest.write_bytes(b"old")
        dest.chmod(0o444)
        folder.chmod(0o555)
        try:
            with pytest.raises(PermissionError), archive.staged_output(dest):
                pytest.fail("the block must not run")
        finally:
            folder.chmod(0o755)
        assert dest.read_bytes() == b"old"


class TestExportError:
    def test_a_file_in_a_source_is_named_as_unreadable(self, tmp_path):
        src = tmp_path / "store" / "alpha"
        bad = src / "refs" / "r1.md"
        err = PermissionError(13, "Permission denied", str(bad))
        e = archive.export_error(err, tmp_path / "out.tar.gz",
                                 [tmp_path / "store" / "zulu", src])
        assert isinstance(e, BoostError)
        assert e.message == "cannot read %s: Permission denied" % paths.tilde(bad)
        assert e.hint == "make it readable, then export again"

    def test_a_file_outside_every_source_is_a_write_failure(self, tmp_path):
        dest = tmp_path / "out.tar.gz"
        err = PermissionError(13, "Permission denied",
                              str(tmp_path / ".boost-x.part"))
        e = archive.export_error(err, dest, [tmp_path / "store" / "alpha"])
        assert e.message == ("cannot write %s: Permission denied"
                             % paths.tilde(dest))
        assert e.hint == "check the output path exists and is writable"

    def test_no_filename_is_a_write_failure(self, tmp_path):
        dest = tmp_path / "out.tar.gz"
        e = archive.export_error(OSError(28, "No space left on device"),
                                 dest, [tmp_path])
        assert e.message == ("cannot write %s: No space left on device"
                             % paths.tilde(dest))

    def test_a_sibling_named_like_a_source_is_not_inside_it(self, tmp_path):
        # `alpha-2` starts with the text `alpha` and is still not under it.
        dest = tmp_path / "out.tar.gz"
        err = PermissionError(13, "Permission denied",
                              str(tmp_path / "alpha-2" / "SKILL.md"))
        e = archive.export_error(err, dest, [tmp_path / "alpha"])
        assert e.message.startswith("cannot write ")


class TestWriteExport:
    def test_a_missing_parent_is_a_write_failure_naming_out(self, tmp_path):
        src = tmp_path / "alpha"
        src.mkdir()
        (src / "SKILL.md").write_text("x\n", encoding="utf-8")
        dest = tmp_path / "no-such-dir" / "out.tar.gz"
        with pytest.raises(BoostError) as ei:
            archive.write_export(dest, "# Boostfile\n", {"alpha": src}, False)
        assert ei.value.message.startswith("cannot write %s: "
                                           % paths.tilde(dest))
        assert ei.value.hint == "check the output path exists and is writable"

    def test_writes_the_boostfile_then_each_source(self, tmp_path):
        src = tmp_path / "alpha"
        (src / "refs").mkdir(parents=True)
        (src / "SKILL.md").write_text("x\n", encoding="utf-8")
        (src / "refs" / "a.md").write_text("a\n", encoding="utf-8")
        dest = tmp_path / "out.tar.gz"
        archive.write_export(dest, "# Boostfile\n", {"alpha": src}, False)
        with tarfile.open(str(dest)) as tf:
            names = tf.getnames()
            assert names[0] == archive.BOOSTFILE
            assert tf.extractfile(archive.BOOSTFILE).read() == b"# Boostfile\n"
        assert set(names) == {"Boostfile", "alpha", "alpha/SKILL.md",
                              "alpha/refs", "alpha/refs/a.md"}
        assert _temps(tmp_path) == []
        with tarfile.open(str(dest)) as tf:
            boostfile = tf.getmember(archive.BOOSTFILE)
        assert boostfile.mode == 0o644
        assert boostfile.size == len(b"# Boostfile\n")
        assert (boostfile.uid, boostfile.gid, boostfile.uname) == (0, 0, "")
        assert boostfile.mtime > 0

    def test_a_zip_holds_the_boostfile_then_each_source(self, tmp_path):
        src = tmp_path / "alpha"
        (src / "refs").mkdir(parents=True)
        (src / "SKILL.md").write_text("x\n", encoding="utf-8")
        (src / "refs" / "a.md").write_text("a\n", encoding="utf-8")
        dest = tmp_path / "out.zip"
        archive.write_export(dest, "# Boostfile\n", {"beta": src}, True)
        with zipfile.ZipFile(str(dest)) as zf:
            # Boostfile first, then the source's files. Their order is the
            # sorted Paths', and Windows compares paths case-insensitively
            # (refs/ before SKILL.md there, after it on POSIX).
            names = zf.namelist()
            assert names[0] == "Boostfile"
            assert sorted(names[1:]) == ["beta/SKILL.md", "beta/refs/a.md"]
            assert zf.read("Boostfile") == b"# Boostfile\n"
            assert zf.read("beta/refs/a.md") == b"a\n"
            assert all(i.compress_type == zipfile.ZIP_DEFLATED
                       for i in zf.infolist())
        assert _temps(tmp_path) == []
