# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Functional tests: install and doctor say what Claude Code's listing holds.

Every figure below is worked out by hand from the tap this file builds, not
read back from ``core.listing``, so a wrong formula cannot agree with itself:

* ``alpha``: name 5 + description 10 = 15
* ``beta``: name 4 + description 20, a space, ``when_to_use`` 5 = 30
* ``gamma``: name 5, ``disable-model-invocation: true`` = 5
"""
from __future__ import annotations

import json
import subprocess

import pytest

GAUGE = "chars to Claude Code's always-loaded skill listing"

SKILLS = {
    "alpha": "name: alpha\ndescription: %s" % ("a" * 10),
    "beta": "name: beta\ndescription: %s\nwhen_to_use: %s" % ("b" * 20, "w" * 5),
    "gamma": "name: gamma\ndescription: %s\ndisable-model-invocation: true"
             % ("g" * 30),
}


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True,
                   capture_output=True)


@pytest.fixture
def gauge_tap(boost, sandbox, tmp_path):
    """A tapped registry of the three skills above; returns its tap name."""
    repo = tmp_path / "gauge-tap"
    for name, fields in SKILLS.items():
        d = repo / "skills" / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            "---\n%s\nversion: 1.0.0\n---\n\n# %s\n\nUse it.\n" % (fields, name),
            encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@boost.test", "-c", "user.name=t",
         "commit", "-qm", "init")
    boost("tap", str(repo))
    return "gauge-tap"


def _plant(sandbox, dirname, fields):
    d = sandbox / ".claude" / "skills" / dirname
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("---\n%s\n---\n" % fields, encoding="utf-8")


def _listing_rows(boost):
    r = boost("doctor", "--json", expect=None)
    return [c for c in json.loads(r.out)["checks"] if c["name"] == "skill-listing"]


def _said(r) -> str:
    """Stdout with the pane wrapping folded back into single spaces."""
    return " ".join(r.out.split())


def test_one_install_says_what_it_added(boost, gauge_tap):
    r = boost("install", "alpha")
    assert "+15 %s (now 15 across 1 skill)" % GAUGE in _said(r)


def test_skills_boost_does_not_own_count_too(boost, sandbox, gauge_tap):
    # name "hand" 4 + description 6 = 10, in a real dir boost never wrote.
    _plant(sandbox, "hand-made", "name: hand\ndescription: hhhhhh")
    r = boost("install", "alpha")
    assert "+15 %s (now 25 across 2 skills)" % GAUGE in _said(r)


def test_a_whole_tap_install_sums_its_skills(boost, gauge_tap):
    r = boost("install", gauge_tap, "-y")
    assert "+50 %s (now 50 across 3 skills)" % GAUGE in _said(r)


def test_the_whole_tap_question_shows_the_figure_first(boost, sandbox, gauge_tap,
                                                       monkeypatch):
    monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
    _plant(sandbox, "hand-made", "name: hand\ndescription: hhhhhh")
    said = _said(boost("install", gauge_tap, expect=1))
    line = "+50 %s if installed (then 60 across 4 skills)" % GAUGE
    assert line in said
    assert said.index(line) < said.index("cancelled")


def test_the_question_counts_a_reinstall_as_the_difference(boost, sandbox,
                                                           gauge_tap,
                                                           monkeypatch):
    boost("install", "alpha")
    monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
    r = boost("install", gauge_tap, "--force", expect=1)
    # alpha is relisted at the same 15, so only beta and gamma are new.
    assert "+35 %s if installed (then 50 across 3 skills)" % GAUGE in _said(r)


def test_a_reinstall_reports_an_unchanged_figure(boost, gauge_tap):
    boost("install", "alpha")
    r = boost("install", "alpha", "--force")
    assert "+0 %s (now 15 across 1 skill)" % GAUGE in _said(r)


def test_an_install_that_skips_claude_code_says_nothing(boost, gauge_tap,
                                                        monkeypatch):
    r = boost("install", "alpha", "--agent", "cursor")
    assert GAUGE not in _said(r)
    monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
    r = boost("install", gauge_tap, "--agent", "cursor", expect=1)
    assert GAUGE not in _said(r)


def test_a_project_install_says_nothing(boost, gauge_tap, monkeypatch):
    r = boost("install", "alpha", "--local")
    assert GAUGE not in _said(r)
    monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
    r = boost("install", gauge_tap, "--local", expect=1)
    assert GAUGE not in _said(r)


def test_with_claude_code_disabled_nothing_is_said(boost, gauge_tap,
                                                   monkeypatch):
    boost("config", "set", "agents.claude-code.enabled", "false")
    r = boost("install", "alpha")
    assert GAUGE not in _said(r)
    monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)
    r = boost("install", gauge_tap, expect=1)
    assert GAUGE not in _said(r)
    assert _listing_rows(boost) == []


@pytest.fixture
def kinds_tap(boost, sandbox, tmp_path):
    """A tapped registry of one rule (``tidy``) and one workflow (``ship``)."""
    repo = tmp_path / "kinds-tap"
    (repo / "rules").mkdir(parents=True)
    (repo / "commands").mkdir()
    (repo / "rules" / "tidy.mdc").write_text(
        "---\ndescription: Keep it tidy\nglobs: \"*.py\"\n---\n\nUse ruff.\n",
        encoding="utf-8")
    (repo / "commands" / "ship.md").write_text(
        "---\ndescription: Ship a release\n---\n\nRun the release.\n",
        encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@boost.test", "-c", "user.name=t",
         "commit", "-qm", "init")
    boost("tap", str(repo))
    return "kinds-tap"


def test_a_rule_or_workflow_install_says_nothing(boost, kinds_tap):
    # Both are written for claude-code, so their results name it as reached,
    # and neither touches ~/.claude/skills.
    for name in ("tidy", "ship"):
        r = boost("install", name)
        assert "claude-code" in r.out
        assert GAUGE not in _said(r)


# ── what it costs to say it ─────────────────────────────────────────────

@pytest.fixture
def scans(monkeypatch):
    """Every whole-dir read of a skills dir, by the dir it read."""
    from boost_cli.core import listing
    calls = []
    real = listing.measure

    def counted(where):
        calls.append(where)
        return real(where)
    monkeypatch.setattr(listing, "measure", counted)
    return calls


def test_one_install_reads_the_dir_once(boost, gauge_tap, scans):
    # Before the run, for the total; after it, only the link it made is
    # read, not every SKILL.md in ~/.claude/skills a second time.
    r = boost("install", "alpha")
    assert "+15 %s (now 15 across 1 skill)" % GAUGE in _said(r)
    assert len(scans) == 1


def test_the_whole_tap_question_and_its_install_share_one_read(boost, gauge_tap,
                                                               scans):
    # BOOST_ASSUME_YES answers the question, so both lines are printed.
    said = _said(boost("install", gauge_tap))
    assert "+50 %s if installed (then 50 across 3 skills)" % GAUGE in said
    assert "+50 %s (now 50 across 3 skills)" % GAUGE in said
    assert len(scans) == 1


def test_an_install_that_cannot_reach_claude_code_reads_nothing(boost,
                                                               gauge_tap,
                                                               kinds_tap,
                                                               scans):
    boost("install", "alpha", "--agent", "cursor")
    boost("install", gauge_tap, "--dry-run", "--agent", "cursor")
    boost("install", gauge_tap, "--agent", "cursor", expect=None)
    boost("install", "tidy")
    boost("install", "ship")
    assert scans == []


def test_a_whole_tap_dry_run_shows_the_projection(boost, gauge_tap):
    said = _said(boost("install", gauge_tap, "--dry-run", "-y"))
    assert "+50 %s if installed (then 50 across 3 skills)" % GAUGE in said
    assert said.endswith("dry run — nothing was changed")
    said = _said(boost("install", gauge_tap, "--dry-run", "--agent", "cursor"))
    assert GAUGE not in said


def test_the_figure_lines_are_never_folded(boost, gauge_tap, monkeypatch):
    # A line of figures is data: folded at a narrow pane, or at the 80
    # columns a redirected stdout falls back to, a grep for it misses.
    monkeypatch.setenv("COLUMNS", "30")
    r = boost("install", gauge_tap)
    assert ("\n  +50 %s if installed (then 50 across 3 skills)\n" % GAUGE
            in r.out)
    assert "\n  +50 %s (now 50 across 3 skills)\n" % GAUGE in r.out


def test_doctor_notes_the_total(boost, sandbox, gauge_tap):
    _plant(sandbox, "hand-made", "name: hand\ndescription: hhhhhh")
    boost("install", gauge_tap, "-y")
    message = ("Claude Code's always-loaded skill listing: 60 chars across "
               "4 skills in ~/.claude/skills. Claude Code keeps the listing "
               "within 1% of the model's context window and drops the "
               "least-used skills' descriptions past it")
    assert _listing_rows(boost) == [{"name": "skill-listing", "status": "info",
                                     "message": message, "hint": None}]
    assert message in _said(boost("doctor", expect=None))


def test_doctor_is_silent_with_no_skills(boost, sandbox):
    assert _listing_rows(boost) == []


# ── the MCP tools say the same ─────────────────────────────────────────

def _mcp(tool, **args):
    """Through the JSON-RPC handler, as an agent's host calls it."""
    from boost_cli.commands import configuration
    from boost_cli.core import mcp
    resp = mcp.handle_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": tool, "arguments": args}},
        version="test", registry=configuration.REGISTRY)
    res = resp["result"]
    return res["content"][0]["text"], res.get("isError", False)


