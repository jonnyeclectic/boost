# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: `boost compact` narrows existing clones to the Markdown cone.

Taps clone sparse from now on, but a machine that has been tapping for a while
has full clones already on disk — 458 of them, 12 GB, on the machine this was
built for. `compact` narrows them in place: applying the sparse cone to an
existing clone drops the freight out of the working tree without touching the
network. Measured on `github/awesome-copilot`: 177 MB -> 93 MB, all 1,736
Markdown files still there and zero non-Markdown files left.

The remaining floor is `.git` itself (76 MB of that 93 MB), because a clone that
already downloaded every blob cannot be made blobless in place. `--reclone`
trades network time for that last chunk.

The stat-cache detail is load-bearing and has its own test: git refuses to
remove a path it considers not up to date, so a clone whose mtimes have moved
(a restored backup, a copied BOOST_HOME) silently keeps every file and reports
success. `compact` refreshes the index first.
"""
from __future__ import annotations

import json
import subprocess
import sys
from typing import ClassVar

import pytest

from boost_cli.core import gitutil, paths, registry, util
from boost_cli.errors import BoostError


def _fat_clone(src, dest):
    """A full (non-sparse) clone, as every pre-existing tap on disk is."""
    gitutil.clone_shallow(str(src), dest, sparse=False)
    return dest


def _repo(dest):
    """A git repo shipping Markdown beside a chunk of freight."""
    (dest / "skills" / "demo" / "assets").mkdir(parents=True)
    (dest / "skills" / "demo" / "SKILL.md").write_text(
        "---\nname: demo\ndescription: d\n---\n\nBody.\n", encoding="utf-8")
    (dest / "skills" / "demo" / "assets" / "blob.bin").write_text(
        "x" * 50_000, encoding="utf-8")
    (dest / "node_modules").mkdir()
    (dest / "node_modules" / "pkg.js").write_text("y" * 50_000, encoding="utf-8")
    for argv in (["init", "-q", "-b", "main"], ["add", "-A"],
                 ["-c", "user.email=t@t", "-c", "user.name=t",
                  "commit", "-qm", "init"]):
        subprocess.run(["git", *argv], cwd=dest, check=True, capture_output=True)
    return dest


class TestCompactNarrowsInPlace:
    def test_freight_leaves_the_working_tree(self, boost, sandbox, tmp_path):
        src = _repo(tmp_path / "src")
        boost("tap", str(src))
        clone = registry.list_taps()[0].path
        # Simulate the pre-existing full clones this command exists for.
        gitutil.run(["-C", str(clone), "sparse-checkout", "disable"])
        assert (clone / "node_modules" / "pkg.js").exists()

        boost("compact")

        assert not (clone / "node_modules" / "pkg.js").exists()
        assert not (clone / "skills" / "demo" / "assets" / "blob.bin").exists()

    def test_markdown_survives(self, boost, sandbox, tmp_path):
        src = _repo(tmp_path / "src")
        boost("tap", str(src))
        clone = registry.list_taps()[0].path
        gitutil.run(["-C", str(clone), "sparse-checkout", "disable"])

        boost("compact")

        assert (clone / "skills" / "demo" / "SKILL.md").exists()

    def test_the_catalog_is_unchanged(self, boost, sandbox, tmp_path):
        """Narrowing must not cost the machine a single indexed item."""
        from boost_cli.core import catalog

        src = _repo(tmp_path / "src")
        boost("tap", str(src))
        before = {(e["kind"], e["name"]) for e in catalog.all_entries()}

        boost("compact")

        assert {(e["kind"], e["name"]) for e in catalog.all_entries()} == before

    def test_dry_run_changes_nothing_and_names_a_real_figure(
            self, boost, sandbox, tmp_path):
        """The tap ships ~100 KB of freight; a run reporting 0 B is the bug
        where every path was excluded because clones live under ~/.boost."""
        src = _repo(tmp_path / "src")
        boost("tap", str(src))
        clone = registry.list_taps()[0].path
        gitutil.run(["-C", str(clone), "sparse-checkout", "disable"])

        res = boost("compact", "--dry-run")

        assert (clone / "node_modules" / "pkg.js").exists()
        assert "would" in res.out.lower()
        assert "0 B would be freed" not in res.out
        assert "1 tap(s)" in res.out

    def test_a_stale_stat_cache_does_not_silently_skip_the_repo(
            self, boost, sandbox, tmp_path):
        """git leaves paths it thinks are dirty; a copied BOOST_HOME hits this."""
        src = _repo(tmp_path / "src")
        boost("tap", str(src))
        clone = registry.list_taps()[0].path
        gitutil.run(["-C", str(clone), "sparse-checkout", "disable"])
        # Move every mtime so git's cached stat data no longer matches.
        for pth in clone.rglob("*"):
            if pth.is_file() and ".git" not in pth.parts:
                os_utime(pth)

        boost("compact")

        assert not (clone / "node_modules" / "pkg.js").exists(), (
            "compact must refresh the index before narrowing")

    def test_an_installed_skills_files_stay_complete(
            self, boost, sandbox, tmp_path):
        """Compacting must not strip the assets of a skill already installed."""
        src = _repo(tmp_path / "src")
        boost("tap", str(src))
        boost("install", "demo")

        boost("compact")

        dest = paths.store_dir() / "demo"
        assert (dest / "assets" / "blob.bin").exists(), (
            "installed copy lost its assets")

    def test_dry_run_does_not_promise_back_the_provenance_files(
            self, boost, sandbox, tmp_path):
        """`.boost/` survives the cone, so it is not freed and must not be counted."""
        src = _repo(tmp_path / "src")
        (src / ".boost").mkdir()
        (src / ".boost" / "tap.manifest").write_text("m" * 40_000, encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=src, check=True, capture_output=True)
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                        "commit", "-qm", "prov"], cwd=src, check=True,
                       capture_output=True)
        boost("tap", str(src))
        gitutil.run(["-C", str(registry.list_taps()[0].path),
                     "sparse-checkout", "disable"])

        res = boost("compact", "--dry-run")

        # 100 KB of freight is reported; the 40 KB manifest is kept, not freed.
        assert "0 B would be freed" not in res.out
        assert "140" not in res.out and "1.4" not in res.out, (
            "the manifest was counted as freight: %s" % res.out)

    def test_it_reports_what_it_freed(self, boost, sandbox, tmp_path):
        src = _repo(tmp_path / "src")
        boost("tap", str(src))
        gitutil.run(["-C", str(registry.list_taps()[0].path),
                     "sparse-checkout", "disable"])

        res = boost("compact")

        assert "freed" in res.out.lower()

    def test_compacting_twice_is_harmless(self, boost, sandbox, tmp_path):
        src = _repo(tmp_path / "src")
        boost("tap", str(src))

        boost("compact")
        res = boost("compact")

        assert res.rc == 0
        assert (registry.list_taps()[0].path / "skills" / "demo" / "SKILL.md").exists()


class TestRecloneHonoursThePin:
    """`--reclone` used to hand the tap's URL straight to `clone_shallow`
    with no regard for `tap.pin`, so a pinned tap silently landed on HEAD:
    config.json, the catalog cache and `boost taps` kept naming the old
    commit while the clone on disk had moved.
    """

    def test_a_pinned_tap_reclones_back_onto_its_pin(self, boost, sandbox,
                                                     tmp_path):
        from boost_cli.core import gitutil, registry

        src = _repo(tmp_path / "src")
        pin_sha = gitutil.head_commit(src)
        boost("tap", "--at", pin_sha, str(src))
        # Move the upstream past the pinned commit, so a naive reclone would
        # land on a different tree than the one boost is pinned to.
        (src / "b.txt").write_text("two\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=src, check=True,
                       capture_output=True)
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                        "commit", "-qm", "second"], cwd=src, check=True,
                       capture_output=True)

        boost("compact", "--reclone")

        clone = registry.list_taps()[0].path
        assert gitutil.head_commit(clone) == pin_sha
        assert registry.list_taps()[0].pin == pin_sha
        assert not (clone / "b.txt").exists()

    def test_a_reclone_is_never_silently_folded_into_already_compact(
            self, boost, sandbox, tmp_path):
        """A pinned tap's reclone lands on an identical tree — before < after
        never fires — so the report must not fall back to "already compact"
        and hide that the clone moved and came back.
        """
        from boost_cli.core import gitutil

        src = _repo(tmp_path / "src")
        pin_sha = gitutil.head_commit(src)
        boost("tap", "--at", pin_sha, str(src))

        res = boost("compact", "--reclone")

        assert "already compact" not in res.out.lower()
        assert "freed" in res.out.lower()

    def test_a_pin_it_cannot_reach_keeps_the_clone_on_its_pin(
            self, boost, sandbox, tmp_path, monkeypatch):
        """What must never happen is a clone sitting on HEAD with the old pin
        still recorded beside it: the next `update` reads `is_cloned` true
        plus a pin and answers "pinned at <sha> (skipped)" forever, for a tree
        that is not on that commit. The re-clone is staged beside the tap, so
        an unreachable pin discards the staged copy and leaves the old clone,
        which *is* on the pin. (`--reclone` used to delete the old clone first
        and so could only avoid the lie by leaving no clone at all.)
        """
        from boost_cli.core import gitutil, registry
        from boost_cli.errors import BoostError

        src = _repo(tmp_path / "src")
        pin_sha = gitutil.head_commit(src)
        boost("tap", "--at", pin_sha, str(src))
        clone = registry.list_taps()[0].path
        # Upstream moves on, so a clone left on HEAD is not on the pin.
        _advance(src)
        assert gitutil.head_commit(src) != pin_sha
        before = _worktree(clone)

        def unreachable(repo, sha):
            raise BoostError("could not check out %s" % sha[:7])

        monkeypatch.setattr(gitutil, "checkout_commit", unreachable)

        # The only tap failed, so the sweep failed — `boost update`'s rule.
        res = boost("compact", "--reclone", expect=1)

        assert gitutil.head_commit(clone) == pin_sha
        assert _worktree(clone) == before
        assert not (clone / "NEW.md").exists()
        assert _no_staging(clone)
        # The diagnostic names the *pin* and says the clone is still there.
        out = " ".join(res.out.split())
        assert ("could not compact src (existing clone kept): "
                "could not check out %s" % pin_sha[:7]) in out
        assert "is not cloned" not in out
        tap = registry.list_taps()[0]
        assert tap.pin == pin_sha
        assert tap.is_cloned


def _advance(src):
    """One more commit upstream, adding a file the cone checks out."""
    (src / "NEW.md").write_text("new\n", encoding="utf-8")
    for argv in (["add", "-A"], ["-c", "user.email=t@t", "-c", "user.name=t",
                                 "commit", "-qm", "second"]):
        subprocess.run(["git", *argv], cwd=src, check=True,
                       capture_output=True)


def _no_staging(clone) -> bool:
    return not clone.with_name(clone.name + registry.RECLONE_SUFFIX).exists()


class TestAFailedRecloneKeepsTheClone:
    """`--reclone` deleted each clone before it downloaded the replacement,
    so one offline run removed every tap, and for an upstream that was gone
    for good it removed the only copy."""

    @pytest.fixture()
    def two_offline(self, boost, sandbox, tmp_path):
        srcs = [_repo(tmp_path / n) for n in ("one", "two")]
        for src in srcs:
            boost("tap", str(src))
        for src in srcs:
            src.rename(src.with_name(src.name + ".off"))
        return {t.name: t.path for t in registry.list_taps()}

    def test_offline_every_clone_survives(self, boost, two_offline):
        trees = {n: _worktree(p) for n, p in two_offline.items()}

        res = boost("compact", "--reclone", expect=1)

        out = " ".join(res.out.split())
        for name, clone in two_offline.items():
            assert ("could not compact %s (existing clone kept): git clone "
                    "failed" % name) in out
            assert _worktree(clone) == trees[name]
            assert gitutil.head_commit(clone)
            assert _no_staging(clone)
        # ...and still serves: nothing here needs the remote.
        boost("cat", "one:demo")

    def test_a_plain_failure_claims_nothing_about_a_kept_clone(
            self, boost, sandbox, tmp_path, monkeypatch):
        boost("tap", str(_repo(tmp_path / "src")))

        def refuse(*_a, **_k):
            raise BoostError("sparse-checkout failed")

        monkeypatch.setattr(gitutil, "narrow", refuse)
        res = boost("compact", expect=1)
        assert "could not compact src: sparse-checkout failed" in res.out
        assert "existing clone kept" not in res.out

    def test_an_installed_skill_it_cannot_fetch_keeps_the_old_clone(
            self, boost, sandbox, tmp_path, monkeypatch):
        """The new clone holds Markdown only until the installed skills'
        files are fetched. Swapped in before that, a connection lost in
        between cost the files the old clone had."""
        boost("tap", str(_repo(tmp_path / "src")))
        boost("install", "demo")
        clone = registry.list_taps()[0].path
        before = _worktree(clone)
        assert "skills/demo/assets/blob.bin" in before
        real = gitutil._sparse_add

        def drop(repo, patterns, what):
            if repo.name != clone.name:
                raise BoostError("could not fetch %s from the %s tap: gone"
                                 % (what, repo.name),
                                 hint="retry %s" % repo.name)
            real(repo, patterns, what)

        monkeypatch.setattr(gitutil, "_sparse_add", drop)
        res = boost("compact", "--reclone", expect=1)

        assert ("could not compact src (existing clone kept): could not fetch "
                "skills/demo from the src tap: gone — retry src") in " ".join(
                    res.out.split())
        assert _worktree(clone) == before
        assert _no_staging(clone)

    def test_a_failure_after_the_swap_claims_nothing_either(
            self, boost, sandbox, tmp_path, monkeypatch):
        """The new clone is in place by then, so no old one was kept."""
        from boost_cli.core import catalog
        boost("tap", str(_repo(tmp_path / "src")))

        def refuse(_tap):
            raise BoostError("cache is unwritable")

        monkeypatch.setattr(catalog, "rebuild_tap", refuse)
        res = boost("compact", "--reclone", expect=1)
        assert "could not compact src: cache is unwritable" in res.out
        assert "existing clone kept" not in res.out

    def test_a_clone_lost_in_the_swap_is_not_called_kept(
            self, boost, sandbox, tmp_path, monkeypatch):
        boost("tap", str(_repo(tmp_path / "src")))
        clone = registry.list_taps()[0].path

        def refuse(_src, _dst):
            raise OSError("no")

        monkeypatch.setattr(registry.os, "replace", refuse)
        res = boost("compact", "--reclone", expect=1)
        assert not clone.exists()
        assert "could not move the new clone into" in res.out
        assert "existing clone kept" not in res.out

    def test_the_dry_run_says_the_old_clone_goes_last(self, boost, sandbox,
                                                      tmp_path):
        boost("tap", str(_repo(tmp_path / "src")))
        out = " ".join(boost("compact", "--reclone", "--dry-run").out.split())
        assert ("would re-clone src — downloads a blobless clone (size set by "
                "the remote), then removes the old one: ") in out
        assert " of git objects" in out
        assert "1 tap(s) would be re-cloned · " in out
        assert " removed once each new clone is ready" in out
        assert "removed first" not in out

    def test_a_reclone_in_one_process_keeps_an_installed_skill_whole(
            self, boost, sandbox, tmp_path):
        """The is-sparse answer is memoised per path. The old clone was full;
        the one swapped in is sparse, and a stale "full" skipped the installed
        skill's assets."""
        boost("tap", str(_repo(tmp_path / "src")))
        boost("install", "demo")
        clone = registry.list_taps()[0].path
        gitutil.run(["-C", str(clone), "sparse-checkout", "disable"])
        gitutil._SPARSE.clear()
        assert gitutil.is_sparse(clone) is False

        boost("compact", "--reclone")

        assert (clone / "skills" / "demo" / "assets" / "blob.bin").is_file()
        assert not (clone / "node_modules").exists()


