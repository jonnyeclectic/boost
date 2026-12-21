# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Functional tests: `boost update --prune`.

A tap that drops an item between two updates used to leave a warning that
repeated on every run. `--prune` uninstalls the ones whose every copy is
still what boost wrote, and names the reason it keeps each of the rest.
Without the flag, `boost update` must do exactly what it did before; what
it says differs only in naming `--prune` on the line for an item the flag
would remove.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from boost_cli.core import paths
from boost_cli.errors import BoostError

SKILL = "brainstorming"
RULE = "house-style"
WORKFLOW = "ship-it"


def _git(tap_dir, *args):
    subprocess.run(["git", "-C", str(tap_dir), *args], check=True,
                   capture_output=True)


def _lock():
    return json.loads(paths.lockfile_path().read_text(encoding="utf-8"))


def _write_lock(lock):
    paths.lockfile_path().write_text(json.dumps(lock), encoding="utf-8")


def _flat(text):
    return " ".join(text.split())


def _shas(text):
    """The tap summary line names two commits; the rest is fixed text."""
    return re.sub(r"[0-9a-f]{7} → [0-9a-f]{7}", "OLD → NEW", text)


@pytest.fixture
def tap(boost, fixture_tap_src, tmp_path):
    """A tap named `tap` shipping one skill, one rule and one workflow, all
    three installed. Returns the tap's working tree."""
    tap_dir = tmp_path / "tap"
    shutil.copytree(fixture_tap_src, tap_dir)
    (tap_dir / "rules").mkdir()
    (tap_dir / "rules" / "house.mdc").write_text(
        "---\nname: house-style\nversion: 1.0.0\n---\n\nUse tabs.\n",
        encoding="utf-8")
    (tap_dir / "commands").mkdir()
    (tap_dir / "commands" / "ship-it.md").write_text(
        "---\ndescription: Ship it\n---\nShip the change.\n", encoding="utf-8")
    _git(tap_dir, "add", "-A")
    _git(tap_dir, "commit", "-qm", "rule and workflow")
    boost("tap", tap_dir)
    for name in (SKILL, RULE, WORKFLOW):
        boost("install", name)
    return tap_dir


def _drop(tap_dir, *rel):
    """Upstream deletes ``rel`` (default: all three items) and commits."""
    _git(tap_dir, "rm", "-rq", *(rel or ("skills/brainstorming",
                                         "rules/house.mdc",
                                         "commands/ship-it.md")))
    _git(tap_dir, "commit", "-qm", "drop")


def _materialization(kind, name, agent):
    rows = _lock()[kind][name]["materializations"]
    return next(m for m in rows if m.get("agent") == agent)


# What `boost update` prints for this scenario without `--prune`. Before the
# flag existed it was each "— leaving as-is" line alone (taken from the base
# tree, aa6b5c1c); each line now also names the command that removes the
# item, folded to the 80 columns a test pane reports. The run itself — what
# it changes, its exit code — is what it always was.
BASE_REMOVED_OUTPUT = (
    "  ✓ tap: OLD → NEW\n"
    "  ! brainstorming is no longer in tap tap — leaving as-is;\n"
    "    `boost update --prune` removes it if unmodified, or\n"
    "    `boost uninstall brainstorming`\n"
    "  ! rule house-style is no longer in tap tap — leaving as-is;\n"
    "    `boost update --prune` removes it if unmodified, or\n"
    "    `boost uninstall house-style`\n"
    "  ! workflow ship-it is no longer in tap tap — leaving as-is;\n"
    "    `boost update --prune` removes it if unmodified, or\n"
    "    `boost uninstall ship-it`\n"
    "  ✓ everything up to date\n")


