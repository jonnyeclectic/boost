# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Functional tests for `boost bmad` — npx/subprocess are stubbed out.

Two surfaces live here. `install`/`init` delegate provisioning to
`npx bmad-method install` and are exercised against a stubbed installer. `on`,
`off` and `route` are the lightweight autopilot: no Node, no network, one
command, global by default — those are tested for real, end to end.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shlex
import sys
import types
from pathlib import Path

import pytest

import boost_cli.commands.bmad as bmad
from boost_cli.core import bmad as core_bmad
from boost_cli.core import claude_settings as cs


def _hook_cmd(scope, event, name, project_dir=None):
    """The command string of one boost-managed hook, marker stripped."""
    rows = cs.list_hooks(scope, project_dir=project_dir)
    match = [r for r in rows if r["event"] == event and r["name"] == name]
    assert match, "no %s hook named %r in %s scope" % (event, name, scope)
    return match[0]["command"]


@pytest.fixture()
def npx(monkeypatch):
    """Stub `npx bmad-method install`: no network, but create realistic skills.

    Returns the list of commands the stub was invoked with, for assertions.
    """
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        directory = Path(cmd[cmd.index("--directory") + 1])
        skills = directory / ".claude" / "skills"
        for name in ("bmad-agent-dev", "bmad-agent-pm", "bmad-help"):
            d = skills / name
            d.mkdir(parents=True, exist_ok=True)
            (d / "SKILL.md").write_text("---\nname: %s\n---\n" % name, encoding="utf-8")
        (directory / "_bmad").mkdir(exist_ok=True)
        (directory / "_bmad-output").mkdir(exist_ok=True)
        return types.SimpleNamespace(
            returncode=0, stdout="BMAD Method v6.10.0 installed", stderr="")

    monkeypatch.setattr(bmad.shutil, "which", lambda _n: "/usr/bin/npx")
    monkeypatch.setattr(bmad.subprocess, "run", fake_run)
    return calls


@pytest.fixture()
def proj(tmp_path, monkeypatch):
    p = tmp_path / "proj"
    p.mkdir()
    monkeypatch.chdir(p)
    return p


class TestInstall:
    def test_project_install_builds_cmd_and_records_state(
            self, boost, sandbox, npx, proj):
        r = boost("bmad", "install")
        assert "installed BMAD" in r.out
        # correct installer invocation
        cmd = npx[0]
        assert cmd[:4] == ["/usr/bin/npx", "--yes", "bmad-method@%s" % core_bmad.BMAD_VERSION,
                           "install"]
        assert "--directory" in cmd and str(proj) in cmd
        assert cmd[cmd.index("--tools") + 1] == "claude-code"
        assert cmd[cmd.index("--modules") + 1] == "bmm"
        # skills materialized + state recorded
        assert (proj / ".claude" / "skills" / "bmad-help").is_dir()
        st = bmad._get_scope_state("project")
        assert st["installed"] is True and st["version"] == "6.10.0"
        assert st["skills"] == 3

    def test_global_install_copies_only_skills(self, boost, sandbox, npx, proj):
        r = boost("bmad", "install", "--scope", "global")
        assert "globally" in r.out
        gskills = sandbox / ".claude" / "skills"
        assert {d.name for d in gskills.glob("bmad-*")} == {
            "bmad-agent-dev", "bmad-agent-pm", "bmad-help"}
        # no stray _bmad in $HOME (staged in temp, discarded)
        assert not (sandbox / "_bmad").exists()
        assert bmad._get_scope_state("global")["installed"] is True

    def test_install_with_startup_flag_enables_hook(
            self, boost, sandbox, npx, proj):
        boost("bmad", "install", "--startup")
        assert cs.has_hook("project", "SessionStart", "bmad", project_dir=proj)

    def test_missing_npx_errors(self, boost, sandbox, monkeypatch, proj):
        monkeypatch.setattr(bmad.shutil, "which", lambda _n: None)
        r = boost("bmad", "install", expect=1)
        assert "npx not found" in r.err


class TestStartupToggle:
    def test_on_off(self, boost, sandbox, proj):
        boost("bmad", "startup", "on")
        assert cs.has_hook("project", "SessionStart", "bmad", project_dir=proj)
        assert bmad._get_scope_state("project")["startup"] is True
        # hook command routes back through boost
        block = cs.load("project", proj)["hooks"]["SessionStart"][0]
        assert "bmad orient --scope project" in block["hooks"][0]["command"]
        assert block["matcher"] == "startup|resume|clear|compact"

        boost("bmad", "startup", "off")
        assert not cs.has_hook("project", "SessionStart", "bmad", project_dir=proj)
        assert bmad._get_scope_state("project")["startup"] is False

    def test_status(self, boost, sandbox, proj):
        r = boost("bmad", "startup", "status")
        assert "BMAD startup" in r.out and "enabled" in r.out

    def test_global_scope(self, boost, sandbox, proj):
        boost("bmad", "startup", "on", "--scope", "global")
        assert cs.has_hook("global", "SessionStart", "bmad")

    def test_bogus_value_errors_instead_of_silently_reading_as_status(
            self, boost, sandbox, proj):
        """Help promises `on | off | status`; anything else must not be a
        silent alias for `status` — that hides a typo as a no-op."""
        r = boost("bmad", "startup", "bogus", expect=1)
        assert "bogus" in r.err

    def test_on_installs_a_hook_that_cannot_report_failure(
            self, boost, sandbox, proj):
        """`bmad on`'s orient hook always carries `|| true`; the same-purpose
        hook installed by `bmad startup on` must too, or a stale/downgraded
        boost on the router path can erase the user's next prompt."""
        boost("bmad", "startup", "on")
        assert _hook_cmd("project", "SessionStart", "bmad",
                         project_dir=proj).endswith("|| true")


class TestOrient:
    def test_prints_only_when_enabled(self, boost, sandbox, proj):
        # off by default -> silent
        r = boost("bmad", "orient", "--scope", "project")
        assert r.out.strip() == ""
        # enabled -> prints the roster and the canonical v6 build skill
        boost("bmad", "startup", "on")
        r = boost("bmad", "orient", "--scope", "project")
        assert "BMAD autopilot active" in r.out
        assert "bmad-dev" in r.out and "Amelia" in r.out
        assert "bmad-build" in r.out
        # the v6 shims this text used to advertise are deprecated upstream
        assert "bmad-quick-dev" not in r.out

    def test_a_broken_state_file_never_breaks_the_session(
            self, boost, sandbox, proj):
        """A SessionStart hook that exits non-zero is a hook error every launch."""
        sp = bmad._state_path()
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text("{{{", encoding="utf-8")
        r = boost("bmad", "orient", "--scope", "global")
        assert r.rc == 0


    @pytest.mark.parametrize("raw", [
        b"[]", b"\xff\xfe", b'{"global": []}', b'{"projects": {"x": 1}}'])
    def test_an_unusable_state_file_reads_as_off_and_status_still_runs(
            self, boost, sandbox, proj, raw):
        # Each of these crashed `bmad status` at exit 70 (setdefault on a
        # list, a UnicodeDecodeError, `.get` on a non-object).
        sp = bmad._state_path()
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_bytes(raw)
        assert bmad._state_read() == {"global": {}, "projects": {}}
        assert bmad._state_load()[1].startswith("%s: " % sp)
        boost("bmad", "status")
        assert sp.read_bytes() == raw

    def test_a_write_over_an_unusable_state_file_quarantines_it(
            self, boost, sandbox, proj, capsys):
        sp = bmad._state_path()
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_bytes(b"[]")
        bmad._set_scope_state("global", installed=True)
        moved = sp.with_name("bmad.json.corrupt")
        assert moved.read_bytes() == b"[]"
        assert bmad._get_scope_state("global") == {"installed": True}
        assert "%s was corrupt and has been moved to %s" % (sp, moved) in (
            capsys.readouterr().err)

    def test_a_write_over_a_good_state_file_keeps_it(self, sandbox, proj):
        bmad._set_scope_state("global", a=1)
        bmad._set_scope_state("global", b=2)
        assert bmad._get_scope_state("global") == {"a": 1, "b": 2}
        assert not bmad._state_path().with_name("bmad.json.corrupt").exists()


class TestDisableEnable:
    def _seed_skills(self, scope_dir):
        skills = scope_dir / ".claude" / "skills"
        for n in ("bmad-help", "bmad-agent-dev"):
            (skills / n).mkdir(parents=True)
        (skills / "other-skill").mkdir(parents=True)

    def test_disable_quarantines_and_enable_restores(
            self, boost, sandbox, proj):
        self._seed_skills(proj)
        boost("bmad", "startup", "on")

        r = boost("bmad", "disable")
        assert "quarantined 2 BMAD skill(s)" in r.out
        skills = proj / ".claude" / "skills"
        assert not list(skills.glob("bmad-*"))       # bmad-* moved out
        assert (skills / "other-skill").exists()      # non-BMAD untouched
        assert not cs.has_hook("project", "SessionStart", "bmad", project_dir=proj)

        r = boost("bmad", "enable")
        assert "restored 2 BMAD skill(s)" in r.out
        assert {d.name for d in skills.glob("bmad-*")} == {
            "bmad-help", "bmad-agent-dev"}

    def test_enable_with_nothing_warns(self, boost, sandbox, proj):
        r = boost("bmad", "enable")
        assert "nothing quarantined" in r.out


