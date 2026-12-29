# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: a skill whose link leads to another link.

A tap clone is sparse, and a link says where it leads only once it is checked
out. Install fetched the first place a link names and stopped, so for
``helper.py -> ../../shared/a.py -> ../real/b.py`` it fetched ``a.py`` (a
link), called ``helper.py`` a link that "leads to nothing" and installed
without it. install, compact and drift now follow the same whole chain, and a
copy made before that is not called moved by a tap that did not move.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from boost_cli.core import catalog, checkup, gitutil, paths, registry, store

pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="symlinks need a privilege on Windows")

#: Each skill, the link it holds, and what its installed copy must hold.
SKILLS = {
    "two": ("helper.py", "../../shared/a.py", {"helper.py": "b\n"}),
    "three": ("helper.py", "../../hop/h.py", {"helper.py": "b\n"}),
    "through": ("x.py", "../../alias/lib/x.py", {"x.py": "x\n"}),
    "folder": ("d", "../../shared/d", {"d/x.py": "x\n", "d/deep.py": "b\n"}),
}
FETCHED = {"two": ["real/b.py", "shared/a.py"],
           "three": ["hop/h.py", "real/b.py", "shared/a.py"],
           "through": ["alias", "real/lib/x.py", "real/lib/deep.py"],
           "folder": ["hop/h.py", "real/b.py", "real/lib/deep.py",
                      "real/lib/x.py", "shared/a.py", "shared/d"]}


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t",
                    "-c", "user.name=t", *args],
                   check=True, capture_output=True)


def _commit(repo):
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c")


@pytest.fixture
def src(tmp_path):
    root = tmp_path / "chain-tap"
    for name in (*SKILLS, "plain"):
        d = root / "skills" / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            "---\nname: %s\ndescription: d\n---\n\nBody.\n" % name,
            encoding="utf-8")
    for rel, text in {"real/b.py": "b\n", "real/lib/x.py": "x\n",
                      "real/other.py": "not linked\n"}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    for rel, to in {"shared/a.py": "../real/b.py", "hop/h.py": "../shared/a.py",
                    "alias": "real", "shared/d": "../real/lib",
                    "real/lib/deep.py": "../../hop/h.py"}.items():
        (root / rel).parent.mkdir(exist_ok=True)
        (root / rel).symlink_to(to)
    for name, (link, to, _files) in SKILLS.items():
        (root / "skills" / name / link).symlink_to(to)
    _git_init(root)
    return root


def _git_init(root):
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True,
                   capture_output=True)
    _commit(root)


@pytest.fixture
def tap(boost, src):
    boost("tap", src)
    return registry.get("chain-tap").path


def _files(root: Path) -> dict[str, str]:
    """Every file of a copy but SKILL.md; a link in one would fail this."""
    found = [p for p in root.rglob("*") if p.name != "SKILL.md"]
    assert not [p for p in found if p.is_symlink()]
    return {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
            for p in found if p.is_file()}


def _here(clone: Path) -> list[str]:
    """What the clone has checked out outside its skills."""
    return sorted(p.relative_to(clone).as_posix() for p in clone.rglob("*")
                  if (p.is_symlink() or p.is_file())
                  and p.relative_to(clone).parts[0] not in (".git", "skills"))


def _status(boost) -> dict[str, str]:
    return {r["name"]: r["status"]
            for r in json.loads(boost("drift", "--json").out)["skills"]}


class TestTheWholeChainIsInstalled:
    @pytest.mark.parametrize("name", list(SKILLS))
    def test_the_copy_is_full_and_stays_in_sync(self, boost, tap, name):
        r = boost("install", name)
        assert "not copied" not in r.out + r.err
        assert _files(paths.store_dir() / name) == SKILLS[name][2]
        want = sorted(FETCHED[name])
        if name == "through":       # deep.py is not on this skill's way
            want.remove("real/lib/deep.py")
        assert _here(tap) == want

        assert _status(boost) == {name: "in-sync"}
        assert "every tap is already compact" in boost("compact").out
        assert _here(tap) == want
        assert _status(boost) == {name: "in-sync"}

    def test_a_project_install_is_full_too(self, boost, tap, tmp_path,
                                           monkeypatch):
        repo = tmp_path / "work"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        boost("install", "three", "--local")
        assert _files(repo / ".claude" / "skills" / "three") == SKILLS[
            "three"][2]

    def test_install_order_changes_no_copy(self, boost, tap):
        boost("install", "folder")
        boost("install", "two")
        first = store.lockfile.get_skill("two")["sha256"]
        boost("uninstall", "two")
        boost("uninstall", "folder")
        boost("compact")
        assert _here(tap) == []
        boost("install", "two")
        assert store.lockfile.get_skill("two")["sha256"] == first