class TestDefaultPathUnchanged:
    def test_update_without_prune_says_and_does_what_it_did(self, boost, tap):
        _drop(tap)
        before = _lock()
        r = boost("update")
        assert (_shas(r.out), r.err, r.rc) == (BASE_REMOVED_OUTPUT, "", 0)
        after = _lock()
        for kind, name in (("skills", SKILL), ("rules", RULE),
                           ("workflows", WORKFLOW)):
            assert after[kind][name] == before[kind][name]
        assert (paths.store_dir() / SKILL / "SKILL.md").is_file()
        assert (paths.home() / ".claude" / "commands" / "ship-it.md").is_file()

    def test_prune_with_nothing_removed_matches_a_plain_update(self, boost,
                                                               tap):
        plain = boost("update")
        pruned = boost("update", "--prune")
        assert (pruned.out, pruned.err, pruned.rc) == (plain.out, plain.err,
                                                       plain.rc)

    def test_bare_json_keeps_its_usage_error(self, boost):
        r = boost("update", "--json", expect=2)
        assert "--json is only supported with --shards" in r.err


class TestPointer:
    """The line that reports a dropped item names `--prune`, the command
    built for it, when `--prune` may act on that item — and only then."""

    def test_each_kind_names_prune_then_uninstall(self, boost, tap):
        _drop(tap)
        said = _flat(boost("update").out)
        for label, name in (("brainstorming", SKILL),
                            ("rule house-style", RULE),
                            ("workflow ship-it", WORKFLOW)):
            assert ("%s is no longer in tap tap — leaving as-is; `boost "
                    "update --prune` removes it if unmodified, or `boost "
                    "uninstall %s`" % (label, name)) in said

    def test_the_pointer_is_true(self, boost, tap):
        _drop(tap, "skills/brainstorming")
        assert "`boost update --prune`" in _flat(boost("update").out)
        r = boost("update", "--prune", "--yes")
        assert "pruned brainstorming — no longer in tap tap" in r.out
        assert SKILL not in _lock()["skills"]

    @pytest.mark.parametrize("hold", ["pin", "quarantine"])
    def test_a_held_item_is_not_pointed_at_prune(self, boost, tap, hold):
        boost(hold, SKILL)
        _drop(tap, "skills/brainstorming")
        r = boost("update")
        assert ("  ! brainstorming is no longer in tap tap — leaving as-is\n"
                in r.out)
        assert "--prune" not in r.out

    def test_a_held_items_line_is_never_folded(self, boost, tap, monkeypatch):
        # Only the line that gains the pointer is folded to the pane; a held
        # item's line is the one it always was, whatever the width.
        boost("pin", SKILL)
        _drop(tap, "skills/brainstorming", "rules/house.mdc")
        monkeypatch.setenv("COLUMNS", "40")
        r = boost("update")
        assert ("  ! brainstorming is no longer in tap tap — leaving as-is\n"
                in r.out)
        assert ("  ! rule house-style is no longer in tap tap — leaving as-is;"
                "\n" not in r.out)
        assert ("rule house-style is no longer in tap tap — leaving as-is; "
                "`boost update --prune` removes it if unmodified, or `boost "
                "uninstall house-style`") in _flat(r.out)

    def test_a_repo_skill_is_not_pointed_at_prune(self, boost, tap, tmp_path,
                                                  monkeypatch):
        repo = tmp_path / "proj"
        repo.mkdir()
        monkeypatch.chdir(repo)
        boost("uninstall", SKILL)
        boost("install", SKILL, "--local")
        _drop(tap, "skills/brainstorming")
        r = boost("update")
        assert ("  ! brainstorming (project) is no longer in tap tap — "
                "leaving as-is\n") in r.out
        assert "--prune" not in r.out

    def test_a_repo_rule_is_not_pointed_at_prune(self, boost, tap, tmp_path,
                                                 monkeypatch):
        repo = tmp_path / "proj"
        repo.mkdir()
        monkeypatch.chdir(repo)
        boost("uninstall", RULE)
        boost("install", RULE, "--scope", "project")
        _drop(tap, "rules/house.mdc")
        r = boost("update")
        assert ("  ! rule house-style is no longer in tap tap — leaving "
                "as-is\n") in r.out
        assert "--prune" not in r.out