def os_utime(pth):
    import os
    st = pth.stat()
    os.utime(pth, (st.st_atime + 10_000, st.st_mtime + 10_000))


class TestANamedTapIsAnsweredAboutThatTap:
    """`boost compact <tap>` is a question about one tap, so a tap with no
    clone is the answer — not something filtered away into a green, global
    "no cloned taps to compact" that never names it. The sweep form stays
    quiet, as `boost update` does for a sweep."""

    @staticmethod
    def _uncloned(boost, tmp_path, name="src"):
        from boost_cli.core import util
        src = _repo(tmp_path / name)
        boost("tap", str(src))
        tap = next(t for t in registry.list_taps() if t.name == name)
        util.rmtree(tap.path)
        return tap

    def test_named_uncloned_tap_is_named_and_fails(self, boost, sandbox,
                                                   tmp_path):
        tap = self._uncloned(boost, tmp_path)
        res = boost("compact", tap.name, expect=1)
        assert "no cloned taps" not in res.out
        # doctor's sentence for the same condition, naming this tap.
        assert "tap src not cloned — run `boost update`" in res.out

    def test_named_uncloned_tap_in_json_is_a_failed_row(self, boost, sandbox,
                                                        tmp_path):
        import json
        tap = self._uncloned(boost, tmp_path)
        res = boost("compact", tap.name, "--json", expect=1)
        d = json.loads(res.out)                  # the warning went to stderr
        assert d["ok"] is False and d["count"] == 0
        assert d["taps"] == [{"tap": "src",
                              "error": "not cloned — run `boost update`"}]
        assert "src not cloned" in res.err

    def test_dry_run_answers_the_same_way(self, boost, sandbox, tmp_path):
        tap = self._uncloned(boost, tmp_path)
        res = boost("compact", tap.name, "--dry-run", expect=1)
        assert "src not cloned" in res.out
        assert "no cloned taps" not in res.out

    def test_the_cloned_half_of_a_named_pair_is_still_compacted(
            self, boost, sandbox, tmp_path):
        import json
        gone = self._uncloned(boost, tmp_path, "gone")
        src = _repo(tmp_path / "src")
        boost("tap", str(src))
        clone = next(t for t in registry.list_taps() if t.name == "src").path
        gitutil.run(["-C", str(clone), "sparse-checkout", "disable"])

        res = boost("compact", "src", gone.name, "--json", expect=1)

        d = json.loads(res.out)
        assert d["ok"] is False and d["count"] == 1
        assert {r["tap"] for r in d["taps"]} == {"src", "gone"}
        assert not (clone / "node_modules" / "pkg.js").exists()

    def test_named_cloned_dry_run_passes(self, boost, sandbox, tmp_path):
        import json
        src = _repo(tmp_path / "src")
        boost("tap", str(src))
        d = json.loads(boost("compact", "src", "--dry-run", "--json").out)
        assert d["ok"] is True

    def test_the_sweep_stays_quiet_about_a_missing_clone(self, boost, sandbox,
                                                         tmp_path):
        self._uncloned(boost, tmp_path)
        res = boost("compact")                   # rc 0: nothing was asked of it
        assert "no cloned taps to compact" in res.out
        assert "not cloned" not in res.out

    def test_a_failed_named_tap_gets_no_all_clear(self, boost, sandbox,
                                                  tmp_path, monkeypatch):
        from boost_cli.errors import BoostError
        src = _repo(tmp_path / "src")
        boost("tap", str(src))

        def refuse(path, **_keep):
            raise BoostError("sparse-checkout failed")

        monkeypatch.setattr(gitutil, "narrow", refuse)
        res = boost("compact", "src", expect=1)
        assert "could not compact src" in res.out
        assert "already compact" not in res.out
        # A sweep whose every tap failed fails too, as `boost update` does.
        res = boost("compact", expect=1)
        assert "already compact" not in res.out

    def test_a_partial_sweep_passes_but_certifies_only_the_rest(
            self, boost, sandbox, tmp_path, monkeypatch):
        from boost_cli.errors import BoostError
        for name in ("good", "bad"):
            boost("tap", str(_repo(tmp_path / name)))
        real = gitutil.narrow

        def refuse_bad(path, **keep):
            if path.name == "bad":
                raise BoostError("sparse-checkout failed")
            return real(path, **keep)

        monkeypatch.setattr(gitutil, "narrow", refuse_bad)
        res = boost("compact")                   # one tap got through: rc 0
        assert "could not compact bad" in res.out
        assert "every other tap is already compact" in res.out
        assert "every tap is already compact" not in res.out


