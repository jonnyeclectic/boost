# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: ``store.installed_name`` and ``store.check_existing``.

The first is the one place a command acting on an installed item turns a
``tap:name`` into the bare lock key; the second is the one place the install
paths and ``install --dry-run`` decide whether an existing record refuses.
"""
from __future__ import annotations

import json
import re

import pytest

from boost_cli.core import catalog, lockfile, output, projectlock, scopes, store, util
from boost_cli.errors import AlreadyInstalled, BoostError


def _rec(tap, **extra):
    return {"tap": tap, "version": "1.2.3", **extra}


class TestInstalledName:
    def test_an_unqualified_name_is_returned_untouched(self, sandbox):
        assert store.installed_name("anything") == "anything"

    def test_a_qualified_miss_comes_back_bare(self, sandbox):
        assert store.installed_name("owner/repo:ghost") == "ghost"

    @pytest.mark.parametrize("qualifier", ["acme/kit", "kit"])
    def test_a_matching_qualifier_yields_the_bare_key(self, sandbox, qualifier):
        lockfile.set_entry("skill", "x", _rec("acme/kit"))
        assert store.installed_name("%s:x" % qualifier) == "x"

    def test_a_rule_matches_by_its_own_tap(self, sandbox):
        lockfile.set_entry("rule", "r", _rec("acme/rules"))
        assert store.installed_name("rules:r") == "r"

    def test_a_tapless_entry_is_local(self, sandbox):
        lockfile.set_entry("skill", "x", {"version": "1"})
        assert store.installed_name("local:x") == "x"

    def test_a_wrong_tap_raises_and_names_the_real_one(self, sandbox):
        lockfile.set_entry("skill", "x", _rec("acme/kit"))
        with pytest.raises(BoostError) as ei:
            store.installed_name("other/repo:x")
        assert ei.value.message == ("other/repo:x is not installed — x is "
                                    "installed from acme/kit, not other/repo")
        assert ei.value.hint == "name it `x` or `acme/kit:x`"

    def test_a_wrong_tap_lists_each_tap_once(self, sandbox):
        lockfile.set_entry("skill", "x", _rec("acme/kit"))
        lockfile.set_entry("rule", "x", _rec("acme/kit"))
        lockfile.set_entry("workflow", "x", _rec("zed/flows"))
        with pytest.raises(BoostError) as ei:
            store.installed_name("nope:x")
        assert "installed from acme/kit, zed/flows, not nope" in ei.value.message

    def test_a_qualifier_selecting_a_shadowed_kind_is_ambiguous(self, sandbox):
        lockfile.set_entry("skill", "x", _rec("acme/kit"))
        lockfile.set_entry("rule", "x", _rec("zed/rules"))
        with pytest.raises(BoostError) as ei:
            store.installed_name("rules:x")
        assert ei.value.message == (
            "rules:x is ambiguous here — it selects the rule x, but the skill "
            "x from acme/kit is the one this command would act on")
        # The qualifier that names the item the command reaches is fine.
        assert store.installed_name("kit:x") == "x"

    def test_a_project_skill_is_checked_too(self, sandbox, tmp_path, monkeypatch):
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        projectlock.set_skill(repo, "p", _rec("acme/kit"))
        assert store.installed_name("kit:p") == "p"
        with pytest.raises(BoostError, match="installed from acme/kit, not zed"):
            store.installed_name("zed:p")

    @pytest.fixture
    def twin(self, sandbox, tmp_path, monkeypatch):
        """User ``x`` from acme/kit, project ``x`` from zed/kit."""
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        lockfile.set_entry("skill", "x", _rec("acme/kit"))
        projectlock.set_skill(repo, "x", _rec("zed/kit"))
        return repo

    def test_project_scope_checks_the_project_row(self, twin):
        assert store.installed_name("zed/kit:x", scopes.SCOPE_PROJECT) == "x"
        with pytest.raises(BoostError) as ei:
            store.installed_name("acme/kit:x", scopes.SCOPE_PROJECT)
        assert ei.value.message == ("acme/kit:x is not installed in this repo "
                                    "— x is installed from zed/kit, not "
                                    "acme/kit")
        assert ei.value.hint == "name it `x` or `zed/kit:x`"

    def test_user_scope_checks_the_user_row(self, twin):
        assert store.installed_name("acme/kit:x", scopes.SCOPE_USER) == "x"
        with pytest.raises(BoostError) as ei:
            store.installed_name("zed/kit:x", scopes.SCOPE_USER)
        assert ei.value.message == ("zed/kit:x is not installed in your user "
                                    "config — x is installed from acme/kit, "
                                    "not zed/kit")
        assert ei.value.hint == "name it `x` or `acme/kit:x`"

    def test_no_scope_points_a_project_only_match_at_local(self, twin):
        assert store.installed_name("acme/kit:x") == "x"
        with pytest.raises(BoostError) as ei:
            store.installed_name("zed/kit:x")
        assert ei.value.message == (
            "zed/kit:x is ambiguous here — it selects the skill x, but the "
            "skill x from acme/kit is the one this command would act on")
        assert ei.value.hint == "add `--local` to act on this repo's copy"

    def test_project_scope_outside_a_repo_comes_back_bare(self, sandbox,
                                                          tmp_path,
                                                          monkeypatch):
        monkeypatch.chdir(tmp_path)
        lockfile.set_entry("skill", "x", _rec("acme/kit"))
        assert store.installed_name("zed:x", scopes.SCOPE_PROJECT) == "x"

    def test_a_project_scope_miss_comes_back_bare(self, twin):
        # Only the user lock holds `y`: --local names nothing, and the
        # caller's own lookup says so.
        lockfile.set_entry("skill", "y", _rec("acme/kit"))
        assert store.installed_name("zed:y", scopes.SCOPE_PROJECT) == "y"

    def test_user_scope_ignores_a_project_only_item(self, twin):
        projectlock.set_skill(twin, "p", _rec("zed/kit"))
        assert store.installed_name("acme/kit:p", scopes.SCOPE_USER) == "p"


def _entry(kind="skill", name="x"):
    return {"name": name, "kind": kind, "tap": "acme/kit", "version": "2.0.0"}


class TestCheckExisting:
    def test_nothing_installed_returns_none(self, sandbox):
        assert store.check_existing(_entry()) is None

    def test_an_installed_skill_refuses_without_force(self, sandbox):
        lockfile.set_entry("skill", "x", _rec("acme/kit"))
        with pytest.raises(BoostError) as ei:
            store.check_existing(_entry())
        assert ei.value.message == "x is already installed (v1.2.3)"
        assert ei.value.hint == ("`boost reinstall x` to force, `boost update` "
                                 "to upgrade")

    def test_force_returns_the_record(self, sandbox):
        rec = _rec("acme/kit")
        lockfile.set_entry("skill", "x", rec)
        assert store.check_existing(_entry(), force=True) == rec

    def test_a_pinned_skill_says_pinned(self, sandbox):
        lockfile.set_entry("skill", "x", _rec("acme/kit", pinned=True))
        with pytest.raises(BoostError) as ei:
            store.check_existing(_entry())
        assert ei.value.message == "x is pinned"
        assert ei.value.hint == "`boost unpin x` first"
        assert store.check_existing(_entry(), force=True)["pinned"] is True

    @pytest.mark.parametrize("kind", ["rule", "workflow"])
    def test_an_installed_rule_or_workflow_refuses_without_force(self, sandbox, kind):
        lockfile.set_entry(kind, "x", _rec("acme/kit", scope="user"))
        with pytest.raises(BoostError) as ei:
            store.check_existing(_entry(kind))
        assert ei.value.message == "x is already installed"
        assert store.check_existing(_entry(kind), force=True)["tap"] == "acme/kit"

    def test_the_kind_argument_overrides_the_entry(self, sandbox):
        lockfile.set_entry("rule", "x", _rec("acme/kit", scope="user"))
        assert store.check_existing(_entry("skill")) is None
        with pytest.raises(BoostError, match="already installed"):
            store.check_existing(_entry("skill"), kind="rule")

    def test_a_skill_record_does_not_block_a_same_named_rule(self, sandbox):
        lockfile.set_entry("skill", "x", _rec("acme/kit"))
        assert store.check_existing(_entry("rule")) is None

    def test_a_project_skill_reads_the_project_lock(self, sandbox, tmp_path,
                                                    monkeypatch):
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        # A user-scope record is not this scope's install.
        lockfile.set_entry("skill", "x", _rec("acme/kit"))
        assert store.check_existing(_entry(), scope="project") is None
        projectlock.set_skill(repo, "x", _rec("acme/kit"))
        with pytest.raises(BoostError) as ei:
            store.check_existing(_entry(), scope="project")
        assert ei.value.message == "x is already installed in this project (v1.2.3)"
        assert ei.value.hint == "`boost reinstall x --local` to force"
        assert store.check_existing(_entry(), scope="project", force=True)["tap"] \
            == "acme/kit"

    def test_a_cross_tap_user_install_names_the_installed_tap(self, sandbox):
        lockfile.set_entry("skill", "x", _rec("zed/kit"))
        with pytest.raises(BoostError) as ei:
            store.check_existing(_entry())
        assert ei.value.message == ("x is already installed (v1.2.3) from "
                                    "zed/kit, not acme/kit")
        assert ei.value.hint == "`boost install acme/kit:x --force` to replace it"

    def test_a_cross_tap_project_install_keeps_qualifier_and_local(
            self, sandbox, tmp_path, monkeypatch):
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        projectlock.set_skill(repo, "x", _rec("zed/kit"))
        with pytest.raises(BoostError) as ei:
            store.check_existing(_entry(), scope="project")
        assert ei.value.message == ("x is already installed in this project "
                                    "(v1.2.3) from zed/kit, not acme/kit")
        assert ei.value.hint == ("`boost install acme/kit:x --local --force` "
                                 "to replace it")

    @pytest.mark.parametrize("installed_tap, entry_tap", [
        ("", "acme/kit"), ("acme/kit", "")])
    def test_a_tapless_side_keeps_the_bare_hint(self, sandbox, installed_tap,
                                                entry_tap):
        lockfile.set_entry("skill", "x", _rec(installed_tap))
        entry = dict(_entry(), tap=entry_tap)
        with pytest.raises(BoostError) as ei:
            store.check_existing(entry)
        assert ei.value.message == "x is already installed (v1.2.3)"


def _same(kind="skill", name="x", **over):
    """An entry at the version and tap ``_rec`` records."""
    return {**_entry(kind, name), "version": "1.2.3", **over}


def _twice(monkeypatch, kind: str, rel: str) -> list[str]:
    """``acme/kit`` ships ``x`` as two different items, ``rel`` one of them.

    Returns the specs :func:`catalog.find` was asked for.
    """
    asked: list[str] = []
    rows = [{**_same(kind, rel_dir="x"), "description": "the top one"},
            {**_same(kind, rel_dir=rel), "description": "the other one"}]

    def find(spec):
        asked.append(spec)
        return rows
    monkeypatch.setattr(catalog, "find", find)
    return asked


class TestSameVersionIsANoOp:
    """Installing what is already installed, at the same version from the same
    tap, raises :class:`AlreadyInstalled` — the refusal's own words, in
    the subclass `boost install` and MCP `boost_install` report as a no-op.
    Every other "already installed" stays a plain :class:`BoostError`."""

    def test_a_user_skill_at_the_same_version(self, sandbox):
        lockfile.set_entry("skill", "x", _rec("acme/kit"))
        with pytest.raises(AlreadyInstalled) as ei:
            store.check_existing(_same())
        assert ei.value.message == "x is already installed (v1.2.3)"
        assert ei.value.hint == ("`boost reinstall x` to force, `boost update` "
                                 "to upgrade")
        assert (ei.value.name, ei.value.version) == ("x", "1.2.3")
        assert ei.value.wrap is False

    def test_a_different_version_is_still_a_refusal(self, sandbox):
        lockfile.set_entry("skill", "x", _rec("acme/kit"))
        with pytest.raises(BoostError) as ei:
            store.check_existing(_entry())            # catalog has 2.0.0
        assert type(ei.value) is BoostError
        assert "`boost update` to upgrade" in (ei.value.hint or "")

    def test_force_still_returns_the_record(self, sandbox):
        lockfile.set_entry("skill", "x", _rec("acme/kit"))
        assert store.check_existing(_same(), force=True)["version"] == "1.2.3"

    def test_a_pin_is_still_a_refusal(self, sandbox):
        lockfile.set_entry("skill", "x", _rec("acme/kit", pinned=True))
        with pytest.raises(BoostError) as ei:
            store.check_existing(_same())
        assert type(ei.value) is BoostError
        assert ei.value.message == "x is pinned"

    def test_another_tap_is_still_a_refusal(self, sandbox):
        lockfile.set_entry("skill", "x", _rec("zed/kit"))
        with pytest.raises(BoostError) as ei:
            store.check_existing(_same())
        assert type(ei.value) is BoostError
        assert "from zed/kit, not acme/kit" in ei.value.message

    @pytest.mark.parametrize("kind", ["rule", "workflow"])
    def test_a_rule_or_workflow_at_the_same_version(self, sandbox, kind):
        lockfile.set_entry(kind, "x", _rec("acme/kit", scope="user"))
        with pytest.raises(AlreadyInstalled) as ei:
            store.check_existing(_same(kind))
        assert ei.value.message == "x is already installed"
        assert ei.value.hint == "`boost reinstall x` to force"

    @pytest.mark.parametrize("kind", ["rule", "workflow"])
    def test_a_rule_or_workflow_from_another_tap_is_a_refusal(self, sandbox,
                                                              kind):
        lockfile.set_entry(kind, "x", _rec("zed/kit", scope="user"))
        with pytest.raises(BoostError) as ei:
            store.check_existing(_same(kind))
        assert type(ei.value) is BoostError
        # Not `boost reinstall x`: it reinstalls the copy the lock records,
        # which is zed/kit's — the skill branch's words, for the same reason.
        assert ei.value.message == "x is already installed from zed/kit, not acme/kit"
        assert ei.value.hint == "`boost install acme/kit:x --force` to replace it"
        assert ei.value.wrap is True

    @pytest.mark.parametrize("kind", ["rule", "workflow"])
    def test_a_project_rule_or_workflow_from_another_tap_keeps_local(
            self, sandbox, tmp_path, monkeypatch, kind):
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        base = scopes.resolve_base(scopes.SCOPE_PROJECT)
        lockfile.set_entry(kind, "x", _rec("zed/kit", scope="project",
                                           base=str(base)))
        with pytest.raises(BoostError) as ei:
            store.check_existing(_same(kind), scope=scopes.SCOPE_PROJECT,
                                 base=repo)
        assert type(ei.value) is BoostError
        assert ei.value.message == "x is already installed from zed/kit, not acme/kit"
        assert ei.value.hint == ("`boost install acme/kit:x --local --force` "
                                 "to replace it")

    @pytest.mark.parametrize("kind", ["skill", "rule", "workflow"])
    @pytest.mark.parametrize("local", [False, True])
    def test_a_tap_shipping_it_twice_gets_the_path(self, sandbox, tmp_path,
                                                   monkeypatch, kind, local):
        # Without `--path` the hint's command answers "'x' matches 2
        # different … in acme/kit", whose own retry leads back here.
        asked = _twice(monkeypatch, kind, "deep/x")
        repo = tmp_path / "proj"
        kw: dict = {}
        if local:
            (repo / ".git").mkdir(parents=True)
            monkeypatch.chdir(repo)
            kw = {"scope": scopes.SCOPE_PROJECT, "base": repo}
            rec = _rec("zed/kit", scope="project",
                       base=str(scopes.resolve_base(scopes.SCOPE_PROJECT)))
            if kind == "skill":
                projectlock.set_skill(repo, "x", rec)
            else:
                lockfile.set_entry(kind, "x", rec)
        else:
            lockfile.set_entry(kind, "x", _rec("zed/kit", scope="user"))
        with pytest.raises(BoostError) as ei:
            store.check_existing(_same(kind, rel_dir="deep/x"), **kw)
        assert ei.value.hint == (
            "`boost install acme/kit:x --path deep/x%s --force` to replace it"
            % (" --local" if local else ""))
        assert asked == ["acme/kit:x"]

    @pytest.mark.parametrize("rel, quoted", [
        (".", "."),            # a copy at the tap root
        ("my x", None),        # pasted into a shell: quoted for this one
    ])
    def test_the_path_is_named_as_it_must_be_typed(self, sandbox, monkeypatch,
                                                   rel, quoted):
        _twice(monkeypatch, "workflow", rel)
        lockfile.set_entry("workflow", "x", _rec("zed/kit", scope="user"))
        with pytest.raises(BoostError) as ei:
            store.check_existing(_same("workflow", rel_dir=rel))
        # 'my x' on POSIX, "my x" on Windows (util.shell_arg), asked at run
        # time so the expectation follows the platform the test runs on.
        shown = quoted or util.shell_arg(rel)
        assert shown != rel or rel == "."
        assert ei.value.hint == ("`boost install acme/kit:x --path %s --force`"
                                 " to replace it" % shown)

    @pytest.mark.parametrize("rows", ["one", "identical", "no-rel-dir"])
    def test_no_path_when_the_name_alone_resolves(self, sandbox, monkeypatch,
                                                  rows):
        # A vendored copy that renders identically collapses to one
        # (`catalog.distinct_candidates`), so the name alone resolves; and
        # an entry with no directory has none to name.
        a = {**_same("skill", rel_dir="skills/x"), "description": "a"}
        found = {"one": [a],
                 "identical": [a, {**a, "rel_dir": "deep/skills/x"}],
                 "no-rel-dir": [a, {**a, "description": "b"}]}[rows]
        monkeypatch.setattr(catalog, "find", lambda spec: found)
        lockfile.set_entry("skill", "x", _rec("zed/kit"))
        entry = ({**a, "rel_dir": ""} if rows == "no-rel-dir" else a)
        with pytest.raises(BoostError) as ei:
            store.check_existing(entry)
        assert ei.value.hint == "`boost install acme/kit:x --force` to replace it"

    @pytest.mark.parametrize("kind", ["rule", "workflow"])
    def test_a_tapless_rule_or_workflow_keeps_the_reinstall_hint(
            self, sandbox, kind):
        # Only two taps both spelled out can be told apart (`_other_tap`).
        lockfile.set_entry(kind, "x", _rec("", scope="user"))
        with pytest.raises(BoostError) as ei:
            store.check_existing(_same(kind))
        assert ei.value.message == "x is already installed"
        assert ei.value.hint == "`boost reinstall x` to force"

    def test_a_project_skill_at_the_same_version(self, sandbox, tmp_path,
                                                 monkeypatch):
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        projectlock.set_skill(repo, "x", _rec("acme/kit"))
        with pytest.raises(AlreadyInstalled) as ei:
            store.check_existing(_same(), scope=scopes.SCOPE_PROJECT,
                                 base=repo)
        assert ei.value.message == ("x is already installed in this project "
                                    "(v1.2.3)")
        assert ei.value.hint == "`boost reinstall x --local` to force"
        with pytest.raises(BoostError) as ei2:
            store.check_existing(_entry(), scope=scopes.SCOPE_PROJECT,
                                 base=repo)
        assert type(ei2.value) is BoostError


class TestSameInstall:
    def test_same_version_and_tap(self):
        assert store.same_install(_same(), _rec("acme/kit")) is True

    def test_a_different_version(self):
        assert store.same_install(_entry(), _rec("acme/kit")) is False

    def test_versions_compare_as_text(self):
        assert store.same_install(_same(version=2), {"tap": "acme/kit",
                                                     "version": "2"}) is True

    @pytest.mark.parametrize("want,have", [(None, "1.2.3"), ("1.2.3", None),
                                           (None, None)])
    def test_a_missing_version_is_never_a_match(self, want, have):
        assert store.same_install({"name": "x", "tap": "acme/kit",
                                   "version": want},
                                  {"tap": "acme/kit", "version": have}) is False

    def test_another_tap(self):
        assert store.same_install(_same(), _rec("zed/kit")) is False

    def test_a_side_without_a_tap_is_not_another_tap(self):
        assert store.same_install(_same(tap=None), _rec("zed/kit")) is True


class TestAnUndeclaredVersionIsUnknown:
    """``catalog.UNDECLARED_VERSION`` is what the scanner writes when the
    frontmatter names no version, so two of them say nothing about whether
    the bodies agree — only a recorded content digest does."""

    U = "0.0.0"

    def _pair(self, have_content, want_content):
        entry = {"name": "x", "tap": "acme/kit", "version": self.U,
                 "content": want_content}
        rec = {"tap": "acme/kit", "version": self.U}
        if have_content is not None:
            rec["content"] = have_content
        return entry, rec

    def test_the_constant_is_the_scanners(self):
        from boost_cli.core import catalog
        assert catalog.UNDECLARED_VERSION == self.U

    def test_different_content_is_not_the_same(self):
        assert store.same_install(*self._pair("aaa", "bbb")) is False

    def test_an_equal_digest_is_the_same(self):
        assert store.same_install(*self._pair("aaa", "aaa")) is True

    def test_a_missing_digest_is_not_the_same(self):
        assert store.same_install(*self._pair(None, "aaa")) is False

    def test_two_missing_digests_are_not_the_same(self):
        assert store.same_install(*self._pair(None, None)) is False

    def test_two_empty_digests_are_not_the_same(self):
        assert store.same_install(*self._pair("", "")) is False

    def test_a_declared_version_needs_no_digest(self):
        entry, rec = self._pair(None, "aaa")
        entry["version"] = rec["version"] = "1.0.0"
        assert store.same_install(entry, rec) is True

    def test_another_tap_loses_even_with_an_equal_digest(self):
        entry, rec = self._pair("aaa", "aaa")
        rec["tap"] = "zed/kit"
        assert store.same_install(entry, rec) is False

    def test_check_existing_refuses_an_undeclared_reinstall(self, sandbox):
        lockfile.set_entry("skill", "x", {"tap": "acme/kit",
                                          "version": self.U})
        with pytest.raises(BoostError) as ei:
            store.check_existing({**self._pair(None, "aaa")[0],
                                  "kind": "skill"})
        assert type(ei.value) is BoostError
        assert ei.value.message == "x is already installed (v0.0.0)"


class TestRequestChanges:
    """A same-version re-install is a no-op only when the request asks for
    nothing the lock row lacks: another agent set, or another --as-skill."""

    def test_no_flags_change_nothing(self):
        assert store.request_changes(_rec("acme/kit", agents=["cursor"])) is False

    def test_the_recorded_agent_set_again_changes_nothing(self):
        rec = _rec("acme/kit", agents=["cursor", "windsurf"])
        assert store.request_changes(rec, ["windsurf", "cursor"]) is False

    def test_a_declared_set_again_changes_nothing(self):
        rec = _rec("acme/kit", only_agents=["cursor"], agents=["cursor"])
        assert store.request_changes(rec, ["cursor"]) is False

    def test_another_agent_is_a_change(self):
        rec = _rec("acme/kit", only_agents=["cursor"], agents=["cursor"])
        assert store.request_changes(rec, ["codex"]) is True

    def test_a_subset_is_a_change(self):
        rec = _rec("acme/kit", agents=["cursor", "windsurf"])
        assert store.request_changes(rec, ["cursor"]) is True

    def test_any_explicit_set_differs_from_every_agent(self):
        # A rule that records an undeclared install: every agent.
        rec = _rec("acme/kit", only_agents=None)
        assert store.preserved_agent_scope(None, rec) is None
        assert store.request_changes(rec, ["cursor"]) is True

    def test_the_recorded_as_skill_again_changes_nothing(self):
        assert store.request_changes(_rec("acme/kit", as_skill=False),
                                     as_skill=False) is False

    def test_another_as_skill_is_a_change(self):
        assert store.request_changes(_rec("acme/kit", as_skill=False),
                                     as_skill=True) is True

    def test_as_skill_absent_from_the_row_follows_the_config(self, sandbox):
        # workflows_as_skills defaults on, so --as-skill asks for nothing new.
        assert store.request_changes(_rec("acme/kit"), as_skill=True) is False
        assert store.request_changes(_rec("acme/kit"), as_skill=False) is True


class TestARequestThatAddsSomethingIsARefusal:
    """check_existing threads the request through, so the no-op is decided on
    what was asked as well as what is installed."""

    def test_a_user_skill_with_another_agent(self, sandbox):
        lockfile.set_entry("skill", "x", _rec("acme/kit", agents=["cursor"]))
        with pytest.raises(BoostError) as ei:
            store.check_existing(_same(), only_agents=["codex"])
        assert type(ei.value) is BoostError
        assert ei.value.message == "x is already installed (v1.2.3)"
        assert ei.value.hint == ("`boost install acme/kit:x --agent cursor "
                                 "--agent codex --force` to apply it")
        with pytest.raises(AlreadyInstalled):
            store.check_existing(_same(), only_agents=["cursor"])

    def test_another_version_keeps_the_generic_hint(self, sandbox):
        # Not the same install: the request's flags are not the obstacle.
        lockfile.set_entry("skill", "x", _rec("acme/kit", agents=["cursor"]))
        with pytest.raises(BoostError) as ei:
            store.check_existing(_entry(), only_agents=["codex"])
        assert ei.value.hint == ("`boost reinstall x` to force, `boost update` "
                                 "to upgrade")

    def test_a_project_skill_with_another_agent(self, sandbox, tmp_path,
                                                monkeypatch):
        repo = tmp_path / "proj"
        (repo / ".git").mkdir(parents=True)
        monkeypatch.chdir(repo)
        projectlock.set_skill(repo, "x", _rec("acme/kit", agents=["cursor"]))
        with pytest.raises(BoostError) as ei:
            store.check_existing(_same(), scope=scopes.SCOPE_PROJECT,
                                 base=repo, only_agents=["codex"])
        assert type(ei.value) is BoostError
        assert ei.value.hint == ("`boost install acme/kit:x --agent cursor "
                                 "--agent codex --local --force` to apply it")

    @pytest.mark.parametrize("kind", ["rule", "workflow"])
    def test_a_rule_or_workflow_with_another_agent(self, sandbox, kind):
        lockfile.set_entry(kind, "x", _rec("acme/kit", scope="user",
                                           only_agents=["cursor"]))
        with pytest.raises(BoostError) as ei:
            store.check_existing(_same(kind), only_agents=["codex"])
        assert type(ei.value) is BoostError
        assert ei.value.message == "x is already installed"
        assert ei.value.hint == ("`boost install acme/kit:x --agent cursor "
                                 "--agent codex --force` to apply it")

    def test_a_workflow_with_another_as_skill(self, sandbox):
        lockfile.set_entry("workflow", "x", _rec("acme/kit", scope="user",
                                                 as_skill=False))
        with pytest.raises(BoostError) as ei:
            store.check_existing(_same("workflow"), as_skill=True)
        assert type(ei.value) is BoostError
        assert ei.value.hint == ("`boost install acme/kit:x --as-skill "
                                 "--force` to apply it")
        with pytest.raises(AlreadyInstalled):
            store.check_existing(_same("workflow"), as_skill=False)

    def test_as_skill_is_a_workflows_alone(self, sandbox):
        lockfile.set_entry("rule", "x", _rec("acme/kit", scope="user",
                                             as_skill=False))
        with pytest.raises(AlreadyInstalled):
            store.check_existing(_same("rule"), as_skill=True)


class TestChangedRequestHint:
    @pytest.mark.parametrize("width", [20, 80])
    @pytest.mark.parametrize("value", [
        "skills/a  b & c", "skills/a`b`c`d`e & f", "skills/a**b**c**d**e & f",
    ])
    def test_windows_argument_list_survives_the_cli_renderer(
            self, monkeypatch, capsys, width, value):
        monkeypatch.setenv("NO_COLOR", "1")
        monkeypatch.setattr(output, "term_width", lambda default=80, stream=None: width)
        with monkeypatch.context() as patch:
            patch.setattr(util.sys, "platform", "win32")
            hint = store.changed_request_hint(
                {"name": "x", "tap": "acme/kit", "rel_dir": value}, ["a  b"], True, scopes.SCOPE_PROJECT)
        output.err("already installed", hint=hint)
        rendered = capsys.readouterr().err
        assert "not an executable command" in " ".join(rendered.split())
        encoded = next(line.strip() for line in rendered.splitlines() if line.lstrip().startswith("["))
        assert json.loads(encoded) == [
            "boost", "install", "acme/kit:x", "--path", value,
            "--agent", "a  b", "--as-skill", "--local", "--force"]

    @pytest.mark.parametrize("value", [
        "x&y", "x|y", "x(y)", "$HOME", "%PATH%", 'x"y', "x'y",
        "x`y", "x;y", "x<y", "x>y", "x^y", "x!y", "x,y", "@args",
        "x\ty", "x\ny", "x\ry", "x\x00y", "x\x7fy", r"x\y", "café",
    ])
    def test_windows_unsafe_path_is_a_literal_argument_list(
            self, monkeypatch, value):
        e = {"name": "x", "tap": "acme/kit", "rel_dir": value}
        rec = _rec("acme/kit", only_agents=["cursor"], agents=["cursor"])
        with monkeypatch.context() as patch:
            patch.setattr(util.sys, "platform", "win32")
            hint = store.changed_request_hint(
                e, ["windsurf", "cursor"], False, scopes.SCOPE_PROJECT, rec)
        assert hint.startswith("ARGUMENT LIST (JSON; not an executable command):\n")
        label, encoded, instruction = hint.splitlines()
        assert label == "ARGUMENT LIST (JSON; not an executable command):"
        assert instruction == "Quote each argument for your chosen shell before running it."
        assert json.loads(encoded) == [
            "boost", "install", "acme/kit:x", "--path", value,
            "--agent", "cursor", "--agent", "windsurf",
            "--no-as-skill", "--local", "--force"]

    @pytest.mark.parametrize("field", ["tap", "name", "rel_dir", "agent", "recorded_agent"])
    @pytest.mark.parametrize("as_skill,flag", [(None, []), (True, ["--as-skill"]), (False, ["--no-as-skill"])])
    @pytest.mark.parametrize("scope,local", [(scopes.SCOPE_USER, []), (scopes.SCOPE_PROJECT, ["--local"])])
    def test_windows_argument_list_preserves_every_field_and_flag(
            self, monkeypatch, field, as_skill, flag, scope, local):
        value = 'x & "$HOME%PATH%`\t\\@args'
        e = {"name": "x", "tap": "acme/kit", "rel_dir": "skills/x"}
        requested, recorded = "windsurf", "cursor"
        if field in e:
            e[field] = value
        elif field == "agent":
            requested = value
        else:
            recorded = value
        rec = _rec("acme/kit", only_agents=[recorded], agents=[recorded])
        with monkeypatch.context() as patch:
            patch.setattr(util.sys, "platform", "win32")
            hint = store.changed_request_hint(e, [requested], as_skill, scope, rec)
        label, encoded, instruction = hint.splitlines()
        assert label == "ARGUMENT LIST (JSON; not an executable command):"
        assert instruction == "Quote each argument for your chosen shell before running it."
        assert json.loads(encoded) == [
            "boost", "install", f"{e['tap']}:{e['name']}", "--path", e["rel_dir"],
            "--agent", recorded, "--agent", requested, *flag, *local, "--force"]

    def test_posix_keeps_shell_quoting_for_special_values(self, monkeypatch):
        import shlex
        value = 'skills/x & "$HOME%PATH%`\\@args'
        e = {"name": "x", "tap": "acme/kit", "rel_dir": value}
        with monkeypatch.context() as patch:
            patch.setattr(util.sys, "platform", "linux")
            hint = store.changed_request_hint(e, ["a b"], True, scopes.SCOPE_PROJECT)
        cmd = re.fullmatch(r"`(.*)` to apply it", hint).group(1)
        assert shlex.split(cmd) == [
            "boost", "install", "acme/kit:x", "--path", value,
            "--agent", "a b", "--as-skill", "--local", "--force"]

    @pytest.mark.parametrize("platform", ["linux", "win32"])
    def test_every_flag_in_order(self, monkeypatch, platform):
        e = {"name": "x", "tap": "acme/kit", "rel_dir": "skills/x"}
        with monkeypatch.context() as patch:
            patch.setattr(util.sys, "platform", platform)
            hint = store.changed_request_hint(
                e, ["cursor", "a b"], False, scopes.SCOPE_PROJECT)
        agent = '"a b"' if platform == "win32" else "'a b'"
        assert hint == (
            "`boost install acme/kit:x --path skills/x --agent cursor "
            f"--agent {agent} --no-as-skill --local --force` to apply it")

    def test_bare_user_scope(self):
        assert store.changed_request_hint({"name": "x"}, None, None) == (
            "`boost install x --force` to apply it")

    def test_the_hint_adds_to_the_recorded_agents(self):
        e = {"name": "x", "tap": "acme/kit"}
        rec = _rec("acme/kit", only_agents=["cursor"], agents=["cursor"])
        assert store.changed_request_hint(e, ["windsurf", "cursor"], None,
                                          existing=rec) == (
            "`boost install acme/kit:x --agent cursor --agent windsurf "
            "--force` to apply it")

    def test_a_record_of_every_agent_keeps_the_requested_set(self):
        rec = _rec("acme/kit", only_agents=None)
        assert store.changed_request_hint({"name": "x"}, ["cursor"], None,
                                          existing=rec) == (
            "`boost install x --agent cursor --force` to apply it")

    def test_a_path_with_a_space_is_one_argument(self):
        import shlex
        e = {"name": "x y", "tap": "acme/kit", "rel_dir": "my skills/x y"}
        hint = store.changed_request_hint(e, ["cursor"], None)
        cmd = re.fullmatch(r"`(.*)` to apply it", hint).group(1)
        assert shlex.split(cmd) == ["boost", "install", "acme/kit:x y",
                                    "--path", "my skills/x y",
                                    "--agent", "cursor", "--force"]


class TestInstallSpelling:
    def test_safe_spellings_are_unchanged(self):
        assert store.install_spelling("acme/kit", "x", "skills/x") == (
            "boost install acme/kit:x --path skills/x")
        assert store.install_spelling(None, "x") == "boost install x"
        assert store.install_spelling("acme/kit", "x", ".") == (
            "boost install acme/kit:x")

    def test_spaces_are_quoted(self):
        import shlex
        cmd = store.install_spelling("acme/kit", "x", "a dir/x")
        assert shlex.split(cmd) == ["boost", "install", "acme/kit:x",
                                    "--path", "a dir/x"]
