# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: boost_cli/core/checkup.py — the doctor checks both doctors run.

Every row is asserted whole — check name, sentence, wrap flag and subject —
because each of the four is read by someone: the check name is `boost doctor
--json`'s, the wrap flag decides how the CLI folds the line, the subject is
what the CLI's skill loop and the MCP census key on, and the sentence is the
remedy. A row that loses any of them is a different report.
"""
from __future__ import annotations

import dataclasses
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from boost_cli.core import (
    agents,
    checkup,
    gitutil,
    lockfile,
    paths,
    policy,
    projectlock,
    registry,
    store,
)
from boost_cli.core.checkup import Issue

TAP = "fixture-tap"

needs_modes = pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="mode bits do not refuse writes here")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(repo),
         *args], check=True, capture_output=True, text=True).stdout.strip()


def _clone() -> Path:
    return registry.get(TAP).path


def _commit_in_clone() -> tuple[str, str]:
    before = _git(_clone(), "rev-parse", "HEAD")
    (_clone() / "NEW.md").write_text("x\n", encoding="utf-8")
    _git(_clone(), "add", "-A")
    _git(_clone(), "commit", "-qm", "more")
    return before, _git(_clone(), "rev-parse", "HEAD")


def _rows(repo: Path) -> list[dict]:
    """A project skill's lock rows, in the order the lock records them."""
    entry = projectlock.get_skill(repo, "tdd-workflow")
    assert entry is not None
    return entry["materializations"]


def _lock_edit(fn) -> None:
    lockfile.mutate(lambda lock: fn(lock) or True)


def _unhold(name: str) -> None:
    shutil.move(str(paths.held_skills_dir() / name),
                str(paths.store_dir() / name))
    _lock_edit(lambda lock: lock["skills"][name].pop("held_at"))


@pytest.fixture()
def chmod_back():
    changed: list[Path] = []

    def lock_down(p: Path) -> None:
        changed.append(p)
        p.chmod(0o555)
    yield lock_down
    for p in changed:
        p.chmod(0o755)


class TestTheSelector:
    def test_the_sections_are_the_cli_doctors_order(self):
        assert checkup.SECTIONS == ("policy", "taps", "store", "skills",
                                    "project", "agents")

    def test_an_unknown_section_is_refused_before_any_runs(self, sandbox,
                                                           monkeypatch):
        ran = []
        monkeypatch.setattr(checkup, "_policy", lambda: ran.append(1) or [])
        with pytest.raises(ValueError) as e:
            checkup.issues("policy", "tapz")
        assert str(e.value) == ("no doctor section 'tapz' (one of policy, "
                                "taps, store, skills, project, agents)")
        assert ran == []

    def test_a_fresh_machine_has_nothing_to_say(self, sandbox):
        assert checkup.issues() == []

    @pytest.fixture()
    def stubs(self, monkeypatch):
        """Each builder replaced by one that records what it was handed."""
        seen: dict[str, tuple] = {}

        def stub(name):
            def run(*args):
                seen[name] = args
                return [Issue(name, name + " line")]
            return run
        for name in ("_policy", "_taps", "_store", "_skills", "_project",
                     "_agent_dirs"):
            monkeypatch.setattr(checkup, name, stub(name))
        return seen

    def test_no_section_named_runs_every_one_in_order(self, sandbox, stubs):
        assert [r.check for r in checkup.issues()] == [
            "_policy", "_taps", "_store", "_skills", "_project", "_agent_dirs"]

    def test_named_sections_run_in_the_order_asked(self, sandbox, stubs):
        assert [r.check for r in checkup.issues("agents", "policy")] == [
            "_agent_dirs", "_policy"]
        assert set(stubs) == {"_agent_dirs", "_policy"}

    def test_each_argument_reaches_its_section(self, sandbox, stubs):
        refused = [Path("/x")]
        skills = {"a": {}}
        found = (Path("/repo"), {"b": {}})
        dups = [object()]
        checkup.issues(agents_ok=False, refused=refused, skills=skills,
                       project=found, dups=dups)
        assert stubs["_store"] == (refused,)
        assert stubs["_skills"] == (skills, False)
        assert stubs["_project"] == (Path("/repo"), {"b": {}}, False, dups)
        assert stubs["_project"][3] is dups
        assert stubs["_agent_dirs"] == (False,)
        assert stubs["_policy"] == () and stubs["_taps"] == ()

    def test_agents_are_assumed_resolvable_by_default(self, sandbox, stubs):
        checkup.issues("skills", "project", "agents", skills={})
        assert stubs["_skills"] == ({}, True)
        assert stubs["_project"][2] is True
        assert stubs["_agent_dirs"] == (True,)

    def test_without_skills_the_lock_is_read(self, sandbox, stubs,
                                             monkeypatch):
        monkeypatch.setattr(lockfile, "installed", lambda: {"from": "lock"})
        checkup.issues("skills")
        assert stubs["_skills"] == ({"from": "lock"}, True)

    def test_without_a_project_the_cwd_is_asked(self, sandbox, stubs,
                                                monkeypatch):
        from boost_cli.core import integrity
        monkeypatch.setattr(integrity, "project_skills",
                            lambda: (Path("/cwd"), {"c": {}}))
        asked = []
        monkeypatch.setattr(store, "project_duplicates",
                            lambda *a: asked.append(a) or ["dup"])
        checkup.issues("project")
        assert stubs["_project"] == (Path("/cwd"), {"c": {}}, True, ["dup"])
        assert asked == [(Path("/cwd"), {"c": {}})]