class TestUsage:
    @pytest.mark.parametrize("argv", [("--prune", "--json"),
                                      ("--prune", "--json", "--shards")])
    def test_prune_has_no_json(self, boost, argv):
        r = boost("update", *argv, expect=2)
        assert "--prune has no --json output; run it without --json" in r.err
        assert "only supported with --shards" not in r.err

    def test_prune_refuses_shards(self, boost):
        r = boost("update", "--prune", "--shards", expect=2)
        assert ("--prune removes installed items, which --shards leaves "
                "alone") in r.err

    def test_prune_refuses_taps_only(self, boost):
        r = boost("update", "--prune", "--taps-only", expect=2)
        assert ("--prune removes installed items, which --taps-only leaves "
                "alone") in r.err


class TestPrune:
    def test_a_dropped_item_of_each_kind_is_uninstalled(self, boost, tap):
        _drop(tap)
        r = boost("update", "--prune")
        assert (_shas(r.out), r.err, r.rc) == (
            "  ✓ tap: OLD → NEW\n"
            "  ✓ pruned brainstorming — no longer in tap tap\n"
            "  ✓ pruned rule house-style — no longer in tap tap\n"
            "  ✓ pruned workflow ship-it — no longer in tap tap\n", "", 0)
        lock = _lock()
        assert SKILL not in lock["skills"]
        assert RULE not in lock.get("rules", {})
        assert WORKFLOW not in lock.get("workflows", {})
        assert not (paths.store_dir() / SKILL).exists()
        assert not (paths.home() / ".claude" / "skills" / SKILL).exists()
        assert not (paths.home() / ".claude" / "commands"
                    / "ship-it.md").exists()
        # boost created CLAUDE.md for the rule's block, so it goes with it.
        assert not (paths.home() / ".claude" / "CLAUDE.md").exists()
        # The warning that repeated on every run is gone with them.
        again = boost("update")
        assert "no longer in tap" not in again.out
        assert again.out.endswith("  ✓ everything up to date\n")

    def test_only_the_named_tap_is_pruned(self, boost, tap, fixture_tap_src,
                                          tmp_path):
        other = tmp_path / "other"
        shutil.copytree(fixture_tap_src, other)
        boost("tap", other)
        _drop(tap)
        r = boost("update", "other", "--prune")
        assert "pruned" not in r.out
        assert SKILL in _lock()["skills"]

    def test_a_declined_prompt_removes_nothing(self, boost, tap, monkeypatch):
        monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
        _drop(tap)
        r = boost("update", "--prune")
        said = _flat(r.out)
        assert "pass -y or set BOOST_ASSUME_YES=1 to skip this prompt" in said
        assert ("nothing pruned; `boost update --prune --yes` removes "
                "brainstorming, rule house-style, workflow ship-it") in said
        assert "pruned brainstorming" not in said
        assert r.rc == 0
        assert SKILL in _lock()["skills"]
        r = boost("update", "--prune", "--yes")
        assert "pruned brainstorming — no longer in tap tap" in r.out
        assert SKILL not in _lock()["skills"]

    def test_the_prompt_names_what_goes(self, boost, tap, monkeypatch):
        from boost_cli.core import output
        monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
        asked = []
        monkeypatch.setattr(output, "confirm",
                            lambda prompt, **kw: asked.append(prompt) or True)
        _drop(tap)
        boost("update", "--prune")
        assert asked == ["uninstall 3 items their taps no longer ship, every "
                         "copy unmodified: brainstorming, rule house-style, "
                         "workflow ship-it?"]
        assert SKILL not in _lock()["skills"]

    def test_a_failed_uninstall_is_named_and_fails_the_run(self, boost, tap,
                                                           monkeypatch):
        from boost_cli.core import store

        def refuse(name, **kw):
            raise BoostError("the store is read-only")
        monkeypatch.setattr(store, "uninstall", refuse)
        _drop(tap, "skills/brainstorming")
        r = boost("update", "--prune", expect=1)
        assert ("brainstorming: not pruned — the store is read-only"
                in r.out)

    def test_a_file_uninstall_keeps_is_named(self, boost, tap, monkeypatch):
        from boost_cli.core import store
        monkeypatch.setattr(store, "uninstall", lambda name, **kw: {
            "name": name, "kind": "workflow", "unlinked": [],
            "kept": [str(paths.home() / ".claude" / "commands" / "x.md")]})
        _drop(tap, "commands/ship-it.md")
        r = boost("update", "--prune")
        said = _flat(r.out)
        assert "pruned workflow ship-it — no longer in tap tap" in said
        assert ("left ~/.claude/commands/x.md in place: it was edited since "
                "boost wrote it") in said

    def test_a_dependent_is_named_before_the_removal(self, boost, tap,
                                                     monkeypatch):
        from boost_cli.core import prereq
        monkeypatch.setattr(prereq, "required_by",
                            lambda names, **kw: {SKILL: ["planner"]})
        _drop(tap, "skills/brainstorming")
        r = boost("update", "--prune")
        assert ("brainstorming is required by planner, which stays installed "
                "without it") in _flat(r.out)


