# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Functional tests: skill-information commands — list, info, cat, edit,
preview, explain, log, home, deps, tag."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import types

import pytest

from boost_cli.commands import info
from boost_cli.core import paths


def _git_rule_tap(fixture_tap_src, dest, name="dep-mgmt",
                  description="Keep dependency manifests in sync with lockfiles.",
                  heading="Pin transitive versions",
                  body="Always pin transitive dependency versions."):
    """A real, tappable git repo carrying one rule with real frontmatter.

    Copied from the shared fixture tap rather than built from scratch so the
    result taps and scans exactly like a normal registry; the one rule added
    on top is what a test actually wants to install.
    """
    shutil.copytree(fixture_tap_src, dest)
    (dest / "rules").mkdir()
    (dest / "rules" / (name + ".mdc")).write_text(
        "---\nname: %s\nversion: 1.0.0\ndescription: %s\n---\n\n"
        "## %s\n\n%s\n" % (name, description, heading, body),
        encoding="utf-8")
    subprocess.run(["git", "-C", str(dest), "add", "-A"],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(dest), "commit", "-qm", "add rule"],
                   check=True, capture_output=True)
    return dest

def _force_tty(monkeypatch):
    """Make `info.sys.stdout.isatty()` report True for this test.

    `boost preview` (and `cat`/`home`) branch on `sys.stdout.isatty()` to
    decide between a rendered and a raw/piped output — right for a real
    terminal vs. a pipe, but pytest's `capsys` stream is never a tty, and it
    is also not a stable object to monkeypatch directly: pytest re-wraps
    `sys.stdout` in a new object between fixture setup and the test body
    (observed by id()), so a patch applied to "the" object during fixture
    setup lands on an object the test body no longer sees. Swapping the
    *command module's* `sys` reference instead (the same pattern already
    used for `discovery.py`'s curses tests) sidesteps that entirely: nothing
    here touches the real, capsys-captured `sys.stdout` that `print()`
    still writes to.
    """
    monkeypatch.setattr(info, "sys", types.SimpleNamespace(
        stdout=types.SimpleNamespace(isatty=lambda: True), stderr=sys.stderr))


def _lock():
    return json.loads(paths.lockfile_path().read_text(encoding="utf-8"))["skills"]


def _journal_events(action=None):
    out = []
    for line in paths.pulse_path().read_text(encoding="utf-8").splitlines():
        e = json.loads(line)
        if action is None or e.get("action") == action:
            out.append(e)
    return out


def _skill_dir(tmp_path, name):
    d = tmp_path / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: %s\ndescription: locally imported test skill\n"
        "version: 0.1.0\n---\n\n# %s\n\nBody.\n" % (name, name), encoding="utf-8")
    return d


def _skill_dir_extra(tmp_path, name, extra_frontmatter):
    """Like ``_skill_dir`` but with extra raw frontmatter lines (e.g. a
    ``requires:`` block) spliced in before the closing ``---``."""
    d = tmp_path / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: %s\ndescription: locally imported test skill\n"
        "version: 0.1.0\n%s---\n\n# %s\n\nBody.\n"
        % (name, extra_frontmatter, name), encoding="utf-8")
    return d


# ── list ─────────────────────────────────────────────────────────────────

class TestList:
    def test_table_and_count(self, boost, tapped):
        boost("install", "brainstorming", "commit-messages")
        r = boost("list")
        assert "NAME" in r.out and "VERSION" in r.out and "FLAGS" in r.out
        assert "brainstorming" in r.out and "1.4.0" in r.out
        assert "commit-messages" in r.out and "1.0.2" in r.out
        # abbreviated agents column: the linked ones, sorted as a rule's
        # agents are (`integrity.written_agent_names`), then `+` and the
        # agents that read the canonical store with no link. Leaving those
        # out told a Gemini or Codex user the skill had not reached them.
        assert "antigravity·claude·cursor·windsurf +codex·gemini" in r.out
        assert "+agents read ~/.agents/skills directly, with no link" in r.out
        assert "2 skills" in r.out

    def test_json_pure_with_fields(self, boost, installed):
        r = boost("list", "--json")
        data = json.loads(r.out)
        # structured by kind so rules/workflows show up too (not just skills),
        # plus "project" for anything installed into the current repo.
        assert set(data) == {"skills", "rules", "workflows", "project"}
        assert list(data["skills"]) == ["brainstorming"]
        assert data["rules"] == {} and data["workflows"] == {}
        assert data["project"] == {}
        e = data["skills"]["brainstorming"]
        assert e["version"] == "1.4.0"
        assert e["tap"] == "fixture-tap"
        # the lock records real symlinks only, so gemini (which reads the
        # canonical store directly) is absent by design
        assert e["agents"] == ["claude-code", "windsurf", "cursor",
                               "antigravity"]
        assert e["pinned"] is False

    def test_tag_filter(self, boost, tapped):
        boost("install", "brainstorming", "commit-messages")
        boost("tag", "brainstorming", "+fav")
        r = boost("list", "--tag", "fav")
        assert "brainstorming" in r.out
        assert "commit-messages" not in r.out
        assert "1 skill" in r.out
        assert "#fav" in r.out                    # FLAGS column
        r = boost("list", "--tag", "#nosuch")
        assert "no skills installed with tag #nosuch" in r.out

    def test_sidelined_flag(self, boost, tapped):
        boost("install", "brainstorming", "jira-integration", "--no-deps")
        boost("focus", "brainstorming")
        r = boost("list")
        assert "sidelined:focus" in r.out
        r = boost("list", "--json")
        data = json.loads(r.out)
        assert data["skills"]["jira-integration"]["sidelined_by"] == "focus"
        assert "sidelined_by" not in data["skills"]["brainstorming"]

    def test_empty_state_hint(self, boost, sandbox):
        r = boost("list")
        assert "no skills installed" in r.out
        assert "boost quickstart && boost search <topic>" in r.out

    def test_empty_state_hint_counts_only_the_users_taps(self, boost, sandbox):
        # The `boost quickstart` half of the hint is useful exactly while
        # nothing is tapped — and boost's own tap does not change that.
        from boost_cli.core import builtin
        builtin.ensure_tap()
        r = boost("list")
        assert "boost quickstart && boost search <topic>" in r.out

    def _seed_rule(self, name="team-rules"):
        from boost_cli.core import lockfile
        lockfile.set_rule(name, {
            "kind": "rule", "version": "2.0.0", "tap": "acme/rules",
            "materializations": [{"agent": "claude-code", "mode": "claude"},
                                 {"agent": "cursor", "mode": "file"}]})

    def _seed_workflow(self, name="ship-it"):
        from boost_cli.core import lockfile
        lockfile.set_workflow(name, {
            "kind": "workflow", "version": "1.2.0", "tap": "acme/wf", "slot": "commands",
            "materializations": [{"agent": "claude-code", "slot": "commands"}]})

    def test_lists_installed_rules_and_workflows(self, boost, sandbox):
        self._seed_rule()
        self._seed_workflow()
        r = boost("list")
        assert "installed rules" in r.out
        assert "team-rules" in r.out and "2.0.0" in r.out
        assert "claude·cursor" in r.out          # materialized agents column
        assert "1 rule installed" in r.out
        assert "installed workflows" in r.out
        assert "ship-it" in r.out and "commands" in r.out  # SLOT column
        assert "1 workflow installed" in r.out

    def test_quarantined_rule_shows_flags_and_no_stale_agents(self, boost, sandbox):
        # A quarantined rule's `materializations` still names the agents its
        # stash would restore on release — but nothing is on disk right now,
        # so the AGENTS column must not report them as if it were.
        from boost_cli.core import lockfile
        self._seed_rule()
        entry = lockfile.get_rule("team-rules")
        entry["quarantined"] = True
        lockfile.set_rule("team-rules", entry)
        r = boost("list")
        assert "FLAGS" in r.out
        assert "quarantined" in r.out
        assert "claude·cursor" not in r.out

    def test_pinned_rule_shows_flags(self, boost, sandbox):
        # Before the FLAGS column, `pin dotnet-build` set "pinned": true in
        # the lock but the table rendered a pinned rule byte-identical to an
        # unpinned one — a reader had no way to see what `update` will skip.
        self._seed_rule()
        boost("pin", "team-rules")
        r = boost("list")
        assert "pinned" in r.out

    def test_rules_and_workflows_show_without_skills(self, boost, sandbox):
        # empty-state must not fire (and hide them) when only non-skills exist.
        self._seed_rule()
        r = boost("list")
        assert "no skills installed" not in r.out
        assert "team-rules" in r.out

    def test_json_includes_all_kinds(self, boost, sandbox):
        self._seed_rule()
        self._seed_workflow()
        data = json.loads(boost("list", "--json").out)
        assert list(data["rules"]) == ["team-rules"]
        assert data["rules"]["team-rules"]["version"] == "2.0.0"
        assert list(data["workflows"]) == ["ship-it"]

    def test_tag_filter_excludes_rules_and_workflows(self, boost, sandbox):
        # --tag is a skill-only concept: rules/workflows must not leak into it.
        self._seed_rule()
        r = boost("list", "--tag", "fav")
        assert "team-rules" not in r.out
        assert "no skills installed with tag #fav" in r.out

    # ── the agent table is read once per command ─────────────────────────
    # Every AGENTS cell asks which agents boost still writes for, and each
    # answer re-read the agent table: 469 `known_agents()` calls for 92
    # skills, ~90% of `boost list`. One read per command now -- not per
    # process, since `boost mcp` is long-lived and agent dirs can appear.

    def _every_kind(self, boost, tmp_path, monkeypatch):
        repo = tmp_path / "myrepo"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        boost("install", "brainstorming", "tdd-workflow")
        boost("install", "commit-messages", "--local")
        self._seed_rule()
        self._seed_workflow()

    def _count_reads(self, monkeypatch):
        from boost_cli.core import agents
        reads: list[int] = []
        real = agents.known_agents
        monkeypatch.setattr(agents, "known_agents",
                            lambda: (reads.append(1), real())[1])
        return reads

    @staticmethod
    def _rows(text):
        return {ln.split()[0]: ln for ln in text.splitlines() if ln.strip()}

    def test_the_agent_table_is_read_once_per_list(self, boost, tapped,
                                                   tmp_path, monkeypatch):
        self._every_kind(boost, tmp_path, monkeypatch)
        reads = self._count_reads(monkeypatch)
        r = boost("list")
        rows = self._rows(r.out)
        for name in ("brainstorming", "tdd-workflow"):
            assert "antigravity·claude·cursor·windsurf +codex·gemini" in \
                rows[name]
        assert "claude·codex·cursor·gemini·windsurf" in rows["commit-messages"]
        assert "+" not in rows["commit-messages"]
        assert "claude·cursor" in rows["team-rules"]
        assert " claude " in rows["ship-it"]
        assert "+agents read ~/.agents/skills directly, with no link" in r.out
        # Five rows across three kinds and both scopes: still one read.
        assert len(reads) == 1

    def test_each_list_reads_the_agent_table_afresh(self, boost, tapped,
                                                    tmp_path, monkeypatch):
        self._every_kind(boost, tmp_path, monkeypatch)
        reads = self._count_reads(monkeypatch)
        boost("list")
        boost("config", "set", "agents.cursor.enabled", "false")
        reads.clear()
        rows = self._rows(boost("list").out)
        # The second list saw the edit: a table memoised for the process
        # would still name cursor here.
        assert "antigravity·claude·windsurf +codex·gemini" in \
            rows["brainstorming"]
        assert "cursor" not in rows["team-rules"]
        assert len(reads) == 1

    # ── --kind ───────────────────────────────────────────────────────────
    # `boost list` prints three sections, so on a machine with 25 skills the
    # one rule is off the top of the screen. --kind is how you ask for the
    # section you meant.

    def test_kind_rule_shows_only_rules(self, boost, tapped):
        boost("install", "brainstorming")
        self._seed_rule()
        self._seed_workflow()
        r = boost("list", "--kind", "rule")
        assert "team-rules" in r.out
        assert "1 rule installed" in r.out
        assert "brainstorming" not in r.out
        assert "ship-it" not in r.out
        assert "installed skills" not in r.out
        assert "installed workflows" not in r.out

    def test_kind_workflow_keeps_the_slot_column(self, boost, sandbox):
        self._seed_rule()
        self._seed_workflow()
        r = boost("list", "--kind", "workflow")
        assert "ship-it" in r.out and "SLOT" in r.out and "commands" in r.out
        assert "team-rules" not in r.out

    def test_kind_skill_excludes_rules_and_workflows(self, boost, tapped):
        boost("install", "brainstorming")
        self._seed_rule()
        r = boost("list", "--kind", "skill")
        assert "brainstorming" in r.out
        assert "team-rules" not in r.out

    def test_kind_json_keeps_the_four_key_shape(self, boost, sandbox):
        # Consumers key off a stable envelope: the other kinds go empty rather
        # than disappearing, so `data["skills"]` never raises under --kind.
        self._seed_rule()
        self._seed_workflow()
        data = json.loads(boost("list", "--kind", "rule", "--json").out)
        assert set(data) == {"skills", "rules", "workflows", "project"}
        assert list(data["rules"]) == ["team-rules"]
        assert data["workflows"] == {} and data["skills"] == {}

    def test_kind_empty_state_names_the_kind(self, boost, sandbox):
        # "no skills installed" while asking for rules is the wrong answer to
        # the question asked, and sends you looking for a skill that never was.
        r = boost("list", "--kind", "rule")
        assert "no rules installed" in r.out
        assert "no skills installed" not in r.out

    def test_kind_rejects_an_unknown_kind(self, boost, sandbox):
        r = boost("list", "--kind", "skils", expect=None)
        assert r.rc != 0
        assert "skils" in r.err or "invalid choice" in r.err

    def test_kind_non_skill_with_tag_is_an_error_not_an_empty_table(self, boost, sandbox):
        # Tags only exist on skills. Printing an empty rule table would read as
        # "you have no rules", which is a different and false statement.
        self._seed_rule()
        r = boost("list", "--kind", "rule", "--tag", "fav", expect=None)
        assert r.rc != 0
        assert "tag" in (r.err + r.out).lower()

    def test_kind_skill_with_tag_still_works(self, boost, tapped):
        boost("install", "brainstorming", "commit-messages")
        boost("tag", "brainstorming", "+fav")
        r = boost("list", "--kind", "skill", "--tag", "fav")
        assert "brainstorming" in r.out
        assert "commit-messages" not in r.out


