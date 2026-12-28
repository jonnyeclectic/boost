# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: a dry run says what the real run will do, and nothing more.

A preview's one job is fidelity, and a confident wrong number is worse than no
number — the user acts on it. Ten measured divergences are pinned here:

* ``compact --dry-run`` counted freight by walking the working tree, but
  ``git sparse-checkout reapply`` only drops *tracked* paths outside the cone.
  A 1 MiB untracked ``scripts/junk.bin`` was promised ("would free 1.0MB") and
  the live run then printed "every tap is already compact" with the file still
  on disk.
* ``compact --dry-run --reclone`` printed byte-for-byte what the plain dry run
  printed, although a reclone removes the clone's whole ``.git`` *and* the
  untracked freight, then re-downloads a blobless clone whose size only the
  remote knows.
* ``heal --dry-run`` said "would restore X from its tap (or drop it from the
  lock)" on a state where ``sync_apply`` demonstrably reinstalls, previewed no
  rule/workflow repair at all, and promised a re-record over a corrupt lock
  that the live run leaves alone.
* ``heal --dry-run`` said "would create 11 missing directories" — the one
  repair that never named its paths.
* ``onboard --dry-run`` cut every preview at 24 lines with no marker (the lock
  preview ends mid-object), and ``--dry-run --pr`` outside a git repository
  exited 0 with no plan and no precondition failure.
* ``install <workflow> --agent codex --dry-run`` printed ``materialize → (no
  enabled agents)`` about an agent that is enabled, and exited 0 where the run
  raises — the preview reimplemented the narrowing instead of calling it.
* ``install <skill> --local --agent antigravity --dry-run`` printed its "would
  install … into <repo>" header with no ``copy →`` line under it and exited 0,
  where the run raises.
* ``install <skill> --agent cursor --dry-run`` dropped the "available to …
  (reads the store directly)" line the run prints, because it filtered the
  native-store agents by ``--agent`` — which `store.link_agents` documents as
  a lie, since the store is written however narrow the scope.
* ``install a b --agent codex --dry-run``, with ``b`` an item the narrowing
  refuses, printed ``a``'s plan and then exited out of the whole command —
  no plan for anything after ``b``, and not even the "dry run — nothing was
  changed" line — while the run installs ``a``, warns about ``b`` and carries
  on. The live loop had a per-entry handler and the preview loop had none.
* ``install <skill> --force --dry-run`` after ``install <skill> --agent
  cursor`` previewed a link into every linking agent, because it filtered
  ``linking_agents()`` by the *typed* ``--agent`` once, outside the entry
  loop, while the run replays the lock's recorded scope per entry.

The CLI tests drive the preview and the live run over the same state and
compare the two, because parity is the property; a test of the preview alone
can pass while it still disagrees with the run.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys

import pytest

from boost_cli.core import (
    agents,
    config,
    gitutil,
    lockfile,
    paths,
    registry,
    store,
    util,
)
from boost_cli.errors import BoostError

# Sizes are asserted exactly, never `> 0`: the defect was an *inflated* number,
# so a test that only checks for a number reproduces the bug it is pinning.
TRACKED_ASSET = 50_000     # skills/demo/assets/blob.bin  (tracked, off-cone)
TRACKED_VENDOR = 50_000    # node_modules/pkg.js          (tracked, off-cone)
UNTRACKED_JUNK = 1_048_576  # scripts/junk.bin             (untracked, off-cone)


def _compact():
    # Imported per test rather than at module level: on a tree without the
    # module only these tests should fail, not every CLI parity test below.
    from boost_cli.core import compact
    return compact


def _git(cwd, *args):
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
                   cwd=str(cwd), check=True, capture_output=True)


def _repo(dest):
    """A git repo shipping Markdown beside a chunk of tracked freight."""
    (dest / "skills" / "demo" / "assets").mkdir(parents=True)
    (dest / "skills" / "demo" / "SKILL.md").write_text(
        "---\nname: demo\ndescription: d\n---\n\nBody.\n", encoding="utf-8")
    (dest / "skills" / "demo" / "assets" / "blob.bin").write_text(
        "x" * TRACKED_ASSET, encoding="utf-8")
    (dest / "node_modules").mkdir()
    (dest / "node_modules" / "pkg.js").write_text(
        "y" * TRACKED_VENDOR, encoding="utf-8")
    _git(dest, "init", "-q", "-b", "main")
    _git(dest, "add", "-A")
    _git(dest, "commit", "-qm", "init")
    return dest


def _fat_clone(src, dest):
    """A full (non-sparse) clone: every tap on disk before taps went sparse."""
    gitutil.clone_shallow(str(src), dest, sparse=False)
    return dest


def _plant_junk(clone):
    """The card's untracked 1 MiB file, in a directory outside the cone."""
    (clone / "scripts").mkdir(exist_ok=True)
    (clone / "scripts" / "junk.bin").write_bytes(b"\0" * UNTRACKED_JUNK)
    return clone / "scripts" / "junk.bin"


def _worktree_bytes(clone):
    """Bytes in the working tree, excluding `.git` — what `narrow` can free."""
    return sum(f.stat().st_size for f in clone.rglob("*")
               if f.is_file() and ".git" not in f.relative_to(clone).parts)


# ── 1. compact predicts only what `reapply` actually removes ─────────────