class TestGitIsAskedOnlyWhenSomethingIsMissing:
    @staticmethod
    def _calls(monkeypatch, name):
        entry = next(e for e in catalog.all_entries() if e["name"] == name)
        calls: list[str] = []
        real = gitutil.run

        def spy(argv, **kw):
            calls.append(next((a for a in argv if a in (
                "sparse-checkout", "ls-files", "ls-tree")), argv[-1]))
            return real(argv, **kw)
        with monkeypatch.context() as m:
            m.setattr(gitutil, "run", spy)
            store.source_dir_for(entry)
        return calls

    @pytest.mark.parametrize("name", [*SKILLS, "plain"])
    def test_an_installed_skill_costs_no_git_call(self, boost, tap,
                                                  monkeypatch, name):
        boost("install", name)
        assert self._calls(monkeypatch, name) == []

    def test_a_skill_without_links_adds_nothing_to_its_own_fetch(
            self, boost, tap, monkeypatch):
        gitutil.is_sparse(tap)
        assert self._calls(monkeypatch, "plain") == ["sparse-checkout",
                                                     "ls-files"]


class TestChainsThatDoNotEnd:
    def _install(self, boost, src, link, to, more=()):
        d = src / "skills" / "plain"
        (d / link).symlink_to(to)
        for rel, target in more:
            (src / rel).symlink_to(target)
        _commit(src)
        boost("tap", src)
        r = boost("install", "plain")
        assert _status(boost) == {"plain": "in-sync"}
        return " ".join((r.out + r.err).split())

    def test_a_loop(self, boost, src):
        said = self._install(boost, src, "p", "../../p",
                             [("p", "q"), ("q", "p")])
        assert "the link p → ../../p leads to nothing" in said
        assert _files(paths.store_dir() / "plain") == {}

    def test_a_link_through_itself(self, boost, src):
        said = self._install(boost, src, "p", "../../p", [("p", "p/y")])
        assert "the link p → ../../p leads to nothing" in said

    def test_a_chain_out_of_the_tap(self, boost, src, tmp_path):
        (tmp_path / "secret.py").write_text("no\n", encoding="utf-8")
        said = self._install(boost, src, "s.py", "../../shared/s.py",
                             [("shared/s.py", tmp_path / "secret.py")])
        assert "s.py → ../../shared/s.py leads outside the tap" in said
        assert _files(paths.store_dir() / "plain") == {}

    def test_a_chain_back_into_the_skill(self, boost, src):
        self._install(boost, src, "s.md", "../../shared/s",
                      [("shared/s", "../skills/plain/SKILL.md")])
        copy = paths.store_dir() / "plain"
        assert (copy / "s.md").read_bytes() == (copy / "SKILL.md").read_bytes()
        clone = registry.get("chain-tap").path
        assert _here(clone) == ["shared/s"]


@pytest.fixture
def short(boost, tap, monkeypatch):
    """``two`` and ``three`` as boost installed them when it fetched only the
    first place a link names."""
    real = store.link_targets_to_fetch

    def once(repo, src):
        gitutil.materialize_paths(repo, real(repo, src))
    with monkeypatch.context() as m:
        m.setattr(store, "materialize_link_targets", once)
        boost("install", "two")
        boost("install", "three")
    assert _files(paths.store_dir() / "two") == {}
    assert _here(tap) == ["hop/h.py", "shared/a.py"]
    return tap