class TestKept:
    """One test per reason an item the tap dropped is not pruned."""

    def test_pinned(self, boost, tap):
        boost("pin", SKILL)
        _drop(tap, "skills/brainstorming")
        r = boost("update", "--prune")
        assert ("brainstorming is no longer in tap tap — not pruned: it is "
                "pinned; `boost unpin brainstorming` lets `boost update "
                "--prune` remove it") in _flat(r.out)
        assert SKILL in _lock()["skills"]
        boost("unpin", SKILL)
        r = boost("update", "--prune")
        assert "pruned brainstorming — no longer in tap tap" in r.out
        assert SKILL not in _lock()["skills"]

    def test_quarantined(self, boost, tap):
        boost("quarantine", SKILL)
        _drop(tap, "skills/brainstorming")
        r = boost("update", "--prune")
        assert ("brainstorming is no longer in tap tap — not pruned: it is "
                "quarantined; `boost uninstall brainstorming` removes it"
                ) in _flat(r.out)
        assert SKILL in _lock()["skills"]
        boost("uninstall", SKILL)
        assert SKILL not in _lock()["skills"]

    def test_an_edited_skill(self, boost, tap):
        md = paths.store_dir() / SKILL / "SKILL.md"
        md.write_text(md.read_text(encoding="utf-8") + "\nmine\n",
                      encoding="utf-8")
        _drop(tap, "skills/brainstorming")
        r = boost("update", "--prune")
        assert ("brainstorming is no longer in tap tap — not pruned: its copy "
                "has local edits; `boost uninstall brainstorming` removes it "
                "anyway") in _flat(r.out)
        assert md.read_text(encoding="utf-8").endswith("\nmine\n")
        boost("uninstall", SKILL)
        assert not md.parent.exists()
        assert SKILL not in _lock()["skills"]

    def test_an_edited_rule(self, boost, tap):
        path = Path(_materialization("rules", RULE, "cursor")["path"])
        path.write_text(path.read_text(encoding="utf-8") + "\nmine\n",
                        encoding="utf-8")
        _drop(tap, "rules/house.mdc")
        r = boost("update", "--prune")
        assert ("rule house-style is no longer in tap tap — not pruned: its "
                "copy has local edits; `boost uninstall house-style` removes "
                "the unedited copies and leaves the edited ones "
                "in place") in _flat(r.out)
        assert RULE in _lock()["rules"]
        unedited = Path(_materialization("rules", RULE, "windsurf")["path"])
        boost("uninstall", RULE)
        assert path.is_file()
        assert not unedited.exists()
        assert RULE not in _lock().get("rules", {})

    def test_an_edited_workflow(self, boost, tap):
        cmd = paths.home() / ".claude" / "commands" / "ship-it.md"
        cmd.write_text(cmd.read_text(encoding="utf-8") + "mine\n",
                       encoding="utf-8")
        _drop(tap, "commands/ship-it.md")
        r = boost("update", "--prune")
        assert ("workflow ship-it is no longer in tap tap — not pruned: its "
                "copy has local edits; `boost uninstall ship-it` removes "
                "the unedited copies and leaves the edited ones "
                "in place") in _flat(r.out)
        assert cmd.is_file()
        boost("uninstall", WORKFLOW)
        assert cmd.read_text(encoding="utf-8").endswith("mine\n")
        assert WORKFLOW not in _lock().get("workflows", {})

    def test_a_row_without_a_digest(self, boost, tap):
        lock = _lock()
        del lock["skills"][SKILL]["sha256"]
        _write_lock(lock)
        _drop(tap, "skills/brainstorming")
        r = boost("update", "--prune")
        assert ("brainstorming is no longer in tap tap — not pruned: boost "
                "cannot confirm its copy is unmodified; `boost uninstall "
                "brainstorming` removes it") in _flat(r.out)
        assert (paths.store_dir() / SKILL).is_dir()
        boost("uninstall", SKILL)
        assert not (paths.store_dir() / SKILL).exists()

    def test_its_file_is_still_in_the_tap(self, boost, tap):
        # Upstream renamed it in the frontmatter: the catalogue has no row
        # called brainstorming, and the SKILL.md it came from is still there.
        md = tap / "skills" / "brainstorming" / "SKILL.md"
        md.write_text(md.read_text(encoding="utf-8").replace(
            "name: brainstorming", "name: ideation"), encoding="utf-8")
        _git(tap, "commit", "-aqm", "rename")
        r = boost("update", "--prune")
        assert ("brainstorming is no longer in tap tap — not pruned: the file "
                "it was installed from is still in the tap, so it may only "
                "have been renamed; `boost uninstall brainstorming` removes "
                "it") in _flat(r.out)
        assert SKILL in _lock()["skills"]
        boost("uninstall", SKILL)
        assert SKILL not in _lock()["skills"]

    def test_a_repo_skill(self, boost, tap, tmp_path, monkeypatch):
        repo = tmp_path / "proj"
        repo.mkdir()
        monkeypatch.chdir(repo)
        boost("uninstall", SKILL)
        boost("install", SKILL, "--local")
        _drop(tap, "skills/brainstorming")
        r = boost("update", "--prune")
        assert ("brainstorming (project) is no longer in tap tap — not "
                "pruned: it is installed in a repo; `boost uninstall --local "
                "brainstorming` there removes it") in _flat(r.out)
        assert "pruned brainstorming" not in r.out
        assert any(repo.rglob("brainstorming"))
        boost("uninstall", "--local", SKILL)
        assert not any(repo.rglob("brainstorming"))

    def test_a_repo_rule(self, boost, tap, tmp_path, monkeypatch):
        repo = tmp_path / "proj"
        repo.mkdir()
        monkeypatch.chdir(repo)
        boost("uninstall", RULE)
        boost("install", RULE, "--scope", "project")
        _drop(tap, "rules/house.mdc")
        r = boost("update", "--prune")
        assert ("rule house-style is no longer in tap tap — not pruned: it is "
                "installed in a repo; `boost uninstall house-style` removes "
                "it") in _flat(r.out)
        assert (repo / ".cursor" / "rules" / "house-style.mdc").is_file()
        boost("uninstall", RULE)
        assert not (repo / ".cursor" / "rules" / "house-style.mdc").exists()
        assert RULE not in _lock().get("rules", {})

    def test_a_renamed_workflow_keeps_its_own_message(self, boost, tap):
        # The tap still ships the file, catalogued under a new name: that is
        # `renamed_message`'s case, never a prune candidate.
        lock = _lock()
        lock["workflows"]["ship-it.old"] = lock["workflows"].pop(WORKFLOW)
        _write_lock(lock)
        r = boost("update", "--prune")
        said = _flat(r.out)
        assert ("workflow ship-it.old is catalogued as ship-it by tap tap now "
                "— leaving as-is") in said
        assert "pruned" not in said
        assert "ship-it.old" in _lock()["workflows"]


