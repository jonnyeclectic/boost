# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: a portable catalogue bundle, so a fresh install skips the tap.

`boost tap --defaults` is the slowest thing a new user does, and almost none of
the cost is the part they need. Measured on a real install: **459 tapped
registries** are 12 GB of shallow clones on disk, but the catalogue those clones
produce — the JSON boost actually searches — is **101.1 MB**, and **11.1 MB**
gzipped. Search works from it with no clone present at all; that was checked
before this module was written, against a cache-only HOME, and it returned the
right skill.

So the bundle carries the catalogue and nothing else. Three consequences the
tests below pin:

* The derived indexes are **excluded**. `rag_index.json`, `rag_postings.sqlite`
  and `rag_vectors.sqlite` are 3.8 GB of the 3.9 GB cache directory, they
  rebuild from the catalogue in seconds, and vectors are only valid inside the
  embedding space that made them — `reindex --export-shard` is the reviewed path
  for those, with provenance this format deliberately does not try to carry.
* Import **merges** rather than replaces, because the receiving machine may
  already have taps of its own and losing them silently would be worse than a
  slow tap.
* Extraction treats the archive as **hostile**. A bundle is a file people send
  each other, which makes it an untrusted input in the most ordinary way, and
  tar member names are the classic path-traversal vector.