def test_an_mcp_install_says_what_it_added(boost, sandbox, gauge_tap):
    # boost_install is the path an agent takes with nobody watching; it
    # used to say nothing of what the install added to every session.
    _plant(sandbox, "hand-made", "name: hand\ndescription: hhhhhh")
    text, is_err = _mcp("boost_install", name="beta")
    assert is_err is False
    assert "+30 %s (now 40 across 2 skills)" % GAUGE in text.splitlines()


def test_an_mcp_install_that_skips_claude_code_says_nothing(
        boost, gauge_tap, kinds_tap, tmp_path, monkeypatch, scans):
    # Both are written for Claude Code, and neither touches ~/.claude/skills.
    for name, reached in (("tidy", ".claude/CLAUDE.md"), ("ship", "claude-code")):
        text, is_err = _mcp("boost_install", name=name)
        assert (is_err, reached in text) == (False, True)
        assert GAUGE not in text
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.chdir(repo)
    text, is_err = _mcp("boost_install", name="alpha", scope="project")
    assert is_err is False
    assert GAUGE not in text
    boost("config", "set", "agents.claude-code.enabled", "false")
    text, is_err = _mcp("boost_install", name="gamma")
    assert is_err is False
    assert GAUGE not in text
    # ...and none of them read ~/.claude/skills to find that out.
    assert scans == []