class TestPolicy:
    def _write(self, text: str) -> Path:
        p = paths.policy_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def test_an_unparseable_file_is_one_row(self, sandbox):
        p = self._write("{nope")
        assert checkup.issues("policy") == [Issue(
            "policy", "%s: invalid JSON (Expecting property name enclosed in "
            "double quotes: line 1 column 2 (char 1)) — every install is "
            "refused until it is repaired; the next `boost policy set` moves "
            "it aside to policy.json.corrupt" % p, True, "")]

    def test_each_value_unreadable_at_its_type_is_a_row(self, sandbox):
        self._write(json.dumps({"max_skills": "lots", "pin_only": "frozen",
                                "require_version": True}))
        assert checkup.issues("policy") == [
            Issue("policy", 'policy.json holds max_skills = "lots", which '
                  "expects a whole number, or null for no limit — every "
                  "install is refused until it is fixed with `boost policy "
                  "set max_skills <int-or-null>`"),
            Issue("policy", 'policy.json holds pin_only = "frozen", which '
                  "expects a boolean (true/false, yes/no, on/off, 1/0) — every "
                  "install is refused until it is fixed with `boost policy set "
                  "pin_only <bool>`")]

    def test_a_readable_policy_says_nothing(self, sandbox):
        self._write(json.dumps({"max_skills": 3}))
        assert checkup.issues("policy") == []
        assert policy.check() is None