"""
from __future__ import annotations

import io
import json
import os
import tarfile

import pytest

from boost_cli.core import catalogbundle, config, paths, registry
from boost_cli.errors import BoostError


def _cache(name: str, entries: int = 2, commit: str = "c0ffee") -> None:
    """Write a catalogue cache file the way `catalog.build_cache` does."""
    paths.ensure_dirs()
    safe = name.replace("/", "__")
    skills = [{"name": "s%d" % i, "description": "d%d" % i, "version": "1.0.0",
               "tap": name, "curated": False, "kind": "skill",
               "rel_dir": "s%d" % i, "skill_md": "s%d/SKILL.md" % i,
               "meta": {}, "search_blob": "s%d d%d" % (i, i)}
              for i in range(entries)]
    (paths.cache_dir() / ("%s.json" % safe)).write_text(json.dumps({
        "tap": name, "url": "https://example.test/%s" % name,
        "generated": "2026-08-10T00:00:00Z", "commit": commit,
        "skills": skills}), encoding="utf-8")


def _tapped(*names: str) -> None:
    cfg = config.load()
    cfg["taps"] = [{"name": n, "url": "https://example.test/%s" % n,
                    "curated": False} for n in names]
    config.save(cfg)


class TestExport:
    def test_a_bundle_is_written(self, sandbox, tmp_path):
        _tapped("acme/skills")
        _cache("acme/skills")
        dest = tmp_path / "catalogue.tgz"
        catalogbundle.export_bundle(dest)
        assert dest.exists() and dest.stat().st_size > 0

    def test_it_reports_what_it_packed(self, sandbox, tmp_path):
        _tapped("acme/skills", "other/repo")
        _cache("acme/skills", entries=2)
        _cache("other/repo", entries=3)
        stats = catalogbundle.export_bundle(tmp_path / "c.tgz")
        assert stats["taps"] == 2
        assert stats["entries"] == 5

    def test_the_derived_indexes_are_not_packed(self, sandbox, tmp_path):
        # 3.8 GB of the 3.9 GB cache dir, all of it rebuildable in seconds.
        # Shipping vectors here would also ship them without the provenance
        # `import_shard` refuses a mismatched shard on.
        #
        # This passes because export is driven by the TAP LIST — see the
        # companion test below, which pins that mechanism. An earlier revision
        # of the module carried an `_is_catalogue_file` filter that was never
        # called, and this assertion held with the filter neutered, so on its
        # own it says nothing about why the derived files stay out.
        _tapped("acme/skills")
        _cache("acme/skills")
        for junk in ("rag_index.json", "rag_postings.sqlite",
                     "rag_vectors.sqlite", "_names.txt"):
            (paths.cache_dir() / junk).write_text("x", encoding="utf-8")
        dest = tmp_path / "c.tgz"
        catalogbundle.export_bundle(dest)
        with tarfile.open(dest, "r:gz") as tar:
            names = tar.getnames()
        assert not [n for n in names if "rag_" in n or "_names" in n], names

    def test_only_configured_taps_are_packed(self, sandbox, tmp_path):
        """The actual mechanism, and the one a refactor would break.

        Export names each candidate from a configured tap rather than scanning
        the cache directory, so a catalogue left behind by a registry that was
        untapped is not shipped either — and any future rewrite to a directory
        walk fails here rather than silently re-admitting `rag_vectors.sqlite`.
        """
        _tapped("acme/skills")
        _cache("acme/skills")
        _cache("ghost/untapped")          # on disk, not in the tap list
        dest = tmp_path / "c.tgz"

        stats = catalogbundle.export_bundle(dest)

        assert stats["taps"] == 1
        with tarfile.open(dest, "r:gz") as tar:
            names = tar.getnames()
        assert not [n for n in names if "ghost" in n], names

    def test_a_tap_with_no_cache_file_is_skipped_not_fatal(self, sandbox, tmp_path):
        # A tap can be configured and not yet built. Refusing to export the
        # rest because of it would make the feature unusable mid-setup.
        _tapped("acme/skills", "never/built")
        _cache("acme/skills")
        stats = catalogbundle.export_bundle(tmp_path / "c.tgz")
        assert stats["taps"] == 1
        assert "never/built" in stats["skipped"]

    def test_exporting_nothing_is_refused(self, sandbox, tmp_path):
        # An empty bundle looks like a working one until someone imports it.
        with pytest.raises(BoostError):
            catalogbundle.export_bundle(tmp_path / "c.tgz")


class TestLocalTaps:
    """A local-directory tap's URL only means something on the machine that
    tapped it. Export flags it so a receiver isn't left to find out the hard
    way, from a `boost update` that fails naming a path that was never theirs.
    """

    @staticmethod
    def _tap_local(name: str, local_dir) -> None:
        local_dir.mkdir(exist_ok=True)
        cfg = config.load()
        taps = cfg.get("taps") or []
        taps = [t for t in taps if t.get("name") != name]
        taps.append({"name": name, "url": str(local_dir), "curated": False})
        cfg["taps"] = taps
        config.save(cfg)

    def test_a_local_directory_tap_is_flagged_in_the_manifest(
            self, sandbox, tmp_path):
        self._tap_local("acme/skills", tmp_path / "local-repo")
        _cache("acme/skills")
        dest = tmp_path / "c.tgz"
        catalogbundle.export_bundle(dest)
        taps = catalogbundle.read_manifest(dest)["taps"]
        assert taps[0]["local"] is True

    def test_a_remote_tap_is_not_flagged_local(self, sandbox, tmp_path):
        _tapped("acme/skills")
        _cache("acme/skills")
        dest = tmp_path / "c.tgz"
        catalogbundle.export_bundle(dest)
        taps = catalogbundle.read_manifest(dest)["taps"]
        assert taps[0]["local"] is False

    def test_import_reports_newly_added_local_taps(self, sandbox, tmp_path):
        self._tap_local("acme/skills", tmp_path / "local-repo")
        _cache("acme/skills")
        dest = tmp_path / "c.tgz"
        catalogbundle.export_bundle(dest)
        config.save({"taps": []})
        for path in paths.cache_dir().glob("*.json"):
            path.unlink()

        stats = catalogbundle.import_bundle(dest)

        assert stats["local_added"] == ["acme/skills"]

    def test_a_remote_tap_reports_no_local_additions(self, sandbox, tmp_path):
        _tapped("acme/skills")
        _cache("acme/skills")
        dest = tmp_path / "c.tgz"
        catalogbundle.export_bundle(dest)
        config.save({"taps": []})
        for path in paths.cache_dir().glob("*.json"):
            path.unlink()

        stats = catalogbundle.import_bundle(dest)

        assert stats["local_added"] == []

    def test_reimporting_an_already_known_local_tap_reports_nothing_new(
            self, sandbox, tmp_path):
        # The row is still local, but it is not a NEW risk to the receiver —
        # their config already carries that path from the first import.
        self._tap_local("acme/skills", tmp_path / "local-repo")
        _cache("acme/skills")
        dest = tmp_path / "c.tgz"
        catalogbundle.export_bundle(dest)

        stats = catalogbundle.import_bundle(dest)   # tap already configured

        assert stats["added"] == 0
        assert stats["local_added"] == []

    def test_a_manifest_with_no_local_key_is_never_treated_as_local(
            self, sandbox, tmp_path):
        # A bundle exported by an older boost carries no "local" key at all.
        # An absent flag must read as "unknown", never as "confirmed local" —
        # the same rule CLAUDE.md pins for content digests.
        _tapped("acme/skills")
        _cache("acme/skills")
        dest = tmp_path / "c.tgz"
        catalogbundle.export_bundle(dest)
        _rewrite_manifest(dest, {
            "format": catalogbundle.BUNDLE_FORMAT, "generated": "2026-01-01",
            "entries": 2,
            "taps": [{"name": "acme/skills",
                     "url": "https://example.test/acme/skills",
                     "curated": False, "commit": "c0ffee", "entries": 2,
                     "file": "acme__skills.json"}]})
        config.save({"taps": []})
        for path in paths.cache_dir().glob("*.json"):
            path.unlink()

        stats = catalogbundle.import_bundle(dest)

        assert stats["local_added"] == []


class TestManifest:
    def test_the_manifest_names_the_format_version(self, sandbox, tmp_path):
        # A format that cannot say what it is cannot be rejected later.
        _tapped("acme/skills")
        _cache("acme/skills")
        dest = tmp_path / "c.tgz"
        catalogbundle.export_bundle(dest)
        assert catalogbundle.read_manifest(dest)["format"] == \
            catalogbundle.BUNDLE_FORMAT

    def test_the_manifest_carries_each_tap_url(self, sandbox, tmp_path):
        # The URL is what makes the imported catalogue actionable: `install`
        # still needs a clone, and without the URL there is nothing to clone.
        _tapped("acme/skills")
        _cache("acme/skills")
        dest = tmp_path / "c.tgz"
        catalogbundle.export_bundle(dest)
        taps = catalogbundle.read_manifest(dest)["taps"]
        assert taps[0]["url"] == "https://example.test/acme/skills"

    def test_a_future_format_is_refused(self, sandbox, tmp_path):
        _tapped("acme/skills")
        _cache("acme/skills")
        dest = tmp_path / "c.tgz"
        catalogbundle.export_bundle(dest)
        _rewrite_manifest(dest, {"format": catalogbundle.BUNDLE_FORMAT + 1,
                                 "taps": []})
        with pytest.raises(BoostError):
            catalogbundle.import_bundle(dest)


def _rewrite_manifest(path, manifest) -> None:
    """Rebuild an archive with a replaced manifest, for the refusal tests."""
    with tarfile.open(path, "r:gz") as tar:
        members = [(m, tar.extractfile(m).read() if m.isfile() else b"")
                   for m in tar.getmembers()]
    with tarfile.open(path, "w:gz") as tar:
        for member, data in members:
            if member.name == catalogbundle.MANIFEST_NAME:
                data = json.dumps(manifest).encode("utf-8")
                member.size = len(data)
            tar.addfile(member, io.BytesIO(data))


class TestImport:
    def test_a_round_trip_restores_the_catalogue(self, sandbox, tmp_path):
        _tapped("acme/skills")
        _cache("acme/skills", entries=2)
        dest = tmp_path / "c.tgz"
        catalogbundle.export_bundle(dest)
        for path in paths.cache_dir().glob("*.json"):
            path.unlink()
        config.save({"taps": []})

        stats = catalogbundle.import_bundle(dest)

        assert stats["taps"] == 1
        assert (paths.cache_dir() / "acme__skills.json").exists()
        assert [t.name for t in registry.list_taps()] == ["acme/skills"]

    def test_import_merges_and_keeps_existing_taps(self, sandbox, tmp_path):
        # Replacing would silently discard work on the receiving machine.
        _tapped("acme/skills")
        _cache("acme/skills")
        dest = tmp_path / "c.tgz"
        catalogbundle.export_bundle(dest)
        _tapped("mine/own")

        catalogbundle.import_bundle(dest)

        assert {t.name for t in registry.list_taps()} == {"mine/own", "acme/skills"}

    def test_reimporting_does_not_duplicate_a_tap(self, sandbox, tmp_path):
        _tapped("acme/skills")
        _cache("acme/skills")
        dest = tmp_path / "c.tgz"
        catalogbundle.export_bundle(dest)

        catalogbundle.import_bundle(dest)
        catalogbundle.import_bundle(dest)

        assert [t.name for t in registry.list_taps()].count("acme/skills") == 1

    def test_an_unreadable_bundle_is_a_clear_error(self, sandbox, tmp_path):
        bad = tmp_path / "nope.tgz"
        bad.write_text("not a tarball", encoding="utf-8")
        with pytest.raises(BoostError):
            catalogbundle.import_bundle(bad)

    def test_a_missing_bundle_is_a_clear_error(self, sandbox, tmp_path):
        with pytest.raises(BoostError):
            catalogbundle.import_bundle(tmp_path / "absent.tgz")


class TestTheArchiveIsTreatedAsHostile:
    """A bundle is a file people send each other. That is untrusted input.

    Every case here is a real tar trick, and each one is checked for *where the
    bytes landed*, not merely that the call returned — a traversal that raises
    after writing the file has still written the file.
    """

    @staticmethod
    def _hostile(path, member_name: str, data: bytes = b"{}",
                 taps=()) -> None:
        manifest = json.dumps({
            "format": catalogbundle.BUNDLE_FORMAT, "generated": "2026-01-01",
            "taps": list(taps), "entries": 0}).encode("utf-8")
        with tarfile.open(path, "w:gz") as tar:
            info = tarfile.TarInfo(catalogbundle.MANIFEST_NAME)
            info.size = len(manifest)
            tar.addfile(info, io.BytesIO(manifest))
            info = tarfile.TarInfo(member_name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

    @staticmethod
    def _tree() -> set:
        """Every file at or above BOOST_HOME that a traversal could reach.

        Snapshotting the tree beats asserting one guessed destination, and the
        first draft of these tests is why. It checked
        ``boost_home().parent / "pwned.json"`` against a payload of
        ``catalog/../../../../pwned.json`` — four levels up from the cache dir,
        which lands a level ABOVE the path being checked. The assertion probed
        somewhere the payload could not reach, so it would have held even if
        the write had happened. A diff of the whole tree cannot be off by one.
        """
        root = paths.boost_home().parent.parent
        return {p for p in root.rglob("*") if p.is_file()}

    def test_a_parent_traversal_member_is_not_written(self, sandbox, tmp_path):
        before = self._tree()
        bundle = tmp_path / "evil.tgz"
        self._hostile(bundle, "catalog/../../../../pwned.json")
        with pytest.raises(BoostError):
            catalogbundle.import_bundle(bundle)
        assert self._tree() - before - {bundle} == set()

    def test_an_absolute_member_is_not_written(self, sandbox, tmp_path):
        target = tmp_path / "abs-pwned.json"
        before = self._tree()
        bundle = tmp_path / "evil.tgz"
        self._hostile(bundle, str(target).lstrip("/"))
        with pytest.raises(BoostError):
            catalogbundle.import_bundle(bundle)
        assert not target.exists()
        assert self._tree() - before - {bundle} == set()

    def test_a_member_outside_the_catalog_prefix_is_refused(self, sandbox, tmp_path):
        # Everything the format defines lives under catalog/. Anything else is
        # someone testing what this code will accept.
        bundle = tmp_path / "evil.tgz"
        self._hostile(bundle, "config.json")
        with pytest.raises(BoostError):
            catalogbundle.import_bundle(bundle)

    def test_a_symlink_member_is_refused(self, sandbox, tmp_path):
        # A symlink member is how an archive writes outside its own tree
        # without any name containing "..".
        bundle = tmp_path / "evil.tgz"
        manifest = json.dumps({"format": catalogbundle.BUNDLE_FORMAT,
                               "taps": [], "entries": 0}).encode("utf-8")
        with tarfile.open(bundle, "w:gz") as tar:
            info = tarfile.TarInfo(catalogbundle.MANIFEST_NAME)
            info.size = len(manifest)
            tar.addfile(info, io.BytesIO(manifest))
            link = tarfile.TarInfo("catalog/evil.json")
            link.type = tarfile.SYMTYPE
            link.linkname = str(tmp_path / "target.json")
            tar.addfile(link)
        with pytest.raises(BoostError):
            catalogbundle.import_bundle(bundle)

    def test_too_many_members_is_refused(self, sandbox, tmp_path, monkeypatch):
        monkeypatch.setattr(catalogbundle, "MAX_MEMBERS", 2)
        bundle = tmp_path / "big.tgz"
        manifest = json.dumps({"format": catalogbundle.BUNDLE_FORMAT,
                               "taps": [], "entries": 0}).encode("utf-8")
        with tarfile.open(bundle, "w:gz") as tar:
            info = tarfile.TarInfo(catalogbundle.MANIFEST_NAME)
            info.size = len(manifest)
            tar.addfile(info, io.BytesIO(manifest))
            for i in range(5):
                info = tarfile.TarInfo("catalog/t%d.json" % i)
                info.size = 2
                tar.addfile(info, io.BytesIO(b"{}"))
        with pytest.raises(BoostError):
            catalogbundle.import_bundle(bundle)

    def test_an_oversized_member_is_refused(self, sandbox, tmp_path, monkeypatch):
        # Decompression bomb: small on the wire, unbounded on disk.
        monkeypatch.setattr(catalogbundle, "MAX_MEMBER_BYTES", 8)
        bundle = tmp_path / "bomb.tgz"
        self._hostile(bundle, "catalog/big.json", data=b"{}" + b" " * 100,
                      taps=[{"name": "big", "url": ""}])
        with pytest.raises(BoostError) as ei:
            catalogbundle.import_bundle(bundle)
        assert ei.value.message == (
            "bundle member catalog/big.json is 102 bytes, over the 8 cap")

    @pytest.mark.parametrize("leaf", sorted(
        f for f in paths.INTERNAL_CACHE_FILES if f.endswith(".json")))
    def test_boosts_own_cache_files_are_never_overwritten(
            self, sandbox, tmp_path, leaf):
        # A bundle carrying catalog/discovery.json replaced the discovery
        # index and crashed `boost discover` at rc 70. Refused even when the
        # manifest claims a tap whose cache file would have that name.
        paths.ensure_dirs()
        target = paths.cache_dir() / leaf
        target.write_bytes(b"ORIGINAL")
        bundle = tmp_path / "evil.tgz"
        self._hostile(bundle, "catalog/" + leaf, data=b'{"items":[1,2]}',
                      taps=[{"name": leaf[:-len(".json")], "url": ""}])
        with pytest.raises(BoostError) as ei:
            catalogbundle.import_bundle(bundle)
        assert ei.value.message == (
            "bundle member catalog/%s would overwrite boost's own %s"
            % (leaf, leaf))
        assert target.read_bytes() == b"ORIGINAL"

    def test_a_member_no_manifest_tap_accounts_for_is_refused(
            self, sandbox, tmp_path):
        bundle = tmp_path / "evil.tgz"
        self._hostile(bundle, "catalog/stray.json",
                      taps=[{"name": "acme/skills", "url": "",
                             "file": "stray.json"}])
        with pytest.raises(BoostError) as ei:
            catalogbundle.import_bundle(bundle)
        assert ei.value.message == (
            "bundle member catalog/stray.json belongs to no tap in its manifest")
        assert not (paths.cache_dir() / "stray.json").exists()

    def test_a_member_named_for_a_manifest_tap_is_written(
            self, sandbox, tmp_path):
        bundle = tmp_path / "ok.tgz"
        self._hostile(bundle, "catalog/acme__skills.json", data=b'{"x":1}',
                      taps=[{"name": "acme/skills", "url": ""}])
        stats = catalogbundle.import_bundle(bundle)
        assert stats["files"] == 1
        assert (paths.cache_dir() / "acme__skills.json").read_bytes() == \
            b'{"x":1}'


class TestManifestFiles:
    def test_each_tap_name_maps_to_its_safe_cache_leaf(self):
        assert catalogbundle.manifest_files({"taps": [
            {"name": "acme/skills"}, {"name": "fix"}]}) == {
                "acme__skills.json", "fix.json"}

    def test_the_rows_own_file_field_is_ignored(self):
        assert catalogbundle.manifest_files({"taps": [
            {"name": "fix", "file": "discovery.json"}]}) == {"fix.json"}

    def test_internal_cache_names_are_never_accounted_for(self):
        assert catalogbundle.manifest_files({"taps": [
            {"name": "discovery"}, {"name": "rag_index"}]}) == set()

    def test_malformed_rows_are_skipped(self):
        assert catalogbundle.manifest_files({"taps": [
            "fix", {"name": ""}, {"name": 3}, {}]}) == set()
        assert catalogbundle.manifest_files({}) == set()


class TestTheErrorPathsAreReachable:
    """Every branch here is a real failure someone will hit, not a rare one.

    A corrupt cache file, a full disk, a truncated download: each already had a
    hand-written message, and an unexercised error path is a message nobody has
    ever read. These assert the message, not merely the raise.
    """

    def test_a_corrupt_cache_file_is_skipped_not_fatal(self, sandbox, tmp_path):
        # Half-written JSON is what a killed `boost tap` leaves behind. Refusing
        # to export the other taps because of it would make a partial failure
        # into a total one.
        _tapped("acme/skills", "corrupt/one")
        _cache("acme/skills")
        (paths.cache_dir() / "corrupt__one.json").write_text(
            '{"tap": "corrupt/one", "skills": [', encoding="utf-8")

        stats = catalogbundle.export_bundle(tmp_path / "c.tgz")

        assert stats["taps"] == 1
        assert "corrupt/one" in stats["skipped"]

    def test_an_unwritable_destination_names_the_path(self, sandbox, tmp_path):
        _tapped("acme/skills")
        _cache("acme/skills")
        # A directory where the archive should go: open() fails with OSError,
        # which is the same shape as a full disk or a read-only mount.
        blocked = tmp_path / "taken.tgz"
        blocked.mkdir()
        with pytest.raises(BoostError) as caught:
            catalogbundle.export_bundle(blocked)
        assert "taken.tgz" in str(caught.value)

    def test_an_uncreatable_parent_directory_names_the_path(
            self, sandbox, tmp_path):
        # The parent-dir mkdir used to run BEFORE the try/except OSError block,
        # so a bad --export path (an intermediate path component that is a
        # file, not a directory — the same PermissionError/NotADirectoryError
        # shape a nonexistent-parent path on a read-only filesystem hits) blew
        # past the guard as a raw OSError -> exit 70 crash report instead of a
        # framed BoostError.
        _tapped("acme/skills")
        _cache("acme/skills")
        blocker = tmp_path / "not-a-dir"
        blocker.write_text("", encoding="utf-8")
        dest = blocker / "sub" / "c.tgz"
        with pytest.raises(BoostError) as caught:
            catalogbundle.export_bundle(dest)
        assert str(dest) in str(caught.value)

    def test_a_manifest_that_is_not_json_is_reported_as_malformed(
            self, sandbox, tmp_path):
        # A truncated download is still a valid gzip of a valid tar.
        bundle = tmp_path / "c.tgz"
        with tarfile.open(bundle, "w:gz") as tar:
            data = b"{not json at all"
            info = tarfile.TarInfo(catalogbundle.MANIFEST_NAME)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        with pytest.raises(BoostError) as caught:
            catalogbundle.read_manifest(bundle)
        assert "malformed" in str(caught.value)

    def test_a_manifest_that_is_a_directory_is_refused(self, sandbox, tmp_path):
        # `getmember` succeeds for a directory entry, so without the isfile()
        # check `extractfile` returns None and the failure would surface as a
        # TypeError somewhere further down.
        bundle = tmp_path / "c.tgz"
        with tarfile.open(bundle, "w:gz") as tar:
            info = tarfile.TarInfo(catalogbundle.MANIFEST_NAME)
            info.type = tarfile.DIRTYPE
            tar.addfile(info)
        with pytest.raises(BoostError) as caught:
            catalogbundle.read_manifest(bundle)
        assert "not a file" in str(caught.value)

    def test_a_config_whose_taps_key_is_not_a_list_is_survivable(
            self, sandbox, tmp_path):
        # `config.load()` returns whatever is on disk. A hand-edited
        # `"taps": null` must import as "no existing taps", never raise —
        # registry.list_taps() already takes that position.
        _tapped("acme/skills")
        _cache("acme/skills")
        dest = tmp_path / "c.tgz"
        catalogbundle.export_bundle(dest)
        cfg = config.load()
        cfg["taps"] = None
        config.save(cfg)

        stats = catalogbundle.import_bundle(dest)

        assert stats["added"] == 1
        assert [t.name for t in registry.list_taps()] == ["acme/skills"]


_OK_ROW = {"name": "fixture", "url": "https://github.com/a/fixture"}
_FMT = catalogbundle.BUNDLE_FORMAT


class TestMalformedManifest:
    """A manifest of the wrong *shape* is refused before anything is written.

    Each of these crashed `catalog --import` at rc 70 — a string row died in
    the config merge after ``catalog/fixture.json`` had already landed in the
    cache, owned by no tap.
    """

    @staticmethod
    def _bundle(path, manifest) -> None:
        raw = json.dumps(manifest).encode("utf-8")
        with tarfile.open(path, "w:gz") as tar:
            info = tarfile.TarInfo(catalogbundle.MANIFEST_NAME)
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
            info = tarfile.TarInfo("catalog/fixture.json")
            info.size = 2
            tar.addfile(info, io.BytesIO(b"{}"))

    @pytest.mark.parametrize("manifest, why", [
        ([1, 2], "expected an object, got list"),
        ({"format": _FMT, "taps": {"name": "fixture"}},
         "`taps` must be a list, got dict"),
        ({"format": _FMT, "taps": [_OK_ROW, "oops"]},
         "taps[1] must be an object, got str"),
        ({"format": _FMT, "taps": [{"name": ["x"]}]},
         "taps[0] needs a non-empty string `name`"),
        ({"format": _FMT, "taps": [{"name": ""}]},
         "taps[0] needs a non-empty string `name`"),
        ({"format": _FMT, "taps": [{"url": "u"}]},
         "taps[0] needs a non-empty string `name`"),
        ({"format": _FMT, "taps": [{"name": "fixture", "url": 7}]},
         "taps[0].url must be a string"),
        ({"format": _FMT, "taps": [{"name": "fixture", "commit": 7}]},
         "taps[0].commit must be a string"),
        ({"format": _FMT, "taps": [_OK_ROW], "entries": "9"},
         "`entries` must be an integer"),
        ({"format": _FMT, "taps": [_OK_ROW], "entries": True},
         "`entries` must be an integer"),
        ({"format": _FMT, "taps": [_OK_ROW], "generated": 5},
         "`generated` must be a string"),
    ])
    def test_is_refused_with_nothing_written(self, sandbox, tmp_path,
                                             manifest, why):
        bundle = tmp_path / "bad.tgz"
        self._bundle(bundle, manifest)
        with pytest.raises(BoostError) as ei:
            catalogbundle.import_bundle(bundle)
        assert ei.value.message == "bundle manifest is malformed: " + why
        assert ei.value.hint == ("re-export it with "
                                 "`boost catalog --export <file>`")
        assert not (paths.cache_dir() / "fixture.json").exists()
        assert not paths.config_path().exists()
        # --show reads the same manifest and must refuse it the same way.
        with pytest.raises(BoostError) as ei:
            catalogbundle.read_manifest(bundle)
        assert ei.value.message == "bundle manifest is malformed: " + why

    def test_optional_fields_may_be_absent_or_null(self, sandbox, tmp_path):
        bundle = tmp_path / "ok.tgz"
        self._bundle(bundle, {"format": _FMT, "entries": None,
                              "taps": [{"name": "fixture", "commit": None}]})
        stats = catalogbundle.import_bundle(bundle)
        assert stats["files"] == 1 and stats["added"] == 1
        assert stats["entries"] == 0 and stats["generated"] == ""
        assert [t.name for t in registry.list_taps()] == ["fixture"]

    def test_taps_may_be_absent(self, sandbox, tmp_path):
        raw = json.dumps({"format": _FMT}).encode("utf-8")
        bundle = tmp_path / "empty.tgz"
        with tarfile.open(bundle, "w:gz") as tar:
            info = tarfile.TarInfo(catalogbundle.MANIFEST_NAME)
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
        assert catalogbundle.import_bundle(bundle)["taps"] == 0


def _gh(name: str, owner: str = "") -> dict:
    return {"name": name, "url": "https://github.com/%s" % (owner or name)}


def _set_taps(*rows: dict) -> None:
    config.save({"taps": [dict(r) for r in rows]})


class TestANameHeldByAnotherRepository:
    """A catalogue is only a refresh of a tap when it is of the same source."""

    def _bundle(self, tmp_path, *rows):
        _set_taps(*rows)
        for i, row in enumerate(rows, 1):
            _cache(row["name"], entries=i, commit="bundle")
        dest = tmp_path / "c.tgz"
        catalogbundle.export_bundle(dest)
        for path in paths.cache_dir().glob("*.json"):
            path.unlink()
        return dest

    def _commit(self, leaf: str) -> str:
        return json.loads((paths.cache_dir() / leaf).read_text(
            encoding="utf-8"))["commit"]

    def test_its_catalogue_is_kept_and_the_rest_imported(self, sandbox,
                                                         tmp_path):
        dest = self._bundle(tmp_path, _gh("reg", "b/reg"), _gh("o/other"))
        _set_taps(_gh("reg", "a/reg"))
        _cache("reg", commit="mine")
        stats = catalogbundle.import_bundle(dest)
        assert stats["conflicts"] == [{
            "name": "reg", "url": "https://github.com/b/reg",
            "held_by": "reg", "held_url": "https://github.com/a/reg"}]
        assert self._commit("reg.json") == "mine"
        assert self._commit("o__other.json") == "bundle"
        # Two entries imported of the bundle's three: `reg`'s one is not here.
        assert (stats["files"], stats["added"], stats["entries"]) == (1, 1, 2)
        assert [(t.name, t.url) for t in registry.list_taps()] == [
            ("reg", "https://github.com/a/reg"),
            ("o/other", "https://github.com/o/other")]

    def test_a_directory_held_under_another_name_is_the_same_collision(
            self, sandbox, tmp_path):
        dest = self._bundle(tmp_path, _gh("acme__kit", "x/fork"))
        _set_taps(_gh("acme/kit"))
        _cache("acme/kit", commit="mine")
        stats = catalogbundle.import_bundle(dest)
        assert stats["conflicts"][0]["held_by"] == "acme/kit"
        assert stats["files"] == 0 and stats["added"] == 0
        assert self._commit("acme__kit.json") == "mine"

    def test_the_same_repository_still_overwrites(self, sandbox, tmp_path):
        dest = self._bundle(tmp_path, _gh("acme/kit"))
        _set_taps({"name": "acme/kit", "url": "git@github.com:acme/kit.git"})
        _cache("acme/kit", commit="mine")
        stats = catalogbundle.import_bundle(dest)
        assert stats["conflicts"] == []
        assert self._commit("acme__kit.json") == "bundle"

    @pytest.mark.parametrize("bundled, held", [
        ("", "https://github.com/a/reg"), ("https://github.com/b/reg", "")])
    def test_a_missing_url_is_unknown_not_a_conflict(self, sandbox, tmp_path,
                                                     bundled, held):
        dest = self._bundle(tmp_path, {"name": "reg", "url": bundled})
        _set_taps({"name": "reg", "url": held})
        _cache("reg", commit="mine")
        stats = catalogbundle.import_bundle(dest)
        assert stats["conflicts"] == []
        assert self._commit("reg.json") == "bundle"

    @pytest.mark.parametrize("count, left", [("9", 2), (True, 2), (None, 2),
                                             (1, 1), (50, 0)])
    def test_a_rows_own_count_is_trusted_only_as_a_number(
            self, sandbox, tmp_path, count, left):
        dest = self._bundle(tmp_path, _gh("reg", "b/reg"))
        _rewrite_manifest(dest, {
            "format": catalogbundle.BUNDLE_FORMAT, "entries": 2,
            "taps": [dict(_gh("reg", "b/reg"), entries=count)]})
        _set_taps(_gh("reg", "a/reg"))
        assert catalogbundle.import_bundle(dest)["entries"] == left


class TestADamagedBundle:
    """All of a bundle is checked before any of it is written."""

    @pytest.fixture()
    def good(self, sandbox, tmp_path):
        """A two-tap bundle, on a machine that has neither tap."""
        _set_taps(_gh("acme/one"), _gh("acme/two"))
        _cache("acme/one", entries=1)
        _cache("acme/two", entries=2)
        dest = tmp_path / "good.tgz"
        catalogbundle.export_bundle(dest)
        config.save({"taps": []})
        for path in paths.cache_dir().iterdir():
            path.unlink()
        return dest

    @staticmethod
    def _refused(src) -> BoostError:
        with pytest.raises(BoostError) as ei:
            catalogbundle.import_bundle(src)
        assert list(paths.cache_dir().iterdir()) == []
        assert registry.list_taps() == []
        return ei.value

    @staticmethod
    def _build(path, taps, members) -> None:
        manifest = json.dumps({"format": catalogbundle.BUNDLE_FORMAT,
                               "taps": taps}).encode("utf-8")
        with tarfile.open(path, "w:gz") as tar:
            for name, data in [(catalogbundle.MANIFEST_NAME, manifest),
                               *members]:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))

    def test_a_truncated_file_cannot_be_read(self, good, tmp_path):
        raw = good.read_bytes()
        cut = tmp_path / "cut.tgz"
        for size in (len(raw) // 2, len(raw) - 300, len(raw) - 8,
                     len(raw) - 1):
            cut.write_bytes(raw[:size])
            assert self._refused(cut).message.startswith(
                "cannot read bundle %s: " % cut)
        cut.write_bytes(raw[:len(raw) // 2])
        with pytest.raises(BoostError) as ei:
            catalogbundle.read_manifest(cut)
        assert ei.value.message.startswith("cannot read bundle %s: " % cut)

    def test_a_checksum_that_does_not_match_is_refused(self, good, tmp_path):
        # Every member reads and parses; only the end of the stream says so.
        raw = bytearray(good.read_bytes())
        raw[-8] ^= 0xFF
        bad = tmp_path / "crc.tgz"
        bad.write_bytes(raw)
        assert "CRC" in self._refused(bad).message

    def test_a_flipped_byte_anywhere_is_never_a_wrong_import(self, good,
                                                             tmp_path):
        raw = good.read_bytes()
        catalogbundle.import_bundle(good)
        want = {p.name: p.read_bytes() for p in paths.cache_dir().iterdir()}
        assert set(want) == {"acme__one.json", "acme__two.json"}
        bad = tmp_path / "flip.tgz"
        refused = 0
        for i in range(0, len(raw), 7):
            for path in paths.cache_dir().iterdir():
                path.unlink()
            config.save({"taps": []})
            flipped = bytearray(raw)
            flipped[i] ^= 0xFF
            bad.write_bytes(flipped)
            try:
                catalogbundle.import_bundle(bad)
            except BoostError:
                refused += 1
                assert list(paths.cache_dir().iterdir()) == []
                assert registry.list_taps() == []
            else:       # a gzip header field nothing reads, e.g. the mtime
                assert {p.name: p.read_bytes()
                        for p in paths.cache_dir().iterdir()} == want
        assert refused > len(raw) // 7 - 10

    def test_a_tap_with_no_catalogue_in_the_bundle_is_refused(
            self, sandbox, tmp_path):
        paths.ensure_dirs()
        bundle = tmp_path / "c.tgz"
        self._build(bundle, [_gh("acme/one"), _gh("acme/two")],
                    [("catalog/acme__one.json", b"{}")])
        err = self._refused(bundle)
        assert err.message == "bundle has no catalogue for tap acme/two"
        assert err.hint == ("get a fresh copy, or re-export it with "
                            "`boost catalog --export <file>`")

    @pytest.mark.parametrize("data", [b'{"skills": [', b"\xff\xfe", b"", b"[]",
                                      b"null"])
    def test_a_catalogue_that_is_not_a_json_object_is_refused(
            self, sandbox, tmp_path, data):
        paths.ensure_dirs()
        bundle = tmp_path / "c.tgz"
        self._build(bundle, [_gh("acme/one"), _gh("acme/two")],
                    [("catalog/acme__one.json", b"{}"),
                     ("catalog/acme__two.json", data)])
        assert self._refused(bundle).message == (
            "bundle catalogue catalog/acme__two.json is damaged")

    def test_a_catalogue_that_would_be_skipped_is_checked_too(
            self, sandbox, tmp_path):
        paths.ensure_dirs()
        bundle = tmp_path / "c.tgz"
        self._build(bundle, [_gh("reg", "b/reg")], [("catalog/reg.json", b"x")])
        _set_taps(_gh("reg", "a/reg"))
        with pytest.raises(BoostError, match="is damaged"):
            catalogbundle.import_bundle(bundle)

    def test_a_good_bundle_leaves_only_its_catalogues(self, good):
        assert catalogbundle.import_bundle(good)["files"] == 2
        assert sorted(p.name for p in paths.cache_dir().iterdir()) == [
            "acme__one.json", "acme__two.json"]

    def test_a_cache_that_cannot_be_written_says_so(self, good, monkeypatch):
        def refuse(_src, _dst):
            raise OSError("read-only")
        monkeypatch.setattr(catalogbundle.util, "replace", refuse)
        assert self._refused(good).message == (
            "cannot write the catalogue cache: read-only")

    @pytest.mark.parametrize("call", ["mkstemp", "fdopen"])
    def test_a_staging_file_that_cannot_be_written_says_so_too(
            self, good, monkeypatch, call):
        # Not "cannot read bundle": the bundle is fine, the disk is not.
        def refuse(*args, **_k):
            if call == "fdopen":        # an open file cannot be unlinked on NTFS
                os.close(args[0])
            raise OSError("no space")
        owner = catalogbundle.tempfile if call == "mkstemp" else \
            catalogbundle.os
        with monkeypatch.context() as m:
            m.setattr(owner, call, refuse)
            with pytest.raises(BoostError) as ei:
                catalogbundle.import_bundle(good)
        assert ei.value.message == (
            "cannot write the catalogue cache: no space")
        assert list(paths.cache_dir().iterdir()) == []