class TestTheWheelTapIsNotACloneToCompact:
    """boost's own tap (`url: builtin:boost`) is a plain directory copied out
    of the wheel. compact handled it as a git clone: every sweep warned
    "not a git repository", `--reclone --dry-run` promised a re-clone, and
    the real `--reclone` deleted it and then failed to clone `builtin:boost`.
    """

    @staticmethod
    def _with_builtin(boost, tmp_path):
        from boost_cli.core import builtin, catalog
        tap = builtin.ensure_tap()
        catalog.rebuild_tap(tap)
        boost("tap", str(_repo(tmp_path / "src")))
        assert tap.path.is_dir()
        return tap

    def test_the_sweep_is_clean(self, boost, sandbox, tmp_path):
        tap = self._with_builtin(boost, tmp_path)
        res = boost("compact")
        assert "could not" not in res.out + res.err
        assert "boost/builtin" not in res.out
        assert "✓ every tap is already compact" in res.out
        assert tap.path.is_dir()

    def test_reclone_dry_run_promises_nothing_for_it(self, boost, sandbox,
                                                     tmp_path):
        self._with_builtin(boost, tmp_path)
        res = boost("compact", "--reclone", "--dry-run")
        assert "boost/builtin" not in res.out
        assert "would re-clone src" in res.out
        assert "1 tap(s) would be re-cloned" in res.out

    def test_reclone_leaves_it_in_place(self, boost, sandbox, tmp_path):
        tap = self._with_builtin(boost, tmp_path)
        before = sorted(p.relative_to(tap.path).as_posix()
                        for p in tap.path.rglob("*"))
        assert before
        boost("compact", "--reclone")
        assert sorted(p.relative_to(tap.path).as_posix()
                      for p in tap.path.rglob("*")) == before

    def test_named_it_says_there_is_nothing_to_compact(self, boost, sandbox,
                                                       tmp_path):
        tap = self._with_builtin(boost, tmp_path)
        res = boost("compact", "boost/builtin", "--reclone")
        assert res.out.strip() == (
            "boost/builtin ships with boost — nothing to compact")
        assert tap.path.is_dir()

    def test_named_json_is_a_skipped_ok_row(self, boost, sandbox, tmp_path):
        import json
        self._with_builtin(boost, tmp_path)
        d = json.loads(boost("compact", "boost/builtin", "--json").out)
        assert d == {"taps": [{"tap": "boost/builtin",
                               "skipped": "ships with boost"}],
                     "count": 0, "bytes": 0, "dry_run": False, "ok": True}


class TestAProjectInstallKeepsItsAssets:
    """compact's keep list read only the user lock, so a project-scope
    install's `assets/` were narrowed away, `drift` put them back through
    `store.source_dir_for`, and each compact "freed" the same bytes again."""

    @staticmethod
    def _project(boost, tmp_path, monkeypatch):
        src = _repo(tmp_path / "src")
        boost("tap", str(src))
        proj = tmp_path / "proj"
        (proj / ".git").mkdir(parents=True)
        monkeypatch.chdir(proj)
        boost("install", "demo", "--scope", "project")
        clone = registry.list_taps()[0].path
        return clone / "skills" / "demo" / "assets" / "blob.bin", proj

    def test_compact_is_a_no_op_and_stays_one_after_drift(
            self, boost, sandbox, tmp_path, monkeypatch):
        blob, _proj = self._project(boost, tmp_path, monkeypatch)
        assert blob.is_file()
        assert "every tap is already compact" in boost("compact").out
        assert blob.is_file()
        boost("drift", expect=None)
        assert "every tap is already compact" in boost("compact").out
        assert blob.is_file()

    def test_keep_dirs_merges_both_locks(self, boost, sandbox, tmp_path,
                                         monkeypatch):
        from boost_cli.core import compact, lockfile, projectlock
        _blob, proj = self._project(boost, tmp_path, monkeypatch)
        lockfile.set_skill("u", {"tap": "other", "source_dir": "skills/u"})
        lockfile.set_skill("nodir", {"tap": "other"})
        assert compact.keep_dirs() == {"other": ["skills/u"],
                                       "src": ["skills/demo"]}
        # A second record of one dir is kept once.
        projectlock.set_skill(proj, "twin", {"tap": "src",
                                             "source_dir": "skills/demo"})
        assert compact.keep_dirs()["src"] == ["skills/demo"]

    def test_keep_dirs_outside_a_project_is_the_user_lock(self, sandbox,
                                                           monkeypatch):
        from boost_cli.core import compact, lockfile
        monkeypatch.chdir(paths.home())          # $HOME is never a project
        lockfile.set_skill("u", {"tap": "t", "source_dir": "a"})
        assert compact.keep_dirs() == {"t": ["a"]}

    def test_keep_dirs_ignores_malformed_records(self, sandbox, tmp_path):
        from boost_cli.core import compact, projectlock
        proj = tmp_path / "p"
        (proj / ".git").mkdir(parents=True)
        projectlock.write(proj, {"skills": {"a": "junk",
                                            "b": {"tap": "t", "source_dir": 7},
                                            "c": {"tap": "t", "source_dir": ""},
                                            "d": {"source_dir": "x"}}})
        assert compact.keep_dirs(start=proj) == {"": ["x"]}