class TestTaps:
    def test_a_clean_tap_says_nothing(self, tapped):
        assert checkup.issues("taps") == []

    def test_an_unpinned_tap_with_no_clone(self, tapped):
        shutil.rmtree(_clone())
        assert checkup.issues("taps") == [Issue(
            "tap", "tap fixture-tap not cloned — run `boost update`", False,
            TAP)]

    def test_a_pinned_tap_with_no_clone(self, tapped):
        pin = _git(_clone(), "rev-parse", "HEAD")
        registry.pin(TAP, pin)
        shutil.rmtree(_clone())
        assert checkup.issues("taps") == [Issue(
            "tap", "tap fixture-tap not cloned — run `boost update fixture-tap`"
            " to clone it at its pin %s; if that commit is gone upstream, "
            "`boost update --force fixture-tap` re-clones its default branch "
            "and drops the pin, or re-tap it with `--at <sha>` to pin a commit "
            "that exists there" % pin[:7], True, TAP)]

    def test_a_clone_that_lost_its_git_dir(self, tapped):
        registry.pin(TAP, _git(_clone(), "rev-parse", "HEAD"))
        shutil.rmtree(_clone() / ".git")
        assert checkup.issues("taps") == [Issue(
            "tap", "tap fixture-tap is not a git repository (its .git is "
            "missing) — run `boost update fixture-tap` to re-clone it", True,
            TAP)]

    def test_off_its_pin_outranks_its_stale_catalog(self, tapped):
        pin = _git(_clone(), "rev-parse", "HEAD")
        registry.pin(TAP, pin)
        _before, moved = _commit_in_clone()
        assert checkup.issues("taps") == [Issue(
            "tap", "tap fixture-tap is pinned at %s but its clone is at %s — "
            "run `boost update fixture-tap` to return it, or `boost update "
            "--force fixture-tap` to follow its default branch"
            % (pin[:7], moved[:7]), True, TAP)]

    def test_a_pinned_clone_reads_its_head_once(self, tapped, monkeypatch):
        # Off-pin and stale-catalog both need it; each read it for itself
        # (755 reads over 471 taps, one fork each where .git is packed).
        registry.pin(TAP, _git(_clone(), "rev-parse", "HEAD"))
        reads = []
        real = gitutil.head_commit
        monkeypatch.setattr(gitutil, "head_commit",
                            lambda repo: reads.append(repo) or real(repo))
        assert checkup.issues("taps") == []
        assert reads == [_clone()]

    def test_a_tap_with_no_clone_reads_no_head(self, tapped, monkeypatch):
        shutil.rmtree(_clone())
        reads = []
        monkeypatch.setattr(gitutil, "head_commit",
                            lambda repo: reads.append(repo) or "")
        assert len(checkup.issues("taps")) == 1
        assert reads == []

    def test_a_pinned_clone_at_its_pin_is_clean(self, tapped):
        registry.pin(TAP, _git(_clone(), "rev-parse", "HEAD"))
        assert checkup.issues("taps") == []

    def test_one_git_lock_file(self, tapped):
        (_clone() / ".git" / "index.lock").write_text("", encoding="utf-8")
        assert checkup.issues("taps") == [Issue(
            "tap", "tap fixture-tap has a git lock file in its clone — another "
            "git process is working in this tap's clone; if none is, remove "
            "~/.boost/repos/fixture-tap/.git/index.lock", True, TAP)]

    def test_two_git_lock_files(self, tapped):
        for name in ("index.lock", "HEAD.lock"):
            (_clone() / ".git" / name).write_text("", encoding="utf-8")
        [row] = checkup.issues("taps")
        assert row.line.startswith(
            "tap fixture-tap has git lock files in its clone — another git "
            "process is working in this tap's clone; if none is, remove "
            "~/.boost/repos/fixture-tap/.git/HEAD.lock, "
            "~/.boost/repos/fixture-tap/.git/index.lock")

    def test_no_catalog_cache(self, tapped):
        registry.get(TAP).cache_file.unlink()
        assert checkup.issues("taps") == [Issue(
            "tap", "tap fixture-tap has no catalog cache — run `boost update "
            "fixture-tap`", True, TAP)]

    @needs_modes
    def test_no_catalog_cache_in_a_dir_that_refuses_it(self, tapped,
                                                       chmod_back):
        registry.get(TAP).cache_file.unlink()
        chmod_back(paths.cache_dir())
        assert checkup.issues("taps") == [Issue(
            "tap", "tap fixture-tap has no catalog cache — run `boost update "
            "fixture-tap` once ~/.boost/cache is writable", True, TAP)]

    def test_no_catalog_cache_where_a_file_is_in_the_way(self, tapped):
        shutil.rmtree(paths.cache_dir())
        paths.cache_dir().write_text("x", encoding="utf-8")
        assert checkup.issues("taps") == [Issue(
            "tap", "tap fixture-tap has no catalog cache — run `boost update "
            "fixture-tap` once ~/.boost/cache is moved aside", True, TAP)]

    def test_a_catalog_scanned_at_another_commit(self, tapped):
        before, after = _commit_in_clone()
        assert checkup.issues("taps") == [Issue(
            "tap", "tap fixture-tap catalog is stale (scanned at %s, clone at "
            "%s) — run `boost heal`" % (before[:7], after[:7]), True, TAP)]


class TestStore:
    @needs_modes
    def test_a_store_that_refuses_writes(self, installed, chmod_back):
        chmod_back(paths.store_dir())
        assert checkup.issues("store") == [Issue(
            "store", "~/.agents/skills is not writable — every install is "
            "refused until it is fixed; run `chmod u+w ~/.agents/skills`")]

    @needs_modes
    def test_one_the_caller_already_named_is_left_to_it(self, installed,
                                                        chmod_back):
        chmod_back(paths.store_dir())
        assert checkup.issues("store", refused=[paths.store_dir()]) == []
        assert checkup.issues("store", refused=[paths.cache_dir()]) != []

    def test_a_store_not_made_yet_is_no_fault(self, sandbox):
        assert not paths.store_dir().exists()
        assert checkup.issues("store") == []


