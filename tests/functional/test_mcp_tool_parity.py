# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""The MCP tools must answer "is it installed, and is it intact" the way the CLI does.

Four disagreements, each one the agent acted on: boost_doctor called a
hand-edited skill healthy, boost_info read a `tap:name` as not installed and
mixed two taps' rows into one reply, and boost_list / boost_info / boost_search
never looked at the project lock `boost list` reads.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from boost_cli.commands import configuration
from boost_cli.core import mcp, paths


def _tool(tool, **args):
    return configuration._mcp_tool(tool, args)


class TestDoctorSeesSkillDrift:
    def test_an_edited_skill_is_an_issue_not_healthy(self, boost, tapped):
        boost("install", "commit-messages")
        text, is_err = _tool("boost_doctor")
        assert text.splitlines()[-1] == configuration.DOCTOR_CLEAN
        assert is_err is False

        md = paths.store_dir() / "commit-messages" / "SKILL.md"
        md.write_text(md.read_text(encoding="utf-8") + "\nLOCAL EDIT\n",
                      encoding="utf-8")
        text, is_err = _tool("boost_doctor")
        assert ("skill commit-messages: modified since install "
                "(run `boost reinstall commit-messages` to discard local "
                "edits)") in text
        assert "1 issue(s) — run `boost doctor` for details" in text
        assert "healthy" not in text
        assert is_err is True
        # ...and the CLI, asking the same core test, agrees.
        cli = boost("doctor", expect=None)
        assert "skill commit-messages modified since install" in cli.out

    def test_an_edited_quarantined_copy_is_drift_too(self, boost, tapped):
        # It was skipped, so this reply and CLI doctor said healthy while
        # `boost verify` failed the same copy.
        from boost_cli.core import store
        boost("install", "commit-messages")
        boost("quarantine", "commit-messages")
        text, _ = _tool("boost_doctor")
        assert "skill commit-messages: modified" not in text
        md = store.held_copy_dir("commit-messages") / "SKILL.md"
        md.write_text("edited", encoding="utf-8")
        text, is_err = _tool("boost_doctor")
        assert ("skill commit-messages: modified since install (run `boost "
                "quarantine --list` to review it") in text
        assert is_err is True