class TestCompactPredictsOnlyTrackedFreight:
    def test_a_tracked_file_outside_the_cone_is_promised(self, tmp_path):
        clone = _fat_clone(_repo(tmp_path / "src"), tmp_path / "c")

        assert _compact().freight_bytes(clone, []) == (
            TRACKED_ASSET + TRACKED_VENDOR)

    def test_an_untracked_file_is_not_promised(self, tmp_path):
        """`reapply` walks the index; a file git never heard of survives it."""
        clone = _fat_clone(_repo(tmp_path / "src"), tmp_path / "c")
        junk = _plant_junk(clone)

        assert _compact().freight_bytes(clone, []) == (
            TRACKED_ASSET + TRACKED_VENDOR)
        assert junk.exists()

    def test_the_prediction_is_what_narrow_frees(self, tmp_path):
        """Parity, measured rather than asserted: predict, apply, compare."""
        clone = _fat_clone(_repo(tmp_path / "src"), tmp_path / "c")
        _plant_junk(clone)
        predicted = _compact().freight_bytes(clone, [])
        before = _worktree_bytes(clone)

        gitutil.narrow(clone)

        assert before - _worktree_bytes(clone) == predicted

    def test_the_cone_prediction_matches_real_git_on_edge_names(self, tmp_path):
        """`in_cone` encodes what `--no-cone` keeps; this checks it against git
        itself on the names where a hand-written matcher could disagree."""
        src = tmp_path / "src"
        edge = {".boost/manifest.json": 11, "sub/.boost/x.json": 13,
                ".cursorrules": 17, "sub/.windsurfrules": 19,
                "README.MD": 23, "notes.md.bak": 29, "skills/a/SKILL.md": 31,
                # A pattern names a directory too, and git keeps its subtree.
                "docs.md/run.py": 41, ".clinerules/state/x.json": 43,
                # A bare rule name is a whole name, never a suffix.
                "sk/a.cursorrules": 37}
        for rel, size in edge.items():
            (src / rel).parent.mkdir(parents=True, exist_ok=True)
            (src / rel).write_text("x" * size, encoding="utf-8")
        _git(src, "init", "-q", "-b", "main")
        _git(src, "add", "-A")
        _git(src, "commit", "-qm", "edges")
        clone = _fat_clone(src, tmp_path / "c")
        predicted = _compact().freight_bytes(clone, [])
        before = _worktree_bytes(clone)

        gitutil.narrow(clone)

        assert before - _worktree_bytes(clone) == predicted
        # sub/.boost, notes.md.bak and sk/a.cursorrules always go; README.MD
        # goes only where the clone matches case-sensitively (Linux), and
        # parity holds either way. docs.md/ and .clinerules/ stay whole.
        assert predicted == 13 + 29 + 37 + (
            0 if _compact().folds_case(clone) else 23)
        assert (clone / "docs.md" / "run.py").is_file()
        assert (clone / ".clinerules" / "state" / "x.json").is_file()

    @pytest.mark.parametrize("ignorecase", ["true", "false"])
    def test_parity_holds_whichever_way_the_clone_matches_case(
            self, tmp_path, ignorecase):
        """Both settings on one machine: flip the clone's `core.ignorecase`
        and git and the prediction must move together."""
        src = tmp_path / "src"
        (src / "skills" / "a").mkdir(parents=True)
        (src / "skills" / "a" / "SKILL.md").write_text("x" * 31, encoding="utf-8")
        (src / "README.MD").write_text("x" * 23, encoding="utf-8")
        _git(src, "init", "-q", "-b", "main")
        _git(src, "add", "-A")
        _git(src, "commit", "-qm", "case")
        clone = _fat_clone(src, tmp_path / "c")
        _git(clone, "config", "core.ignorecase", ignorecase)
        predicted = _compact().freight_bytes(clone, [])
        before = _worktree_bytes(clone)

        gitutil.narrow(clone)

        assert before - _worktree_bytes(clone) == predicted
        assert predicted == (0 if ignorecase == "true" else 23)

    @pytest.mark.parametrize("keep", ["skills/demo", "skills/demo/", "/skills/demo"])
    def test_a_kept_source_dir_is_not_promised(self, tmp_path, keep):
        """An installed skill's assets are re-materialized, so never freed —
        however the lock spelled its `source_dir`."""
        clone = _fat_clone(_repo(tmp_path / "src"), tmp_path / "c")

        assert _compact().freight_bytes(clone, [keep]) == TRACKED_VENDOR

    def test_a_kept_prefix_is_a_directory_not_a_string_prefix(self, tmp_path):
        """`skills/dem` must not keep `skills/demo/…`: the prefix ends in `/`."""
        clone = _fat_clone(_repo(tmp_path / "src"), tmp_path / "c")

        assert _compact().freight_bytes(clone, ["skills/dem"]) == (
            TRACKED_ASSET + TRACKED_VENDOR)

    def test_a_tracked_symlink_counts_as_a_link_not_its_target(self, tmp_path):
        """`stat` follows a link, so a tracked `scripts/vendor -> ../node_modules/
        pkg.js` would count the 50 KB file twice — once for each path to it."""
        src = _repo(tmp_path / "src")
        (src / "scripts").mkdir()
        (src / "scripts" / "vendor.js").symlink_to("../node_modules/pkg.js")
        _git(src, "add", "-A")
        _git(src, "commit", "-qm", "link")
        clone = _fat_clone(src, tmp_path / "c")
        assert (clone / "scripts" / "vendor.js").is_symlink()

        assert _compact().freight_bytes(clone, []) == (
            TRACKED_ASSET + TRACKED_VENDOR)

    def test_a_directory_git_cannot_read_is_not_guessed_at(self, tmp_path):
        """No index, no prediction — the real run fails here too."""
        plain = tmp_path / "plain"
        (plain / "skills").mkdir(parents=True)
        (plain / "skills" / "x.bin").write_text("z" * 100, encoding="utf-8")

        with pytest.raises(BoostError):
            _compact().freight_bytes(plain, [])

    @pytest.mark.parametrize(("rel", "kept"), [
        ("skills/demo/SKILL.md", True),       # *.md at any depth
        ("README.MD", False),                 # git's default: case matters
        ("rules/house.mdc", True),            # *.mdc
        (".cursorrules", True),               # an exact rule filename
        ("sub/.windsurfrules", True),         # … at any depth
        (".boost/manifest.json", True),       # /.boost/* — root-anchored
        ("sub/.boost/manifest.json", False),  # … and only at the root
        ("scripts/run.py", False),
        ("cursorrules", False),               # a name, not a suffix
        ("sk/a.cursorrules", False),          # … in either direction
        ("notes.md.bak", False),
        # gitignore syntax: a pattern names a directory as readily as a file,
        # and git keeps everything under a directory that matches.
        ("docs.md/run.py", True),             # *.md on a directory
        ("a/b.mdc/c.txt", True),              # *.mdc on a nested directory
        (".clinerules/state/x.json", True),   # a rule name on a directory
        ("sub/.windsurfrules/y.txt", True),   # … at any depth
        ("notes.md.bak/q.txt", False),        # the suffix still has to end it
        (".boost", False),                    # /.boost/* wants a child
        (".boost/sub/deep.json", True),       # … at any depth below the root
        ("plugin.json", True),                # an Agent Plugins manifest
        ("plugins/x/mcp.json", True),         # … and its configs, at any depth
        ("plugins/x/hooks.json", True),
        ("my-plugin.json", False),            # a name, not a suffix
        ("plugins/x/bin/server", False),      # what the config names is freight
    ])
    def test_the_cone_is_the_one_git_applies(self, rel, kept):
        assert _compact().in_cone(rel) is kept

    @pytest.mark.parametrize(("rel", "kept"), [
        ("README.MD", True), ("Rules/House.MDC", True),
        (".CursorRules", True), (".BOOST/x.json", True), ("run.PY", False),
        ("Docs.MD/run.py", True), (".CLINERULES/s.json", True)])
    def test_a_case_folding_clone_folds_the_cone_too(self, rel, kept):
        assert _compact().in_cone(rel, ignorecase=True) is kept

    @pytest.mark.parametrize("cone", ["pre-sparse", "plugin-names"])
    @pytest.mark.parametrize("ignorecase", ["true", "false"])
    @pytest.mark.parametrize("layout", [
        # The verifier's repro: a real registry's cline state directory.
        [".clinerules/intelligence/state/a.json",
         ".clinerules/intelligence/state/b.json",
         ".clinerules/rules.md", "skills/x/SKILL.md", "run.py"],
        ["docs.md/run.py", "docs.md/deep/er/x.bin", "a/b.mdc/c.txt",
         "sub/.cursorrules/x.json", ".windsurfrules/y.txt",
         "sk/a.cursorrules", "x.cursorrulesz", "cursorrules/z.txt",
         "notes.md.bak/q.txt", "md/r.txt", ".md", "dir/.mdc"],
        [".boost/manifest.json", ".boost/sub/deep.json", "sub/.boost/x.json",
         "sub/.boost/y/z.json", ".boostx/a.json", "x/.boost"],
        [".boost", "keep.md"],
        ["README.MD", "Docs.MD/run.py", ".CLINERULES/s.json",
         ".BOOST/x.json", "run.PY"],
        ["plugin.json", "mcp.json", "hooks.json", "plugins/x/plugin.json",
         "plugins/x/hooks.json", ".claude-plugin/plugin.json",
         "hooks/hooks.json", "my-plugin.json", "plugin.json.bak",
         "bin/server", "sub/mcp.json/inner.txt"],
    ], ids=["cline-state", "directory-names", "boost-anchor", "boost-file",
            "case", "agent-plugins"])
    def test_every_path_is_judged_the_way_git_judges_it(
            self, tmp_path, layout, ignorecase, cone):
        """Path by path, not only in total: a matcher that kept one file too
        many and dropped another of the same size would pass a byte count.

        Judged by the cone the run sets on this clone
        (`gitutil.cone_patterns`): a clone made before taps went sparse is
        narrowed without the Agent Plugins names, as it always was, and one
        whose cone already lists them keeps them."""
        src = tmp_path / "src"
        for n, rel in enumerate(layout, start=1):
            (src / rel).parent.mkdir(parents=True, exist_ok=True)
            (src / rel).write_text("x" * n, encoding="utf-8")
        _git(src, "init", "-q", "-b", "main")
        _git(src, "add", "-A")
        _git(src, "commit", "-qm", "layout")
        clone = _fat_clone(src, tmp_path / "c")
        _git(clone, "config", "core.ignorecase", ignorecase)
        if cone == "plugin-names":
            (clone / ".git" / "info").mkdir(exist_ok=True)
            (clone / ".git" / "info" / "sparse-checkout").write_text(
                "\n".join(gitutil.SPARSE_PATTERNS) + "\n", encoding="utf-8")
        fold = _compact().folds_case(clone)
        patterns = gitutil.cone_patterns(clone)
        predicted = {rel: _compact().in_cone(rel, fold, patterns)
                     for rel in layout}
        freight = _compact().freight_bytes(clone, [])
        before = _worktree_bytes(clone)

        gitutil.narrow(clone)

        assert {rel: (clone / rel).is_file() for rel in layout} == predicted
        assert before - _worktree_bytes(clone) == freight

    def test_case_folding_is_read_from_the_clone(self, tmp_path):
        clone = _fat_clone(_repo(tmp_path / "src"), tmp_path / "c")
        _git(clone, "config", "core.ignorecase", "true")
        assert _compact().folds_case(clone) is True
        _git(clone, "config", "core.ignorecase", "false")
        assert _compact().folds_case(clone) is False
        _git(clone, "config", "--unset", "core.ignorecase")
        assert _compact().folds_case(clone) is False

    def test_the_cli_no_longer_promises_the_untracked_megabyte(
            self, boost, tapped):
        clone = paths.repos_dir() / "fixture-tap"
        _plant_junk(clone)

        r = boost("compact", "fixture-tap", "--dry-run", "--json")

        assert json.loads(r.out)["bytes"] == 0

    def test_a_clone_git_cannot_read_fails_the_preview_like_the_run(
            self, boost, tapped):
        """The preview reads the index, so a clone git cannot open is an error
        row and exit 1 in both — not "0B would be freed" over a clone the live
        run then fails on."""
        clone = paths.repos_dir() / "fixture-tap"
        util.rmtree(clone / ".git")   # git objects are read-only on Windows
        # A gitfile to nowhere: fatal to git, and it never searches upward
        # into whatever repository the test's temp dir happens to sit in.
        (clone / ".git").write_text("gitdir: %s\n" % (clone.parent / "gone"),
                                    encoding="utf-8")

        preview = boost("compact", "fixture-tap", "--dry-run", "--json", expect=1)
        applied = boost("compact", "fixture-tap", "--json", expect=1)

        for r in (preview, applied):
            [row] = json.loads(r.out)["taps"]
            assert set(row) == {"tap", "error"}, row

    def test_the_cli_preview_is_the_figure_the_live_run_reports(
            self, boost, sandbox, tmp_path):
        """End to end, on a pre-sparse clone carrying tracked *and* untracked
        freight: the dry run's total is the live run's total."""
        boost("tap", _repo(tmp_path / "src"))
        clone = registry.list_taps()[0].path
        gitutil.run(["-C", str(clone), "sparse-checkout", "disable"])
        _plant_junk(clone)

        predicted = json.loads(boost("compact", "--dry-run", "--json").out)
        freed = json.loads(boost("compact", "--json").out)

        assert predicted["bytes"] == TRACKED_ASSET + TRACKED_VENDOR
        # The live figure is `dir_size` before/after over the whole clone, so
        # it also carries git's own bookkeeping under `.git` (the sparse
        # config and index it rewrites) — bytes, where the defect was the
        # untracked megabyte.
        assert abs(freed["bytes"] - predicted["bytes"]) < 4096
        assert (clone / "scripts" / "junk.bin").exists()


    @pytest.mark.skipif(sys.platform == "win32",
                        reason="git checks symlinks out as plain files on "
                               "Windows by default")
    def test_symlinked_files_do_not_inflate_the_live_figure(
            self, boost, sandbox, tmp_path):
        """A tracked link counted its target's size before and 0 after, so
        the live run over-reported what it freed. One link points off-cone
        and one in-cone link dangles once its target goes. The preview
        skipped both, and it was the true figure."""
        src = _repo(tmp_path / "src")
        (src / "scripts").mkdir()
        (src / "scripts" / "big.txt").write_text("z" * 40_000, encoding="utf-8")
        (src / "scripts" / "vendor.js").symlink_to("../node_modules/pkg.js")
        (src / "skills" / "GUIDE.md").symlink_to("../scripts/big.txt")
        _git(src, "add", "-A")
        _git(src, "commit", "-qm", "links")
        boost("tap", str(src))
        clone = registry.list_taps()[0].path
        gitutil.run(["-C", str(clone), "sparse-checkout", "disable"])

        predicted = json.loads(boost("compact", "--dry-run", "--json").out)
        freed = json.loads(boost("compact", "--json").out)

        assert predicted["bytes"] == TRACKED_ASSET + TRACKED_VENDOR + 40_000
        assert abs(freed["bytes"] - predicted["bytes"]) < 4096


