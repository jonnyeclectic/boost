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

        def refuse(path):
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

        def refuse_bad(path):
            if path.name == "bad":
                raise BoostError("sparse-checkout failed")
            return real(path)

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
