# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost_doctor` runs the checks `boost doctor` runs, in its words.

Held-parity findings #22-#26: over a quarantined skill still in the canonical
store, a policy.json or a store that refuses every install, a project skill
that is missing or edited, a tap whose clone or catalog is broken, and a skill
Gemini CLI discovers twice, the MCP doctor answered "healthy — no issues
found" while `boost doctor` exited 1 naming each. Both now ask
:func:`checkup.issues`, so the lines below are the CLI's lines.

Driven through ``REGISTRY.call``, the way the server dispatches a
``tools/call``, and asserted as whole replies: a line that drifts, moves, or
is counted wrong shows up as a diff rather than passing a substring test.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from boost_cli.commands import configuration
from boost_cli.core import lockfile, paths, policy, projectlock, registry

HEAD = "installed skills: 1\ninstalled rules: 0 · workflows: 0\n"
CENSUS = "taps: 1 (5 items available)\n"
ONE = "1 issue(s) — run `boost doctor` for details"
# The listing note `boost doctor` prints too, uncounted, while brainstorming
# is linked for Claude Code.
NOTE = ("note: Claude Code's always-loaded skill listing: 66 chars across 1 "
        "skill in ~/.claude/skills. Claude Code keeps the listing within 1% of "
        "the model's context window and drops the least-used skills' "
        "descriptions past it\n")

needs_modes = pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="mode bits do not refuse writes here")


def _doctor() -> tuple[str, bool]:
    text, is_error = configuration.REGISTRY.call("boost_doctor", {})
    assert text is not None
    return text, is_error


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(repo),
         *args], check=True, capture_output=True, text=True).stdout.strip()


def _tap() -> registry.Tap:
    return registry.list_taps()[0]


def _commit_in_clone() -> tuple[str, str]:
    """Move the clone one commit past the one its catalog was scanned at."""
    clone = _tap().path
    before = _git(clone, "rev-parse", "HEAD")
    (clone / "NEW.md").write_text("x\n", encoding="utf-8")
    _git(clone, "add", "-A")
    _git(clone, "commit", "-qm", "more")
    return before, _git(clone, "rev-parse", "HEAD")


def _unhold(name: str) -> None:
    """What a quarantine made before it held the copy aside."""
    shutil.move(str(paths.held_skills_dir() / name),
                str(paths.store_dir() / name))

    def strip(lock):
        lock["skills"][name].pop("held_at")
    lockfile.mutate(strip)


@pytest.fixture()
def chmod_back():
    """Undo every mode change, so pytest can delete the tree."""
    changed: list[Path] = []

    def lock_down(p: Path) -> None:
        changed.append(p)
        p.chmod(0o555)
    yield lock_down
    for p in changed:
        p.chmod(0o755)


@pytest.fixture()
def project(sandbox, tmp_path, monkeypatch):
    """A git checkout the server's cwd sits in, as `boost_list` reads it."""
    repo = tmp_path / "proj"
    repo.mkdir()
    _git(repo, "init", "-q")
    monkeypatch.chdir(repo)
    return repo


class TestQuarantinedSkillStillLoadable:
    """#22: Gemini CLI and Codex read the store, so a copy left there loads."""

    def test_a_quarantined_copy_left_in_the_store_is_named(self, installed,
                                                           boost):
        boost("quarantine", "brainstorming")
        _unhold("brainstorming")
        assert _doctor() == (
            HEAD + CENSUS
            + "quarantined skill brainstorming is still in ~/.agents/skills, "
            "where Gemini CLI and Codex load it — run `boost heal`\n" + ONE,
            True)

    def test_a_sidelined_copy_left_in_the_store_is_named(self, installed):
        """What an older `boost disable` left: the lock row sidelined, the
        copy still in the store. The links stay, so the listing note does."""
        def sideline(lock):
            lock["skills"]["brainstorming"]["sidelined_by"] = "disable"
        lockfile.mutate(sideline)
        assert _doctor() == (
            HEAD + CENSUS
            + "sidelined skill brainstorming is still in ~/.agents/skills, "
            "where Gemini CLI and Codex load it — run `boost heal`\n"
            + NOTE + ONE, True)

    def test_an_agent_quarantine_could_not_unlink_is_named(self, installed,
                                                           boost):
        boost("quarantine", "brainstorming")

        def refuse(lock):
            lock["skills"]["brainstorming"]["refused_agents"] = ["cursor"]
        lockfile.mutate(refuse)
        assert _doctor() == (
            HEAD + CENSUS
            + "quarantined skill brainstorming may still be linked for cursor "
            "— run `boost quarantine brainstorming` again\n" + ONE, True)