# ── 2. `--reclone` predicts a different thing, and declines a net total ──

class TestReclonePredictsTheRecloneItWillDo:
    def test_reclone_counts_the_untracked_bytes_a_plain_run_leaves(self, tmp_path):
        """`--reclone` is `rmtree` + fresh clone, so untracked freight does go."""
        clone = _fat_clone(_repo(tmp_path / "src"), tmp_path / "c")
        _plant_junk(clone)

        plan = _compact().plan(clone, [], reclone=True)

        assert plan.freight == TRACKED_ASSET + TRACKED_VENDOR + UNTRACKED_JUNK

    @pytest.mark.parametrize(("cone", "freight"), [
        (None, 2 + 3),                    # pre-sparse: the six it always got
        ("*.md\n", 2 + 3),                # pre-change: the names were not in it
        ("*.md\nplugin.json\n", 3),       # each name judged on its own
        ("\n".join(gitutil.SPARSE_PATTERNS) + "\n", 0),
    ], ids=["no-cone-file", "old-cone", "one-name", "every-name"])
    def test_reclone_judges_by_the_cone_the_new_clone_gets(
            self, tmp_path, cone, freight):
        """`--reclone` gives the new clone the old one's own cone
        (`gitutil.cone_patterns`), so a plugin file a pre-change clone holds
        on disk is freight the re-clone does not bring back."""
        src = tmp_path / "src"
        src.mkdir()
        (src / "SKILL.md").write_text("x\n", encoding="utf-8")
        (src / "plugin.json").write_text("{}", encoding="utf-8")
        (src / "mcp.json").write_text("{ }", encoding="utf-8")
        _git(src, "init", "-q", "-b", "main")
        _git(src, "add", "-A")
        _git(src, "commit", "-qm", "plugin files")
        clone = _fat_clone(src, tmp_path / "c")
        if cone is not None:
            (clone / ".git" / "info").mkdir(exist_ok=True)
            (clone / ".git" / "info" / "sparse-checkout").write_text(
                cone, encoding="utf-8")

        assert _compact().plan(clone, [], reclone=True).freight == freight

    def test_a_plain_plan_does_not_touch_the_git_dir(self, tmp_path):
        clone = _fat_clone(_repo(tmp_path / "src"), tmp_path / "c")

        assert _compact().plan(clone, [], reclone=False).git_bytes == 0

    def test_reclone_accounts_for_the_whole_git_dir(self, tmp_path):
        clone = _fat_clone(_repo(tmp_path / "src"), tmp_path / "c")

        plan = _compact().plan(clone, [], reclone=True)

        assert plan.git_bytes == util.dir_size(clone / ".git")
        assert plan.git_bytes > 0
        assert plan.removes == plan.freight + plan.git_bytes

    def test_reclone_refuses_to_predict_a_net_total(self, tmp_path):
        """The re-download's size is the remote's answer, not ours."""
        clone = _fat_clone(_repo(tmp_path / "src"), tmp_path / "c")

        assert _compact().plan(clone, [], reclone=False).net == (
            TRACKED_ASSET + TRACKED_VENDOR)
        assert _compact().plan(clone, [], reclone=True).net is None

    def test_the_cli_says_something_different_with_reclone(self, boost, tapped):
        plain = boost("compact", "fixture-tap", "--dry-run").out
        recl = boost("compact", "fixture-tap", "--dry-run", "--reclone").out

        assert plain != recl
        assert "re-clone" in recl
        assert "would be freed" not in recl

    def test_reclone_reports_a_tap_that_has_no_freight_at_all(self, boost, tapped):
        """The live `--reclone` counts every tap as changed; so must the preview."""
        plain = boost("compact", "fixture-tap", "--dry-run").out
        recl = boost("compact", "fixture-tap", "--dry-run", "--reclone").out

        assert "fixture-tap" not in plain     # sparse already: nothing to free
        assert "fixture-tap" in recl

    def test_the_json_row_declines_an_after_it_cannot_know(self, boost, tapped):
        clone = paths.repos_dir() / "fixture-tap"
        _plant_junk(clone)

        r = boost("compact", "fixture-tap", "--dry-run", "--reclone", "--json")

        doc = json.loads(r.out)
        row = doc["taps"][0]
        assert row["reclone"] is True
        assert row["after"] is None
        assert row["bytes"] == UNTRACKED_JUNK
        assert row["git_bytes"] == util.dir_size(clone / ".git")
        assert doc["removes"] == UNTRACKED_JUNK + row["git_bytes"]


