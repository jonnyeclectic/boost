# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost doctor` names a project skill Gemini CLI or Codex reads twice.

Another installer (`gh skill`, `npx skills`) writes ``.agents/skills/<name>``.
Gemini CLI and Codex read that dir beside the ``.gemini/skills`` and
``.codex/skills`` copies `boost install --local` writes. So one skill reaches
each of them twice, and doctor called the repo healthy. The duplicate is an
issue and exits 1, like the user-scope ``duplicate-discovery``. Without the
other copy the report is the one it always was, byte for byte.

When both copies are boost's, the repo's layout is the cause (``.agents/skills``
linked to ``../.claude/skills``, or ``agents.codex.project_dir = .agents``),
and nothing boost runs clears it: `boost heal` and `boost sync` write a copy
deleted by hand back. So it is a note, and doctor exits as it did before the
check existed.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    d = tmp_path / "proj"
    d.mkdir()
    subprocess.run(["git", "init", "-q", str(d)], check=True)
    monkeypatch.chdir(d)
    return d


def _theirs(repo) -> None:
    d = repo / ".agents" / "skills" / "brainstorming"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: brainstorming\ndescription: another installer's\n---\n"
        "body\n", encoding="utf-8")


def test_another_installers_copy_is_an_issue_and_only_while_it_is_there(
        boost, tapped, repo):
    boost("install", "--local", "brainstorming")
    clean = boost("doctor")
    clean_json = boost("doctor", "--json")

    _theirs(repo)
    res = boost("doctor", expect=1)
    flat = " ".join(res.out.split())
    assert ("! project skill brainstorming is in two dirs Gemini CLI reads, "
            "boost's .gemini/skills/brainstorming and "
            ".agents/skills/brainstorming — Gemini CLI loads the .agents copy "
            "and warns \"Skill conflict detected\" each session; no boost "
            "command removes only its Gemini CLI copy, so keep boost's and "
            "remove .agents/skills/brainstorming with the installer that "
            "wrote it: that copy is the installer's, not boost's") in flat
    assert ("! project skill brainstorming is in two dirs Codex reads, "
            "boost's .codex/skills/brainstorming and "
            ".agents/skills/brainstorming — Codex lists both copies to the "
            "model; no boost command removes only its Codex copy, so keep "
            "boost's and remove .agents/skills/brainstorming with the "
            "installer that wrote it: that copy is the installer's, not "
            "boost's") in flat
    checks = json.loads(boost("doctor", "--json", expect=1).out)["checks"]
    assert [c["status"] for c in checks
            if c["name"] == "project-duplicate"] == ["issue", "issue"]

    shutil.rmtree(repo / ".agents")
    again = boost("doctor")
    assert (again.rc, again.out, again.err) == (clean.rc, clean.out,
                                                clean.err)
    assert boost("doctor", "--json").out == clean_json.out


def test_doctor_writes_nothing_into_agents_skills(boost, tapped, repo):
    """Detect only: the other installer's copy is left as it was."""
    boost("install", "--local", "brainstorming")
    _theirs(repo)
    md = repo / ".agents" / "skills" / "brainstorming" / "SKILL.md"
    before = md.read_bytes(), sorted(p.name for p in md.parent.parent.iterdir())
    boost("doctor", expect=1)
    assert (md.read_bytes(),
            sorted(p.name for p in md.parent.parent.iterdir())) == before


def test_a_skill_neither_host_loads_is_no_duplicate(boost, tapped, repo,
                                                    tmp_path):
    """A SKILL.md with a ``name`` and no ``description``: Gemini CLI 0.61.0
    and Codex 0.179.0 both skip it, so a second copy is not read twice by
    either, and the report is the one without it, byte for byte."""
    text = "---\nname: nodesc\nversion: 1.0.0\n---\nbody\n"
    tap = tmp_path / "nodesc-tap"
    (tap / "skills" / "nodesc").mkdir(parents=True)
    (tap / "skills" / "nodesc" / "SKILL.md").write_text(text,
                                                         encoding="utf-8")
    for argv in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=t", "-c", "user.email=t@t", "commit",
                  "-qm", "nodesc"]):
        subprocess.run(["git", *argv], cwd=tap, check=True,
                       capture_output=True)
    boost("tap", tap)
    boost("install", "--local", "nodesc")
    clean = boost("doctor")
    theirs = repo / ".agents" / "skills" / "nodesc"
    theirs.mkdir(parents=True)
    (theirs / "SKILL.md").write_text(text, encoding="utf-8")
    again = boost("doctor")
    assert (again.rc, again.out, again.err) == (clean.rc, clean.out,
                                                clean.err)
    assert "project-duplicate" not in boost("doctor", "--json").out


#: The note for brainstorming when the repo's layout makes ``host`` read
#: boost's copy for another agent beside its own.
LAYOUT_NOTE = {
    "Codex": "project skill brainstorming: the repo's layout makes Codex read "
             "it from two dirs boost writes, .codex/skills/brainstorming and "
             ".agents/skills/brainstorming (boost's %s), so Codex lists both "
             "copies to the model; both are boost's copies of the same skill, "
             "so it is harmless to leave",
    "Gemini CLI": "project skill brainstorming: the repo's layout makes Gemini "
                  "CLI read it from two dirs boost writes, "
                  ".gemini/skills/brainstorming and "
                  ".agents/skills/brainstorming (boost's %s), so Gemini CLI "
                  "loads the .agents copy and warns \"Skill conflict "
                  "detected\" each session; both are boost's copies of the "
                  "same skill, so it is harmless to leave"}