class TestDoctorSeesAProjectSkillReadTwice:
    def test_both_doctors_name_the_same_lines(self, boost, tapped):
        """Another installer's `.agents/skills` copy beside a `--local`
        install: one line per host that reads both, in both doctors."""
        from boost_cli.core import integrity
        boost("install", "commit-messages", "--local")
        text, is_err = _tool("boost_doctor")
        assert is_err is False
        base, _ = integrity.project_skills()
        theirs = base / ".agents" / "skills" / "commit-messages"
        theirs.mkdir(parents=True)
        (theirs / "SKILL.md").write_text(
            "---\nname: commit-messages\ndescription: theirs\n---\nbody\n",
            encoding="utf-8")
        checks = json.loads(boost("doctor", "--json", expect=1).out)["checks"]
        want = [c["message"] for c in checks
                if c["name"] == "project-duplicate"]
        assert [m.split(" reads,")[0] for m in want] == [
            "project skill commit-messages is in two dirs Codex",
            "project skill commit-messages is in two dirs Gemini CLI"]
        text, is_err = _tool("boost_doctor")
        assert [ln for ln in text.splitlines() if ln in want] == want
        assert "2 issue(s) — run `boost doctor` for details" in text
        assert is_err is True

    @pytest.mark.skipif(os.name == "nt", reason="symlinks need privilege")
    @pytest.mark.parametrize("layout", ["codex-project-dir-agents",
                                        "agents-linked-to-claude"])
    def test_both_doctors_note_a_layout_and_neither_counts_it(self, boost,
                                                              tapped, layout):
        """Both copies boost's: nothing boost runs clears it, so both
        doctors note it in the same words and order, and neither counts
        it."""
        if layout == "codex-project-dir-agents":
            boost("config", "set", "agents.codex.project_dir", ".agents")
            hosts = {"Gemini CLI": "codex copy"}
        else:
            base = Path.cwd()
            (base / ".claude" / "skills").mkdir(parents=True)
            (base / ".agents").mkdir()
            os.symlink("../.claude/skills", base / ".agents" / "skills")
            via = ("claude-code copy .claude/skills/commit-messages, through "
                   "a symlink")
            hosts = {"Codex": via, "Gemini CLI": via}
        boost("install", "commit-messages", "--local")
        does = {"Codex": "lists both copies to the model",
                "Gemini CLI": "loads the .agents copy and warns \"Skill "
                              "conflict detected\" each session"}
        doc = json.loads(boost("doctor", "--json").out)
        assert doc["issues"] == 0
        noted = [(c["status"], c["message"]) for c in doc["checks"]
                 if c["name"] == "project-duplicate"]
        assert noted == [
            ("info", "project skill commit-messages: the repo's layout makes "
             "%s read it from two dirs boost writes, .%s/skills/"
             "commit-messages and .agents/skills/commit-messages (boost's "
             "%s), so %s %s; both are boost's copies of the same skill, so "
             "it is harmless to leave"
             % (host, "codex" if host == "Codex" else "gemini", owner, host,
                does[host]))
            for host, owner in sorted(hosts.items())]
        text, is_err = _tool("boost_doctor")
        assert [ln for ln in text.splitlines()
                if ln.startswith("note: project skill")] == [
            "note: " + message for _, message in noted]
        assert text.splitlines()[-1] == configuration.DOCTOR_CLEAN
        assert is_err is False

    def test_each_doctor_asks_the_duplicate_check_once(self, boost, tapped,
                                                       monkeypatch):
        """The counted lines and the notes come from one
        `store.project_duplicates` call per doctor run, not one each."""
        from boost_cli.core import store
        boost("install", "commit-messages", "--local")
        calls = []
        real = store.project_duplicates

        def counted(*args, **kwargs):
            calls.append(args)
            return real(*args, **kwargs)
        monkeypatch.setattr(store, "project_duplicates", counted)
        boost("doctor")
        assert len(calls) == 1
        _tool("boost_doctor")
        assert len(calls) == 2


class TestInfoResolvesTheQualifiedName:
    def test_a_qualified_install_reads_as_installed(self, boost, tapped,
                                                    rival_tap):
        boost("install", "rival-tap:brainstorming")
        text, is_err = _tool("boost_info", name="rival-tap:brainstorming")
        assert is_err is False
        assert "version: 9.9.9" in text
        assert "tap: rival-tap" in text
        assert "installed: yes (" in text
        assert "installed: no" not in text

    def test_the_other_taps_qualifier_does_not_claim_the_install(
            self, boost, tapped, rival_tap):
        boost("install", "rival-tap:brainstorming")
        text, is_err = _tool("boost_info", name="fixture-tap:brainstorming")
        assert is_err is False
        assert "version: 1.4.0" in text
        assert "tap: fixture-tap" in text
        assert "installed: no" in text

    def test_the_description_is_the_installed_taps(self, boost, tapped,
                                                   rival_tap):
        boost("install", "rival-tap:brainstorming")
        text, _ = _tool("boost_info", name="brainstorming")
        assert "tap: rival-tap" in text
        assert "description: A rival ideation skill" in text
        assert "divergent-thinking" not in text

    def test_an_ambiguous_uninstalled_name_says_so(self, boost, tapped,
                                                   rival_tap):
        # The same error boost_read and boost_install raise; the server turns
        # it into an isError result rather than describing the first tap's.
        resp = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "boost_info",
                        "arguments": {"name": "brainstorming"}}},
            version="0", registry=configuration.REGISTRY)
        text = resp["result"]["content"][0]["text"]
        assert resp["result"]["isError"] is True
        assert "multiple taps: fixture-tap, rival-tap" in text
        assert "installed: no" not in text

    def test_an_unknown_name_is_still_an_error(self, boost, tapped):
        text, is_err = _tool("boost_info", name="zzz-nope")
        assert is_err is True
        assert text == "no skill named 'zzz-nope' (installed or in any tap)"