# ── 3. heal previews the branch `sync_apply` will take ───────────────────

def _heal_both(boost, expect=0):
    """`heal --dry-run`, then `heal`, over one state: (preview, applied)."""
    return (boost("heal", "--dry-run", expect=expect).out,
            boost("heal", expect=expect).out)


def _local_skill(tmp_path, name="local-skill"):
    src = tmp_path / name
    src.mkdir()
    (src / "SKILL.md").write_text(
        "---\nname: %s\nversion: 1.0.0\n---\n\nBody v1\n" % name,
        encoding="utf-8")
    return src


class TestHealPreviewsTheBranchItWillTake:
    def test_a_tap_reinstall_is_previewed_as_one(self, boost, installed):
        shutil.rmtree(paths.store_dir() / "brainstorming")

        preview, applied = _heal_both(boost)

        assert "would reinstall brainstorming from fixture-tap" in preview
        assert "or drop it from the lock" not in preview
        assert "reinstalled missing brainstorming from fixture-tap" in applied

    def test_a_source_that_is_gone_is_previewed_as_the_drop(self, boost,
                                                            installed):
        boost("untap", "fixture-tap")
        shutil.rmtree(paths.store_dir() / "brainstorming")

        preview, applied = _heal_both(boost)

        assert "would drop brainstorming from the lock" in preview
        assert "would reinstall" not in preview
        assert "dropped brainstorming from lock" in applied

    def test_a_local_source_is_previewed_by_its_path(self, boost, sandbox,
                                                     tmp_path):
        src = _local_skill(tmp_path)
        store.install_from_path(src)
        shutil.rmtree(paths.store_dir() / "local-skill")

        preview, applied = _heal_both(boost)

        assert "would reinstall local-skill from local source %s" % src in preview
        assert "reinstalled missing local-skill from local source %s" % src \
            in applied

    def test_a_local_source_without_its_skill_md_is_previewed_as_the_drop(
            self, boost, sandbox, tmp_path):
        """The directory is still there, but install_from_path needs its
        SKILL.md, so the run drops the entry — and the preview must say so
        rather than promise a reinstall from a path that cannot supply one."""
        src = _local_skill(tmp_path)
        store.install_from_path(src)
        shutil.rmtree(paths.store_dir() / "local-skill")
        (src / "SKILL.md").unlink()
        assert src.is_dir()

        preview, applied = _heal_both(boost)

        assert "would drop local-skill from the lock" in preview
        assert "would reinstall" not in preview
        assert "dropped local-skill from lock" in applied
        assert lockfile.get_skill("local-skill") is None

    def test_a_pin_that_blocks_the_repair_is_previewed_as_declined(
            self, boost, sandbox, tmp_path):
        src = _local_skill(tmp_path)
        store.install_from_path(src)
        entry = lockfile.get_skill("local-skill")
        entry["pinned"] = True
        lockfile.set_skill("local-skill", entry)
        shutil.rmtree(paths.store_dir() / "local-skill")
        (src / "SKILL.md").write_text(
            "---\nname: local-skill\nversion: 2.0.0\n---\n\nBody v2\n",
            encoding="utf-8")

        # Both exit 1: the repair is one heal will not make, so neither run
        # may report success over it.
        preview, applied = _heal_both(boost, expect=1)

        declined = "local-skill is pinned and its local source has moved"
        assert declined in preview
        assert "would reinstall" not in preview
        assert "would drop" not in preview
        assert declined in applied

    def test_a_missing_rule_file_is_previewed(self, boost, fixture_tap_src,
                                              tmp_path):
        """The dry run used to skip rule/workflow repairs entirely — and with
        nothing else to do, answer "nothing to heal" above a run that
        re-materializes."""
        tap_dir = tmp_path / "rule-tap"
        shutil.copytree(fixture_tap_src, tap_dir)
        (tap_dir / "rules").mkdir()
        (tap_dir / "rules" / "team.mdc").write_text(
            "---\nname: team-rules\n---\n\nAlways TDD.\n", encoding="utf-8")
        _git(tap_dir, "add", "-A")
        _git(tap_dir, "commit", "-qm", "add rule")
        boost("tap", tap_dir)
        boost("install", "team-rules")
        (paths.home() / ".cursor" / "rules" / "team-rules.mdc").unlink()

        preview, applied = _heal_both(boost)

        assert "would re-materialize rule team-rules from rule-tap" in preview
        assert "nothing to heal" not in preview
        assert "re-materialized rule team-rules from rule-tap" in applied

    def test_a_corrupt_lock_previews_no_re_record(self, boost, installed):
        """`sync_apply` re-records only over a *missing* lock; a corrupt one is
        `boost replay`'s job, so promising the re-record was a promise the
        run never keeps."""
        paths.lockfile_path().write_text("{oops", encoding="utf-8")

        # Both say why nothing is recorded, and neither calls that healed.
        preview, applied = _heal_both(boost, expect=1)

        assert "re-record" not in preview
        assert "re-record" not in applied
        assert "the lock file is corrupt" in preview
        assert "the lock file is corrupt" in applied

    def test_a_store_dir_with_nothing_to_record_is_previewed_as_left(
            self, boost, installed):
        paths.lockfile_path().unlink()
        (paths.store_dir() / "husk").mkdir()

        preview, applied = _heal_both(boost)

        left = "~/.agents/skills/husk holds no SKILL.md, so it is not a skill"
        assert "would re-record brainstorming" in preview
        assert "would re-record husk" not in preview
        assert left in preview
        assert left in applied
        assert "re-recorded husk" not in applied

    def test_the_preview_and_the_repair_share_one_decision(self, boost,
                                                           installed):
        shutil.rmtree(paths.store_dir() / "brainstorming")
        plan = store.sync_plan()

        predicted = store.sync_preview(plan)
        applied = store.sync_apply(plan)

        assert predicted == ["would reinstall brainstorming from fixture-tap"]
        assert "reinstalled missing brainstorming from fixture-tap" in applied

    def test_a_catalog_that_cannot_answer_is_a_drop_in_both(
            self, boost, installed, monkeypatch):
        from boost_cli.core import catalog
        shutil.rmtree(paths.store_dir() / "brainstorming")

        def refuse(*_a, **_k):
            raise BoostError("catalog unreadable")
        # Every catalogue read goes through load_tap: the whole-corpus find
        # and the lock-tap read the repair lookup makes (find_installed).
        monkeypatch.setattr(catalog, "load_tap", refuse)
        plan = store.sync_plan()

        assert store.sync_preview(plan) == [
            "would drop brainstorming from the lock (store dir missing, "
            "source gone)"]
        assert ("dropped brainstorming from lock (store dir missing, source "
                "gone)") in store.sync_apply(plan)

    def test_an_unreadable_pinned_source_fails_closed_in_both(
            self, boost, sandbox, tmp_path, monkeypatch):
        """A pin whose source cannot be hashed is declined, never guessed at."""
        src = _local_skill(tmp_path)
        store.install_from_path(src)
        entry = lockfile.get_skill("local-skill")
        entry["pinned"] = True
        lockfile.set_skill("local-skill", entry)
        shutil.rmtree(paths.store_dir() / "local-skill")

        def unreadable(_p):
            raise OSError("permission denied")
        monkeypatch.setattr(util, "sha256_dir", unreadable)
        plan = store.sync_plan()

        declined = "local-skill is pinned and its local source has moved"
        assert any(declined in ln for ln in store.sync_preview(plan))
        assert any(declined in ln for ln in store.sync_apply(plan))
        assert lockfile.get_skill("local-skill") is not None

    def test_the_preview_never_widens_a_sparse_cone(self, boost, installed,
                                                    monkeypatch):
        """A pin check hashes the tap source, and that materializes. In a dry
        run that is a `sparse-checkout add` — a write, sometimes a fetch — so
        the sha may only be computed for an entry a pin can actually block."""
        shutil.rmtree(paths.store_dir() / "brainstorming")
        widened: list = []
        real = gitutil.materialize
        monkeypatch.setattr(gitutil, "materialize",
                            lambda *a, **k: (widened.append(a), real(*a, **k))[1])

        store.sync_preview(store.sync_plan())

        assert widened == []