class TestWithheldSkills:
    def test_a_quarantined_copy_left_in_the_store(self, installed, boost):
        boost("quarantine", "brainstorming")
        _unhold("brainstorming")
        assert checkup.issues("skills") == [Issue(
            "skill-held", "quarantined skill brainstorming is still in "
            "~/.agents/skills, where Gemini CLI and Codex load it — run "
            "`boost heal`", True, "brainstorming")]

    def test_a_sidelined_copy_left_in_the_store(self, installed):
        _lock_edit(lambda lock: lock["skills"]["brainstorming"].update(
            sidelined_by="focus"))
        assert checkup.issues("skills") == [Issue(
            "skill-held", "sidelined skill brainstorming is still in "
            "~/.agents/skills, where Gemini CLI and Codex load it — run "
            "`boost heal`", True, "brainstorming")]

    def test_not_asked_over_a_lock_check_cannot_vouch_for(self, installed,
                                                          boost, monkeypatch):
        boost("quarantine", "brainstorming")
        _unhold("brainstorming")
        monkeypatch.setattr(lockfile, "check",
                            lambda: lockfile.Integrity(False, "corrupt"))
        assert checkup.issues("skills") == []

    def test_an_agent_quarantine_recorded_it_could_not_unlink(self, installed,
                                                              boost):
        boost("quarantine", "brainstorming")
        _lock_edit(lambda lock: lock["skills"]["brainstorming"].update(
            refused_agents=["cursor"]))
        assert checkup.issues("skills") == [Issue(
            "skill-quarantine", "quarantined skill brainstorming may still be "
            "linked for cursor — run `boost quarantine brainstorming` again",
            False, "brainstorming")]

    def test_a_link_left_on_disk_follows_the_recorded_ones(self, installed,
                                                           boost):
        boost("quarantine", "brainstorming")
        _lock_edit(lambda lock: lock["skills"]["brainstorming"].update(
            refused_agents=["cursor"]))
        held = paths.held_skills_dir() / "brainstorming"
        for agent in ("cursor", "claude-code"):
            os.symlink(held, agents.linking_agents()[agent] / "brainstorming")
        [row] = checkup.issues("skills")
        assert row.line == ("quarantined skill brainstorming may still be "
                            "linked for cursor, claude-code — run `boost "
                            "quarantine brainstorming` again")
        # Without the agents only the recorded one can be named.
        [row] = checkup.issues("skills", agents_ok=False)
        assert "linked for cursor —" in row.line

    def test_a_quarantine_whose_held_copy_is_gone_is_the_loops(self, installed,
                                                               boost):
        boost("quarantine", "brainstorming")
        _lock_edit(lambda lock: lock["skills"]["brainstorming"].update(
            refused_agents=["cursor"]))
        shutil.rmtree(paths.held_skills_dir() / "brainstorming")
        assert checkup.issues("skills") == []

    def test_only_a_quarantine_is_asked_about_links(self, installed):
        _lock_edit(lambda lock: lock["skills"]["brainstorming"].update(
            refused_agents=["cursor"]))
        assert checkup.issues("skills") == []

    def test_a_name_that_is_no_path_is_left_to_the_cli_loop(self, sandbox):
        rows = checkup.issues("skills", skills={
            "../x": {"quarantined": True, "refused_agents": ["cursor"]}})
        assert rows == []

    def test_rows_come_in_name_order_held_first(self, installed, boost):
        boost("install", "commit-messages")
        for name in ("commit-messages", "brainstorming"):
            boost("quarantine", name)
            _unhold(name)
            _lock_edit(lambda lock, n=name: lock["skills"][n].update(
                refused_agents=["cursor"]))
        assert [(r.check, r.subject) for r in checkup.issues("skills")] == [
            ("skill-held", "brainstorming"),
            ("skill-quarantine", "brainstorming"),
            ("skill-held", "commit-messages"),
            ("skill-quarantine", "commit-messages")]


