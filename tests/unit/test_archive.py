# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: boost_cli/core/archive.py — export archive-format helpers."""
from __future__ import annotations

import contextlib
import io
import os
import stat
import sys
import tarfile
import threading
import zipfile
from pathlib import Path

import pytest

from boost_cli.core import archive, util


class TestResolveExportFormat:
    def test_no_out_path_zip_flag_true(self):
        assert archive.resolve_export_format(None, True) == (True, None)

    def test_no_out_path_zip_flag_false(self):
        assert archive.resolve_export_format(None, False) == (False, None)

    def test_zip_suffix_without_flag_infers_zip(self):
        # This is the reported bug: `-o byname.zip` with no `--zip` used to
        # write a gzip tarball named `.zip`.
        assert archive.resolve_export_format("byname.zip", False) == (True, None)

    def test_tar_gz_suffix_without_flag_infers_tar(self):
        assert archive.resolve_export_format("out.tar.gz", False) == (False, None)

    def test_tgz_suffix_without_flag_infers_tar(self):
        assert archive.resolve_export_format("out.tgz", False) == (False, None)

    def test_unrecognized_suffix_without_flag_keeps_default(self):
        assert archive.resolve_export_format("out.bin", False) == (False, None)

    def test_matching_zip_suffix_and_flag_no_warning(self):
        assert archive.resolve_export_format("byflag.zip", True) == (True, None)

    def test_contradicting_tar_suffix_with_zip_flag_warns_but_honors_flag(self):
        use_zip, warning = archive.resolve_export_format("byflag.tar.gz", True)
        assert use_zip is True
        assert warning is not None
        assert "byflag.tar.gz" in warning

    def test_unrecognized_suffix_with_zip_flag_no_warning(self):
        assert archive.resolve_export_format("out.bin", True) == (True, None)

    def test_case_insensitive_suffix_matching(self):
        assert archive.resolve_export_format("OUT.ZIP", False) == (True, None)

    def test_directory_component_ignored_suffix_from_basename_only(self):
        assert archive.resolve_export_format("some.dir/out.zip", False) == (
            True, None)


class TestNormalizeTarMember:
    def test_zeroes_uid_gid_and_blanks_names(self):
        ti = tarfile.TarInfo("brainstorming/SKILL.md")
        ti.uid = 501
        ti.gid = 20
        ti.uname = "jonny"
        ti.gname = "staff"
        result = archive.normalize_tar_member(ti)
        assert result is ti
        assert ti.uid == 0
        assert ti.gid == 0
        assert ti.uname == ""
        assert ti.gname == ""

    def test_leaves_mode_and_name_untouched(self):
        ti = tarfile.TarInfo("Boostfile")
        ti.mode = 0o644
        archive.normalize_tar_member(ti)
        assert ti.mode == 0o644
        assert ti.name == "Boostfile"


class TestBoostfileZipinfo:
    def test_name_and_compression(self):
        zi = archive.boostfile_zipinfo((2026, 1, 2, 3, 4, 5))
        assert zi.filename == "Boostfile"
        assert zi.compress_type == zipfile.ZIP_DEFLATED
        assert zi.date_time == (2026, 1, 2, 3, 4, 5)

    def test_mode_is_0o644_not_the_zipfile_default_0o600(self):
        zi = archive.boostfile_zipinfo((2026, 1, 2, 3, 4, 5))
        mode = (zi.external_attr >> 16) & 0o777
        assert mode == 0o644
        assert stat.S_ISREG(zi.external_attr >> 16)