class TestEveryInstallRefused:
    """#23: a policy or a store that refuses every install is not healthy."""

    def test_an_unparseable_policy(self, installed):
        p = paths.policy_path()
        p.write_text("{not json", encoding="utf-8")
        err = policy.check()
        assert err is not None and str(p) in err
        assert _doctor() == (
            HEAD + CENSUS
            + "%s — every install is refused until it is repaired; the next "
            "`boost policy set` moves it aside to policy.json.corrupt\n" % err
            + NOTE + ONE, True)

    def test_a_policy_value_unreadable_at_its_type(self, installed):
        paths.policy_path().write_text(json.dumps({"max_skills": "lots"}),
                                       encoding="utf-8")
        assert _doctor() == (
            HEAD + CENSUS
            + 'policy.json holds max_skills = "lots", which expects a whole '
            "number, or null for no limit — every install is refused until it "
            "is fixed with `boost policy set max_skills <int-or-null>`\n" + NOTE + ONE,
            True)

    @needs_modes
    def test_a_canonical_store_that_refuses_writes(self, installed,
                                                   chmod_back):
        chmod_back(paths.store_dir())
        assert _doctor() == (
            HEAD + CENSUS
            + "~/.agents/skills is not writable — every install is refused "
            "until it is fixed; run `chmod u+w ~/.agents/skills`\n" + NOTE + ONE,
            True)


class TestProjectSkills:
    """#24: `boost_install` scope "project" writes these; doctor read none."""

    @pytest.fixture()
    def local(self, tapped, boost, project):
        boost("install", "--local", "tdd-workflow")
        return project

    def test_a_project_skill_whose_files_are_gone(self, local):
        for copy in local.rglob("tdd-workflow"):
            if copy.is_dir():
                shutil.rmtree(copy)
        assert _doctor() == (
            "installed skills: 0\ninstalled rules: 0 · workflows: 0\n" + CENSUS
            + "project skill tdd-workflow is in .boost but its files are gone "
            "— run `boost sync`\n" + ONE, True)

    def test_an_edited_project_skill(self, local):
        md = next(local.rglob("tdd-workflow/SKILL.md"))
        md.write_text(md.read_text(encoding="utf-8") + "\nedited\n",
                      encoding="utf-8")
        assert _doctor() == (
            "installed skills: 0\ninstalled rules: 0 · workflows: 0\n" + CENSUS
            + "project skill tdd-workflow modified since install — run `boost "
            "reinstall tdd-workflow --local` to discard local edits\n" + ONE,
            True)

    def test_a_copy_gemini_cli_and_codex_also_read(self, local):
        """Another installer's `.agents/skills` copy beside boost's: both
        hosts read the skill twice, and the CLI exits 1 naming each."""
        d = local / ".agents" / "skills" / "tdd-workflow"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            "---\nname: tdd-workflow\ndescription: theirs\n---\nbody\n",
            encoding="utf-8")
        assert _doctor() == (
            "installed skills: 0\ninstalled rules: 0 · workflows: 0\n" + CENSUS
            + "project skill tdd-workflow is in two dirs Codex reads, boost's "
            ".codex/skills/tdd-workflow and .agents/skills/tdd-workflow — "
            "Codex lists both copies to the model; no boost command removes "
            "only its Codex copy, so keep boost's and remove "
            ".agents/skills/tdd-workflow with the installer that wrote it: "
            "that copy is the installer's, not boost's\n"
            "project skill tdd-workflow is in two dirs Gemini CLI reads, "
            "boost's .gemini/skills/tdd-workflow and "
            ".agents/skills/tdd-workflow — Gemini CLI loads the .agents copy "
            "and warns \"Skill conflict detected\" each session; no boost "
            "command removes only its Gemini CLI copy, so keep boost's and "
            "remove .agents/skills/tdd-workflow with the installer that wrote "
            "it: that copy is the installer's, not boost's\n"
            "2 issue(s) — run `boost doctor` for details", True)

    def test_boosts_own_copy_for_another_agent_is_a_note(self, tapped, boost,
                                                          project):
        """`agents.codex.project_dir = .agents`: Gemini CLI reads boost's
        codex copy beside its own. Nothing boost runs clears that (a copy
        deleted by hand comes back with `boost heal` or `boost sync`), so
        the reply notes it, uncounted, as the CLI does."""
        boost("config", "set", "agents.codex.project_dir", ".agents")
        boost("install", "--local", "tdd-workflow")
        assert _doctor() == (
            "installed skills: 0\ninstalled rules: 0 · workflows: 0\n" + CENSUS
            + "note: project skill tdd-workflow: the repo's layout makes "
            "Gemini CLI read it from two dirs boost writes, "
            ".gemini/skills/tdd-workflow and .agents/skills/tdd-workflow "
            "(boost's codex copy), so Gemini CLI loads the .agents copy and "
            "warns \"Skill conflict detected\" each session; both are "
            "boost's copies of the same skill, so it is harmless to leave\n"
            + configuration.DOCTOR_CLEAN, False)

    def test_a_project_lock_that_does_not_parse(self, local):
        lock = local / ".boost" / "skill-lock.json"
        lock.write_text("{broken", encoding="utf-8")
        err = projectlock.check(local)
        assert err is not None
        assert _doctor() == (
            "installed skills: 0\ninstalled rules: 0 · workflows: 0\n" + CENSUS
            + "%s — boost sees no project skills here and refuses to install "
            "or uninstall any until it is repaired; %s\n"
            % (err, projectlock.remedy(local, err)) + ONE, True)