class TestUninstall:
    def test_uninstall_also_tears_down_the_autopilot(
            self, boost, sandbox, npx, proj):
        """Otherwise `uninstall` leaves the router banner on every prompt."""
        boost("bmad", "on", "--scope", "project")
        boost("bmad", "install")
        boost("bmad", "uninstall", "--yes")
        assert not cs.has_hook("project", "UserPromptSubmit", "bmad-route",
                               project_dir=proj)
        assert core_bmad.installed_personas(proj / ".claude" / "agents") == []

    def test_removes_skills_and_runtime(self, boost, sandbox, npx, proj):
        boost("bmad", "install", "--startup")
        assert (proj / "_bmad").exists()
        r = boost("bmad", "uninstall", "--yes")
        assert "removed BMAD (project)" in r.out
        assert not list((proj / ".claude" / "skills").glob("bmad-*"))
        assert not (proj / "_bmad").exists()
        assert not (proj / "_bmad-output").exists()
        assert not cs.has_hook("project", "SessionStart", "bmad", project_dir=proj)
        assert bmad._get_scope_state("project") == {}

    def test_the_count_is_what_was_removed_not_what_was_tried(
            self, boost, sandbox):
        # boost's own install of a skill named bmad-notes: a store dir with a
        # symlink in ~/.claude/skills. rmtree refuses the link, the refusal
        # was swallowed, and "removed BMAD (global): 1 item(s)" reported it.
        store = sandbox / ".agents" / "skills" / "bmad-notes"
        store.mkdir(parents=True)
        (store / "SKILL.md").write_text("---\nname: bmad-notes\n---\n",
                                        encoding="utf-8")
        link = sandbox / ".claude" / "skills" / "bmad-notes"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(store)
        before = _disk(sandbox)
        r = boost("bmad", "uninstall", "--scope", "global", "-y")
        flat = " ".join(r.out.split())
        assert "removed BMAD" not in flat
        assert "nothing of BMAD's to remove (global)" in flat
        assert ("kept ~/.claude/skills/bmad-notes — not a BMAD install (a "
                "symlink); `boost uninstall bmad-notes` removes one boost "
                "installed") in flat
        assert link.is_symlink() and (store / "SKILL.md").is_file()
        # Nor does a no-op leave BMAD state behind where there was none.
        assert _disk(sandbox) == before
        assert not bmad._state_path().exists()

    def test_the_prompt_names_what_it_deletes(self, boost, sandbox,
                                              monkeypatch):
        skills = sandbox / ".claude" / "skills"
        for name in ("bmad-a", "bmad-b"):
            (skills / name).mkdir(parents=True)
        asked = []
        monkeypatch.setattr(bmad.out, "confirm",
                            lambda q, **kw: asked.append(q) or False)
        r = boost("bmad", "uninstall", "--scope", "global", expect=1)
        assert asked == ["Remove BMAD (global)? deletes "
                         "~/.claude/skills/bmad-a, ~/.claude/skills/bmad-b"]
        assert "aborted" in r.out
        assert (skills / "bmad-a").is_dir()
        r = boost("bmad", "uninstall", "--scope", "global", "-y")
        assert "removed BMAD (global): 2 item(s)" in r.out
        assert not list(skills.glob("bmad-*"))
        assert not bmad._state_path().exists()
        asked.clear()
        boost("bmad", "uninstall", "--scope", "global", expect=1)
        assert asked == ["Remove BMAD (global)? no bmad-* skills to delete"]

    def test_a_symlinked_runtime_dir_is_kept_and_named(
            self, boost, sandbox, proj, tmp_path, monkeypatch):
        elsewhere = tmp_path / "shared-bmad"
        elsewhere.mkdir()
        (proj / "_bmad").symlink_to(elsewhere)
        (proj / "_bmad-output").mkdir()
        asked = []
        monkeypatch.setattr(bmad.out, "confirm",
                            lambda q, **kw: asked.append(q) or True)
        r = boost("bmad", "uninstall")
        # The confirm lists only what the run deletes.
        assert asked == ["Remove BMAD (project)? deletes %s"
                         % bmad.paths.tilde(proj / "_bmad-output")]
        flat = " ".join(r.out.split())
        assert "removed BMAD (project): 1 item(s)" in flat
        assert ("kept %s — a symlink, and uninstall never deletes through "
                "one" % bmad.paths.tilde(proj / "_bmad")) in flat
        # Not a skill: the `boost uninstall <name>` hint would not run.
        assert "boost uninstall _bmad" not in flat
        assert (proj / "_bmad").is_symlink() and elsewhere.is_dir()
        assert not (proj / "_bmad-output").exists()

    def test_state_that_existed_is_cleared(self, boost, sandbox):
        bmad._set_scope_state("global", installed=True)
        r = boost("bmad", "uninstall", "--scope", "global", "-y")
        assert "nothing of BMAD's to remove (global)" in r.out
        assert bmad._get_scope_state("global") == {}
        assert json.loads(bmad._state_path().read_text(
            encoding="utf-8"))["global"] == {}


class TestUninstallAfterDisable:
    """`disable` sets skills aside; `uninstall` deletes those copies too."""

    def _disabled(self, boost, sandbox):
        skills = sandbox / ".claude" / "skills"
        (skills / "bmad-build").mkdir(parents=True)
        (skills / "bmad-build" / "SKILL.md").write_text("hi", encoding="utf-8")
        return skills, bmad._quarantine_dir("global")

    def test_the_quarantined_skills_are_named_and_deleted(
            self, boost, sandbox, monkeypatch):
        skills, qdir = self._disabled(boost, sandbox)
        boost("bmad", "disable", "--scope", "global")
        asked = []
        monkeypatch.setattr(bmad.out, "confirm",
                            lambda q, **kw: asked.append(q) or False)
        boost("bmad", "uninstall", "--scope", "global", expect=1)
        assert asked == ["Remove BMAD (global)? deletes %s"
                         % bmad.paths.tilde(qdir / "bmad-build")]
        assert (qdir / "bmad-build" / "SKILL.md").is_file()
        r = boost("bmad", "uninstall", "--scope", "global", "-y")
        assert "removed BMAD (global): 1 item(s)" in r.out
        assert not (qdir / "bmad-build").exists()
        r = boost("bmad", "enable", "--scope", "global")
        assert "nothing quarantined for global scope" in r.out + r.err
        assert not list(skills.glob("bmad-*"))

    def test_the_other_scopes_quarantine_is_left_alone(
            self, boost, sandbox, proj):
        _skills, qdir = self._disabled(boost, sandbox)
        boost("bmad", "disable", "--scope", "global")
        boost("bmad", "uninstall", "--scope", "project", "-y")
        assert (qdir / "bmad-build" / "SKILL.md").is_file()

    def test_a_quarantined_file_is_kept_and_named(self, boost, sandbox):
        skills, qdir = self._disabled(boost, sandbox)
        (skills / "bmad-notes.txt").write_text("mine", encoding="utf-8")
        boost("bmad", "disable", "--scope", "global")
        r = boost("bmad", "uninstall", "--scope", "global", "-y")
        flat = " ".join(r.out.split())
        assert "removed BMAD (global): 1 item(s)" in flat
        assert ("kept %s — not a BMAD install (a file); `boost bmad enable "
                "--scope global` puts it back"
                % bmad.paths.tilde(qdir / "bmad-notes.txt")) in flat
        assert "boost uninstall bmad-notes.txt" not in flat
        # The command it names does what it says.
        boost("bmad", "enable", "--scope", "global")
        assert (skills / "bmad-notes.txt").read_text(encoding="utf-8") == "mine"

    def test_a_quarantined_symlink_is_kept_and_named(self, boost, sandbox,
                                                     tmp_path):
        real = tmp_path / "real-skill"
        real.mkdir()
        link = sandbox / ".claude" / "skills" / "bmad-linked"
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(real)
        qdir = bmad._quarantine_dir("global")
        boost("bmad", "disable", "--scope", "global")
        r = boost("bmad", "uninstall", "--scope", "global", "-y")
        flat = " ".join(r.out.split())
        assert "nothing of BMAD's to remove (global)" in flat
        assert "kept %s — not a BMAD install (a symlink)" % bmad.paths.tilde(
            qdir / "bmad-linked") in flat
        assert real.is_dir() and (qdir / "bmad-linked").is_symlink()

    @pytest.mark.parametrize("disabled", [True, False])
    def test_a_directory_it_cannot_delete_is_named(
            self, boost, sandbox, monkeypatch, disabled):
        """`enable` would bring it back, so silence reads as a clean removal."""
        skills, qdir = self._disabled(boost, sandbox)
        if disabled:
            boost("bmad", "disable", "--scope", "global")
        stuck = (qdir if disabled else skills) / "bmad-build"
        # Stands in for a tree holding a file boost may not delete.
        monkeypatch.setattr("shutil.rmtree", lambda *a, **kw: None)
        r = boost("bmad", "uninstall", "--scope", "global", "-y")
        flat = " ".join(r.out.split())
        assert ("could not delete %s — fix its permissions, then run `boost "
                "bmad uninstall --scope global` again"
                % bmad.paths.tilde(stuck)) in flat
        assert "nothing of BMAD's to remove" not in flat
        assert "removed BMAD" not in flat
        assert stuck.is_dir()

    def test_a_clean_uninstall_names_nothing_as_stuck(self, boost, sandbox):
        self._disabled(boost, sandbox)
        r = boost("bmad", "uninstall", "--scope", "global", "-y")
        assert "could not delete" not in r.out


def _disk(home):
    """Every file and link under ``home``, with its bytes or link target.

    The diagnostic log is left out — every run appends to it.
    """
    from boost_cli.core import paths
    logs = str(paths.logs_dir())
    seen = {}
    for p in sorted(Path(home).rglob("*")):
        if str(p).startswith(logs):
            continue
        rel = p.relative_to(home).as_posix()
        if p.is_symlink():
            seen[rel] = ("link", str(p.readlink()))
        elif p.is_file():
            seen[rel] = ("file", p.read_bytes())
    return seen


def _repo(root, body=None):
    """A project with its own ``.git`` and, given ``body``, one BMAD skill."""
    (root / ".git").mkdir(parents=True)
    if body is not None:
        _skill(root / ".claude" / "skills", body)
    return root.resolve()


def _skill(folder, body, name="bmad-help"):
    (folder / name).mkdir(parents=True)
    (folder / name / "SKILL.md").write_text(body, encoding="utf-8")


def _body(folder, name="bmad-help"):
    f = folder / name / "SKILL.md"
    return f.read_text(encoding="utf-8") if f.is_file() else None