RULE = "---\nname: Team Conventions\n---\n\nAlways write tests first.\n"


@pytest.fixture()
def rule_tap(sandbox, fixture_tap_src, tmp_path):
    """The fixture tap plus one rule, with the rule's catalog entry."""
    from boost_cli.core import catalog
    tap_dir = tmp_path / "rule-tap"
    shutil.copytree(fixture_tap_src, tap_dir)
    (tap_dir / "rules").mkdir()
    (tap_dir / "rules" / "team.mdc").write_text(RULE, encoding="utf-8")
    _git(tap_dir, "add", "-A")
    _git(tap_dir, "commit", "-qm", "add rule")
    tap = registry.add(str(tap_dir))
    catalog.rebuild_tap(tap)
    [entry] = [e for e in catalog.find("team-conventions") if e["kind"] == "rule"]
    return tap, entry


class TestMaterializationRepairsAgree:
    """The rule/workflow half of `sync_apply`, read through the same planner."""

    def _both(self):
        plan = store.sync_plan()
        return store.sync_preview(plan), store.sync_apply(plan)

    def test_a_project_rule_repairs_into_its_own_repo(self, rule_tap, tmp_path):
        """The plan carries the lock's scope and base; dropping them turned a
        project rule's repair into a refused user-scope install."""
        _tap, entry = rule_tap
        repo = tmp_path / "repo"
        repo.mkdir()
        store.install(entry, scope="project", base=str(repo))
        mdc = repo / ".cursor" / "rules" / "team-conventions.mdc"
        mdc.unlink()

        preview, applied = self._both()

        assert preview == ["would re-materialize rule team-conventions from "
                           "rule-tap"]
        assert "re-materialized rule team-conventions from rule-tap" in applied
        assert mdc.is_file()
        assert not (paths.home() / ".cursor" / "rules"
                    / "team-conventions.mdc").exists()

    def test_a_fallback_warning_is_previewed_too(self, rule_tap):
        from boost_cli.core import catalog
        tap, entry = rule_tap
        store.install(entry)
        (tap.path / "rules" / "mirror.mdc").write_text(RULE, encoding="utf-8")
        (tap.path / "rules" / "team.mdc").unlink()
        catalog.rebuild_tap(tap)
        (paths.home() / ".cursor" / "rules" / "team-conventions.mdc").unlink()

        preview, applied = self._both()

        warned = [ln for ln in preview if "no longer at its installed source" in ln]
        assert warned, preview
        assert warned[0] in applied

    def test_a_skill_of_the_same_name_is_not_a_rule_source(self, rule_tap):
        """Matches are filtered by kind: with the rule's file gone, a skill
        called `team-conventions` must not be installed as its repair."""
        from boost_cli.core import catalog
        tap, entry = rule_tap
        store.install(entry)
        (tap.path / "rules" / "team.mdc").unlink()
        skill = tap.path / "skills" / "team-conventions"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            "---\nname: team-conventions\ndescription: d\n---\n\nBody.\n",
            encoding="utf-8")
        catalog.rebuild_tap(tap)
        (paths.home() / ".cursor" / "rules" / "team-conventions.mdc").unlink()

        preview, applied = self._both()

        gone = ("rule team-conventions has a missing materialization but its "
                "source is gone — run `boost update` or reinstall")
        assert preview == [gone]
        assert gone in applied
        assert not (paths.store_dir() / "team-conventions").exists()


class TestHealNamesTheDirectoriesItCreates:
    def _named(self, out):
        return {ln.split("would create directory ", 1)[1].strip()
                for ln in out.splitlines() if "would create directory " in ln}

    def test_missing_directories_are_named(self, boost, sandbox):
        r = boost("heal", "--dry-run")

        assert "~/.agents/skills" in self._named(r.out)
        assert "missing directories" not in r.out

    def test_the_named_set_is_exactly_what_heal_creates(self, boost, sandbox):
        wanted = [*paths.boost_dirs(), *agents.linking_agents().values()]

        named = self._named(boost("heal", "--dry-run").out)
        # Read after the preview, not before: invoking boost at all creates
        # ~/.boost/logs, so those two exist by the time heal looks.
        absent = {paths.tilde(d) for d in wanted if not d.is_dir()}
        assert absent, "a fresh HOME must have directories to create"
        boost("heal")

        assert named == absent
        assert all(d.is_dir() for d in wanted)

    def test_heal_makes_no_skills_dir_nothing_links_into(self, boost,
                                                          sandbox):
        # Pinned on agents.ensure_agent_dirs until heal, its last caller, took
        # over: an empty ~/.gemini/skills (a native-store agent) or a disabled
        # agent's dir is one heal would later report as missing.
        cfg = config.load()
        cfg["agents"]["cursor"]["enabled"] = False
        config.save(cfg)
        boost("heal")
        assert (sandbox / ".claude" / "skills").is_dir()
        assert not (sandbox / ".gemini" / "skills").exists()
        assert not (sandbox / ".cursor" / "skills").exists()

    def test_ensure_dirs_creates_every_boost_dir(self, sandbox):
        paths.ensure_dirs()

        assert all(d.is_dir() for d in paths.boost_dirs())
        assert paths.store_dir() in paths.boost_dirs()


# ── 4. onboard's preview marks what it hides, and checks --pr first ──────

