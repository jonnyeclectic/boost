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
    """Antigravity as this release configures it: no link, reads the store.
    The default, so nothing is written (:class:`TestTheDefault`)."""
    assert "antigravity" in agents.native_store_agents()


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

    def test_four_names_are_all_shown(self, upgraded):
        for name in ("aa", "bb", "cc"):
            _store_skill(name)
            _older_boost_link(name)
        assert checkup.agent_notes() == [(
            "duplicate-discovery", _line("aa, bb, brainstorming, cc", count=4))]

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


class TestQuarantine:
    """Quarantine walked the linking agents only, so on an upgraded machine it
    left agy's old link behind, dangling once the store copy moved aside:
    doctor went to exit 1 with a broken symlink. Uninstall and sideline go
    through ``unlink_agents``, which already took it."""

    def test_it_takes_the_link_an_older_boost_left(self, upgraded):
        removed, blocked = store.quarantine_skill(
            "brainstorming", lockfile.get_skill("brainstorming"))
        assert not os.path.lexists(upgraded)
        assert removed == ["claude-code", "windsurf", "cursor", "antigravity"]
        assert blocked == {}

    def test_doctor_stays_healthy_through_quarantine_and_release(
            self, boost, upgraded):
        boost("quarantine", "brainstorming")
        r = boost("doctor")
        assert "broken symlink" not in r.out
        boost("quarantine", "--release", "brainstorming")
        assert not os.path.lexists(upgraded)
        assert checkup.agent_notes() == []
        assert boost("doctor").rc == 0

    @pytest.mark.parametrize("to", ["another skill", "elsewhere"])
    def test_a_link_by_the_name_that_leads_elsewhere_stays(self, upgraded,
                                                           to):
        """Topology, not ownership: at the skill's own name, a link into the
        store that leads to another skill, or one out of the store, is not
        boost's link to this skill."""
        if to == "another skill":
            target = _store_skill("other")
        else:
            target = paths.home() / "elsewhere"
            target.mkdir()
        upgraded.unlink()
        upgraded.symlink_to(target)
        removed, _ = store.quarantine_skill(
            "brainstorming", lockfile.get_skill("brainstorming"))
        assert "antigravity" not in removed
        assert upgraded.is_symlink()
        assert os.readlink(upgraded) == str(target)

    def test_a_real_directory_by_the_name_stays(self, upgraded):
        upgraded.unlink()
        upgraded.mkdir()
        (upgraded / "SKILL.md").write_text("mine", encoding="utf-8")
        removed, _ = store.quarantine_skill(
            "brainstorming", lockfile.get_skill("brainstorming"))
        assert "antigravity" not in removed
        assert (upgraded / "SKILL.md").read_text(encoding="utf-8") == "mine"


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

    def test_a_gemini_row_is_still_named_as_before(self, upgraded):
        """The skip is agy's alone, the agent whose built-in row linked by
        default until this release. A row naming gemini is reported as it
        always was."""
        entry = lockfile.get_skill("brainstorming")
        entry["agents"] = [*entry["agents"], "gemini"]
        lockfile.set_skill("brainstorming", entry)
        assert store.unwritten_materializations() == [
            ("skill", "brainstorming", "gemini", "is not written")]

    def test_a_project_row_naming_it_is_still_unwritten(self, upgraded):
        """User scope only: a project skill is a real copy per agent, and agy
        has no project scope, so its row there names nothing written."""
        from boost_cli.core import projectlock, scopes
        base = scopes.resolve_base(scopes.SCOPE_PROJECT)
        projectlock.set_skill(base, "beta", {
            "scope": "project", "agents": ["antigravity"]})
        assert store.unwritten_materializations() == [
            ("skill", "beta", "antigravity", "has no project scope")]

    def test_a_disabled_one_still_is(self, upgraded):
        self._old_row()

        def off(cfg):
            cfg.setdefault("agents", {}).setdefault(
                "antigravity", {})["enabled"] = False
        config.mutate(off)
        assert store.unwritten_materializations() == [
            ("skill", "brainstorming", "antigravity", "is disabled")]

    def test_doctor_names_no_unwritten_row(self, boost, upgraded):
        self._old_row()
        doc = json.loads(boost("doctor", "--json").out)
        assert [c["name"] for c in doc["checks"]
                if c["name"] == "unwritten-materializations"] == []