class TestACopyFromBeforeTheChainWasFollowed:
    IN_SYNC = {"two": "in-sync", "three": "in-sync"}  # noqa: RUF012

    def test_an_unmoved_tap_is_not_called_moved(self, boost, short):
        for _ in range(2):      # before, and after, the file is fetched
            assert _status(boost) == self.IN_SYNC
        assert "real/b.py" in _here(short)
        assert "everything up to date" in boost("update").out

    def test_nor_offline(self, boost, short, monkeypatch):
        def refuse(*_a, **_k):
            raise store.BoostError("offline")
        monkeypatch.setattr(gitutil, "_sparse_add", refuse)
        assert _status(boost) == self.IN_SYNC
        assert "every tap is already compact" in boost("compact").out
        assert _here(short) == ["hop/h.py", "shared/a.py"]

    def test_the_next_tap_move_completes_it(self, boost, short, src):
        (src / "real" / "other.py").write_text("moved\n", encoding="utf-8")
        _commit(src)
        gitutil.pull(short)
        assert _status(boost) == dict.fromkeys(self.IN_SYNC, "upstream-moved")
        assert "refreshed two" in boost("update").out
        assert _files(paths.store_dir() / "two") == {"helper.py": "b\n"}
        assert _status(boost) == self.IN_SYNC

    def test_a_pinned_one_can_be_reinstalled(self, boost, short):
        boost("pin", "two")
        assert "reinstalled two" in boost("reinstall", "two").out
        assert _files(paths.store_dir() / "two") == {"helper.py": "b\n"}

    def test_a_pinned_project_one_can_be_reinstalled(
            self, boost, tap, tmp_path, monkeypatch):
        repo = tmp_path / "work"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        with monkeypatch.context() as m:
            m.setattr(store, "materialize_link_targets", lambda *_a: None)
            boost("install", "two", "--local")
        copy = repo / ".claude" / "skills" / "two"
        assert _files(copy) == {}
        boost("pin", "two", "--local")
        boost("reinstall", "two", "--local")
        assert _files(copy) == {"helper.py": "b\n"}


class TestAProjectRepairOfAShortCopy:
    """The lock's digest is the short copy's, and a repair never moves it."""

    @pytest.fixture
    def repo(self, boost, tap, tmp_path, monkeypatch):
        repo = tmp_path / "work"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        with monkeypatch.context() as m:
            m.setattr(store, "materialize_link_targets", lambda *_a: None)
            boost("install", "two", "--local")
        return repo

    def test_a_lost_copy_comes_back_as_the_lock_has_it(self, boost, repo):
        gone = repo / ".cursor" / "skills" / "two"
        shutil.rmtree(gone)
        boost("sync")
        assert (gone / "SKILL.md").is_file()
        assert _files(gone) == {}
        assert boost("verify", "two").rc == 0

    def test_nor_when_every_copy_is_lost(self, boost, repo):
        copies = list(repo.glob(".*/skills/two"))
        assert copies
        for d in copies:
            shutil.rmtree(d)
        lock = (repo / ".boost" / "skill-lock.json").read_bytes()
        assert "re-materialized two from chain-tap" in boost("sync").out
        assert [d for d in copies if _files(d) or not (
            d / "SKILL.md").is_file()] == []
        assert (repo / ".boost" / "skill-lock.json").read_bytes() == lock
        assert boost("verify", "two").rc == 0
        assert _status(boost) == {"two": "in-sync"}

    def test_nor_when_the_tap_moved_elsewhere(self, boost, repo, src, tap):
        for d in repo.glob(".*/skills/two"):
            shutil.rmtree(d)
        (src / "real" / "other.py").write_text("moved\n", encoding="utf-8")
        _commit(src)
        gitutil.pull(tap)
        assert "re-materialized two from chain-tap" in boost("sync").out
        assert boost("verify", "two").rc == 0