class TestOnboardPreviewIsHonest:
    def test_head_lines_marks_nothing_when_nothing_is_hidden(self):
        text = "\n".join("l%d" % i for i in range(24))

        lines, more = util.head_lines(text, 24)

        assert lines == text.splitlines()
        assert more == 0

    def test_head_lines_counts_exactly_what_it_cut(self):
        text = "\n".join("l%d" % i for i in range(30))

        lines, more = util.head_lines(text, 24)

        assert lines == ["l%d" % i for i in range(24)]
        assert more == 6

    def test_head_lines_on_an_empty_body(self):
        assert util.head_lines("", 24) == ([], 0)

    def test_the_lock_preview_says_how_many_lines_it_hid(self, boost, installed,
                                                         tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        lock_lines = len(json.dumps(lockfile.portable(lockfile.read()),
                                    indent=2, sort_keys=True).splitlines())
        assert lock_lines > 24, "the fixture lock must be long enough to cut"

        r = boost("onboard", "--repo", repo, "--dry-run")

        assert "… %d more lines" % (lock_lines - 24) in r.out

    def test_dry_run_pr_outside_a_git_repo_fails_the_precondition(
            self, boost, sandbox, tmp_path):
        plain = tmp_path / "plain"
        plain.mkdir()

        r = boost("onboard", "--repo", plain, "--dry-run", "--pr", expect=1)

        assert "is not a git repository" in r.err
        assert not (plain / ".boost").exists()

    def test_dry_run_pr_in_a_clean_repo_prints_the_plan(self, boost, sandbox,
                                                        tmp_path, monkeypatch):
        repo = tmp_path / "repo"
        repo.mkdir()
        _git(repo, "init", "-q")
        (repo / "README.md").write_text("hi\n", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "init")
        _git(tmp_path, "init", "-q", "--bare", "o.git")
        _git(repo, "remote", "add", "origin", str(tmp_path / "o.git"))
        _git(repo, "push", "-q", "origin", "HEAD")
        monkeypatch.setattr("boost_cli.commands.configuration.shutil.which",
                            lambda c: "/usr/bin/" + c)

        r = boost("onboard", "--repo", repo, "--dry-run", "--pr")

        assert "boost/onboard-skill-tracker" in r.out
        assert "push it to origin" in r.out
        assert "gh pr create" in r.out
        assert not (repo / ".boost").exists()   # still a dry run

    def test_dry_run_pr_still_refuses_a_dirty_tree(self, boost, sandbox,
                                                   tmp_path, monkeypatch):
        repo = tmp_path / "repo"
        repo.mkdir()
        _git(repo, "init", "-q")
        (repo / "README.md").write_text("hi\n", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "init")
        (repo / "untracked.txt").write_text("x", encoding="utf-8")
        monkeypatch.setattr("boost_cli.commands.configuration.shutil.which",
                            lambda c: "/usr/bin/" + c)

        r = boost("onboard", "--repo", repo, "--dry-run", "--pr", expect=1)

        assert "is not clean" in r.err

    def test_an_onboarded_repo_previews_the_no_op_the_run_takes(
            self, boost, installed, tmp_path, monkeypatch):
        """Byte-identical files are skipped by the real run, which then opens
        no PR; the preview must not promise a commit it will not make."""
        repo = tmp_path / "repo"
        repo.mkdir()
        _git(repo, "init", "-q")
        (repo / "README.md").write_text("hi\n", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "init")
        _git(repo, "remote", "add", "origin", str(tmp_path / "o.git"))
        boost("onboard", "--repo", repo)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "onboard")
        monkeypatch.setattr("boost_cli.commands.configuration.shutil.which",
                            lambda c: "/usr/bin/" + c)

        preview = boost("onboard", "--repo", repo, "--dry-run", "--pr").out
        applied = boost("onboard", "--repo", repo).out

        assert "would overwrite" not in preview
        assert "gh pr create" not in preview
        assert "already onboarded" in preview
        assert "already onboarded" in applied

    def test_dry_run_pr_without_gh_fails_the_precondition(
            self, boost, sandbox, tmp_path, monkeypatch):
        repo = tmp_path / "repo"
        repo.mkdir()
        _git(repo, "init", "-q")
        (repo / "README.md").write_text("hi\n", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "init")
        real = shutil.which
        monkeypatch.setattr("boost_cli.commands.configuration.shutil.which",
                            lambda c: None if c == "gh" else real(c))

        r = boost("onboard", "--repo", repo, "--dry-run", "--pr", expect=1)

        assert "`gh` CLI is required" in r.err


WORKFLOW = ("---\nname: ship-it\ndescription: release helper\n"
            "allowed-tools: Bash\n---\n\nRun the release.\n")


@pytest.fixture()
def kind_tap(sandbox, fixture_tap_src, tmp_path):
    """The fixture tap plus one rule and one workflow, with their entries."""
    from boost_cli.core import catalog
    tap_dir = tmp_path / "kind-tap"
    shutil.copytree(fixture_tap_src, tap_dir)
    (tap_dir / "rules").mkdir()
    (tap_dir / "rules" / "team.mdc").write_text(RULE, encoding="utf-8")
    (tap_dir / "commands").mkdir()
    (tap_dir / "commands" / "ship-it.md").write_text(WORKFLOW, encoding="utf-8")
    _git(tap_dir, "add", "-A")
    _git(tap_dir, "commit", "-qm", "add rule and workflow")
    tap = registry.add(str(tap_dir))
    catalog.rebuild_tap(tap)
    return tap


class TestAnEmptyTargetSetRefusesInBothModes:
    """A preview that exits 0 where the run exits 1 is the worst kind.

    Both cases below reach an agent set that is empty for the *kind* being
    installed, and the preview reported them as a benign fact and stopped:
    ``materialize → (no enabled agents)`` about an agent that is enabled, and —
    for a project skill — the "would install … into <repo>" header with no
    ``copy →`` line under it. The live run raises in both. They diverged
    because the preview reimplemented the narrowing as a list comprehension
    instead of calling the one the install calls; it now calls
    `store.narrow_materializing` / `store.narrow_project_agents`, so the two
    cannot drift apart again without a type error.

    Asserted as *parity*, not as a fixed string: the preview and the run are
    driven over the same state and their exit code and message compared.
    """

    def _both(self, boost, *argv):
        live = boost(*argv, expect=None)
        dry = boost(*argv, "--dry-run", expect=None)
        return dry, live

    def test_a_workflow_narrowed_to_an_agent_with_no_command_format(
            self, boost, kind_tap):
        """Codex is enabled and takes rules; it has no slash-command format,
        so `workflow_agents` excludes it and the narrowing is empty."""
        dry, live = self._both(boost, "install", "ship-it", "--agent", "codex")

        assert live.rc == 1 and dry.rc == 1
        assert "no agent left to install workflow ship-it into" in live.err
        assert dry.err == live.err
        # A guard, not the discriminator: the old `only_agents and not
        # kept` already refused a *narrowed* empty set, so the live run
        # wrote no row before this change either. `dry.rc == 1` is what
        # fails against the old preview.
        assert lockfile.get_workflow("ship-it") is None

    def test_a_project_skill_narrowed_to_an_agent_with_no_project_path(
            self, boost, kind_tap, tmp_path, monkeypatch):
        """Antigravity is enabled but `project_scope: False` — its user layout
        is two levels under ~/.gemini and it has no repo-local path."""
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)

        dry, live = self._both(boost, "install", "brainstorming", "--local",
                               "--agent", "antigravity")

        assert live.rc == 1 and dry.rc == 1
        assert "no agent left to install brainstorming into" in live.err
        assert dry.err == live.err
        assert not (repo / ".boost").exists()

    def test_a_rule_with_every_materializing_agent_disabled(self, boost, kind_tap):
        """The un-narrowed road to the same empty set: no `--agent` at all,
        just a config in which nothing can take a rule. The guard used to be
        `only_agents and not kept`, so this one wrote `materializations: []`
        and exited 0 — invisible to `sync_plan`, which asks `any([])`."""
        cfg = config.load()
        for name in cfg["agents"]:
            cfg["agents"][name]["enabled"] = False
        config.save(cfg)

        dry, live = self._both(boost, "install", "team-conventions")

        assert live.rc == 1 and dry.rc == 1
        assert "no enabled agent takes a rule" in live.err
        assert dry.err == live.err
        assert lockfile.get_rule("team-conventions") is None


class TestNativeStoreAccessIsPreviewedLikeItIsReported:
    """`--agent` scopes *links*, not store access — and the preview said
    otherwise.

    `store.link_agents` deliberately leaves `res.native` unfiltered, with a
    comment saying a filter there would be a lie: the canonical store is
    written by every install however narrow the scope, so the skill really is
    visible to a native-store agent either way. The preview filtered it, and
    dropped the "available to … (reads the store directly)" line that the run
    then prints — under-reporting exactly the agents Codex just doubled.
    """

    def test_a_narrowed_install_previews_the_native_line_it_prints(
            self, boost, tapped):
        dry = boost("install", "brainstorming", "--agent", "cursor", "--dry-run")
        live = boost("install", "brainstorming", "--agent", "cursor")

        native = list(agents.native_store_agents())
        assert native, "fixture config has no native-store agent to test with"
        for a in native:
            label = agents.display_name(a)
            assert label in dry.out, "preview omits %s" % label
            assert label in live.out