class TestTapsThatCannotAnswer:
    """#25: a failing tap is a line of its own, and not counted as synced."""

    def test_a_catalog_scanned_at_another_commit(self, installed):
        before, after = _commit_in_clone()
        assert _doctor() == (
            HEAD + "taps: 0 of 1 synced (5 items available)\n"
            "tap fixture-tap catalog is stale (scanned at %s, clone at %s) — "
            "run `boost heal`\n" % (before[:7], after[:7]) + NOTE + ONE, True)

    def test_a_clone_that_lost_its_git_dir(self, installed):
        shutil.rmtree(_tap().path / ".git")
        assert _doctor() == (
            HEAD + "taps: 0 of 1 synced (5 items available)\n"
            "tap fixture-tap is not a git repository (its .git is missing) — "
            "run `boost update fixture-tap` to re-clone it\n" + NOTE + ONE, True)

    def test_a_clone_off_its_pin(self, installed):
        pinned = _git(_tap().path, "rev-parse", "HEAD")
        registry.pin("fixture-tap", pinned)
        _before, moved = _commit_in_clone()
        assert _doctor() == (
            HEAD + "taps: 0 of 1 synced (5 items available)\n"
            "tap fixture-tap is pinned at %s but its clone is at %s — run "
            "`boost update fixture-tap` to return it, or `boost update --force "
            "fixture-tap` to follow its default branch\n"
            % (pinned[:7], moved[:7]) + NOTE + ONE, True)

    def test_a_missing_catalog_is_reported_not_rebuilt(self, installed):
        """The census used to rebuild it (`catalog.load_tap`), so a read-only
        tool wrote a cache and its own report could never name the gap."""
        cache = _tap().cache_file
        cache.unlink()
        assert _doctor() == (
            HEAD + "taps: 0 of 1 synced (0 items available)\n"
            "tap fixture-tap has no catalog cache — run `boost update "
            "fixture-tap`\n" + NOTE + ONE, True)
        assert not cache.exists()

    def test_a_failing_tap_still_counts_as_tapped(self, installed):
        """The setup note keys on the configured count, not the synced one:
        one broken tap must not send the agent to `boost tap --defaults`."""
        shutil.rmtree(_tap().path / ".git")
        text, _ = _doctor()
        assert "boost tap --defaults" not in text