class TestAShortCopyThatIsGone:
    """No copy to compare, so the source is compared as it was copied then."""

    @pytest.fixture
    def lost(self, boost, short):
        boost("pin", "two")
        shutil.rmtree(paths.store_dir() / "two")
        return short

    @pytest.mark.parametrize("cmd, said", [
        (["sync"], "reinstalled missing two from chain-tap"),
        (["reinstall", "two"], "reinstalled two")])
    def test_a_pin_on_an_unmoved_tap_lets_it_back(self, boost, lost, cmd,
                                                  said):
        assert said in boost(*cmd).out
        assert _files(paths.store_dir() / "two") == {"helper.py": "b\n"}
        assert store.lockfile.get_skill("two")["pinned"] is True

    def test_but_not_new_content(self, boost, lost, src):
        with (src / "skills" / "two" / "SKILL.md").open(
                "a", encoding="utf-8") as f:
            f.write("more\n")
        _commit(src)
        gitutil.pull(lost)
        r = boost("sync", expect=1)
        assert "two is pinned and its tap source has moved" in r.out + r.err
        assert not (paths.store_dir() / "two").exists()

    def test_a_lost_lock_still_names_the_tap(self, boost, short):
        paths.lockfile_path().unlink()
        assert "re-recorded two from chain-tap" in boost("sync").out
        assert store.lockfile.get_skill("two")["tap"] == "chain-tap"


class TestWhatAShortCopyHeld:
    def test_no_view_for_an_unreadable_or_linkless_source(self, tmp_path,
                                                          monkeypatch):
        s = tmp_path / "s"
        s.mkdir()
        (s / "a").write_text("a", encoding="utf-8")
        sha = store.util.sha256_dir(s)
        with store._short_view(s, tmp_path, sha) as view:
            assert view is None
        (s / "gone").symlink_to("nowhere")
        with store._short_view(s, tmp_path, sha) as view:
            assert view is not None
            assert [p.name for p in view.iterdir()] == ["a"]
        with store._short_view(s, tmp_path, None) as view:
            assert view is None

        def refuse(*_a, **_k):
            raise shutil.Error([("a", "b", "denied")])
        monkeypatch.setattr(store, "_copy_tree", refuse)
        with store._short_view(s, tmp_path, sha) as view:
            assert view is None

    def test_only_links_through_another_link_are_left_out(self, tmp_path):
        s = tmp_path / "skills" / "s"
        lib = tmp_path / "lib"
        s.mkdir(parents=True)
        lib.mkdir()
        (s / "SKILL.md").write_text("s", encoding="utf-8")
        (lib / "x.py").write_text("x", encoding="utf-8")
        (tmp_path / "hop.py").symlink_to("lib/x.py")
        (lib / "deep.py").symlink_to("../hop.py")   # a link to a link
        (lib / "own.py").symlink_to("x.py")
        (s / "d").symlink_to("../../lib")
        (s / "far.py").symlink_to("../../hop.py")   # a link to a link
        (s / "one.py").symlink_to("../../lib/x.py")
        (s / "two.py").symlink_to("one.py")         # through the skill's own
        out = tmp_path / "out"
        assert sorted(store._copy_tree(s, out, tmp_path, chains=False)) == [
            "d/deep.py → ../hop.py leads to another link",
            "far.py → ../../hop.py leads to another link"]
        assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*")
                      if p.name != "SKILL.md") == [
            "d", "d/own.py", "d/x.py", "one.py", "two.py"]


class TestCopiedAtHead:
    @pytest.fixture
    def case(self, boost, short):
        store.materialize_link_targets(short, short / "skills" / "two")
        entry = next(e for e in catalog.all_entries() if e["name"] == "two")
        return entry, store.lockfile.get_skill("two"), paths.store_dir() / "two"

    def test_a_part_of_the_source_at_the_same_commit(self, case):
        entry, lk, copy = case
        assert store.copied_at_head(entry, lk, copy) is True

    def test_not_without_a_copy_or_a_tap(self, case, tmp_path):
        entry, lk, copy = case
        assert store.copied_at_head(entry, lk, None) is False
        assert store.copied_at_head(entry, lk, tmp_path / "no") is False
        assert store.copied_at_head(entry | {"tap": "no"}, lk, copy) is False

    def test_not_at_another_commit(self, case):
        entry, lk, copy = case
        assert store.copied_at_head(entry, lk | {"commit": "0" * 40},
                                    copy) is False
        assert store.copied_at_head(entry, lk | {"commit": ""}, copy) is False

    def test_not_an_edited_copy(self, case):
        entry, lk, copy = case
        (copy / "SKILL.md").unlink()
        assert store.copied_at_head(entry, lk, copy) is False

    def test_not_a_copy_with_content_the_source_lacks(self, case):
        entry, lk, copy = case
        (copy / "extra.py").write_text("e\n", encoding="utf-8")
        lk = lk | {"sha256": store.util.sha256_dir(copy)}
        assert store.copied_at_head(entry, lk, copy) is False

    def test_not_a_source_outside_the_clone(self, case):
        entry, lk, copy = case
        # A project lock is a committed file: its source_dir is not ours.
        away = paths.store_dir().parent / "away"
        shutil.copytree(copy, away)
        assert store.copied_at_head(entry | {"rel_dir": str(away)}, lk,
                                    copy) is False