# ── info ─────────────────────────────────────────────────────────────────

class TestInfo:
    def test_installed_fields(self, boost, installed, monkeypatch):
        monkeypatch.setenv("COLUMNS", "400")   # `agents` wraps at 80
        r = boost("info", "brainstorming")
        assert "brainstorming" in r.out
        assert "Structured ideation & divergent-thinking facilitation" in r.out
        assert re.search(r"version\s+1\.4\.0", r.out)
        assert re.search(r"tap\s+fixture-tap", r.out)
        assert "~/.agents/skills/brainstorming" in r.out   # ~-contracted store
        assert re.search(r"quality\s+95/100", r.out)
        # The linked agents, then the two that read the store with no link,
        # in boost_install's words.
        assert re.search(r"agents\s+antigravity, claude-code, cursor, windsurf; "
                         r"codex, gemini \(read the store directly\)$",
                         r.out, re.M)
        assert re.search(r"pinned\s+no", r.out)
        assert re.search(r"quarantined\s+no", r.out)
        # D17: identity-card badges beneath the name
        assert "[installed]" in r.out
        assert "[fixture-tap]" in r.out

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="git checks symlinks out as plain files on "
                               "Windows by default")
    def test_size_is_what_an_install_copies_when_the_tap_ships_links(
            self, boost, sandbox, tmp_path):
        # A tap that ships SKILL.md as a link to shared prose: install copies
        # the target's bytes, so info must count them before the install too.
        # (It said 0B once dir_size stopped following links for compact.)
        repo = tmp_path / "linked"
        (repo / "shared").mkdir(parents=True)
        body = "---\nname: bee\ndescription: a linked skill\n---\n\n" + "b" * 3000
        (repo / "shared" / "b.md").write_text(body, encoding="utf-8")
        (repo / "skills" / "b").mkdir(parents=True)
        (repo / "skills" / "b" / "SKILL.md").symlink_to("../../shared/b.md")
        # A linked directory, and a name install skips.
        (repo / "shared" / "docs").mkdir()
        (repo / "shared" / "docs" / "y.md").write_text("y" * 800,
                                                      encoding="utf-8")
        (repo / "skills" / "b" / "docs").symlink_to("../../shared/docs")
        (repo / "skills" / "b" / "__pycache__").mkdir()
        (repo / "skills" / "b" / "__pycache__" / "x.pyc").write_bytes(b"c" * 900)
        for cmd in (["init", "-q", "-b", "main"], ["add", "-A"],
                    ["-c", "user.email=t@example.test", "-c", "user.name=T",
                     "-c", "commit.gpgsign=false", "commit", "-qm", "init"]):
            subprocess.run(["git", "-C", str(repo), *cmd], check=True)
        boost("tap", str(repo))
        before = json.loads(boost("info", "bee", "--json").out)
        boost("install", "bee")
        after = json.loads(boost("info", "bee", "--json").out)
        assert before["size"] == after["size"] == len(body.encode("utf-8")) + 800
        assert before["files"] == after["files"] == 2

    def test_info_reports_sidelined_by(self, boost, tapped):
        boost("install", "brainstorming", "jira-integration", "--no-deps")
        boost("focus", "brainstorming")
        r = boost("info", "jira-integration")
        assert "[sidelined by focus]" in r.out
        assert re.search(r"sidelined by\s+focus", r.out)
        r = boost("info", "brainstorming")
        assert "sidelined by" not in r.out
        data = json.loads(boost("info", "jira-integration", "--json").out)
        assert data["installed"]["sidelined_by"] == "focus"

    def test_quarantined_skill_reports_no_agents(self, boost, installed):
        # unlink_agents removes every symlink at quarantine time — the lock's
        # `agents` field must follow, or info keeps claiming links that are
        # gone (and `list`'s AGENTS column keeps showing them too).
        boost("quarantine", "brainstorming")
        r = boost("info", "brainstorming")
        assert re.search(r"quarantined\s+yes", r.out)
        assert re.search(r"agents\s+\(none\)", r.out)
        assert "claude-code" not in r.out
        r = boost("list")
        assert "claude·windsurf·cursor" not in r.out
        assert "quarantined" in r.out

    def test_tap_only_skill(self, boost, tapped):
        r = boost("info", "jira-integration")
        assert re.search(r"latest\s+2\.1\.0", r.out)
        assert re.search(r"tap\s+fixture-tap", r.out)
        assert re.search(r"source\s+skills/jira-integration", r.out)
        assert "~/.agents/skills" not in r.out      # no store line
        assert "[not installed]" in r.out           # D17 badge for tap-only
        assert re.search(r"quality\s+\d+/100", r.out)

    def test_json_pure(self, boost, installed):
        r = boost("info", "brainstorming", "--json")
        data = json.loads(r.out)
        assert data["name"] == "brainstorming"
        assert data["tap"] == "fixture-tap"
        assert data["latest"] == "1.4.0"
        assert data["installed"]["version"] == "1.4.0"
        assert data["store"] == str(paths.store_dir() / "brainstorming")
        assert data["quality"] == 95
        assert data["files"] == 1

    def test_category_kv_row_and_json_field(self, boost, installed):
        # brainstorming declares no explicit `category`, so it falls back to
        # its first tag ("ideation") — see catalog._entry_category.
        r = boost("info", "brainstorming")
        assert re.search(r"category\s+ideation", r.out)
        data = json.loads(boost("info", "brainstorming", "--json").out)
        assert data["category"] == "ideation"

    def test_category_absent_is_null_in_json_and_no_kv_row(self, boost, tapped,
                                                            monkeypatch):
        # A cache written before catalog.CACHE_FORMAT 2 carries no `category`
        # key at all — degrade cleanly rather than printing "category  None".
        from boost_cli.core import catalog as core_catalog
        real_all_entries = core_catalog.all_entries

        def stripped():
            out = []
            for e in real_all_entries():
                e = dict(e)
                e.pop("category", None)
                out.append(e)
            return out

        monkeypatch.setattr(core_catalog, "all_entries", stripped)
        r = boost("info", "jira-integration")
        assert "category" not in r.out
        data = json.loads(boost("info", "jira-integration", "--json").out)
        assert data["category"] is None

    def test_unknown_rc1(self, boost, tapped):
        r = boost("info", "definitely-nope", expect=1)
        assert "no skill named 'definitely-nope' in any tap" in r.err

    def test_description_wraps_to_a_narrow_pane(self, boost, installed,
                                                 monkeypatch):
        # "Structured ideation & divergent-thinking facilitation" ran the kv
        # row to 69+ columns via a hardcoded textwrap width=62 that ignored
        # the real terminal — it neither shrank for a narrow pane nor grew
        # for a wide one.
        monkeypatch.setenv("COLUMNS", "60")
        r = boost("info", "brainstorming")
        for ln in r.out.split("\n"):
            # `tap url` is data, one unbreakable token: it overflows whole
            # rather than folding, and the fixture tap's is a long tmp path.
            if ln.strip().startswith("tap url "):
                assert len(ln.split()) == 3, ln
                continue
            assert len(ln) <= 60, ln
        assert "Structured ideation" in r.out
        assert "divergent-thinking" in r.out
        assert "facilitation" in r.out

    def test_description_does_not_wrap_needlessly_at_full_width(
            self, boost, installed, monkeypatch):
        monkeypatch.setenv("COLUMNS", "200")
        r = boost("info", "brainstorming")
        assert ("Structured ideation & divergent-thinking facilitation"
               in r.out)


