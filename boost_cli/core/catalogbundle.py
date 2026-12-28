# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""A portable catalogue bundle: everything `boost tap` produces, minus the clone.

WHY THIS EXISTS. `boost tap --defaults` is the slowest thing a new install does,
and almost none of the cost is the part anyone needs. Measured on a real
machine with **459 registries tapped**: the shallow clones are **12 GB**, while
the catalogue they produce — the JSON boost actually searches — is **101.1 MB**,
and **11.1 MB** gzipped. Search works from that catalogue with no clone present
at all.

So the expensive artifact is not the valuable one, and the valuable one fits in
an email. This module packs it.

WHAT IS DELIBERATELY NOT IN IT.

* The **derived indexes**. `rag_index.json`, `rag_postings.sqlite` and
  `rag_vectors.sqlite` are 3.8 GB of that machine's 3.9 GB cache directory, and
  they rebuild from the catalogue in seconds. Vectors additionally are only
  meaningful inside the embedding space that produced them, which is why
  `dense.export_shard` carries provider/model/dim/commit and `import_shard`
  refuses a mismatch. This format carries none of that and must not pretend to:
  shards are the reviewed path for vectors.
* The **repositories**. A bundle makes a catalogue searchable, not installable —
  `install` copies files out of a clone. Every tap's URL rides in the manifest
  precisely so the receiving machine can clone the one repo it ends up wanting,
  instead of all 459 up front.

The archive is a gzipped tar of `manifest.json` plus `catalog/<safe_name>.json`,
one per tap, byte-identical to what `catalog.build_cache` wrote.

