# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: boost_cli/core/archive.py — export archive-format helpers."""
from __future__ import annotations

import contextlib
import io
import os
import re
import stat
import sys
import tarfile
import threading
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from boost_cli.core import archive, output, paths, util
from boost_cli.errors import BoostError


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


def _pkg(path, members):
    """A zip of ``members``: ``(name, data)`` or ``(name, data, mode)``.

    ``mode`` is the full st_mode stored in the entry, as zip(1) and
    package_skill.py store it; a name ending in ``/`` is a directory entry.
    """
    with zipfile.ZipFile(str(path), "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data, *mode in members:
            zi = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            if mode:
                zi.external_attr = mode[0] << 16
            zf.writestr(zi, data)
    return path


def _patch_central(path, offset, value, size):
    """Overwrite a field of the first central-directory header of ``path``."""
    raw = bytearray(path.read_bytes())
    at = raw.index(b"PK\x01\x02") + offset
    raw[at:at + size] = value.to_bytes(size, "little")
    path.write_bytes(bytes(raw))
    return path


_SKILL = b"---\nname: pdf\ndescription: Use when testing.\n---\n\n# pdf\n"


class TestSkillZipTops:
    """What a zip that holds a skill, but not as a package, holds at its top."""

    def test_several_skill_folders_are_listed_sorted(self, tmp_path):
        p = _zip(tmp_path / "x.zip", ["pdf/SKILL.md", "docx/SKILL.md",
                                      "__MACOSX/pdf/._SKILL.md"])
        assert archive.skill_zip_tops(p) == ["docx", "pdf"]

    def test_a_skill_with_no_folder_around_it(self, tmp_path):
        p = _zip(tmp_path / "x.zip", ["SKILL.md", "ref/a.md", "ref/b.md"])
        assert archive.skill_zip_tops(p) == ["SKILL.md", "ref"]

    def test_a_repo_with_skills_deeper_down(self, tmp_path):
        p = _zip(tmp_path / "x.zip", ["repo-main/README.md",
                                      "repo-main/skills/pdf/SKILL.md"])
        assert archive.skill_zip_tops(p) == ["repo-main"]

    @pytest.mark.parametrize("members", [
        ["pdf/SKILL.md", "pdf/ref.md"],             # a package: it imports
        ["docs/README.md", "notes/NOT-SKILL.md"],   # no SKILL.md anywhere
        ["docs/SKILL.md.bak", "x/SKILL.mdx"],
        [],
    ])
    def test_anything_else_is_none(self, tmp_path, members):
        assert archive.skill_zip_tops(_zip(tmp_path / "x.zip", members)) is None

    def test_a_non_zip_is_none(self, tmp_path):
        p = _tar(tmp_path / "x.tar.gz", ["a/SKILL.md", "b/SKILL.md"])
        assert archive.skill_zip_tops(p) is None
        assert archive.skill_zip_tops(tmp_path / "gone.zip") is None


class TestExtractSkillPackage:
    """Extraction refuses before it writes, and writes only what it checked."""

    def test_the_folder_is_extracted_and_returned(self, tmp_path):
        # The deep entry first: package_skill.py writes no directory
        # entries, so each file's parents are made as it is written.
        src = _pkg(tmp_path / "pdf.skill", [
            ("pdf/ref/deep/forms.md", b"forms\n"),
            ("pdf/SKILL.md", _SKILL),
            ("pdf/ref/deep/more.md", b"more\n"),
            ("__MACOSX/pdf/._SKILL.md", b"fork"),
        ])
        dest = tmp_path / "out"
        dest.mkdir()
        got = archive.extract_skill_package(src, dest, "pdf.skill")
        assert got == dest / "pdf"
        assert (got / "SKILL.md").read_bytes() == _SKILL
        assert (got / "ref" / "deep" / "forms.md").read_bytes() == b"forms\n"
        assert (got / "ref" / "deep" / "more.md").read_bytes() == b"more\n"
        # Finder's forks are not part of the skill.
        assert sorted(p.name for p in dest.iterdir()) == ["pdf"]

    def test_directory_entries_are_made_as_directories(self, tmp_path):
        # zip(1) stores a directory's mode with its type bits; a writer that
        # stores none leaves them zero. Both are directories.
        src = _pkg(tmp_path / "pdf.zip", [
            ("pdf/", b"", stat.S_IFDIR | 0o755), ("pdf/SKILL.md", _SKILL),
            ("pdf/assets/", b""),
        ])
        dest = tmp_path / "out"
        dest.mkdir()
        archive.extract_skill_package(src, dest, "pdf.zip")
        assert (dest / "pdf" / "assets").is_dir()
        assert sorted(p.name for p in (dest / "pdf").iterdir()) == [
            "SKILL.md", "assets"]

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
    def test_an_executable_keeps_its_exec_bit_and_nothing_else_gains_one(
            self, tmp_path):
        src = _pkg(tmp_path / "pdf.skill", [
            ("pdf/SKILL.md", _SKILL, stat.S_IFREG | 0o644),
            ("pdf/run.sh", b"#!/bin/sh\n", stat.S_IFREG | 0o755),
            ("pdf/setuid", b"x", stat.S_IFREG | 0o4777),
            ("pdf/shared", b"x", stat.S_IFREG | 0o666),
            ("pdf/group-x", b"x", stat.S_IFREG | 0o650),
            ("pdf/plain", b"x"),          # no Unix mode stored at all
        ])
        dest = tmp_path / "out"
        dest.mkdir()
        got = archive.extract_skill_package(src, dest, "pdf.skill")
        modes = {p.name: stat.S_IMODE(p.stat().st_mode) for p in got.iterdir()}
        assert modes == {"SKILL.md": 0o644, "run.sh": 0o755,
                         "setuid": 0o755, "shared": 0o644, "group-x": 0o755,
                         "plain": 0o644}

    def test_a_second_entry_of_the_same_name_is_refused_not_written_over(
            self, tmp_path):
        with pytest.warns(UserWarning, match="Duplicate name"):
            src = _pkg(tmp_path / "pdf.skill", [
                ("pdf/SKILL.md", _SKILL), ("pdf/SKILL.md", b"replaced\n")])
        dest = tmp_path / "out"
        dest.mkdir()
        with pytest.raises(BoostError) as e:
            archive.extract_skill_package(src, dest, "pdf.skill")
        assert e.value.message.startswith("cannot extract pdf.skill: ")
        assert (dest / "pdf" / "SKILL.md").read_bytes() == _SKILL

    def test_a_file_that_is_not_a_package_is_refused(self, tmp_path):
        src = _pkg(tmp_path / "two.zip", [("a/SKILL.md", _SKILL),
                                          ("b/SKILL.md", _SKILL)])
        with pytest.raises(BoostError) as e:
            archive.extract_skill_package(src, tmp_path, "two.zip")
        assert e.value.message == "two.zip is not a skill package"

    @pytest.mark.parametrize("bad", [
        "pdf/../../evil.md", "pdf/../pdf2/x.md", "pdf/./x.md", "pdf//x.md",
        "pdf/a\\..\\..\\x.md", "pdf/..",
        # On Windows each of these joins to a drive-relative path outside
        # the extraction (`D:evil.md`), or names a stream or no file at all;
        # refused everywhere, so a package means the same on every system.
        "pdf/D:evil.md", "pdf/D:/Windows/x", "pdf/SKILL.md:hidden",
        "pdf/a<b", "pdf/a>b", "pdf/a\"b", "pdf/a|b", "pdf/a?b", "pdf/a*b",
    ])
    def test_an_entry_that_is_not_a_plain_path_refuses_it_all(self, tmp_path,
                                                             bad):
        src = _pkg(tmp_path / "pdf.skill", [("pdf/SKILL.md", _SKILL),
                                            (bad, b"x")])
        dest = tmp_path / "out"
        dest.mkdir()
        with pytest.raises(BoostError) as e:
            archive.extract_skill_package(src, dest, "pdf.skill")
        # On Windows zipfile reads a backslash back as `/` (its os.sep), so
        # `pdf/a\\..` arrives as `pdf/a/..`: refused all the same.
        assert e.value.message == (
            "pdf.skill is a skill package, but its entry %s is not a plain "
            "path inside its folder — nothing was extracted"
            % bad.replace(os.sep, "/"))
        assert list(dest.iterdir()) == []

    def test_an_ordinary_name_with_spaces_and_punctuation_extracts(
            self, tmp_path):
        # The refusals stop at what Windows cannot hold: a space, brackets,
        # `#&'+,;=@` and non-ASCII letters are all file names everywhere.
        names = ["My Notes (v2).md", "a#b&c'd+e,f;g=h@i.md", "résumé.md",
                 "[draft] ~x~.md"]
        src = _pkg(tmp_path / "pdf.skill", [("pdf/SKILL.md", _SKILL)] + [
            ("pdf/ref/" + n, n.encode()) for n in names])
        dest = tmp_path / "out"
        dest.mkdir()
        got = archive.extract_skill_package(src, dest, "pdf.skill")
        assert sorted(p.name for p in (got / "ref").iterdir()) == sorted(names)
        for n in names:
            assert (got / "ref" / n).read_bytes() == n.encode()

    @pytest.mark.parametrize("code", [0x01, 0x09, 0x1f])
    def test_a_control_character_in_an_entry_refuses_it_all(self, tmp_path,
                                                            code):
        bad = "pdf/a%sb" % chr(code)
        src = _pkg(tmp_path / "pdf.skill", [("pdf/SKILL.md", _SKILL),
                                            (bad, b"x")])
        dest = tmp_path / "out"
        dest.mkdir()
        with pytest.raises(BoostError) as e:
            archive.extract_skill_package(src, dest, "pdf.skill")
        assert e.value.message == (
            "pdf.skill is a skill package, but its entry %s is not a plain "
            "path inside its folder — nothing was extracted"
            % output.plain(bad))
        assert list(dest.iterdir()) == []

    def test_a_drive_as_the_folder_refuses_it_all(self, tmp_path):
        # One root holding SKILL.md is a package, even when the root is `D:`.
        src = _pkg(tmp_path / "pdf.skill", [("D:/SKILL.md", _SKILL)])
        dest = tmp_path / "out"
        dest.mkdir()
        with pytest.raises(BoostError) as e:
            archive.extract_skill_package(src, dest, "pdf.skill")
        assert e.value.message == (
            "pdf.skill is a skill package, but its entry D:/SKILL.md is not a "
            "plain path inside its folder — nothing was extracted")
        assert list(dest.iterdir()) == []

    @pytest.mark.parametrize("dest, parts, outside", [
        # What Path.joinpath does with a drive or an absolute part: the
        # part wins, and the join lands outside the extraction.
        (PureWindowsPath("C:/u/.boost-x"), ["pdf", "D:evil.md"], True),
        (PureWindowsPath("C:/u/.boost-x"), ["pdf", "D:", "Windows"], True),
        (PureWindowsPath("C:/u/.boost-x"), ["pdf", "C:/Windows"], True),
        (PurePosixPath("/u/.boost-x"), ["pdf", "/etc/passwd"], True),
        (PureWindowsPath("C:/u/.boost-x"), ["pdf", "SKILL.md"], False),
        (PurePosixPath("/u/.boost-x"), ["pdf", "ref", "a.md"], False),
    ])
    def test_a_join_that_leaves_the_extraction_is_caught(self, dest, parts,
                                                         outside):
        # The last check before a path is used, whatever the system does
        # with a name the part checks did not foresee.
        assert archive._outside(dest, parts) is outside

    def test_the_join_check_refuses_what_the_name_checks_let_through(
            self, monkeypatch):
        # With the character refusals gone, `pdf/D:evil.md` passes every
        # check on its parts. Onto a POSIX destination it is kept, so on a
        # Windows one the join, where the drive replaces the destination, is
        # the only thing left to refuse it.
        monkeypatch.setattr(archive, "_NOT_IN_A_NAME", frozenset())
        skill = zipfile.ZipInfo("pdf/SKILL.md")
        evil = zipfile.ZipInfo("pdf/D:evil.md")
        kept = archive._checked_entries([skill, evil], "pdf.skill",
                                        PurePosixPath("/u/.boost-x"), "-")
        assert kept == [(skill, ["pdf", "SKILL.md"]),
                        (evil, ["pdf", "D:evil.md"])]
        with pytest.raises(BoostError) as e:
            archive._checked_entries([skill, evil], "pdf.skill",
                                     PureWindowsPath("C:/u/.boost-x"), "-")
        assert e.value.message == (
            "pdf.skill is a skill package, but its entry pdf/D:evil.md is not "
            "a plain path inside its folder — nothing was extracted")
        assert e.value.hint is None

    @pytest.mark.parametrize("ftype, what", [
        (stat.S_IFLNK, "a symbolic link"),
        (stat.S_IFIFO, "not a regular file or folder"),
        (stat.S_IFCHR, "not a regular file or folder"),
    ])
    def test_a_link_or_device_entry_refuses_it_all(self, tmp_path, ftype,
                                                   what):
        src = _pkg(tmp_path / "pdf.skill", [
            ("pdf/SKILL.md", _SKILL),
            ("pdf/key", b"/Users/someone/.ssh/id_ed25519", ftype | 0o777),
        ])
        dest = tmp_path / "out"
        dest.mkdir()
        with pytest.raises(BoostError) as e:
            archive.extract_skill_package(src, dest, "pdf.skill")
        assert e.value.message == (
            "pdf.skill is a skill package, but its entry pdf/key is %s — "
            "nothing was extracted" % what)
        assert list(dest.iterdir()) == []

    def test_the_entry_cap_holds_at_n_and_refuses_n_plus_one(
            self, tmp_path, monkeypatch):
        monkeypatch.setattr(archive, "MAX_PACKAGE_ENTRIES", 3)
        ok = _pkg(tmp_path / "ok.skill", [
            ("pdf/SKILL.md", _SKILL), ("pdf/a", b"a"),
            ("__MACOSX/pdf/._a", b"f")])          # forks count: they are read
        dest = tmp_path / "ok"
        dest.mkdir()
        archive.extract_skill_package(ok, dest, "ok.skill")
        big = _pkg(tmp_path / "big.skill", [
            ("pdf/SKILL.md", _SKILL), ("pdf/a", b"a"), ("pdf/b", b"b"),
            ("__MACOSX/pdf/._a", b"f")])
        out = tmp_path / "big"
        out.mkdir()
        with pytest.raises(BoostError) as e:
            archive.extract_skill_package(big, out, "big.skill")
        assert e.value.message == (
            "big.skill is a skill package of 4 entries, over the 3 boost "
            "extracts — nothing was extracted")
        # The command names the file, not how it was spelled (a `file://`
        # URL, say), so unzip can open it.
        assert e.value.hint == (
            "if you trust it, extract it yourself (`unzip %s -d DIR`), then "
            "`boost import DIR/pdf`" % util.shell_arg(str(big)))
        assert list(out.iterdir()) == []

    def test_the_size_cap_holds_at_n_and_refuses_n_plus_one(
            self, tmp_path, monkeypatch):
        size = len(_SKILL) + 4
        monkeypatch.setattr(archive, "MAX_PACKAGE_BYTES", size)
        ok = _pkg(tmp_path / "ok.skill", [("pdf/SKILL.md", _SKILL),
                                          ("pdf/a", b"abcd")])
        dest = tmp_path / "ok"
        dest.mkdir()
        archive.extract_skill_package(ok, dest, "ok.skill")
        big = _pkg(tmp_path / "big.skill", [("pdf/SKILL.md", _SKILL),
                                            ("pdf/a", b"abcde")])
        out = tmp_path / "big"
        out.mkdir()
        with pytest.raises(BoostError) as e:
            archive.extract_skill_package(big, out, "big.skill")
        assert e.value.message == (
            "big.skill is a skill package of %s unpacked, over the %s boost "
            "extracts — nothing was extracted"
            % (util.human_size(size + 1), util.human_size(size)))
        assert e.value.hint == (
            "if you trust it, extract it yourself (`unzip %s -d DIR`), then "
            "`boost import DIR/pdf`" % util.shell_arg(str(big)))
        assert list(out.iterdir()) == []

    def test_the_size_cap_is_on_what_unpacks_not_what_is_stored(
            self, tmp_path, monkeypatch):
        # A zip bomb is small on disk and huge unpacked: the cap must count
        # the second. 100,000 zero bytes deflate to about a hundred.
        src = _pkg(tmp_path / "pdf.skill", [("pdf/SKILL.md", _SKILL),
                                            ("pdf/z", b"\0" * 100_000)])
        with zipfile.ZipFile(src) as zf:
            stored = sum(e.compress_size for e in zf.infolist())
            unpacked = sum(e.file_size for e in zf.infolist())
        cap = unpacked // 2
        assert stored < cap < unpacked
        monkeypatch.setattr(archive, "MAX_PACKAGE_BYTES", cap)
        dest = tmp_path / "out"
        dest.mkdir()
        with pytest.raises(BoostError) as e:
            archive.extract_skill_package(src, dest, "pdf.skill")
        assert e.value.message == (
            "pdf.skill is a skill package of %s unpacked, over the %s boost "
            "extracts — nothing was extracted"
            % (util.human_size(unpacked), util.human_size(cap)))
        assert list(dest.iterdir()) == []

    def test_a_size_the_archive_understates_is_never_exceeded(self, tmp_path):
        # The cap reads the sizes the archive declares. zipfile never yields
        # more than that from an entry, and a stream longer than it declared
        # fails its checksum, so the lie is refused rather than written.
        src = _pkg(tmp_path / "pdf.skill", [("pdf/SKILL.md", _SKILL * 50)])
        _patch_central(src, 24, 10, 4)          # uncompressed size: 10 bytes
        dest = tmp_path / "out"
        dest.mkdir()
        with pytest.raises(BoostError) as e:
            archive.extract_skill_package(src, dest, "pdf.skill")
        assert e.value.message.startswith("cannot extract pdf.skill: ")
        assert e.value.hint == (
            "download it again; if it still fails, extract it yourself "
            "(`unzip %s -d DIR`), then `boost import DIR/pdf`"
            % util.shell_arg(str(src)))
        written = dest / "pdf" / "SKILL.md"
        assert not written.exists() or written.stat().st_size <= 10

    def test_an_encrypted_entry_is_refused_before_anything_is_written(
            self, tmp_path):
        src = _pkg(tmp_path / "pdf.skill", [("pdf/SKILL.md", _SKILL),
                                            ("pdf/b", b"b")])
        _patch_central(src, 8, 0x1, 2)          # general-purpose bit 0
        dest = tmp_path / "out"
        dest.mkdir()
        with pytest.raises(BoostError) as e:
            archive.extract_skill_package(src, dest, "pdf.skill")
        assert e.value.message == (
            "pdf.skill is a skill package, but its entry pdf/SKILL.md is "
            "encrypted — nothing was extracted")
        assert e.value.hint == (
            "boost takes no passwords: extract it yourself (`unzip %s -d "
            "DIR`), then `boost import DIR/pdf`" % util.shell_arg(str(src)))
        assert list(dest.iterdir()) == []

    def test_a_file_that_is_no_zip_at_all_says_to_download_it_again(
            self, tmp_path):
        src = tmp_path / "pdf.skill"
        src.write_text("not a zip\n", encoding="utf-8")
        with pytest.raises(BoostError) as e:
            archive.extract_skill_package(src, tmp_path, "pdf.skill")
        assert e.value.message == (
            "cannot extract pdf.skill: File is not a zip file")
        # No folder was read, so there is no `boost import DIR/<folder>`.
        assert e.value.hint == "download it again"

    def test_an_unsupported_compression_is_an_error_not_a_crash(self,
                                                                 tmp_path):
        src = _pkg(tmp_path / "pdf.skill", [("pdf/SKILL.md", _SKILL)])
        _patch_central(src, 10, 99, 2)          # compression method 99
        dest = tmp_path / "out"
        dest.mkdir()
        with pytest.raises(BoostError) as e:
            archive.extract_skill_package(src, dest, "pdf.skill")
        assert e.value.message.startswith("cannot extract pdf.skill: ")

    def test_a_path_in_the_messages_is_quoted_for_the_shell(self, tmp_path,
                                                           monkeypatch):
        monkeypatch.setattr(archive, "MAX_PACKAGE_ENTRIES", 1)
        src = _pkg(tmp_path / "my pdf.skill", [("my pdf/SKILL.md", _SKILL),
                                               ("my pdf/a", b"a")])
        with pytest.raises(BoostError) as e:
            archive.extract_skill_package(src, tmp_path, "my pdf.skill")
        assert e.value.hint == (
            "if you trust it, extract it yourself (`unzip %s -d DIR`), then "
            "`boost import %s`" % (util.shell_arg(str(src)),
                                    util.shell_arg("DIR/my pdf")))

    def test_the_messages_name_the_file_as_given_and_unzip_its_path(
            self, tmp_path, monkeypatch):
        # `boost import file:///…/pdf.skill`: the message repeats what the
        # user typed, and the hint's unzip gets a path it can open.
        monkeypatch.setattr(archive, "MAX_PACKAGE_ENTRIES", 1)
        src = _pkg(tmp_path / "pdf.skill", [("pdf/SKILL.md", _SKILL),
                                            ("pdf/a", b"a")])
        shown = src.as_uri()
        with pytest.raises(BoostError) as e:
            archive.extract_skill_package(src, tmp_path, shown)
        assert e.value.message == (
            "%s is a skill package of 2 entries, over the 1 boost extracts "
            "— nothing was extracted" % shown)
        assert e.value.hint == (
            "if you trust it, extract it yourself (`unzip %s -d DIR`), then "
            "`boost import DIR/pdf`" % util.shell_arg(str(src)))


class TestExtractedPackage:
    """The temporary home of an extraction: in the store, gone afterwards."""

    def test_it_lives_in_the_store_as_a_staging_dir_and_is_removed(
            self, sandbox, tmp_path):
        src = _pkg(tmp_path / "pdf.skill", [("pdf/SKILL.md", _SKILL)])
        with archive.extracted_package(src, "pdf.skill") as got:
            assert got.name == "pdf"
            assert (got / "SKILL.md").read_bytes() == _SKILL
            # `.boost-` + tempfile's 8-char token: the name
            # store.stale_temps sweeps if a killed import leaves it.
            assert got.parent.parent == paths.store_dir()
            assert re.fullmatch(r"\.boost-[a-z0-9_]{8}", got.parent.name)
        assert not got.parent.exists()
        assert list(paths.store_dir().iterdir()) == []

    def test_it_is_removed_when_the_block_raises(self, sandbox, tmp_path):
        src = _pkg(tmp_path / "pdf.skill", [("pdf/SKILL.md", _SKILL)])
        with pytest.raises(RuntimeError), \
                archive.extracted_package(src, "pdf.skill") as got:
            raise RuntimeError("install refused")
        assert not got.parent.exists()

    def test_it_is_removed_when_extraction_refuses(self, sandbox, tmp_path):
        src = _pkg(tmp_path / "pdf.skill", [("pdf/SKILL.md", _SKILL),
                                            ("pdf/../x", b"x")])
        with pytest.raises(BoostError), \
                archive.extracted_package(src, "pdf.skill"):
            pass
        assert list(paths.store_dir().iterdir()) == []

    @pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0,
                        reason="POSIX permissions; root ignores them")
    def test_an_unwritable_store_is_a_boost_error(self, sandbox, tmp_path):
        src = _pkg(tmp_path / "pdf.skill", [("pdf/SKILL.md", _SKILL)])
        store = paths.store_dir()
        store.mkdir(parents=True)
        store.chmod(0o500)
        try:
            with pytest.raises(BoostError) as e, \
                    archive.extracted_package(src, "pdf.skill"):
                pass
        finally:
            store.chmod(0o700)
        assert e.value.message == (
            "cannot extract pdf.skill into %s (Permission denied): %s is not "
            "writable" % (paths.tilde(store), paths.tilde(store)))
        assert e.value.hint == "run `%s`, then re-run" % paths.chmod_command(
            store)
        assert list(store.iterdir()) == []