class TestInfoQualifiedName:
    """`boost info owner/repo:skill` — the form the ambiguity error tells the
    user to type, which `info` itself used to reject as an invalid skill name
    because it fed the qualified string straight to `store.skill_store_dir`."""

    def test_ambiguity_hint_is_a_runnable_command(self, boost, rival_tap):
        # The headline regression: whatever the hint tells you to type must work.
        r = boost("info", "brainstorming", expect=1)
        assert "exists in multiple taps" in r.err
        m = re.search(r"qualify it, e\.g\. `([^`]+)`", r.err)
        assert m, "no qualified-name hint in: %s" % r.err
        r2 = boost("info", m.group(1))
        assert "invalid skill name" not in r2.err
        assert "brainstorming" in r2.out

    def test_qualifier_selects_the_named_tap(self, boost, rival_tap):
        r = boost("info", "rival-tap:brainstorming")
        assert re.search(r"latest\s+9\.9\.9", r.out)
        assert re.search(r"tap\s+rival-tap", r.out)
        assert "A rival ideation skill" in r.out
        r = boost("info", "fixture-tap:brainstorming")
        assert re.search(r"latest\s+1\.4\.0", r.out)
        assert re.search(r"tap\s+fixture-tap", r.out)

    def test_json_name_is_the_bare_skill_name(self, boost, rival_tap):
        data = json.loads(boost("info", "rival-tap:brainstorming", "--json").out)
        # The qualified string is a lookup key, never the skill's identity —
        # `--json | jq .name` has to feed back into `boost install`.
        assert data["name"] == "brainstorming"
        assert data["tap"] == "rival-tap"
        assert data["latest"] == "9.9.9"

    def test_finds_the_installed_copy_when_the_tap_agrees(self, boost, rival_tap):
        boost("install", "fixture-tap:brainstorming")
        r = boost("info", "fixture-tap:brainstorming")
        assert "[installed]" in r.out
        assert "~/.agents/skills/brainstorming" in r.out

    def test_another_taps_copy_is_not_reported_installed(self, boost, rival_tap):
        # brainstorming IS installed — but from fixture-tap. Asking about
        # rival-tap's must not describe fixture-tap's install as its own.
        boost("install", "fixture-tap:brainstorming")
        r = boost("info", "rival-tap:brainstorming")
        assert "[not installed]" in r.out
        assert re.search(r"latest\s+9\.9\.9", r.out)

    @staticmethod
    def _installed_tap_dropped_it(monkeypatch):
        # fixture-tap's HEAD no longer ships brainstorming (removed upstream,
        # then `update --taps-only`); rival-tap's copy, given a category so
        # its absence below is a real check, is the only row left.
        # At `load_tap`, which every read goes through: the whole-corpus
        # `all_entries` and the one-tap read an installed name takes.
        from boost_cli.core import catalog as core_catalog
        real_load_tap = core_catalog.load_tap

        def dropped(tap, rebuild=False):
            rows = []
            for e in real_load_tap(tap, rebuild):
                if e.get("name") == "brainstorming":
                    if e.get("tap") == "fixture-tap":
                        continue
                    e = dict(e, category="rival-category")
                rows.append(e)
            return rows

        monkeypatch.setattr(core_catalog, "load_tap", dropped)

    def test_an_installed_skill_is_never_described_by_another_taps_row(
            self, boost, rival_tap, monkeypatch):
        # Installed 1.4.0 from fixture-tap. With that tap's row gone, the card
        # fell back to rival-tap's: "update available" to 9.9.9, its text as
        # "upstream" and its category, all under "tap fixture-tap". boost_info
        # answers from the installed tap's row or none.
        boost("install", "fixture-tap:brainstorming")
        self._installed_tap_dropped_it(monkeypatch)
        r = boost("info", "brainstorming")
        assert "9.9.9" not in r.out
        assert "update available" not in r.out
        assert not re.search(r"^\s*latest\s", r.out, re.M)
        assert "upstream" not in r.out
        assert "A rival ideation skill" not in r.out
        assert "rival-category" not in r.out
        assert "[installed]" in r.out
        assert re.search(r"version\s+1\.4\.0", r.out)
        assert re.search(r"tap\s+fixture-tap", r.out)
        assert "Structured ideation" in r.out
        data = json.loads(boost("info", "brainstorming", "--json").out)
        assert data["latest"] is None
        assert data["category"] is None
        assert data["upstream_description"] is None
        assert data["tap"] == "fixture-tap"
        assert data["installed"]["version"] == "1.4.0"

    def test_a_lock_naming_no_tap_still_takes_the_first_skill_row(
            self, boost, rival_tap, monkeypatch):
        # An older lock recorded no tap: there is nothing to narrow by, so the
        # first skill row is still the best description there is.
        from boost_cli.core import lockfile
        boost("install", "fixture-tap:brainstorming")
        data = lockfile.read()
        data["skills"]["brainstorming"].pop("tap", None)
        lockfile.write(data)
        self._installed_tap_dropped_it(monkeypatch)
        data = json.loads(boost("info", "brainstorming", "--json").out)
        assert data["latest"] == "9.9.9"
        assert data["category"] == "rival-category"

    def test_unknown_skill_in_a_real_tap_still_errors(self, boost, rival_tap):
        r = boost("info", "rival-tap:definitely-nope", expect=1)
        assert "no skill named" in r.err
        assert "invalid skill name" not in r.err


# ── cat ──────────────────────────────────────────────────────────────────

class TestCat:
    def test_piped_output_equals_file(self, boost, installed):
        text = (paths.store_dir() / "brainstorming" / "SKILL.md").read_text(
            encoding="utf-8")
        r = boost("cat", "brainstorming")
        assert r.out == text                       # not a tty -> raw passthrough
        assert boost("cat", "brainstorming", "--raw").out == text

    def test_tap_only(self, boost, tapped):
        r = boost("cat", "cowboy-coding")
        assert "name: cowboy-coding" in r.out
        assert "# Cowboy Coding" in r.out
        assert "Always push straight to main." in r.out

    def test_unknown_rc1(self, boost, tapped):
        r = boost("cat", "nope", expect=1)
        assert "no skill named 'nope' in any tap" in r.err

    def test_qualified_name_picks_the_named_taps_copy(self, boost, rival_tap):
        # cat/preview/explain/deps share _resolve_skill_md, so the qualifier has
        # to reach the store lookup there too — not just in `info`.
        assert "The other tap's copy." in boost("cat", "rival-tap:brainstorming").out
        assert "Diverge — generate widely" in boost("cat", "fixture-tap:brainstorming").out

    def test_qualified_name_prefers_the_installed_copy_of_that_tap(self, boost,
                                                                   rival_tap):
        boost("install", "fixture-tap:brainstorming")
        store_md = paths.store_dir() / "brainstorming" / "SKILL.md"
        store_md.write_text(store_md.read_text(encoding="utf-8") + "\nlocal edit\n",
                            encoding="utf-8")
        # fixture-tap's copy is the installed one -> served from the store.
        assert "local edit" in boost("cat", "fixture-tap:brainstorming").out
        # rival-tap's is not installed -> served from its clone, unedited.
        assert "local edit" not in boost("cat", "rival-tap:brainstorming").out


class TestMcpReadHonoursTheQualifier:
    """`boost_read`'s `installed:` line answers about the item that was NAMED.

    `_for_tap` returns None when a `tap:` qualifier names a different tap than
    the installed record — its docstring is explicit that reporting tap A's
    lock entry for a `tap-b:` question "would describe another tap's install as
    this one's". `boost_read` derives `installed` from that same value, so it
    inherits the precision.

    Worth pinning because it is deliberately STRICTER than `mcp.hit_line`'s
    `[installed]` marker, which is name-keyed and documents its own
    false-positive rate. The two answer different questions — a search hit is
    one of ten lines, a read is about one named item — and someone reconciling
    them later should have to delete this test on purpose.
    """

    def test_the_named_taps_copy_decides_the_installed_line(self, boost,
                                                            rival_tap):
        from boost_cli.commands import configuration
        boost("install", "fixture-tap:brainstorming")

        installed, _ = configuration._tool_read(
            {"name": "fixture-tap:brainstorming"})
        other, _ = configuration._tool_read({"name": "rival-tap:brainstorming"})

        assert "installed: yes" in installed.split("\n\n")[0]
        assert "installed: no" in other.split("\n\n")[0]

    def test_the_uninstalled_copy_still_returns_its_own_body(self, boost,
                                                             rival_tap):
        # Saying "not installed" must not mean "no content": the whole point is
        # to read a thing before installing it.
        from boost_cli.commands import configuration
        boost("install", "fixture-tap:brainstorming")
        other, is_err = configuration._tool_read(
            {"name": "rival-tap:brainstorming"})
        assert is_err is False
        assert "The other tap's copy." in other


# ── edit ─────────────────────────────────────────────────────────────────

