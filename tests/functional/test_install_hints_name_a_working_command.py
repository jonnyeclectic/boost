# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Functional: what an install tells the user to run next does what it says.

Three hints that named a command which did something else:

* Installing a rule or workflow from tap B over tap A's copy hinted
  `boost reinstall x`. That reinstalls A's copy — the one the lock records —
  and reports success, so the user kept A's text in every agent's context.
* The "exists in multiple taps" example named the trusted tap's qualified
  name even when that tap ships the name as two different items, where it
  fails again with "matches N different …".
* `install x --force --agent a` narrowed the declared scope, left the other
  agents' links in place and said only "→ a"; `boost sync` and `boost doctor`
  then reported links outside the declared scope that nothing had mentioned.
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess

import pytest

from boost_cli.commands import configuration
from boost_cli.core import lockfile, mcp, paths, projectlock, store


def _git_tap(root, files: dict[str, str]):
    """A local tap: ``files`` maps a repo-relative path to its text."""
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def run(*a):
        subprocess.run(a, cwd=root, check=True, capture_output=True)
    run("git", "init", "-q")
    run("git", "config", "user.email", "t@boost.test")
    run("git", "config", "user.name", "T")
    run("git", "config", "maintenance.auto", "false")
    run("git", "add", "-A")
    run("git", "commit", "-qm", "items")
    return root


def _flat(text: str) -> str:
    return " ".join(text.split())


def _rule(text):
    return "---\ndescription: tabs (%s)\nalwaysApply: true\n---\n\n%s\n" % (
        text, text)


def _cmd(text):
    return "---\ndescription: %s\n---\n\n%s\n" % (text, text)


@pytest.fixture()
def two_taps(boost, sandbox, tmp_path):
    """Taps `rt` and `tb`, each shipping its own `tabs` rule and `deploy`
    workflow, different text in each."""
    for name, who in (("rt", "team A"), ("tb", "team B")):
        root = _git_tap(tmp_path / name, {
            "rules/tabs.mdc": _rule("Indent with tabs (%s)" % who),
            "commands/deploy.md": _cmd("Deploy the app (%s)" % who)})
        boost("tap", root)
    return boost


def _call(tool, **args):
    """Through the JSON-RPC handler, so a raised BoostError is the reply."""
    resp = mcp.handle_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": tool, "arguments": args}},
        version="test", registry=configuration.REGISTRY)
    res = resp["result"]
    return res["content"][0]["text"], res.get("isError", False)


def _run_hint(boost, err: str, **kw):
    """Run the backticked `boost install …` command a hint names."""
    (cmd,) = re.findall(r"`(boost install [^`]+)`", err)
    return boost(*shlex.split(cmd)[1:], **kw)


class TestARuleOrWorkflowFromAnotherTap:
    @pytest.mark.parametrize("name, kind", [("tabs", "rule"),
                                            ("deploy", "workflow")])
    def test_the_hint_switches_to_the_tap_asked_for(self, two_taps, name, kind):
        boost = two_taps
        boost("install", "rt:" + name)
        for extra in ((), ("--dry-run",)):
            r = boost("install", "tb:" + name, *extra, expect=1)
            assert _flat(r.err) == (
                "Error: %s is already installed from rt, not tb "
                "hint: `boost install tb:%s --force` to replace it"
                % (name, name)), extra
        _run_hint(boost, r.err)
        row = (lockfile.get_rule if kind == "rule" else lockfile.get_workflow)(name)
        assert row["tap"] == "tb"
        written = (paths.home() / ".claude" / "CLAUDE.md" if kind == "rule"
                   else paths.home() / ".claude" / "commands" / "deploy.md")
        text = written.read_text(encoding="utf-8")
        assert "team B" in text and "team A" not in text

    @pytest.mark.parametrize("name, kind", [("tabs", "rule"),
                                            ("deploy", "workflow")])
    def test_at_project_scope_the_hint_keeps_local(self, two_taps, tmp_path,
                                                   monkeypatch, name, kind):
        boost = two_taps
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        boost("install", "rt:" + name, "--local")
        for extra in ((), ("--dry-run",)):
            r = boost("install", "tb:" + name, "--local", *extra, expect=1)
            assert _flat(r.err) == (
                "Error: %s is already installed from rt, not tb "
                "hint: `boost install tb:%s --local --force` to replace it"
                % (name, name)), extra
        _run_hint(boost, r.err)
        row = (lockfile.get_rule if kind == "rule" else lockfile.get_workflow)(name)
        assert (row["tap"], row["scope"]) == ("tb", "project")
        written = (repo / "CLAUDE.local.md" if kind == "rule"
                   else repo / ".claude" / "commands" / "deploy.md")
        text = written.read_text(encoding="utf-8")
        assert "team B" in text and "team A" not in text

    def test_the_same_tap_keeps_the_reinstall_hint(self, two_taps):
        boost = two_taps
        boost("install", "rt:tabs")
        r = boost("install", "rt:tabs")
        assert "tabs is already installed" in _flat(r.err + r.out)
        assert "`boost reinstall tabs` to force" in _flat(r.err + r.out)