class TestExportPath:
    """Where `boost export` writes: OUT, the default name, or that name in OUT."""

    def test_no_out_is_the_dated_tarball_in_the_cwd(self):
        assert archive.export_path(None, "20261207", False) == Path(
            "boost-skills-20261207.tar.gz")

    def test_no_out_with_zip_is_the_dated_zip(self):
        assert archive.export_path(None, "20261207", True) == Path(
            "boost-skills-20261207.zip")

    def test_an_out_that_is_not_a_directory_is_used_as_given(self, tmp_path):
        out = tmp_path / "mine.bin"
        assert archive.export_path(out, "20261207", True) == out
        out.write_bytes(b"old")     # an existing file is overwritten, not entered
        assert archive.export_path(out, "20261207", True) == out

    def test_a_directory_out_holds_the_default_name(self, tmp_path):
        # `-o d` of an existing dir was opened as the archive itself: "d
        # already exists", then with --force "cannot write d: Is a directory".
        assert archive.export_path(tmp_path, "20261207", False) == (
            tmp_path / "boost-skills-20261207.tar.gz")
        assert archive.export_path(tmp_path, "20261207", True) == (
            tmp_path / "boost-skills-20261207.zip")


def _tar(path, members):
    with tarfile.open(str(path), "w:gz") as tf:
        for name in members:
            data = b"x\n"
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return path


def _zip(path, members):
    with zipfile.ZipFile(str(path), "w", zipfile.ZIP_DEFLATED) as zf:
        for name in members:
            zf.writestr(name, "x\n")
    return path


class TestExportArchiveFormat:
    """Whether a file is an archive `boost export` wrote, and which kind."""

    def test_a_tarball_led_by_a_boostfile_is_tar(self, tmp_path):
        p = _tar(tmp_path / "exp.tar.gz", ["Boostfile", "alpha/SKILL.md"])
        assert archive.export_archive_format(p) == "tar"

    def test_a_tarball_whose_first_member_is_not_the_boostfile_is_not(
            self, tmp_path):
        p = _tar(tmp_path / "x.tar.gz", ["alpha/SKILL.md", "Boostfile"])
        assert archive.export_archive_format(p) is None

    def test_a_nested_boostfile_does_not_count(self, tmp_path):
        p = _tar(tmp_path / "x.tar.gz", ["sub/Boostfile"])
        assert archive.export_archive_format(p) is None

    def test_an_empty_tarball_is_not(self, tmp_path):
        p = _tar(tmp_path / "x.tar.gz", [])
        assert archive.export_archive_format(p) is None

    def test_a_zip_holding_a_boostfile_is_zip(self, tmp_path):
        p = _zip(tmp_path / "exp.zip", ["Boostfile", "alpha/SKILL.md"])
        assert archive.export_archive_format(p) == "zip"

    def test_a_zip_without_a_boostfile_is_not(self, tmp_path):
        p = _zip(tmp_path / "x.zip", ["alpha/SKILL.md"])
        assert archive.export_archive_format(p) is None

    def test_a_text_file_is_not(self, tmp_path):
        p = tmp_path / "Boostfile"
        p.write_text("skill fx:alpha\n" * 100, encoding="utf-8")
        assert archive.export_archive_format(p) is None

    def test_a_truncated_tarball_is_not_and_does_not_raise(self, tmp_path):
        whole = _tar(tmp_path / "w.tar.gz", ["Boostfile"]).read_bytes()
        p = tmp_path / "cut.tar.gz"
        p.write_bytes(whole[:20])
        assert archive.export_archive_format(p) is None

    def test_a_corrupt_zip_is_not_and_does_not_raise(self, tmp_path):
        whole = bytearray(_zip(tmp_path / "w.zip", ["Boostfile"]).read_bytes())
        # The end record survives, so is_zipfile says yes; the central
        # directory it points at does not, so opening it raises BadZipFile.
        start = int.from_bytes(whole[-22:][16:20], "little")
        whole[start:start + 4] = b"\0\0\0\0"
        p = tmp_path / "bad.zip"
        p.write_bytes(bytes(whole))
        assert archive.export_archive_format(p) is None

    def test_a_zip_that_fails_to_open_is_not_and_does_not_raise(
            self, tmp_path, monkeypatch):
        # Up to Python 3.13 is_zipfile reads only the end record and says yes
        # to the file above; 3.14 also checks the central directory and says
        # no. Forcing the yes reaches the open that raises, on every version.
        whole = bytearray(_zip(tmp_path / "w.zip", ["Boostfile"]).read_bytes())
        start = int.from_bytes(whole[-22:][16:20], "little")
        whole[start:start + 4] = b"\0\0\0\0"
        p = tmp_path / "bad.zip"
        p.write_bytes(bytes(whole))
        monkeypatch.setattr(archive.zipfile, "is_zipfile", lambda _f: True)
        assert archive.export_archive_format(p) is None

    def test_a_missing_path_and_a_directory_are_not(self, tmp_path):
        assert archive.export_archive_format(tmp_path / "gone.tar.gz") is None
        assert archive.export_archive_format(tmp_path) is None

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX named pipes")
    def test_a_named_pipe_is_not_and_is_never_opened(self, tmp_path):
        # Its caller already drained it; a second open has no writer to
        # wait for and blocked `boost bundle install` forever.
        fifo = tmp_path / "bf"
        os.mkfifo(fifo)
        got, stalled = _within(lambda: archive.export_archive_format(fifo),
                               fifo)
        assert not stalled, "export_archive_format opened the FIFO"
        assert got is None

    @pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privilege")
    def test_a_symlink_to_an_export_is_read_through(self, tmp_path):
        p = _tar(tmp_path / "exp.tar.gz", ["Boostfile", "alpha/SKILL.md"])
        link = tmp_path / "link.tar.gz"
        link.symlink_to(p)
        assert archive.export_archive_format(link) == "tar"

    def test_bytes_already_read_are_recognised(self, tmp_path):
        # Standard input is read once; the sniff runs on what was read.
        tar = _tar(tmp_path / "exp.tar.gz", ["Boostfile", "a/SKILL.md"])
        zp = _zip(tmp_path / "exp.zip", ["Boostfile", "a/SKILL.md"])
        assert archive.export_archive_format(tar.read_bytes()) == "tar"
        assert archive.export_archive_format(zp.read_bytes()) == "zip"

    def test_bytes_of_anything_else_are_not(self, tmp_path):
        other_tar = _tar(tmp_path / "o.tar.gz", ["a/SKILL.md", "Boostfile"])
        other_zip = _zip(tmp_path / "o.zip", ["a/SKILL.md"])
        for data in (b"", b"# caf\xe9\nskill fx:alpha\n", b"\x1f\x8b\x08junk",
                     other_tar.read_bytes(), other_zip.read_bytes()):
            assert archive.export_archive_format(data) is None