class TestProjectSkills:
    @pytest.fixture()
    def repo(self, tapped, boost, tmp_path, monkeypatch):
        repo = tmp_path / "proj"
        repo.mkdir()
        _git(repo, "init", "-q")
        monkeypatch.chdir(repo)
        boost("install", "--local", "tdd-workflow")
        return repo

    @staticmethod
    def _copies(repo: Path) -> list[Path]:
        return sorted(d for d in repo.rglob("tdd-workflow") if d.is_dir())

    def test_an_intact_project_skill_says_nothing(self, repo):
        assert checkup.issues("project") == []

    def test_every_copy_gone(self, repo):
        for d in self._copies(repo):
            shutil.rmtree(d)
        assert checkup.issues("project") == [Issue(
            "project-skill", "project skill tdd-workflow is in .boost but its "
            "files are gone — run `boost sync`", False, "tdd-workflow")]

    def test_one_copy_gone(self, repo):
        shutil.rmtree(repo / ".cursor" / "skills" / "tdd-workflow")
        assert checkup.issues("project") == [Issue(
            "project-skill", "project skill tdd-workflow is missing "
            ".cursor/skills/tdd-workflow — run `boost heal`", True,
            "tdd-workflow")]

    def test_every_copy_gone_past_a_moved_tap(self, repo):
        for d in self._copies(repo):
            shutil.rmtree(d)
        _commit_in_clone()
        [row] = checkup.issues("project")
        gone = _rows(repo)
        assert row == Issue(
            "project-skill", "project skill tdd-workflow is missing %s, and its "
            "tap has moved since the project lock was written, so `boost "
            "heal` restores it only if this skill's files did not change — "
            "`boost heal --dry-run` says which; otherwise `boost install "
            "--local tdd-workflow --force` moves every copy and the lock to "
            "the tap's new version" % ", ".join(m["path"] for m in gone),
            True, "tdd-workflow")

    def test_a_committed_copy_names_the_checkout_that_restores_it(self, repo):
        """The edited copy is no source to restore from, so heal goes to the
        tap — past a moved one it may decline, so git's copy is named."""
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "skills")
        edited = repo / ".claude" / "skills" / "tdd-workflow"
        gone = [d for d in self._copies(repo) if d != edited]
        for d in gone:
            shutil.rmtree(d)
        md = edited / "SKILL.md"
        md.write_text(md.read_text(encoding="utf-8") + "\nedit\n",
                      encoding="utf-8")
        _commit_in_clone()
        rel = [m["path"] for m in _rows(repo)
               if m["path"] != ".claude/skills/tdd-workflow"]
        # The lock records '/'-joined paths on every platform.
        assert sorted(rel) == sorted(d.relative_to(repo).as_posix()
                                     for d in gone)
        assert [r.line for r in checkup.issues("project")][1] == (
            "project skill tdd-workflow is missing %s, and its tap has moved "
            "since the project lock was written, so `boost heal` restores it "
            "only if this skill's files did not change — `boost heal "
            "--dry-run` says which; otherwise `git -C %s checkout -- %s` "
            "restores the committed cop%s, or `boost install --local "
            "tdd-workflow --force` moves every copy and the lock to the tap's "
            "new version and discards the local edit"
            % (", ".join(rel), repo, " ".join(rel),
               "y" if len(rel) == 1 else "ies"))

    def test_an_edited_copy(self, repo):
        md = repo / ".claude" / "skills" / "tdd-workflow" / "SKILL.md"
        md.write_text(md.read_text(encoding="utf-8") + "\nedit\n",
                      encoding="utf-8")
        assert checkup.issues("project") == [Issue(
            "project-skill", "project skill tdd-workflow modified since "
            "install — run `boost reinstall tdd-workflow --local` to discard "
            "local edits", True, "tdd-workflow")]

    def test_an_edited_copy_and_a_gone_sibling_are_two_rows(self, repo):
        md = repo / ".claude" / "skills" / "tdd-workflow" / "SKILL.md"
        md.write_text(md.read_text(encoding="utf-8") + "\nedit\n",
                      encoding="utf-8")
        shutil.rmtree(repo / ".cursor" / "skills" / "tdd-workflow")
        assert checkup.issues("project") == [
            Issue("project-skill", "project skill tdd-workflow modified since "
                  "install — run `boost reinstall tdd-workflow --local` to "
                  "discard local edits", True, "tdd-workflow"),
            Issue("project-skill", "project skill tdd-workflow is missing "
                  ".cursor/skills/tdd-workflow — run `boost heal`", True,
                  "tdd-workflow")]

    def test_one_committed_copy_gone_past_a_moved_tap(self, repo):
        # One path: "copy", where the test above restores several. Every
        # other copy is edited, so none is intact to restore from.
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "skills")
        gone = repo / ".cursor" / "skills" / "tdd-workflow"
        for d in self._copies(repo):
            if d != gone:
                md = d / "SKILL.md"
                md.write_text(md.read_text(encoding="utf-8") + "\nedit\n",
                              encoding="utf-8")
        shutil.rmtree(gone)
        _commit_in_clone()
        assert checkup.issues("project")[1] == Issue(
            "project-skill", "project skill tdd-workflow is missing "
            ".cursor/skills/tdd-workflow, and its tap has moved since the "
            "project lock was written, so `boost heal` restores it only if "
            "this skill's files did not change — `boost heal --dry-run` says "
            "which; otherwise `git -C %s checkout -- "
            ".cursor/skills/tdd-workflow` restores the committed copy, or "
            "`boost install --local tdd-workflow --force` moves every copy and "
            "the lock to the tap's new version and discards the local edit"
            % repo, True, "tdd-workflow")

    def test_a_project_lock_that_does_not_parse(self, repo):
        (repo / ".boost" / "skill-lock.json").write_text("{x",
                                                          encoding="utf-8")
        err = projectlock.check(repo)
        assert err is not None
        assert checkup.issues("project") == [Issue(
            "project-lock", "%s — boost sees no project skills here and "
            "refuses to install or uninstall any until it is repaired; %s"
            % (err, projectlock.remedy(repo, err)), True, "")]
        assert err.startswith(str(repo / ".boost" / "skill-lock.json"))

    def test_an_agent_enabled_since_the_install(self, repo, boost):
        boost("config", "set", "agents.extra",
              '{"dir": "~/.extra/skills", "enabled": true}')
        assert checkup.issues("project") == [Issue(
            "project-skill", "project skill tdd-workflow was never written for "
            "extra — run `boost sync`", False, "tdd-workflow")]
        assert checkup.issues("project", agents_ok=False) == []

    def test_a_row_a_symlink_inside_the_repo_bends(self, repo):
        real = repo / "elsewhere"
        shutil.move(str(repo / ".cursor" / "skills"), str(real))
        os.symlink(real, repo / ".cursor" / "skills")
        assert checkup.issues("project") == [Issue(
            "project-skill", "project skill tdd-workflow: "
            ".cursor/skills/tdd-workflow is reached through a symlink inside "
            "the repo, so `boost uninstall --local` will not remove that copy "
            "— it names the row and prints the `rm -rf` that does", True,
            "tdd-workflow")]

    def test_outside_a_project_there_is_nothing_to_ask(self, sandbox):
        assert checkup.issues("project", project=(None, {})) == []


