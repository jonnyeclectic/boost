# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""A frontmatter name the catalog had to slug is one name to every command.

`c++-helper` is catalogued as `c--helper` (``+`` is not a path component
character). `boost install c++-helper` found it through the catalog alias and
copied it to `c--helper` without a word; `boost info c++-helper` then said
"invalid skill name" and `boost uninstall c++-helper` said "not installed".
"""
from __future__ import annotations

import json
import subprocess

import pytest

from boost_cli.core import catalog, paths, store

NOTE = "  using name 'c--helper' (from 'c++-helper')\n"


def _git_tap(root):
    skill = root / "skills" / "c++-helper" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: c++-helper\ndescription: Help with C++ "
                     "templates.\n---\n\nUse RAII.\n", encoding="utf-8")
    for argv in (("git", "init", "-q"),
                 ("git", "config", "user.email", "t@boost.test"),
                 ("git", "config", "user.name", "T"),
                 ("git", "add", "-A"), ("git", "commit", "-qm", "x")):
        subprocess.run(argv, cwd=root, check=True, capture_output=True)
    return root


@pytest.fixture()
def cpp_tap(boost, tmp_path):
    boost("tap", _git_tap(tmp_path / "cpp-tap"))


def test_install_info_uninstall_all_take_the_frontmatter_spelling(boost, cpp_tap):
    r = boost("install", "c++-helper")
    assert r.err.startswith(NOTE) and r.err.count("using name") == 1
    assert (paths.store_dir() / "c--helper" / "SKILL.md").is_file()

    r = boost("info", "c++-helper", "--json")
    assert r.err == NOTE
    data = json.loads(r.out)
    assert (data["name"], data["installed"]["tap"]) == ("c--helper", "cpp-tap")

    r = boost("uninstall", "c++-helper", "-y")
    assert r.err.startswith(NOTE) and r.err.count("using name") == 1
    assert not (paths.store_dir() / "c--helper").exists()


def test_info_before_install_resolves_the_alias(boost, cpp_tap):
    r = boost("info", "c++-helper", "--json")
    assert r.err == NOTE
    assert json.loads(r.out)["name"] == "c--helper"


def test_the_slug_itself_needs_no_note(boost, cpp_tap):
    r = boost("install", "c--helper")
    assert "using name" not in r.err
    r = boost("info", "c--helper", "--json")
    assert r.err == ""


def test_addressable_name_follows_only_the_catalog_alias(boost, cpp_tap):
    assert catalog.addressable_name("c++-helper") == "c--helper"
    assert catalog.addressable_name("c--helper") == "c--helper"
    # Never a fresh slug of the input: that would aim `uninstall c+helper`
    # at an unrelated `c-helper`.
    assert catalog.addressable_name("c+helper") == "c+helper"
    assert catalog.addressable_name("../c++-helper") == "../c++-helper"


def test_an_alias_naming_two_slugs_is_left_alone(monkeypatch):
    monkeypatch.setattr(catalog, "find", lambda name: [{"name": "a-1"},
                                                       {"name": "a-2"}])
    assert catalog.addressable_name("a?") == "a?"


def test_installed_name_and_lock_entry_use_the_slug(boost, cpp_tap):
    boost("install", "c++-helper")
    assert store.installed_name("c++-helper") == "c--helper"
    bare, kind, entry = store.resolve_lock_entry("c++-helper")
    assert (bare, kind) == ("c--helper", "skill")
    assert entry is not None


def test_an_unknown_unsafe_name_is_refused_with_its_slug(boost):
    r = boost("info", "x++y", expect=1)
    assert "x++y" in r.err


def test_store_refusal_suggests_the_slug(sandbox):
    from boost_cli.errors import BoostError
    with pytest.raises(BoostError) as exc:
        store.skill_store_dir("c++-helper")
    assert exc.value.message == "invalid skill name 'c++-helper'"
    assert exc.value.hint == ("a name is a-z, A-Z, 0-9, '.', '_' and '-' — "
                              "did you mean 'c--helper'?")
    for bad in ("o/r:x", "a\\b", "a:b", "!!!"):
        with pytest.raises(BoostError) as exc:
            store.skill_store_dir(bad)
        assert exc.value.hint is None, bad


@pytest.mark.parametrize("typed", ["c++-helper", "cpp-tap:c++-helper"])
def test_mcp_info_and_read_find_the_slugged_install(boost, cpp_tap, typed):
    """boost_info and boost_read map the name as `boost info` does, so the
    item just installed as `c--helper` is not reported "installed: no"."""
    from boost_cli.commands import configuration
    boost("install", "c++-helper")
    assert json.loads(boost("info", typed, "--json").out)["installed"]
    for tool in ("boost_info", "boost_read"):
        text, is_err = configuration._mcp_tool(tool, {"name": typed})
        lines = text.splitlines()
        assert is_err is False, (tool, text)
        assert any(ln.startswith("installed: yes") for ln in lines), (tool, text)
    from boost_cli.core import integrity, lockfile
    reach = integrity.reach_line("skill", lockfile.get_skill("c--helper"),
                                 "c--helper")
    assert "claude-code" in reach
    lines = configuration._mcp_tool("boost_info", {"name": typed})[0].splitlines()
    assert "agents: %s" % reach in lines, lines


@pytest.mark.parametrize("typed", ["c++-helper", "cpp-tap:c++-helper"])
def test_cat_and_read_serve_the_same_copy(boost, cpp_tap, typed):
    """`boost cat` maps the name as boost_read and `boost info` do, so all
    three answer from the installed copy, not the tap's current file."""
    from boost_cli.commands import configuration
    boost("install", "c++-helper")
    tap_md = paths.repos_dir() / "cpp-tap" / "skills" / "c++-helper" / "SKILL.md"
    tap_md.write_text(tap_md.read_text(encoding="utf-8") + "Upstream moved.\n",
                      encoding="utf-8")
    cat = boost("cat", typed, "--raw").out
    read = configuration._mcp_tool("boost_read", {"name": typed})[0]
    assert "Use RAII." in cat and "Use RAII." in read
    assert "Upstream moved." not in cat
    assert "Upstream moved." not in read