class TestEachProjectHasItsOwnQuarantine:
    """/x/foo/bar and /x/foo__bar used to share one folder."""

    @pytest.fixture()
    def pair(self, boost, sandbox, tmp_path, monkeypatch):
        a = _repo(tmp_path / "foo" / "bar", "A")
        b = _repo(tmp_path / "foo__bar", "B")
        for root in (a, b):
            monkeypatch.chdir(root)
            boost("bmad", "disable")
        return a, b

    def test_enable_restores_each_projects_own_skills(self, boost, pair,
                                                      monkeypatch):
        for root, body in zip(pair, "AB", strict=True):
            monkeypatch.chdir(root)
            assert "restored 1 BMAD skill(s)" in boost("bmad", "enable").out
            assert _body(root / ".claude" / "skills") == body

    def test_uninstall_leaves_the_other_projects_skills(self, boost, pair,
                                                        monkeypatch):
        a, b = pair
        monkeypatch.chdir(a)
        assert "1 item(s)" in boost("bmad", "uninstall", "-y").out
        monkeypatch.chdir(b)
        boost("bmad", "enable")
        assert _body(b / ".claude" / "skills") == "B"

    @pytest.mark.parametrize("path, readable", [
        ("/x/my app", "my-app"),
        ("/x/global", "global"),
        ("/", "project"),
        ("/x/\u00e9", "project"),
        ("C:\\x\\foo", "foo"),
        ("C:\\", "C"),
        ("/x/" + "a" * 250, "a" * 40),
    ])
    def test_the_name_is_readable_then_a_hash(self, path, readable):
        name = bmad._quarantine_name(path)
        digest = hashlib.sha256(
            os.path.normcase(path).encode("utf-8")).hexdigest()[:16]
        assert name == "%s-%s" % (readable, digest)

    def test_an_undecodable_path_still_gets_a_name(self):
        assert bmad._quarantine_name("/x/\udcff").startswith("project-")

    def test_global_keeps_its_folder(self, sandbox):
        assert bmad._quarantine_dir("global") == (
            bmad.paths.state_dir() / "bmad-quarantine" / "global")


@pytest.mark.skipif(sys.platform == "win32",
                    reason="the old name doubles a temp path past MAX_PATH")
class TestSkillsAnOlderBoostSetAside:
    """The old folder is used only when bmad.json says whose it is."""

    def _old_disable(self, root, body, cwd=None):
        """What `bmad disable` left behind before folders had a hash."""
        folder = bmad._legacy_dir(str(cwd or root))
        _skill(folder, body)
        self._record(root)
        return folder

    def _record(self, root):
        d = bmad._state_read()
        d["projects"][str(root)] = {"startup": False, "disabled": True}
        bmad._state_write(d)

    def _state(self, root):
        return bmad._state_read()["projects"].get(str(root))

    @pytest.fixture()
    def a(self, sandbox, tmp_path, monkeypatch):
        root = _repo(tmp_path / "foo" / "bar")
        monkeypatch.chdir(root)
        return root

    def test_the_old_name_is_the_one_older_boosts_wrote(self, sandbox):
        assert bmad._legacy_dir("/x/_foo/bar_") == (
            bmad.paths.state_dir() / "bmad-quarantine" / "x___foo__bar")
        assert bmad._legacy_dir("/").name == "root"

    def test_enable_restores_them(self, boost, a):
        folder = self._old_disable(a, "A")
        r = boost("bmad", "enable")
        assert "restored 1 BMAD skill(s) (project)" in r.out
        assert "left" not in r.out + r.err
        assert _body(a / ".claude" / "skills") == "A"
        assert _body(folder) is None
        assert self._state(a)["disabled"] is False

    def test_uninstall_names_and_deletes_them(self, boost, a, monkeypatch):
        folder = self._old_disable(a, "A")
        asked = []
        monkeypatch.setattr(bmad.out, "confirm",
                            lambda q, **kw: asked.append(q) or False)
        boost("bmad", "uninstall", expect=1)
        assert asked == ["Remove BMAD (project)? deletes %s"
                         % bmad.paths.tilde(folder / "bmad-help")]
        assert _body(folder) == "A"
        assert "1 item(s)" in boost("bmad", "uninstall", "-y").out
        assert _body(folder) is None
        assert self._state(a) is None

    def _left_alone(self, boost, action, folder, root):
        r = boost("bmad", *action)
        said = r.out + r.err
        assert "left %s alone" % bmad.paths.tilde(folder) in said
        assert ("move its bmad-* entries to %s" % bmad.paths.tilde(
            root / ".claude" / "skills")) in said
        assert bmad.paths.tilde(folder / "bmad-help") not in said
        assert _body(folder) == "A"
        assert not (root / ".claude" / "skills" / "bmad-help").exists()

    @pytest.mark.parametrize("action", [("enable",), ("uninstall", "-y")])
    def test_a_project_never_disabled_leaves_them(
            self, boost, a, tmp_path, monkeypatch, action):
        folder = self._old_disable(a, "A")
        b = _repo(tmp_path / "foo__bar")
        monkeypatch.chdir(b)
        self._left_alone(boost, action, folder, b)
        # The owner still gets them back.
        monkeypatch.chdir(a)
        boost("bmad", "enable")
        assert _body(a / ".claude" / "skills") == "A"

    @pytest.mark.parametrize("action", [("enable",), ("uninstall", "-y")])
    def test_two_claimants_leave_them_and_neither_wins_by_default(
            self, boost, a, tmp_path, monkeypatch, action):
        folder = self._old_disable(a, "A")
        b = _repo(tmp_path / "foo__bar")
        self._record(b)
        monkeypatch.chdir(b)
        self._left_alone(boost, action, folder, b)
        assert self._state(b)["disabled"] is True
        # b's claim outlives its command, so a does not own them now either.
        monkeypatch.chdir(a)
        self._left_alone(boost, action, folder, a)

    def test_a_rival_may_have_disabled_from_a_subdirectory(
            self, boost, a, tmp_path, monkeypatch):
        outer = _repo(tmp_path / "foo__bar")
        folder = self._old_disable(outer, "A", cwd=outer / "sub")
        c = _repo(tmp_path / "foo" / "bar__sub")
        self._record(c)
        monkeypatch.chdir(c)
        self._left_alone(boost, ("enable",), folder, c)

    def test_an_enclosing_or_unrelated_repo_is_no_rival(
            self, boost, a, tmp_path):
        self._old_disable(a, "A")
        self._record(tmp_path.resolve())
        self._record(tmp_path.resolve() / "foo" / "ba")
        boost("bmad", "enable")
        assert _body(a / ".claude" / "skills") == "A"

    def test_a_project_disabled_since_is_neither_owner_nor_rival(
            self, boost, a, tmp_path, monkeypatch):
        folder = self._old_disable(a, "A")
        b = _repo(tmp_path / "foo__bar", "B")
        monkeypatch.chdir(b)
        boost("bmad", "disable")
        r = boost("bmad", "enable")
        assert "left %s alone" % bmad.paths.tilde(folder) in r.out + r.err
        assert _body(b / ".claude" / "skills") == "B"
        boost("bmad", "disable")
        monkeypatch.chdir(a)
        boost("bmad", "enable")
        assert _body(a / ".claude" / "skills") == "A"

    def test_disabling_again_keeps_the_claim_and_both_copies(self, boost, a):
        folder = self._old_disable(a, "old")
        _skill(folder, "only old", name="bmad-pm")
        _skill(folder, "same", name="bmad-qa")
        _skill(a / ".claude" / "skills", "new")
        _skill(a / ".claude" / "skills", "same", name="bmad-qa")
        r = boost("bmad", "disable")
        assert "kept %s — an earlier copy of bmad-help" % bmad.paths.tilde(
            folder / "bmad-help") in r.out
        assert r.out.count("kept") == 1
        for _ in range(2):          # a second enable must not undo the first
            r = boost("bmad", "enable")
            assert "kept %s — %s already exists" % (
                bmad.paths.tilde(folder / "bmad-help"),
                bmad.paths.tilde(a / ".claude" / "skills" / "bmad-help")) in (
                    r.out + r.err)
            assert _body(a / ".claude" / "skills") == "new"
            assert _body(a / ".claude" / "skills", "bmad-pm") == "only old"
            assert _body(folder) == "old"
        assert self._state(a)["disabled"] is True

    def test_uninstall_keeps_a_file_that_enable_still_puts_back(
            self, boost, a):
        folder = self._old_disable(a, "A")
        (folder / "bmad-notes.txt").write_text("mine", encoding="utf-8")
        flat = " ".join(boost("bmad", "uninstall", "-y").out.split())
        assert "kept %s — not a BMAD install" % bmad.paths.tilde(
            folder / "bmad-notes.txt") in flat
        assert self._state(a) == {"disabled": True}
        boost("bmad", "enable")
        assert (a / ".claude" / "skills" / "bmad-notes.txt").read_text(
            encoding="utf-8") == "mine"

    @pytest.mark.parametrize("action", [("enable",), ("uninstall", "-y")])
    @pytest.mark.parametrize("was, tried", [("sub", "."), (".", "sub")])
    def test_the_wrong_directory_first_does_not_lose_them(
            self, boost, a, monkeypatch, action, was, tried):
        (a / "sub").mkdir()
        self._old_disable(a, "A", cwd=(a / was).resolve())
        monkeypatch.chdir(a / tried)
        boost("bmad", *action)
        monkeypatch.chdir(a / was)
        boost("bmad", "enable")
        assert _body(a / was / ".claude" / "skills") == "A"

    @pytest.mark.parametrize("action", [("enable",), ("uninstall", "-y")])
    def test_every_directory_of_a_project_gets_its_own_back(
            self, boost, a, tmp_path, monkeypatch, action):
        (a / "sub").mkdir()
        self._old_disable(a, "A")
        folder = self._old_disable(a, "S", cwd=a / "sub")
        rival = _repo(tmp_path / "foo" / "bar__sub")
        self._record(rival)
        boost("bmad", *action)
        # Done at the root, the project still owns what sub set aside.
        assert self._state(a)["disabled"] is True
        monkeypatch.chdir(rival)
        boost("bmad", "enable")
        assert _body(folder) == "S"
        assert _body(rival / ".claude" / "skills") is None
        d = bmad._state_read()
        del d["projects"][str(rival)]
        bmad._state_write(d)
        monkeypatch.chdir(a / "sub")
        boost("bmad", "enable")
        assert _body(a / "sub" / ".claude" / "skills") == "S"
        assert self._state(a)["disabled"] is False

    @pytest.mark.parametrize("action", [("enable",), ("uninstall", "-y")])
    def test_a_record_under_the_subdirectory_itself_counts(
            self, boost, a, monkeypatch, action):
        # Before state moved to the repo root it was kept under the cwd.
        sub = a / "sub"
        sub.mkdir()
        folder = bmad._legacy_dir(str(sub))
        _skill(folder, "S")
        self._record(sub)
        monkeypatch.chdir(sub)
        r = boost("bmad", *action)
        assert "left" not in r.out + r.err
        assert _body(folder) is None
        assert _body(sub / ".claude" / "skills") == (
            "S" if action == ("enable",) else None)
        assert self._state(sub) == {"startup": False, "disabled": False}

    def test_a_record_under_the_subdirectory_outlives_a_kept_copy(
            self, boost, a, monkeypatch):
        sub = a / "sub"
        _skill(sub / ".claude" / "skills", "new")
        _skill(bmad._legacy_dir(str(sub)), "old")
        self._record(sub)
        monkeypatch.chdir(sub)
        r = boost("bmad", "enable")
        assert "kept %s" % bmad.paths.tilde(
            bmad._legacy_dir(str(sub)) / "bmad-help") in r.out + r.err
        assert _body(sub / ".claude" / "skills") == "new"
        assert self._state(sub)["disabled"] is True

    def test_the_global_folder_is_never_a_projects(self, boost, a, sandbox,
                                                   monkeypatch):
        _skill(bmad._quarantine_dir("global"), "G")
        self._record(a)
        monkeypatch.setattr(bmad, "_legacy_slug", lambda p: "global")
        folder = bmad._quarantine_dir("global")
        assert bmad._legacy_quarantine("project") == (folder, False)
        assert bmad._legacy_quarantine("global") == (None, False)

    def test_an_old_name_too_long_for_a_filesystem_is_no_error(
            self, boost, sandbox, tmp_path, monkeypatch):
        root = tmp_path / ("a" * 120) / ("b" * 120)
        _repo(root, "A")
        monkeypatch.chdir(root)
        boost("bmad", "disable")
        boost("bmad", "enable")
        assert _body(root / ".claude" / "skills") == "A"