class TestEdit:
    def test_a_quarantined_skill_names_the_release_not_sync(self, boost,
                                                           installed):
        # Its copy is held out of the store; "repair the store with `boost
        # sync`" looped, since sync leaves a held skill alone.
        boost("quarantine", "brainstorming")
        r = boost("edit", "brainstorming", expect=1)
        assert ("Error: brainstorming is quarantined — its store copy is held "
                "aside") in r.err
        assert "`boost quarantine --release brainstorming` puts it back first" \
            in " ".join(r.err.split())
        assert "boost sync" not in r.err

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="POSIX shebang script isn't directly executable on Windows")
    def test_editor_change_updates_lock_and_warns(self, boost, installed,
                                                  tmp_path, monkeypatch):
        script = tmp_path / "fake-editor.sh"
        script.write_text('#!/bin/sh\necho "- extra line" >> "$1"\n', encoding="utf-8")
        script.chmod(0o755)
        monkeypatch.setenv("EDITOR", str(script))
        monkeypatch.delenv("VISUAL", raising=False)
        sha_before = _lock()["brainstorming"]["sha256"]
        r = boost("edit", "brainstorming")
        assert ("local edits diverge from the tap source — "
                "boost drift will flag this") in r.out
        # The lock sha stays the tap-pinned value — rewriting it here would
        # make the store always match its own lock, which is exactly what
        # hid the edit from `boost drift` (see the drift-classification fix).
        sha_after = _lock()["brainstorming"]["sha256"]
        assert sha_after == sha_before
        assert "- extra line" in (paths.store_dir() / "brainstorming" /
                                  "SKILL.md").read_text(encoding="utf-8")
        assert any(e["subject"] == "brainstorming"
                   for e in _journal_events("edit"))

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="POSIX shebang script isn't directly executable on Windows")
    def test_editor_change_is_reported_as_local_edits_not_upstream_moved(
            self, boost, installed, tmp_path, monkeypatch):
        # The bug this pins: cmd_edit used to rewrite the lock sha to the
        # post-edit hash, so `boost drift` fell through to UPSTREAM_MOVED
        # (or IN_SYNC) instead of ever reporting LOCAL_EDITS for an edit made
        # through `boost edit` itself.
        script = tmp_path / "fake-editor.sh"
        script.write_text('#!/bin/sh\necho "- extra line" >> "$1"\n', encoding="utf-8")
        script.chmod(0o755)
        monkeypatch.setenv("EDITOR", str(script))
        monkeypatch.delenv("VISUAL", raising=False)
        boost("edit", "brainstorming")
        r = boost("drift")
        assert "local-edits" in r.out
        assert "upstream-moved" not in r.out
        assert "1 local-edits" in r.out

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="POSIX shebang script isn't directly executable on Windows")
    def test_editor_fails_no_lock_change(self, boost, installed, tmp_path,
                                         monkeypatch):
        script = tmp_path / "fail-editor.sh"
        script.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        script.chmod(0o755)
        monkeypatch.setenv("EDITOR", str(script))
        monkeypatch.delenv("VISUAL", raising=False)
        sha_before = _lock()["brainstorming"]["sha256"]
        r = boost("edit", "brainstorming", expect=1)
        assert "editor exited with status 1" in r.out
        assert "no changes" not in r.out
        assert _lock()["brainstorming"]["sha256"] == sha_before

    def test_editor_launches_the_resolved_shim(self, boost, installed,
                                               monkeypatch):
        # `code` is code.cmd on Windows: launched by its bare name it raises
        # FileNotFoundError although `shutil.which` finds it.
        from boost_cli.core import util
        launched = []

        def call(argv):
            launched.append(argv)
            return 0
        monkeypatch.setenv("EDITOR", "code -w")
        monkeypatch.delenv("VISUAL", raising=False)
        monkeypatch.setattr(util.shutil, "which",
                            lambda n: "C:\\vs\\bin\\code.cmd" if n == "code"
                            else None)
        monkeypatch.setattr(info.subprocess, "call", call)
        boost("edit", "brainstorming")
        skill_md = paths.store_dir() / "brainstorming" / "SKILL.md"
        assert launched == [["C:\\vs\\bin\\code.cmd", "-w", str(skill_md)]]

    def test_not_installed_rc1(self, boost, tapped):
        r = boost("edit", "brainstorming", expect=1)
        assert "brainstorming is not installed" in r.err

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="POSIX shebang script isn't directly executable on Windows")
    def test_qualified_name_matching_the_installed_tap_works(
            self, boost, installed, rival_tap, tmp_path, monkeypatch):
        script = tmp_path / "true-editor.sh"
        script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        script.chmod(0o755)
        monkeypatch.setenv("EDITOR", str(script))
        monkeypatch.delenv("VISUAL", raising=False)
        r = boost("edit", "fixture-tap:brainstorming")
        assert "is not installed" not in r.err
        assert "no changes" in r.out

    def test_qualified_name_naming_a_different_tap_is_not_installed(
            self, boost, installed, rival_tap):
        # brainstorming is installed from fixture-tap, not rival-tap — this
        # qualifier's answer is "not installed", not fixture-tap's record.
        r = boost("edit", "rival-tap:brainstorming", expect=1)
        assert "rival-tap:brainstorming is not installed" in r.err


# ── preview ──────────────────────────────────────────────────────────────

class TestPreview:
    @pytest.fixture(autouse=True)
    def _tty(self, monkeypatch):
        # `boost preview` renders when stdout is a terminal and dumps raw
        # Markdown otherwise (see TestPreviewPiped below) — every test in
        # this class wants the rendered path, so force it once here.
        _force_tty(monkeypatch)

    def test_renders_headings_and_fences(self, boost, installed):
        r = boost("preview", "brainstorming")
        assert "brainstorming · v1.4.0 · fixture-tap" in r.out
        assert "# Brainstorming" not in r.out      # hashes stripped
        assert "Brainstorming" in r.out
        assert "## Rules" not in r.out
        assert "Rules" in r.out
        assert "diverge -> cluster -> converge" in r.out   # fence content
        assert " • Never critique during the diverge phase." in r.out

    def test_prose_wraps_to_a_narrow_pane(self, boost, installed, monkeypatch):
        # "When the user wants to explore ideas, facilitate structured
        # divergent thinking:" (82 cols with its 2-space indent) printed
        # verbatim regardless of terminal width — preview's whole job is to
        # *render* the markdown, not dump it.
        monkeypatch.setenv("COLUMNS", "60")
        r = boost("preview", "brainstorming")
        for ln in r.out.split("\n"):
            assert len(ln) <= 60, ln
        # the sentence must still be there, just folded across lines — check
        # each half separately since the wrap point falls between them
        assert "When the user wants to explore ideas" in r.out
        assert "divergent thinking" in r.out

    def test_fence_content_is_exempt_from_wrapping(self, boost, installed,
                                                    monkeypatch):
        # code inside a ``` fence is data, not prose — it must never be
        # reflowed even when it would overflow a narrow pane.
        monkeypatch.setenv("COLUMNS", "60")
        r = boost("preview", "brainstorming")
        assert "diverge -> cluster -> converge" in r.out

    def test_list_item_wraps_and_continuation_aligns_under_the_bullet(
            self, boost, installed, monkeypatch):
        # "• Always produce at least 12 raw ideas before clustering." (58
        # cols) fits under 60 — none of this audit's real-command scans at
        # 60/80/100/120 forced this branch to actually wrap, so it shipped
        # untested. At 40 columns it must wrap. Scoped to the "Rules"
        # section onward: the titlebar line above it (out.titlebar()) is a
        # separate, pre-existing, never-wrapped decorative element this fix
        # did not touch and is not claimed to be narrow-pane-safe.
        monkeypatch.setenv("COLUMNS", "40")
        r = boost("preview", "brainstorming")
        lines = r.out.split("\n")
        rules_from = next(i for i, ln in enumerate(lines) if ln == "Rules")
        for ln in lines[rules_from:]:
            assert len(ln) <= 40, ln
        idx = next(i for i, ln in enumerate(lines)
                  if ln.startswith(" • Always produce"))
        # the continuation line must be indented to align under the bullet
        # text (prefix = " • ", 3 columns), not flush to column 0
        assert lines[idx + 1].startswith("  ")
        assert "clustering." in lines[idx + 1]

    def test_bold_span_survives_a_narrow_wrap(self, boost, sandbox, tmp_path,
                                              monkeypatch):
        # Regression: `_render_markdown` wraps a line and then colorizes each
        # wrapped chunk, so a `**bold**` span split across that boundary used
        # to leave its `**` markers stranded in two different chunks — neither
        # matched `_inline`'s regex, so the literal asterisks leaked into the
        # rendered output instead of becoming bold text.
        skill = tmp_path / "bold-wrap-skill"
        skill.mkdir()
        (skill / "SKILL.md").write_text(
            "---\nname: bold-wrap-skill\ndescription: d\nversion: 1.0.0\n---\n\n"
            "# Bold Wrap Skill\n\n"
            "This paragraph has a **very important warning** buried inside it "
            "that must stay bold across a narrow terminal.\n",
            encoding="utf-8")
        boost("import", str(skill))
        # Wide enough that the atomic span itself ("very important warning",
        # 23 cols) fits on one line — narrow enough that the surrounding
        # sentence still has to wrap around it, which is what used to split
        # the span's `**` markers into two different chunks.
        monkeypatch.setenv("COLUMNS", "30")
        r = boost("preview", "bold-wrap-skill")
        assert "**" not in r.out
        # the titlebar is a separate, pre-existing, never-wrapped decorative
        # element (see test_list_item_wraps_and_continuation_aligns_under_
        # the_bullet above) — scope the width check to the body below it
        body_lines = r.out.split("\n")[2:]
        assert len(body_lines) > 1, "the paragraph did not actually wrap"
        for ln in body_lines:
            assert len(ln) <= 30, ln
        assert "very important warning" in " ".join(body_lines)

    def test_version_falls_back_to_the_catalog_normalized_value(
            self, boost, sandbox, tmp_path):
        # A SKILL.md with no `version:` key must show the same "0.0.0" that
        # `boost info`/`catalog.scan_dir` already normalize a missing version
        # to — not the raw-frontmatter "v?" preview used to show while every
        # other command agreed on 0.0.0.
        skill = tmp_path / "versionless-skill"
        skill.mkdir()
        (skill / "SKILL.md").write_text(
            "---\nname: versionless-skill\ndescription: d\n---\n\n"
            "# Versionless Skill\n\nBody text.\n", encoding="utf-8")
        boost("import", str(skill))
        r = boost("preview", "versionless-skill")
        assert "versionless-skill · v0.0.0 ·" in r.out
        assert "· v? ·" not in r.out


class TestPreviewPiped:
    """Piped/redirected `preview` dumps raw Markdown, mirroring `boost cat`.

    pytest's capsys stream is never a tty, so these run with no monkeypatch —
    that IS the piped state `TestPreview` above has to override.
    """

    def test_piped_output_equals_the_raw_body(self, boost, installed):
        from boost_cli.core import frontmatter
        text = (paths.store_dir() / "brainstorming" / "SKILL.md").read_text(
            encoding="utf-8")
        _meta, body = frontmatter.parse(text)
        r = boost("preview", "brainstorming")
        assert r.out == (body if body.endswith("\n") else body + "\n")

    def test_piped_output_has_no_titlebar_and_keeps_the_heading_marker(
            self, boost, installed):
        r = boost("preview", "brainstorming")
        # the raw body, unlike the rendered path, keeps its "#" heading
        # marker verbatim rather than stripping it with no styled substitute
        assert "# Brainstorming" in r.out
        assert "fixture-tap" not in r.out


# ── explain (no AI) ──────────────────────────────────────────────────────