#: Whose copy ``.agents/skills/brainstorming`` is, in each layout, per host.
OWNER = {
    "agents-linked-to-claude": {
        "Codex": "claude-code copy .claude/skills/brainstorming, through a "
                 "symlink",
        "Gemini CLI": "claude-code copy .claude/skills/brainstorming, "
                      "through a symlink"},
    "codex-project-dir-agents": {"Gemini CLI": "codex copy"},
}


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privilege")
def test_agents_skills_linked_to_claudes_is_never_the_installers(
        boost, tapped, repo):
    """`.agents/skills -> ../.claude/skills`: the `.agents` copy is boost's
    claude-code copy. Called another installer's, deleting it deleted
    boost's and `boost heal` restored it. Both hosts' lines are notes, and
    doctor exits 0."""
    (repo / ".claude" / "skills").mkdir(parents=True)
    (repo / ".agents").mkdir()
    os.symlink("../.claude/skills", repo / ".agents" / "skills")
    boost("install", "--local", "brainstorming")
    flat = " ".join(boost("doctor").out.split())
    assert "installer that wrote it" not in flat
    for host, owner in OWNER["agents-linked-to-claude"].items():
        assert LAYOUT_NOTE[host] % owner in flat


def _commit(repo) -> None:
    for argv in (["add", "-A"],
                 ["-c", "user.name=t", "-c", "user.email=t@t", "commit",
                  "-qm", "skills"]):
        subprocess.run(["git", *argv], cwd=repo, check=True,
                       capture_output=True)


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privilege")
@pytest.mark.parametrize("layout", sorted(OWNER))
def test_both_boosts_names_no_command_and_a_clone_keeps_every_copy(
        boost, tapped, repo, tmp_path, monkeypatch, layout):
    """A teammate clones the repo onto a HOME with no tap. Both copies are
    boost's, and nothing boost runs clears that: a copy deleted by hand
    comes back with `boost heal` or `boost sync`, and `boost uninstall
    --local` then `boost install --local --agent ...` deleted every copy
    and wrote none back, with no tap to read. So each line is a note that
    names no command, doctor exits 0 with no issue counted, as it did on
    ae75c757 before this check existed (measured there: rc 0, `"issues":
    0`, in both layouts), and the clone's tree is left as it was."""
    if layout == "agents-linked-to-claude":
        (repo / ".claude" / "skills").mkdir(parents=True)
        (repo / ".agents").mkdir()
        os.symlink("../.claude/skills", repo / ".agents" / "skills")
    else:
        # This HOME's only: the teammate's has no such setting.
        boost("config", "set", "agents.codex.project_dir", ".agents")
    boost("install", "--local", "brainstorming")
    _commit(repo)
    mate = tmp_path / "mate"
    subprocess.run(["git", "clone", "-q", str(repo), str(mate)], check=True,
                   capture_output=True)
    home = tmp_path / "mate-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(mate)

    res = boost("doctor")
    flat = " ".join(res.out.split())
    want = [LAYOUT_NOTE[host] % owner
            for host, owner in sorted(OWNER[layout].items())]
    for line in want:
        assert line in flat
    assert "✓ 1 project skill intact in" in flat
    doc = json.loads(boost("doctor", "--json").out)
    assert doc["issues"] == 0
    assert [(c["status"], c["message"]) for c in doc["checks"]
            if c["name"] == "project-duplicate"] == [("info", line)
                                                     for line in want]
    assert all("`" not in line for line in want)
    status = subprocess.run(["git", "status", "--porcelain"], cwd=mate,
                            check=True, capture_output=True, text=True)
    assert status.stdout == ""


#: Frontmatter shapes from real SKILL.md files, which Codex 0.179.0 loads:
#: figma-generative-plugins, sf-b2c-scapi and rust-review-playbook. Doctor
#: read each as YAML Codex refuses, so on a Codex-only machine a second copy
#: of any of them went unreported and the repo read as healthy.
CODEX_LOADS = {
    "figma-generative-plugins": (
        'description: "**MANDATORY prerequisite** — load this skill before '
        'calling `create_generative_plugin`."\n'),
    "sf-b2c-scapi": (
        'description: >\n  "Build with Salesforce Commerce API (SCAPI) — '
        'Shopper APIs,\n  SLAS authentication."\n'),
    "rust-review-playbook": (
        "description: Audits Rust code for unsafe blocks.\n"
        "dependencies:\n- imbue:proof-of-work\n- imbue:review-core\n"),
}


def test_codex_alone_flags_a_copy_its_yaml_takes(boost, tapped, repo,
                                                  tmp_path):
    tap = tmp_path / "codex-tap"
    for name, fields in CODEX_LOADS.items():
        (tap / "skills" / name).mkdir(parents=True)
        (tap / "skills" / name / "SKILL.md").write_text(
            "---\nname: %s\n%s---\nbody\n" % (name, fields), encoding="utf-8")
    for argv in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.name=t", "-c", "user.email=t@t", "commit",
                  "-qm", "codex"]):
        subprocess.run(["git", *argv], cwd=tap, check=True,
                       capture_output=True)
    boost("tap", tap)
    boost("config", "set", "agents.gemini.enabled", "false")
    boost("install", "--local", *CODEX_LOADS)
    boost("doctor")
    shutil.copytree(tap / "skills", repo / ".agents" / "skills")
    flat = " ".join(boost("doctor", expect=1).out.split())
    for name in CODEX_LOADS:
        assert ("! project skill %s is in two dirs Codex reads, boost's "
                ".codex/skills/%s and .agents/skills/%s — Codex lists both "
                "copies to the model" % (name, name, name)) in flat
    assert "Gemini CLI reads" not in flat