class TestBothCopiesAreKept:
    """`enable` and `disable` never replace a copy that differs."""

    @pytest.fixture()
    def q(self, sandbox, tmp_path, monkeypatch):
        root = _repo(tmp_path / "proj", "v1")
        monkeypatch.chdir(root)
        self.live = root / ".claude" / "skills"
        return bmad._quarantine_dir("project")

    def _kept(self, path):
        return "kept %s — %s already exists" % (
            bmad.paths.tilde(path), bmad.paths.tilde(self.live / path.name))

    def test_enable_leaves_a_reinstalled_skill_in_use(self, boost, q):
        _skill(self.live, "only", name="bmad-pm")
        boost("bmad", "disable")
        _skill(self.live, "v2")
        r = boost("bmad", "enable")
        assert self._kept(q / "bmad-help") in r.out
        assert "restored 1 BMAD skill(s) (project)" in r.out
        assert _body(self.live) == "v2"
        assert _body(self.live, "bmad-pm") == "only"
        assert _body(q) == "v1"
        r = boost("bmad", "enable")
        assert self._kept(q / "bmad-help") in r.out
        assert "restored" not in r.out
        assert "nothing quarantined" not in r.out
        assert (_body(self.live), _body(q)) == ("v2", "v1")
        assert not bmad._legacy_disabled(bmad._get_scope_state("project"))

    def test_disable_again_keeps_every_earlier_copy(self, boost, q):
        assert "kept" not in boost("bmad", "disable").out
        for n in (1, 2):
            _skill(self.live, "v%d" % (n + 1))
            r = boost("bmad", "disable")
            assert "quarantined 1 BMAD skill(s) (project)" in r.out
            assert "kept %s — an earlier copy of bmad-help" % bmad.paths.tilde(
                q / "older" / str(n) / "bmad-help") in r.out
        older = [q / "older" / "2", q / "older" / "1"]
        assert [_body(q), *map(_body, older)] == ["v3", "v2", "v1"]
        assert not self.live.joinpath("bmad-help").exists()
        r = boost("bmad", "enable")
        assert "restored 1 BMAD skill(s) (project)" in r.out
        for d in older:
            assert self._kept(d / "bmad-help") in r.out
        assert [_body(self.live), *map(_body, older)] == ["v3", "v2", "v1"]
        # With nothing in use, the next enable takes the newest one left.
        bmad.util.remove_path(self.live / "bmad-help")
        boost("bmad", "enable")
        assert _body(self.live) == "v2"
        assert not older[0].exists()
        assert _body(older[1]) == "v1"

    def test_an_identical_copy_is_neither_duplicated_nor_named(self, boost, q):
        boost("bmad", "disable")
        _skill(self.live, "v1")
        r = boost("bmad", "disable")
        assert "kept" not in r.out
        assert [d.name for d in q.iterdir()] == ["bmad-help"]
        _skill(self.live, "v1")
        r = boost("bmad", "enable")
        assert "kept" not in r.out
        assert "restored 1 BMAD skill(s) (project)" in r.out
        assert _body(self.live) == "v1"
        assert list(q.iterdir()) == []

    def test_an_older_copy_identical_to_the_one_in_use_counts_once(
            self, boost, q):
        boost("bmad", "disable")
        _skill(q / "older" / "1", "v1")
        r = boost("bmad", "enable")
        assert "restored 1 BMAD skill(s) (project)" in r.out
        assert "kept" not in r.out
        assert list(q.iterdir()) == []

    def test_uninstall_names_and_deletes_every_copy(self, boost, q,
                                                    monkeypatch):
        boost("bmad", "disable")
        _skill(self.live, "v2")
        boost("bmad", "disable")
        _skill(self.live, "v3")
        asked = []
        monkeypatch.setattr(bmad.out, "confirm",
                            lambda text, **kw: asked.append(text) or False)
        boost("bmad", "uninstall", expect=1)
        assert asked == ["Remove BMAD (project)? deletes " + ", ".join(
            bmad.paths.tilde(d / "bmad-help")
            for d in (self.live, q, q / "older" / "1"))]
        r = boost("bmad", "uninstall", "-y")
        assert "removed BMAD (project): 3 item(s)" in r.out
        assert list(q.iterdir()) == []
        assert "nothing quarantined" in boost("bmad", "enable").out

    def test_uninstall_says_which_kept_file_enable_puts_back(self, boost, q):
        for body in ("old", "new"):
            self.live.joinpath("bmad-notes.txt").write_text(
                body, encoding="utf-8")
            boost("bmad", "disable")
        flat = " ".join(boost("bmad", "uninstall", "-y").out.split())
        assert ("kept %s — not a BMAD install (a file); `boost bmad enable "
                "--scope project` puts it back"
                % bmad.paths.tilde(q / "bmad-notes.txt")) in flat
        assert ("kept %s — not a BMAD install (a file); delete it yourself "
                "if you do not want it" % bmad.paths.tilde(
                    q / "older" / "1" / "bmad-notes.txt")) in flat

    def test_status_counts_the_copies_enable_would_leave(self, boost, q):
        status = (("bmad", "status"), ("bmad", "startup", "status"))
        boost("bmad", "disable")
        for argv in status:
            assert "set aside" not in boost(*argv).out
        _skill(self.live, "v2")
        for argv in status:
            assert re.search(r"set aside +1 older copy in %s$" % re.escape(
                bmad.paths.tilde(q)), boost(*argv).out, re.M)
        boost("bmad", "disable")
        _skill(self.live, "v3")
        for argv in status:
            assert re.search(r"set aside +2 older copies in %s$" % re.escape(
                bmad.paths.tilde(q)), boost(*argv).out, re.M)

    def test_status_leaves_out_an_identical_copy(self, boost, q):
        boost("bmad", "disable")
        _skill(self.live, "v1")
        assert "set aside" not in boost("bmad", "status").out

    def test_a_symlink_in_use_is_still_replaced(self, boost, q, tmp_path):
        boost("bmad", "disable")
        real = tmp_path / "elsewhere"
        real.mkdir()
        self.live.joinpath("bmad-help").symlink_to(real)
        assert "set aside" not in boost("bmad", "status").out
        r = boost("bmad", "enable")
        assert "kept" not in r.out
        assert not self.live.joinpath("bmad-help").is_symlink()
        assert _body(self.live) == "v1"
        assert real.is_dir()

    def test_an_older_copy_never_replaces_a_restored_symlink(
            self, boost, q, tmp_path):
        boost("bmad", "disable")
        real = tmp_path / "elsewhere"
        real.mkdir()
        self.live.joinpath("bmad-help").symlink_to(real)
        boost("bmad", "disable")
        for _ in range(2):
            r = boost("bmad", "enable")
            assert self._kept(q / "older" / "1" / "bmad-help") in r.out
            assert self.live.joinpath("bmad-help").is_symlink()
        assert _body(q / "older" / "1") == "v1"

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="the old name doubles a temp path past MAX_PATH")
    def test_an_old_style_folder_is_counted_and_identical_copies_go(
            self, boost, q):
        folder = bmad._legacy_dir(str(Path.cwd().resolve()))
        _skill(folder, "v1")
        _skill(folder, "old", name="bmad-pm")
        _skill(self.live, "new", name="bmad-pm")
        d = bmad._state_read()
        d["projects"][bmad._proj_key()] = {"disabled": True}
        bmad._state_write(d)
        assert "1 older copy in %s" % bmad.paths.tilde(folder) in boost(
            "bmad", "status").out
        r = boost("bmad", "enable")
        assert "restored 1 BMAD skill(s) (project)" in r.out
        assert r.out.count("kept") == 1
        assert self._kept(folder / "bmad-pm") in r.out
        assert _body(folder) is None
        assert _body(folder, "bmad-pm") == "old"


