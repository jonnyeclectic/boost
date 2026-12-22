# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""MCP replies over a broken install say what is broken, as the CLI does.

Two states an agent was told the opposite of:

* **A corrupt lock** — the user's ``~/.agents/skills/.skill-lock.json`` or
  a repo's ``.boost/skill-lock.json``. It reads as empty, so boost_list said
  "nothing installed", boost_info "installed: no" and boost_search "(none of
  these are installed …)". The CLI prints why on stderr; over MCP that line
  went to the server's stderr, once per process, where no agent reads it.
  Each of the three replies now opens with the CLI's own sentence. Only a
  lock :func:`lockfile.check` calls ``corrupt`` (or a project lock that does
  not parse) changes a reply: a missing lock is a fresh machine, and an older
  or newer schema still reads.
* **A skill whose store copy is gone.** boost_install answered "already
  installed — nothing was changed" with no error, over a skill no agent can
  load. It is now an error naming the one command that restores the copy —
  the one boost_info and boost_doctor name for the same state.

Every tool is driven through :func:`mcp.handle_request`, as the server does.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

from boost_cli.commands import configuration
from boost_cli.core import lockfile, mcp, paths, projectlock, store, util


def _call(tool, **args):
    """Through the JSON-RPC handler, so a raised BoostError is the reply."""
    resp = mcp.handle_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": tool, "arguments": args}},
        version="test", registry=configuration.REGISTRY)
    res = resp["result"]
    return res["content"][0]["text"], res.get("isError", False)


def _corrupt_user_lock(text="{bad"):
    p = paths.lockfile_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _user_notice(*, history: bool) -> str:
    """The CLI's warning, as `boost list` prints it, unwrapped."""
    p = paths.lockfile_path()
    how = ("`boost replay rollback <id>` restores it as it was before its "
           "last change" if history
           else "`boost sync --rebuild-lock` sets it aside and re-records "
                "the store")
    return ("the lock file %s is corrupt, so boost sees nothing installed — "
            "%s; the newest record is only in %s.corrupt"
            % (paths.tilde(p), how, paths.tilde(p)))


READ_TOOLS: tuple[tuple[str, dict], ...] = (
    ("boost_list", {}),
    ("boost_info", {"name": "jira-integration"}),
    ("boost_search", {"query": "jira"}))


class TestACorruptUserLock:
    @pytest.fixture()
    def corrupt(self, boost, tapped):
        boost("install", "jira-integration")
        assert lockfile.has_history()
        return _corrupt_user_lock()

    @pytest.mark.parametrize("tool,args", READ_TOOLS)
    def test_each_read_tool_opens_with_the_cli_sentence(self, corrupt, tool,
                                                        args):
        text, is_err = _call(tool, **args)
        assert is_err is False
        assert text.splitlines()[0] == _user_notice(history=True)

    def test_the_rest_of_each_reply_is_what_it_was(self, corrupt):
        listed, _ = _call("boost_list")
        assert listed.splitlines()[1] == "nothing installed"
        info, _ = _call("boost_info", name="jira-integration")
        assert info.splitlines()[1:3] == ["name: jira-integration",
                                          "version: 2.1.0"]
        assert info.splitlines()[-1] == "installed: no"
        found, _ = _call("boost_search", query="jira")
        assert found.splitlines()[1].startswith("jira-integration — ")
        assert "(none of these are installed on this machine.)" in found

    def test_every_call_carries_it_not_only_the_first(self, corrupt):
        # The CLI warns once per process; the server is one long process.
        for _ in range(3):
            text, _ = _call("boost_list")
            assert text.startswith(_user_notice(history=True) + "\n")

    def test_the_backup_named_is_the_one_holding_the_bytes(self, corrupt):
        _call("boost_list")
        held = paths.lockfile_path().with_name(".skill-lock.json.corrupt")
        assert held.read_text(encoding="utf-8") == "{bad"

    def test_a_name_in_no_tap_carries_it_too(self, corrupt):
        text, is_err = _call("boost_info", name="no-such-skill")
        assert is_err is True
        assert text.splitlines() == [
            _user_notice(history=True),
            "no skill named 'no-such-skill' (installed or in any tap)"]

    def test_a_repaired_lock_drops_it(self, corrupt):
        _call("boost_list")
        lockfile.restore(lockfile.history_list()[-1]["id"])
        for tool, args in READ_TOOLS:
            text, _ = _call(tool, **args)
            assert "corrupt" not in text, tool

    def test_boost_doctor_says_it_already_and_is_left_as_it_was(self,
                                                                corrupt):
        text, is_err = _call("boost_doctor")
        assert is_err is True
        assert ("the lock file is corrupt — ask the user to restore it with "
                "`boost replay`") in text.splitlines()
        assert _user_notice(history=True) not in text