#: What `project-duplicate` says when another installer put a copy of
#: tdd-workflow in `.agents/skills`, per host.
FOREIGN_DUP = {
    "codex": "project skill tdd-workflow is in two dirs Codex reads, boost's "
             ".codex/skills/tdd-workflow and .agents/skills/tdd-workflow — "
             "Codex lists both copies to the model; no boost command removes "
             "only its Codex copy, so keep boost's and remove "
             ".agents/skills/tdd-workflow with the installer that wrote it: "
             "that copy is the installer's, not boost's",
    "gemini": "project skill tdd-workflow is in two dirs Gemini CLI reads, "
              "boost's .gemini/skills/tdd-workflow and "
              ".agents/skills/tdd-workflow — Gemini CLI loads the .agents "
              "copy and warns \"Skill conflict detected\" each session; no "
              "boost command removes only its Gemini CLI copy, so keep "
              "boost's and remove .agents/skills/tdd-workflow with the "
              "installer that wrote it: that copy is the installer's, not "
              "boost's"}


#: What `project-duplicate` notes when the repo's layout makes Gemini CLI
#: or Codex read boost's copy for another agent beside its own. A note, not
#: an issue, and it names no command: nothing boost runs clears it. A copy
#: deleted by hand comes back with `boost heal` or `boost sync`, and
#: `boost uninstall --local` then `boost install --local` deleted every copy
#: on a clone whose HOME had no tap.
LAYOUT_NOTE = {
    "codex": "project skill tdd-workflow: the repo's layout makes Codex read "
             "it from two dirs boost writes, .codex/skills/tdd-workflow and "
             ".agents/skills/tdd-workflow (boost's %s copy%s), so Codex lists "
             "both copies to the model; both are boost's copies of the same "
             "skill, so it is harmless to leave",
    "gemini": "project skill tdd-workflow: the repo's layout makes Gemini CLI "
              "read it from two dirs boost writes, .gemini/skills/tdd-workflow "
              "and .agents/skills/tdd-workflow (boost's %s copy%s), so Gemini "
              "CLI loads the .agents copy and warns \"Skill conflict "
              "detected\" each session; both are boost's copies of the same "
              "skill, so it is harmless to leave"}