@pytest.mark.parametrize(("typed", "want"), [
    ("c++-helper", "c--helper"),
    ("cpp-tap:c++-helper", "cpp-tap:c--helper"),
    # A tap that is not configured ships no alias to map.
    ("owner/repo:c++-helper", "owner/repo:c++-helper"),
    ("plain", "plain"),
    ("cpp-tap:plain", "cpp-tap:plain"),
])
def test_addressable_qualified(boost, cpp_tap, typed, want):
    """The bare half is mapped as `addressable_name` maps it; the tap
    qualifier is kept, and a name needing no slug comes back as typed."""
    assert catalog.addressable_qualified(typed) == want


def _tap_of(root, *skills):
    """A git tap shipping ``(directory, frontmatter name, body)`` skills."""
    for d, name, body in skills:
        md = root / "skills" / d / "SKILL.md"
        md.parent.mkdir(parents=True)
        md.write_text("---\nname: %s\ndescription: %s.\n---\n\n%s\n"
                      % (name, body, body), encoding="utf-8")
    for argv in (("git", "init", "-q"),
                 ("git", "config", "user.email", "t@boost.test"),
                 ("git", "config", "user.name", "T"),
                 ("git", "add", "-A"), ("git", "commit", "-qm", "x")):
        subprocess.run(argv, cwd=root, check=True, capture_output=True)
    return root


@pytest.mark.parametrize("installed", [False, True])
def test_an_alias_whose_slug_is_another_items_name_keeps_its_item(
        boost, tmp_path, installed):
    """`name: Code Review` is catalogued as `code-review`, and another tap
    ships a real `code-review`. Mapping the alias onto its slug served the
    other item (or refused the name as ambiguous); the alias names one item,
    and `boost cat` and boost_read keep answering with it."""
    from boost_cli.commands import configuration
    boost("tap", _tap_of(tmp_path / "rev-a", ("code-review", "code-review",
                                              "Tap A reviews.")))
    boost("tap", _tap_of(tmp_path / "rev-b", ("code-review", "Code Review",
                                              "Tap B reviews.")))
    if installed:
        boost("install", "rev-a:code-review")
    r = boost("cat", "Code Review", "--raw", expect=None)
    assert (r.rc, "Tap B reviews." in r.out) == (0, True), r
    assert "Tap A reviews." not in r.out
    text, is_err = configuration._mcp_tool("boost_read", {"name": "Code Review"})
    assert is_err is False and "Tap B reviews." in text, text
    assert "Tap A reviews." not in text


def test_a_qualified_alias_maps_within_its_tap(boost, tmp_path):
    """Two taps ship `name: 日本語`, slugged from their directories to `jp`
    and `japanese`. Across both the alias names two slugs, but `jp-a:日本語`
    names one, so `boost cat` reads its installed copy, not the tap's file."""
    boost("tap", _tap_of(tmp_path / "jp-a", ("jp", "日本語", "Copy A.")))
    boost("tap", _tap_of(tmp_path / "jp-b", ("japanese", "日本語", "Copy B.")))
    boost("install", "jp-a:日本語")
    assert (paths.store_dir() / "jp" / "SKILL.md").is_file()
    tap_md = paths.repos_dir() / "jp-a" / "skills" / "jp" / "SKILL.md"
    tap_md.write_text(tap_md.read_text(encoding="utf-8") + "Upstream moved.\n",
                      encoding="utf-8")
    out = boost("cat", "jp-a:日本語", "--raw").out
    assert "Copy A." in out and "Upstream moved." not in out