class TestTheNoHistoryRemedy:
    def test_it_names_the_rebuild(self, boost, tapped):
        _corrupt_user_lock()
        assert not lockfile.has_history()
        for tool, args in READ_TOOLS:
            text, _ = _call(tool, **args)
            assert text.splitlines()[0] == _user_notice(history=False), tool


class TestWhichLockStatesChangeAReply:
    """``check()`` is not ok for a missing lock or a newer schema either, and
    an older one is "older": only ``corrupt`` reads as empty without being
    empty."""

    def test_a_section_of_the_wrong_shape_is_corrupt(self, boost, tapped):
        _corrupt_user_lock(json.dumps({"version": 3, "skills": []}))
        assert lockfile.check().problem == "corrupt"
        text, _ = _call("boost_list")
        assert text.splitlines()[0] == _user_notice(history=False)

    @pytest.mark.parametrize("lock", [
        None,                                                # fresh machine
        {"version": 99, "skills": {}, "rules": {}, "workflows": {}},
        {"skills": {}},                                      # older
    ], ids=["missing", "newer", "older"])
    def test_other_states_are_unchanged(self, boost, tapped, lock):
        if lock is not None:
            _corrupt_user_lock(json.dumps(lock))
        assert lockfile.check().problem != "corrupt"
        listed, _ = _call("boost_list")
        assert listed.splitlines()[0] == "nothing installed"
        info, _ = _call("boost_info", name="jira-integration")
        assert info.splitlines()[0] == "name: jira-integration"
        found, _ = _call("boost_search", query="jira")
        assert found.splitlines()[0].startswith("jira-integration — ")
        for text in (listed, info, found):
            assert "lock file" not in text

    @pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0,
                        reason="needs a mode-000 file root cannot read past")
    def test_an_unreadable_lock_is_unchanged(self, boost, tapped):
        # "unreadable" is not "corrupt": its bytes may be intact, and this
        # change is held to the corrupt case.
        p = _corrupt_user_lock(json.dumps({"version": 3}))
        p.chmod(0)
        try:
            assert lockfile.check().problem == "unreadable"
            listed, _ = _call("boost_list")
            assert listed.splitlines()[0] == "nothing installed"
        finally:
            p.chmod(0o600)


def _repo(tmp_path, monkeypatch, *, git=False):
    """A checkout the server runs in, from a subdirectory of it."""
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    if git:
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
    else:
        (repo / ".git").mkdir()
    monkeypatch.chdir(repo / "src")
    return repo


def _project_notice(repo, hint: str) -> str:
    """The CLI's warning for ``repo``'s lock holding ``{bad``. The parser's
    own message is asked of the parser, so another Python's wording holds."""
    err = projectlock.check(repo)
    assert str(err).startswith("%s: invalid JSON (" % projectlock.lock_path(repo))
    return ("%s — boost sees no project skills here and will not write over "
            "it; %s" % (err, hint))


UNTRACKED = ("git does not track it, so there is no committed copy to restore "
             "— repair the JSON by hand")

PROJECT_TOOLS: tuple[tuple[str, dict], ...] = (
    ("boost_list", {}),
    ("boost_info", {"name": "tdd-workflow"}),
    ("boost_search", {"query": "tdd"}))


