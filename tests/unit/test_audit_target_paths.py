# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`installscan.local_target` / `target_files`: which audit TARGETs are paths.

`boost audit TARGET` takes a catalog name (`name`, `tap:name`,
`owner/repo:name`, a namespaced workflow `frontend/test`) or a local file or
directory. `catalog.is_path_target` (lint's rule) calls anything with a `/` a
path, which would read every `owner/repo:name` as a missing directory, so audit
has its own rule: on disk, or spelled as a path.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from boost_cli.core import installscan


class TestLocalTarget:
    @pytest.mark.parametrize("name", [
        "brainstorming", "owner/repo:skill", "frontend/test", "tap:name",
        "obra/superpowers:brainstorming", "a.b", ".hidden-name"])
    def test_a_name_not_on_disk_is_for_the_catalog(self, name, tmp_path,
                                                    monkeypatch):
        monkeypatch.chdir(tmp_path)
        assert installscan.local_target(name) is None

    @pytest.mark.parametrize("spelled", [
        "./my-skil", "../my-skil", ".", "..", "./a/b", "../a:b",
        ".\\my-skil", "..\\my-skil", "~nobody-here/x"])
    def test_a_relative_path_spelling_is_a_path_even_when_missing(
            self, spelled, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        assert installscan.local_target(spelled) == Path(spelled)

    def test_an_absolute_path_is_a_path_even_when_missing(self, tmp_path):
        p = tmp_path / "nowhere"
        assert installscan.local_target(str(p)) == p

    def test_a_home_path_is_expanded(self, tmp_path, monkeypatch):
        # expanduser reads HOME on POSIX and USERPROFILE on Windows.
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        assert installscan.local_target("~/skills/x") == \
            tmp_path / "skills" / "x"
        assert installscan.local_target("~") == tmp_path

    def test_a_bare_name_on_disk_is_that_path(self, tmp_path, monkeypatch):
        (tmp_path / "my-skill").mkdir()
        (tmp_path / "notes.md").write_text("x", encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        assert installscan.local_target("my-skill") == Path("my-skill")
        assert installscan.local_target("notes.md") == Path("notes.md")

    def test_a_slashed_name_on_disk_is_that_path(self, tmp_path,
                                                 monkeypatch):
        (tmp_path / "frontend" / "test").mkdir(parents=True)
        monkeypatch.chdir(tmp_path)
        assert installscan.local_target("frontend/test") == \
            Path("frontend/test")


class TestSpelledAsPath:
    @pytest.mark.parametrize("spelled", [
        "./x", "../x", ".\\x", "..\\x", "~", "~/x", "/abs/x", "\\abs\\x"])
    def test_a_path_spelling(self, spelled):
        # `/abs/x` has no drive, so Windows does not call it absolute; it is
        # still rooted, and no catalog name starts with a slash.
        assert installscan.spelled_as_path(spelled) is True

    @pytest.mark.parametrize("name", [
        "docs", "frontend/test", "owner/repo:x", ".hidden", "a~b", "x/./y"])
    def test_a_name_that_may_also_be_on_disk(self, name):
        assert installscan.spelled_as_path(name) is False


class TestTargetFiles:
    def _skill(self, root):
        (root / "scripts").mkdir(parents=True)
        (root / "SKILL.md").write_text("x", encoding="utf-8")
        (root / "scripts" / "go.sh").write_text("x", encoding="utf-8")
        (root / "data.bin").write_bytes(b"\0")
        return root

    def test_a_directory_is_read_as_a_skill(self, tmp_path):
        d = self._skill(tmp_path / "s")
        assert installscan.target_files(d) == (d, [
            ("SKILL.md", d / "SKILL.md"),
            ("scripts/go.sh", d / "scripts" / "go.sh")])

    def test_a_skill_md_is_read_as_its_directory(self, tmp_path):
        d = self._skill(tmp_path / "s")
        assert installscan.target_files(d / "SKILL.md") == \
            installscan.target_files(d)

    def test_any_other_file_is_read_alone_whatever_its_suffix(self,
                                                              tmp_path):
        f = tmp_path / "house.mdc"
        f.write_text("x", encoding="utf-8")
        assert installscan.target_files(f) == (f, [("house.mdc", f)])

    def test_nothing_there_is_nothing(self, tmp_path):
        assert installscan.target_files(tmp_path / "gone") == \
            (tmp_path / "gone", [])