class TestProjectDuplicates:
    """A project skill Gemini CLI or Codex also reads in `.agents/skills`."""

    @pytest.fixture()
    def repo(self, tapped, tmp_path, monkeypatch):
        repo = tmp_path / "proj"
        repo.mkdir()
        _git(repo, "init", "-q")
        monkeypatch.chdir(repo)
        return repo

    @staticmethod
    def _theirs(repo: Path, name: str = "tdd-workflow") -> None:
        """What another installer leaves: a copy of its own, by name."""
        d = repo / ".agents" / "skills" / "tdd-workflow"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            "---\nname: %s\ndescription: theirs\n---\nbody\n" % name,
            encoding="utf-8")

    def test_another_installers_copy_is_one_row_per_host(self, repo, boost):
        boost("install", "--local", "tdd-workflow")
        self._theirs(repo)
        assert checkup.issues("project") == [
            Issue("project-duplicate", FOREIGN_DUP["codex"], True,
                  "tdd-workflow"),
            Issue("project-duplicate", FOREIGN_DUP["gemini"], True,
                  "tdd-workflow")]
        assert checkup.notes() == []

    def test_the_agent_table_is_not_asked(self, repo, boost):
        """Only the lock's rows and the disk are read, so an agent dir that
        cannot resolve leaves this check standing."""
        boost("install", "--local", "tdd-workflow")
        self._theirs(repo)
        assert [r.line for r in checkup.issues("project", agents_ok=False)] \
            == [FOREIGN_DUP["codex"], FOREIGN_DUP["gemini"]]

    def test_another_skills_name_says_nothing(self, repo, boost):
        boost("install", "--local", "tdd-workflow")
        self._theirs(repo, name="something-else")
        assert checkup.issues("project") == []
        assert checkup.notes() == []

    def test_a_narrowed_install_asks_only_its_hosts(self, repo, boost):
        boost("install", "--local", "tdd-workflow", "--agent", "gemini",
              "--agent", "claude-code")
        self._theirs(repo)
        assert checkup.issues("project") == [
            Issue("project-duplicate", FOREIGN_DUP["gemini"], True,
                  "tdd-workflow")]

    def test_it_follows_the_skills_other_lines(self, repo, boost):
        boost("install", "--local", "tdd-workflow")
        self._theirs(repo)
        md = repo / ".claude" / "skills" / "tdd-workflow" / "SKILL.md"
        md.write_text(md.read_text(encoding="utf-8") + "\nedit\n",
                      encoding="utf-8")
        assert [(r.check, r.line) for r in checkup.issues("project")] == [
            ("project-skill", "project skill tdd-workflow modified since "
             "install — run `boost reinstall tdd-workflow --local` to discard "
             "local edits"),
            ("project-duplicate", FOREIGN_DUP["codex"]),
            ("project-duplicate", FOREIGN_DUP["gemini"])]

    def test_boosts_own_codex_copy_in_agents_skills(self, repo, boost):
        """`agents.codex.project_dir = .agents`: no other installer, and
        Gemini CLI still loads two copies. Both are boost's, and a copy
        deleted by hand comes back with `boost heal` or `boost sync`, so
        nothing boost runs clears it: a note, uncounted, naming no
        command."""
        boost("config", "set", "agents.codex.project_dir", ".agents")
        boost("install", "--local", "tdd-workflow")
        assert checkup.issues("project") == []
        assert checkup.notes() == [
            ("project-duplicate", LAYOUT_NOTE["gemini"] % ("codex", ""))]

    def test_boosts_own_gemini_copy_in_agents_skills(self, repo, boost):
        """The other way round: Codex lists boost's `.agents` copy beside
        its own `.codex` one."""
        boost("config", "set", "agents.gemini.project_dir", ".agents")
        boost("install", "--local", "tdd-workflow")
        assert checkup.issues("project") == []
        assert checkup.notes() == [
            ("project-duplicate", LAYOUT_NOTE["codex"] % ("gemini", ""))]

    def test_one_duplicate_check_feeds_the_lines_and_the_notes(self, repo,
                                                               boost):
        """A caller asks :func:`checkup.project_duplicates` once and hands
        the answer to both, which then ask nothing of the disk; a
        repo-less project has none."""
        from boost_cli.core import integrity
        boost("config", "set", "agents.codex.project_dir", ".agents")
        boost("install", "--local", "tdd-workflow")
        base, skills = integrity.project_skills()
        dups = checkup.project_duplicates((base, skills))
        assert dups == checkup.project_duplicates() == [
            store.ProjectDuplicate("tdd-workflow", "gemini",
                                   ".gemini/skills/tdd-workflow",
                                   ".agents/skills/tdd-workflow", "codex",
                                   ".agents/skills/tdd-workflow")]
        assert checkup.notes(dups) == checkup.notes()
        assert checkup.project_duplicates((base, {})) == []
        assert checkup.project_duplicates((None, skills)) == []
        assert checkup.notes([]) == []
        # Handed a foreign duplicate, the project section counts it: the
        # list is read, not the disk.
        foreign = dataclasses.replace(dups[0], other_agent=None,
                                      other_row=None)
        assert checkup.issues("project", dups=[foreign]) == [Issue(
            "project-duplicate", FOREIGN_DUP["gemini"], True,
            "tdd-workflow")]
        assert checkup.notes([foreign]) == []

    def test_every_measured_host_has_its_sentence(self):
        assert set(checkup.HOST_DOES) == set(store.AGENTS_DIR_READERS)

    def test_a_copy_the_host_skips_says_nothing(self, repo, boost):
        """`gh skill install` of a skill with no description: neither host
        loads that copy, so neither reads the skill twice."""
        boost("install", "--local", "tdd-workflow")
        d = repo / ".agents" / "skills" / "tdd-workflow"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            "---\nname: tdd-workflow\nversion: 1.0.0\n---\nbody\n",
            encoding="utf-8")
        assert checkup.issues("project") == []
        assert checkup.notes() == []

    @pytest.mark.skipif(os.name == "nt", reason="symlinks need privilege")
    def test_agents_skills_linked_to_claudes_is_boosts_copy(self, repo,
                                                            boost):
        """`.agents/skills -> ../.claude/skills` shares Claude Code's skills
        with the other hosts. The `.agents` copy is boost's claude-code
        copy, so it is never another installer's to delete: deleting it
        deleted boost's, and `boost heal` put it back. Both hosts' lines
        are notes."""
        (repo / ".claude" / "skills").mkdir(parents=True)
        (repo / ".agents").mkdir()
        os.symlink("../.claude/skills", repo / ".agents" / "skills")
        boost("install", "--local", "tdd-workflow")
        via = " .claude/skills/tdd-workflow, through a symlink"
        assert checkup.issues("project") == []
        assert checkup.notes() == [
            ("project-duplicate", LAYOUT_NOTE[host] % ("claude-code", via))
            for host in ("codex", "gemini")]

    @pytest.mark.skipif(os.name == "nt", reason="symlinks need privilege")
    def test_boosts_dir_linked_into_agents_skills_is_boosts(self, repo,
                                                            boost):
        """`.gemini/skills -> ../.agents/skills`, made after the install:
        the `.agents` copy is boost's gemini copy, so neither line calls it
        another installer's. Codex reads boost's gemini copy beside its
        own, a note. Gemini CLI reads its own copy twice through the link,
        which is the fault: still an issue, naming the link."""
        boost("install", "--local", "tdd-workflow")
        (repo / ".agents").mkdir()
        shutil.move(str(repo / ".gemini" / "skills"),
                    str(repo / ".agents" / "skills"))
        os.symlink("../.agents/skills", repo / ".gemini" / "skills")
        rows = checkup.issues("project")
        assert [r for r in rows if r.check == "project-duplicate"] == [Issue(
            "project-duplicate", "project skill tdd-workflow is in two dirs "
            "Gemini CLI reads, boost's .gemini/skills/tdd-workflow and "
            ".agents/skills/tdd-workflow — Gemini CLI loads the .agents copy "
            "and warns \"Skill conflict detected\" each session; both paths "
            "are one dir through a symlink, boost's Gemini CLI copy, so "
            "neither is spare and no boost command removes one: Gemini CLI "
            "reads it twice until that symlink goes, and deleting either "
            "path through it deletes boost's copy", True, "tdd-workflow")]
        assert checkup.notes() == [(
            "project-duplicate", LAYOUT_NOTE["codex"] % (
                "gemini", " .gemini/skills/tdd-workflow, through a symlink"))]