class TestInit:
    def test_init_provisions_runtime(self, boost, sandbox, npx, proj):
        r = boost("bmad", "init")
        assert "BMAD runtime ready" in r.out
        assert (proj / "_bmad").exists()
        assert bmad._get_scope_state("project")["installed"] is True


class TestInstallerFailures:
    def test_nonzero_exit_errors(self, boost, sandbox, monkeypatch, proj):
        import types as _t
        monkeypatch.setattr(bmad.shutil, "which", lambda _n: "/usr/bin/npx")
        monkeypatch.setattr(bmad.subprocess, "run", lambda *a, **k:
                            _t.SimpleNamespace(returncode=1, stdout="", stderr="boom"))
        r = boost("bmad", "install", expect=1)
        assert "bmad install failed" in r.err and "boom" in r.err

    def test_oserror_is_wrapped(self, boost, sandbox, monkeypatch, proj):
        def boom(*a, **k):
            raise OSError("no exec")
        monkeypatch.setattr(bmad.shutil, "which", lambda _n: "/usr/bin/npx")
        monkeypatch.setattr(bmad.subprocess, "run", boom)
        r = boost("bmad", "install", expect=1)
        assert "bmad install failed" in r.err


class TestInstallerFailureHint:
    """The "run it yourself" command pastes as one command that does the job."""

    @staticmethod
    def _failing_npx(monkeypatch):
        calls = []

        def fail(cmd, **kw):
            calls.append(cmd)
            return types.SimpleNamespace(returncode=1, stdout="",
                                         stderr="npm ERR! network")
        monkeypatch.setattr(bmad.shutil, "which", lambda _n: "/usr/bin/npx")
        monkeypatch.setattr(bmad.subprocess, "run", fail)
        monkeypatch.setattr(bmad, "_whoami", lambda: "o'b")
        return calls

    @staticmethod
    def _hint(err: str) -> str:
        flat = " ".join(err.split())
        return flat.split("hint: ", 1)[1]

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell quoting")
    def test_a_project_dir_with_a_space_stays_one_argument(
            self, boost, sandbox, monkeypatch, tmp_path):
        p = tmp_path / "my proj"
        p.mkdir()
        monkeypatch.chdir(p)
        self._failing_npx(monkeypatch)
        r = boost("bmad", "install", expect=1)
        assert "bmad install failed: npm ERR! network" in r.err
        hint = self._hint(r.err)
        want = ["npx", "--yes", "bmad-method@%s" % core_bmad.BMAD_VERSION,
                "install", "--yes", "--directory", str(p),
                "--tools", "claude-code", "--modules", "bmm",
                "--user-name", "o'b"]
        assert hint == "run it yourself: `%s`" % shlex.join(want)
        assert shlex.split(hint.split("`")[1]) == want
        # One span, never folded: the quoted directory stays on one line.
        assert shlex.quote(str(p)) in r.err

    def test_a_global_failure_does_not_name_the_deleted_stage(
            self, boost, sandbox, monkeypatch, proj):
        calls = self._failing_npx(monkeypatch)
        r = boost("bmad", "install", "--scope", "global", expect=1)
        stage = calls[0][calls[0].index("--directory") + 1]
        assert not Path(stage).exists()
        hint = self._hint(r.err)
        assert hint == ("once npx works, re-run "
                        "`boost bmad install --scope global`")
        assert stage not in r.err

    def test_a_global_failure_keeps_the_modules_asked_for(
            self, boost, sandbox, monkeypatch, proj):
        self._failing_npx(monkeypatch)
        r = boost("bmad", "install", "--scope", "global",
                  "--modules", "bmm,cis", expect=1)
        assert self._hint(r.err) == (
            "once npx works, re-run "
            "`boost bmad install --scope global --modules bmm,cis`")

    def test_a_global_oserror_gets_the_same_hint(
            self, boost, sandbox, monkeypatch, proj):
        def boom(*a, **k):
            raise OSError("no exec")
        monkeypatch.setattr(bmad.shutil, "which", lambda _n: "/usr/bin/npx")
        monkeypatch.setattr(bmad.subprocess, "run", boom)
        r = boost("bmad", "install", "--scope", "global", expect=1)
        assert "bmad install failed: no exec" in r.err
        assert self._hint(r.err) == ("once npx works, re-run "
                                     "`boost bmad install --scope global`")


class TestUninstallGlobalAndAbort:
    def test_global_uninstall_clears_state(self, boost, sandbox, npx, proj):
        boost("bmad", "install", "--scope", "global")
        assert list((sandbox / ".claude" / "skills").glob("bmad-*"))
        boost("bmad", "uninstall", "--scope", "global", "--yes")
        assert not list((sandbox / ".claude" / "skills").glob("bmad-*"))
        assert bmad._get_scope_state("global") == {}

    def test_uninstall_aborts_without_confirmation(
            self, boost, sandbox, monkeypatch, proj):
        (proj / ".claude" / "skills" / "bmad-help").mkdir(parents=True)
        monkeypatch.delenv("BOOST_ASSUME_YES", raising=False)  # stdin not a tty -> No
        r = boost("bmad", "uninstall", expect=1)
        assert "aborted" in r.out
        assert (proj / ".claude" / "skills" / "bmad-help").exists()


class TestResilience:
    def test_global_reinstall_overwrites(self, boost, sandbox, npx, proj):
        boost("bmad", "install", "--scope", "global")
        boost("bmad", "install", "--scope", "global")  # second pass overwrites
        assert {d.name for d in (sandbox / ".claude" / "skills").glob("bmad-*")} == {
            "bmad-agent-dev", "bmad-agent-pm", "bmad-help"}


def _installer(monkeypatch, *skills, version="6.12.0"):
    """Stub `npx bmad-method install` to stage exactly ``skills``."""
    def fake_run(cmd, **kw):
        directory = Path(cmd[cmd.index("--directory") + 1])
        for name in skills:
            d = directory / ".claude" / "skills" / name
            d.mkdir(parents=True, exist_ok=True)
            (d / "SKILL.md").write_text("---\nname: %s\n---\n" % name,
                                        encoding="utf-8")
        return types.SimpleNamespace(
            returncode=0, stdout="BMAD Method v%s installed" % version, stderr="")

    monkeypatch.setattr(bmad.shutil, "which", lambda _n: "/usr/bin/npx")
    monkeypatch.setattr(bmad.subprocess, "run", fake_run)


class TestGlobalInstallTracksWhatItShipped:
    """A global install records what it copied, and retires only that."""

    def _skills(self, sandbox):
        return {d.name for d in (sandbox / ".claude" / "skills").glob("bmad-*")}

    def test_records_the_version_and_the_skill_list(
            self, boost, sandbox, monkeypatch, proj):
        _installer(monkeypatch, "bmad-help", "bmad-prd")
        r = boost("bmad", "install", "--scope", "global")
        st = bmad._get_scope_state("global")
        assert st["version"] == "6.12.0"
        assert st["skill_list"] == ["bmad-help", "bmad-prd"]
        assert st["skills"] == 2
        assert "(v6.12.0)" in r.out

    def test_a_skill_the_new_release_dropped_is_removed(
            self, boost, sandbox, monkeypatch, proj):
        _installer(monkeypatch, "bmad-help", "bmad-document-project")
        boost("bmad", "install", "--scope", "global")
        _installer(monkeypatch, "bmad-help", "bmad-project-context")
        r = boost("bmad", "install", "--scope", "global")
        assert self._skills(sandbox) == {"bmad-help", "bmad-project-context"}
        assert "no longer installs: bmad-document-project" in r.out

    def test_a_bmad_dir_it_never_recorded_is_left_alone(
            self, boost, sandbox, monkeypatch, proj):
        mine = sandbox / ".claude" / "skills" / "bmad-my-own"
        mine.mkdir(parents=True)
        _installer(monkeypatch, "bmad-help")
        boost("bmad", "install", "--scope", "global")
        boost("bmad", "install", "--scope", "global")
        assert mine.is_dir()

    def test_a_first_install_with_no_record_removes_nothing(
            self, boost, sandbox, monkeypatch, proj):
        old = sandbox / ".claude" / "skills" / "bmad-document-project"
        old.mkdir(parents=True)
        _installer(monkeypatch, "bmad-help")
        r = boost("bmad", "install", "--scope", "global")
        assert old.is_dir() and "no longer installs" not in r.out

    @pytest.mark.parametrize("record", [
        ["bmad-gone", "../escape", "bmad-x/../../escape", 7],
        "bmad-gone",
    ])
    def test_a_hand_edited_record_cannot_steer_the_delete(
            self, boost, sandbox, monkeypatch, proj, record):
        escape = sandbox / ".claude" / "escape"
        escape.mkdir(parents=True)
        gone = sandbox / ".claude" / "skills" / "bmad-gone"
        gone.mkdir(parents=True)
        bmad._set_scope_state("global", skill_list=record)
        _installer(monkeypatch, "bmad-help")
        boost("bmad", "install", "--scope", "global")
        assert escape.is_dir()
        assert gone.is_dir() == (not isinstance(record, list))

    def test_a_narrower_module_set_retires_nothing(
            self, boost, sandbox, monkeypatch, proj):
        """`--modules` defaults to bmm, so the natural reinstall stages less
        than the last one did — and every other module's skill would read as
        retired by the release and be deleted."""
        _installer(monkeypatch, "bmad-help", "bmad-brainstorm")
        boost("bmad", "install", "--scope", "global", "--modules", "bmm,cis")
        _installer(monkeypatch, "bmad-help")
        r = boost("bmad", "install", "--scope", "global")
        assert self._skills(sandbox) == {"bmad-help", "bmad-brainstorm"}
        assert "no longer installs" not in r.out

    def test_the_same_module_set_still_retires(
            self, boost, sandbox, monkeypatch, proj):
        _installer(monkeypatch, "bmad-help", "bmad-brainstorm")
        boost("bmad", "install", "--scope", "global", "--modules", "bmm,cis")
        _installer(monkeypatch, "bmad-help")
        r = boost("bmad", "install", "--scope", "global", "--modules", "bmm,cis")
        assert self._skills(sandbox) == {"bmad-help"}
        assert "no longer installs: bmad-brainstorm" in r.out

    def test_a_wider_module_set_still_retires(
            self, boost, sandbox, monkeypatch, proj):
        _installer(monkeypatch, "bmad-help", "bmad-old")
        boost("bmad", "install", "--scope", "global")
        _installer(monkeypatch, "bmad-help")
        r = boost("bmad", "install", "--scope", "global", "--modules", "bmm,cis")
        assert self._skills(sandbox) == {"bmad-help"}
        assert "no longer installs: bmad-old" in r.out

    def test_names_the_skills_that_need_bmad_init(
            self, boost, sandbox, monkeypatch, proj):
        _installer(monkeypatch, "bmad-build", "bmad-build-auto", "bmad-help")
        r = boost("bmad", "install", "--scope", "global")
        assert "bmad-build and bmad-build-auto halt without a per-repo _bmad/" in (
            r.out + r.err)
        assert "boost bmad init" in r.out + r.err

    def test_without_those_skills_it_only_points_at_init(
            self, boost, sandbox, monkeypatch, proj):
        _installer(monkeypatch, "bmad-help")
        r = boost("bmad", "install", "--scope", "global")
        assert "halt without" not in r.out + r.err
        assert "boost bmad init" in r.out

    def test_corrupt_state_file_ignored(self, boost, sandbox, proj):
        sp = bmad._state_path()
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text("{ not valid json", encoding="utf-8")
        r = boost("bmad", "doctor")  # must not crash
        assert "BMAD status" in r.out