class TestProjectScopeIsInstalled:
    def test_list_info_and_search_see_a_local_install(self, boost, tapped):
        boost("install", "commit-messages", "--local")
        assert not (paths.store_dir() / "commit-messages").exists()

        text, is_err = _tool("boost_list")
        assert is_err is False
        assert not text.startswith("nothing installed")
        assert "commit-messages v1.0.2 (fixture-tap) [project]" in text
        assert "project skills (" in text
        assert "1 skill ·" in text

        text, is_err = _tool("boost_info", name="commit-messages")
        assert is_err is False
        assert "installed: yes (" in text
        assert "scope: project (" in text
        assert "installed: no" not in text

        text, _ = _tool("boost_search", query="commit message discipline")
        hit = next(ln for ln in text.splitlines() if "commit-messages" in ln)
        assert "[installed]" in hit
        assert "none of these are installed" not in text

    def test_a_user_install_has_no_project_scope_line(self, boost, tapped):
        boost("install", "commit-messages")
        text, _ = _tool("boost_info", name="commit-messages")
        assert "installed: yes (" in text
        assert "scope: project" not in text
        listed, _ = _tool("boost_list")
        assert "[project]" not in listed
        assert "project skills" not in listed


class TestQuarantineIsVisible:
    def test_list_and_read_mark_a_quarantined_skill(self, boost, tapped):
        boost("install", "commit-messages", "brainstorming")
        boost("quarantine", "brainstorming")
        text, is_err = _tool("boost_list")
        assert is_err is False
        lines = text.splitlines()
        held = next(line for line in lines if line.startswith("brainstorming "))
        assert held.endswith(" [quarantined]")
        live = next(line for line in lines
                    if line.startswith("commit-messages "))
        assert "[quarantined]" not in live
        text, is_err = _tool("boost_read", name="brainstorming")
        assert is_err is False
        assert ("installed: yes\nquarantined: yes — no agent loads it; "
                "`boost quarantine --release brainstorming` puts it back"
                ) in text
        text, _ = _tool("boost_read", name="commit-messages")
        assert "quarantined" not in text.split("\n\n")[0]


def _rpc(tool, **args):
    """One tools/call through the server's own request handler."""
    resp = mcp.handle_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": tool, "arguments": args}},
        version="0", registry=configuration.REGISTRY)
    assert resp is not None
    result = resp["result"]
    return result["content"][0]["text"], result.get("isError", False)