#: The cone of every clone made before the Agent Plugins names joined
#: ``SPARSE_PATTERNS``: what a user's taps hold when they upgrade.
_CONE_BEFORE_PLUGINS = ("*.md", "*.mdc", ".cursorrules", ".windsurfrules",
                        ".clinerules", "/.boost/*")

#: The three Agent Plugins names, and the tracked config of one plugin deep in
#: the tap whose blobs a pre-change blobless clone never downloaded.
_PLUGIN_NAMES = ("plugin.json", "mcp.json", "hooks.json")
_DEEP_PLUGIN = ("plugins/p/plugin.json", "plugins/p/mcp.json",
                "plugins/p/hooks.json")


def _plugin_src(dest):
    """A tap whose skills and plugins compact must treat as it always did.

    ``skills/demo`` is installed (its ``scripts/`` stay), ``skills/gone`` was
    materialized and is no longer installed (its ``scripts/`` and its
    ``.claude-plugin/plugin.json`` are freight), and ``plugins/p`` is an Agent
    Plugins package whose three configs no pre-change clone fetched. Served
    with ``uploadpack.allowFilter`` so a ``file://`` clone is truly blobless.
    """
    files = {
        "skills/demo/SKILL.md": "---\nname: demo\ndescription: d\n---\n",
        "skills/demo/scripts/run.js": "run\n" * 500,
        "skills/gone/SKILL.md": "---\nname: gone\ndescription: g\n---\n",
        "skills/gone/scripts/x.js": "gone\n" * 700,
        "skills/gone/.claude-plugin/plugin.json": '{"name": "gone"}\n',
        "plugins/p/skills/inner/SKILL.md":
            "---\nname: inner\ndescription: i\n---\n",
        "plugins/p/plugin.json": '{"name": "p"}\n',
        "plugins/p/mcp.json": '{"mcpServers": {}}\n',
        "plugins/p/hooks.json": '{"hooks": {}}\n',
    }
    for rel, text in files.items():
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        (dest / rel).write_text(text, encoding="utf-8")
    for argv in (["init", "-q", "-b", "main"], ["add", "-A"],
                 ["-c", "user.email=t@t", "-c", "user.name=t",
                  "commit", "-qm", "init"],
                 ["config", "uploadpack.allowFilter", "true"]):
        subprocess.run(["git", *argv], cwd=dest, check=True,
                       capture_output=True)
    return dest


def _missing_blobs(clone) -> set[str]:
    """The objects a partial clone has not downloaded."""
    out = gitutil.run(["-C", str(clone), "rev-list", "--objects",
                       "--missing=print", "--all"]).stdout
    return {line[1:] for line in out.splitlines() if line.startswith("?")}


def _worktree(clone) -> dict[str, int]:
    """``{rel: size}`` of every working-tree file, ``.git`` aside."""
    return {f.relative_to(clone).as_posix(): f.stat().st_size
            for f in clone.rglob("*")
            if f.is_file() and ".git" not in f.relative_to(clone).parts}


def _blob(clone, rel) -> str:
    return gitutil.run(["-C", str(clone), "rev-parse",
                        "HEAD:%s" % rel]).stdout.strip()


class TestAnOlderCloneCompactsAsItDid:
    """A clone made before the Agent Plugins names joined the cone.

    `compact` used to `set` every name in ``SPARSE_PATTERNS`` on it, and a
    `set` of a name whose blobs a blobless clone never fetched goes to the
    network. Offline that failed after `set` had already emptied the clone's
    materialized skills, so `compact` exited 1, an installed skill's
    ``scripts/`` were gone from the clone and a later offline reinstall
    copied the skill without them. It narrows to what the clone already
    holds instead: the clone's own cone, never a name it would have to fetch.
    """

    @pytest.fixture()
    def old_tap(self, boost, sandbox, tmp_path):
        src = _plugin_src(tmp_path / "src")
        boost("tap", str(src))
        tap = registry.list_taps()[0]
        # A path clone ignores --filter; re-clone over file:// as a real tap
        # is, with the cone such a tap was given before this change.
        util.rmtree(tap.path)
        gitutil.run(["clone", "--depth", "1", "--quiet", "--filter=blob:none",
                     "--sparse", "--no-checkout", src.as_uri(),
                     str(tap.path)])
        gitutil.set_sparse_cone(tap.path, _CONE_BEFORE_PLUGINS)
        gitutil.run(["-C", str(tap.path), "checkout", "-q", "main"])
        boost("install", "demo")
        gitutil.materialize(tap.path, "skills/gone")
        assert (tap.path / "skills" / "gone" / "scripts" / "x.js").is_file()
        never = {_blob(tap.path, rel) for rel in _DEEP_PLUGIN}
        assert never <= _missing_blobs(tap.path), "the clone is not blobless"
        return tap

    @staticmethod
    def _offline(tap, tmp_path):
        gitutil.run(["-C", str(tap.path), "remote", "set-url", "origin",
                     str(tmp_path / "unreachable")])

    def test_offline_it_exits_0_and_keeps_the_installed_skill(
            self, boost, old_tap, tmp_path):
        self._offline(old_tap, tmp_path)

        res = boost("compact", old_tap.name)

        assert "could not compact" not in res.out + res.err
        assert "compacted 1 tap(s)" in res.out
        demo = old_tap.path / "skills" / "demo"
        assert (demo / "scripts" / "run.js").is_file(), (
            "compact stripped an installed skill's scripts from its clone")
        gone = old_tap.path / "skills" / "gone"
        assert not (gone / "scripts" / "x.js").exists()
        # The freight is freight whatever its name, as it always was.
        assert not (gone / ".claude-plugin" / "plugin.json").exists()
        assert (gone / "SKILL.md").is_file()

    def test_offline_its_cone_gains_no_name_it_never_fetched(
            self, boost, old_tap, tmp_path):
        self._offline(old_tap, tmp_path)
        missing = _missing_blobs(old_tap.path)

        boost("compact", old_tap.name)

        cone = gitutil._sparse_list(old_tap.path)
        assert cone == {*_CONE_BEFORE_PLUGINS, "/skills/demo/*"}
        assert _missing_blobs(old_tap.path) == missing

    def test_online_it_fetches_nothing(self, boost, old_tap):
        missing = _missing_blobs(old_tap.path)

        boost("compact", old_tap.name)

        assert _missing_blobs(old_tap.path) == missing
        assert not (old_tap.path / "plugins" / "p" / "mcp.json").exists()
        assert not set(_PLUGIN_NAMES) & gitutil._sparse_list(old_tap.path)

    def test_the_dry_run_predicts_the_run(self, boost, old_tap, tmp_path):
        """File by file: the preview promised the freight's plugin.json as
        kept while the run that got through dropped it. (The run's own
        figure is measured over ``.git`` too, so the comparison is with the
        working tree, which is what a narrow frees.)"""
        self._offline(old_tap, tmp_path)
        before = _worktree(old_tap.path)

        dry = json.loads(boost("compact", old_tap.name, "--dry-run",
                               "--json").out)
        real = json.loads(boost("compact", old_tap.name, "--json").out)

        gone = {rel: size for rel, size in before.items()
                if rel not in _worktree(old_tap.path)}
        assert sorted(gone) == ["skills/gone/.claude-plugin/plugin.json",
                                "skills/gone/scripts/x.js"]
        assert dry["ok"] is real["ok"] is True
        assert dry["count"] == real["count"] == 1
        assert dry["bytes"] == sum(gone.values())

    def test_an_offline_reinstall_copies_the_whole_skill(
            self, boost, old_tap, tmp_path):
        self._offline(old_tap, tmp_path)
        boost("compact", old_tap.name)

        boost("reinstall", "demo")

        assert (paths.store_dir() / "demo" / "scripts" / "run.js").is_file()

    def test_a_cone_already_holding_the_names_keeps_them_offline(
            self, boost, old_tap, tmp_path):
        """A clone whose cone lists the three names (every clone made from
        now on) has their blobs, so narrowing keeps them and fetches
        nothing."""
        gitutil.run(["-C", str(old_tap.path), "sparse-checkout", "add",
                     *_PLUGIN_NAMES])
        self._offline(old_tap, tmp_path)

        res = boost("compact", old_tap.name)

        assert "could not compact" not in res.out + res.err
        assert set(_PLUGIN_NAMES) <= gitutil._sparse_list(old_tap.path)
        assert (old_tap.path / "plugins" / "p" / "mcp.json").is_file()
        assert (old_tap.path / "skills" / "demo" / "scripts"
                / "run.js").is_file()

    def test_a_reclone_keeps_the_cone_it_had(self, boost, old_tap):
        """`--reclone` is a fresh clone of an old tap, and it comes back
        with the cone the old one had: the plugin names a pre-change clone
        never fetched are not added by a compact, and none of their files
        lands."""
        res = boost("compact", old_tap.name, "--reclone")

        assert "could not compact" not in res.out + res.err
        assert gitutil._sparse_list(old_tap.path) == {
            *_CONE_BEFORE_PLUGINS, "/skills/demo/*"}
        assert not (old_tap.path / "plugins" / "p" / "plugin.json").exists()
        assert (old_tap.path / "skills" / "demo" / "scripts"
                / "run.js").is_file()

    def test_the_reclone_dry_run_predicts_the_reclone(self, boost, old_tap):
        """File by file, as for the default run: the preview judged the
        working tree by every name in SPARSE_PATTERNS, so it promised the
        freight's plugin.json as kept, which a clone with the old cone does
        not bring back."""
        before = _worktree(old_tap.path)

        dry = json.loads(boost("compact", old_tap.name, "--reclone",
                               "--dry-run", "--json").out)
        boost("compact", old_tap.name, "--reclone")

        gone = {rel: size for rel, size in before.items()
                if rel not in _worktree(old_tap.path)}
        assert sorted(gone) == ["skills/gone/.claude-plugin/plugin.json",
                                "skills/gone/scripts/x.js"]
        assert [row["bytes"] for row in dry["taps"]] == [sum(gone.values())]

    def test_a_reclone_of_a_clone_with_the_names_keeps_them(self, boost,
                                                            old_tap):
        gitutil.run(["-C", str(old_tap.path), "sparse-checkout", "add",
                     *_PLUGIN_NAMES])

        boost("compact", old_tap.name, "--reclone")

        assert set(_PLUGIN_NAMES) <= gitutil._sparse_list(old_tap.path)
        assert (old_tap.path / "plugins" / "p" / "mcp.json").is_file()