def _rev(repo, rev="HEAD"):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", rev],
                          check=True, capture_output=True,
                          text=True).stdout.strip()


def _retarget(sha):
    """What `boost update --shards` does to a tap its manifest names at
    ``sha``: check the commit out, pin it, rescan the catalogue."""
    from boost_cli.core import catalog, registry
    registry.retarget("tap", sha)
    catalog.rebuild_tap(registry.get("tap"))


def _clone():
    from boost_cli.core import registry
    return registry.get("tap").path


def _shallow():
    """Cut the tap's clone to depth 1, as every GitHub tap is: a local
    path clones complete, and its history would answer what a real tap's
    cannot."""
    _git(_clone(), "fetch", "-q", "--depth", "1", "origin")
    assert (_clone() / ".git" / "shallow").is_file()


def _behind(label, name, pin, commit):
    return ("%s is no longer in tap tap — not pruned: tap tap is pinned at "
            "%s, which its clone cannot show descends from %s, the commit it "
            "was installed from; `boost update --force tap` moves the tap to "
            "its latest commit and drops the pin"
            % (label, pin[:7], commit[:7]))


class TestPinnedBehindTheInstall:
    """A tap pinned at a commit older than the one an item came from: the
    item is missing from the checkout, not from upstream."""

    def test_the_shard_route_holds_and_force_restores(self, boost, tap):
        installed = _rev(tap)
        old = _rev(tap, "HEAD~1")         # before the rule and workflow
        _retarget(old)
        r = boost("update", "--prune")
        said = _flat(r.out)
        assert _behind("rule house-style", RULE, old, installed) in said
        assert _behind("workflow ship-it", WORKFLOW, old, installed) in said
        assert "pruned" not in said.replace("not pruned", "")
        assert r.rc == 0
        lock = _lock()
        assert RULE in lock["rules"] and WORKFLOW in lock["workflows"]
        # The remedy it names: the tap moves, the items are shipped again.
        boost("update", "--force")
        r = boost("update", "--prune")
        assert "no longer in tap" not in r.out
        assert RULE in _lock()["rules"]
        assert WORKFLOW in _lock()["workflows"]

    def test_the_cli_route_holds(self, boost, tap):
        installed = _rev(tap)
        old = _rev(tap, "HEAD~1")
        boost("untap", "tap", "--yes")
        boost("tap", tap, "--at", old)
        r = boost("update", "--prune")
        assert _behind("rule house-style", RULE, old,
                       installed) in _flat(r.out)
        assert RULE in _lock()["rules"]

    def test_a_shallow_pinned_clone_holds(self, boost, tap):
        installed = _rev(tap)
        old = _rev(tap, "HEAD~1")
        _shallow()
        _retarget(old)
        r = boost("update", "--prune")
        assert _behind("rule house-style", RULE, old,
                       installed) in _flat(r.out)
        assert RULE in _lock()["rules"]

    def test_a_pin_past_a_real_removal_still_prunes(self, boost, tap):
        # The pin alone decides nothing: pinned at a commit after the
        # install, an item that commit lacks was dropped upstream.
        _drop(tap, "rules/house.mdc")
        _retarget(_rev(tap))
        r = boost("update", "--prune")
        assert "pruned rule house-style — no longer in tap tap" in r.out
        assert RULE not in _lock().get("rules", {})

    def test_a_row_without_a_commit_is_judged_as_before(self, boost, tap):
        # Rows older than the `commit` field never say where they came from,
        # and holding all of them would end prune for every early install.
        lock = _lock()
        del lock["rules"][RULE]["commit"]
        _write_lock(lock)
        _retarget(_rev(tap, "HEAD~1"))
        r = boost("update", "--prune")
        assert "pruned rule house-style — no longer in tap tap" in r.out

    def test_a_shallow_unpinned_clone_still_prunes(self, boost, tap):
        # After a depth-1 fetch the install commit is no ancestor git can
        # see, though it is one upstream. Unpinned, the clone sits on
        # upstream's own HEAD, which is the answer prune wants.
        _shallow()
        _drop(tap)
        r = boost("update", "--prune")
        assert (_shas(r.out), r.err, r.rc) == (
            "  ✓ tap: OLD → NEW\n"
            "  ✓ pruned brainstorming — no longer in tap tap\n"
            "  ✓ pruned rule house-style — no longer in tap tap\n"
            "  ✓ pruned workflow ship-it — no longer in tap tap\n", "", 0)

    def test_update_without_prune_is_unchanged(self, boost, tap):
        old = _rev(tap, "HEAD~1")
        _retarget(old)
        r = boost("update")
        # Plain `update` as it is without the holds (the base tree plus the
        # removed-upstream hint): the holds must not change it.
        assert (r.out, r.err, r.rc) == (
            "  ✓ tap: pinned at %s (skipped)\n"
            "  1 tap pinned and left alone — `boost update --force` moves it "
            "too, dropping its pin\n"
            "  ! rule house-style is no longer in tap tap — leaving as-is;\n"
            "    `boost update --prune` removes it if unmodified, or\n"
            "    `boost uninstall house-style`\n"
            "  ! workflow ship-it is no longer in tap tap — leaving as-is;\n"
            "    `boost update --prune` removes it if unmodified, or\n"
            "    `boost uninstall ship-it`\n"
            "  ✓ nothing to refresh — all taps pinned\n" % old[:7], "", 0)


