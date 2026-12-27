# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Archive-format helpers for `boost export`, and for the archives `boost
import` is handed.

Kept out of commands/pkg.py (thin CLI glue) so the mutation gate, which only
targets boost_cli/core, covers the format-inference and member-normalization
logic `boost export` depends on, the sniffing that tells `boost import` what
kind of file it was given, and the guarded extraction of a skill package.
"""
from __future__ import annotations

import contextlib
import io
import os
import shutil
import stat
import tarfile
import tempfile
import zipfile
import zlib
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path, PurePath
from typing import IO

from ..errors import BoostError
from . import output, paths, util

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


def write_export(dest: Path, manifest: str, sources: dict[str, Path],
                 use_zip: bool) -> None:
    """Write `boost export`'s archive of ``sources`` to ``dest``, all or nothing.

    ``sources`` maps each archive folder name to the directory packaged under
    it; ``manifest`` is the Boostfile, written first. The archive is built
    beside ``dest`` (:func:`staged_output`) and only a complete one takes its
    place. Writing ``dest`` directly left whatever was done when a store file
    could not be read or Ctrl-C arrived: measured, 101 of 150 skills in a zip
    that passed ``unzip -t`` while its Boostfile listed all 150, a rerun
    refused with "already exists", and under ``--force`` the previous good
    archive gone. An ``OSError`` becomes the :class:`BoostError`
    :func:`export_error` words.
    """
    try:
        with staged_output(dest) as part:
            _write_archive(part, manifest, sources, use_zip)
    except OSError as e:
        raise export_error(e, dest, sources.values()) from e


def _write_archive(path: Path, manifest: str, sources: dict[str, Path],
                   use_zip: bool) -> None:
    """The archive :func:`write_export` describes, written straight to ``path``."""
    if use_zip:
        with zipfile.ZipFile(str(path), "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(boostfile_zipinfo(datetime.now(UTC).timetuple()[:6]),
                        manifest)
            for name, sdir in sources.items():
                for f in sorted(p for p in sdir.rglob("*") if p.is_file()):
                    zf.write(str(f), arcname="%s/%s" % (
                        name, f.relative_to(sdir).as_posix()))
        return
    with tarfile.open(str(path), "w:gz") as tf:
        data = manifest.encode()
        ti = tarfile.TarInfo(BOOSTFILE)
        ti.size = len(data)
        ti.mtime = int(datetime.now(UTC).timestamp())
        ti.mode = 0o644
        tf.addfile(normalize_tar_member(ti), io.BytesIO(data))
        for name, sdir in sources.items():
            tf.add(str(sdir), arcname=name, filter=normalize_tar_member)


#: Where a path names a descriptor or a kernel object, not a file in a
#: directory that a sibling could be written into.
_DEVICE_DIRS = (Path("/dev"), Path("/proc"))


def names_a_device(path: Path) -> bool:
    """Whether ``path``, made absolute but not resolved, is under /dev or /proc.

    ``/dev/stdout``, ``/dev/fd/3`` and ``/proc/self/fd/1`` are a descriptor
    the shell set up — a pipe, a terminal, or a file opened by ``>`` — and
    :func:`staged_output` writes one where it is, as export always did.
    """
    absolute = Path(os.path.abspath(path))
    return any(absolute.is_relative_to(d) for d in _DEVICE_DIRS)


@contextlib.contextmanager
def staged_output(dest: Path) -> Iterator[Path]:
    """Where to write the new ``dest``; it replaces ``dest`` once the block ends.

    The bytes go to a ``.boost-XXXXXXXX.part`` file beside ``dest`` — the same
    directory, so the swap is one ``os.replace`` — which is removed if the
    block raises anything, Ctrl-C included, leaving ``dest`` as it was. The
    file that takes ``dest``'s place keeps ``dest``'s mode, or gets the
    umask's for a new file, as writing ``dest`` itself would have given it.

    These shapes of ``dest`` keep what writing it directly did:

    * a symlink is written through, to the file it leads to, not replaced
      by a regular file;
    * a descriptor or kernel path (:func:`names_a_device` — ``/dev/stdout``,
      ``/dev/fd/3``, ``/proc/self/fd/1``), or anything else that exists and
      is not a regular file (a fifo), has no sibling to swap in, so it is
      written where it is. A descriptor redirected to a file *is* a regular
      file, and resolving it names ``/dev/fd/1`` on macOS — a directory that
      takes no new file — or a pipe's ``/proc/<pid>/fd/pipe:[N]`` on Linux,
      so this is decided on ``dest`` as given, before anything resolves it;
    * an existing file the user may not write is refused, as opening it was:
      the swap would replace it, read-only or not;
    * an existing writable file in a directory that takes no new file is
      overwritten in place, which ``--force`` always did there — refusing
      it would fail an export that works today.
    """
    target = util.user_file_target(dest)
    if (names_a_device(dest) or names_a_device(target)
            or (target.exists() and not target.is_file())):
        yield dest
        return
    if target.is_file():
        # The PermissionError opening it raised, with nothing written.
        os.close(os.open(str(target), os.O_WRONLY | os.O_APPEND))
    try:
        fd, tmp = tempfile.mkstemp(dir=str(target.parent),
                                   prefix=util.TEMP_PREFIX, suffix=".part")
    except PermissionError:
        # Only a directory refusing a new file: a full disk must not send a
        # --force export to truncate OUT in place.
        if not target.is_file():
            raise
        yield target
        return
    os.close(fd)
    mode = (stat.S_IMODE(target.stat().st_mode) if target.is_file()
            else 0o666 & ~util.current_umask())
    try:
        yield Path(tmp)
        os.chmod(tmp, mode)
        util.replace(tmp, str(target))
    except BaseException:
        with contextlib.suppress(OSError):
            Path(tmp).unlink()
        raise


def export_error(err: OSError, dest: Path, sources) -> BoostError:
    """What to tell the user when ``err`` stopped writing ``dest``.

    An error on a file inside one of ``sources`` — the store copies being
    packaged — is a read failure, and names that file. Everything was once
    "cannot write OUT", with a hint to check the output path, for a store
    file the user could not read and an OUT that was perfectly writable.
    """
    bad = err.filename
    if isinstance(bad, str) and any(PurePath(bad).is_relative_to(s)
                                    for s in sources):
        return BoostError("cannot read %s: %s" % (paths.tilde(bad),
                                                  err.strerror or err),
                          hint="make it readable, then export again")
    return BoostError("cannot write %s: %s" % (paths.tilde(dest),
                                               err.strerror or err),
                      hint="check the output path exists and is writable")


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


#: Caps on what `boost import` extracts from a skill package, so a hostile
#: one cannot exhaust the disk. Generous against real skills — a package is
#: one skill folder, typically tens of files and well under a megabyte — and
#: monkeypatched low in the tests, because a limit nothing reaches is a limit
#: nothing has tested. Entries count Finder's forks too: they are read.
MAX_PACKAGE_ENTRIES = 5000
MAX_PACKAGE_BYTES = 256 * 1024 * 1024

#: General-purpose flag bit 0: the entry is encrypted.
_ENCRYPTED = 0x1

#: Characters no part of an entry's path may hold: those Windows cannot put
#: in a file name, and every control character. On Windows a part with a
#: colon is a drive (``pdf/D:evil.md`` joins to ``D:evil.md``, outside the
#: extraction) or a stream (``SKILL.md:x``); refused on every system, so a
#: package extracts to the same files wherever it is opened.
_NOT_IN_A_NAME = frozenset('<>:"|?*' + "".join(map(chr, range(32))))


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
    return _package_root(_zip_names(src) or [])


def _package_root(names: list[str]) -> str | None:
    """:func:`skill_package` over a zip's entry names, Finder's forks gone."""
    if not names:
        return None
    top = names[0].split("/", 1)[0]
    if "%s/SKILL.md" % top not in names:
        return None
    return top if all(n.startswith(top + "/") for n in names) else None


def skill_zip_tops(src: Path) -> list[str] | None:
    """What sits at the top of a zip that holds a skill but is not a package.

    Sorted top-level names, for the error `boost import` prints for a zip of
    several skill folders, of a skill's files with no folder around them, or
    of a whole repo. None when ``src`` is a skill package, holds no
    ``SKILL.md`` at any depth, or is not a readable zip.
    """
    names = _zip_names(src)
    if not names or _package_root(names) is not None:
        return None
    if not any(n.rsplit("/", 1)[-1] == "SKILL.md" for n in names):
        return None
    return sorted({n.split("/", 1)[0] for n in names})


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


def extract_skill_package(src: Path, dest: Path, shown: str) -> Path:
    """Extract the skill package at ``src`` into ``dest``; return its folder.

    ``dest`` is an empty directory boost made, and ``shown`` is how the user
    named ``src``: the messages repeat it, and each hint's unzip names
    ``src`` itself, a path it can open where ``shown`` may be a `file://`
    URL. Every entry is checked before anything is written
    (:func:`_checked_entries`), and the archive never chooses a destination:
    each path is joined from the parts checked there, so a ``..``, an
    absolute name or a link refuses the whole package rather than being
    rewritten, as ``ZipFile.extract`` quietly would. Finder's ``__MACOSX/``
    forks are skipped. A file keeps an exec bit it was stored with, as unzip
    would leave it, and nothing more: setuid and the like are not carried.

    A damaged archive, an unsupported compression method, a stream that
    fails its checksum — every way zipfile can refuse — is a
    :class:`BoostError`, never a crash report.
    """
    folder: str | None = None
    try:
        with zipfile.ZipFile(src) as zf:
            entries = zf.infolist()
            folder = _package_root([e.filename for e in entries
                                    if not e.filename.startswith(FINDER_FORKS)])
            if folder is None:
                raise BoostError("%s is not a skill package" % shown)
            manual = _by_hand(src, folder)
            for entry, parts in _checked_entries(entries, shown, dest,
                                                 manual):
                _write_entry(zf, entry, dest.joinpath(*parts))
            return dest / folder
    except (OSError, EOFError, ValueError, RuntimeError, zlib.error,
            zipfile.BadZipFile) as exc:
        again = ("; if it still fails, " + _by_hand(src, folder)
                 if folder else "")
        raise BoostError("cannot extract %s: %s" % (shown, exc),
                         hint="download it again" + again) from exc


def _checked_entries(entries: list[zipfile.ZipInfo], shown: str, dest: Path,
                     manual: str) -> list[tuple[zipfile.ZipInfo, list[str]]]:
    """The entries of package ``shown`` to write, each with its path parts.

    Raises naming the first entry that is not a plain relative path (or
    whose parts, joined onto ``dest``, would leave it), a link or other
    special file, or encrypted, and when the package is over
    :data:`MAX_PACKAGE_ENTRIES` or :data:`MAX_PACKAGE_BYTES`. The size is the
    one each entry declares: zipfile never yields more than that from an
    entry, and a stream longer than it declared fails its checksum, so the
    declared total bounds what is written. ``manual`` is :func:`_by_hand`
    for the package, the hint where boost will not extract it but unzip can.
    """
    if len(entries) > MAX_PACKAGE_ENTRIES:
        raise _too_big(shown, "%d entries" % len(entries),
                       "%d" % MAX_PACKAGE_ENTRIES, manual)
    kept: list[tuple[zipfile.ZipInfo, list[str]]] = []
    total = 0
    for entry in entries:
        name = entry.filename
        if name.startswith(FINDER_FORKS):
            continue
        parts = name.removesuffix("/").split("/")
        ftype = stat.S_IFMT(entry.external_attr >> 16)
        if ("\\" in name or not _NOT_IN_A_NAME.isdisjoint(name)
                or any(p in ("", ".", "..") for p in parts)
                or _outside(dest, parts)):
            raise _refused(shown, name, "is not a plain path inside its folder")
        if ftype == stat.S_IFLNK:
            raise _refused(shown, name, "is a symbolic link")
        if ftype not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise _refused(shown, name, "is not a regular file or folder")
        if entry.flag_bits & _ENCRYPTED:
            raise _refused(shown, name, "is encrypted",
                           hint="boost takes no passwords: " + manual)
        total += entry.file_size
        kept.append((entry, parts))
    if total > MAX_PACKAGE_BYTES:
        raise _too_big(shown, "%s unpacked" % util.human_size(total),
                       util.human_size(MAX_PACKAGE_BYTES), manual)
    return kept


def _outside(dest: PurePath, parts: list[str]) -> bool:
    """Whether ``parts`` joined onto ``dest`` no longer sit under ``dest``.

    A lexical comparison: it reads no disk and resolves nothing. What it
    catches is the join itself, where ``joinpath`` lets an absolute part, or
    one naming another drive, replace everything before it. A ``..`` part
    still compares as inside and no link is followed; the checks on each
    entry in :func:`_checked_entries` are what refuse those.
    """
    return not dest.joinpath(*parts).is_relative_to(dest)


def _write_entry(zf: zipfile.ZipFile, entry: zipfile.ZipInfo,
                 target: Path) -> None:
    """Write one checked entry of ``zf`` to ``target``, never over a file."""
    if entry.is_dir():
        target.mkdir(parents=True, exist_ok=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    # "x": a second entry of the same name is an error, not an overwrite.
    with zf.open(entry) as data, target.open("xb") as f:
        shutil.copyfileobj(data, f)
    os.chmod(target, 0o755 if entry.external_attr >> 16 & 0o111 else 0o644)


def _refused(shown: str, name: str, why: str,
             hint: str | None = None) -> BoostError:
    """The error for an entry of package ``shown`` that refuses it all."""
    return BoostError("%s is a skill package, but its entry %s %s — nothing "
                      "was extracted" % (shown, output.plain(name), why),
                      hint=hint)


def _too_big(shown: str, size: str, cap: str, manual: str) -> BoostError:
    """The error for a package over one of the caps; ``manual`` the way past."""
    return BoostError("%s is a skill package of %s, over the %s boost "
                      "extracts — nothing was extracted" % (shown, size, cap),
                      hint="if you trust it, " + manual)


def _by_hand(src: Path, folder: str) -> str:
    """The two steps that import the package at ``src`` without boost.

    Unzip the file itself, by its path (what `_import_file_error` names
    too), then import the ``folder`` that unpacks.
    """
    return "extract it yourself (`%s`), then `boost import %s`" % (
        extract_command(str(src), "zip"),
        util.shell_arg("DIR/" + output.plain(folder)))


@contextlib.contextmanager
def extracted_package(src: Path, shown: str) -> Iterator[Path]:
    """The skill package at ``src``, extracted for the length of the block.

    Yields the folder it holds. The extraction sits in the skill store as a
    ``.boost-XXXXXXXX`` staging dir: the same filesystem the import copies
    into, a name every store scan skips, and the one
    ``store.stale_temps`` sweeps if a killed import leaves it. It is removed
    on the way out whether the extraction or the block succeeded or not, so
    nothing may record its path — the caller records the store copy.
    """
    store = paths.store_dir()
    try:
        store.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(dir=store, prefix=util.TEMP_PREFIX))
    except OSError as exc:
        block = paths.refuses_writes(store)
        raise BoostError(
            "cannot extract %s into %s (%s)%s"
            % (shown, paths.tilde(store), exc.strerror or exc,
               ": " + paths.not_writable(store, block) if block else ""),
            hint="%s, then re-run" % paths.write_remedy(block) if block
            else None, wrap=True) from exc
    try:
        yield extract_skill_package(src, tmp, shown)
    finally:
        with contextlib.suppress(OSError):
            util.rmtree(tmp)


def extract_command(path: str, fmt: str) -> str:
    """The shell line that unpacks the export archive at ``path`` into ``DIR``.

    ``fmt`` is what :func:`export_archive_format` said. ``DIR`` is the user's
    to name: tar needs it made first, unzip makes it.
    """
    arg = util.shell_arg(path)
    if fmt == "zip":
        return "unzip %s -d DIR" % arg
    return "mkdir DIR && tar -xzf %s -C DIR" % arg