class TestLinkedParents:
    def test_names_missing_links_and_never_a_directory(self, tap, monkeypatch):
        asked: list[list[str]] = []
        real = gitutil.run

        def spy(argv, **kw):
            if "ls-tree" in argv:
                asked.append(argv[argv.index("--") + 1:])
            return real(argv, **kw)
        monkeypatch.setattr(gitutil, "run", spy)
        assert gitutil.linked_parents(
            tap, ["alias/lib/x.py", "real/lib/x.py", "none/x"]) == ["alias"]
        assert asked == [["alias/lib", "alias", "real/lib", "real", "none"]]
        asked.clear()
        assert gitutil.linked_parents(tap, ["x.py", "skills/x.py"]) == []
        assert gitutil.linked_parents(tap, []) == []
        gitutil.materialize_paths(tap, ["alias"])
        assert gitutil.linked_parents(tap, ["alias/x.py"]) == []
        monkeypatch.setattr(gitutil, "is_sparse", lambda _r: False)
        assert gitutil.linked_parents(tap, ["real/x.py"]) == []
        assert asked == []


class TestAChainHasALimit:
    @pytest.mark.parametrize("links, ends", [(39, True), (40, False)])
    def test_followed_up_to_it(self, tmp_path, links, ends):
        skill = tmp_path / "s"
        skill.mkdir()
        (skill / "l").symlink_to("../n1")
        for i in range(1, links + 1):
            (tmp_path / ("n%d" % i)).symlink_to("n%d" % (i + 1))
        assert store.link_targets_to_fetch(tmp_path, skill) == (
            ["n%d" % (links + 1)] if ends else [])


ONE = ("1 skill was installed without some of its files, because an older "
       "boost did not follow a link that leads to another link — `boost "
       "reinstall %s` adds them")
MANY = ("%d skills were installed without some of their files, because an "
        "older boost did not follow a link that leads to another link — "
        "`boost reinstall %s` adds them")