class TestACorruptProjectLock:
    @pytest.fixture()
    def repo(self, boost, tapped, tmp_path, monkeypatch):
        repo = _repo(tmp_path, monkeypatch)
        _, is_err = _call("boost_install", name="tdd-workflow",
                          scope="project")
        assert is_err is False
        projectlock.lock_path(repo).write_text("{bad", encoding="utf-8")
        return repo

    @pytest.mark.parametrize("tool,args", PROJECT_TOOLS)
    def test_each_read_tool_opens_with_the_cli_sentence(self, repo, tool,
                                                        args):
        text, is_err = _call(tool, **args)
        assert is_err is False
        assert text.splitlines()[0] == _project_notice(repo, UNTRACKED)

    def test_the_rest_of_each_reply_is_what_it_was(self, repo):
        listed, _ = _call("boost_list")
        assert listed.splitlines()[1] == "nothing installed"
        info, _ = _call("boost_info", name="tdd-workflow")
        assert info.splitlines()[-1] == "installed: no"

    def test_a_repaired_lock_drops_it(self, repo):
        projectlock.lock_path(repo).write_text(
            json.dumps({"version": 1, "skills": {}}), encoding="utf-8")
        for tool, args in PROJECT_TOOLS:
            text, _ = _call(tool, **args)
            assert "invalid JSON" not in text, tool

    def test_a_tracked_lock_names_the_checkout(self, boost, tapped, tmp_path,
                                               monkeypatch):
        repo = _repo(tmp_path, monkeypatch, git=True)
        _call("boost_install", name="tdd-workflow", scope="project")

        def git(*a):
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=T", "-c",
                            "user.email=t@boost.test", *a], check=True,
                           capture_output=True)
        git("add", ".boost/skill-lock.json")
        git("commit", "-qm", "lock")
        projectlock.lock_path(repo).write_text("{bad", encoding="utf-8")
        text, _ = _call("boost_list")
        assert text.splitlines()[0] == _project_notice(
            repo, "it is tracked by the repo, so `git -C %s checkout -- "
                  ".boost/skill-lock.json` restores the committed copy; or "
                  "repair the JSON by hand" % util.shell_arg(str(repo)))

    def test_both_locks_corrupt_name_both_user_first(self, repo):
        _corrupt_user_lock()
        assert not lockfile.has_history()     # a project install only
        text, _ = _call("boost_list")
        assert text.splitlines()[:3] == [
            _user_notice(history=False),
            _project_notice(repo, UNTRACKED),
            "nothing installed"]


MISSING = ("Error: jira-integration is recorded as installed (v2.1.0), but its "
           "copy is missing from the store, so no agent can load it — nothing "
           "was changed\nhint: ask the user to run `boost heal`, which "
           "restores it")


class TestInstallOverAMissingStoreCopy:
    @pytest.fixture()
    def gone(self, boost, tapped):
        boost("install", "jira-integration")
        shutil.rmtree(paths.store_dir() / "jira-integration")

    def test_it_is_an_error_naming_the_remedy(self, gone):
        before = lockfile.read()
        assert _call("boost_install", name="jira-integration") == (MISSING,
                                                                   True)
        assert lockfile.read()["skills"] == before["skills"]
        assert not (paths.store_dir() / "jira-integration").exists()

    def test_a_qualified_name_is_refused_alike(self, gone):
        assert _call("boost_install",
                     name="fixture-tap:jira-integration") == (MISSING, True)

    def test_its_missing_requirements_are_not_installed_either(self, boost,
                                                               gone):
        boost("uninstall", "commit-messages", expect=None)
        lockfile.mutate(lambda lock: lock["skills"].pop("commit-messages",
                                                        None))
        shutil.rmtree(paths.store_dir() / "commit-messages",
                      ignore_errors=True)
        assert _call("boost_install", name="jira-integration") == (MISSING,
                                                                   True)
        assert lockfile.get_skill("commit-messages") is None

    def test_the_remedy_it_names_restores_the_copy(self, boost, gone):
        _call("boost_install", name="jira-integration")
        boost("heal")
        text, is_err = _call("boost_install", name="jira-integration")
        assert (text, is_err) == (
            "jira-integration is already installed (v2.1.0) — nothing was "
            "changed.", False)

    def test_boost_info_names_the_same_remedy(self, gone):
        text, _ = _call("boost_info", name="jira-integration")
        assert "store: missing — `boost heal` restores it" in text.splitlines()

    def test_boost_doctor_names_the_same_remedy(self, gone):
        text, is_err = _call("boost_doctor")
        assert is_err is True
        assert text.splitlines()[-1].endswith(
            "issue(s) — run `boost heal` to fix")
        assert "`boost sync`" not in text

    def test_a_held_copy_is_not_missing(self, boost, tapped):
        boost("install", "jira-integration")
        lockfile.update_skill("jira-integration", lambda e: e.update(
            {store.HELD_KEY: "2026-01-01T00:00:00Z", "sidelined_by": "focus"}))
        shutil.rmtree(paths.store_dir() / "jira-integration")
        text, is_err = _call("boost_install", name="jira-integration")
        assert "boost heal" not in text
        assert is_err is False