def test_an_mcp_reinstall_reads_nothing(boost, gauge_tap, scans):
    _mcp("boost_install", name="alpha")
    text, is_err = _mcp("boost_install", name="alpha")
    assert (is_err, "nothing was changed" in text) == (False, True)
    assert GAUGE not in text
    assert len(scans) == 1


def test_an_mcp_install_refused_by_a_dir_of_yours_says_nothing(
        boost, sandbox, gauge_tap):
    # Your own ~/.claude/skills/alpha stays where it is, the link is
    # refused, and the listing Claude Code reads did not change.
    _plant(sandbox, "alpha", "name: mine\ndescription: x")
    text, is_err = _mcp("boost_install", name="alpha")
    assert is_err is False
    assert GAUGE not in text


def test_an_mcp_install_reads_the_dir_once(boost, gauge_tap, scans):
    text, _ = _mcp("boost_install", name="alpha")
    assert "+15 %s (now 15 across 1 skill)" % GAUGE in text
    assert len(scans) == 1


def test_mcp_doctor_notes_the_total_without_counting_it(boost, sandbox,
                                                        gauge_tap):
    _plant(sandbox, "hand-made", "name: hand\ndescription: hhhhhh")
    boost("install", gauge_tap, "-y")
    text, is_err = _mcp("boost_doctor")
    assert is_err is False
    assert ("note: Claude Code's always-loaded skill listing: 60 chars across "
            "4 skills in ~/.claude/skills. Claude Code keeps the listing "
            "within 1% of the model's context window and drops the "
            "least-used skills' descriptions past it") in text.splitlines()
    from boost_cli.commands import configuration
    assert text.splitlines()[-1] == configuration.DOCTOR_CLEAN


def test_mcp_doctor_is_silent_with_no_skills(boost, sandbox, gauge_tap):
    text, _ = _mcp("boost_doctor")
    assert "skill listing" not in text