class TestAgentDirs:
    def test_a_skill_gemini_discovers_twice(self, installed):
        mine = paths.home() / ".gemini" / "skills"
        mine.mkdir(parents=True)
        os.symlink(paths.store_dir() / "brainstorming", mine / "brainstorming")
        assert checkup.issues("agents") == [Issue(
            "duplicate-discovery", "skill brainstorming is discoverable twice "
            "by Gemini CLI — ~/.gemini/skills/brainstorming leads to "
            "~/.agents/skills/brainstorming, which it already reads natively; "
            "remove the duplicate with `boost heal --prune-duplicates`", True,
            "brainstorming")]
        assert checkup.issues("agents", agents_ok=False) == []

    @needs_modes
    def test_an_agent_dir_that_refuses_writes(self, installed, chmod_back):
        chmod_back(paths.home() / ".claude" / "skills")
        assert checkup.issues("agents") == [Issue(
            "agent-dir", "agent dir ~/.claude/skills is not writable — `chmod "
            "u+w ~/.claude/skills`, then `boost sync` writes what it missed")]

    def test_a_file_where_a_skills_dir_belongs(self, installed):
        shutil.rmtree(paths.home() / ".windsurf")
        (paths.home() / ".windsurf").write_text("x", encoding="utf-8")
        assert checkup.issues("agents") == [Issue(
            "agent-dir", "~/.windsurf/skills cannot be created: ~/.windsurf is "
            "not a directory — move ~/.windsurf aside, then `boost sync` "
            "relinks what it missed", True, str(paths.home() / ".windsurf"))]

    def test_a_blocked_dir_boost_writes_files_into(self, sandbox,
                                                   monkeypatch):
        rules = paths.home() / ".cursor" / "rules"
        monkeypatch.setattr(store, "blocked_agent_dirs",
                            lambda: [(rules, paths.home() / ".cursor")])
        monkeypatch.setattr(store, "unwritable_agent_dirs", lambda: [])
        monkeypatch.setattr(store, "duplicate_discovery", lambda: [])
        [row] = checkup.issues("agents")
        assert row.line.endswith(", then `boost sync` writes what it missed")
        assert row.subject == str(paths.home() / ".cursor")


class TestNothingIsWritten:
    """The MCP tool calls this read-only, under `catalog.no_rescan`."""

    def _tree(self, root: Path) -> dict[str, tuple[int, int]]:
        return {str(p): (p.lstat().st_size, p.lstat().st_mtime_ns)
                for p in root.rglob("*")}

    def test_a_missing_cache_and_a_missing_project_skill(self, tapped, boost,
                                                         tmp_path,
                                                         monkeypatch):
        from boost_cli.core import catalog
        repo = tmp_path / "proj"
        repo.mkdir()
        _git(repo, "init", "-q")
        monkeypatch.chdir(repo)
        boost("install", "--local", "tdd-workflow")
        for d in repo.rglob("tdd-workflow"):
            if d.is_dir():
                shutil.rmtree(d)
        registry.get(TAP).cache_file.unlink()
        before = self._tree(paths.home()), self._tree(repo)
        with catalog.no_rescan():
            rows = checkup.issues()
        assert (self._tree(paths.home()), self._tree(repo)) == before
        assert [r.check for r in rows] == ["tap", "project-skill"]