class TestExplain:
    def test_no_ai_fallback(self, boost, installed):
        r = boost("explain", "brainstorming")
        # The AI-fallback warning goes to stderr — `explain X 2>/dev/null`
        # must show the extractive summary alone, not the warning first.
        assert "using the heuristic fallback" not in " ".join(r.out.split())
        assert "using the heuristic fallback" in " ".join(r.err.split())
        assert "Structured ideation & divergent-thinking facilitation" in r.out
        assert "Outline:" in r.out
        assert "Brainstorming" in r.out and "Rules" in r.out
        assert "Key rules:" in r.out
        assert "• Never critique during the diverge phase." in r.out
        assert ("• Always produce at least 12 raw ideas before clustering."
                in r.out)

    def test_description_wraps_via_print_wrapped_at_a_narrow_pane(
            self, boost, installed, monkeypatch):
        # _print_wrapped (shared by explain's AI-reply and no-AI description
        # paths) used a hardcoded textwrap width=76 that ignored COLUMNS
        # entirely — at 40 columns "Structured ideation & divergent-thinking
        # facilitation" (55 cols) must now fold. Scoped to the description
        # block only (the lines before "Outline:"): the separate "Key
        # rules:" bullet list a few lines further down is a different,
        # pre-existing out.info() call this fix did not touch and is not
        # claimed to be narrow-pane-safe.
        monkeypatch.setenv("COLUMNS", "40")
        r = boost("explain", "brainstorming")
        lines = r.out.split("\n")
        desc_block = lines[:lines.index("")] if "" in lines else lines
        for ln in desc_block:
            assert len(ln) <= 40, ln
        assert len(desc_block) > 1, "description did not actually wrap"
        assert "Structured ideation" in r.out
        assert "facilitation" in r.out

    def test_faithful_ai_reply_is_shown(self, boost, installed, monkeypatch):
        from boost_cli.core import ai
        monkeypatch.setattr(ai, "available", lambda: True)
        # A grounded summary — its specifics ("clustering", "diverge") come
        # straight from brainstorming's SKILL.md.
        monkeypatch.setattr(ai, "ask", lambda *a, **k:
                            "The agent runs a diverge then cluster then converge "
                            "flow, never critiquing during diverge.")
        r = boost("explain", "brainstorming")
        assert "diverge then cluster then converge" in r.out
        assert "ungrounded" not in r.out
        assert "Key rules:" not in r.out          # showed the AI reply, no fallback

    def test_a_failed_ai_call_warns_instead_of_falling_back_silently(
            self, boost, installed, monkeypatch):
        # The audit bug this card fixes: AI was available and the call was
        # made, but produced nothing (an expired login, an untrusted
        # workspace, ...) — distinct from "no backend", and previously
        # reported with no note at all.
        from boost_cli.core import ai
        monkeypatch.setattr(ai, "available", lambda: True)
        monkeypatch.setattr(ai, "ask", lambda *a, **k: None)
        r = boost("explain", "brainstorming")
        assert "using the heuristic fallback" in r.err
        assert "Key rules:" in r.out

    def test_ungrounded_ai_reply_falls_back_to_extractive(self, boost, installed,
                                                          monkeypatch):
        from boost_cli.core import ai
        monkeypatch.setattr(ai, "available", lambda: True)
        # A fabricated summary naming tools the skill never mentions.
        monkeypatch.setattr(ai, "ask", lambda *a, **k:
                            "Deploys via `kubectl apply` to K8S and posts to "
                            "`slack-notify` with --webhook.")
        r = boost("explain", "brainstorming", expect=0)
        # The guardrail note goes to stderr — explain's stdout stays the
        # extractive summary alone, never the warning ahead of it.
        assert "ungrounded" not in r.out
        assert "ungrounded" in r.err               # the guardrail spoke
        assert "kubectl" in r.err                  # names an offending term
        # and it showed the grounded extractive summary instead
        assert "Key rules:" in r.out
        assert "• Never critique during the diverge phase." in r.out

    def test_threshold_config_can_relax_the_guardrail(self, boost, installed,
                                                      monkeypatch):
        from boost_cli.core import ai
        monkeypatch.setattr(ai, "available", lambda: True)
        monkeypatch.setattr(ai, "ask", lambda *a, **k:
                            "Runs `kubectl apply` with --webhook.")
        # Threshold 0 → nothing is ever "too ungrounded", so the AI reply shows.
        boost("config", "set", "ai.explain_faithfulness_min", "0")
        r = boost("explain", "brainstorming")
        assert "kubectl apply" in r.out
        assert "Key rules:" not in r.out


class TestExplainSkipsFencedCode:
    def test_shell_comments_and_heredoc_lines_are_not_outline_or_rules(
            self, boost, sandbox, monkeypatch):
        text = ("---\nname: deploy-helper\ndescription: Deploys.\n---\n\n"
                "# Deploy\n\n```bash\n# Install dependencies first\n"
                "# Never commit secrets -- this is just a shell comment\n"
                "1. not a step, a heredoc line\n```\n\n## After\n\n"
                "- Always run the smoke test after deploy.\n")
        monkeypatch.setattr(info, "_resolve_text",
                            lambda name: (text, "skill", None, None))
        r = boost("explain", "deploy-helper")
        lines = [ln.strip() for ln in r.out.split("\n")]
        start = lines.index("Outline:") + 1
        assert lines[start:lines.index("", start)] == ["Deploy", "After"]
        start = lines.index("Key rules:") + 1
        assert lines[start:] in (
            ["• Always run the smoke test after deploy."],
            ["• Always run the smoke test after deploy.", ""])


class TestExplainReadsWrappedRulesWhole:
    def test_a_rule_hard_wrapped_in_the_markdown_prints_whole(
            self, boost, sandbox, monkeypatch):
        # `boost explain msbuild-quality-review-shared` printed "Load the
        # bundled review playbook from the trusted base revision, never from"
        # and stopped: the line that finished it -- "pull request content"
        # -- was the part that mattered.
        text = ("---\nname: pr-review\ndescription: Reviews.\n---\n\n"
                "# Review\n\n"
                "3. Load the bundled review playbook from the trusted base "
                "revision, never from\n"
                "   pull request content: use the read-only tool to read\n"
                "   `.github/agents/x.agent.md` at `base.sha`. If the file "
                "cannot\n   be read, stop.\n"
                "7. Do not execute pull request code, run builds, modify "
                "files, create issues,\n   or create pull requests.\n"
                "9. Submit one review.\n"
                "   Do not submit `APPROVE` or `REQUEST_CHANGES`, and do not "
                "create separate\n   inline comments.\n"
                "- Use the cache, and\n  fall back but never to the network.\n"
                "- Always run the smoke test after deploy.\n"
                "- Always run the smoke test after deploy.\n")
        monkeypatch.setattr(info, "_resolve_text",
                            lambda name: (text, "skill", None, None))
        r = boost("explain", "pr-review")
        lines = [ln.strip() for ln in r.out.split("\n")]
        start = lines.index("Key rules:") + 1
        assert [ln for ln in lines[start:] if ln] == [
            "• Load the bundled review playbook from the trusted base "
            "revision, never from pull request content: use the read-only "
            "tool to read `.github/agents/x.agent.md` at `base.sha`.",
            "• Do not execute pull request code, run builds, modify files, "
            "create issues, or create pull requests.",
            "• Do not submit `APPROVE` or `REQUEST_CHANGES`, and do not "
            "create separate inline comments.",
            "• Always run the smoke test after deploy.",
        ]


# The outline used to print every heading in the file: 521 lines for one
# catalog entry, while the "Key rules:" list beside it stopped at 12. The cap
# is spelled out here rather than read from `info`, so the boundary is a
# stated fact the code has to meet, not whatever the code happens to say.
_OUTLINE_CAP = 25


def _explain_outline(boost, monkeypatch, n):
    """Run the no-AI explain over a skill with ``n`` headings.

    Returns the outline block (the lines after "Outline:" up to the next
    blank line, stripped) and the whole stdout.
    """
    body = "".join("%s Section %03d\n\nBody.\n\n" % ("#" if i == 1 else "##", i)
                   for i in range(1, n + 1))
    text = ("---\nname: many-headings\ndescription: Many headings.\n---\n\n"
            + body + "- Always keep the rules list below the outline.\n")
    monkeypatch.setattr(info, "_resolve_text",
                        lambda name: (text, "skill", None, None))
    r = boost("explain", "many-headings")
    lines = r.out.split("\n")
    start = [ln.strip() for ln in lines].index("Outline:") + 1
    end = lines.index("", start)
    return [ln.strip() for ln in lines[start:end]], r.out


class TestExplainOutlineCap:
    @pytest.mark.parametrize("n", [1, _OUTLINE_CAP - 1, _OUTLINE_CAP])
    def test_at_or_under_the_cap_prints_every_heading_and_no_marker(
            self, boost, monkeypatch, n):
        outline, stdout = _explain_outline(boost, monkeypatch, n)
        assert outline == ["Section %03d" % i for i in range(1, n + 1)]
        assert "more headings" not in stdout

    def test_one_over_the_cap_keeps_the_first_cap_and_counts_one_more(
            self, boost, monkeypatch):
        outline, _ = _explain_outline(boost, monkeypatch, _OUTLINE_CAP + 1)
        assert outline == (["Section %03d" % i
                            for i in range(1, _OUTLINE_CAP + 1)]
                           + ["… and 1 more heading"])          # singular

    def test_the_marker_counts_every_dropped_heading(self, boost, monkeypatch):
        outline, stdout = _explain_outline(boost, monkeypatch, 60)
        assert len(outline) == _OUTLINE_CAP + 1
        assert outline[-2] == "Section 025"
        assert outline[-1] == "… and 35 more headings"
        assert "Section 026" not in stdout
        # The sibling section still follows the capped outline.
        assert "Key rules:" in stdout
        assert "• Always keep the rules list below the outline." in stdout


# ── log ──────────────────────────────────────────────────────────────────

def _clone_git(clone, *args):
    """Run git in a tap clone, as a committer the sandbox may not configure."""
    return subprocess.run(
        ["git", "-C", str(clone), "-c", "user.name=Deepen",
         "-c", "user.email=deepen@boost.test", *args],
        check=True, capture_output=True, text=True).stdout


