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
  re-points it declined off a TTY without saying what it asked;
- `import <skill package>` (a `.skill`/`.zip` skill-creator or Claude.ai
  hands out) said "is a file, not a directory" and named no way in.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tarfile
import threading
import warnings
import zipfile

import pytest

from boost_cli.core import journal, paths, util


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

    @pytest.mark.parametrize("first,second", [
        ("café-helper", "cafe-helper"),
        ("cafe-helper", "café-helper"),
    ])
    def test_all_skips_a_second_skill_that_slugs_onto_a_taken_name(
            self, boost, sandbox, tmp_path, first, second):
        # Before the slug, café-helper was refused and rc was 1. Slugged, it
        # landed on the same lock row as cafe-helper: the second install
        # replaced the first and the summary counted both.
        root = tmp_path / "R"
        a = _skill(root, "skills/a", first)
        _skill(root, "skills/b", second)
        r = boost("import", root, "--all", expect=1)
        assert ("skills/b: not imported — it installs as cafe-helper, which "
                "skills/a took earlier in this run") in _flat(r.out)
        assert "Imported 1 skill" in r.out
        assert r.out.count("imported cafe-helper") == 1
        assert sorted(_lock()) == ["cafe-helper"]
        assert _lock()["cafe-helper"]["source_dir"] == str(a)
        copy = (paths.store_dir() / "cafe-helper" / "SKILL.md").read_text(
            encoding="utf-8")
        assert "# %s\n" % first in copy

    def test_all_keeps_importing_per_agent_copies_of_one_skill(
            self, boost, sandbox, tmp_path):
        # A repo shipping one skill under .claude/ and .cursor/ has two dirs
        # with one name and no slug; that imported cleanly before, and does.
        root = tmp_path / "R"
        _skill(root, ".claude/skills/x-tool", "x-tool")
        _skill(root, ".cursor/skills/x-tool", "x-tool")
        r = boost("import", root, "--all")
        assert "not imported" not in r.out + r.err
        assert sorted(_lock()) == ["x-tool"]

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
        # boost prints the path with forward slashes on Windows too.
        assert ("exported 1 skill → %s" % made.resolve().as_posix()
                in _flat(r.out))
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

    @pytest.mark.parametrize(("flags", "name", "cmd"), [
        ((), "exp.tar.gz", "mkdir DIR && tar -xzf ARCHIVE -C DIR"),
        (("--zip",), "exp.zip", "unzip ARCHIVE -d DIR"),
    ])
    def test_an_archive_on_stdin_says_to_extract_it_first(
            self, boost, installed, tmp_path, monkeypatch, flags, name, cmd):
        # `bundle install - < exp.tar.gz` said to save it as UTF-8. There is
        # no path to name, so the hint names the file as ARCHIVE, as DIR.
        data = _export(boost, tmp_path, *flags, name=name).read_bytes()
        monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(data),
                                                          encoding="utf-8"))
        r = boost("bundle", "install", "-", expect=1)
        assert _flat(r.err) == (
            "Error: <stdin> is a boost export archive, not a Boostfile "
            "hint: extract it first (`%s`), then `boost bundle install "
            "DIR/Boostfile`" % cmd)

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX named pipes")
    def test_a_named_pipe_is_not_opened_twice(self, boost, installed,
                                              tmp_path):
        # The archive sniff reopened the path once the read failed: on a
        # named pipe that read had drained, the open waited for a writer
        # that never came. It gets the error it got before the sniff.
        data = _export(boost, tmp_path).read_bytes()
        fifo = tmp_path / "bf"
        os.mkfifo(fifo)

        def feed():
            with open(fifo, "wb") as w:
                w.write(data)
        threading.Thread(target=feed, daemon=True).start()
        with _released(fifo) as stalled:
            r = boost("bundle", "install", fifo, expect=1)
        assert not stalled, "bundle install opened the drained pipe again"
        assert "is not UTF-8 text" in r.err
        assert "save the Boostfile as UTF-8" in r.err


@contextlib.contextmanager
def _released(fifo, seconds=5.0):
    """Yield a list that is non-empty if the body blocked on ``fifo``.

    After ``seconds`` a watchdog keeps opening the pipe's write end, which
    releases a reader blocked in open(), so a regression fails the test
    instead of hanging the worker.
    """
    done = threading.Event()
    stalled: list[bool] = []

    def watch():
        if done.wait(seconds):
            return
        stalled.append(True)
        while not done.is_set():
            with contextlib.suppress(OSError):   # ENXIO: no reader yet
                os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
            done.wait(0.1)
    threading.Thread(target=watch, daemon=True).start()
    try:
        yield stalled
    finally:
        done.set()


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


# ── (f) a skill package: the .skill/.zip skill-creator and Claude.ai hand out