class TestTheDoctorVerdictOverAMissingCopy:
    @staticmethod
    def _verdict(total, lock_bad=False, lost=False, **buckets):
        return configuration._doctor_verdict(buckets, total, lock_bad, lost)

    def test_it_names_heal(self, sandbox):
        assert self._verdict(3, missing_store=["a"], stale_links=[1, 2]) == (
            "3 issue(s) — run `boost heal` to fix")

    def test_beside_the_user_s_share_too(self, sandbox):
        assert self._verdict(2, missing_store=["a"],
                             blocked_links=[("a", "claude-code", "/p")]) == (
            "2 issue(s) — `boost heal` fixes 1; 1 is the user's to change, "
            "and `boost heal` leaves it")

    def test_without_one_it_still_names_sync(self, sandbox):
        assert self._verdict(2, stale_links=[1, 2]) == (
            "2 issue(s) — run `boost sync` to fix")


class TestOtherAlreadyInstalledRepliesAreUnchanged:
    def test_a_project_install_has_no_store_to_miss(self, boost, tapped,
                                                    tmp_path, monkeypatch):
        _repo(tmp_path, monkeypatch)
        _call("boost_install", name="tdd-workflow", scope="project")
        text, is_err = _call("boost_install", name="tdd-workflow",
                             scope="project")
        assert is_err is False
        assert text.endswith("nothing was changed.")

    def test_a_workflow_has_no_skill_store_dir_to_miss(self, boost, sandbox,
                                                       tmp_path):
        root = tmp_path / "wtap"
        (root / "commands").mkdir(parents=True)
        (root / "commands" / "ship-it.md").write_text(
            "---\nname: ship-it\ndescription: Ship the change\n---\n\nShip.\n",
            encoding="utf-8")
        for a in (["init", "-q"], ["add", "-A"],
                  ["-c", "user.name=T", "-c", "user.email=t@boost.test",
                   "commit", "-qm", "w"]):
            subprocess.run(["git", "-C", str(root), *a], check=True,
                           capture_output=True)
        boost("tap", root)
        boost("config", "set", "workflows_as_skills", "false")
        _call("boost_install", name="ship-it")
        assert not (paths.store_dir() / "ship-it").exists()
        text, is_err = _call("boost_install", name="ship-it")
        assert is_err is False
        assert text.endswith("nothing was changed.")