class TestDoctor:
    def test_reports(self, boost, sandbox, proj):
        r = boost("bmad", "doctor")
        assert "BMAD status" in r.out
        assert "global" in r.out and "project" in r.out

    def test_reports_autopilot_state(self, boost, sandbox, proj):
        # assert the rendered field, not the bare word: "off" also appears in
        # `router=off`, and "on" appears inside "pers-on-as", so a loose
        # substring check passes whatever the autopilot verdict actually is
        r = boost("bmad", "doctor")
        assert "autopilot=off" in r.out
        boost("bmad", "on")
        r = boost("bmad", "doctor")
        assert "autopilot=on" in r.out
        assert "%d personas" % len(core_bmad.PERSONAS) in r.out

    def test_an_old_briefing_hook_is_reported_as_stale(
            self, boost, sandbox, proj):
        """The matcher lives in the user's settings.json from their last `on`,
        so an install from before `compact` never forgets a compacted session."""
        boost("bmad", "on")
        assert "stale matcher" not in boost("bmad", "doctor").out
        cs.add_hook("global", "SessionStart", bmad.HOOK_NAME, "x",
                    matcher="startup|resume|clear")
        r = boost("bmad", "doctor")
        assert "stale matcher: re-run `boost bmad on`" in r.out

    def test_autopilot_reads_as_off_when_the_hook_is_gone(
            self, boost, sandbox, proj):
        """State alone is not the truth — the router hook has to be there."""
        boost("bmad", "on")
        cs.remove_hook("global", "UserPromptSubmit", "bmad-route")
        assert "autopilot=off" in boost("bmad", "doctor").out

    def test_doctor_needs_no_node(self, boost, sandbox, monkeypatch, proj):
        """The lightweight path must not report as broken on a Node-free box."""
        monkeypatch.setattr(bmad.shutil, "which", lambda _n: None)
        r = boost("bmad", "doctor")
        assert r.rc == 0 and "MISSING" in r.out

    def test_persona_count_includes_edited_files(self, boost, sandbox, proj):
        """An edited persona is still on disk and still loaded by Claude Code
        — the bug this closes counted managed files only, so the very persona
        a user had just customised silently dropped out of the count."""
        boost("bmad", "on")
        mine = sandbox / ".claude" / "agents" / "bmad-ux.md"
        mine.write_text(
            mine.read_text(encoding="utf-8") + "\nmy own note\n", encoding="utf-8")
        r = boost("bmad", "doctor")
        assert "%d personas" % len(core_bmad.PERSONAS) in r.out

    def test_installed_field_uses_the_same_on_off_vocabulary(
            self, boost, sandbox, proj):
        """`installed=False` used to sit right beside `autopilot=off` — two
        booleans, two different renderings, in the same block of output."""
        r = boost("bmad", "doctor")
        assert "installed=False" not in r.out and "installed=True" not in r.out
        assert "installed=off" in r.out


class TestHelpFitsNarrowPane:
    """`boost bmad --help`'s action list is 13 choices long — spelled out as
    argparse's auto {a,b,c,...} metavar it overflowed every width up to 100
    columns, because that whole bracketed list is one unbreakable token."""

    def test_help_has_no_line_over_60_columns(self, boost, sandbox,
                                              monkeypatch):
        monkeypatch.setenv("COLUMNS", "60")
        r = boost("bmad", "--help")
        for ln in r.out.split("\n"):
            assert len(ln) <= 60, ln
        # the choices themselves must still be discoverable somewhere in help
        assert "route" in r.out and "personas" in r.out


# ------------------------------------------------------------------- autopilot

class TestAutopilotOn:
    """`boost bmad on` is THE command: one call, global, no Node, no network."""

    def test_installs_personas_and_both_hooks_globally(
            self, boost, sandbox, monkeypatch, proj):
        # no npx on this machine — the lightweight path must not care
        monkeypatch.setattr(bmad.shutil, "which", lambda _n: None)

        r = boost("bmad", "on")

        agents = sandbox / ".claude" / "agents"
        assert core_bmad.installed_personas(agents) == sorted(
            p.slug for p in core_bmad.PERSONAS)
        assert cs.has_hook("global", "SessionStart", "bmad")
        assert cs.has_hook("global", "UserPromptSubmit", "bmad-route")
        assert "bmad route --scope global" in _hook_cmd(
            "global", "UserPromptSubmit", "bmad-route")
        assert "bmad orient --scope global" in _hook_cmd(
            "global", "SessionStart", "bmad")

        st = bmad._get_scope_state("global")
        assert st["autopilot"] is True and st["startup"] is True
        assert st["personas"] == len(core_bmad.PERSONAS)
        assert "BMAD autopilot ON" in r.out
        # the agents dir is only watched if it existed at launch
        assert "restart" in r.out.lower()

    def test_no_restart_is_asked_for_when_the_agents_dir_already_existed(
            self, boost, sandbox, proj):
        """An agents dir open sessions already watch picks new files up live."""
        (sandbox / ".claude" / "agents").mkdir(parents=True)
        r = boost("bmad", "on")
        assert "restart" not in r.out.lower()

    def test_both_hooks_cannot_report_failure(self, boost, sandbox, proj):
        """A boost older than this change does not know `bmad route` and exits
        2 — which on UserPromptSubmit erases the user's prompt. The hook is
        installed against whatever boost is on PATH, so the guard has to live in
        the shell, outside any version of boost."""
        boost("bmad", "on")
        for event, name in (("UserPromptSubmit", "bmad-route"),
                            ("SessionStart", "bmad")):
            assert _hook_cmd("global", event, name).endswith("|| true"), event

    def test_the_briefing_hook_names_the_scope_it_was_installed_for(
            self, boost, sandbox, proj):
        """`_orient` defaults to project scope, so a global `on` whose hook
        omitted `--scope global` would read project state and print nothing."""
        boost("bmad", "on")
        assert "--scope global" in _hook_cmd("global", "SessionStart", "bmad")
        r = boost("bmad", "orient", "--scope", "global")
        assert "BMAD autopilot active" in r.out

    def test_is_idempotent(self, boost, sandbox, proj):
        boost("bmad", "on")
        boost("bmad", "on")
        agents = sandbox / ".claude" / "agents"
        assert len(list(agents.glob("*.md"))) == len(core_bmad.PERSONAS)
        blocks = cs.load("global")["hooks"]["UserPromptSubmit"]
        assert sum(len(b["hooks"]) for b in blocks) == 1

    def test_project_scope_stays_in_the_project(self, boost, sandbox, proj):
        boost("bmad", "on", "--scope", "project")
        assert (proj / ".claude" / "agents" / "bmad-dev.md").is_file()
        assert not (sandbox / ".claude" / "agents").exists()
        assert cs.has_hook("project", "UserPromptSubmit", "bmad-route",
                           project_dir=proj)
        assert "bmad route --scope project" in _hook_cmd(
            "project", "UserPromptSubmit", "bmad-route", project_dir=proj)

    def test_does_not_disturb_a_users_own_hooks(self, boost, sandbox, proj):
        boost("hooks", "add", "UserPromptSubmit", "-c", "echo hi", "-n", "mine",
              "--scope", "global")
        boost("bmad", "on")
        boost("bmad", "off")
        assert cs.has_hook("global", "UserPromptSubmit", "mine")