class TestDoctorNamesAShortCopy:
    """`boost doctor` says it as a note, offline, and `boost reinstall` ends
    it."""

    @staticmethod
    def _notes(boost) -> list[str]:
        r = boost("doctor", "--json", expect=None)
        rows = [c for c in json.loads(r.out)["checks"]
                if c["name"] == "short-copy"]
        assert [c["status"] for c in rows] == ["info"] * len(rows)
        return [c["message"] for c in rows]

    @staticmethod
    def _old_install(boost, monkeypatch, *names):
        """Install as boost did when it fetched one place per link."""
        real = store.link_targets_to_fetch
        with monkeypatch.context() as m:
            m.setattr(store, "materialize_link_targets",
                      lambda repo, src: gitutil.materialize_paths(
                          repo, real(repo, src)))
            for name in names:
                boost("install", name)

    def test_named_until_it_is_reinstalled(self, boost, short, src):
        shutil.move(src, src.with_name("remote-is-gone"))
        here = _here(short)
        rc = boost("doctor").rc
        # hop/h.py leads to shared/a.py, which `two` fetched, so `three` can
        # be followed to its end as well.
        assert self._notes(boost) == [MANY % (2, "three two")]
        assert _here(short) == here
        shutil.move(src.with_name("remote-is-gone"), src)

        boost("sync")           # the copy is there, so sync has no repair
        boost("update")
        assert self._notes(boost) == [MANY % (2, "three two")]
        boost("reinstall", "three")
        assert self._notes(boost) == [ONE % "two"]
        boost("pin", "two")
        assert self._notes(boost) == [ONE % "two"]
        boost("reinstall", "two")
        assert _files(paths.store_dir() / "two") == {"helper.py": "b\n"}
        assert self._notes(boost) == []
        assert boost("doctor").rc == rc

    def test_it_is_a_line_and_not_an_issue(self, boost, tap, monkeypatch):
        self._old_install(boost, monkeypatch, "two")
        with_note = boost("doctor")
        assert ONE % "two" in " ".join(with_note.out.split())
        boost("reinstall", "two")
        without = boost("doctor")
        assert "older boost" not in without.out
        assert with_note.rc == without.rc
        assert with_note.out.splitlines()[-1] == without.out.splitlines()[-1]

    def test_still_named_once_the_chain_is_fetched(self, boost, short):
        assert _status(boost) == {"two": "in-sync", "three": "in-sync"}
        assert "real/b.py" in _here(short)
        assert self._notes(boost) == [MANY % (2, "three two")]

    def test_a_next_link_that_is_not_here_says_nothing(self, boost, tap,
                                                       monkeypatch):
        # shared/a.py is a link git knows and has not fetched: it may dangle.
        self._old_install(boost, monkeypatch, "three")
        assert _files(paths.store_dir() / "three") == {}
        assert self._notes(boost) == []
        _status(boost)          # fetches it
        assert self._notes(boost) == [ONE % "three"]

    def test_a_directory_that_is_partly_here(self, boost, tap, src,
                                             monkeypatch):
        # Markdown is always checked out, so the old copy held it alone.
        (src / "real" / "lib" / "README.md").write_text("r\n",
                                                        encoding="utf-8")
        _commit(src)
        gitutil.pull(tap)
        self._old_install(boost, monkeypatch, "folder")
        assert _files(paths.store_dir() / "folder") == {"d/README.md": "r\n"}
        assert self._notes(boost) == [ONE % "folder"]

    def test_a_file_no_copy_takes_is_not_missing(self, boost, src,
                                                 monkeypatch):
        docs = src / "real" / "docs"
        docs.mkdir()
        for name in ("README.md", ".DS_Store"):
            (docs / name).write_text("r\n", encoding="utf-8")
        (src / "shared" / "docs").symlink_to("../real/docs")
        (src / "skills" / "plain" / "docs").symlink_to("../../shared/docs")
        _git(src, "add", "-f", "real/docs/.DS_Store")
        _commit(src)
        boost("tap", src)
        self._old_install(boost, monkeypatch, "plain")
        assert _files(paths.store_dir() / "plain") == {"docs/README.md": "r\n"}
        assert gitutil.files_at_head(registry.get("chain-tap").path,
                                     ["real/docs"]) == [
            "real/docs/.DS_Store", "real/docs/README.md"]
        assert self._notes(boost) == []

    @pytest.mark.parametrize("name", [*SKILLS, "plain"])
    def test_a_full_copy_is_not_named(self, boost, tap, name):
        boost("install", name)
        assert self._notes(boost) == []
        # Nor when the clone lost the file.
        shutil.rmtree(tap / "real", ignore_errors=True)
        assert store.is_short_copy(name, store.lockfile.get_skill(name)
                                   ) is False

    @pytest.mark.parametrize("to", ["../real/none.py", "/etc/hosts",
                                    "../../outside.py", "s.py"])
    def test_nor_a_chain_with_no_file_at_its_end(self, boost, src, to,
                                                 monkeypatch):
        (src / "shared" / "s.py").symlink_to(to)
        (src / "skills" / "plain" / "s.py").symlink_to("../../shared/s.py")
        _commit(src)
        boost("tap", src)
        self._old_install(boost, monkeypatch, "plain")
        assert _files(paths.store_dir() / "plain") == {}
        assert self._notes(boost) == []

    def test_nor_an_edited_copy(self, boost, short):
        copy = paths.store_dir() / "two"
        (copy / "mine.py").write_text("m\n", encoding="utf-8")
        assert self._notes(boost) == [ONE % "three"]
        copy = paths.store_dir() / "three"
        (copy / "SKILL.md").chmod(0o755)
        assert store.is_short_copy("three", store.lockfile.get_skill("three"))
        assert self._notes(boost) == []

    def test_nor_once_the_tap_moved(self, boost, short, src):
        (src / "real" / "other.py").write_text("moved\n", encoding="utf-8")
        _commit(src)
        gitutil.pull(short)
        assert self._notes(boost) == []

    def test_nor_a_quarantined_one(self, boost, short):
        # `boost reinstall` refuses it.
        boost("quarantine", "two")
        assert self._notes(boost) == [ONE % "three"]

    @pytest.mark.parametrize("gone", ["clone", "git", "tap", "copy"])
    def test_nor_with_nothing_to_compare(self, boost, short, gone):
        if gone == "tap":
            boost("untap", "chain-tap", "--force")
        else:
            for d in {"clone": [short], "git": [short / ".git"],
                      "copy": [paths.store_dir() / n
                               for n in ("two", "three")]}[gone]:
                shutil.rmtree(d)
        assert self._notes(boost) == []

    def test_a_read_that_fails_is_silent(self, boost, short, monkeypatch):
        lk = store.lockfile.get_skill("two")
        assert store.is_short_copy("two", lk) is True
        for exc in (OSError("unreadable"), store.BoostError("no git")):
            def fail(*_a, exc=exc):
                raise exc
            with monkeypatch.context() as m:
                m.setattr(store.util, "holds_tree", fail)
                assert store.is_short_copy("two", lk) is False
            with monkeypatch.context() as m:
                m.setattr(gitutil, "files_at_head", fail)
                assert store.is_short_copy("two", lk) is False

    def test_git_is_asked_only_about_a_chain(self, boost, short, src,
                                             monkeypatch):
        (src / "solo").mkdir()
        (src / "solo" / "s.py").write_text("s\n", encoding="utf-8")
        (src / "skills" / "plain" / "solo").symlink_to("../../solo")
        _commit(src)
        gitutil.pull(short)
        boost("install", "plain")
        boost("update")
        asked: list[list[str]] = []
        real = gitutil._exec

        def spy(argv, **kw):
            assert kw["env"]["GIT_NO_LAZY_FETCH"] == "1"
            asked.append(argv[argv.index("ls-tree"):])
            return real(argv, **kw)
        monkeypatch.setattr(gitutil, "_exec", spy)
        for name in ("plain", "two"):   # one link; a chain that is all here
            assert _files(paths.store_dir() / name) != {}
            assert store.is_short_copy(
                name, store.lockfile.get_skill(name)) is False
        assert asked == []
        assert gitutil.files_at_head(short, ["solo"]) == ["solo/s.py"]
        assert asked == [["ls-tree", "-r", "-z", "HEAD", "--", "solo"]]

    def test_no_skills_no_note(self, boost):
        assert checkup.short_copy_notes({}) == []


class TestFilesAtHead:
    def test_files_on_disk_or_not_and_no_links(self, tap):
        assert gitutil.files_at_head(
            tap, ["real/b.py", "shared", "real/lib", "none"]) == [
                "real/b.py", "real/lib/x.py"]
        assert _here(tap) == []

    def test_every_batch_is_asked(self, tap, monkeypatch):
        monkeypatch.setattr(gitutil, "_ARGV_CHARS", 1)
        assert gitutil.files_at_head(tap, ["real/b.py", "real/other.py"]) == [
            "real/b.py", "real/other.py"]

    def test_empty_when_git_cannot_say(self, tap, tmp_path, monkeypatch):
        assert gitutil.files_at_head(tmp_path / "none", ["real"]) == []

        def hang(argv, **kw):
            raise subprocess.TimeoutExpired(argv, kw["timeout"])
        monkeypatch.setattr(gitutil, "_exec", hang)
        assert gitutil.files_at_head(tap, ["real"]) == []
        assert gitutil.files_at_head(tap, []) == []