class TestOneRefusedEntryDoesNotSilenceTheRestOfThePreview:
    """The preview loop had no per-entry `BoostError` handler, and this branch
    is what first gave it something to raise.

    The live loop catches a refusal, warns, counts it and carries on whenever
    the request names more than one item — so `install a b` installs `a`.
    Routing the preview through the same narrowing made it raise out of the
    whole command instead: no plan for anything after the refused name, and
    not even the "dry run — nothing was changed" line that tells the user the
    exit code was a preview's. The parity fix created the divergence, so the
    fix has to carry its own regression test.
    """

    def test_a_refused_second_entry_leaves_the_first_ones_plan_printed(
            self, boost, kind_tap):
        dry = boost("install", "brainstorming", "ship-it", "--agent", "codex",
                    "--dry-run", expect=None)
        live = boost("install", "brainstorming", "ship-it", "--agent", "codex",
                     expect=None)

        assert dry.rc == 1 and live.rc == 1
        # The entry that survives the narrowing is still planned — the plan
        # line itself, not just the name, which a warning would also carry.
        assert "would install brainstorming" in dry.out
        # …the one that does not is a warning, not an abort. It is the reason
        # for rc 1, so both modes put it on stderr, and compare it there.
        msg = "no agent left to install workflow ship-it into"
        assert msg in dry.err and msg not in dry.out
        assert msg in live.err and msg not in live.out
        # …and the marker that makes the exit code readable is still printed.
        assert "dry run — nothing was changed" in dry.out
        assert lockfile.get_workflow("ship-it") is None


class TestAReinstallPreviewsTheLinkScopeItWillReplay:
    """`store.install` replays the lock's recorded agent scope through
    `preserved_agent_scope` before linking; the preview filtered
    `linking_agents()` by the *typed* `--agent` alone, once, outside the entry
    loop. So after a narrowed install, `--force --dry-run` promised a link into
    every agent and the run relinked the recorded one — the same defect the
    rule and workflow branches had, left open on the commonest shape.
    """

    def test_a_forced_reinstall_previews_only_the_recorded_agents(
            self, boost, tapped):
        boost("install", "brainstorming", "--agent", "cursor")
        others = [a for a in agents.linking_agents() if a != "cursor"]
        assert others, "fixture config has only one linking agent"

        dry = boost("install", "brainstorming", "--force", "--dry-run")
        # Both halves, because parity is the property: a preview-only test
        # would still pass the day `store.install` stopped replaying the
        # recorded scope, and it is the run's behaviour that makes the
        # preview's narrow answer the right one.
        live = boost("install", "brainstorming", "--force")

        link_line = [ln for ln in dry.out.splitlines() if "link  →" in ln]
        assert link_line, dry.out
        live_line = [ln for ln in live.out.splitlines() if "linked →" in ln]
        assert live_line, live.out
        assert "cursor" in link_line[0]
        assert "cursor" in live_line[0]
        for a in others:
            assert a not in link_line[0], "preview widens the recorded scope"
            assert a not in live_line[0], "run widens the recorded scope"


@pytest.fixture()
def own_tap(boost, fixture_tap_src, tmp_path, request):
    """The fixture tap under a name unique to this test, tapped."""
    slug = "own-" + request.node.name.replace("[", "-").replace("]", "")[-40:]
    tap_dir = tmp_path / slug
    shutil.copytree(fixture_tap_src, tap_dir)
    boost("tap", tap_dir)
    return tap_dir


class TestAnInstalledItemIsRefusedInBothModes:
    """`install x --dry-run` over an installed ``x`` said "would upgrade" and
    exited 0, while the run refused with "already installed" and exited 1:
    the preview chose its verb from whether the lock held the name and never
    asked the run's question. Both now ask `store.check_existing` — and both
    now call the same version from the same tap a no-op: a warning, rc 0."""

    def _both(self, boost, *argv):
        dry = boost(*argv, "--dry-run", expect=None)
        live = boost(*argv, expect=None)
        return dry, live

    def test_an_installed_skill_without_force(self, boost, own_tap):
        boost("install", "brainstorming")
        dry, live = self._both(boost, "install", "brainstorming")
        assert live.rc == 0 and dry.rc == 0
        assert "brainstorming is already installed (v1.4.0)" in live.err
        assert dry.err == live.err
        assert "would" not in dry.out

    def test_a_pinned_skill_without_force(self, boost, own_tap):
        boost("install", "brainstorming")
        boost("pin", "brainstorming")
        dry, live = self._both(boost, "install", "brainstorming")
        assert live.rc == 1 and dry.rc == 1
        assert "brainstorming is pinned" in live.err
        assert dry.err == live.err

    def test_a_forced_reinstall_previews_a_reinstall(self, boost, own_tap):
        boost("install", "brainstorming")
        dry = boost("install", "brainstorming", "--force", "--dry-run")
        assert "would reinstall brainstorming v1.4.0" in dry.out
        assert "would upgrade" not in dry.out
        boost("install", "brainstorming", "--force")

    def test_a_fresh_install_still_previews_an_install(self, boost, own_tap):
        dry = boost("install", "brainstorming", "--dry-run")
        assert "would install brainstorming v1.4.0" in dry.out
        assert lockfile.get_skill("brainstorming") is None

    def test_an_installed_project_skill_without_force(
            self, boost, own_tap, tmp_path, monkeypatch):
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        boost("install", "brainstorming", "--local")
        dry, live = self._both(boost, "install", "brainstorming", "--local")
        assert live.rc == 0 and dry.rc == 0
        assert "already installed in this project" in live.err
        assert dry.err == live.err
        forced = boost("install", "brainstorming", "--local", "--force",
                       "--dry-run")
        assert "would reinstall brainstorming" in forced.out

    def test_one_installed_name_among_several_is_a_per_entry_warning(
            self, boost, own_tap):
        boost("install", "brainstorming")
        names = sorted(e["name"] for e in store_catalog_skills()
                       if e["name"] != "brainstorming")[:1]
        assert names, "fixture tap ships only one skill"
        dry, live = self._both(boost, "install", "brainstorming", *names)
        # A no-op beside an install: warned about, not counted as a failure.
        assert live.rc == 0 and dry.rc == 0
        warn = "brainstorming is already installed (v1.4.0)"
        assert "brainstorming: brainstorming" not in live.err
        assert warn in live.err and warn in dry.err
        assert warn not in live.out and warn not in dry.out
        assert "would install %s" % names[0] in dry.out
        assert lockfile.get_skill(names[0]) is not None


def store_catalog_skills():
    from boost_cli.core import catalog
    return [e for e in catalog.all_entries() if e.get("kind", "skill") == "skill"]


class TestDryRunAsksThePolicy:
    """`install --dry-run` and `bundle --dry-run install` promised a
    blocklisted skill with rc 0; the run refused it with rc 1."""

    BLOCKED = ("policy blocks installing cowboy-coding: skill 'cowboy-coding' "
               "is on the blocklist")

    @pytest.fixture()
    def blocked(self, boost, tapped):
        boost("policy", "set", "blocked_skills", "cowboy-coding")

    def test_install_preview_refuses_like_the_run(self, boost, blocked):
        preview = boost("install", "--dry-run", "cowboy-coding", expect=1)
        assert self.BLOCKED in preview.err
        assert "would install" not in preview.out
        run = boost("install", "cowboy-coding", expect=1)
        assert self.BLOCKED in run.err

    def test_install_preview_carries_on_past_a_refused_name(self, boost,
                                                            blocked):
        r = boost("install", "--dry-run", "brainstorming", "cowboy-coding",
                  expect=1)
        assert "would install brainstorming" in r.out
        assert "cowboy-coding: " + self.BLOCKED in " ".join(r.err.split())

    def test_bundle_preview_counts_the_refusal_like_the_run(
            self, boost, blocked, tmp_path):
        bf = tmp_path / "bf-block"
        bf.write_text("skill cowboy-coding\n", encoding="utf-8")
        preview = boost("bundle", "--dry-run", "install", bf, expect=1)
        flat = " ".join(preview.out.split())
        assert "bf-block:1: cowboy-coding: " + self.BLOCKED in flat
        assert "would install 0 skills, 1 would fail" in flat
        assert "would install cowboy-coding" not in flat
        run = boost("bundle", "install", bf, expect=1)
        assert ("bf-block:1: cowboy-coding: " + self.BLOCKED
                in " ".join(run.out.split()))

    def test_bundle_preview_refuses_a_blocked_dependency(self, boost, tapped,
                                                         tmp_path):
        # jira-integration requires commit-messages; the run fails the
        # dependency, so the preview must count it too.
        boost("policy", "set", "blocked_skills", "commit-messages")
        bf = tmp_path / "bf-dep"
        bf.write_text("skill jira-integration\n", encoding="utf-8")
        r = boost("bundle", "--dry-run", "install", bf, expect=1)
        flat = " ".join(r.out.split())
        assert ("required skill commit-messages would not be installed: "
                "policy blocks installing commit-messages: skill "
                "'commit-messages' is on the blocklist") in flat
        assert "would install 1 skill, 1 would fail" in flat
        boost("bundle", "install", bf, expect=1)