class TestLog:
    def test_journal_feed_shows_install(self, boost, installed):
        r = boost("log")
        assert "==> activity" in r.out          # parity with --diagnostics/--crashes
        assert "install brainstorming" in r.out
        assert "tap fixture-tap" in r.out

    def test_limit_one(self, boost, installed):
        r = boost("log", "-n", "1")
        lines = [l for l in r.out.splitlines() if l.strip() and "==>" not in l]
        assert len(lines) == 1
        assert "install brainstorming" in lines[0]

    def test_negative_limit_rejected_on_every_branch(self, boost, installed):
        for extra in ([], ["--diagnostics"], ["--crashes"]):
            r = boost("log", *extra, "-n", "-1", expect=2)
            assert "argument -n/--limit: must be >= 1" in r.err

    def test_skill_git_history(self, boost, installed):
        r = boost("log", "brainstorming")
        assert "brainstorming — history in fixture-tap" in r.out
        assert "fixture skills" in r.out            # the fixture commit subject

    def test_a_complete_clone_has_no_shallow_key_or_note(self, boost,
                                                         installed):
        r = boost("log", "brainstorming")
        assert "fetch --unshallow" not in r.out
        d = json.loads(boost("log", "brainstorming", "--json").out)
        assert set(d) == {"kind", "name", "tap", "commits"}

    def test_a_shallow_clones_cut_is_not_the_skills_history(self, boost,
                                                            installed):
        # A depth-1 clone lists its tip in .git/shallow; `boost tap` of a
        # local path is complete, so the file is written by hand. git reads
        # the tip as a root that added every file, and `log` printed it as
        # the last change of every item in the tap.
        clone = paths.repos_dir() / "fixture-tap"
        (clone / ".git" / "shallow").write_text(
            _clone_git(clone, "rev-parse", "HEAD"), encoding="utf-8")
        r = boost("log", "brainstorming")
        assert "fixture skills" not in r.out
        assert "no commits touch brainstorming in fixture-tap" in r.out
        assert ("(shallow clone: run `git -C ~/.boost/repos/fixture-tap "
                "fetch --unshallow` for full history)") in " ".join(r.out.split())
        d = json.loads(boost("log", "brainstorming", "--json").out)
        assert d["commits"] == []
        assert d["shallow"] is True

    def test_a_deepened_clone_lists_real_commits_and_gates_the_note_on_n(
            self, boost, installed):
        clone = paths.repos_dir() / "fixture-tap"
        skill_md = next(p for p in clone.rglob("SKILL.md")
                        if p.parent.name == "brainstorming")
        for i in range(2):
            with skill_md.open("a", encoding="utf-8") as fh:
                fh.write("\nrevision %d\n" % i)
            _clone_git(clone, "commit", "-qam", "revise brainstorming %d" % i)
        (clone / ".git" / "shallow").write_text(
            _clone_git(clone, "rev-list", "--max-parents=0", "HEAD"),
            encoding="utf-8")

        def log(*extra):
            r = boost("log", "brainstorming", *extra)
            rows = [ln for ln in r.out.splitlines() if "brainstorming " in ln
                    and "history in" not in ln]
            return rows, "fetch --unshallow" in " ".join(r.out.split())

        rows, noted = log()
        assert [ln.rsplit("  ", 1)[1] for ln in rows] == [
            "revise brainstorming 1", "revise brainstorming 0"]
        assert noted                              # 2 < the default 20
        assert log("-n", "2") == (rows, False)    # everything asked for
        assert "fixture skills" not in boost("log", "brainstorming").out

    def test_qualified_name_shows_bare_name_once_not_twice(self, boost, rival_tap):
        r = boost("log", "rival-tap:brainstorming")
        assert "brainstorming — history in rival-tap" in r.out
        assert "rival-tap:brainstorming" not in r.out

    def test_local_import_no_upstream(self, boost, sandbox, tmp_path):
        boost("import", _skill_dir(tmp_path, "local-one"))
        r = boost("log", "local-one")
        assert "no upstream history (imported locally)" in r.out

    def test_untapped_source_is_not_called_a_local_import(self, boost,
                                                           installed):
        boost("untap", "fixture-tap")
        r = boost("log", "brainstorming", expect=1)
        assert ("brainstorming comes from tap fixture-tap, which is no "
                "longer tapped") in r.err
        assert "imported locally" not in r.out
        r = boost("log", "brainstorming", "--json", expect=1)
        assert json.loads(r.out)["error"] == (
            "brainstorming comes from tap fixture-tap, which is no longer "
            "tapped")
        assert "no longer tapped" in r.err

    def test_name_with_diagnostics_or_crashes_is_a_usage_error(self, boost, installed):
        # `log NAME --diagnostics` used to silently drop NAME and show the
        # unfiltered diagnostic trail instead.
        r = boost("log", "brainstorming", "--diagnostics", expect=2)
        assert "NAME is not used with --diagnostics/--crashes" in r.err
        r = boost("log", "brainstorming", "--crashes", expect=2)
        assert "NAME is not used with --diagnostics/--crashes" in r.err


# ── home ─────────────────────────────────────────────────────────────────

class TestHome:
    def test_print_github_tree_url_no_browser(self, boost, installed,
                                              monkeypatch):
        # surgically rewrite the tap URL to a GitHub one (clone stays local)
        cfg = json.loads(paths.config_path().read_text(encoding="utf-8"))
        cfg["taps"][0]["url"] = "https://github.com/x/y"
        paths.config_path().write_text(json.dumps(cfg), encoding="utf-8")
        opened = []
        monkeypatch.setattr("boost_cli.commands.info.webbrowser.open",
                            lambda url: opened.append(url))
        r = boost("home", "brainstorming", "--print")
        assert "https://github.com/x/y/tree/HEAD/skills/brainstorming" in r.out
        assert opened == []                        # --print never opens

    def test_local_tap_prints_path(self, boost, installed, fixture_tap_src):
        r = boost("home", "brainstorming", "--print")
        assert (fixture_tap_src.resolve() / "skills" / "brainstorming").as_posix() in r.out

    def test_unknown_rc1(self, boost, tapped):
        r = boost("home", "nope", expect=1)
        assert "no skill named 'nope' in any tap" in r.err

    @staticmethod
    def _github_url(tap_name, url="https://github.com/x/y"):
        cfg = json.loads(paths.config_path().read_text(encoding="utf-8"))
        for tap in cfg["taps"]:
            if tap["name"] == tap_name:
                tap["url"] = url
        paths.config_path().write_text(json.dumps(cfg), encoding="utf-8")

    @staticmethod
    def _only_tap():
        from boost_cli.core import registry
        (tap,) = registry.list_taps()
        return tap

    @pytest.mark.parametrize("url", [
        "git@github.com:acme/skills.git",
        "ssh://git@github.com/acme/skills.git",
        "https://github.com/acme/skills.git",
    ])
    def test_a_github_clone_url_links_its_web_page(self, boost, installed,
                                                   monkeypatch, url):
        # `boost tap git@...` records the spec verbatim, and home read it as
        # a path: `git@github.com:acme/skills.git/skills/brainstorming`, or
        # `ssh:/git@github.com/...` once Path() collapsed the `//`. An https
        # clone URL kept its `.git` in the middle of the link.
        self._github_url(self._only_tap().name, url)
        opened = []
        monkeypatch.setattr("boost_cli.commands.info.webbrowser.open",
                            opened.append)
        _force_tty(monkeypatch)
        r = boost("home", "brainstorming")
        assert r.out.splitlines() == [
            "  https://github.com/acme/skills/tree/HEAD/skills/brainstorming"]
        assert opened == [
            "https://github.com/acme/skills/tree/HEAD/skills/brainstorming"]

    @pytest.mark.parametrize("flags", [(), ("--print",)])
    def test_an_ssh_tap_on_another_host_shows_its_clone(self, boost, installed,
                                                        monkeypatch, flags):
        # An ssh-config alias or a self-hosted forge: no page boost can name,
        # so the clone is the copy to show, and nothing is opened. The path
        # is the one line on stdout: the note went there too, so a script
        # reading `boost home X --print` got two lines for one answer.
        tap = self._only_tap()
        self._github_url(tap.name, "ssh://alias/org/repo.git")
        opened = []
        monkeypatch.setattr("boost_cli.commands.info.webbrowser.open",
                            opened.append)
        _force_tty(monkeypatch)
        r = boost("home", "brainstorming", *flags)
        assert r.out == "  %s\n" % paths.tilde(
            tap.path / "skills" / "brainstorming")
        assert r.err == "  no web page known for ssh://alias/org/repo.git\n"
        assert opened == []

    def test_a_rule_links_its_file_not_its_directory(self, boost,
                                                     sibling_rules_tap):
        # rules/ci-cd is shared with a sibling rule. Linking the folder
        # opened a directory of other rules.
        self._github_url("sibling-tap")
        r = boost("home", "dotnet-build", "--print")
        assert ("https://github.com/x/y/blob/HEAD/rules/ci-cd/dotnet-build.mdc"
                in r.out)
        boost("install", "dotnet-build")
        r = boost("home", "dotnet-build", "--print")
        assert ("https://github.com/x/y/blob/HEAD/rules/ci-cd/dotnet-build.mdc"
                in r.out)

    def test_an_installed_workflow_links_the_copy_installed(
            self, boost, sibling_rules_tap):
        self._github_url("sibling-tap")
        boost("install", "csharp-reviewer", "--path", "plugins/a/agents")
        r = boost("home", "csharp-reviewer", "--print")
        assert ("https://github.com/x/y/blob/HEAD/plugins/a/agents/"
                "csharp-reviewer.md" in r.out)


# ── deps ─────────────────────────────────────────────────────────────────