def _commit_all(repo):
    for argv in (["init", "-q", "-b", "main"], ["add", "-A"],
                 ["-c", "user.email=t@t", "-c", "user.name=t",
                  "commit", "-qm", "init"],
                 ["config", "uploadpack.allowFilter", "true"]):
        subprocess.run(["git", *argv], cwd=repo, check=True,
                       capture_output=True)
    return repo


def _write(repo, files):
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")


_SKILL_MD = "---\nname: linky\ndescription: d\n---\n\nBody.\n"


@pytest.mark.skipif(sys.platform == "win32",
                    reason="git checks symlinks out as plain files on "
                           "Windows by default")
class TestWhatAnInstalledSkillLinksToIsKept:
    """compact kept an installed skill's own directory and threw away what
    its symlinks lead to elsewhere in the tap. Those files are part of what
    the store hashes, so the next `drift` put them back, the next compact
    freed them again, and offline after a `--reclone` drift called the
    installed skill `source-missing`."""

    KEPT: ClassVar = {"shared/helper.py": "h" * 30_000,
                      "shared/lib/util.py": "u" * 700,
                      "chain/real.py": "r" * 900}
    FREIGHT: ClassVar = {"shared/helper.py.bak": "b" * 50_000,
                         "shared/other.py": "o" * 400,
                         "real/unused.py": "n" * 300}

    @pytest.fixture()
    def linky(self, boost, sandbox, tmp_path):
        src = tmp_path / "lk"
        _write(src, {"skills/linky/SKILL.md": _SKILL_MD,
                     "skills/linky/scripts/a.py": "a\n",
                     **self.KEPT, **self.FREIGHT})
        d = src / "skills" / "linky"
        (d / "helper.py").symlink_to("../../shared/helper.py")
        (d / "lib").symlink_to("../../shared/lib")
        # A link in a linked directory leads on, and a cycle ends.
        (src / "shared" / "lib" / "next.py").symlink_to("../../chain/real.py")
        (src / "shared" / "lib" / "loop").symlink_to("../lib")
        boost("tap", str(_commit_all(src)))
        boost("install", "linky")
        return registry.list_taps()[0]

    @staticmethod
    def _widen(tap):
        gitutil.run(["-C", str(tap.path), "sparse-checkout", "disable"])
        gitutil._SPARSE.clear()

    def test_compact_settles_with_a_drift_in_between(self, boost, linky):
        for _ in range(2):
            assert "every tap is already compact" in boost("compact").out
            assert "in-sync" in boost("drift").out
            for rel in self.KEPT:
                assert (linky.path / rel).is_file(), rel

    def test_the_preview_and_the_run_drop_the_same_files(self, boost, linky):
        self._widen(linky)
        before = _worktree(linky.path)

        dry = json.loads(boost("compact", "--dry-run", "--json").out)
        boost("compact")

        gone = {r: n for r, n in before.items()
                if r not in _worktree(linky.path)}
        assert sorted(gone) == sorted(self.FREIGHT)
        assert dry["bytes"] == sum(gone.values()) == 50_700
        assert json.loads(boost("compact", "--dry-run", "--json").out)[
            "bytes"] == 0

    def test_a_target_the_link_spells_in_another_case(self, boost, linky,
                                                      tmp_path):
        """On a clone that folds case the link works and git keeps the file,
        so the preview must not promise it on every run."""
        from boost_cli.core import compact
        if not compact.folds_case(linky.path):
            pytest.skip("this filesystem tells case apart")
        src = tmp_path / "lk"
        (src / "skills" / "linky" / "o.py").symlink_to("../../Shared/OTHER.py")
        _commit_all(src)
        gitutil.pull(linky.path)
        self._widen(linky)

        dry = json.loads(boost("compact", "--dry-run", "--json").out)
        boost("compact")

        assert (linky.path / "shared" / "other.py").is_file()
        assert dry["bytes"] == 50_700 - 400
        assert json.loads(boost("compact", "--dry-run", "--json").out)[
            "bytes"] == 0

    def _chain(self, linky, tmp_path):
        """The tap gains a link to a link; the clone is as `update` leaves it."""
        src = tmp_path / "lk"
        (src / "skills" / "linky" / "two.py").symlink_to("../../chain/hop.py")
        (src / "chain" / "hop.py").symlink_to("far/end.py")
        _write(src, {"chain/far/end.py": "e" * 800})
        _commit_all(src)
        gitutil.pull(linky.path)

    def test_the_end_of_a_chain_of_links_is_kept_when_it_is_here(
            self, boost, linky, tmp_path):
        self._chain(linky, tmp_path)
        self._widen(linky)
        dry = json.loads(boost("compact", "--dry-run", "--json").out)
        boost("compact")
        assert (linky.path / "chain" / "far" / "end.py").is_file()
        assert dry["bytes"] == 50_700

    def test_and_is_not_fetched_when_it_is_not(self, boost, linky, tmp_path):
        """compact works offline, and a copy from before an install followed
        the whole chain lacks it. An install or a drift is what fetches it."""
        self._chain(linky, tmp_path)
        assert not (linky.path / "chain" / "far").exists()
        boost("compact")
        assert (linky.path / "chain" / "hop.py").is_symlink()
        assert not (linky.path / "chain" / "far").exists()

    def test_a_reclone_fetches_the_end_of_a_chain(self, boost, linky,
                                                  tmp_path):
        self._chain(linky, tmp_path)
        boost("compact", "--reclone")
        assert (linky.path / "chain" / "far" / "end.py").is_file()
        assert not (linky.path / "shared" / "other.py").exists()

    def test_a_reclone_fetches_a_link_only_the_new_tree_has(
            self, boost, linky, tmp_path):
        src = tmp_path / "lk"
        (src / "skills" / "linky" / "helper.py").unlink()
        (src / "skills" / "linky" / "lib").unlink()
        _commit_all(src)
        gitutil.pull(linky.path)
        from boost_cli.core import compact
        assert compact.link_targets(linky.path, ["skills/linky"]) == []
        (src / "skills" / "linky" / "o.py").symlink_to("../../shared/other.py")
        (src / "skills" / "linky" / "lib").symlink_to("../../shared/lib")
        _commit_all(src)

        boost("compact", "--reclone")

        assert (linky.path / "shared" / "other.py").is_file()
        # ...and what a linked directory it had to fetch links to in turn.
        assert (linky.path / "shared" / "lib" / "util.py").is_file()
        assert (linky.path / "chain" / "real.py").is_file()
        assert not (linky.path / "shared" / "helper.py").exists()

    def test_after_a_reclone_drift_is_in_sync_offline(self, boost, linky,
                                                      tmp_path):
        """Over file:// with a filter, as a real tap: the clone is blobless,
        so what compact did not fetch is not there offline."""
        from boost_cli.core import config
        cfg = config.load()
        cfg["taps"][0]["url"] = (tmp_path / "lk").as_uri()
        config.save(cfg)

        boost("compact", "--reclone")
        assert _missing_blobs(linky.path), "the clone is not blobless"
        for rel in self.KEPT:
            assert (linky.path / rel).is_file(), rel
        for rel in self.FREIGHT:
            assert not (linky.path / rel).exists(), rel

        (tmp_path / "lk").rename(tmp_path / "lk.off")
        res = boost("drift")
        assert "source-missing" not in res.out
        assert "in-sync" in res.out
        boost("reinstall", "linky")