class TestAutopilotOff:
    def test_removes_hooks_and_personas(self, boost, sandbox, proj):
        boost("bmad", "on")
        r = boost("bmad", "off")
        assert "BMAD autopilot OFF" in r.out
        assert not cs.has_hook("global", "SessionStart", "bmad")
        assert not cs.has_hook("global", "UserPromptSubmit", "bmad-route")
        assert core_bmad.installed_personas(sandbox / ".claude" / "agents") == []
        assert bmad._get_scope_state("global")["autopilot"] is False

    def test_off_without_on_is_harmless(self, boost, sandbox, proj):
        r = boost("bmad", "off")
        assert r.rc == 0

    def test_reports_the_real_hook_count_not_a_hardcoded_one(
            self, boost, sandbox, proj):
        """A second `off` used to still claim "both hooks" removed, even
        though there was nothing left to remove the second time."""
        boost("bmad", "on")
        # Two hook specs per host that earned them, and which hosts those are
        # depends on the machine: `_hook_hosts` gives Claude unconditionally
        # plus any host whose CLI is on PATH or whose dotdir already exists.
        # A literal here passes on a bare runner and fails on any developer
        # box with Gemini installed — the same hardcoded-count bug this test
        # is named for.
        expected_hooks = 2 * len(bmad._hook_hosts("global"))
        first = boost("bmad", "off")
        assert "removed %d persona(s) and %d hook(s)" % (
            len(core_bmad.PERSONAS), expected_hooks) in first.out

        second = boost("bmad", "off")
        assert "removed 0 persona(s) and 0 hook(s)" in second.out

    def test_hand_edited_personas_survive(self, boost, sandbox, proj):
        boost("bmad", "on")
        mine = sandbox / ".claude" / "agents" / "bmad-dev.md"
        mine.write_text("---\nname: bmad-dev\n---\nmine now\n", encoding="utf-8")
        boost("bmad", "off")
        assert mine.read_text(encoding="utf-8") == (
            "---\nname: bmad-dev\n---\nmine now\n")

    def test_an_edited_persona_that_kept_the_stamp_also_survives(
            self, boost, sandbox, proj):
        """The realistic edit: change the body, leave the HTML comment alone."""
        boost("bmad", "on")
        mine = sandbox / ".claude" / "agents" / "bmad-dev.md"
        edited = mine.read_text(encoding="utf-8").replace(
            "Mission:", "Mission (house rules):")
        mine.write_text(edited, encoding="utf-8")

        r = boost("bmad", "on")               # re-running must not clobber it
        assert "kept your edits" in r.out and "bmad-dev" in r.out
        assert mine.read_text(encoding="utf-8") == edited
        # the edited file is still a real, working subagent — it must count
        assert "%d persona subagent(s)" % len(core_bmad.PERSONAS) in r.out

        boost("bmad", "off")                  # ...nor must tearing down
        assert mine.read_text(encoding="utf-8") == edited


class TestRoute:
    """The UserPromptSubmit hook target. It runs on every prompt, so its
    contract is: never fail, never block, and say nothing about a non-task."""

    def _pipe(self, monkeypatch, payload):
        monkeypatch.setattr(sys, "stdin", io.StringIO(payload))

    @pytest.mark.parametrize("host,event,lead", [
        ([], "UserPromptSubmit", "`bmad-dev` subagent"),
        (["--host", "claude"], "UserPromptSubmit", "`bmad-dev` subagent"),
        (["--host", "gemini"], "BeforeAgent", "take the role of Amelia"),
    ])
    def test_emits_the_hook_json_contract(self, boost, sandbox, monkeypatch, proj,
                                          host, event, lead):
        boost("bmad", "on")
        (proj / "tests").mkdir()
        (proj / "Makefile").write_text("check:\n\ttrue\n", encoding="utf-8")
        self._pipe(monkeypatch, json.dumps({
            "hook_event_name": event,
            "prompt": "implement the new export command",
            "cwd": str(proj)}))

        r = boost("bmad", "route", *host)

        payload = json.loads(r.out)
        ctx = payload["hookSpecificOutput"]["additionalContext"]
        assert payload["hookSpecificOutput"]["hookEventName"] == event
        assert lead in ctx and "Amelia" in ctx
        assert "make check" in ctx and "tests/" in ctx

    def test_gemini_gets_the_briefing_as_model_context_not_text(
            self, boost, sandbox, proj):
        """Plain stdout on Gemini is a message to the user, never context."""
        boost("bmad", "on")
        r = boost("bmad", "orient", "--scope", "global", "--host", "gemini")
        payload = json.loads(r.out)["hookSpecificOutput"]
        assert payload["hookEventName"] == "SessionStart"
        assert "BMAD autopilot active" in payload["additionalContext"]
        assert "~/.claude" not in payload["additionalContext"]
        claude = boost("bmad", "orient", "--scope", "global")
        assert claude.out.startswith("[BMAD autopilot active]")

    def test_asking_by_hand_for_a_host_gets_that_host_s_banner(
            self, boost, sandbox, proj):
        """`--host` picked the envelope but not the dialect, so the only way to
        preview Gemini's banner printed Claude's subagent wording inside it."""
        r = boost("bmad", "route", "implement the new export command",
                  "--host", "gemini", "--plain")
        assert "take the role of Amelia" in r.out
        assert "subagent" not in r.out
        assert "`bmad-dev` subagent" in boost(
            "bmad", "route", "implement the new export command", "--plain").out

    def test_a_gemini_hook_keeps_no_session_record(
            self, boost, sandbox, monkeypatch, proj):
        boost("bmad", "on")
        for _ in range(2):
            self._pipe(monkeypatch, json.dumps({
                "prompt": "implement the new export command", "cwd": str(proj),
                "session_id": "g1"}))
            assert "Amelia" in boost("bmad", "route", "--host", "gemini").out

    def test_uses_the_cwd_the_hook_reports_not_its_own(
            self, boost, sandbox, monkeypatch, tmp_path, proj):
        """The hook may run anywhere; `cwd` from stdin is the project."""
        boost("bmad", "on")
        elsewhere = tmp_path / "elsewhere"
        (elsewhere / "spec").mkdir(parents=True)
        self._pipe(monkeypatch, json.dumps({
            "prompt": "fix the crash in store.install", "cwd": str(elsewhere)}))
        r = boost("bmad", "route")
        assert "spec/" in r.out

    def test_trivial_prompts_produce_no_output_at_all(
            self, boost, sandbox, monkeypatch, proj):
        boost("bmad", "on")
        self._pipe(monkeypatch, json.dumps({"prompt": "what is a tap?"}))
        r = boost("bmad", "route")
        assert r.out == "" and r.rc == 0

    def test_accepts_a_positional_prompt_for_humans(self, boost, sandbox, proj):
        r = boost("bmad", "route", "add tests for catalog.scan_dir", "--plain")
        assert "bmad-tea" in r.out and "Murat" in r.out
        assert not r.out.startswith("{")

    def test_plain_stdin_is_treated_as_the_prompt(
            self, boost, sandbox, monkeypatch, proj):
        self._pipe(monkeypatch, "refactor the dense retrieval engine")
        r = boost("bmad", "route", "--plain")
        assert "bmad-dev" in r.out

    @pytest.mark.parametrize("payload", ["", "   ", "not json at all {", "null"])
    def test_never_fails_on_junk_input(
            self, boost, sandbox, monkeypatch, proj, payload):
        """Exit 2 on UserPromptSubmit *erases the user's prompt*. Never exit 2."""
        self._pipe(monkeypatch, payload)
        r = boost("bmad", "route", expect=None)
        assert r.rc == 0

    def test_survives_an_unreadable_stdin(self, boost, sandbox, monkeypatch, proj):
        """Note the out-of-band flag: `_route` swallows every exception, so a
        test that signalled failure by raising inside it would convert its own
        failure into the success it asserts."""
        called = []

        class Exploding:
            def isatty(self):
                return False

            def read(self):
                called.append("read")
                raise OSError("stdin is gone")

        monkeypatch.setattr(sys, "stdin", Exploding())
        r = boost("bmad", "route", expect=None)
        assert called == ["read"]          # it really did go down that path
        assert r.rc == 0 and r.out == ""

    def test_a_closed_stdin_routes_nothing(self, boost, sandbox, monkeypatch,
                                           proj):
        # `<&-` leaves sys.stdin None; the hook reads it as "no payload".
        monkeypatch.setattr(sys, "stdin", None)
        r = boost("bmad", "route")
        assert (r.rc, r.out) == (0, "")

    def test_an_interactive_stdin_is_not_read(self, boost, sandbox, monkeypatch,
                                              proj):
        """`boost bmad route` at a prompt must return, not hang on EOF.

        Asserted on a recorded flag rather than by raising: an `AssertionError`
        here would be caught by `_route`'s never-block handler and the test
        would pass while the command hung in real use.
        """
        reads = []

        class Tty:
            def isatty(self):
                return True

            def read(self):
                reads.append("read")
                return ""

        monkeypatch.setattr(sys, "stdin", Tty())
        r = boost("bmad", "route")
        assert reads == [], "an interactive stdin must never be read"
        assert r.out == ""

    def test_a_project_signal_failure_still_exits_zero(
            self, boost, sandbox, monkeypatch, proj):
        boost("bmad", "on")
        called = []

        def explode(_root):
            called.append("signals")
            raise RuntimeError("nope")

        monkeypatch.setattr(core_bmad, "project_signals", explode)
        self._pipe(monkeypatch, json.dumps({"prompt": "implement the thing"}))
        r = boost("bmad", "route", expect=None)
        assert called == ["signals"]       # the gate let it get that far
        assert r.rc == 0 and r.out == ""


