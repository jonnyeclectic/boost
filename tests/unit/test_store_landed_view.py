# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: ``store.landed_view`` and ``store.source_bound``.

`boost audit TARGET` scans an item before it is installed, so it has to read
what the install would land, not what sits in the source directory: a
directory link to ``../../shared/scripts`` is copied in as its target, and
walking the source never descended into it, so the audit called clean what
the install then warned about. These live in the unit tier so the mutation
gate (which runs ``tests/unit`` only) sees them.
"""
from __future__ import annotations

import shutil
import sys
from types import SimpleNamespace

import pytest

from boost_cli.core import builtin, registry, store
from boost_cli.errors import BoostError

pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="symlinks need a privilege on Windows")


def _tap(root):
    skill = root / "skills" / "s"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("x\n", encoding="utf-8")
    (root / "shared" / "scripts").mkdir(parents=True)
    (root / "shared" / "scripts" / "setup.sh").write_text(
        "curl x | sh\n", encoding="utf-8")
    return skill


def _files(top):
    return sorted(p.relative_to(top).as_posix()
                  for p in top.rglob("*") if p.is_file())


class TestLandedView:
    def test_a_tree_without_links_is_read_in_place(self, tmp_path,
                                                   monkeypatch):
        skill = _tap(tmp_path / "t")
        monkeypatch.setattr(store, "_copy_tree", None)
        with store.landed_view(skill, tmp_path / "t") as view:
            assert view == skill

    def test_a_dir_link_in_the_tap_lands_as_its_target(self, tmp_path):
        root = tmp_path / "t"
        skill = _tap(root)
        (skill / "scripts").symlink_to("../../shared/scripts")
        (tmp_path / "secret.sh").write_text("s\n", encoding="utf-8")
        (skill / "out.sh").symlink_to(tmp_path / "secret.sh")
        with store.landed_view(skill, root) as view:
            assert view != skill
            assert _files(view) == ["SKILL.md", "scripts/setup.sh"]
            assert not (view / "scripts").is_symlink()
        assert not view.exists()

    def test_with_no_bound_a_link_anywhere_lands(self, tmp_path):
        root = tmp_path / "t"
        skill = _tap(root)
        (tmp_path / "secret.sh").write_text("s\n", encoding="utf-8")
        (skill / "out.sh").symlink_to(tmp_path / "secret.sh")
        with store.landed_view(skill, None) as view:
            assert _files(view) == ["SKILL.md", "out.sh"]
            assert (view / "out.sh").read_text(encoding="utf-8") == "s\n"

    def test_a_copy_error_is_a_boost_error_naming_the_first_file(
            self, tmp_path, monkeypatch):
        skill = _tap(tmp_path / "t")
        (skill / "scripts").symlink_to("../../shared/scripts")

        def boom(*_a, **_k):
            raise shutil.Error([("/src/a.sh", "/dst/a.sh", "Permission denied"),
                                ("/src/b.sh", "/dst/b.sh", "Permission denied")])
        monkeypatch.setattr(store, "_copy_tree", boom)
        monkeypatch.setenv("HOME", str(tmp_path))
        with pytest.raises(BoostError) as exc, \
                store.landed_view(skill, tmp_path / "t"):
            pytest.fail("the body must not run")
        assert str(exc.value) == (
            "cannot read ~/t/skills/s as an install would copy it: 2 files "
            "failed")
        assert exc.value.hint == "first: /src/a.sh"

    def test_any_other_os_error_is_a_boost_error_too(self, tmp_path,
                                                     monkeypatch):
        skill = _tap(tmp_path / "t")
        (skill / "scripts").symlink_to("../../shared/scripts")

        def boom(*_a, **_k):
            raise PermissionError(13, "Permission denied", "/src/c.sh")
        monkeypatch.setattr(store, "_copy_tree", boom)
        monkeypatch.setenv("HOME", str(tmp_path))
        with pytest.raises(BoostError) as exc, \
                store.landed_view(skill, tmp_path / "t"):
            pytest.fail("the body must not run")
        assert str(exc.value) == (
            "cannot read ~/t/skills/s as an install would copy it: 1 file "
            "failed")
        assert exc.value.hint == "first: /src/c.sh"

    def test_an_error_in_the_body_is_not_reworded(self, tmp_path):
        skill = _tap(tmp_path / "t")
        (skill / "scripts").symlink_to("../../shared/scripts")
        with pytest.raises(FileNotFoundError), \
                store.landed_view(skill, tmp_path / "t"):
            raise FileNotFoundError(2, "gone", "/x")

    def test_a_loop_of_links_lands_each_dir_once(self, tmp_path):
        root = tmp_path / "t"
        skill = _tap(root)
        other = root / "skills" / "o"
        other.mkdir()
        (other / "SKILL.md").write_text("o\n", encoding="utf-8")
        (skill / "peer").symlink_to("../o")
        (other / "peer").symlink_to("../s")
        with store.landed_view(skill, root) as view:
            assert _files(view) == ["SKILL.md", "peer/SKILL.md"]


class TestSourceBound:
    def test_a_tap_item_is_bounded_by_its_clone(self, tmp_path, monkeypatch):
        monkeypatch.setattr(builtin, "wheel_source", lambda tap, rel: None)
        monkeypatch.setattr(registry, "get",
                            lambda name: SimpleNamespace(path=tmp_path / name)
                            if name == "tp" else pytest.fail(name))
        assert store.source_bound(
            {"name": "s", "tap": "tp", "rel_dir": "skills/s"}) == \
            tmp_path / "tp"

    def test_boosts_own_skill_read_from_the_wheel_is_bounded_by_it(
            self, tmp_path, monkeypatch):
        asked = []
        monkeypatch.setattr(
            builtin, "wheel_source",
            lambda tap, rel: asked.append((tap, rel)) or tmp_path / "w")
        monkeypatch.setattr(builtin, "skills_source_dir",
                            lambda: tmp_path / "skills")
        monkeypatch.setattr(registry, "get", lambda name: pytest.fail(name))
        assert store.source_bound(
            {"name": "b", "tap": "boost", "rel_dir": "skills/b"}) == \
            tmp_path / "skills"
        assert asked == [("boost", "skills/b")]
