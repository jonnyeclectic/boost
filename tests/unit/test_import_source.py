# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: what `boost import` reads a source as, and names a skill as.

`registry.local_path` maps the spec to a directory: a `file://` URL of this
machine was refused as "no such directory" though `boost tap` accepts it.
`store.slugged_rename` is the name a scanned skill installs under: the
listing printed `cafe-helper` for a skill whose frontmatter says
`café-helper`, and `--name cafe-helper` was then refused as an invalid name.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from boost_cli.core import catalog, paths, registry, store


class TestLocalPath:
    def test_a_file_url_is_its_local_path(self, sandbox, tmp_path):
        assert registry.local_path(tmp_path.as_uri()) == tmp_path

    def test_a_localhost_file_url_is_its_local_path(self, sandbox, tmp_path):
        spec = "file://localhost" + tmp_path.as_uri()[len("file://"):]
        assert registry.local_path(spec) == tmp_path

    def test_a_percent_escape_is_decoded(self, sandbox, tmp_path):
        d = tmp_path / "my dir"
        assert registry.local_path(d.as_uri()) == d

    def test_a_plain_path_is_expanded_against_home(self, sandbox):
        assert registry.local_path("~/skills") == paths.home() / "skills"
        assert registry.local_path("some/dir") == Path("some/dir")

    def test_a_file_url_of_another_host_is_not_mapped(self, sandbox):
        spec = "file://otherhost/srv/skills"
        assert registry.local_path(spec) == paths.expand(spec)
        assert registry.local_path(spec) != Path("/srv/skills")


def _skill(root: Path, rel: str, name: str) -> Path:
    d = root / rel
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: %s\ndescription: Use when testing a skill.\n"
        "version: 1.0.0\n---\n\n# x\n" % name, encoding="utf-8")
    return d


class TestSluggedRename:
    def test_a_slugged_entry_passes_its_slug(self):
        assert store.slugged_rename(
            {"name": "cafe-helper", "original_name": "café-helper"}) == (
                "cafe-helper")

    def test_an_entry_named_as_written_passes_nothing(self):
        # None, not the name: the frontmatter decides, and an unnamed
        # skill's copy is not stamped with a `name:` it never had.
        assert store.slugged_rename({"name": "alpha"}) is None
        assert store.slugged_rename({"name": "alpha", "original_name": ""}) is None

    @pytest.mark.parametrize("raw", ["café-helper", "my helper"])
    def test_the_scanned_slug_is_a_name_import_accepts(self, sandbox,
                                                       tmp_path, raw):
        d = _skill(tmp_path, "skills/s", raw)
        (entry,) = catalog.scan_dir(tmp_path)
        rename = store.slugged_rename(entry)
        assert rename == entry["name"] != raw
        assert store.import_name(d, rename) == rename
        # The raw frontmatter name is the one install_from_path refused.
        assert store.import_name(d) == raw