class TestRouteRemembersTheSession:
    """A banner the session already holds is not sent again.

    The hook is handed `session_id` and used to drop it, so every prompt was
    judged as if it opened a session: a same-track follow-up re-sent ~650 chars
    the model already had, and "sure, add a test for that too" handed the lead
    to Murat mid-task.
    """

    def _hook(self, boost, monkeypatch, proj, prompt, session="s1", **extra):
        payload = {"prompt": prompt, "cwd": str(proj), "session_id": session}
        payload.update(extra)
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
        return boost("bmad", "route", expect=None).out

    def test_the_same_track_twice_in_one_session_is_one_banner(
            self, boost, sandbox, monkeypatch, proj):
        boost("bmad", "on")
        assert "track: build" in self._hook(
            boost, monkeypatch, proj, "implement the export command")
        assert self._hook(boost, monkeypatch, proj,
                          "refactor the export command too") == ""

    def test_a_new_session_gets_its_own_banner(
            self, boost, sandbox, monkeypatch, proj):
        boost("bmad", "on")
        self._hook(boost, monkeypatch, proj, "implement the export command")
        assert "track: build" in self._hook(
            boost, monkeypatch, proj, "implement the export command", "s2")

    def test_a_new_track_is_news(self, boost, sandbox, monkeypatch, proj):
        boost("bmad", "on")
        self._hook(boost, monkeypatch, proj, "implement the export command")
        assert "track: quality" in self._hook(
            boost, monkeypatch, proj, "add tests for the export command")

    def test_a_reply_continues_the_task_it_answers(
            self, boost, sandbox, monkeypatch, proj):
        boost("bmad", "on")
        self._hook(boost, monkeypatch, proj, "implement the export command")
        assert self._hook(boost, monkeypatch, proj,
                          "sure, add a test for that too") == ""

    def test_a_trivial_prompt_leaves_no_record(
            self, boost, sandbox, monkeypatch, proj):
        boost("bmad", "on")
        self._hook(boost, monkeypatch, proj, "what is a tap?")
        assert "track: build" in self._hook(
            boost, monkeypatch, proj, "ok update both and rerun")

    @pytest.mark.parametrize("source", ["clear", "compact"])
    def test_clear_and_compact_forget_the_banner(
            self, boost, sandbox, monkeypatch, proj, source):
        boost("bmad", "on")
        self._hook(boost, monkeypatch, proj, "implement the export command")
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(
            {"session_id": "s1", "source": source})))
        boost("bmad", "orient", "--scope", "global")
        assert "track: build" in self._hook(
            boost, monkeypatch, proj, "refactor the export command too")

    def test_resume_keeps_it(self, boost, sandbox, monkeypatch, proj):
        boost("bmad", "on")
        self._hook(boost, monkeypatch, proj, "implement the export command")
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(
            {"session_id": "s1", "source": "resume"})))
        assert "BMAD autopilot active" in boost(
            "bmad", "orient", "--scope", "global").out
        assert self._hook(boost, monkeypatch, proj,
                          "refactor the export command too") == ""

    def test_gemini_gets_the_banner_every_turn(
            self, boost, sandbox, monkeypatch, proj):
        """Gemini appends hook context for one turn only."""
        boost("bmad", "on")
        for _ in range(2):
            assert "track: build" in self._hook(
                boost, monkeypatch, proj, "implement the export command",
                hook_event_name="BeforeAgent")

    @pytest.mark.parametrize("junk", ["{{{", "[]"])
    def test_an_unreadable_record_file_costs_one_banner_not_the_hook(
            self, boost, sandbox, monkeypatch, proj, junk):
        boost("bmad", "on")
        path = bmad._sessions_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(junk, encoding="utf-8")
        assert "track: build" in self._hook(
            boost, monkeypatch, proj, "implement the export command")
        assert json.loads(path.read_text(encoding="utf-8"))["s1"]["track"] == "build"

    def test_an_unwritable_state_dir_costs_a_banner_not_the_router(
            self, boost, sandbox, monkeypatch, proj):
        """The record is written after the banner is built, so an escaping
        OSError silenced every banner instead of repeating one."""
        boost("bmad", "on")
        monkeypatch.setattr(bmad.util, "atomic_write_text",
                            lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
        for _ in range(2):
            assert "track: build" in self._hook(
                boost, monkeypatch, proj, "implement the export command")

    def test_the_record_file_stays_bounded(
            self, boost, sandbox, monkeypatch, proj):
        boost("bmad", "on")
        old = {"old%03d" % i: {"track": "build", "root": "/x",
                               "at": "2020-01-01T00:00:%02dZ" % (i % 60)}
               for i in range(bmad.SESSIONS_KEPT)}
        bmad._sessions_write(old)
        self._hook(boost, monkeypatch, proj, "implement the export command", "new")
        kept = json.loads(bmad._sessions_path().read_text(encoding="utf-8"))
        assert len(kept) == bmad.SESSIONS_KEPT and "new" in kept

    def test_the_oldest_record_is_the_one_dropped(self, sandbox):
        records = {"b": {"at": "2026-01-02"}, "a": {"at": "2026-01-01"},
                   "junk": "not a record"}
        records.update({"k%03d" % i: {"at": "2026-02-%02d" % (i % 28 + 1)}
                        for i in range(bmad.SESSIONS_KEPT - 1)})
        bmad._sessions_write(records)
        kept = json.loads(bmad._sessions_path().read_text(encoding="utf-8"))
        assert "junk" not in kept and "a" not in kept and "b" in kept


class TestRouteFollowsAutopilotState:
    """The router hook speaks only while the autopilot is on, like the briefing.

    `off` used to be the only thing silencing it, and `off` works by deleting
    the hook — so any copy it missed kept routing with the autopilot reading as
    off everywhere else.
    """

    PROMPT = "implement the new export command"

    def _hook(self, boost, monkeypatch, cwd, *argv):
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(
            {"prompt": self.PROMPT, "cwd": str(cwd)})))
        return boost("bmad", "route", *argv, expect=None)

    def test_a_hook_is_silent_while_the_autopilot_is_off(
            self, boost, sandbox, monkeypatch, proj):
        r = self._hook(boost, monkeypatch, proj)
        assert r.rc == 0 and r.out == ""

    def test_a_hook_that_off_missed_stays_silent(
            self, boost, sandbox, monkeypatch, proj):
        """The restore-net repro: a settings snapshot holding only the router."""
        boost("bmad", "on")
        boost("bmad", "off")
        r = self._hook(boost, monkeypatch, proj, "--scope", "global")
        assert r.rc == 0 and r.out == ""

    def test_a_second_checkout_does_not_route_on_the_first_ones_state(
            self, boost, sandbox, monkeypatch, tmp_path, proj):
        """A committed project hook, run in a copy whose state was never set."""
        boost("bmad", "on", "--scope", "project")
        copy = tmp_path / "copy"
        copy.mkdir()
        assert self._hook(boost, monkeypatch, copy, "--scope", "project").out == ""
        r = self._hook(boost, monkeypatch, proj, "--scope", "project")
        assert "bmad-dev" in r.out

    def test_project_state_is_keyed_by_the_hook_cwd_not_the_process_cwd(
            self, boost, sandbox, monkeypatch, tmp_path, proj):
        boost("bmad", "on", "--scope", "project")
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        r = self._hook(boost, monkeypatch, proj, "--scope", "project")
        assert "bmad-dev" in r.out

    def test_a_scoped_hook_ignores_the_other_scope(
            self, boost, sandbox, monkeypatch, proj):
        boost("bmad", "on")
        assert self._hook(boost, monkeypatch, proj, "--scope", "project").out == ""
        assert "bmad-dev" in self._hook(
            boost, monkeypatch, proj, "--scope", "global").out

    @pytest.mark.parametrize("scope", ["global", "project"])
    def test_an_unscoped_hook_accepts_either_scope(
            self, boost, sandbox, monkeypatch, proj, scope):
        """Every install before this change wrote the hook without --scope."""
        boost("bmad", "on", "--scope", scope)
        assert "bmad-dev" in self._hook(boost, monkeypatch, proj).out

    def test_a_corrupt_state_file_reads_as_off(
            self, boost, sandbox, monkeypatch, proj):
        boost("bmad", "on")
        bmad._state_path().write_text("{{{", encoding="utf-8")
        r = self._hook(boost, monkeypatch, proj)
        assert r.rc == 0 and r.out == ""

    def test_a_state_file_of_the_wrong_shape_reads_as_off(
            self, boost, sandbox, monkeypatch, proj):
        boost("bmad", "on")
        bmad._state_path().write_text("[]", encoding="utf-8")
        r = self._hook(boost, monkeypatch, proj)
        assert r.rc == 0 and r.out == ""

    def test_asking_by_hand_answers_whatever_the_state(
            self, boost, sandbox, monkeypatch, proj):
        assert "bmad-dev" in boost("bmad", "route", self.PROMPT).out
        monkeypatch.setattr(sys, "stdin", io.StringIO(self.PROMPT))
        assert "bmad-dev" in boost("bmad", "route", "--plain").out

    def test_a_live_autopilot_whose_personas_are_gone_names_no_subagent(
            self, boost, sandbox, monkeypatch, proj):
        boost("bmad", "on")
        for f in (sandbox / ".claude" / "agents").glob("*.md"):
            f.unlink()
        ctx = json.loads(self._hook(boost, monkeypatch, proj).out)[
            "hookSpecificOutput"]["additionalContext"]
        assert "Lead:" not in ctx and "Support:" not in ctx
        assert "Done means" in ctx

    def test_project_personas_count_for_a_global_hook(
            self, boost, sandbox, monkeypatch, proj):
        boost("bmad", "on")
        boost("bmad", "on", "--scope", "project")
        for f in (sandbox / ".claude" / "agents").glob("*.md"):
            f.unlink()
        assert "Lead: `bmad-dev`" in self._hook(boost, monkeypatch, proj).out


class TestPersonas:
    def test_lists_the_roster_and_where_it_would_land(self, boost, sandbox, proj):
        r = boost("bmad", "personas")
        for p in core_bmad.PERSONAS:
            assert p.slug in r.out and p.character in r.out
        assert "not installed" in r.out

    def test_reports_installed_after_on(self, boost, sandbox, proj):
        boost("bmad", "on")                       # no --scope: global
        # Ask about the scope `on` actually wrote to. A bare `personas` now
        # reports BOTH scopes, so "not installed" appears against the project
        # scope — correctly, since nothing was installed there. This assertion
        # only ever held because both commands defaulted to the same scope,
        # which is the coincidence that made a project install read as missing.
        r = boost("bmad", "personas", "--scope", "global")
        assert "not installed" not in r.out

    def test_an_edited_persona_reads_installed_edited_not_not_installed(
            self, boost, sandbox, proj):
        """The bug: an edited-but-present file used to read exactly the same
        as a file that was never installed at all."""
        boost("bmad", "on")
        mine = sandbox / ".claude" / "agents" / "bmad-ux.md"
        mine.write_text(
            mine.read_text(encoding="utf-8") + "\nmy own note\n", encoding="utf-8")

        r = boost("bmad", "personas", "--scope", "global")
        assert "bmad-ux" in r.out
        for line in r.out.splitlines():
            if line.strip().startswith("bmad-ux"):
                assert "installed (edited)" in line
                break
        else:
            pytest.fail("bmad-ux row not found in `boost bmad personas` output")
        assert "not installed" not in r.out
