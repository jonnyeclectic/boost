# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Specs people paste into the readers: `owner/repo@skill`, an untapped
`owner/repo:skill`, and a repository URL.

`boost install anthropics/skills@pdf` worked while `boost cat` and `boost
info` of the same spelling answered "no skill named
'anthropics/skills@pdf'", so the read-before-install step failed for exactly
the spec skills.sh prints. An untapped qualifier answered "no tap named
'obra/superpowers'" with no next step, and a pasted URL answered "no tap named
'https'". The readers only hint: they must never tap or clone.
"""
from __future__ import annotations

import json

import pytest

from boost_cli.commands import configuration, info
from boost_cli.core import (
    catalog,
    config,
    installplan,
    paths,
    registry,
    util,
)
from boost_cli.errors import BoostError

REPO = "acme/widgets"


def _fake_taps(*specs):
    """Configured taps with pre-baked caches, no git clone at all."""
    paths.ensure_dirs()
    cfg = config.load()
    cfg["taps"] = [{"name": n, "url": "https://example.test/" + n,
                    "curated": False} for n, _ in specs]
    config.save(cfg)
    for n, names in specs:
        rows = [{"name": s, "description": "", "version": "1.0.0", "tap": n,
                 "curated": False, "rel_dir": s, "skill_md": s + "/SKILL.md",
                 "meta": {}} for s in names]
        registry.Tap(name=n, url="").cache_file.write_text(
            json.dumps({"skills": rows}), encoding="utf-8")


def _miss(name):
    with pytest.raises(BoostError) as ei:
        catalog.resolve_one(name)
    return ei.value


def _tap_hint(repo, spec):
    return ("`boost tap %s` first, then run this again (`boost install %s` "
            "offers to tap it for you)" % (repo, spec))


def _url_hint(target):
    return ("`boost tap %s` if that repository is not tapped yet, then name "
            "an item from it as tap:name" % target)


class TestIsUrl:
    @pytest.mark.parametrize("spec", [
        "https://github.com/obra/superpowers", "http://x/y", "ssh://git@h/o/r",
        "file:///srv/repo", "git+ssh://h/r", "git@github.com:obra/sp.git"])
    def test_a_url(self, spec):
        assert registry.is_url(spec) is True

    @pytest.mark.parametrize("spec", [
        "obra/superpowers", "obra/superpowers:writing-plans", "brainstorming",
        "a:b", "git:x", "1http://x", "x git@h:o/r", "", "github.com/o/r"])
    def test_not_a_url(self, spec):
        assert registry.is_url(spec) is False


class TestUntappedQualifierHint:
    def test_a_repo_shaped_qualifier_gets_the_tap_step(self, sandbox):
        _fake_taps(("owner/repo", ["brainstorming"]))
        err = _miss("obra/superpowers:writing-plans")
        assert err.message == "no tap named 'obra/superpowers'"
        assert err.hint == _tap_hint("obra/superpowers",
                                     "obra/superpowers:writing-plans")

    def test_it_follows_the_shipped_by_hint(self, sandbox):
        _fake_taps(("owner/repo", ["brainstorming"]))
        err = _miss("obra/superpowers:brainstorming")
        assert err.hint == ("'brainstorming' is shipped by: owner/repo; "
                            + _tap_hint("obra/superpowers",
                                        "obra/superpowers:brainstorming"))

    def test_dots_dashes_and_underscores_are_repo_shaped(self, sandbox):
        _fake_taps(("owner/repo", ["brainstorming"]))
        assert _miss("my.org/re_po-2:x").hint == _tap_hint(
            "my.org/re_po-2", "my.org/re_po-2:x")

    def test_the_spec_it_suggests_is_quoted_for_the_shell(self, sandbox):
        _fake_taps(("owner/repo", ["brainstorming"]))
        quoted = util.shell_arg("acme/widgets:a b")
        assert quoted != "acme/widgets:a b"
        assert _miss("acme/widgets:a b").hint == _tap_hint("acme/widgets",
                                                           quoted)

    @pytest.mark.parametrize("name", [
        "nosuch:ghost", "./x:y", "../etc:x", "a/b/c:x", "a b/c:x",
        "acme/widgets:", "/x:y", "x/:y"])
    def test_anything_else_keeps_no_hint(self, sandbox, name):
        _fake_taps(("owner/repo", ["brainstorming"]))
        assert _miss(name).hint is None

    @pytest.mark.parametrize("qualifier, bare", [
        ("nosuch", "x"), ("acme/widgets", ""), ("../etc", "x")])
    def test_no_hint_is_none_not_empty(self, qualifier, bare):
        assert catalog._untapped_qualifier_hint(qualifier, bare) is None

    @pytest.mark.parametrize("name", [
        "acme/widgets:x", "my.org/re_po-2:x", "nosuch:ghost", "./x:y",
        "../etc:x", "a/b/c:x", "a b/c:x", "acme/widgets:", "/x:y", "x/:y",
        "../x:y", "..:x"])
    def test_it_hints_exactly_when_install_would_offer_the_tap(
            self, sandbox, name):
        # The resolver and `boost install` judge "an untapped repository"
        # separately (catalog cannot import installplan), so they are held
        # to one answer here.
        _fake_taps(("owner/repo", ["brainstorming"]))
        offered = installplan.untapped_repo(name) is not None
        hinted = "`boost tap " in (_miss(name).hint or "")
        assert hinted is offered


class TestUrlName:
    @pytest.mark.parametrize("url", [
        "https://github.com/obra/superpowers",
        "git@github.com:obra/superpowers.git",
        "ssh://git@example.com/team/skills.git"])
    def test_a_url_is_named_as_one_with_the_tap_step(self, sandbox, url):
        _fake_taps(("owner/repo", ["brainstorming"]))
        err = _miss(url)
        assert err.message == "%r is a URL, not an item name" % url
        assert err.hint == _url_hint(url)

    @pytest.mark.parametrize("url", [
        "https://github.com/obra/superpowers/tree/main/skills/writing-plans",
        "https://github.com/obra/superpowers/blob/main/README.md"])
    def test_a_url_into_a_repo_is_not_echoed_as_a_tap_spec(self, sandbox,
                                                            url):
        # `boost tap` of a tree/blob URL clones it verbatim and fails; the
        # owner/repo mapping is a separate change.
        _fake_taps(("owner/repo", ["brainstorming"]))
        assert _miss(url).hint == _url_hint("OWNER/REPO")

    def test_a_url_is_quoted_for_the_shell(self, sandbox):
        _fake_taps(("owner/repo", ["brainstorming"]))
        url = "https://example.com/a b"
        assert util.shell_arg(url) != url
        assert _miss(url).hint == _url_hint(util.shell_arg(url))

    def test_with_no_taps_at_all(self, sandbox):
        err = _miss("https://github.com/obra/superpowers")
        assert err.hint == _url_hint("https://github.com/obra/superpowers")

    @pytest.mark.parametrize(("spec", "repo"), [
        ("https://github.com/obra/superpowers:writing-plans",
         "https://github.com/obra/superpowers"),
        ("git@github.com:obra/superpowers.git:writing-plans",
         "git@github.com:obra/superpowers.git")])
    def test_a_url_with_an_item_after_it_names_only_the_repository(
            self, sandbox, spec, repo):
        # `boost tap <the whole spec>` would clone a repository named
        # "superpowers:writing-plans", which does not exist.
        _fake_taps(("owner/repo", ["brainstorming"]))
        assert _miss(spec).hint == _url_hint(repo)

    @pytest.mark.parametrize("url", [
        "https://example.com:8443/team/skills",
        "git@github.com:obra/superpowers.git",
        "https://github.com/obra/superpowers"])
    def test_a_port_or_a_scp_path_is_not_read_as_an_item(self, sandbox, url):
        _fake_taps(("owner/repo", ["brainstorming"]))
        assert _miss(url).hint == _url_hint(url)


@pytest.fixture
def widgets(sandbox, fixture_tap_src, monkeypatch):
    """The fixture repo tapped as `acme/widgets`; any later tap is a bug."""
    real = registry.parse_spec
    monkeypatch.setattr(registry, "parse_spec", lambda spec: (
        (REPO, str(fixture_tap_src)) if spec == REPO else real(spec)))
    catalog.rebuild_tap(registry.add(REPO))

    def refuse(*_a, **_k):
        raise AssertionError("a reader tapped a repository")
    monkeypatch.setattr(registry, "add", refuse)
    monkeypatch.setattr(registry, "add_many", refuse)
    return fixture_tap_src


def _taps():
    return [t.name for t in registry.list_taps()]


class TestReadersAcceptTheNpxSpelling:
    def test_cat(self, widgets, capsys):
        assert info.cmd_cat([REPO + "@brainstorming", "--raw"]) == 0
        assert "name: brainstorming" in capsys.readouterr().out

    def test_info(self, widgets, capsys):
        assert info.cmd_info([REPO + "@brainstorming", "--json"]) == 0
        card = json.loads(capsys.readouterr().out)
        assert (card["name"], card["tap"]) == ("brainstorming", REPO)

    def test_preview(self, widgets, capsys):
        assert info.cmd_preview([REPO + "@brainstorming"]) == 0
        assert capsys.readouterr().out.strip()

    def test_deps(self, widgets, capsys):
        assert info.cmd_deps([REPO + "@jira-integration", "--json"]) in (0, 1)
        report = json.loads(capsys.readouterr().out)
        assert [r["name"] for r in report["requires"]] == ["commit-messages"]

    def test_deps_with_no_name_still_checks_everything(self, widgets):
        assert info.cmd_deps([]) == 0

    def test_mcp_info(self, widgets):
        text, err = configuration._tool_info({"name": REPO + "@brainstorming"})
        assert err is False
        lines = text.splitlines()
        assert (lines[0], lines[2]) == ("name: %s:brainstorming" % REPO,
                                        "tap: " + REPO)

    def test_mcp_read(self, widgets):
        text, err = configuration._tool_read({"name": REPO + "@brainstorming"})
        assert err is False and "name: brainstorming" in text


class TestReadersNeverTap:
    @pytest.mark.parametrize("cmd", [info.cmd_cat, info.cmd_info,
                                     info.cmd_preview, info.cmd_deps])
    def test_an_untapped_repo_is_a_hint(self, widgets, cmd):
        with pytest.raises(BoostError) as ei:
            cmd(["obra/superpowers@writing-plans"])
        assert ei.value.message == "no tap named 'obra/superpowers'"
        assert ei.value.hint == _tap_hint("obra/superpowers",
                                          "obra/superpowers:writing-plans")
        assert _taps() == [REPO]

    @pytest.mark.parametrize("cmd", [info.cmd_cat, info.cmd_info,
                                     info.cmd_preview, info.cmd_deps])
    def test_a_url_is_a_hint(self, widgets, cmd):
        url = "https://github.com/obra/superpowers"
        with pytest.raises(BoostError) as ei:
            cmd([url])
        assert ei.value.message == "%r is a URL, not an item name" % url
        assert _taps() == [REPO]

    def test_mcp_read_untapped(self, widgets):
        with pytest.raises(BoostError) as ei:
            configuration._tool_read({"name": "obra/superpowers@writing-plans"})
        assert ei.value.message == "no tap named 'obra/superpowers'"
        assert _taps() == [REPO]
