# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost import` and `boost export` take the paths a user hands them.

Each class is one finding from the sweep, reproduced on main first:

- the multi-skill listing printed a slugged name (`cafe-helper`) that
  `--name` and `--all` then refused as the raw frontmatter name;
- `export -o DIR` said "pass --force", and --force failed "Is a directory";
- `import file:///path` said "no such directory" for a directory `boost tap`
  accepts in the same spelling;
- `import <export archive>` said "no such directory" for a file that exists,
  and `bundle install <archive>` said to save it as UTF-8;
- `reinstall` of a moved local skill named no way back, and the import that
  re-points it declined off a TTY without saying what it asked.
"""
from __future__ import annotations

import io
import json
import shutil
import tarfile
import zipfile

import pytest

from boost_cli.core import paths


def _lock():
    return json.loads(paths.lockfile_path().read_text(encoding="utf-8"))["skills"]


def _flat(text):
    return " ".join(text.split())


def _skill(root, rel, name):
    d = root / rel
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: %s\ndescription: Use when testing %s in depth.\n"
        "version: 1.0.0\n---\n\n# %s\n\nBody text.\n" % (name, name, name),
        encoding="utf-8")
    return d


class _FakeTtyStdin(io.StringIO):
    def isatty(self):
        return True


# ── (a) the listed slug is the name import takes ─────────────────────────

class TestImportListedSlug:
    @pytest.fixture()
    def registry_dir(self, tmp_path):
        root = tmp_path / "R"
        _skill(root, "skills/alpha-tool", "alpha-tool")
        _skill(root, "skills/unicode-skill", "café-helper")
        return root

    def test_the_listing_prints_the_slug(self, boost, sandbox, registry_dir):
        r = boost("import", registry_dir, expect=1)
        assert "cafe-helper" in r.out
        assert "multiple skills found" in r.err

    def test_name_picks_the_listed_slug(self, boost, sandbox, registry_dir):
        r = boost("import", registry_dir, "--name", "cafe-helper")
        assert "Imported cafe-helper" in r.out
        assert sorted(_lock()) == ["cafe-helper"]
        copy = (paths.store_dir() / "cafe-helper" / "SKILL.md").read_text(
            encoding="utf-8")
        assert "name: cafe-helper\n" in copy
        # The source is the user's: only the store copy is renamed.
        assert "name: café-helper\n" in (
            registry_dir / "skills/unicode-skill/SKILL.md").read_text(
                encoding="utf-8")

    def test_all_imports_the_slugged_skill_too(self, boost, sandbox,
                                               registry_dir):
        r = boost("import", registry_dir, "--all")
        assert "invalid skill name" not in r.err
        assert "Imported 2 skills" in r.out
        assert sorted(_lock()) == ["alpha-tool", "cafe-helper"]

    def test_all_asks_about_the_only_copy_under_the_slug(
            self, boost, sandbox, registry_dir, monkeypatch):
        # The pre-check resolved the raw name, so it looked up a lock row
        # that could not exist and replaced the only copy without asking.
        d = paths.store_dir() / "cafe-helper"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text("# mine\n", encoding="utf-8")
        boost("sync")
        monkeypatch.delenv("BOOST_ASSUME_YES")
        monkeypatch.setattr("sys.stdin", _FakeTtyStdin("n\n"))
        r = boost("import", registry_dir, "--all", expect=1)
        assert "the store holds the only copy of cafe-helper" in _flat(r.out)
        assert (d / "SKILL.md").read_text(encoding="utf-8") == "# mine\n"
        assert "alpha-tool" not in _lock()

    def test_a_lone_slugged_skill_imports_under_its_slug(self, boost, sandbox,
                                                         tmp_path):
        root = tmp_path / "solo"
        _skill(root, "skills/unicode-skill", "café-helper")
        r = boost("import", root)
        assert "Imported cafe-helper" in r.out


# ── (b) export -o DIR writes into DIR ─────────────────────────────────────

class TestExportIntoDirectory:
    @pytest.fixture()
    def out_dir(self, tmp_path):
        d = tmp_path / "d"
        d.mkdir()
        (d / "sentinel.txt").write_text("keep\n", encoding="utf-8")
        return d

    @pytest.mark.parametrize("trailing", ["", "/"])
    def test_a_directory_gets_the_default_name_inside_it(
            self, boost, installed, out_dir, trailing):
        r = boost("export", "brainstorming", "-o", str(out_dir) + trailing)
        (made,) = out_dir.glob("boost-skills-*.tar.gz")
        assert "exported 1 skill → %s" % made.resolve() in _flat(r.out)
        with tarfile.open(str(made)) as tf:
            assert tf.getnames()[0] == "Boostfile"
            assert "brainstorming/SKILL.md" in tf.getnames()
        assert (out_dir / "sentinel.txt").read_text(encoding="utf-8") == "keep\n"

    def test_force_applies_to_the_file_inside_it(self, boost, installed,
                                                 out_dir):
        boost("export", "brainstorming", "-o", out_dir)
        (made,) = out_dir.glob("boost-skills-*.tar.gz")
        made.write_bytes(b"stale")
        r = boost("export", "brainstorming", "-o", out_dir, expect=1)
        assert "%s already exists" % made.name in r.err
        assert "pass --force to overwrite" in r.err
        assert made.read_bytes() == b"stale"
        boost("export", "brainstorming", "-o", out_dir, "--force")
        assert tarfile.is_tarfile(str(made))
        assert sorted(p.name for p in out_dir.iterdir()) == [
            made.name, "sentinel.txt"]

    def test_zip_into_a_directory(self, boost, installed, out_dir):
        boost("export", "brainstorming", "--zip", "-o", str(out_dir) + "/")
        (made,) = out_dir.glob("boost-skills-*.zip")
        with zipfile.ZipFile(str(made)) as zf:
            assert "Boostfile" in zf.namelist()

    def test_a_directory_name_does_not_pick_the_format(self, boost, installed,
                                                       tmp_path):
        # The suffix rule reads a file name; a directory called `out.zip`
        # holds the archive and says nothing about what kind it is.
        d = tmp_path / "out.zip"
        d.mkdir()
        boost("export", "brainstorming", "-o", d)
        (made,) = d.iterdir()
        assert made.name.endswith(".tar.gz")
        assert tarfile.is_tarfile(str(made))


# ── (c) import file:///path ───────────────────────────────────────────────

class TestImportFileUrl:
    def test_a_file_url_imports_from_that_directory(self, boost, sandbox,
                                                    tmp_path):
        root = tmp_path / "R"
        _skill(root, "skills/alpha-tool", "alpha-tool")
        _skill(root, "skills/beta-tool", "beta-tool")
        r = boost("import", root.as_uri(), "--name", "beta-tool")
        assert "Imported beta-tool" in r.out
        assert _lock()["beta-tool"]["source_dir"] == str(
            root / "skills" / "beta-tool")
        # A local import, not a URL one: reinstall reads the directory again.
        assert not _lock()["beta-tool"].get("source_url")

    def test_a_file_url_of_a_missing_directory_says_so(self, boost, sandbox,
                                                       tmp_path):
        spec = (tmp_path / "gone").as_uri()
        r = boost("import", spec, expect=1)
        assert "no such directory: %s" % spec in r.err


# ── (d) a file, or an export archive, handed to import / bundle install ──

def _export(boost, tmp_path, *flags, name="exp.tar.gz"):
    dest = tmp_path / name
    boost("export", "brainstorming", "-o", dest, *flags)
    return dest


class TestImportAFile:
    def test_an_export_tarball_names_both_routes(self, boost, installed,
                                                 tmp_path, monkeypatch):
        _export(boost, tmp_path)
        monkeypatch.chdir(tmp_path)
        r = boost("import", "exp.tar.gz", expect=1)
        err = _flat(r.err)
        assert "Error: exp.tar.gz is a boost export archive" in err
        assert "no such directory" not in err
        assert "`mkdir DIR && tar -xzf exp.tar.gz -C DIR`" in err
        assert "`boost bundle install DIR/Boostfile` (keeps each skill's tap)" in err
        assert "`boost import DIR --all` (records them as local)" in err

    def test_an_export_zip_names_unzip(self, boost, installed, tmp_path,
                                       monkeypatch):
        _export(boost, tmp_path, "--zip", name="exp.zip")
        monkeypatch.chdir(tmp_path)
        r = boost("import", "exp.zip", expect=1)
        err = _flat(r.err)
        assert "exp.zip is a boost export archive" in err
        assert "`unzip exp.zip -d DIR`" in err

    def test_the_routes_the_hint_names_work(self, boost, installed, tmp_path):
        exp = _export(boost, tmp_path)
        boost("uninstall", "brainstorming", "-y")
        d = tmp_path / "DIR"
        d.mkdir()
        with tarfile.open(str(exp)) as tf:
            tf.extractall(d, filter="data")
        boost("bundle", "install", d / "Boostfile")
        assert _lock()["brainstorming"]["tap"] == "fixture-tap"
        boost("uninstall", "brainstorming", "-y")
        boost("import", d, "--all")
        assert _lock()["brainstorming"]["tap"] == "local"

    def test_any_other_file_is_a_file_not_a_directory(self, boost, sandbox,
                                                      tmp_path, monkeypatch):
        (tmp_path / "notes.txt").write_text("hello\n", encoding="utf-8")
        # A tarball, but not one `boost export` wrote: no Boostfile.
        _skill(tmp_path, "some", "some")
        with tarfile.open(str(tmp_path / "other.tar.gz"), "w:gz") as tf:
            tf.add(str(tmp_path / "some"), arcname="some")
        monkeypatch.chdir(tmp_path)
        for f in ("notes.txt", "other.tar.gz"):
            r = boost("import", f, expect=1)
            assert r.err == (
                "Error: %s is a file, not a directory\n"
                "  hint: pass the skill's directory or a git URL\n" % f)

    def test_a_missing_path_still_says_no_such_directory(self, boost, sandbox):
        r = boost("import", "nowhere", expect=1)
        assert "no such directory: nowhere" in r.err


class TestBundleInstallAnArchive:
    def test_an_export_archive_says_to_extract_it_first(self, boost,
                                                        installed, tmp_path):
        for flags, name, cmd in ((), "exp.tar.gz", "tar -xzf"),\
                (("--zip",), "exp.zip", "unzip"):
            exp = _export(boost, tmp_path, *flags, name=name)
            r = boost("bundle", "install", exp, expect=1)
            err = _flat(r.err)
            assert "is a boost export archive, not a Boostfile" in err
            assert "save the Boostfile as UTF-8" not in err
            assert "extract it first (`" in err and cmd in err
            assert "then `boost bundle install DIR/Boostfile`" in err

    def test_a_non_utf8_boostfile_still_says_save_it_as_utf8(self, boost,
                                                             sandbox, tmp_path):
        bf = tmp_path / "Boostfile"
        bf.write_bytes(b"# caf\xe9\nskill fx:alpha\n")
        r = boost("bundle", "install", bf, expect=1)
        assert "is not UTF-8 text (byte 5)" in r.err
        assert "save the Boostfile as UTF-8" in r.err


# ── (e) a moved local source ──────────────────────────────────────────────

class TestMovedLocalSource:
    @pytest.fixture()
    def moved(self, boost, sandbox, tmp_path):
        src = _skill(tmp_path, "my-tool", "my-tool")
        boost("import", src)
        new = tmp_path / "my-tool-moved"
        shutil.move(str(src), str(new))
        return new

    def test_reinstall_names_the_import_that_re_points_it(self, boost, moved):
        r = boost("reinstall", "my-tool", expect=1)
        err = _flat(r.err)
        assert "is gone — skipped" in err
        assert ("moved it? `boost import <new path> --name my-tool` "
                "re-points it") in err
        assert " -y" not in err
        assert "Reinstalled 0 skills" in r.out

    def test_off_a_tty_the_decline_says_what_it_declined(self, boost, moved,
                                                         monkeypatch):
        monkeypatch.delenv("BOOST_ASSUME_YES")
        monkeypatch.setattr("sys.stdin", io.StringIO(""))
        r = boost("import", moved, expect=1)
        assert _flat(r.err) == (
            "! the store holds the only copy of my-tool, and importing "
            "replaces it for good")
        assert "pass -y or set BOOST_ASSUME_YES=1" in r.out
        assert "cancelled" in r.out
        assert _lock()["my-tool"]["source_dir"] != str(moved)

    def test_the_import_it_names_re_points_it(self, boost, moved):
        boost("import", moved, "--name", "my-tool", "-y")
        assert _lock()["my-tool"]["source_dir"] == str(moved)
        r = boost("reinstall", "my-tool")
        assert "reinstalled my-tool (local, from" in r.out

    def _hint_args(self, boost, name, new):
        """The import the reinstall hint names, with ``new`` for its path."""
        err = _flat(boost("reinstall", name, expect=1).err)
        cmd = err.split("moved it? `", 1)[1].split("`", 1)[0]
        assert cmd == "boost import <new path> --name %s" % name
        return ["import", new, *cmd.split("<new path>")[1].split(), "-y"]

    def test_a_renamed_import_is_re_pointed_under_its_own_name(
            self, boost, sandbox, tmp_path):
        # `--name` stamped only the store copy, so the source still says
        # `brainstorming`: an import of the new path without it installs
        # (or replaces) that row and leaves this one on the gone path.
        src = _skill(tmp_path, "fork", "brainstorming")
        boost("import", src, "--name", "my-brainstorming")
        new = tmp_path / "fork2"
        shutil.move(str(src), str(new))
        boost(*self._hint_args(boost, "my-brainstorming", new))
        assert sorted(_lock()) == ["my-brainstorming"]
        assert _lock()["my-brainstorming"]["source_dir"] == str(new)
        r = boost("reinstall", "my-brainstorming")
        assert "reinstalled my-brainstorming (local, from" in r.out

    def test_a_slugged_import_is_re_pointed_from_its_own_dir(
            self, boost, sandbox, tmp_path):
        # The moved dir holds SKILL.md at its root, and that branch reads the
        # raw frontmatter name `café-helper`, which is not a valid name.
        root = tmp_path / "R"
        _skill(root, "skills/alpha-tool", "alpha-tool")
        _skill(root, "skills/unicode-skill", "café-helper")
        boost("import", root, "--name", "cafe-helper")
        new = tmp_path / "unicode-moved"
        shutil.move(str(root / "skills/unicode-skill"), str(new))
        r = boost(*self._hint_args(boost, "cafe-helper", new))
        assert "invalid skill name" not in r.err
        assert sorted(_lock()) == ["cafe-helper"]
        assert _lock()["cafe-helper"]["source_dir"] == str(new)

    def test_at_a_tty_the_prompt_is_unchanged(self, boost, moved,
                                              monkeypatch):
        monkeypatch.delenv("BOOST_ASSUME_YES")
        monkeypatch.setattr("sys.stdin", _FakeTtyStdin("n\n"))
        r = boost("import", moved, expect=1)
        assert r.err == ""
        assert ("the store holds the only copy of my-tool, and importing "
                "replaces it for good — continue? [y/N]") in _flat(r.out)

    @pytest.mark.parametrize("how", ["-y", "env"])
    def test_a_yes_prints_no_question(self, boost, moved, monkeypatch, how):
        monkeypatch.setattr("sys.stdin", io.StringIO(""))
        args = ["import", moved] + (["-y"] if how == "-y" else [])
        if how == "-y":
            monkeypatch.delenv("BOOST_ASSUME_YES")
        r = boost(*args)
        assert "only copy" not in r.err + r.out