NET_REFUSAL = ("policy blocks installing x: declares the 'network' "
               "capability, denied by policy")


class TestCapabilityRefusal:
    """`install --dry-run` asked only the install policy, which has no
    capability check, so it promised what `denied_capabilities` then
    refused; `bundle install --dry-run` and `install <tap>` did the same."""

    @pytest.fixture()
    def tap(self, sandbox, monkeypatch):
        fx = registry.Tap("fx", "u")

        def get(name):
            if name != "fx":
                raise BoostError("no such tap: %s" % name)
            return fx
        monkeypatch.setattr(registry, "get", get)
        return fx

    @staticmethod
    def _deny(**extra):
        from boost_cli.core import policy
        policy.save({**policy.load(), "denied_capabilities": ["network"],
                     **extra})

    @staticmethod
    def _write(path, caps="net"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("---\nname: x\ncapabilities: [%s]\n---\n\nBody.\n"
                        % caps, encoding="utf-8")
        return path

    def test_a_declared_denied_capability_is_refused(self, tap, tmp_path):
        self._deny()
        self._write(tap.path / "skills/x/SKILL.md")
        skill = {"name": "x", "tap": "fx", "skill_md": "skills/x/SKILL.md"}
        assert store.capability_refusal(skill) == NET_REFUSAL
        assert store.install_policy_refusal(skill) == NET_REFUSAL
        assert store.install_policy_refusal(
            skill, scope="project", base=tmp_path) == NET_REFUSAL
        self._write(tap.path / "rules/x.mdc")
        rule = {"name": "x", "tap": "fx", "kind": "rule",
                "skill_md": "rules/x.mdc"}
        assert store.install_policy_refusal(rule) == NET_REFUSAL

    def test_a_capability_not_denied_is_no_refusal(self, tap):
        self._write(tap.path / "skills/x/SKILL.md")
        skill = {"name": "x", "tap": "fx", "skill_md": "skills/x/SKILL.md"}
        assert store.capability_refusal(skill) is None
        self._deny()
        self._write(tap.path / "skills/x/SKILL.md", caps="filesystem")
        assert store.capability_refusal(skill) is None

    def test_an_item_with_nothing_to_read_is_left_to_the_run(self, tap):
        # No clone yet (a catalog-imported tap), no such tap, no file: the
        # preview must not clone or fetch to find out, so it says nothing.
        self._deny()
        assert store.capability_refusal(
            {"name": "x", "tap": "fx", "skill_md": "skills/x/SKILL.md"}) is None
        assert store.capability_refusal(
            {"name": "x", "tap": "gone", "skill_md": "skills/x/SKILL.md"}) is None
        tap.path.mkdir(parents=True)
        assert store.capability_refusal({"name": "x", "tap": "fx"}) is None
        assert not (tap.path / ".git").exists()

    def test_a_file_linking_out_of_the_clone_is_not_read(self, tap, tmp_path):
        self._deny()
        outside = self._write(tmp_path / "outside.md")
        link = tap.path / "skills/x/SKILL.md"
        link.parent.mkdir(parents=True)
        link.symlink_to(outside)
        assert store.capability_refusal(
            {"name": "x", "tap": "fx", "skill_md": "skills/x/SKILL.md"}) is None

    def test_boost_s_own_items_are_read_from_the_wheel(self, sandbox,
                                                      monkeypatch, tmp_path):
        from boost_cli.core import builtin
        self._deny()
        shipped = self._write(tmp_path / "wheel" / "SKILL.md")
        monkeypatch.setattr(
            builtin, "wheel_source",
            lambda tap, rel: shipped if (tap, rel) == (
                "boost/builtin", "skills/x/SKILL.md") else None)
        assert store.capability_refusal(
            {"name": "x", "tap": "boost/builtin",
             "skill_md": "skills/x/SKILL.md"}) == NET_REFUSAL

    def test_the_install_policy_is_reported_first(self, tap):
        self._deny(blocked_skills=["x"])
        self._write(tap.path / "skills/x/SKILL.md")
        assert store.install_policy_refusal(
            {"name": "x", "tap": "fx", "skill_md": "skills/x/SKILL.md"}) == (
            "policy blocks installing x: skill 'x' is on the blocklist")

    def test_the_run_raises_the_same_words_and_keeps_its_hint(self, tap):
        self._deny()
        md = self._write(tap.path / "skills/x/SKILL.md")
        with pytest.raises(BoostError) as exc:
            store._enforce_capability_policy("x", md)
        assert exc.value.message == NET_REFUSAL
        assert exc.value.hint == ("relax it with `boost policy` "
                                  "(denied_capabilities), or install a skill "
                                  "that needs less")


class TestPolicyRefusal:
    def test_allowed_is_none(self, sandbox):
        assert store.policy_refusal({"name": "x", "tap": "t"}, {}) is None

    def test_blocked_names_the_violation(self, sandbox):
        from boost_cli.core import policy
        policy.save({**policy.load(), "blocked_skills": ["x"]})
        assert store.policy_refusal({"name": "x", "tap": "t"}, {}) == (
            "policy blocks installing x: skill 'x' is on the blocklist")
        with pytest.raises(BoostError) as exc:
            store.refuse_by_policy({"name": "x", "tap": "t"}, {})
        assert exc.value.message == (
            "policy blocks installing x: skill 'x' is on the blocklist")
        assert exc.value.hint == "inspect with `boost policy list`"

    def test_a_reinstall_does_not_count_against_max_skills(self, sandbox):
        from boost_cli.core import policy
        policy.save({**policy.load(), "max_skills": 1})
        have = {"x": {}}
        assert store.policy_refusal({"name": "x", "tap": "t"}, have) is None
        assert store.policy_refusal({"name": "y", "tap": "t"}, have) == (
            "policy blocks installing y: max_skills limit (1) reached")
        assert store.policy_refusal({"name": "x", "tap": "t"}, have,
                                    replaces=False) == (
            "policy blocks installing x: max_skills limit (1) reached")

    def test_install_policy_refusal_weighs_the_lock_the_run_weighs(
            self, sandbox, monkeypatch, tmp_path):
        from boost_cli.core import policy, projectlock
        policy.save({**policy.load(), "max_skills": 1})
        monkeypatch.setattr(lockfile, "installed", lambda: {"a": {}})
        monkeypatch.setattr(projectlock, "installed",
                            lambda base: {} if base == tmp_path else {"b": {}})
        skill = {"name": "s", "tap": "t"}
        full = "policy blocks installing s: max_skills limit (1) reached"
        assert store.install_policy_refusal(skill) == full
        assert store.install_policy_refusal(
            skill, scope="project", base=tmp_path) is None
        assert store.install_policy_refusal(
            skill, scope="project", base=tmp_path / "other") == full
        rule = {"name": "r", "tap": "t", "kind": "rule"}
        assert store.install_policy_refusal(rule, scope="project",
                                            base=tmp_path) == (
            "policy blocks installing r: max_skills limit (1) reached")
        assert store.install_policy_refusal(rule, existing={"r": 1}) is None