STYLE = "---\ndescription: Style guide\n---\n\nUse spaces.\n"


@pytest.fixture
def renamed(boost, tap):
    """`tap` plus rule `style`, named by its file, installed. Returns the
    tap's working tree."""
    (tap / "rules" / "style.mdc").write_text(STYLE, encoding="utf-8")
    _git(tap, "add", "-A")
    _git(tap, "commit", "-qm", "style")
    boost("update")
    boost("install", "style")
    return tap


def _rename_all(tap_dir):
    """Upstream moves all three files under new names, bytes unchanged
    but for the skill's own `name`."""
    _git(tap_dir, "mv", "rules/style.mdc", "rules/code-style.mdc")
    _git(tap_dir, "mv", "commands/ship-it.md", "commands/ship.md")
    _git(tap_dir, "mv", "skills/brainstorming", "skills/ideation")
    md = tap_dir / "skills" / "ideation" / "SKILL.md"
    md.write_text(md.read_text(encoding="utf-8").replace(
        "name: brainstorming", "name: ideation"), encoding="utf-8")
    _git(tap_dir, "commit", "-aqm", "rename")


def _renamed_msg(label, name, kind, now, flag=""):
    return ("%s is no longer in tap tap — not pruned: the tap ships it as %s "
            "%s now; `boost uninstall %s%s`, then `boost install tap:%s`, "
            "switches to it" % (label, kind, now, name, flag, now))