@pytest.fixture()
def twice_taps(boost, sandbox, tmp_path):
    """Taps `rt` and `tb`, where `tb` ships `tabs` and `deploy` twice each —
    a top copy and a deeper one, different text — so `tb:tabs` alone is
    "matches 2 different rules in tb"."""
    _git_tap(tmp_path / "rt", {
        "rules/tabs.mdc": _rule("Indent with tabs (team A)"),
        "commands/deploy.md": _cmd("Deploy the app (team A)")})
    _git_tap(tmp_path / "tb", {
        "rules/tabs.mdc": _rule("Indent with tabs (team B top)"),
        "pack/team/rules/tabs.mdc": _rule("Indent with tabs (team B ops)"),
        "commands/deploy.md": _cmd("Deploy the app (team B top)"),
        "pack/ops/commands/deploy.md": _cmd("Deploy the app (team B ops)")})
    for name in ("rt", "tb"):
        boost("tap", tmp_path / name)
    return boost


class TestTheSwitchNamesTheCopyAskedFor:
    """When the tap asked for ships the name more than once, the switch hint
    carries the ``--path`` that picks the copy: without it the command it
    names answers "matches 2 different …", and that error's own retry (add
    ``--path``, no ``--force``) comes straight back to this refusal."""

    # The directory the hint names, and the suffix of it the user typed:
    # the hint spells the copy out whole rather than echoing the request.
    @pytest.mark.parametrize("name, kind, rel, typed", [
        ("tabs", "rule", "pack/team/rules", "team/rules"),
        ("deploy", "workflow", "pack/ops/commands", "ops/commands")])
    @pytest.mark.parametrize("local", [False, True])
    def test_the_hint_keeps_the_path_and_runs(self, twice_taps, tmp_path,
                                              monkeypatch, name, kind, rel,
                                              typed, local):
        boost = twice_taps
        repo = tmp_path / "proj"
        scope = ("--local",) if local else ()
        if local:
            (repo / ".git").mkdir(parents=True)
            monkeypatch.chdir(repo)
        boost("install", "rt:" + name, *scope)
        for extra in ((), ("--dry-run",)):
            r = boost("install", "tb:" + name, "--path", typed, *scope, *extra,
                      expect=1)
            assert _flat(r.err) == (
                "Error: %s is already installed from rt, not tb "
                "hint: `boost install tb:%s --path %s%s --force` to replace it"
                % (name, name, rel, " --local" if local else "")), extra
        # Without the path, the command it used to name fails.
        boost("install", "tb:" + name, *scope, "--force", expect=1)
        _run_hint(boost, r.err)
        row = (lockfile.get_rule if kind == "rule" else lockfile.get_workflow)(name)
        assert row["tap"] == "tb"
        if kind == "rule":
            written = (repo / "CLAUDE.local.md" if local
                       else paths.home() / ".claude" / "CLAUDE.md")
        else:
            written = ((repo if local else paths.home())
                       / ".claude" / "commands" / "deploy.md")
        text = written.read_text(encoding="utf-8")
        assert "team B ops" in text, text
        assert "team A" not in text and "team B top" not in text, text

    def test_a_tap_shipping_it_once_names_no_path(self, two_taps):
        # The single-copy hint is unchanged, `--path` passed or not.
        boost = two_taps
        boost("install", "rt:deploy")
        r = boost("install", "tb:deploy", "--path", "commands", expect=1)
        assert "`boost install tb:deploy --force` to replace it" in _flat(r.err)