class TestStoreStateIsVisible:
    """A skill whose store copy is gone read as a healthy install over MCP.

    `boost list` flags it `missing` and warns no agent can load it; `boost
    info` prints `store missing (`boost heal` restores it)`, or `held aside`
    with the way back for a quarantined or sidelined copy. boost_list showed
    the row bare, and boost_info said "installed: yes" over an agents line
    naming agents whose links lead nowhere.
    """

    def test_list_marks_a_row_whose_store_copy_is_gone(self, boost, tapped,
                                                       monkeypatch):
        import shutil

        boost("install", "commit-messages", "brainstorming")
        shutil.rmtree(paths.store_dir() / "brainstorming")
        hashed = []
        real = configuration.integrity.locally_edited

        def spy(kind, name, entry, base=None):
            hashed.append(name)
            return real(kind, name, entry, base=base)

        monkeypatch.setattr(configuration.integrity, "locally_edited", spy)
        text, is_err = _rpc("boost_list")
        assert is_err is False
        assert text.splitlines()[:2] == [
            "brainstorming v1.4.0 (fixture-tap) [missing]",
            "commit-messages v1.0.2 (fixture-tap)"]
        # The stat answers the row: hashing a copy that is not there is the
        # cost this tool's "instant" cannot afford, and has nothing to say.
        assert hashed == ["commit-messages"]
        # Not monkeypatch.undo(): that would also undo the sandbox's HOME.
        monkeypatch.setattr(configuration.integrity, "locally_edited", real)
        row = next(line for line in boost("list").out.splitlines()
                   if line.startswith("brainstorming "))
        assert row.rstrip().endswith("missing")

    def test_an_unsafe_lock_key_does_not_fail_the_whole_list(self, boost,
                                                              tapped):
        """A hand-edited lock row named ``a:b`` cannot be joined onto the
        store, so the missing check skips it rather than raising: before
        the check, boost_list listed every row, and one bad key must not
        cost the agent the rest of them."""
        import json

        boost("install", "commit-messages", "brainstorming")
        lock = paths.store_dir() / ".skill-lock.json"
        data = json.loads(lock.read_text(encoding="utf-8"))
        data["skills"]["a:b"] = dict(data["skills"]["brainstorming"])
        lock.write_text(json.dumps(data), encoding="utf-8")
        text, is_err = _rpc("boost_list")
        assert is_err is False
        rows = text.splitlines()
        assert "a:b v1.4.0 (fixture-tap)" in rows
        assert "brainstorming v1.4.0 (fixture-tap)" in rows
        assert "commit-messages v1.0.2 (fixture-tap)" in rows

    def test_a_held_copy_is_not_missing(self, boost, tapped):
        boost("install", "commit-messages", "brainstorming")
        boost("quarantine", "brainstorming")
        assert not (paths.store_dir() / "brainstorming").exists()
        text, _ = _rpc("boost_list")
        assert text.splitlines()[0] == (
            "brainstorming v1.4.0 (fixture-tap) [quarantined]")

    def test_info_says_the_store_copy_is_gone(self, boost, tapped):
        import shutil

        from boost_cli.core import integrity, lockfile
        boost("install", "brainstorming")
        shutil.rmtree(paths.store_dir() / "brainstorming")
        entry = lockfile.get_skill("brainstorming")
        assert entry is not None
        text, is_err = _rpc("boost_info", name="brainstorming")
        assert is_err is False
        assert text == "\n".join((
            "name: brainstorming",
            "version: 1.4.0",
            "tap: fixture-tap",
            "upstream description: Structured ideation & divergent-thinking "
            "facilitation",
            "latest: 1.4.0",
            "installed: yes (%s)" % entry["installed_at"],
            "agents: %s" % integrity.reach_line("skill", entry,
                                                "brainstorming"),
            "store: missing — `boost heal` restores it"))
        cli = boost("info", "brainstorming").out
        assert "`boost heal` restores it" in cli

    def test_info_names_a_sideline_and_what_returns_it(self, boost, tapped):
        boost("install", "commit-messages", "brainstorming")
        boost("focus", "commit-messages")
        text, is_err = _rpc("boost_info", name="brainstorming")
        assert is_err is False
        lines = text.splitlines()
        assert lines[lines.index("agents: none") + 1:] == [
            "store: held aside — `boost focus --clear` puts it back",
            "sidelined: yes (by `boost focus`)"]
        cli = boost("info", "brainstorming").out
        assert "held aside — `boost focus --clear` puts it back" in cli

    def test_info_names_a_quarantine_hold_and_its_release(self, boost,
                                                          tapped):
        boost("install", "brainstorming")
        boost("quarantine", "brainstorming")
        text, _ = _rpc("boost_info", name="brainstorming")
        lines = text.splitlines()
        assert lines[lines.index("agents: none") + 1:] == [
            "store: held aside — `boost quarantine --release brainstorming` "
            "puts it back",
            "quarantined: yes"]

    def test_an_intact_install_has_no_store_line(self, boost, tapped):
        boost("install", "brainstorming")
        text, _ = _rpc("boost_info", name="brainstorming")
        assert not any(line.startswith(("store:", "sidelined:"))
                       for line in text.splitlines())
        listed, _ = _rpc("boost_list")
        assert listed.splitlines()[0] == "brainstorming v1.4.0 (fixture-tap)"

    def test_a_project_install_has_no_store_to_be_missing_from(self, boost,
                                                                tapped):
        # A repo has no canonical store: its absence there is not damage.
        boost("install", "brainstorming", "--local")
        text, _ = _rpc("boost_info", name="brainstorming")
        assert "store:" not in text
        listed, _ = _rpc("boost_list")
        assert "[missing]" not in listed