@pytest.mark.skipif(sys.platform == "win32",
                    reason="symlinks need Developer Mode on Windows")
class TestLinkClosure:
    @staticmethod
    def _skill(repo):
        d = repo / "skills" / "s"
        d.mkdir(parents=True)
        return d

    def test_present_and_missing_targets_are_both_named(self, tmp_path):
        from boost_cli.core import store
        d = self._skill(tmp_path)
        _write(tmp_path, {"shared/here.py": "x"})
        (d / "a.py").symlink_to("../../shared/here.py")
        (d / "b.py").symlink_to("../../shared/gone.py")
        assert sorted(store.link_closure(tmp_path, d)) == [
            "shared/gone.py", "shared/here.py"]

    def test_links_inside_or_around_the_skill_are_not_named(self, tmp_path):
        from boost_cli.core import store
        d = self._skill(tmp_path)
        (d / "real.txt").write_text("x", encoding="utf-8")
        (d / "alias.txt").symlink_to("real.txt")
        (d / "up").symlink_to("..")
        (d / "self").symlink_to(".")
        assert store.link_closure(tmp_path, d) == []

    def test_a_link_out_of_the_clone_is_never_followed(self, tmp_path):
        from boost_cli.core import store
        repo = tmp_path / "repo"
        d = self._skill(repo)
        _write(tmp_path, {"outside/x.py": "x"})
        (tmp_path / "outside" / "back.py").symlink_to("../repo/found.py")
        (d / "out").symlink_to("../../../outside")
        # In the clone by name, outside it once followed.
        (repo / "door").symlink_to("../outside")
        (d / "door").symlink_to("../../door")
        (d / "deep.py").symlink_to("../../door/x.py")
        assert sorted(store.link_closure(repo, d)) == ["door", "door/x.py"]

    def test_a_skill_dir_outside_the_clone_is_not_walked(self, tmp_path):
        """A project lock is a committed file: its source_dir is not ours."""
        from boost_cli.core import compact, store
        repo = tmp_path / "repo"
        repo.mkdir()
        _write(tmp_path, {"outside/x.py": "x"})
        (tmp_path / "outside" / "back.py").symlink_to("../repo/found.py")
        assert store.link_closure(repo, tmp_path / "outside") == []
        assert compact.link_targets(repo, ["../outside"]) == []

    def test_chains_and_linked_ancestors_name_every_hop(self, tmp_path):
        from boost_cli.core import store
        d = self._skill(tmp_path)
        _write(tmp_path, {"real/lib/x.py": "x", "real/y.py": "y"})
        (tmp_path / "alias").symlink_to("real")
        (tmp_path / "one.py").symlink_to("two.py")
        (tmp_path / "two.py").symlink_to("real/y.py")
        (d / "x.py").symlink_to("../../alias/lib/x.py")
        (d / "y.py").symlink_to("../../one.py")
        assert sorted(store.link_closure(tmp_path, d)) == [
            "alias", "alias/lib/x.py", "one.py", "real/lib/x.py",
            "real/y.py", "two.py"]

    def test_only_the_directory_named_is_walked_not_its_alias(self, tmp_path):
        """Following `alias` to walk all of `real` would keep what only a
        sibling of the linked directory leads to."""
        from boost_cli.core import store
        d = self._skill(tmp_path)
        _write(tmp_path, {"real/lib/x.py": "x", "a.py": "a", "b.py": "b"})
        (tmp_path / "real" / "stray.py").symlink_to("../b.py")
        (tmp_path / "real" / "lib" / "a.py").symlink_to("../../a.py")
        (tmp_path / "alias").symlink_to("real")
        (d / "lib").symlink_to("../../alias/lib")
        assert sorted(store.link_closure(tmp_path, d)) == [
            "a.py", "alias", "alias/lib", "real/lib"]

    def test_a_chain_stops_where_its_next_hop_is_not_on_disk(self, tmp_path):
        from boost_cli.core import store
        d = self._skill(tmp_path)
        (tmp_path / "one.py").symlink_to("gone.py")
        (d / "y.py").symlink_to("../../one.py")
        assert store.link_closure(tmp_path, d) == ["one.py"]
        assert store.link_targets_to_fetch(tmp_path, d) == ["gone.py"]

    def test_cycles_end(self, tmp_path):
        from boost_cli.core import store
        d = self._skill(tmp_path)
        (tmp_path / "p").symlink_to("q")
        (tmp_path / "q").symlink_to("p")
        _write(tmp_path, {"d1/f": "", "d2/f": ""})
        (tmp_path / "d1" / "to").symlink_to("../d2")
        (tmp_path / "d2" / "to").symlink_to("../d1")
        (d / "p").symlink_to("../../p")
        (d / "d").symlink_to("../../d1")
        assert sorted(store.link_closure(tmp_path, d)) == [
            "d1", "d2", "p", "q"]
        assert sorted(store.link_targets_to_fetch(tmp_path, d)) == [
            "d1", "d2"]

    def test_a_link_in_a_dir_the_copy_ignores_counts_for_nothing(
            self, tmp_path):
        from boost_cli.core import store
        d = self._skill(tmp_path)
        (d / "__pycache__").mkdir()
        (d / "__pycache__" / "x").symlink_to("../../../x.py")
        assert store.link_closure(tmp_path, d) == []

    def test_a_root_skill_has_nothing_outside_itself(self, tmp_path):
        from boost_cli.core import compact
        _write(tmp_path, {"SKILL.md": "x", "lib/a.py": "a"})
        (tmp_path / "a.py").symlink_to("lib/a.py")
        assert compact.link_targets(tmp_path, ["."]) == []

    def test_targets_two_skills_share_are_named_once(self, tmp_path):
        from boost_cli.core import compact
        _write(tmp_path, {"shared/a.py": "a"})
        for n in ("s", "t"):
            d = tmp_path / "skills" / n
            d.mkdir(parents=True)
            (d / "a.py").symlink_to("../../shared/a.py")
        assert compact.link_targets(tmp_path, ["skills/s", "/skills/t/"]) == [
            "shared/a.py"]