def _package(tmp_path, name="pdf", archive_name="pdf.skill"):
    """A package as skill-creator's package_skill.py writes one."""
    src = _skill(tmp_path / "src", name, name)
    (src / "scripts").mkdir()
    (src / "scripts" / "fill.py").write_text("print('fill')\n", encoding="utf-8")
    dest = tmp_path / archive_name
    with zipfile.ZipFile(str(dest), "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(src.rglob("*")):
            if f.is_file():
                zf.write(f, f.relative_to(src.parent).as_posix())
    return dest


def _package_zip(path, members):
    """A zip of ``(name, data)`` members, for shapes _package cannot make."""
    with zipfile.ZipFile(str(path), "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members:
            zf.writestr(name, data)
    return path


def _leftovers():
    """The `.boost-` staging dirs an import left in the store."""
    return sorted(p.name for p in paths.store_dir().iterdir()
                  if p.name.startswith(".boost-"))


def _skills_in_store():
    return sorted(p.name for p in paths.store_dir().iterdir()
                  if not p.name.startswith("."))


class TestImportASkillPackage:
    @pytest.mark.parametrize("archive_name", ["pdf.skill", "pdf.zip"])
    def test_a_package_imports_into_every_agent(self, boost, sandbox,
                                                 tmp_path, monkeypatch,
                                                 archive_name):
        _package(tmp_path, archive_name=archive_name)
        monkeypatch.chdir(tmp_path)
        r = boost("import", archive_name)
        assert "Imported pdf; quality score" in r.out
        store = paths.store_dir() / "pdf"
        assert (store / "scripts" / "fill.py").read_text(
            encoding="utf-8") == "print('fill')\n"
        assert os.path.realpath(sandbox / ".claude" / "skills" / "pdf") == (
            os.path.realpath(store))
        assert _skills_in_store() == ["pdf"]
        assert _leftovers() == []

    def test_the_lock_records_the_store_copy_as_the_source(
            self, boost, sandbox, tmp_path):
        # The extraction is deleted when the import returns, so recording it
        # left a row `reinstall` called "gone — moved it?" forever. The store
        # copy is the one copy boost can read again, as for a skill `boost
        # sync` adopts; the package file is named in the journal.
        pkg = _package(tmp_path)
        boost("import", pkg)
        row = _lock()["pdf"]
        assert row["tap"] == "local"
        assert row["source_dir"] == str(paths.store_dir() / "pdf")
        assert row["source_url"] == ""
        (event,) = journal.events(action="import")
        assert event["subject"] == "pdf"
        assert event["source"] == str(pkg)
        assert ".boost-" not in json.dumps(row) + json.dumps(event)

    def test_a_relative_package_path_is_journalled_absolute(
            self, boost, sandbox, tmp_path, monkeypatch):
        _package(tmp_path)
        monkeypatch.chdir(tmp_path)
        boost("import", "./pdf.skill")
        (event,) = journal.events(action="import")
        assert event["source"] == str(tmp_path / "pdf.skill")

    def test_reinstall_info_verify_and_doctor_read_the_row(self, boost,
                                                           sandbox, tmp_path):
        boost("import", _package(tmp_path))
        r = boost("reinstall", "pdf")
        assert ("pdf is kept in the store itself, so there is nothing to "
                "reinstall it from — skipped") in _flat(r.out)
        assert "is gone" not in r.err
        info = _flat(boost("info", "pdf").out)
        assert "source %s" % paths.tilde(paths.store_dir() / "pdf") in info
        assert "OK" in boost("verify", "pdf").out
        assert "pdf" not in boost("doctor", expect=None).err

    def test_a_second_import_asks_before_replacing_the_only_copy(
            self, boost, sandbox, tmp_path, monkeypatch):
        pkg = _package(tmp_path)
        boost("import", pkg)
        monkeypatch.delenv("BOOST_ASSUME_YES")
        monkeypatch.setattr("sys.stdin", io.StringIO(""))
        r = boost("import", pkg, expect=1)
        assert _flat(r.err) == (
            "! the store holds the only copy of pdf, and importing "
            "replaces it for good")
        assert "cancelled" in r.out
        assert _leftovers() == []
        r = boost("import", pkg, "-y")
        assert "Imported pdf" in r.out

    def test_name_renames_it(self, boost, sandbox, tmp_path):
        boost("import", _package(tmp_path), "--name", "my-pdf")
        assert sorted(_lock()) == ["my-pdf"]
        assert _lock()["my-pdf"]["source_dir"] == str(
            paths.store_dir() / "my-pdf")

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
    def test_an_executable_script_stays_executable(self, boost, sandbox,
                                                   tmp_path):
        pkg = _package(tmp_path)
        script = tmp_path / "src" / "pdf" / "scripts" / "run.sh"
        script.write_text("#!/bin/sh\n", encoding="utf-8")
        script.chmod(0o755)
        with zipfile.ZipFile(str(pkg), "a") as zf:
            zf.write(script, "pdf/scripts/run.sh")
        boost("import", pkg)
        got = paths.store_dir() / "pdf" / "scripts" / "run.sh"
        assert os.access(got, os.X_OK)
        assert _lock()["pdf"]["exec"] == ["scripts/run.sh"]

    def test_a_refused_package_installs_nothing_and_leaves_nothing(
            self, boost, sandbox, tmp_path):
        pkg = _package_zip(tmp_path / "evil.skill", [
            ("pdf/SKILL.md", "---\nname: pdf\ndescription: x.\n---\n"),
            ("pdf/../../escaped.md", "x")])
        r = boost("import", pkg, expect=1)
        assert ("is a skill package, but its entry pdf/../../escaped.md is "
                "not a plain path inside its folder") in _flat(r.err)
        assert not paths.lockfile_path().exists() or "pdf" not in _lock()
        assert _skills_in_store() == []
        assert _leftovers() == []
        assert not (tmp_path.parent / "escaped.md").exists()

    def test_a_file_url_gets_a_hint_unzip_can_follow(self, boost, sandbox,
                                                      tmp_path):
        # A second entry of one name: refused while extracting, with the
        # unzip that imports it by hand. It named the `file://` URL as
        # typed, a path unzip cannot open.
        pkg = tmp_path / "dup.skill"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)   # "Duplicate name"
            _package_zip(pkg, [
                ("pdf/SKILL.md", "---\nname: pdf\ndescription: x.\n---\n"),
                ("pdf/a.md", "one"), ("pdf/a.md", "two")])
        r = boost("import", pkg.as_uri(), expect=1)
        err = _flat(r.err)
        assert "cannot extract %s: " % pkg.as_uri() in err
        assert ("extract it yourself (`unzip %s -d DIR`), then `boost import "
                "DIR/pdf`" % util.shell_arg(str(pkg))) in err
        assert "unzip file:" not in err
        assert _skills_in_store() == []
        assert _leftovers() == []

    def test_a_policy_refusal_leaves_no_extraction_behind(
            self, boost, sandbox, tmp_path):
        boost("policy", "set", "max_skills", "0")
        r = boost("import", _package(tmp_path), expect=1)
        assert "policy blocks installing pdf" in r.err
        assert _skills_in_store() == []
        assert _leftovers() == []

    def test_a_zip_of_several_skills_names_what_it_holds(
            self, boost, sandbox, tmp_path, monkeypatch):
        _package_zip(tmp_path / "skills.zip", [
            ("pdf/SKILL.md", "x"), ("docx/SKILL.md", "x")])
        _package_zip(tmp_path / "flat.zip", [("SKILL.md", "x"),
                                             ("ref.md", "x")])
        _package_zip(tmp_path / "repo-main.zip", [
            ("repo-main/skills/pdf/SKILL.md", "x")])
        monkeypatch.chdir(tmp_path)
        for f, tops in (("skills.zip", "docx, pdf"),
                        ("flat.zip", "SKILL.md, ref.md"),
                        ("repo-main.zip", "repo-main")):
            r = boost("import", f, expect=1)
            assert r.err == (
                "Error: %s is not a skill package — it holds %s at its top, "
                "not one folder with SKILL.md directly in it\n"
                "  hint: extract it (`unzip %s -d DIR`), then "
                "`boost import DIR`\n" % (f, tops, f))

    def test_a_long_top_level_is_cut_short(self, boost, sandbox, tmp_path,
                                           monkeypatch):
        _package_zip(tmp_path / "many.zip", [
            ("s%d/SKILL.md" % i, "x") for i in range(7)])
        monkeypatch.chdir(tmp_path)
        r = boost("import", "many.zip", expect=1)
        assert "it holds s0, s1, s2, s3 and 3 more at its top" in r.err

    def test_a_zip_with_no_skill_in_it_is_still_a_file(self, boost, sandbox,
                                                       tmp_path, monkeypatch):
        _package_zip(tmp_path / "docs.zip", [("docs/README.md", "x")])
        monkeypatch.chdir(tmp_path)
        r = boost("import", "docs.zip", expect=1)
        assert r.err == (
            "Error: docs.zip is a file, not a directory\n"
            "  hint: pass the skill's directory or a git URL\n")

    def test_the_unzip_route_still_works(self, boost, sandbox, tmp_path):
        pkg = _package(tmp_path)
        d = tmp_path / "DIR"
        with zipfile.ZipFile(str(pkg)) as zf:
            zf.extractall(d)   # noqa: S202 — the archive this test wrote
        r = boost("import", d / "pdf")
        assert "Imported pdf" in r.out
        assert _lock()["pdf"]["source_dir"] == str(d / "pdf")
