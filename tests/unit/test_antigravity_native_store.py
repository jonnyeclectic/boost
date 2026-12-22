# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Antigravity CLI reads the canonical store itself, so boost stops linking it.

Antigravity CLI 1.5.16 (2026-11-24) "Added discovery of user-global skills in
`~/.agents/skills` ... with skills in `~/.gemini` taking precedence on name
collisions" (google-antigravity/antigravity-cli CHANGELOG.md; the GitHub
release of 1.5.16 is dated 2026-11-24). 1.6.1 (2026-12-18) still lists
`~/.gemini/antigravity-cli/skills` as one of its skill roots. So a skill boost
installs reaches agy through the store, and the link boost used to make into
`~/.gemini/antigravity-cli/skills` is the same skill in a second tier.

That host documents a *precedence* rule, not a warning: the second tier is
redundant and harmless, never the per-session "Skill conflict detected" line
Gemini CLI prints. So the links an older boost left are found, named once as a
note, and removed only by `boost heal --prune-duplicates`. They are never
counted as a doctor issue, which would have flipped every agy user's doctor to
exit 1 on upgrade.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from boost_cli.commands import configuration
from boost_cli.core import (
    agents,
    checkup,
    config,
    lockfile,
    paths,
    report,
    store,
)

pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="symlinks need privilege on Windows")


def _agy_dir() -> Path:
    return paths.home() / ".gemini" / "antigravity-cli" / "skills"


def _native_agy() -> None:
    """Antigravity as this release configures it: no link, reads the store."""
    def flip(cfg):
        cfg.setdefault("agents", {}).setdefault(
            "antigravity", {})["links_skills"] = False
    config.mutate(flip)


def _older_boost_link(name: str) -> Path:
    """The link an older boost made for ``name``, and the record of the dir."""
    d = _agy_dir()
    d.mkdir(parents=True, exist_ok=True)
    link = d / name
    link.symlink_to(paths.store_dir() / name)
    agents.remember_link_dir("antigravity", d)
    return link


def _store_skill(name: str) -> Path:
    """A bare store dir for ``name``: all :func:`store.duplicate_discovery`
    needs is something in the store for a link to lead to."""
    d = paths.store_dir() / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("---\nname: %s\n---\n" % name,
                                encoding="utf-8")
    return d


@pytest.fixture()
def upgraded(boost, tapped):
    """brainstorming installed, with the agy link an older boost left."""
    _native_agy()
    boost("install", "brainstorming")
    return _older_boost_link("brainstorming")


def _line(names: str, count: int = 1) -> str:
    return ("Antigravity CLI reads ~/.agents/skills directly, and "
            "~/.gemini/antigravity-cli/skills holds %s into it (%s): "
            "Antigravity CLI loads one of each pair by precedence and warns "
            "about neither, and both lead to the same copy, so %s harmless — "
            "`boost heal --prune-duplicates` removes %s"
            % ("1 link" if count == 1 else "%d links" % count, names,
               "it is" if count == 1 else "they are",
               "it" if count == 1 else "them"))


class TestFound:
    def test_a_link_into_the_store_is_found_and_marked_silent(self, upgraded):
        assert store.duplicate_discovery() == [store.DuplicateDiscovery(
            agent="antigravity", name="brainstorming", path=upgraded,
            target=(paths.store_dir() / "brainstorming").resolve(),
            warns=False)]

    def test_gemini_still_warns_beside_it(self, upgraded):
        gem = paths.home() / ".gemini" / "skills"
        gem.mkdir(parents=True)
        (gem / "brainstorming").symlink_to(paths.store_dir() / "brainstorming")
        assert [(d.agent, d.name, d.warns)
                for d in store.duplicate_discovery()] == [
            ("antigravity", "brainstorming", False),
            ("gemini", "brainstorming", True)]

    def test_a_real_directory_or_a_link_elsewhere_is_not_found(
            self, boost, tapped):
        _native_agy()
        boost("install", "brainstorming")
        d = _agy_dir()
        (d / "own").mkdir(parents=True)
        elsewhere = paths.home() / "elsewhere"
        elsewhere.mkdir()
        (d / "theirs").symlink_to(elsewhere)
        assert store.duplicate_discovery() == []