class TestAgentDirs:
    """#26: two checks that existed only in the CLI doctor."""

    def test_a_skill_gemini_discovers_twice(self, installed):
        mine = paths.home() / ".gemini" / "skills"
        mine.mkdir(parents=True)
        os.symlink(paths.store_dir() / "brainstorming", mine / "brainstorming")
        assert _doctor() == (
            HEAD + CENSUS
            + "skill brainstorming is discoverable twice by Gemini CLI — "
            "~/.gemini/skills/brainstorming leads to "
            "~/.agents/skills/brainstorming, which it already reads natively; "
            "remove the duplicate with `boost heal --prune-duplicates`\n" + NOTE + ONE,
            True)

    @needs_modes
    def test_an_agent_dir_boost_cannot_write(self, installed, chmod_back):
        chmod_back(paths.home() / ".claude" / "skills")
        assert _doctor() == (
            HEAD + CENSUS
            + "agent dir ~/.claude/skills is not writable — `chmod u+w "
            "~/.claude/skills`, then `boost sync` writes what it missed\n"
            + NOTE + ONE, True)

    def test_a_block_no_skill_link_names_is_counted(self, boost, tapped):
        # Installed for Claude Code alone, so no link is due in Windsurf's
        # dir and nothing in the sync plan names the file in its way.
        boost("install", "brainstorming", "--agent", "claude-code")
        assert not (paths.home() / ".windsurf").exists()
        (paths.home() / ".windsurf").write_text("x", encoding="utf-8")
        assert _doctor() == (
            HEAD + CENSUS
            + "~/.windsurf/skills cannot be created: ~/.windsurf is not a "
            "directory — move ~/.windsurf aside, then `boost sync` relinks "
            "what it missed\n" + NOTE + ONE, True)

    def test_a_block_a_skill_link_already_names_is_not_counted_again(
            self, installed):
        # The sync plan's line for the link already names the file and its
        # fix; the dir line would state the same fault a second time, and
        # count it twice.
        shutil.rmtree(paths.home() / ".windsurf")
        (paths.home() / ".windsurf").write_text("x", encoding="utf-8")
        assert _doctor() == (
            HEAD + CENSUS
            + "brainstorming not linked for windsurf: ~/.windsurf is in the "
            "way and is not boost's — ask the user to move or delete it, then "
            "run `boost sync`\n" + NOTE
            + "1 issue(s) — 1 is the user's to change, and `boost sync` "
            "leaves it", True)


class TestTheCleanReply:
    """Not "healthy": git, config shape, the journal and the logs are still
    `boost doctor`'s alone, so a clean reply says what it covered."""

    CLEAN = ("no issues found — checked installs, store, lock file, links, "
             "taps, policy, project skills and agent dirs; `boost doctor` "
             "runs the full check")

    def test_it_names_what_it_checked(self, installed):
        assert _doctor() == (HEAD + CENSUS + NOTE + self.CLEAN, False)

    def test_no_reply_claims_health_any_more(self, installed):
        assert "healthy" not in _doctor()[0]

    def test_an_untapped_machine_keeps_its_setup_note(self, sandbox):
        text, is_error = _doctor()
        assert self.CLEAN not in text and is_error is False
        assert text.splitlines()[-1].startswith("no registries tapped")

    def test_a_new_row_beside_a_sync_fix_still_reads_as_doctors(
            self, installed):
        """`_doctor_verdict` credits `boost sync` with what is left over, and
        sync fixes no tap: the shared rows take the generic verdict."""
        (paths.store_dir() / "pr-me").mkdir()
        (paths.store_dir() / "pr-me" / "SKILL.md").write_text(
            "# m\n", encoding="utf-8")
        shutil.rmtree(_tap().path / ".git")
        text, is_error = _doctor()
        assert text.splitlines()[-1] == \
            "2 issue(s) — run `boost doctor` for details"
        assert is_error is True


class TestTheDescriptionNamesTheNewLines:
    @staticmethod
    def _desc() -> str:
        return {s["name"]: s["description"]
                for s in configuration.REGISTRY.specs()}["boost_doctor"]

    def test_it_names_the_census_and_the_clean_reply(self):
        """Each line a check adds is CHECKUP_LINES' to pin, below."""
        desc = self._desc()
        for phrase in ("N of M synced", "`boost doctor` runs the full check"):
            assert phrase in desc, phrase

    def test_it_no_longer_promises_a_bare_healthy(self):
        assert "healthy" not in self._desc()


