# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""One agent host boost may not read is said, and never read as "no hooks".

`bmad doctor`, `bmad startup status` and `hooks list` crashed at exit 70 on a
`~/.gemini` at mode 000 up to Python 3.13, where `Path.exists` raises there.
From 3.14 it answers False, so the host silently read as having no hooks.
Every case runs both ways, whichever Python runs the suite.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from boost_cli.core import claude_settings as cs
from boost_cli.core import hookhost

pytestmark = pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="chmod 000 does not stop root, and Windows ignores the mode")

UNKNOWN_DIR = ("! Gemini CLI's hooks are unknown: ~/.gemini/settings.json "
               "cannot be read (Permission denied) — make it reachable with "
               "`chmod u+wx ~/.gemini`")
UNKNOWN_FILE = ("! Gemini CLI's hooks are unknown: ~/.gemini/settings.json "
                "cannot be read (Permission denied) — make it readable with "
                "`chmod u+r ~/.gemini/settings.json`")


def _flat(text: str) -> str:
    return " ".join(text.split())


@pytest.fixture(params=[False, True], ids=["raises", "answers-false"])
def bmad_on(request, sandbox, boost, monkeypatch):
    """The autopilot on for Claude Code and Gemini CLI; returns the home."""
    (sandbox / ".gemini").mkdir()
    monkeypatch.setattr("shutil.which", lambda cmd: None)
    boost("bmad", "on")
    if request.param:
        for name, probe in (("exists", os.path.exists),
                            ("is_file", os.path.isfile),
                            ("is_dir", os.path.isdir)):
            monkeypatch.setattr(Path, name,
                                lambda self, _probe=probe, **_: _probe(self))
    return sandbox


@pytest.fixture()
def lock():
    made = []

    def make(p):
        made.append((p, p.stat().st_mode & 0o777))
        p.chmod(0)

    yield make
    for p, mode in made:
        p.chmod(mode)


class TestReports:
    def test_doctor_reports_the_rest_and_names_it_once(self, bmad_on, boost,
                                                       lock):
        lock(bmad_on / ".gemini")
        r = boost("bmad", "doctor", expect=1)
        assert _flat(r.err).count(UNKNOWN_DIR) == 1
        assert _flat(r.err).count("cannot be read") == 1
        assert "autopilot=on  7 personas  router=on  briefing=on\n" in r.out
        assert "not counted" not in r.out

    def test_doctor_does_not_count_what_it_cannot_see(self, bmad_on, boost,
                                                      lock):
        lock(bmad_on / ".claude")
        r = boost("bmad", "doctor", expect=1)
        assert ("Claude Code's hooks are unknown: ~/.claude/settings.json"
                in _flat(r.err))
        assert ("autopilot=on  ? personas  router=on (gemini)  "
                "briefing=on (gemini)\n") in r.out
        assert "skills=?  installed=off" in r.out
        assert r.out.count("? = not counted: ~/.claude is not searchable") == 1

    def test_startup_status(self, bmad_on, boost, lock):
        lock(bmad_on / ".gemini")
        r = boost("bmad", "startup", "status", "--scope", "global",
                  expect=1)
        assert UNKNOWN_DIR in _flat(r.err)
        assert "present (claude)" in r.out
        assert "unknown (" not in r.out

    def test_startup_status_does_not_count_skills_it_cannot_see(
            self, bmad_on, boost, lock):
        lock(bmad_on / ".claude")
        r = boost("bmad", "startup", "status", "--scope", "global",
                  expect=1)
        assert "present (gemini)" in r.out
        assert "unknown (~/.claude is not searchable)" in r.out

    def test_hooks_list_json_stays_json(self, bmad_on, boost, lock):
        lock(bmad_on / ".gemini")
        r = boost("hooks", "list", "--json", expect=1)
        assert UNKNOWN_DIR in _flat(r.err)
        data = json.loads(r.out)
        assert {h["host"] for h in data["hooks"]} == {hookhost.CLAUDE}
        assert data["unreadable"] == [
            {"host": "gemini", "scope": "global",
             "path": str(bmad_on / ".gemini" / "settings.json"),
             "error": "Permission denied"}]

    def test_a_file_at_mode_000_promises_no_next_write(self, bmad_on, boost,
                                                       lock):
        lock(bmad_on / ".gemini" / "settings.json")
        r = boost("hooks", "list", expect=1)
        assert "bmad-route" in r.out
        assert UNKNOWN_FILE in _flat(r.err)
        assert "replaces its contents" not in _flat(r.err)

    def test_a_list_that_did_not_ask_for_it_is_whole(self, bmad_on, boost,
                                                     lock):
        lock(bmad_on / ".gemini")
        for args in (("--host", "claude"), ("--scope", "project")):
            r = boost("hooks", "list", "--json", *args)
            assert list(json.loads(r.out)) == ["hooks"]
            assert r.err == ""
        boost("bmad", "startup", "status", "--scope", "project")

    def test_a_list_with_no_rows_still_fails(self, bmad_on, boost, lock):
        lock(bmad_on / ".gemini")
        r = boost("hooks", "list", "--host", "gemini", expect=1)
        assert UNKNOWN_DIR in _flat(r.err)

    def test_skills_alone_out_of_reach_fail_too(self, bmad_on, boost, lock):
        """Every hook file read, and the count still could not be made."""
        skills = bmad_on / ".claude" / "skills"
        skills.mkdir(exist_ok=True)
        lock(skills)
        r = boost("bmad", "doctor", expect=1)
        assert "skills=?" in r.out
        assert "hooks are unknown" not in r.err
        r = boost("bmad", "startup", "status", "--scope", "global", expect=1)
        assert "unknown (~/.claude/skills is not searchable)" in r.out

    def test_a_host_that_is_not_there_is_no_failure(self, bmad_on, boost):
        assert not (bmad_on / ".codex").exists()
        boost("bmad", "doctor")
        boost("bmad", "startup", "status", "--scope", "global")
        assert list(json.loads(boost("hooks", "list", "--json").out)) == [
            "hooks"]

    def test_a_quiet_read_says_nothing(self, bmad_on, lock, capsys):
        lock(bmad_on / ".gemini")
        capsys.readouterr()
        assert cs.load("global", host=hookhost.GEMINI, quiet=True) == {}
        assert capsys.readouterr().err == ""