class TestTheCoreSentences:
    """The builders the CLI warnings and the MCP replies share."""

    def test_the_user_warning_with_and_without_a_backup(self, sandbox):
        p = paths.lockfile_path()
        assert lockfile.corrupt_warning(p, p.with_name("b.corrupt")) == (
            "the lock file ~/.agents/skills/.skill-lock.json is corrupt, so "
            "boost sees nothing installed — `boost sync --rebuild-lock` sets "
            "it aside and re-records the store; the newest record is only in "
            "~/.agents/skills/b.corrupt")
        assert lockfile.corrupt_warning(p, None) == (
            "the lock file ~/.agents/skills/.skill-lock.json is corrupt, so "
            "boost sees nothing installed — `boost sync --rebuild-lock` sets "
            "it aside and re-records the store")

    def test_the_cli_still_warns_in_those_words(self, boost, tapped,
                                                 monkeypatch):
        _corrupt_user_lock()
        monkeypatch.setattr(lockfile, "_WARNED_CORRUPT", False)
        res = boost("list")
        flat = " ".join(res.err.split())
        assert ("! " + _user_notice(history=False)) in flat

    def test_the_notice_names_no_backup_that_does_not_hold_the_bytes(
            self, sandbox):
        p = _corrupt_user_lock()
        # A backup of an earlier corruption, not of these bytes; and the
        # notice itself writes none.
        p.with_name(p.name + ".corrupt").write_text("{older", encoding="utf-8")
        assert lockfile.corrupt_notice() == lockfile.corrupt_warning(p, None)
        assert lockfile.corrupt_backups() == [p.with_name(p.name + ".corrupt")]

    def test_the_notice_names_the_backup_that_holds_them(self, sandbox):
        p = _corrupt_user_lock()
        held = p.with_name(p.name + ".corrupt.2")
        p.with_name(p.name + ".corrupt").write_text("{older", encoding="utf-8")
        held.write_text("{bad", encoding="utf-8")
        assert lockfile.corrupt_notice() == lockfile.corrupt_warning(p, held)

    @pytest.mark.parametrize("text", [
        None, json.dumps({"skills": {}}),
        json.dumps({"version": 99, "skills": {}})])
    def test_no_notice_unless_corrupt(self, sandbox, text):
        if text is not None:
            _corrupt_user_lock(text)
        assert lockfile.corrupt_notice() is None

    def test_the_project_warning(self, sandbox, tmp_path):
        assert projectlock.corrupt_warning(tmp_path, "X: invalid JSON") == (
            "X: invalid JSON — boost sees no project skills here and will not "
            "write over it; " + UNTRACKED)

    def test_the_project_notice(self, sandbox, tmp_path):
        assert projectlock.corrupt_notice(None) is None
        assert projectlock.corrupt_notice(tmp_path) is None          # no lock
        lock = projectlock.lock_path(tmp_path)
        lock.parent.mkdir()
        lock.write_text(json.dumps({"version": 1, "skills": {}}),
                        encoding="utf-8")
        assert projectlock.corrupt_notice(tmp_path) is None          # sound
        lock.write_text("[]", encoding="utf-8")
        assert projectlock.corrupt_notice(tmp_path) == (
            projectlock.corrupt_warning(
                tmp_path, "%s: expected a JSON object, found list" % lock))

    def test_a_directory_on_the_project_lock_is_not_corrupt(self, sandbox,
                                                            tmp_path):
        projectlock.lock_path(tmp_path).mkdir(parents=True)
        assert projectlock.corrupt_notice(tmp_path) is None

    def test_the_lines_user_first_and_none_when_healthy(self, sandbox,
                                                        tmp_path,
                                                        monkeypatch):
        from boost_cli.core import integrity
        repo = _repo(tmp_path, monkeypatch)
        assert integrity.corrupt_lock_lines() == []
        lock = projectlock.lock_path(repo)
        lock.parent.mkdir()
        lock.write_text("{bad", encoding="utf-8")
        assert integrity.corrupt_lock_lines() == [
            _project_notice(repo, UNTRACKED)]
        _corrupt_user_lock()
        assert integrity.corrupt_lock_lines() == [
            lockfile.corrupt_warning(paths.lockfile_path(), None),
            _project_notice(repo, UNTRACKED)]

    def test_the_missing_copy_refusal(self):
        err = mcp.missing_copy_error("x", "1.2.0")
        assert mcp.error_text(err) == (
            "Error: x is recorded as installed (v1.2.0), but its copy is "
            "missing from the store, so no agent can load it — nothing was "
            "changed\nhint: ask the user to run `boost heal`, which restores "
            "it")

    def test_boost_info_s_store_line_is_unchanged(self):
        assert mcp.store_line(None, True) == (
            "store: missing — `boost heal` restores it")
        assert mcp.store_line(None, False) is None