#: Every line ``core/checkup`` can add to the reply, by a fragment of its
#: template there, beside the words boost_doctor's description names it by.
#: The first pass named five classes and a test of five hand-picked phrases
#: passed while the project-lock line and the sidelined line went unnamed.
CHECKUP_LINES = (
    ("the next `boost policy set` moves it aside",
     "a policy.json or canonical store that refuses every install"),
    ("policy.json holds %s = %s",
     "a policy.json or canonical store that refuses every install"),
    ("every install is refused until it is fixed; %s",
     "a policy.json or canonical store that refuses every install"),
    ("tap %s not cloned — run `boost update %s` to clone it at its pin",
     "not cloned"),
    ("tap %s not cloned — run `boost update`", "not cloned"),
    ("registry.broken_clone_line", "a broken clone"),
    ("tap %s is pinned at %s but its clone is at %s", "a clone off its pin"),
    ("tap %s has %s in its clone", "a git lock file in its clone"),
    ("tap %s has no catalog cache", "no catalog cache"),
    ("tap %s catalog is stale", "a stale catalog"),
    ("%s skill %s is still in %s, where Gemini CLI and Codex load it",
     "a quarantined or sidelined skill an agent may still load"),
    ("quarantined skill %s may still be linked for %s",
     "a quarantined or sidelined skill an agent may still load"),
    ("boost sees no project skills here",
     "a project lock file (.boost/skill-lock.json) boost cannot read"),
    ("its tap has moved since the project lock was written",
     "a project skill that is missing"),
    ("project skill %s is missing %s — run `boost heal`",
     "a project skill that is missing"),
    ("project skill %s is in .boost but its files are gone",
     "a project skill that is missing"),
    ("project skill %s modified since install", "edited"),
    ("project skill %s was never written for %s",
     "never written for an enabled agent"),
    ("is reached through a symlink inside the repo",
     "reached through a symlink inside the repo"),
    ("project skill %s is in two dirs %s reads",
     "one Gemini CLI or Codex also reads from another copy in .agents/skills"),
    ("no boost command removes only its %s copy",
     "one Gemini CLI or Codex also reads from another copy in .agents/skills"),
    ("the repo's layout makes %s read it from two dirs boost writes",
     "a project skill the repo's layout makes Gemini CLI or Codex read from "
     "two dirs boost writes"),
    ("both paths are one dir through a symlink, boost's %s copy",
     "one Gemini CLI or Codex also reads from another copy in .agents/skills"),
    ("skill %s is discoverable twice by %s",
     "a skill an agent such as Gemini CLI discovers twice"),
    ("holds %s into it (%s)",
     "links into the store a host such as Antigravity CLI reads twice"),
    ("%s — %s, then `boost sync` %s what it missed",
     "an agent dir boost cannot write"),
    ("agent dir %s — %s, then `boost sync` writes what it missed",
     "an agent dir boost cannot write"),
)

#: Templates in core/checkup that are not a line of their own.
NOT_A_LINE = (
    "no doctor section %r (one of %s)",              # a caller's ValueError
    " once %s is %s",                                # the no-cache line's tail
    " %s, through a symlink",                        # a layout note's via
    " and %d more",                                  # an agent note's cap
    "%d links",                                      # an agent note's count
    "`git -C %s checkout -- %s` restores the committed cop%s, or ",
)

#: Templates of a line only `boost doctor` prints: ``checkup.short_copy_notes``.
DOCTOR_ALONE = (
    "%s installed without some of %s files, because an older boost did "
    "not follow a link that leads to another link — `boost reinstall %s` "
    "adds them",
    "%d skills were",                                # its count
)


def _checkup_sources() -> set[str]:
    """Every ``"..." % args`` template in core/checkup, and every
    ``module.*_line(...)`` it calls for a line written elsewhere."""
    from boost_cli.core import checkup
    return _templates(Path(checkup.__file__).read_text(encoding="utf-8"))


def _templates(src: str) -> set[str]:
    """What :func:`_checkup_sources` reads out of one module's source.

    A function mutmut named ``*__mutmut_<n>`` is one mutant of the code and
    is skipped; ``*__mutmut_orig`` is the code as written and is read.
    """
    import ast
    import re

    tree = ast.parse(src)
    mutant = re.compile(r"__mutmut_\d+$")
    for fn in ast.walk(tree):
        if (isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                and mutant.search(fn.name)):
            fn.body = []
    found = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod)
                and isinstance(node.left, ast.Constant)
                and isinstance(node.left.value, str)):
            found.add(node.left.value)
        elif (isinstance(node, ast.Call)
              and isinstance(node.func, ast.Attribute)
              and isinstance(node.func.value, ast.Name)
              and node.func.attr.endswith("_line")):
            found.add("%s.%s" % (node.func.value.id, node.func.attr))
    return found