def _within(fn, fifo, seconds=5.0):
    """``fn()``'s result, and whether it was still blocked after ``seconds``.

    A blocked open of ``fifo`` is released by opening its write end (each
    open, zip's then tar's), so a regression fails the test rather than
    hanging the worker.
    """
    result: list = []
    t = threading.Thread(target=lambda: result.append(fn()), daemon=True)
    t.start()
    t.join(seconds)
    stalled = t.is_alive()
    for _ in range(50):
        if not t.is_alive():
            break
        with contextlib.suppress(OSError):   # ENXIO: no reader yet
            os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        t.join(0.1)
    return (result[0] if result else None), stalled


class TestExtractCommand:
    """The shell line that unpacks an export archive into DIR."""

    def test_tar(self):
        assert archive.extract_command("exp.tar.gz", "tar") == (
            "mkdir DIR && tar -xzf exp.tar.gz -C DIR")

    def test_zip(self):
        assert archive.extract_command("exp.zip", "zip") == (
            "unzip exp.zip -d DIR")

    def test_the_path_is_quoted_for_the_shell(self):
        quoted = util.shell_arg("my exp.zip")
        assert quoted != "my exp.zip"
        assert archive.extract_command("my exp.zip", "zip") == (
            "unzip %s -d DIR" % quoted)
        assert archive.extract_command("my exp.zip", "tar") == (
            "mkdir DIR && tar -xzf %s -C DIR" % quoted)