class TestKeptPathsAreComparedAsGitMatchesThem:
    """The run hands git each kept path in both Unicode forms, and git folds
    ASCII case when the clone does. The preview compared exact strings."""

    @pytest.fixture()
    def off(self, tmp_path, monkeypatch):
        from boost_cli.core import compact
        _write(tmp_path, {"shared/x.py": "x", "lib/caf\u00e9.py": "c",
                          "lib/\u00c9.py": "e", "skills/s/run.py": "r",
                          "other.py": "o"})

        def ask(links, fold, keep=()):
            monkeypatch.setattr(compact, "folds_case", lambda _r: fold)
            monkeypatch.setattr(compact, "link_targets", lambda *_a: links)
            return sorted(r for r, _n in compact._off_cone_files(
                tmp_path, list(keep)))
        return ask

    REST: ClassVar = ["lib/caf\u00e9.py", "lib/\u00c9.py", "other.py"]

    def test_case_folds_only_where_the_clone_does(self, off):
        links, keep = ["Shared/X.py"], ["Skills/S"]
        assert off(links, True, keep) == self.REST
        assert off(links, False, keep) == sorted(
            [*self.REST, "shared/x.py", "skills/s/run.py"])

    def test_a_linked_directory_folds_too(self, off):
        assert off(["SHARED"], True, ["skills/s"]) == self.REST
        assert "shared/x.py" in off(["SHARED"], False)

    @pytest.mark.parametrize("fold", [True, False])
    def test_either_unicode_form_is_the_same_path(self, off, fold):
        assert "lib/caf\u00e9.py" not in off(["lib/cafe\u0301.py"], fold)
        assert "lib/caf\u00e9.py" in off([], fold)

    def test_git_folds_ascii_case_only(self, off):
        assert "lib/\u00c9.py" in off(["lib/\u00e9.py"], True)


def _git_calls(monkeypatch) -> list[str]:
    """Every git subcommand run from here on, in order."""
    names = ("ls-files", "set", "add", "reapply", "update-index", "rev-parse",
             "config")
    calls: list[str] = []
    real = gitutil._exec

    def spy(argv, **kwargs):
        calls.append(next((a for a in argv if a in names), argv[-1]))
        return real(argv, **kwargs)

    monkeypatch.setattr(gitutil, "_exec", spy)
    return calls


def _many(src):
    """Six skills with scripts, an accented one and a globbing one among
    them, a link target, and freight."""
    for name in ("s0", "s1", "s2", "s3", "caf\u00e9", "glob[1]"):
        _write(src, {"skills/%s/SKILL.md" % name:
                     "---\nname: %s\ndescription: d\n---\n" % name,
                     "skills/%s/scripts/r.js" % name: name * 50})
    _write(src, {"shared/h.py": "h" * 100, "shared/no.py": "n" * 100,
                 "node_modules/p.js": "p" * 5_000})
    return _commit_all(src)


_MANY_KEEP = ["skills/s0", "skills/s1", "skills/caf\u00e9", "skills/glob[1]"]


class TestOneSparseCheckoutPerTap:
    """compact reset the cone without the installed skills, then added each
    one back with its own `sparse-checkout add` and its own `ls-files`: 894
    git calls, 17 s, to say 100 compact taps were compact."""

    @pytest.fixture()
    def installed(self, boost, sandbox, tmp_path):
        boost("tap", str(_many(tmp_path / "src")))
        for name in ("s0", "s1", "s2"):
            boost("install", name)
        return registry.list_taps()[0].path

    def test_the_run_makes_four_git_calls_however_many_are_installed(
            self, boost, installed, monkeypatch):
        calls = _git_calls(monkeypatch)
        assert "every tap is already compact" in boost("compact").out
        assert calls == ["update-index", "set", "reapply", "ls-files"]
        for name in ("s0", "s1", "s2"):
            assert (installed / "skills" / name / "scripts" / "r.js").is_file()
        assert not (installed / "skills" / "s3" / "scripts").exists()

    def test_a_damaged_file_of_an_installed_skill_is_put_back(
            self, boost, installed):
        """The old sequence dropped each installed skill's files and checked
        them out again, which repaired them. Kept in the one `set`, a deleted
        script stayed gone under "every tap is already compact"."""
        s0, s1 = (installed / "skills" / n for n in ("s0", "s1"))
        (s0 / "scripts" / "r.js").unlink()
        (s1 / "scripts" / "r.js").write_text("edited", encoding="utf-8")
        # Never restored before: Markdown stays in the cone throughout.
        (s1 / "SKILL.md").write_text("mine", encoding="utf-8")

        boost("compact")

        assert (s0 / "scripts" / "r.js").read_text(encoding="utf-8") == (
            "s0" * 50)
        assert (s1 / "scripts" / "r.js").read_text(encoding="utf-8") == (
            "s1" * 50)
        assert (s1 / "SKILL.md").read_text(encoding="utf-8") == "mine"

    def test_an_edit_in_a_clone_boost_does_not_own_is_left(
            self, sandbox, tmp_path):
        clone = _fat_clone(_many(tmp_path / "src"), tmp_path / "c")
        script = clone / "skills" / "s0" / "scripts" / "r.js"
        script.write_text("edited", encoding="utf-8")
        gitutil.narrow(clone, keep=["skills/s0"])
        assert script.read_text(encoding="utf-8") == "edited"

    def test_a_dry_run_with_nothing_to_free_asks_git_once(
            self, boost, installed, monkeypatch):
        calls = _git_calls(monkeypatch)
        assert "0 tap(s) · 0B would be freed" in boost("compact",
                                                       "--dry-run").out
        assert calls == ["ls-files"]

    def test_a_reclone_widens_the_new_clone_once(self, boost, installed,
                                                 monkeypatch):
        calls = _git_calls(monkeypatch)
        boost("compact", "--reclone")
        assert calls.count("add") == 1
        for name in ("s0", "s1", "s2"):
            assert (installed / "skills" / name / "scripts" / "r.js").is_file()

    def test_the_files_left_are_the_ones_the_old_sequence_left(
            self, sandbox, tmp_path):
        """The sequence compact used to run, over a clone with real freight,
        against the single `set`."""
        src = _many(tmp_path / "src")
        old = _fat_clone(src, tmp_path / "old")
        new = _fat_clone(src, tmp_path / "new")
        gitutil.narrow(old)
        for rel in _MANY_KEEP:
            gitutil.materialize(old, rel)
        gitutil.materialize_paths(old, ["shared/h.py"])

        gitutil.narrow(new, keep=_MANY_KEEP, links=["shared/h.py"])

        assert _worktree(new) == _worktree(old)
        assert gitutil._sparse_list(new) == gitutil._sparse_list(old)
        left = _worktree(new)
        for rel in _MANY_KEEP:
            assert "%s/scripts/r.js" % rel in left
        assert "shared/h.py" in left
        assert not {"shared/no.py", "node_modules/p.js",
                    "skills/s2/scripts/r.js"} & set(left)

    def test_a_kept_file_git_did_not_check_out_is_still_refused(
            self, sandbox, tmp_path, monkeypatch):
        clone = _fat_clone(_many(tmp_path / "src"), tmp_path / "c")
        real = gitutil.set_sparse_cone
        monkeypatch.setattr(gitutil, "set_sparse_cone", lambda repo, pats: real(
            repo, [p for p in pats if "s1" not in p]))
        with pytest.raises(BoostError) as err:
            gitutil.narrow(clone, keep=["skills/s0", "skills/s1"])
        assert "could not check out 1 file of skills/s1 from the c tap" in (
            err.value.message)
        gitutil.narrow(clone, keep=["skills/s0"])

    def test_a_link_target_git_did_not_check_out_is_refused_too(
            self, sandbox, tmp_path, monkeypatch):
        clone = _fat_clone(_many(tmp_path / "src"), tmp_path / "c")
        real = gitutil.set_sparse_cone
        monkeypatch.setattr(gitutil, "set_sparse_cone", lambda repo, pats: real(
            repo, [p for p in pats if "shared" not in p]))
        with pytest.raises(BoostError) as err:
            gitutil.narrow(clone, links=["shared/h.py"])
        assert "could not check out 1 file of shared/h.py from the c tap" in (
            err.value.message)

    def test_a_root_skill_keeps_everything(self, sandbox, tmp_path):
        clone = _fat_clone(_many(tmp_path / "src"), tmp_path / "c")
        before = _worktree(clone)
        gitutil.narrow(clone, keep=["."])
        assert _worktree(clone) == before

    def test_more_patterns_than_one_command_line_holds(
            self, sandbox, tmp_path, monkeypatch):
        """Windows caps a command line at 32,767 characters."""
        clone = _fat_clone(_many(tmp_path / "src"), tmp_path / "c")
        monkeypatch.setattr(gitutil, "_ARGV_CHARS", 60)
        calls = _git_calls(monkeypatch)
        gitutil.narrow(clone, keep=_MANY_KEEP)
        assert calls.count("set") == 1 and calls.count("add") > 1
        for rel in _MANY_KEEP:
            assert (clone / rel / "scripts" / "r.js").is_file()
        assert not (clone / "node_modules").exists()

    def test_argv_batches_split_on_length_and_drop_nothing(self, monkeypatch):
        monkeypatch.setattr(gitutil, "_ARGV_CHARS", 10)
        # Each costs its length and the space before it.
        assert gitutil._argv_batches(["aaaa", "bbbb", "c"]) == [
            ["aaaa", "bbbb"], ["c"]]
        assert gitutil._argv_batches(["x" * 50, "y"]) == [["x" * 50], ["y"]]
        assert gitutil._argv_batches([]) == [[]]