class TestTheDefault:
    """The row itself: agy reads the store, so boost writes it no link."""

    def test_antigravity_reads_the_store_and_takes_no_link(self, sandbox):
        assert list(agents.linking_agents()) == [
            "claude-code", "windsurf", "cursor"]
        assert list(agents.native_store_agents()) == [
            "gemini", "antigravity", "codex"]

    def test_install_writes_no_link_and_names_it_reached(self, boost, tapped):
        r = boost("install", "brainstorming")
        assert not os.path.lexists(_agy_dir() / "brainstorming")
        assert "linked → claude-code · windsurf · cursor\n" in r.out
        assert ("available to Gemini CLI · Antigravity CLI · Codex (reads "
                "the store directly)") in r.out
        assert lockfile.get_skill("brainstorming")["agents"] == [
            "claude-code", "windsurf", "cursor"]
        assert checkup.agent_notes() == []

    def test_sync_wants_no_link_there(self, boost, tapped):
        boost("install", "brainstorming")
        assert [a for _n, a in store.sync_plan()["missing_links"]] == []

    def test_a_workflow_copy_is_linked_only_where_nothing_reads_it(
            self, sandbox):
        """A workflow's skill copy goes to the linking agents that hold no
        file of its own. agy is not one any more: it reads the copy in the
        store, as Codex does, so windsurf is the one left."""
        assert list(store.copy_link_agents({"claude-code", "cursor"})) == [
            "windsurf"]
        assert list(store.copy_link_agents(set())) == [
            "claude-code", "windsurf", "cursor"]

    def test_no_rule_or_workflow_install_names_it_as_skipped(self, sandbox):
        """It took a skill link and nothing else, so a rule's and a
        workflow's install named it as left out. It takes nothing now, as
        Codex takes no rule file under a skills-only flag it does not have."""
        for kind in ("rule", "workflow"):
            assert "antigravity" not in dict(store.skipped_agents(
                kind, {"kind": kind}))

    def test_an_explicit_true_still_links(self, boost, tapped):
        """The way back for an agy older than 1.5.16, which reads only its
        own dir: the row's own value wins over the default."""
        boost("config", "set", "agents.antigravity.links_skills", "true")
        boost("install", "brainstorming")
        link = _agy_dir() / "brainstorming"
        assert link.resolve() == (paths.store_dir() / "brainstorming").resolve()
        assert "antigravity" not in agents.native_store_agents()
        assert store.duplicate_discovery() == []
        assert "antigravity" in lockfile.get_skill("brainstorming")["agents"]

    def test_a_row_an_older_boost_wrote_in_full_reads_the_new_default(
            self, sandbox):
        """Old writers saved the whole DEFAULTS-merged table, so a config.json
        can hold agy's row as it was. It never carried `links_skills`, so the
        new default reaches it."""
        paths.config_path().parent.mkdir(parents=True, exist_ok=True)
        paths.config_path().write_text(json.dumps({"agents": {
            "antigravity": {"dir": "~/.gemini/antigravity-cli/skills",
                            "enabled": True, "project_scope": False,
                            "skills_only": True}}}), encoding="utf-8")
        assert "antigravity" in agents.native_store_agents()

    def test_uninstall_removes_the_link_an_older_boost_left(
            self, boost, upgraded):
        boost("uninstall", "brainstorming")
        assert not os.path.lexists(upgraded)


@pytest.fixture(params=["no record", "a record without it"])
def unrecorded(request, boost, tapped):
    """brainstorming installed, and agy's link from a boost that predates
    link-dirs.json (2026-10-20; agy was linked from 2026-08-30): on disk,
    and in no record. Either the file is gone, or later links elsewhere
    wrote one that does not name antigravity."""
    _native_agy()
    boost("install", "brainstorming")
    d = _agy_dir()
    d.mkdir(parents=True, exist_ok=True)
    link = d / "brainstorming"
    link.symlink_to(paths.store_dir() / "brainstorming")
    if request.param == "no record":
        agents.link_dirs_path().unlink()
    else:
        assert agents.link_dirs_path().is_file()
    assert "antigravity" not in agents._remembered_link_dirs()
    return link


def _dangling(name: str) -> Path:
    """agy's link to a store dir that is gone, recorded nowhere: what an
    uninstall that skipped agy's dir left."""
    link = _agy_dir() / name
    link.symlink_to(paths.store_dir() / name)
    assert not link.exists()
    return link