class TestASkillFromAnotherTap:
    """Skills already said this; pinned so the three kinds stay in step."""

    def test_user_and_project_scope(self, boost, rival_tap, tmp_path,
                                    monkeypatch):
        boost("install", "fixture-tap:brainstorming")
        r = boost("install", "rival-tap:brainstorming", expect=1)
        assert "`boost install rival-tap:brainstorming --force` to replace it" \
            in _flat(r.err)
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        boost("install", "fixture-tap:brainstorming", "--local")
        r = boost("install", "rival-tap:brainstorming", "--local", "--dry-run",
                  expect=1)
        assert ("`boost install rival-tap:brainstorming --local --force` to "
                "replace it") in _flat(r.err)


@pytest.fixture()
def twin_tap(boost, tapped, tmp_path):
    """A ★ tap shipping `brainstorming` as two different skills, beside the
    fixture tap's one: the ★ makes it the tap the example names."""
    root = _git_tap(tmp_path / "twin-tap", {
        "skills/brainstorming/SKILL.md":
            "---\nname: brainstorming\ndescription: Twin top copy\n"
            "version: 2.0.0\n---\n\n# Top\n",
        "plugins/p/skills/brainstorming/SKILL.md":
            "---\nname: brainstorming\ndescription: Twin plugin copy\n"
            "version: 2.0.1\n---\n\n# Plugin\n"})
    boost("tap", root, "--curated")
    return boost


class TestTheCrossTapExampleResolves:
    HINT = ("hint: qualify it and name the copy, e.g. `boost install "
            "twin-tap:brainstorming --path skills/brainstorming` — twin-tap "
            "ships the name more than once, and `boost cat` reads it with the "
            "same arguments")

    @pytest.mark.parametrize("cmd", ["install", "info", "cat"])
    def test_the_hint_names_a_command_that_runs(self, twin_tap, cmd):
        boost = twin_tap
        r = boost(cmd, "brainstorming", expect=1)
        assert "'brainstorming' exists in multiple taps" in r.err
        assert self.HINT in _flat(r.err)

    def test_running_it_installs_the_named_copy(self, twin_tap):
        boost = twin_tap
        r = boost("install", "brainstorming", expect=1)
        _run_hint(boost, r.err)
        row = lockfile.get_skill("brainstorming")
        assert (row["tap"], row["source_dir"]) == ("twin-tap",
                                                   "skills/brainstorming")

    @pytest.mark.parametrize("local", [False, True])
    def test_a_skill_switch_keeps_the_path_and_runs(self, twin_tap, tmp_path,
                                                    monkeypatch, local):
        # Skills had the switch hint already, and the same gap: twin-tap
        # ships the name twice, so `twin-tap:brainstorming --force` fails.
        boost = twin_tap
        scope = ("--local",) if local else ()
        if local:
            repo = tmp_path / "proj"
            (repo / ".git").mkdir(parents=True)
            monkeypatch.chdir(repo)
        boost("install", "fixture-tap:brainstorming", *scope)
        for extra in ((), ("--dry-run",)):
            r = boost("install", "twin-tap:brainstorming", "--path",
                      "p/skills/brainstorming", *scope, *extra, expect=1)
            assert ("hint: `boost install twin-tap:brainstorming --path "
                    "plugins/p/skills/brainstorming%s --force` to replace it"
                    % (" --local" if local else "")) in _flat(r.err), extra
        _run_hint(boost, r.err)
        if local:
            row = projectlock.get_skill(repo, "brainstorming")
        else:
            row = lockfile.get_skill("brainstorming")
        assert (row["tap"], row["source_dir"]) == (
            "twin-tap", "plugins/p/skills/brainstorming")

    def test_the_chain_from_a_bare_name_ends_installed(self, twin_tap):
        # Each hint's command, run as printed, until one installs: the
        # cross-tap example, then the switch it runs into.
        boost = twin_tap
        boost("install", "fixture-tap:brainstorming")
        r = boost("install", "brainstorming", expect=1)
        assert "exists in multiple taps" in r.err
        r = _run_hint(boost, r.err, expect=1)
        assert "from fixture-tap, not twin-tap" in _flat(r.err)
        _run_hint(boost, r.err)
        row = lockfile.get_skill("brainstorming")
        assert (row["tap"], row["source_dir"]) == ("twin-tap",
                                                   "skills/brainstorming")

    @pytest.mark.parametrize("reader", ["info", "cat", "preview", "deps"])
    def test_its_arguments_work_for_the_readers(self, twin_tap, reader):
        boost = twin_tap
        boost(reader, "twin-tap:brainstorming", "--path", "skills/brainstorming")

    def test_mcp_says_it_in_its_own_grammar(self, twin_tap):
        for tool in ("boost_read", "boost_info", "boost_install"):
            text, is_err = _call(tool, name="brainstorming")
            assert is_err is True, tool
            assert text.endswith(
                "hint: call again with the qualified name and its \"path\", "
                "e.g. {\"name\": \"twin-tap:brainstorming\", \"path\": "
                "\"skills/brainstorming\"}"), (tool, text)
        text, is_err = _call("boost_read", name="twin-tap:brainstorming",
                             path="skills/brainstorming")
        assert is_err is False, text
        assert "Twin top copy" in text