class TestDoctor:
    def test_it_is_a_note_and_never_an_issue(self, upgraded):
        assert checkup.issues("agents") == []
        assert checkup.agent_notes() == [
            ("duplicate-discovery", _line("brainstorming"))]

    def test_one_note_per_agent_names_at_most_four(self, upgraded):
        for name in ("aa", "bb", "cc", "dd", "ee"):
            _store_skill(name)
            _older_boost_link(name)
        assert checkup.agent_notes() == [(
            "duplicate-discovery",
            _line("aa, bb, brainstorming, cc and 2 more", count=6))]

    def test_a_gemini_duplicate_is_still_counted_and_not_a_note(
            self, upgraded):
        gem = paths.home() / ".gemini" / "skills"
        gem.mkdir(parents=True)
        (gem / "brainstorming").symlink_to(paths.store_dir() / "brainstorming")
        assert [(r.check, r.subject) for r in checkup.issues("agents")] == [
            ("duplicate-discovery", "brainstorming")]
        assert checkup.agent_notes() == [
            ("duplicate-discovery", _line("brainstorming"))]

    def test_nothing_is_asked_without_the_agents(self, upgraded, monkeypatch):
        def boom():
            raise AssertionError("asked the agent table")
        monkeypatch.setattr(store, "duplicate_discovery", boom)
        assert checkup.agent_notes(agents_ok=False) == []

    def test_nothing_to_say_without_a_link(self, boost, tapped):
        _native_agy()
        boost("install", "brainstorming")
        assert checkup.agent_notes() == []

    def test_cli_doctor_says_it_once_and_stays_healthy(self, boost, upgraded):
        r = boost("doctor", "--json")
        doc = json.loads(r.out)
        assert doc["issues"] == 0
        assert [c for c in doc["checks"]
                if c["name"] == "duplicate-discovery"] == [{
                    "name": "duplicate-discovery", "status": report.INFO,
                    "message": _line("brainstorming"), "hint": None}]

    def test_mcp_doctor_says_it_as_a_note_and_stays_healthy(self, upgraded):
        text, is_error = configuration.REGISTRY.call("boost_doctor", {})
        assert is_error is False
        lines = text.splitlines()
        assert "note: " + _line("brainstorming") in lines
        assert lines[-1] == configuration.DOCTOR_CLEAN


class TestPrune:
    def test_prune_duplicates_removes_it_and_keeps_the_skill(
            self, boost, upgraded):
        r = boost("heal", "--prune-duplicates")
        assert "removed duplicate skill discovery" in r.out
        assert not os.path.lexists(upgraded)
        assert (paths.store_dir() / "brainstorming" / "SKILL.md").is_file()
        assert (paths.home() / ".claude" / "skills"
                / "brainstorming").is_symlink()
        assert checkup.agent_notes() == []

    def test_prune_leaves_a_real_dir_and_a_link_elsewhere(
            self, boost, upgraded):
        own = _agy_dir() / "own"
        own.mkdir()
        (own / "SKILL.md").write_text("---\nname: own\n---\n",
                                      encoding="utf-8")
        elsewhere = paths.home() / "elsewhere"
        elsewhere.mkdir()
        (_agy_dir() / "theirs").symlink_to(elsewhere)
        boost("heal", "--prune-duplicates")
        assert not os.path.lexists(upgraded)
        assert (own / "SKILL.md").is_file()
        assert (_agy_dir() / "theirs").is_symlink()

    def test_the_removal_re_checks_at_deletion(self, upgraded):
        [dup] = store.duplicate_discovery()
        upgraded.unlink()
        upgraded.mkdir()                     # repointed since the scan
        assert store.remove_duplicate_discovery(dup) is False
        assert upgraded.is_dir()


class TestTheLockRow:
    """A skill installed while boost linked agy records ``antigravity`` in its
    lock row's ``agents``, and nothing rewrites that row on upgrade: `boost
    sync` leaves it. The skill still reaches agy, through the store, so the
    row is not one boost "no longer writes" and doctor must not say so."""

    @staticmethod
    def _old_row() -> None:
        entry = lockfile.get_skill("brainstorming")
        entry["agents"] = [*entry["agents"], "antigravity"]
        lockfile.set_skill("brainstorming", entry)

    def test_a_row_naming_a_native_store_agent_is_not_unwritten(
            self, upgraded):
        self._old_row()
        assert store.unwritten_materializations() == []

    def test_so_is_a_gemini_row_from_before_its_flip(self, upgraded):
        """The same fact for the first native-store agent: gemini's
        `links_skills` went false long ago and its old rows stayed."""
        entry = lockfile.get_skill("brainstorming")
        entry["agents"] = [*entry["agents"], "gemini"]
        lockfile.set_skill("brainstorming", entry)
        assert store.unwritten_materializations() == []

    def test_a_disabled_one_still_is(self, upgraded):
        self._old_row()

        def off(cfg):
            cfg["agents"]["antigravity"]["enabled"] = False
        config.mutate(off)
        assert store.unwritten_materializations() == [
            ("skill", "brainstorming", "antigravity", "is disabled")]

    def test_doctor_names_no_unwritten_row(self, boost, upgraded):
        self._old_row()
        doc = json.loads(boost("doctor", "--json").out)
        assert [c["name"] for c in doc["checks"]
                if c["name"] == "unwritten-materializations"] == []