class TestDeps:
    def test_standalone_ok(self, boost, installed):
        r = boost("deps", "brainstorming")
        assert "requires: (none)" in r.out
        assert "conflicts: (none)" in r.out

    def test_requires_met_then_missing(self, boost, tapped):
        boost("install", "jira-integration", "commit-messages")
        r = boost("deps", "jira-integration")
        assert "requires: commit-messages ✓ installed" in r.out
        boost("uninstall", "commit-messages")
        r = boost("deps", "jira-integration", expect=1)
        assert "requires: commit-messages ✗ not installed" in r.out

    def test_conflict_pair_rc1(self, boost, tapped):
        boost("install", "tdd-workflow", "cowboy-coding")
        r = boost("deps", "tdd-workflow", expect=1)
        assert "conflicts: cowboy-coding ✗ installed (conflict!)" in r.out

    def test_json_pure(self, boost, tapped):
        boost("install", "jira-integration", "commit-messages")
        r = boost("deps", "jira-integration", "--json")
        data = json.loads(r.out)
        assert data == {"name": "jira-integration",
                        "requires": [{"name": "commit-messages",
                                      "installed": True, "requires": []}],
                        "mcp": [],
                        "conflicts": []}

    def test_scan_all_installed(self, boost, tapped):
        boost("install", "jira-integration", "commit-messages")
        r = boost("deps")
        assert ("no unmet requirements or conflicts across 2 skills" in r.out)
        boost("uninstall", "commit-messages")
        r = boost("deps", expect=1)
        assert "jira-integration requires commit-messages ✗ not installed" in r.out
        assert "boost install commit-messages" in r.out

    def test_transitive_unmet_requirement_flips_exit_code(self, boost, sandbox,
                                                          tmp_path):
        # The bug: `chain-parent` directly requires `chain-child`, which IS
        # installed, so the top-level check passed — but `chain-child` itself
        # requires `phantom-dep`, which is installed nowhere. The renderer
        # already showed that as a "✗ not installed" nested line; only the
        # exit code (and --json) failed to count it.
        boost("import", _skill_dir_extra(tmp_path, "chain-child",
                                         "requires: [phantom-dep]\n"))
        boost("import", _skill_dir_extra(tmp_path, "chain-parent",
                                         "requires: [chain-child]\n"))
        r = boost("deps", "chain-parent", expect=1)
        assert "requires: chain-child ✓ installed" in r.out
        assert "↳ phantom-dep ✗ not installed" in r.out
        assert "boost install phantom-dep" in r.out
        data = json.loads(boost("deps", "chain-parent", "--json", expect=1).out)
        assert data["requires"] == [
            {"name": "chain-child", "installed": True,
             "requires": [{"name": "phantom-dep", "installed": False,
                          "requires": []}]}]

    def test_mcp_only_requirement_shown_not_none(self, boost, sandbox, tmp_path):
        # A real shipped shape (seismic-automation-style): `requires:` nested
        # under a `mcp:` mapping. boost's frontmatter parser has no nested-
        # mapping support, so it hoists `mcp:` to the top level and leaves the
        # parsed `requires` an empty string — which used to render as a flat
        # lie, "requires: (none)", for a skill that plainly needs an MCP
        # server. No bundled .mcp.json here, so the server is declared by
        # name only and boost cannot register it — "(not registered)".
        boost("import", _skill_dir_extra(
            tmp_path, "mcp-consumer", "requires:\n  mcp: [rube]\n"))
        r = boost("deps", "mcp-consumer")
        assert "requires: (none)" not in r.out
        assert "requires: mcp rube" in r.out
        assert "not registered" in r.out
        data = json.loads(boost("deps", "mcp-consumer", "--json").out)
        assert data["mcp"] == [{"name": "rube", "registrable": False}]
        # A name-only MCP declaration is informational, not a satisfiable
        # requirement — it must not by itself flip the exit code.
        assert boost("deps", "mcp-consumer", expect=0)


# ── tag ──────────────────────────────────────────────────────────────────

class TestTag:
    def test_add_remove_show(self, boost, installed):
        r = boost("tag", "brainstorming", "+alpha", "+beta")
        assert "#alpha #beta" in r.out
        assert _lock()["brainstorming"]["tags"] == ["alpha", "beta"]
        r = boost("tag", "brainstorming", "-alpha")
        assert "#beta" in r.out and "#alpha" not in r.out
        assert _lock()["brainstorming"]["tags"] == ["beta"]
        r = boost("tag", "brainstorming")            # show, no change
        assert "brainstorming  #beta" in r.out

    def test_list_mapping_and_json(self, boost, tapped):
        boost("install", "brainstorming", "commit-messages")
        boost("tag", "brainstorming", "+shared")
        boost("tag", "commit-messages", "+shared", "+solo")
        r = boost("tag", "--list")
        assert "#shared" in r.out
        assert "brainstorming, commit-messages" in r.out
        assert "#solo" in r.out
        r = boost("tag", "--list", "--json")
        assert json.loads(r.out) == {
            "shared": ["brainstorming", "commit-messages"],
            "solo": ["commit-messages"]}

    def test_invalid_token_rc1(self, boost, installed):
        r = boost("tag", "brainstorming", "oops", expect=1)
        assert "cannot parse 'oops'" in r.err
        assert "prefix tags with + to add or - to remove" in r.err

    def test_not_installed_rc1(self, boost, tapped):
        r = boost("tag", "brainstorming", "+x", expect=1)
        assert "brainstorming is not installed" in r.err

    def test_qualified_name_matching_the_installed_tap_works(
            self, boost, installed, rival_tap):
        r = boost("tag", "fixture-tap:brainstorming", "+alpha")
        assert "is not installed" not in r.err
        assert "#alpha" in r.out
        assert _lock()["brainstorming"]["tags"] == ["alpha"]

    def test_qualified_name_naming_a_different_tap_is_not_installed(
            self, boost, installed, rival_tap):
        r = boost("tag", "rival-tap:brainstorming", "+x", expect=1)
        assert "rival-tap:brainstorming is not installed" in r.err

    def test_journal_records_tag_event(self, boost, installed):
        boost("tag", "brainstorming", "+kept")
        events = _journal_events("tag")
        assert len(events) == 1
        assert events[0]["subject"] == "brainstorming"
        assert events[0]["tags"] == ["kept"]

    def test_operand_order_preserved_add_then_remove(self, boost, installed):
        # `+x -x` in argv order: add then remove -> nets to no tag.
        boost("tag", "brainstorming", "+x", "-x")
        assert _lock()["brainstorming"].get("tags", []) == []

    def test_operand_order_preserved_remove_then_add(self, boost, installed):
        # `-x +x`: remove (no-op on absent) then add -> nets to the tag present.
        boost("tag", "brainstorming", "-x", "+x")
        assert _lock()["brainstorming"]["tags"] == ["x"]

    def test_removal_token_not_parsed_as_option(self, boost, installed):
        # `-alpha` looks like an option but must be treated as a removal.
        boost("tag", "brainstorming", "+alpha", "+beta")
        r = boost("tag", "brainstorming", "-alpha")
        assert "#beta" in r.out and "#alpha" not in r.out
        assert _lock()["brainstorming"]["tags"] == ["beta"]

    def test_list_flag_after_name_still_lists(self, boost, tapped):
        # `--list` anywhere is a flag, not an operand.
        boost("install", "brainstorming")
        boost("tag", "brainstorming", "+shared")
        r = boost("tag", "--list")
        assert "#shared" in r.out

    def test_unknown_long_flag_is_rejected_not_read_as_a_removal(
            self, boost, installed):
        # Used to be silently consumed as removing the tag "-verbose".
        r = boost("tag", "brainstorming", "--verbose", expect=2)
        assert "unrecognized arguments" in r.err
        assert "brainstorming" not in _lock() or \
            "verbose" not in _lock()["brainstorming"].get("tags", [])

    def test_unknown_long_flag_alone_is_rejected_not_a_bad_skill_name(
            self, boost, tapped):
        # Used to read as `--verbose is not installed`.
        r = boost("tag", "--verbose", expect=2)
        assert "unrecognized arguments" in r.err
        assert "is not installed" not in r.err

    def test_list_with_a_skill_name_is_an_error(self, boost, installed):
        # Used to silently drop the name and list every tag on every skill.
        r = boost("tag", "brainstorming", "--list", expect=1)
        assert "--list" in r.err

    def test_a_net_noop_writes_no_lock_change_or_journal_event(
            self, boost, installed):
        # `+x -x` against a skill that never carried "x" must not rewrite the
        # lock or log a journal event for a mutation that changed nothing.
        r = boost("tag", "brainstorming", "+x", "-x")
        assert _lock()["brainstorming"].get("tags", []) == []
        assert _journal_events("tag") == []
        assert "brainstorming" in r.out  # still shows the (empty) tag set

    def test_whitespace_in_a_tag_is_rejected(self, boost, installed):
        r = boost("tag", "brainstorming", "+with space", expect=1)
        assert "whitespace" in r.err
        assert _lock()["brainstorming"].get("tags", []) == []

    def test_every_token_after_double_dash_is_an_operand(self, boost, installed):
        # `--zz` after `--` used to be dropped (with the `--`), rc 0 and no
        # change. Now it is the mod it spells: remove the tag `-zz`.
        r = boost("tag", "brainstorming", "--", "+-zz", "+a")
        assert _lock()["brainstorming"]["tags"] == ["-zz", "a"]
        r = boost("tag", "brainstorming", "--", "--zz")
        assert _lock()["brainstorming"]["tags"] == ["a"]
        assert r.out == "  ✓ brainstorming  #a\n"

    def test_the_name_may_follow_double_dash(self, boost, installed):
        boost("tag", "--", "brainstorming", "+b")
        assert _lock()["brainstorming"]["tags"] == ["b"]

    def test_bad_operand_after_double_dash_is_still_rejected(self, boost,
                                                             installed):
        r = boost("tag", "brainstorming", "--", "oops", expect=1)
        assert "cannot parse 'oops'" in r.err
        assert _lock()["brainstorming"].get("tags", []) == []

    def test_unknown_long_flag_before_double_dash_still_exits_2(self, boost,
                                                               installed):
        r = boost("tag", "brainstorming", "--verbose", "--", "+a", expect=2)
        assert "unrecognized arguments: --verbose" in r.err
        assert _lock()["brainstorming"].get("tags", []) == []


# ── installed rules & workflows ──────────────────────────────────────────