class TestNarrowingSaysWhatItLeft:
    LINE = ("! 3 links outside the declared scope: brainstorming → windsurf, "
            "brainstorming → cursor, brainstorming → antigravity — remove with "
            "`boost sync --prune`, or widen the scope with `boost install "
            "<skill> --force` naming every `--agent`")

    def _agents(self):
        for d in (".claude", ".cursor", ".windsurf", ".gemini"):
            (paths.home() / d).mkdir(exist_ok=True)

    def test_install_prints_the_line_sync_prints(self, boost, tapped):
        self._agents()
        boost("install", "brainstorming")
        r = boost("install", "brainstorming", "--force", "--agent", "claude-code")
        assert self.LINE in _flat(r.out)
        assert self.LINE in _flat(boost("sync").out)
        # The command it names does what it says.
        boost("sync", "--prune", "-y")
        assert store.linked_agents("brainstorming") == ["claude-code"]
        boost("doctor")
        r = boost("install", "brainstorming", "--force", "--agent", "claude-code")
        assert "outside the declared scope" not in r.out

    def test_a_forced_install_replaying_the_narrowing_says_it_too(
            self, boost, tapped):
        # No `--agent` this run, but the install replays the recorded scope,
        # so the links it leaves are outside it just the same — and sync
        # would say so next.
        self._agents()
        boost("install", "brainstorming")
        boost("install", "brainstorming", "--force", "--agent", "claude-code")
        r = boost("install", "brainstorming", "--force")
        assert self.LINE in _flat(r.out)
        # reinstall and update replay it too, and keep their own report.
        assert "outside the declared scope" not in boost(
            "reinstall", "brainstorming").out

    def test_a_widening_or_plain_install_says_nothing(self, boost, tapped):
        self._agents()
        r = boost("install", "brainstorming")
        assert "outside the declared scope" not in r.out
        boost("install", "brainstorming", "--force", "--agent", "claude-code")
        r = boost("install", "brainstorming", "--force", "--agent", "claude-code",
                  "--agent", "windsurf", "--agent", "cursor",
                  "--agent", "antigravity")
        assert "outside the declared scope" not in r.out

    def test_project_scope_keeps_its_copies_recorded(self, boost, tapped,
                                                     tmp_path, monkeypatch):
        # A narrowed project install carries the other copies forward in its
        # lock row, so nothing is out of scope there and sync has no line.
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        boost("install", "brainstorming", "--local")
        r = boost("install", "brainstorming", "--local", "--force",
                  "--agent", "claude-code")
        assert "outside the declared scope" not in r.out
        assert "outside the declared scope" not in boost("sync").out
        assert os.path.isdir(repo / ".cursor" / "skills" / "brainstorming")