SECURITY. A bundle is a file people send each other, which makes it untrusted
input in the most ordinary way there is, and tar member names are the classic
path-traversal vector. Extraction here never lets the archive choose a
destination: member names are validated, then the bytes are written to a path
this module builds from the basename. See `_safe_members`.
"""
from __future__ import annotations

import gzip
import json
import os
import tarfile
import tempfile
import time
import zlib
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from ..errors import BoostError
from . import config, paths, registry, util

#: Bump when the layout changes incompatibly. An importer that cannot say what
#: it is looking at cannot refuse anything.
BUNDLE_FORMAT = 1

MANIFEST_NAME = "manifest.json"
#: Every catalogue file lives under this prefix; anything else is refused.
CATALOG_PREFIX = "catalog/"

#: Caps, so a hostile archive cannot exhaust the disk. Both are generous
#: against real data — the 459-tap export is 460 members and its largest
#: catalogue file is 14 MB — and both are monkeypatched low in the tests,
#: because a limit nothing ever reaches is a limit nothing has tested.
MAX_MEMBERS = 5000
MAX_MEMBER_BYTES = 256 * 1024 * 1024

#: Schemes `registry.parse_spec` gives a tap cloned from a real remote. A
#: local-directory tap's URL is `str(Path.resolve())` instead — none of these
#: — and only ever resolves on the machine that tapped it.
_REMOTE_URL_SCHEMES = ("http://", "https://", "git@", "ssh://")


#: What reading a damaged or cut-off bundle raises. ``EOFError`` is gzip's
#: answer to a file that stops early, and is not an ``OSError``.
_UNREADABLE = (tarfile.TarError, OSError, EOFError, zlib.error)

_FRESH_COPY = ("get a fresh copy, or re-export it with "
               "`boost catalog --export <file>`")


def _is_local_url(url: str) -> bool:
    """True if `url` names a directory on this machine, not a clonable remote.

    A bundle ships this row's URL "precisely so the receiving machine can
    clone" (module docstring) — a promise a local path cannot keep once it
    is sent elsewhere. Callers use this to flag the row rather than silently
    shipping a path that only means something here.
    """
    return bool(url) and not url.startswith(_REMOTE_URL_SCHEMES)


def export_bundle(dest: Path) -> dict:
    """Pack every tapped registry's catalogue into ``dest``. Returns stats.

    Driven by the **tap list**, not by a scan of the cache directory, and that
    is what keeps the derived indexes out rather than any filename filter: a
    file only becomes a candidate by being named ``<safe_name>.json`` for a
    configured tap, so ``rag_vectors.sqlite`` is never considered in the first
    place. It also means a stale catalogue left behind by an untapped registry
    is not exported. An earlier revision carried an ``_is_catalogue_file``
    predicate for this and never called it — dead code that made the
    accompanying test pass for a reason that had nothing to do with the filter.

    A configured tap with no cache file yet is **skipped, not fatal**: taps are
    built one at a time, and refusing to export the other 458 because one is
    mid-build would make this unusable exactly when it is most wanted. The
    skipped names come back in the stats so the caller can say so.

    Exporting nothing raises instead, because an empty bundle is
    indistinguishable from a working one until someone imports it.
    """
    dest = Path(dest)
    taps = registry.list_taps()
    packed: list[dict] = []
    skipped: list[str] = []
    entries = 0

    for tap in taps:
        cache_file = paths.cache_dir() / ("%s.json" % tap.safe_name)
        if not cache_file.is_file():
            skipped.append(tap.name)
            continue
        try:
            data = json.loads(cache_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            skipped.append(tap.name)
            continue
        count = len(data.get("skills") or [])
        entries += count
        packed.append({"name": tap.name, "url": tap.url,
                       "curated": tap.curated,
                       "local": _is_local_url(tap.url),
                       "commit": str(data.get("commit") or ""),
                       "entries": count,
                       "file": "%s.json" % tap.safe_name})

    if not packed:
        raise BoostError(
            "nothing to export — no tapped registry has a built catalogue",
            hint=config.setup_hint("tap a registry first, e.g. with"))

    manifest = {
        "format": BUNDLE_FORMAT,
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "taps": packed,
        "entries": entries,
    }

    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(dest, "w:gz") as tar:
            _add_bytes(tar, MANIFEST_NAME,
                       json.dumps(manifest, indent=1).encode("utf-8"))
            for row in packed:
                src = paths.cache_dir() / row["file"]
                tar.add(str(src), arcname=CATALOG_PREFIX + row["file"])
    except OSError as exc:
        raise BoostError("cannot write bundle %s: %s" % (dest, exc)) from exc

    return {"path": str(dest), "taps": len(packed), "entries": entries,
            "skipped": skipped, "bytes": dest.stat().st_size}


def _add_bytes(tar: tarfile.TarFile, name: str, data: bytes) -> None:
    """Add an in-memory file to ``tar`` (used for the manifest)."""
    import io
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mtime = 0          # reproducible: same catalogue, same bytes
    tar.addfile(info, io.BytesIO(data))


def read_manifest(src: Path) -> dict:
    """The manifest of ``src``, without extracting anything else."""
    src = Path(src)
    if not src.is_file():
        raise BoostError("no such bundle: %s" % src)
    try:
        with tarfile.open(src, "r:gz") as tar:
            member = tar.getmember(MANIFEST_NAME)
            if not member.isfile():
                raise BoostError("bundle manifest is not a file: %s" % src)
            handle = tar.extractfile(member)
            if handle is None:
                raise BoostError("bundle manifest is unreadable: %s" % src)
            manifest = json.loads(handle.read().decode("utf-8"))
    except KeyError as exc:
        raise BoostError(
            "%s is not a boost catalogue bundle (no %s)" % (src, MANIFEST_NAME),
            hint="create one with `boost catalog --export <file>`") from exc
    except _UNREADABLE as exc:
        raise BoostError("cannot read bundle %s: %s" % (src, exc)) from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise BoostError("bundle manifest is malformed: %s" % exc) from exc
    return _validate_manifest(manifest)


def _malformed(why: str) -> BoostError:
    return BoostError("bundle manifest is malformed: %s" % why,
                      hint="re-export it with `boost catalog --export <file>`")


def _validate_manifest(manifest: object) -> dict:
    """``manifest`` if its shape is one import and --show can trust, or raise.

    The manifest is as untrusted as the archive. Checked once, before anything
    is written: a ``taps`` row that was a string used to crash the config
    merge at rc 70 *after* its catalogue file had landed in the cache, leaving
    a file no tap owned.
    """
    if not isinstance(manifest, dict):
        raise _malformed("expected an object, got %s" % type(manifest).__name__)
    taps = manifest.get("taps")
    if taps is not None and not isinstance(taps, list):
        raise _malformed("`taps` must be a list, got %s" % type(taps).__name__)
    for i, row in enumerate(taps or []):
        if not isinstance(row, dict):
            raise _malformed("taps[%d] must be an object, got %s"
                             % (i, type(row).__name__))
        name = row.get("name")
        if not isinstance(name, str) or not name:
            raise _malformed("taps[%d] needs a non-empty string `name`" % i)
        if not isinstance(row.get("url", ""), str):
            raise _malformed("taps[%d].url must be a string" % i)
        if not isinstance(row.get("commit") or "", str):
            raise _malformed("taps[%d].commit must be a string" % i)
    entries = manifest.get("entries")
    if entries is not None and (not isinstance(entries, int)
                                or isinstance(entries, bool)):
        raise _malformed("`entries` must be an integer")
    if not isinstance(manifest.get("generated", ""), str):
        raise _malformed("`generated` must be a string")
    return manifest


def manifest_files(manifest: dict) -> set[str]:
    """The catalogue leaves ``manifest`` accounts for: ``<safe_name>.json``.

    Derived from each tap's *name* by the rule `registry.Tap.cache_file`
    uses, never from the row's own ``file`` field — the manifest is as
    untrusted as the archive, and trusting it would let a row claim
    ``discovery.json``. :data:`paths.INTERNAL_CACHE_FILES` are left out
    even when a tap name produces one.
    """
    out: set[str] = set()
    for row in manifest.get("taps") or []:
        name = row.get("name") if isinstance(row, dict) else None
        if isinstance(name, str) and name:
            leaf = registry.Tap(name=name, url="").safe_name + ".json"
            if leaf not in paths.INTERNAL_CACHE_FILES:
                out.add(leaf)
    return out


def _safe_members(tar: tarfile.TarFile,
                  allowed: set[str] | None = None) -> list[tarfile.TarInfo]:
    """The catalogue members of ``tar``, or raise naming what was rejected.

    The archive never chooses a destination. A member is accepted only when it
    is a regular file directly under ``catalog/`` whose name is a plain
    basename — no separators, no ``..``, no leading ``/``, no symlink or device
    entry — and the caller then writes it to a path built from that basename.
    Validating the name and *also* discarding it is deliberate: a check that
    feeds its input forward is one refactor away from being decorative.

    A safe name is still not enough: the destination is boost's cache dir,
    which also holds its own indexes. A leaf in
    :data:`paths.INTERNAL_CACHE_FILES` is refused outright (a bundle carrying
    ``discovery.json`` replaced the discovery index and crashed `discover`),
    and with ``allowed`` given, so is any leaf no manifest tap accounts for.
    """
    members = tar.getmembers()
    if len(members) > MAX_MEMBERS:
        raise BoostError(
            "bundle has %d members, over the %d cap"
            % (len(members), MAX_MEMBERS),
            hint="this is not a catalogue export — check where it came from")

    picked: list[tarfile.TarInfo] = []
    for member in members:
        if member.name == MANIFEST_NAME:
            continue
        if not member.isfile():
            # Symlinks and hardlinks are how an archive writes outside its own
            # tree without any name containing "..".
            raise BoostError(
                "bundle contains a non-regular entry: %s" % member.name,
                hint="a catalogue bundle holds only JSON files")
        if not member.name.startswith(CATALOG_PREFIX):
            raise BoostError(
                "bundle contains an entry outside %s: %s"
                % (CATALOG_PREFIX, member.name))
        leaf = member.name[len(CATALOG_PREFIX):]
        if (not leaf or leaf != Path(leaf).name or leaf.startswith(".")
                or "/" in leaf or "\\" in leaf or not leaf.endswith(".json")):
            raise BoostError(
                "bundle contains an unsafe member name: %s" % member.name)
        if leaf in paths.INTERNAL_CACHE_FILES:
            raise BoostError(
                "bundle member %s would overwrite boost's own %s"
                % (member.name, leaf),
                hint="a catalogue bundle holds only tap catalogues")
        if allowed is not None and leaf not in allowed:
            raise BoostError(
                "bundle member %s belongs to no tap in its manifest"
                % member.name,
                hint="re-export the bundle with `boost catalog --export`")
        if member.size > MAX_MEMBER_BYTES:
            raise BoostError(
                "bundle member %s is %d bytes, over the %d cap"
                % (member.name, member.size, MAX_MEMBER_BYTES))
        picked.append(member)
    return picked


def _conflicts(rows: list[dict]) -> list[dict]:
    """The manifest ``rows`` whose cache file belongs to another repository.

    Matched on the clone directory (`registry.dir_key`), which is what names
    the cache file, and on the source. A row or a tap with no URL is unknown,
    not a conflict: the field is optional in a manifest.
    """
    held: dict[str, list[registry.Tap]] = {}
    for tap in registry.list_taps():
        held.setdefault(registry.dir_key(tap.name), []).append(tap)
    out = []
    for row in rows:
        url = row.get("url", "")
        here = held.get(registry.dir_key(row["name"]), [])
        if url and here and not any(
                not t.url or registry.same_source(t.url, url) for t in here):
            out.append({"name": row["name"], "url": url,
                        "held_by": here[0].name, "held_url": here[0].url})
    return out


def _landing(target: Path, taps: list[registry.Tap]) -> Path:
    """Where a bundled catalogue for ``target`` goes on this machine.

    The cache file of the tap that holds the directory, in that tap's
    spelling: a bundle's `Acme__Kit.json` for a configured `acme/kit` was
    written beside `acme__kit.json` on a case-sensitive disk, read by nothing.
    """
    held = [t.cache_file for t in taps if t.owns_cache_file
            and registry.dir_key(t.name) == registry.name_key(target.stem)]
    # By name: Windows paths compare equal in any case, so `target in held`
    # kept the bundle's spelling there.
    return next((h for h in held if h.name == target.name),
                next(iter(held), target))


def _count(value: object) -> int:
    """An entry count from the manifest: untrusted, so anything else is 0."""
    return value if type(value) is int else 0


@contextmanager
def _reading(src: Path) -> Iterator[None]:
    """Report a failed read of ``src`` as the bundle's fault.

    Wrapped round the reads alone, so an ``OSError`` from writing the staging
    files (a full disk) is not blamed on a bundle that is fine.
    """
    try:
        yield
    except _UNREADABLE as exc:
        raise BoostError("cannot read bundle %s: %s" % (src, exc)) from exc


def _stage(src: Path, manifest: dict, staged: list[tuple[Path, Path]]) -> None:
    """Copy every catalogue of ``src`` to a temp file beside its destination,
    raising unless the whole bundle is sound.

    Appends ``(temp, destination)`` to ``staged``, which the caller removes
    whatever happens. Nothing is moved here: a half-downloaded bundle used to
    import as a success whose taps had no items, because a member that was
    missing or was not JSON was only met by the next search. Temp files, not
    memory: a member may be :data:`MAX_MEMBER_BYTES`. A failed write raises
    ``OSError``, a failed read ``BoostError`` (:func:`_reading`).
    """
    with _reading(src):
        raw = gzip.open(src)  # noqa: SIM115 -- closed below
    with raw:
        with _reading(src):
            tar = tarfile.open(fileobj=raw, mode="r:")  # noqa: SIM115 -- `raw` is
            members = _safe_members(tar, manifest_files(manifest))
        for member in members:
            with _reading(src):
                handle = tar.extractfile(member)
            if handle is None:      # not reachable for a regular file
                continue
            # The destination is built here, from the basename, so the
            # archive cannot influence it even if a check above is wrong.
            target = paths.cache_dir() / Path(member.name).name
            fd, tmp = tempfile.mkstemp(dir=str(target.parent),
                                       prefix=util.TEMP_PREFIX,
                                       suffix=".tmp")
            staged.append((Path(tmp), target))
            with os.fdopen(fd, "wb") as f:
                while True:
                    with _reading(src):
                        chunk = handle.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
        # gzip checks its CRC only at the end of the stream, which reading
        # the members does not reach.
        with _reading(src):
            while raw.read(1 << 20):
                pass

    leaves = {target.name for _tmp, target in staged}
    for row in manifest.get("taps") or []:
        if registry.Tap(name=row["name"], url="").safe_name + ".json" not in leaves:
            raise BoostError("bundle has no catalogue for tap %s" % row["name"],
                             hint=_FRESH_COPY)
    for tmp_path, target in staged:
        try:
            sound = isinstance(json.loads(tmp_path.read_text(encoding="utf-8")),
                               dict)
        except (ValueError, RecursionError):
            sound = False
        if not sound:
            raise BoostError("bundle catalogue %s%s is damaged"
                             % (CATALOG_PREFIX, target.name), hint=_FRESH_COPY)


def import_bundle(src: Path) -> dict:
    """Restore a catalogue bundle into this machine. Returns stats.

    **Merges, never replaces.** The receiving machine may already have taps of
    its own, and silently dropping them would be a worse outcome than the slow
    tap this feature exists to avoid. A tap already configured keeps its
    existing entry; its catalogue file is overwritten, which is the point —
    unless that tap is another repository (:func:`_conflicts`). Its catalogue
    would then list items its clone does not have, so the row is skipped and
    named in ``conflicts`` while the rest of the bundle is imported.

    **All or nothing.** The whole bundle is read and checked before any of it
    is written (:func:`_stage`), so a damaged one changes nothing.

    Stats include ``local_added``: names of newly-added taps whose URL was a
    directory on the *exporting* machine (see `_is_local_url`). The catalogue
    still searches fine, but `boost update` on one of these will fail once the
    sender's path is gone — the caller is expected to say so.
    """
    src = Path(src)
    manifest = read_manifest(src)

    fmt = manifest.get("format")
    if fmt != BUNDLE_FORMAT:
        raise BoostError(
            "bundle format %r is not supported (this boost reads %d)"
            % (fmt, BUNDLE_FORMAT),
            hint="upgrade boost, or re-export the bundle with this version")

    rows = manifest.get("taps") or []
    conflicts = _conflicts(rows)
    skipped = manifest_files({"taps": conflicts})
    paths.require_dirs()
    written = 0
    staged: list[tuple[Path, Path]] = []
    try:
        _stage(src, manifest, staged)
        taps = registry.list_taps()
        for tmp, target in staged:
            if target.name not in skipped:
                util.replace(str(tmp), str(_landing(target, taps)))
                written += 1
    except OSError as exc:
        raise BoostError("cannot write the catalogue cache: %s" % exc) from exc
    finally:
        for tmp, _target in staged:
            with suppress(OSError):
                tmp.unlink(missing_ok=True)

    added = 0
    local_added: list[str] = []

    def merge(cfg: dict) -> None:
        # Under config.mutate, on a fresh read: counted here, so a rerun
        # after a crash or a race never double-counts what is already there.
        nonlocal added
        added = 0
        local_added.clear()
        existing = cfg.get("taps") or []
        if not isinstance(existing, list):
            existing = []
        # By clone directory, not by name: `acme__kit` over a configured
        # `acme/kit` would be a second row for one clone and one cache file.
        known = {registry.dir_key(t["name"]) for t in existing
                 if isinstance(t, dict) and isinstance(t.get("name"), str)}
        for row in rows:
            name = row.get("name")
            if not name or registry.dir_key(name) in known:
                continue
            existing.append({"name": name, "url": row.get("url", ""),
                             "curated": bool(row.get("curated"))})
            known.add(registry.dir_key(name))
            added += 1
            # Flagged at export time (`_is_local_url`), not re-derived here:
            # a manifest from an older boost simply carries no "local" key,
            # and a missing flag must read as "unknown", never as
            # "confirmed remote".
            if row.get("local"):
                local_added.append(name)
        cfg["taps"] = existing
    config.mutate(merge)

    names = {c["name"] for c in conflicts}
    left_out = sum(_count(r.get("entries")) for r in rows if r["name"] in names)
    return {"path": str(src), "taps": len(rows),
            "added": added, "files": written,
            "entries": max(0, _count(manifest.get("entries")) - left_out),
            "generated": manifest.get("generated", ""),
            "local_added": local_added, "conflicts": conflicts}