class TestSkillPackage:
    """The folder a skill package holds: one top-level dir with SKILL.md in it.

    What skill-creator's ``package_skill.py`` writes (each entry prefixed
    with the skill folder) and what Claude.ai hands a user to download.
    """

    def test_a_folder_with_its_skill_md_is_a_package(self, tmp_path):
        p = _zip(tmp_path / "pdf.skill",
                 ["pdf/SKILL.md", "pdf/scripts/fill.py", "pdf/ref/forms.md"])
        assert archive.skill_package(p) == "pdf"

    def test_directory_entries_do_not_change_the_answer(self, tmp_path):
        # `zip -r` writes `pdf/` and `pdf/scripts/` entries; package_skill.py
        # writes files only. The root comes from the paths either way.
        p = _zip(tmp_path / "pdf.zip",
                 ["pdf/", "pdf/SKILL.md", "pdf/scripts/", "pdf/scripts/a.py"])
        assert archive.skill_package(p) == "pdf"

    def test_finder_resource_forks_are_not_a_second_root(self, tmp_path):
        # macOS Finder's Compress adds __MACOSX/ beside the folder it zipped.
        p = _zip(tmp_path / "pdf.zip",
                 ["pdf/SKILL.md", "__MACOSX/pdf/._SKILL.md", "__MACOSX/"])
        assert archive.skill_package(p) == "pdf"

    def test_the_suffix_does_not_decide(self, tmp_path):
        p = _zip(tmp_path / "anything.bin", ["pdf/SKILL.md"])
        assert archive.skill_package(p) == "pdf"

    @pytest.mark.parametrize("members", [
        ["pdf/SKILL.md", "docx/SKILL.md"],          # two skills
        ["pdf/SKILL.md", "README.md"],               # a file beside the folder
        ["SKILL.md", "ref.md"],                      # no folder at all
        ["pdf/sub/SKILL.md", "pdf/README.md"],       # SKILL.md not at its top
        ["pdf/README.md"],                           # no SKILL.md
        ["pdf", "pdf/SKILL.md"],                     # a file named as the folder
        ["Boostfile", "alpha/SKILL.md"],             # boost's own export
        ["__MACOSX/pdf/SKILL.md"],                   # only resource forks
        [],
    ])
    def test_anything_else_is_not(self, tmp_path, members):
        assert archive.skill_package(_zip(tmp_path / "x.zip", members)) is None

    def test_a_tarball_of_a_skill_folder_is_not(self, tmp_path):
        p = _tar(tmp_path / "pdf.tar.gz", ["pdf/SKILL.md"])
        assert archive.skill_package(p) is None

    def test_a_text_file_a_missing_path_and_a_directory_are_not(self, tmp_path):
        text = tmp_path / "notes.skill"
        text.write_text("pdf/SKILL.md\n", encoding="utf-8")
        assert archive.skill_package(text) is None
        assert archive.skill_package(tmp_path / "gone.skill") is None
        assert archive.skill_package(tmp_path) is None

    def test_a_corrupt_zip_is_not_and_does_not_raise(self, tmp_path):
        # The end record survives; the central directory it points at does
        # not, so opening it raises BadZipFile.
        whole = bytearray(_zip(tmp_path / "w.zip", ["pdf/SKILL.md"]).read_bytes())
        start = int.from_bytes(whole[-22:][16:20], "little")
        whole[start:start + 4] = b"\0\0\0\0"
        p = tmp_path / "bad.zip"
        p.write_bytes(bytes(whole))
        assert archive.skill_package(p) is None

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX named pipes")
    def test_a_named_pipe_is_not_and_is_never_opened(self, tmp_path):
        fifo = tmp_path / "pkg.skill"
        os.mkfifo(fifo)
        got, stalled = _within(lambda: archive.skill_package(fifo), fifo)
        assert not stalled, "skill_package opened the FIFO"
        assert got is None