class TestBeforeTheRecord:
    """The dir agy's built-in row linked into is read as recorded, so the
    links an unrecorded boost made there are still reached. Without that,
    uninstall and quarantine left them dangling, and nothing after could see
    them: doctor said "0 broken links", heal, clean and sync --prune left
    them, and prune skips a link that leads nowhere."""

    def test_agys_default_dir_is_remembered_and_gemini_s_is_not(
            self, unrecorded):
        assert agents.remembered_native_dirs() == [("antigravity", _agy_dir())]

    def test_uninstall_takes_it(self, boost, unrecorded):
        r = boost("uninstall", "brainstorming")
        assert not os.path.lexists(unrecorded)
        assert "unlinked ← claude-code · windsurf · cursor · antigravity" \
            in r.out

    def test_quarantine_takes_it(self, unrecorded):
        removed, blocked = store.quarantine_skill(
            "brainstorming", lockfile.get_skill("brainstorming"))
        assert not os.path.lexists(unrecorded)
        assert removed == ["claude-code", "windsurf", "cursor", "antigravity"]
        assert blocked == {}

    def test_doctor_counts_one_left_dangling(self, boost, unrecorded):
        _dangling("gone")
        doc = json.loads(boost("doctor", "--json", expect=1).out)
        assert [c["message"] for c in doc["checks"]
                if c["name"] == "broken-links"] == [
            "1 broken symlink in agent dirs — run `boost heal`"]

    @pytest.mark.parametrize("verb", [("heal",), ("clean",),
                                      ("sync", "--prune")])
    def test_each_sweep_removes_one_left_dangling(self, boost, unrecorded,
                                                  verb):
        link = _dangling("gone")
        boost(*verb, expect=None)
        assert not os.path.lexists(link)
        assert unrecorded.is_symlink()           # the live one is prune's

    def test_what_is_not_boost_s_stays(self, boost, unrecorded):
        """A real dir by the skill's name, a link by its name into another
        skill, and a live link named for no skill."""
        other = _store_skill("other")
        stray = _agy_dir() / "stray"
        stray.symlink_to(other)
        unrecorded.unlink()
        unrecorded.symlink_to(other)
        boost("uninstall", "brainstorming")
        boost("heal")
        assert os.readlink(unrecorded) == str(other)
        assert os.readlink(stray) == str(other)
        unrecorded.unlink()
        unrecorded.mkdir()
        (unrecorded / "SKILL.md").write_text("mine", encoding="utf-8")
        boost("install", "brainstorming")
        boost("uninstall", "brainstorming")
        boost("heal")
        assert (unrecorded / "SKILL.md").read_text(encoding="utf-8") == "mine"

    @pytest.mark.parametrize("links", ["false", "true"])
    def test_a_repointed_agy_still_reaches_the_old_dir(self, boost,
                                                       unrecorded, links):
        """Repointing agy's dir left the old one a former dir, which base
        walked as a linking agent's default; it still is, linking or not."""
        boost("config", "set", "agents.antigravity.dir",
              str(paths.home() / "agy-elsewhere"))
        boost("config", "set", "agents.antigravity.links_skills", links)
        assert ("antigravity", _agy_dir()) in agents.former_link_dirs()
        boost("uninstall", "brainstorming")
        assert not os.path.lexists(unrecorded)


class TestHealSaysNothingOfIt:
    """Plain `boost heal` printed one wrapped line per agy link (100 lines
    for 29 skills) and ended "nothing to heal automatically". The owner kept
    doctor to one note for that reason; heal leaves them to the flag."""

    @pytest.mark.parametrize("flags", [(), ("--dry-run",)])
    def test_without_the_flag(self, boost, upgraded, flags):
        r = boost("heal", *flags)
        assert "antigravity" not in r.out
        assert "nothing to heal\n" in r.out
        assert "automatically" not in r.out
        assert os.path.lexists(upgraded)

    def test_the_flag_still_previews_it(self, boost, upgraded):
        r = boost("heal", "--dry-run", "--prune-duplicates")
        assert ("would remove duplicate skill discovery "
                "~/.gemini/antigravity-cli/skills/brainstorming") in r.out
        assert os.path.lexists(upgraded)

    def test_a_gemini_one_is_still_named(self, boost, upgraded):
        gem = paths.home() / ".gemini" / "skills"
        gem.mkdir(parents=True)
        (gem / "brainstorming").symlink_to(paths.store_dir() / "brainstorming")
        r = boost("heal")
        assert "~/.gemini/skills/brainstorming" in r.out
        assert "antigravity-cli" not in r.out
        assert "nothing to heal automatically" in r.out