class TestRemovesRefuse:
    def test_hooks_remove_never_says_not_found(self, bmad_on, boost, lock):
        lock(bmad_on / ".gemini")
        r = boost("hooks", "remove", "-n", "bmad-route", "--host", "gemini",
                  "--scope", "global", expect=1)
        assert ("Error: could not save ~/.gemini/settings.json (Permission "
                "denied): ~/.gemini is not searchable") in _flat(r.err)
        assert "hint: run `chmod u+wx ~/.gemini`, then re-run" in _flat(r.err)
        assert "no boost hook" not in r.out + r.err

    def test_an_event_named_too(self, bmad_on, boost, lock):
        lock(bmad_on / ".gemini" / "settings.json")
        r = boost("hooks", "remove", "BeforeAgent", "-n", "bmad-route",
                  "--host", "gemini", "--scope", "global", expect=1)
        assert ("hint: make it readable with `chmod u+r "
                "~/.gemini/settings.json`, then re-run") in _flat(r.err)

    def test_hooks_add_refuses_and_keeps_the_file(self, bmad_on, boost, lock):
        f = bmad_on / ".gemini" / "settings.json"
        before = f.read_bytes()
        lock(f)
        r = boost("hooks", "add", "AfterTool", "-n", "x", "-c", "true",
                  "--host", "gemini", "--scope", "global", expect=1)
        f.chmod(0o644)
        assert "could not save ~/.gemini/settings.json" in _flat(r.err)
        assert f.read_bytes() == before

    def test_bmad_off_does_not_claim_an_unread_file(self, bmad_on, boost,
                                                    lock):
        """It said "removed 2 hook(s)" and exited 0 with Gemini's in place."""
        f = bmad_on / ".gemini" / "settings.json"
        before = f.read_bytes()
        lock(f)
        r = boost("bmad", "off", expect=1)
        f.chmod(0o644)
        assert "Error: could not remove BMAD's hooks from Gemini CLI" in r.err
        assert f.read_bytes() == before

    def test_a_directory_on_the_name_holds_no_hooks(self, bmad_on, boost):
        f = bmad_on / ".gemini" / "settings.json"
        f.unlink()
        f.mkdir()
        r = boost("bmad", "off")
        assert "BMAD autopilot OFF" in r.out
        assert ("move the directory ~/.gemini/settings.json aside"
                in _flat(r.err))