class TestAKeptFileThatCannotBeFetched:
    """The old sequence emptied every installed skill first and stopped at
    the one it could not fetch, so those after it stayed empty too."""

    @pytest.fixture()
    def lost(self, boost, sandbox, tmp_path):
        """A blobless clone holding ``s0`` whole; ``s1`` was never fetched."""
        from boost_cli.core import lockfile
        src = _many(tmp_path / "src")
        boost("tap", str(src))
        tap = registry.list_taps()[0]
        util.rmtree(tap.path)
        gitutil.clone_shallow(src.as_uri(), tap.path)
        gitutil.materialize(tap.path, "skills/s0")
        for n in ("s0", "s1"):
            lockfile.set_skill(n, {"tap": "src", "source_dir": "skills/" + n})
        src.rename(tmp_path / "src.off")
        return tap.path

    def test_the_installed_skills_it_holds_keep_their_files(
            self, boost, lost, tmp_path):
        # Freight too, which git removes before it tries to fetch.
        (tmp_path / "src.off").rename(tmp_path / "src")
        gitutil.materialize(lost, "skills/s3")
        gitutil.materialize(lost, "skills/s2")
        (tmp_path / "src").rename(tmp_path / "src.off")
        from boost_cli.core import lockfile
        lockfile.set_skill("s2", {"tap": "src", "source_dir": "skills/s2"})

        res = boost("compact", expect=1)

        out = " ".join(res.out.split())
        # The one it lacks, not every skill installed from the tap.
        assert ("could not compact src: could not fetch skills/s1 from the "
                "src tap: ") in out
        for name in ("s0", "s2"):
            assert (lost / "skills" / name / "scripts" / "r.js").is_file()
        # The cone says what is on disk. Still listing s3 with its files gone
        # would have the next install of s3 copy half of it as a success.
        assert not (lost / "skills" / "s3" / "scripts").exists()
        assert not gitutil.is_materialized(lost, "skills/s3")
        assert gitutil._sparse_list(lost) == {
            *gitutil.SPARSE_PATTERNS, "/skills/s0/*", "/skills/s2/*"}

        # Back online the same command finishes the job.
        (tmp_path / "src.off").rename(tmp_path / "src")
        boost("compact")
        for name in ("s0", "s1", "s2"):
            assert (lost / "skills" / name / "scripts" / "r.js").is_file()
        assert not (lost / "skills" / "s3" / "scripts").exists()

    def test_a_network_failure_says_so(self, sandbox, tmp_path, monkeypatch):
        clone = _fat_clone(_many(tmp_path / "src"), tmp_path / "c")
        gitutil.narrow(clone, keep=["skills/s0"])
        real = gitutil.run

        def refuse(args, **kwargs):
            if "add" in args:
                raise BoostError("fatal: unable to access 'https://x/'")
            return real(args, **kwargs)

        monkeypatch.setattr(gitutil, "run", refuse)
        many = ["skills/%d" % i for i in range(7)]
        with pytest.raises(BoostError) as err:
            gitutil.narrow(clone, keep=["skills/s0", *many])
        assert err.value.message == (
            "could not fetch skills/0, skills/1, skills/2, skills/3, skills/4 "
            "and 2 more from the c tap: fatal: unable to access 'https://x/'")
        assert err.value.hint == gitutil.NETWORK_HINT
        # What the cone already lists is kept without an `add`.
        gitutil.narrow(clone, keep=["skills/s0"])
        assert (clone / "skills" / "s0" / "scripts" / "r.js").is_file()

    def test_only_what_the_cone_does_not_list_is_added(
            self, sandbox, tmp_path, monkeypatch):
        clone = _fat_clone(_many(tmp_path / "src"), tmp_path / "c")
        gitutil.narrow(clone, keep=["skills/s0"], links=["shared/h.py"])
        argvs: list[list[str]] = []
        real = gitutil._exec

        def spy(argv, **kwargs):
            argvs.append(argv)
            return real(argv, **kwargs)

        monkeypatch.setattr(gitutil, "_exec", spy)
        gitutil.narrow(clone, keep=["skills/s0", "skills/s1"],
                       links=["shared/h.py", "shared/no.py"])
        sets = [a for a in argvs if "set" in a]
        adds = [a for a in argvs if "add" in a]
        assert len(sets) == len(adds) == 1
        assert sets[0][-3:] == ["/skills/s0/*", "/shared/h.py",
                                "/shared/h.py/*"]
        assert adds[0][adds[0].index("add") + 1:] == [
            "/skills/s1/*", "/shared/no.py", "/shared/no.py/*"]
        left = _worktree(clone)
        assert {"skills/s0/scripts/r.js", "skills/s1/scripts/r.js",
                "shared/h.py", "shared/no.py"} <= set(left)
        assert "node_modules/p.js" not in left

    def test_a_lock_is_reported_as_the_lock(self, sandbox, tmp_path):
        clone = _fat_clone(_many(tmp_path / "src"), tmp_path / "c")
        gitutil.narrow(clone)
        (clone / ".git" / "info" / "sparse-checkout.lock").write_text("", encoding="utf-8")
        with pytest.raises(BoostError) as err:
            gitutil.narrow(clone, keep=["skills/s0"])
        assert "could not fetch" not in err.value.message
        assert "sparse-checkout.lock" in err.value.message

    @pytest.mark.parametrize("held", [False, True])
    def test_a_timed_out_set_drops_only_its_own_index_lock(
            self, sandbox, tmp_path, monkeypatch, held):
        clone = _fat_clone(_many(tmp_path / "src"), tmp_path / "c")
        lock = clone / ".git" / "index.lock"
        if held:
            lock.write_text("", encoding="utf-8")

        def stall(args, **_k):
            lock.write_text("", encoding="utf-8")
            raise gitutil.GitTimeout("git sparse-checkout timed out",
                                     subcommand="sparse-checkout")

        monkeypatch.setattr(gitutil, "run", stall)
        with pytest.raises(gitutil.GitTimeout):
            gitutil.set_sparse_cone(clone, ("*.md",))
        assert lock.exists() is held