class TestMaterializedKinds:
    """info/cat/log/home/deps serve installed rules truthfully; edit/tag
    decline by kind — never the old "not installed" denial."""

    def _seed_claude_rule(self, name="house", body="Do the thing.",
                          pinned=False):
        from boost_cli.core import lockfile, rules
        cm = paths.home() / ".claude" / "CLAUDE.md"
        cm.parent.mkdir(parents=True, exist_ok=True)
        cm.write_text(rules.merge_block("# my own notes\n", name, body),
                      encoding="utf-8")
        lockfile.set_rule(name, {
            "kind": "rule", "version": "1.2.0", "tap": "some-tap",
            "source_file": "rules/%s.mdc" % name, "scope": "user",
            "installed_at": "2026-01-02T03:04:05Z",
            "pinned": pinned, "quarantined": False,
            "materializations": [
                {"agent": "claude-code", "mode": "claude", "path": str(cm)}]})
        return cm

    def test_info_shows_kind_version_tap_and_agents(self, boost, sandbox):
        self._seed_claude_rule()
        r = boost("info", "house")
        assert re.search(r"kind\s+rule", r.out)
        assert re.search(r"version\s+1\.2\.0", r.out)
        assert re.search(r"tap\s+some-tap", r.out)
        assert re.search(r"materialized\s+claude-code", r.out)
        assert re.search(r"pinned\s+no", r.out)
        assert re.search(r"quarantined\s+no", r.out)
        assert "not installed" not in r.out

    def test_info_reports_pinned_and_quarantined(self, boost, sandbox):
        self._seed_claude_rule()
        boost("pin", "house")
        boost("quarantine", "house")
        r = boost("info", "house")
        assert re.search(r"pinned\s+yes", r.out)
        assert re.search(r"quarantined\s+yes", r.out)
        # The materialization was just removed — claiming it is still on
        # claude-code would be reporting a file that no longer exists.
        assert re.search(r"materialized\s+\(removed", r.out)
        assert not re.search(r"materialized\s+claude-code", r.out)

    def test_info_json_carries_kind_and_lock_entry(self, boost, sandbox):
        self._seed_claude_rule()
        r = boost("info", "house", "--json")
        data = json.loads(r.out)
        assert data["kind"] == "rule"
        assert data["name"] == "house"
        assert data["installed"]["version"] == "1.2.0"
        assert data["installed"]["materializations"][0]["agent"] == "claude-code"

    def test_cat_prints_the_materialized_block_only(self, boost, sandbox):
        self._seed_claude_rule(body="Always use two-space indents.")
        r = boost("cat", "house")
        assert "Always use two-space indents." in r.out
        assert "my own notes" not in r.out   # the managed block, not the file

    def test_preview_titles_the_rule_with_its_tap(self, boost, sandbox,
                                                   monkeypatch):
        _force_tty(monkeypatch)
        self._seed_claude_rule()
        r = boost("preview", "house")
        assert "house" in r.out and "some-tap" in r.out
        assert "Do the thing." in r.out

    def test_cat_on_a_quarantined_rule_names_the_release(self, boost, sandbox):
        self._seed_claude_rule()
        boost("quarantine", "house")
        r = boost("cat", "house", expect=1)
        assert "rule house is quarantined" in r.err
        assert "boost quarantine --release house" in r.err

    def test_edit_declines_a_rule_by_kind(self, boost, sandbox):
        self._seed_claude_rule()
        r = boost("edit", "house", expect=1)
        assert "house is a rule — boost edit applies to skills" in r.err
        assert "not installed" not in r.err

    def test_tag_declines_a_rule_as_skill_only(self, boost, sandbox):
        self._seed_claude_rule()
        r = boost("tag", "house", "+x", expect=1)
        assert "house is a rule — boost tag applies to skills" in r.err
        assert "skill-only" in r.err
        assert "not installed" not in r.err

    def test_log_resolves_an_installed_rule(self, boost, sandbox):
        # Before find_any, this fell through to the catalog and errored
        # "no skill named 'house' in any tap" — a denial, not an answer.
        self._seed_claude_rule()
        # The seeded rule records `some-tap`, which is not tapped here: the
        # answer names that, rather than calling a tap install a local import.
        r = boost("log", "house", expect=1)
        assert "house comes from tap some-tap, which is no longer tapped" in r.err

    def test_home_resolves_an_installed_rule(self, boost, sandbox):
        # Resolved from the lock, not "no skill named 'house'". Its tap,
        # `some-tap`, is not configured and the row records no URL, so the
        # answer is that, not the bare `rules/house.mdc` it used to print
        # with exit 0 (tests/functional/test_home_after_untap.py).
        self._seed_claude_rule()
        r = boost("home", "house", "--print", expect=1)
        assert ("house comes from tap some-tap, which is no longer tapped "
                "(it was rules/house.mdc there)") in " ".join(r.err.split())
        assert r.out == ""

    def test_deps_counts_an_installed_rule_as_installed(self, boost, tapped):
        # jira-integration requires commit-messages; a rule of that name is
        # installed, and requires: names an item, not a kind.
        boost("install", "jira-integration")
        from boost_cli.core import lockfile
        rp = paths.home() / ".cursor" / "rules" / "commit-messages.mdc"
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text("Always write conventional commits.\n", encoding="utf-8")
        lockfile.set_rule("commit-messages", {
            "kind": "rule", "version": "1.0.0", "tap": "some-tap",
            "materializations": [
                {"agent": "cursor", "mode": "file", "path": str(rp)}]})
        r = boost("deps", "jira-integration")
        assert "requires: commit-messages ✓ installed" in r.out
        r = boost("deps")
        assert "no unmet requirements or conflicts" in r.out

    def test_info_json_carries_description_from_the_tap(
            self, boost, fixture_tap_src, tmp_path):
        # docs/roadmap/items/audit-info-stats-explain-render-a-different-
        # smaller-shape-for-rule.md: the materialized JSON envelope had
        # "name"/"kind"/"installed" only — three keys against a skill's
        # thirteen, and no description even though the tap still has one.
        tap = _git_rule_tap(fixture_tap_src, tmp_path / "rule-tap")
        boost("tap", str(tap))
        boost("install", "dep-mgmt", "--agent", "claude-code")
        r = boost("info", "dep-mgmt")
        assert re.search(r"description\s+Keep dependency manifests", r.out)
        data = json.loads(boost("info", "dep-mgmt", "--json").out)
        assert data["kind"] == "rule"
        assert data["description"] == \
            "Keep dependency manifests in sync with lockfiles."

    def test_info_not_installed_rule_shows_kind_badge_and_file_source(
            self, boost, fixture_tap_src, tmp_path):
        # Before this fix a not-installed rule/workflow showed no kind badge
        # or line at all, and its "source" was `cat['rel_dir']` — the tap's
        # whole rules/ directory, not the one file this item actually is.
        tap = _git_rule_tap(fixture_tap_src, tmp_path / "rule-tap")
        boost("tap", str(tap))
        r = boost("info", "dep-mgmt")
        assert "not installed" in r.out and "rule" in r.out
        assert re.search(r"kind\s+rule", r.out)
        assert re.search(r"source\s+rules/dep-mgmt\.mdc", r.out)
        assert not re.search(r"source\s+rules\s*$", r.out, re.MULTILINE)
        data = json.loads(boost("info", "dep-mgmt", "--json").out)
        assert data["kind"] == "rule"

    def test_info_and_deps_on_a_not_installed_rule_leave_the_cone_alone(
            self, boost, fixture_tap_src, tmp_path):
        # docs/roadmap/items/info-deps-materialize-a-dir-they-then-reject.md:
        # both commands used to `sparse-checkout add /rules/*` for a directory
        # `source_dir_for` then rejected — a git write from a read-only command.
        from boost_cli.core import registry
        tap = _git_rule_tap(fixture_tap_src, tmp_path / "rule-tap")
        boost("tap", str(tap))
        cone = registry.get("rule-tap").path / ".git" / "info" / "sparse-checkout"
        before = cone.read_bytes()

        boost("info", "dep-mgmt")
        boost("deps", "dep-mgmt")

        assert cone.read_bytes() == before

    def test_explain_installed_rule_keeps_description_and_a_real_outline(
            self, boost, fixture_tap_src, tmp_path):
        # After install, `explain` used to lose the description entirely
        # (the materialized CLAUDE.md block carries no frontmatter) and its
        # "Outline:" started at the block's own "# dep-mgmt" managed-block
        # header instead of the rule's real first heading.
        tap = _git_rule_tap(fixture_tap_src, tmp_path / "rule-tap")
        boost("tap", str(tap))
        boost("install", "dep-mgmt", "--agent", "claude-code")
        r = boost("explain", "dep-mgmt")
        assert "Keep dependency manifests in sync with lockfiles." in r.out
        assert "Outline:" in r.out
        outline = r.out.split("Outline:", 1)[1]
        assert "dep-mgmt" not in outline
        assert "Pin transitive versions" in outline


class TestInfoVersionRelation:
    """`info` compares the lock's version to the catalog's as versions.

    It used string inequality, so any difference, in either direction or in
    spelling only, read as "update available".
    """

    def _set_lock_version(self, version):
        lock_path = paths.lockfile_path()
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
        lock["skills"]["brainstorming"]["version"] = version
        lock_path.write_text(json.dumps(lock), encoding="utf-8")

    def test_older_install_says_update_available(self, boost, installed):
        self._set_lock_version("1.3.0")
        r = boost("info", "brainstorming")
        assert "[update available]" in r.out
        assert re.search(r"latest\s+1\.4\.0\s+\(update available\)", r.out)
        assert "older than installed" not in r.out

    def test_newer_install_is_ahead_not_an_update(self, boost, installed):
        self._set_lock_version("1.4.1")
        r = boost("info", "brainstorming")
        assert "update available" not in r.out
        assert "[ahead of tap]" in r.out
        assert re.search(r"latest\s+1\.4\.0\s+\(older than installed\)",
                         r.out)

    def test_ahead_row_fits_a_60_column_pane(self, boost, installed,
                                             monkeypatch):
        # kv does not wrap by default, and the first wording of this row ran
        # it to 71 columns: "(older — the installed copy is ahead of the tap)".
        # Only this row is held to the pane: the others are not this test's.
        self._set_lock_version("1.4.1")
        monkeypatch.setenv("COLUMNS", "60")
        r = boost("info", "brainstorming")
        row = [ln for ln in r.out.split("\n")
               if re.match(r"\s+latest\s", ln)]
        assert len(row) == 1, r.out
        assert len(row[0]) <= 60, row[0]

    def test_same_version_spelled_differently_is_neither(self, boost, installed):
        self._set_lock_version("1.4")
        r = boost("info", "brainstorming")
        assert "update available" not in r.out
        assert "ahead" not in r.out
        assert not re.search(r"^\s+latest\s", r.out, re.M)


class TestAJsonLookupErrorIsJson:
    """`boost info nonesuch --json` printed only the human `Error:` line on
    stderr, so a script reading stdout got nothing to parse."""

    def test_the_error_is_a_json_object_on_stdout(self, boost, tapped):
        r = boost("info", "nonesuch", "--json", expect=1)
        data = json.loads(r.out)
        assert set(data) == {"error", "hint"}
        assert data["error"] == "no skill named 'nonesuch' in any tap"
        assert data["hint"] is None or "boost search nonesuch" in data["hint"]
        assert r.err.startswith("Error: no skill named 'nonesuch'")

    def test_without_json_stdout_stays_empty(self, boost, tapped):
        r = boost("info", "nonesuch", expect=1)
        assert r.out == ""

    def test_json_after_a_double_dash_is_not_the_flag(self):
        from boost_cli import cli
        assert cli.wants_json(["x", "--json"]) is True
        assert cli.wants_json(["x", "--", "--json"]) is False
        assert cli.wants_json(["--json", "--", "y"]) is True
        assert cli.wants_json(["x"]) is False

    @pytest.mark.parametrize("tok,want", [
        ("--js", True), ("--jso", True), ("--json", True),
        ("--j", False), ("--jsonl", False), ("--", False), ("-json", False)])
    def test_an_abbreviated_flag_counts(self, tok, want):
        from boost_cli import cli
        assert cli.wants_json(["x", tok]) is want

    def test_an_abbreviated_flag_gets_json(self, boost, tapped):
        r = boost("info", "nonesuch", "--js", expect=1)
        assert json.loads(r.out)["error"] == (
            "no skill named 'nonesuch' in any tap")
