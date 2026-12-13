# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Archive-format helpers for `boost export`, and for the archives `boost
import` is handed.

Kept out of commands/pkg.py (thin CLI glue) so the mutation gate, which only
targets boost_cli/core, covers the format-inference and member-normalization
logic `boost export` depends on, and the sniffing that tells `boost import`
what kind of file it was given.
"""
from __future__ import annotations

import io
import stat
import tarfile
import zipfile
from pathlib import Path
from typing import IO

from . import util

#: The manifest `boost export` writes first into every archive.
BOOSTFILE = "Boostfile"


def resolve_export_format(out_path: str | None, zip_flag: bool) -> tuple[bool, str | None]:
    """Decide zip vs. tar.gz for `boost export` from `--zip` and `-o`'s suffix.

    `--zip` alone used to decide the archive format even when `-o` named a
    contradicting extension: `-o x.zip` with no `--zip` wrote a gzip tarball
    named `.zip` (and file(1) called it exactly that), with no warning either
    way. When `--zip` is absent, a recognized extension on `out_path`
    (`.zip`, or `.tar.gz`/`.tgz`) now decides the format instead. When
    `--zip` is given, it still wins — an explicit flag is not silently
    overridden by a filename — but a recognized extension that contradicts it
    produces a warning naming what will actually be written. An unrecognized
    extension (or no `-o` at all) leaves `zip_flag` as the only signal.

    Returns ``(use_zip, warning)``; ``warning`` is ``None`` when nothing needs
    saying.
    """
    if not out_path:
        return zip_flag, None
    name = Path(out_path).name.lower()
    is_zip_suffix = name.endswith(".zip")
    is_tar_suffix = name.endswith((".tar.gz", ".tgz"))
    if zip_flag:
        if is_tar_suffix:
            return True, ("%s looks like a tar archive but --zip was passed — "
                          "writing a .zip anyway" % out_path)
        return True, None
    if is_zip_suffix:
        return True, None
    return False, None


def normalize_tar_member(tarinfo: tarfile.TarInfo) -> tarfile.TarInfo:
    """`tarfile.add` filter: zero uid/gid, blank uname/gname on every member.

    `tarfile.add`'s default filter copies the real filesystem owner onto each
    member, so an export built as one user and extracted as root left a
    root-owned Boostfile (built from a bare `TarInfo`, uid/gid 0 and
    uname/gname "" by construction) sitting beside user-owned skill files —
    and leaked the builder's username into every archive along the way.
    Applying this to every member, the hand-built Boostfile included, makes
    `boost export`'s tar archives deterministic and free of local-account
    metadata.
    """
    tarinfo.uid = 0
    tarinfo.gid = 0
    tarinfo.uname = ""
    tarinfo.gname = ""
    return tarinfo


def boostfile_zipinfo(date_time: tuple[int, int, int, int, int, int]) -> zipfile.ZipInfo:
    """`ZipInfo` for a zip export's Boostfile member, mode 0o644 not 0o600.

    `ZipFile.writestr` given a bare member name (as `boost export` used to
    pass) builds its own `ZipInfo` internally, and leaves `external_attr` at
    the zipfile module's default of `0o600 << 16` — inconsistent with the
    0o644 skill files `ZipFile.write` adds alongside it from their real disk
    permissions in the same archive.
    """
    zi = zipfile.ZipInfo(BOOSTFILE, date_time)
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.external_attr = (0o644 | stat.S_IFREG) << 16
    return zi


def export_path(out: Path | None, stamp: str, use_zip: bool) -> Path:
    """Where `boost export` writes: ``out``, or the dated default name.

    The default, ``boost-skills-<stamp>.tar.gz`` (``.zip`` with ``use_zip``),
    lands in the working directory when there is no ``-o``, and *inside*
    ``out`` when ``out`` is an existing directory, as ``cp f dir/`` does.
    That case used to be opened as the archive itself: "d already exists —
    pass --force to overwrite", then with --force "cannot write d: Is a
    directory". ``--force`` now applies to the file inside it.
    """
    name = Path("boost-skills-%s%s" % (stamp, ".zip" if use_zip else ".tar.gz"))
    if out is None:
        return name
    return out / name if out.is_dir() else out


def export_archive_format(src: Path | bytes) -> str | None:
    """``"tar"`` or ``"zip"`` when ``src`` is an archive `boost export` wrote.

    ``src`` is a path, or bytes already read from one that cannot be read
    twice (standard input). Recognised by its top-level Boostfile, which
    export writes first. A tarball is read only as far as its first member:
    a gzip stream has no index, so looking further means inflating the whole
    archive, and export puts nothing else first. A zip lists its members in a
    central directory, so the whole list is read. Anything else — another
    archive, a text file, a damaged or missing path — is None and never an
    exception: this only picks which error `boost import` and `boost bundle
    install` print.

    A path that is not a regular file is None without being opened. The
    caller has read it already, and a named pipe it drained has no writer
    left, so a second open waits for one forever.
    """
    try:
        if isinstance(src, bytes):
            return _archive_format(io.BytesIO(src))
        if not src.is_file():
            return None
        with src.open("rb") as f:
            return _archive_format(f)
    except (OSError, EOFError, ValueError, tarfile.TarError, zipfile.BadZipFile):
        return None


def _archive_format(f: IO[bytes]) -> str | None:
    """:func:`export_archive_format` over an open, seekable binary file."""
    if zipfile.is_zipfile(f):
        with zipfile.ZipFile(f) as zf:
            return "zip" if BOOSTFILE in zf.namelist() else None
    f.seek(0)   # is_zipfile reads from the end, and leaves the position there
    with tarfile.open(fileobj=f, mode="r:*") as tf:
        first = tf.next()
    return "tar" if first is not None and first.name == BOOSTFILE else None


#: The folder macOS Finder's Compress writes beside the one it zipped,
#: holding resource-fork shadows (``__MACOSX/pdf/._SKILL.md``). Never part of
#: the skill, so never a second root and never extracted.
FINDER_FORKS = "__MACOSX/"


def skill_package(src: Path) -> str | None:
    """The folder a skill package at ``src`` holds, or None if it is not one.

    A skill package is a zip whose every entry sits under one top-level
    folder, with ``SKILL.md`` directly in it: what skill-creator's
    ``package_skill.py`` writes as a ``.skill`` file (each entry prefixed with
    the skill folder) and what Claude.ai hands a user to download. Decided by
    the entries, not the suffix. ``__MACOSX/`` entries are left out of the
    question (:data:`FINDER_FORKS`). Anything else — another archive, a text
    file, a damaged or missing path — is None and never an exception, as
    :func:`export_archive_format` is, and a path that is not a regular file
    is never opened.
    """
    names = _zip_names(src)
    if not names:
        return None
    top = names[0].split("/", 1)[0]
    if "%s/SKILL.md" % top not in names:
        return None
    return top if all(n.startswith(top + "/") for n in names) else None


def _zip_names(src: Path) -> list[str] | None:
    """The entry names of the zip at ``src``, Finder's forks left out.

    None when ``src`` is not a regular file or not a readable zip.
    """
    try:
        if not src.is_file():
            return None
        with zipfile.ZipFile(src) as zf:     # BadZipFile for anything else
            names = zf.namelist()
    except (OSError, EOFError, ValueError, zipfile.BadZipFile):
        return None
    return [n for n in names if not n.startswith(FINDER_FORKS)]


def extract_command(path: str, fmt: str) -> str:
    """The shell line that unpacks the export archive at ``path`` into ``DIR``.

    ``fmt`` is what :func:`export_archive_format` said. ``DIR`` is the user's
    to name: tar needs it made first, unzip makes it.
    """
    arg = util.shell_arg(path)
    if fmt == "zip":
        return "unzip %s -d DIR" % arg
    return "mkdir DIR && tar -xzf %s -C DIR" % arg
