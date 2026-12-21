# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: the decision behind `boost update --prune`.

``staleness.prunable`` is pure, so every reason and the order between them is
pinned here. ``integrity.prune_copy_state`` and ``catalog.lock_source_present``
read the disk, against a sandboxed HOME, because "unmodified" must be proved
from the bytes rather than assumed from an absence of evidence.
"""
from __future__ import annotations

import hashlib

import pytest

from boost_cli.core import catalog, integrity, paths, rules, staleness, util


def _ok(**over):
    """The keyword arguments of an item that qualifies, with ``over`` applied."""
    kw = {"configured": True, "cloned": True, "behind": False,
          "shipped": False, "renamed": False, "project": False,
          "copy": staleness.COPY_UNMODIFIED}
    kw.update(over)
    return kw


class TestPrunable:
    def test_an_unmodified_removed_item_qualifies(self):
        assert staleness.prunable({}, **_ok()) == (
            True, staleness.OUTDATED_REMOVED_UPSTREAM)

    @pytest.mark.parametrize(("over", "entry", "reason"), [
        ({"configured": False}, {}, staleness.PRUNE_NOT_CONFIGURED),
        ({"cloned": False}, {}, staleness.PRUNE_NOT_CLONED),
        ({"behind": True}, {}, staleness.PRUNE_BEHIND),
        ({"shipped": True}, {}, staleness.PRUNE_SHIPPED),
        ({"renamed": True}, {}, staleness.PRUNE_RENAMED),
        ({"project": True}, {}, staleness.PRUNE_PROJECT),
        ({}, {"pinned": True}, staleness.PRUNE_PINNED),
        ({}, {"quarantined": True}, staleness.PRUNE_QUARANTINED),
        ({"copy": staleness.COPY_MODIFIED}, {}, staleness.PRUNE_EDITED),
        ({"copy": staleness.COPY_UNVERIFIABLE}, {},
         staleness.PRUNE_UNVERIFIED),
    ])
    def test_each_failed_condition_is_its_own_reason(self, over, entry,
                                                     reason):
        assert staleness.prunable(entry, **_ok(**over)) == (False, reason)

    def test_an_unknown_copy_state_never_qualifies(self):
        # Only a positive "unmodified" lets an item go: anything else the
        # caller hands in is no proof the copy is boost's.
        assert staleness.prunable({}, **_ok(copy="")) == (
            False, staleness.PRUNE_UNVERIFIED)

    def test_precedence_runs_tap_then_upstream_then_holds_then_copy(self):
        everything = _ok(configured=False, cloned=False, behind=True,
                         shipped=True, renamed=True, project=True,
                         copy=staleness.COPY_MODIFIED)
        held = {"pinned": True, "quarantined": True}
        order = [("configured", staleness.PRUNE_NOT_CONFIGURED),
                 ("cloned", staleness.PRUNE_NOT_CLONED),
                 ("behind", staleness.PRUNE_BEHIND),
                 ("shipped", staleness.PRUNE_SHIPPED),
                 ("renamed", staleness.PRUNE_RENAMED),
                 ("project", staleness.PRUNE_PROJECT),
                 ("pinned", staleness.PRUNE_PINNED),
                 ("quarantined", staleness.PRUNE_QUARANTINED),
                 ("copy", staleness.PRUNE_EDITED)]
        for key, reason in order:
            assert staleness.prunable(held, **everything) == (False, reason)
            if key in held:
                held[key] = False
            else:
                everything[key] = _ok()[key]
        assert staleness.prunable(held, **everything) == (
            True, staleness.OUTDATED_REMOVED_UPSTREAM)

    @pytest.mark.parametrize("project", [False, True])
    @pytest.mark.parametrize("pinned", [False, True])
    @pytest.mark.parametrize("quarantined", [False, True])
    def test_prune_offered_agrees_with_prunable(self, project, pinned,
                                                quarantined):
        # The hints offer `--prune` from the holds alone; with the tap and
        # the bytes favourable, `prunable` must reach the same answer, or a
        # hint names a command that keeps the very item it pointed at.
        entry = {"pinned": pinned, "quarantined": quarantined}
        offered = staleness.prune_offered(entry, project=project)
        assert offered is (not (project or pinned or quarantined))
        assert offered is staleness.prunable(entry,
                                             **_ok(project=project))[0]

    def test_prune_offered_reads_a_bare_row_as_unheld(self):
        assert staleness.prune_offered({}, project=False) is True
        assert staleness.prune_offered({}, project=True) is False

    def test_reason_constants_are_distinct_words(self):
        reasons = [staleness.PRUNE_NOT_CONFIGURED, staleness.PRUNE_NOT_CLONED,
                   staleness.PRUNE_BEHIND,
                   staleness.PRUNE_SHIPPED, staleness.PRUNE_RENAMED,
                   staleness.PRUNE_PROJECT, staleness.PRUNE_PINNED,
                   staleness.PRUNE_QUARANTINED, staleness.PRUNE_EDITED,
                   staleness.PRUNE_UNVERIFIED]
        assert reasons == ["tap not configured", "tap not cloned",
                           "tap behind its install", "still shipped",
                           "renamed upstream",
                           "installed in a repo", "pinned", "quarantined",
                           "local edits", "copy unverified"]
        copies = {staleness.COPY_UNMODIFIED, staleness.COPY_MODIFIED,
                  staleness.COPY_UNVERIFIABLE}
        assert copies == {"unmodified", "modified", "unverifiable"}


class TestPruneHoldMessage:
    @pytest.mark.parametrize(("reason", "tail"), [
        (staleness.PRUNE_NOT_CONFIGURED,
         "tap t is not configured; `boost uninstall x` removes it"),
        (staleness.PRUNE_NOT_CLONED,
         "tap t has no clone to confirm it is gone; `boost update t` "
         "clones it"),
        (staleness.PRUNE_SHIPPED,
         "the file it was installed from is still in the tap, so it may only "
         "have been renamed; `boost uninstall x` removes it"),
        (staleness.PRUNE_RENAMED,
         "the tap catalogues its file under another name; `boost uninstall "
         "x` removes it"),
        (staleness.PRUNE_PINNED,
         "it is pinned; `boost unpin x` lets `boost update --prune` remove "
         "it"),
        (staleness.PRUNE_QUARANTINED,
         "it is quarantined; `boost uninstall x` removes it"),
        (staleness.PRUNE_EDITED,
         "its copy has local edits; `boost uninstall x` removes it anyway"),
        (staleness.PRUNE_UNVERIFIED,
         "boost cannot confirm its copy is unmodified; `boost uninstall x` "
         "removes it"),
    ])
    def test_each_reason_names_its_remedy(self, reason, tail):
        assert staleness.prune_hold_message("skill", "x", "x", "t", reason) == (
            "x is no longer in tap t — not pruned: " + tail)

    @pytest.mark.parametrize("kind", ["rule", "workflow"])
    def test_an_edited_rule_or_workflow_keeps_its_edits_on_uninstall(
            self, kind):
        # Uninstall leaves an edited rule or workflow file (or CLAUDE.md
        # block) in place, so "removes it anyway" would be untrue there.
        assert staleness.prune_hold_message(
            kind, "%s house" % kind, "house", "t",
            staleness.PRUNE_EDITED) == (
            "%s house is no longer in tap t — not pruned: its copy has local "
            "edits; `boost uninstall house` removes the unedited copies and "
            "leaves the edited ones in place" % kind)

    def test_a_tap_pinned_behind_names_the_pin_and_force(self):
        # Pinned at a commit older than the one the item came from: the
        # clone cannot say whether upstream dropped it, so prune does not
        # either. `--force` moves the tap, and drops the pin with it.
        assert staleness.prune_hold_message(
            "skill", "alpha", "alpha", "tapB", staleness.PRUNE_BEHIND,
            pin="9f4157b" + "0" * 33, commit="41b9ae2" + "1" * 33) == (
            "alpha is no longer in tap tapB — not pruned: tap tapB is pinned "
            "at 9f4157b, which its clone cannot show descends from 41b9ae2, "
            "the commit it was installed from; `boost update --force tapB` "
            "moves the tap to its latest commit and drops the pin")

    def test_an_unpinned_tap_behind_has_no_pin_to_name(self):
        # A complete clone whose history lost the install commit (upstream
        # rewrote it): nothing to unpin, so the remedy is the removal.
        assert staleness.prune_hold_message(
            "rule", "rule style", "style", "t", staleness.PRUNE_BEHIND,
            commit="41b9ae2" + "1" * 33) == (
            "rule style is no longer in tap t — not pruned: the history in "
            "tap t's clone does not include 41b9ae2, the commit it was "
            "installed from; `boost uninstall style` removes it")

    def test_a_rename_names_its_successor(self):
        assert staleness.prune_hold_message(
            "rule", "rule style", "style", "t", staleness.PRUNE_RENAMED,
            successor=("rule", "code-style")) == (
            "rule style is no longer in tap t — not pruned: the tap ships it "
            "as rule code-style now; `boost uninstall style`, then `boost "
            "install t:code-style`, switches to it")

    def test_a_kind_change_names_the_kind_to_uninstall(self):
        # The new item shares the name, so the old one is picked by kind.
        assert staleness.prune_hold_message(
            "rule", "rule style", "style", "t", staleness.PRUNE_RENAMED,
            successor=("skill", "style")) == (
            "rule style is no longer in tap t — not pruned: the tap ships it "
            "as skill style now; `boost uninstall style --kind rule`, then "
            "`boost install t:style`, switches to it")

    def test_a_repo_skill_switches_in_its_repo(self):
        # A user-scope install would move it out of the repo it was in.
        assert staleness.prune_hold_message(
            "skill", "b (project)", "b", "t", staleness.PRUNE_RENAMED,
            successor=("skill", "b-ng"), local=True) == (
            "b (project) is no longer in tap t — not pruned: the tap ships it "
            "as skill b-ng now; in its repo, `boost uninstall --local b`, "
            "then `boost install t:b-ng --local`, switches to it")

    def test_a_repo_rule_switches_in_its_repo(self):
        # Its row is in the user lock, which bare `uninstall` reads.
        assert staleness.prune_hold_message(
            "rule", "rule style", "style", "t", staleness.PRUNE_RENAMED,
            successor=("skill", "style"), local=True) == (
            "rule style is no longer in tap t — not pruned: the tap ships it "
            "as skill style now; in its repo, `boost uninstall style --kind "
            "rule`, then `boost install t:style --local`, switches to it")

    def test_a_repo_skill_is_removed_from_its_repo(self):
        assert staleness.prune_hold_message(
            "skill", "x (project)", "x", "t", staleness.PRUNE_PROJECT) == (
            "x (project) is no longer in tap t — not pruned: it is installed "
            "in a repo; `boost uninstall --local x` there removes it")

    @pytest.mark.parametrize("kind", ["rule", "workflow"])
    def test_a_repo_rule_or_workflow_is_removed_from_the_user_lock(self, kind):
        # `uninstall --local` refuses a rule or workflow: their rows are in
        # the user lock, which bare `uninstall` reads.
        assert staleness.prune_hold_message(
            kind, "%s x" % kind, "x", "t", staleness.PRUNE_PROJECT) == (
            "%s x is no longer in tap t — not pruned: it is installed in a "
            "repo; `boost uninstall x` removes it" % kind)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class TestPruneCopyStateSkill:
    def _store(self, name="s"):
        d = paths.store_dir() / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text("---\nname: s\n---\nbody\n",
                                    encoding="utf-8")
        return d

    def test_an_intact_copy_is_unmodified(self, sandbox):
        d = self._store()
        entry = {"sha256": util.sha256_dir(d)}
        assert integrity.prune_copy_state("skill", "s", entry) == (
            staleness.COPY_UNMODIFIED)

    def test_an_edited_copy_is_modified(self, sandbox):
        d = self._store()
        entry = {"sha256": util.sha256_dir(d)}
        (d / "SKILL.md").write_text("edited\n", encoding="utf-8")
        assert integrity.prune_copy_state("skill", "s", entry) == (
            staleness.COPY_MODIFIED)

    def test_a_row_without_a_digest_is_unverifiable(self, sandbox):
        self._store()
        assert integrity.prune_copy_state("skill", "s", {}) == (
            staleness.COPY_UNVERIFIABLE)

    def test_a_missing_copy_is_unverifiable(self, sandbox):
        assert integrity.prune_copy_state(
            "skill", "s", {"sha256": "a" * 64}) == staleness.COPY_UNVERIFIABLE


class TestPruneCopyStateMaterialized:
    def test_every_present_file_matching_is_unmodified(self, sandbox, tmp_path):
        a, b = tmp_path / "a.mdc", tmp_path / "b.md"
        a.write_text("one\n", encoding="utf-8")
        b.write_text("two\n", encoding="utf-8")
        entry = {"materializations": [
            # Gone already: nothing there to lose, so it decides nothing.
            {"path": str(tmp_path / "gone.md"), "sha256": _sha("x")},
            {"path": str(a), "sha256": _sha("one\n")},
            {"path": str(b), "sha256": _sha("two\n")}]}
        assert integrity.prune_copy_state("rule", "r", entry) == (
            staleness.COPY_UNMODIFIED)

    def test_a_gone_file_does_not_end_the_walk(self, sandbox, tmp_path):
        b = tmp_path / "b.md"
        b.write_text("edited\n", encoding="utf-8")
        entry = {"materializations": [
            {"path": str(tmp_path / "gone.md"), "sha256": _sha("x")},
            {"path": str(b), "sha256": _sha("two\n")}]}
        assert integrity.prune_copy_state("rule", "r", entry) == (
            staleness.COPY_MODIFIED)

    def test_one_edited_file_is_modified(self, sandbox, tmp_path):
        a, b = tmp_path / "a.mdc", tmp_path / "b.md"
        a.write_text("one\n", encoding="utf-8")
        b.write_text("edited\n", encoding="utf-8")
        entry = {"materializations": [
            {"path": str(a), "sha256": _sha("one\n")},
            {"path": str(b), "sha256": _sha("two\n")}]}
        assert integrity.prune_copy_state("workflow", "w", entry) == (
            staleness.COPY_MODIFIED)

    def test_an_edit_outranks_an_unverifiable_row(self, sandbox, tmp_path):
        a, b = tmp_path / "a.mdc", tmp_path / "b.md"
        a.write_text("one\n", encoding="utf-8")
        b.write_text("edited\n", encoding="utf-8")
        entry = {"materializations": [
            {"path": str(a)},
            {"path": str(b), "sha256": _sha("two\n")}]}
        assert integrity.prune_copy_state("workflow", "w", entry) == (
            staleness.COPY_MODIFIED)

    def test_a_present_file_without_a_digest_is_unverifiable(self, sandbox,
                                                            tmp_path):
        # Uninstall deletes a file whose row has no sha unchecked; prune must
        # not, since nothing says the bytes are boost's.
        a = tmp_path / "a.mdc"
        a.write_text("one\n", encoding="utf-8")
        entry = {"materializations": [
            {"path": str(a), "sha256": _sha("one\n")},
            {"path": str(tmp_path / "b.md")}]}
        (tmp_path / "b.md").write_text("two\n", encoding="utf-8")
        assert integrity.prune_copy_state("rule", "r", entry) == (
            staleness.COPY_UNVERIFIABLE)

    def test_nothing_present_is_unverifiable(self, sandbox, tmp_path):
        entry = {"materializations": [
            {"path": str(tmp_path / "gone.md"), "sha256": _sha("x")}]}
        assert integrity.prune_copy_state("rule", "r", entry) == (
            staleness.COPY_UNVERIFIABLE)
        assert integrity.prune_copy_state("rule", "r", {}) == (
            staleness.COPY_UNVERIFIABLE)

    def test_an_unreadable_path_is_unverifiable(self, sandbox, tmp_path):
        (tmp_path / "adir").mkdir()
        a = tmp_path / "a.md"
        a.write_text("one\n", encoding="utf-8")
        entry = {"materializations": [
            {"path": str(tmp_path / "adir"), "sha256": _sha("x")},
            {"path": str(a), "sha256": _sha("one\n")}]}
        assert integrity.prune_copy_state("rule", "r", entry) == (
            staleness.COPY_UNVERIFIABLE)

    def test_an_unreadable_path_does_not_end_the_walk(self, sandbox,
                                                      tmp_path):
        (tmp_path / "adir").mkdir()
        b = tmp_path / "b.md"
        b.write_text("edited\n", encoding="utf-8")
        entry = {"materializations": [
            {"path": str(tmp_path / "adir"), "sha256": _sha("x")},
            {"path": str(b), "sha256": _sha("two\n")}]}
        assert integrity.prune_copy_state("rule", "r", entry) == (
            staleness.COPY_MODIFIED)

    def test_a_row_without_a_path_is_unverifiable(self, sandbox, tmp_path,
                                                  monkeypatch):
        # No path names no file: read as the working directory, which is no
        # copy of anything, so it proves nothing either way.
        monkeypatch.chdir(tmp_path)
        a = tmp_path / "a.md"
        a.write_text("one\n", encoding="utf-8")
        entry = {"materializations": [
            {"sha256": _sha("one\n")},
            {"path": str(a), "sha256": _sha("one\n")}]}
        assert integrity.prune_copy_state("rule", "r", entry) == (
            staleness.COPY_UNVERIFIABLE)

    def test_bytes_that_are_not_utf8_are_modified(self, sandbox, tmp_path):
        a = tmp_path / "a.md"
        a.write_bytes(b"\xff\xfe\x00bad")
        entry = {"materializations": [{"path": str(a), "sha256": _sha("x")}]}
        assert integrity.prune_copy_state("workflow", "w", entry) == (
            staleness.COPY_MODIFIED)

    def _claude(self, tmp_path, *bodies, extra=""):
        text = "# mine\n"
        for body in bodies:
            start, end = rules.markers("r")
            text += "\n%s\n%s\n%s\n" % (start, body, end)
        p = tmp_path / "CLAUDE.md"
        p.write_text(text + extra, encoding="utf-8")
        return p

    def test_a_claude_block_is_judged_by_its_body(self, sandbox, tmp_path):
        p = self._claude(tmp_path, "Use tabs.")
        row = {"path": str(p), "mode": rules.MODE_CLAUDE,
               "sha256": _sha("Use tabs.")}
        assert integrity.prune_copy_state(
            "rule", "r", {"materializations": [row]}) == (
            staleness.COPY_UNMODIFIED)

    def test_a_second_edited_block_is_modified(self, sandbox, tmp_path):
        p = self._claude(tmp_path, "Use tabs.", "Use spaces.")
        row = {"path": str(p), "mode": rules.MODE_CLAUDE,
               "sha256": _sha("Use tabs.")}
        assert integrity.prune_copy_state(
            "rule", "r", {"materializations": [row]}) == (
            staleness.COPY_MODIFIED)

    def test_a_damaged_block_is_modified(self, sandbox, tmp_path):
        # Uninstall refuses a damaged block, so it is never boost's to strip.
        start, _end = rules.markers("r")
        p = tmp_path / "CLAUDE.md"
        p.write_text("# mine\n%s\nUse tabs.\n" % start, encoding="utf-8")
        row = {"path": str(p), "mode": rules.MODE_CLAUDE,
               "sha256": _sha("Use tabs.")}
        assert integrity.prune_copy_state(
            "rule", "r", {"materializations": [row]}) == (
            staleness.COPY_MODIFIED)

    def test_a_context_file_without_the_block_decides_nothing(self, sandbox,
                                                              tmp_path):
        p = tmp_path / "CLAUDE.md"
        p.write_text("# mine only\n", encoding="utf-8")
        other = tmp_path / "r.mdc"
        other.write_text("Use tabs.\n", encoding="utf-8")
        entry = {"materializations": [
            {"path": str(p), "mode": rules.MODE_CLAUDE,
             "sha256": _sha("Use tabs.")},
            {"path": str(other), "sha256": _sha("Use tabs.\n")}]}
        assert integrity.prune_copy_state("rule", "r", entry) == (
            staleness.COPY_UNMODIFIED)


class TestLockSourcePresent:
    def test_a_skill_dir_with_its_skill_md_is_present(self, tmp_path):
        (tmp_path / "skills" / "s").mkdir(parents=True)
        (tmp_path / "skills" / "s" / "SKILL.md").write_text("x",
                                                            encoding="utf-8")
        assert catalog.lock_source_present({"source_dir": "skills/s"},
                                           tmp_path)

    def test_a_skill_dir_without_skill_md_is_gone(self, tmp_path):
        (tmp_path / "skills" / "s").mkdir(parents=True)
        assert not catalog.lock_source_present({"source_dir": "skills/s"},
                                               tmp_path)

    def test_a_root_skill_reads_the_root(self, tmp_path):
        (tmp_path / "SKILL.md").write_text("x", encoding="utf-8")
        assert catalog.lock_source_present({"source_dir": "."}, tmp_path)

    def test_a_rule_file_is_present_until_deleted(self, tmp_path):
        lk = {"source_file": "rules/house.mdc", "source_dir": "rules"}
        (tmp_path / "rules").mkdir()
        assert not catalog.lock_source_present(lk, tmp_path)
        (tmp_path / "rules" / "house.mdc").write_text("x", encoding="utf-8")
        assert catalog.lock_source_present(lk, tmp_path)

    def test_a_row_recording_no_source_says_absent(self, tmp_path):
        # Nothing to look for: the catalogue's answer stands alone, as it did
        # before this check existed.
        (tmp_path / "SKILL.md").write_text("x", encoding="utf-8")
        assert not catalog.lock_source_present({}, tmp_path)