class TestRenamedUpstream:
    def test_each_kind_is_held_and_names_its_successor(self, boost, renamed):
        _rename_all(renamed)
        r = boost("update", "--prune")
        said = _flat(r.out)
        assert _renamed_msg("brainstorming", SKILL, "skill",
                            "ideation") in said
        assert _renamed_msg("rule style", "style", "rule",
                            "code-style") in said
        assert _renamed_msg("workflow ship-it", WORKFLOW, "workflow",
                            "ship") in said
        assert "pruned" not in said.replace("not pruned", "")
        lock = _lock()
        assert SKILL in lock["skills"]
        assert "style" in lock["rules"]
        assert WORKFLOW in lock["workflows"]

    def test_the_named_commands_switch_to_it(self, boost, renamed):
        _rename_all(renamed)
        boost("update", "--prune")
        boost("uninstall", "style")
        boost("install", "tap:code-style")
        assert "code-style" in _lock()["rules"]
        assert "style" not in _lock()["rules"]

    def test_a_rule_that_became_a_skill_is_held(self, boost, renamed):
        (renamed / "skills" / "style").mkdir()
        (renamed / "skills" / "style" / "SKILL.md").write_text(
            STYLE, encoding="utf-8")
        _git(renamed, "rm", "-q", "rules/style.mdc")
        _git(renamed, "add", "-A")
        _git(renamed, "commit", "-qm", "now a skill")
        r = boost("update", "--prune")
        assert _renamed_msg("rule style", "style", "skill", "style",
                            " --kind rule") in _flat(r.out)
        assert "style" in _lock()["rules"]
        boost("uninstall", "style", "--kind", "rule")
        boost("install", "tap:style")
        assert "style" in _lock()["skills"]

    def test_a_repo_skill_switches_in_its_repo(self, boost, renamed,
                                              tmp_path, monkeypatch):
        repo = tmp_path / "proj"
        repo.mkdir()
        monkeypatch.chdir(repo)
        boost("uninstall", SKILL)
        boost("install", SKILL, "--local")
        _rename_all(renamed)
        r = boost("update", "--prune")
        assert ("brainstorming (project) is no longer in tap tap — not "
                "pruned: the tap ships it as skill ideation now; in its repo, "
                "`boost uninstall --local brainstorming`, then `boost install "
                "tap:ideation --local`, switches to it") in _flat(r.out)
        boost("uninstall", "--local", SKILL)
        boost("install", "tap:ideation", "--local")
        assert any(repo.rglob("ideation/SKILL.md"))
        assert not any(repo.rglob("brainstorming"))
        assert "ideation" not in _lock()["skills"]

    def test_a_repo_rule_switches_in_its_repo(self, boost, renamed, tmp_path,
                                             monkeypatch):
        repo = tmp_path / "proj"
        repo.mkdir()
        monkeypatch.chdir(repo)
        boost("uninstall", "style")
        boost("install", "style", "--scope", "project")
        _rename_all(renamed)
        r = boost("update", "--prune")
        assert ("rule style is no longer in tap tap — not pruned: the tap "
                "ships it as rule code-style now; in its repo, `boost "
                "uninstall style`, then `boost install tap:code-style "
                "--local`, switches to it") in _flat(r.out)
        boost("uninstall", "style")
        boost("install", "tap:code-style", "--local")
        assert (repo / ".cursor" / "rules" / "code-style.mdc").is_file()
        assert not (repo / ".cursor" / "rules" / "style.mdc").exists()

    def test_an_edited_successor_is_no_rename(self, boost, renamed):
        # Different bytes are a different item: the old one went.
        _git(renamed, "mv", "rules/style.mdc", "rules/code-style.mdc")
        (renamed / "rules" / "code-style.mdc").write_text(
            STYLE + "And tabs.\n", encoding="utf-8")
        _git(renamed, "commit", "-aqm", "rewrite")
        r = boost("update", "--prune")
        assert "pruned rule style — no longer in tap tap" in r.out

    def test_update_without_prune_is_unchanged(self, boost, renamed):
        _rename_all(renamed)
        r = boost("update")
        assert (_shas(r.out), r.err, r.rc) == (
            "  ✓ tap: OLD → NEW\n"
            "  ! brainstorming is no longer in tap tap — leaving as-is;\n"
            "    `boost update --prune` removes it if unmodified, or\n"
            "    `boost uninstall brainstorming`\n"
            "  ! rule style is no longer in tap tap — leaving as-is; "
            "`boost update --prune`\n"
            "    removes it if unmodified, or `boost uninstall style`\n"
            "  ! workflow ship-it is no longer in tap tap — leaving as-is;\n"
            "    `boost update --prune` removes it if unmodified, or\n"
            "    `boost uninstall ship-it`\n"
            "  ✓ everything up to date\n", "", 0)

    def test_update_without_prune_is_unchanged_for_a_kind_change(
            self, boost, renamed):
        (renamed / "skills" / "style").mkdir()
        (renamed / "skills" / "style" / "SKILL.md").write_text(
            STYLE, encoding="utf-8")
        _git(renamed, "rm", "-q", "rules/style.mdc")
        _git(renamed, "add", "-A")
        _git(renamed, "commit", "-qm", "now a skill")
        r = boost("update")
        assert (_shas(r.out), r.err, r.rc) == (
            "  ✓ tap: OLD → NEW\n"
            "  ! rule style is no longer in tap tap — leaving as-is; "
            "`boost update --prune`\n"
            "    removes it if unmodified, or `boost uninstall style`\n"
            "  ✓ everything up to date\n", "", 0)