class TestTheDescriptionNamesEveryLineTheChecksWrite:
    """Bar 4: a reply that gains a line names it in tools/list."""

    @staticmethod
    def _desc() -> str:
        return {s["name"]: s["description"]
                for s in configuration.REGISTRY.specs()}["boost_doctor"]

    # pytest.param, not ``ids=[...]``: pytest 9.2 re-escapes a list id on
    # every collection in one process, and mutmut collects twice -- see
    # test_its_ids_survive_a_second_collection_in_one_process.
    @pytest.mark.parametrize("fragment,named", [
        pytest.param(f, n, id=f) for f, n in CHECKUP_LINES])
    def test_the_description_names_the_line(self, fragment, named):
        assert named in self._desc()

    def test_every_line_checkup_writes_has_a_row(self):
        """A template added to core/checkup without a row here fails, so
        its line cannot reach the reply unnamed."""
        sources = _checkup_sources()
        unnamed = sorted(s for s in sources
                         if s not in NOT_A_LINE + DOCTOR_ALONE
                         and not any(f in s for f, _ in CHECKUP_LINES))
        assert unnamed == []

    def test_the_scan_skips_mutmut_copies_only(self):
        """Under the mutation gate core/checkup is mutmut's rewrite, which
        holds every mutant as its own function -- `"XXonce %s isXX"`,
        `"ONCE %S IS"` -- next to `__mutmut_orig`, the code as written. The
        stats run read those copies as lines nobody named, and failed the
        shard before a mutant ran (PR #1498, mutation-plan)."""
        src = ('def x_f__mutmut_orig(a):\n    return "kept %s" % a\n'
               'def x_f__mutmut_1(a):\n    return "XXkept %sXX" % a\n'
               'def xǁCǁm__mutmut_12(self, a):\n    return "KEPT %S" % a\n'
               'def plain(a):\n    return "also %s" % a\n')
        assert _templates(src) == {"kept %s", "also %s"}

    def test_every_row_still_matches_a_line(self):
        """And a row whose template is gone fails too, so this table stays
        the list of what the reply can say rather than of what it once did."""
        sources = _checkup_sources()
        stale = [f for f, _ in CHECKUP_LINES
                 if not any(f in s for s in sources)]
        assert stale == []
        assert [s for s in NOT_A_LINE + DOCTOR_ALONE
                if s not in sources] == []

    def test_its_ids_survive_a_second_collection_in_one_process(self):
        """mutmut lists the suite and then runs the clean tests in ONE
        process, so every id is collected twice. pytest 9.2 escapes an id
        given through ``ids=[...]`` again on each pass -- ``—`` reads
        ``\\u2014`` the first time and ``\\\\u2014`` the second -- and the
        clean run then asks for ids that no longer exist: pytest exits 4 and
        six mutation shards stopped before a mutant ran (PR #1498)."""
        script = (
            "import sys, pytest\n"
            "seen = []\n"
            "class P:\n"
            "    def pytest_collection_modifyitems(self, items):\n"
            "        seen.append(sorted(i.nodeid for i in items))\n"
            "for _ in range(2):\n"
            "    pytest.main(['-qqq', '--collect-only', '-o', 'addopts=',\n"
            "                 '-p', 'no:cacheprovider', '-p', 'no:randomly',\n"
            "                 sys.argv[1] + '::TestTheDescriptionNames"
            "EveryLineTheChecksWrite'], plugins=[P()])\n"
            "first, second = seen\n"
            "print(sorted(set(first) ^ set(second)))\n"
            "sys.exit(0 if first and first == second else 1)\n")
        here = Path(__file__)
        done = subprocess.run(
            [sys.executable, "-c", script, str(here)],
            cwd=here.parents[2], capture_output=True, text=True,
            timeout=120, check=False)
        assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]


class TestBoostsOwnTapBeforeItsCatalogIsBuilt:
    """`builtin.ensure_tap` registers the tap and builds no catalog; the
    first search does. This tool used to build it, writing from a read-only
    call, where `boost doctor` names the gap — and now does the same."""

    def test_it_is_named_not_built_and_the_setup_note_stays(self, sandbox):
        from boost_cli.core import builtin
        tap = builtin.ensure_tap()
        assert not tap.cache_file.exists()
        assert _doctor() == (
            "installed skills: 0\ninstalled rules: 0 · workflows: 0\n"
            "taps: 0 + boost's own (0 items available)\n"
            "tap boost/builtin has no catalog cache — run `boost update "
            "boost/builtin`\n"
            "no registries tapped — nothing is searchable yet; ask the user "
            "to run `boost tap --defaults` to add the recommended ones\n"
            + ONE, True)
        assert not tap.cache_file.exists()
