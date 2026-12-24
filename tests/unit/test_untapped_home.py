# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`registry.untapped_home`: where `boost home` points once a tap is untapped.

`home` read only a URL import's ``source_url`` there and printed the bare
``rel`` -- ``skills/solo``, ``rules/python-style.mdc`` -- with exit 0: a path
that exists relative to nothing, while the lock still recorded the tap's URL
and `info` showed it.
"""
from __future__ import annotations

import pytest

from boost_cli.core import paths, registry
from boost_cli.errors import BoostError

GH = "https://github.com/acme/widgets"


@pytest.mark.parametrize("kind,rel,want", [
    ("skill", "skills/solo", GH + "/tree/HEAD/skills/solo"),
    ("rule", "rules/py.mdc", GH + "/blob/HEAD/rules/py.mdc"),
    ("workflow", "commands/r.md", GH + "/blob/HEAD/commands/r.md"),
    ("skill", ".", GH),
])
def test_a_recorded_web_url_is_the_page(kind, rel, want):
    assert registry.untapped_home("x", {"tap": "acme/widgets",
                                        "tap_url": GH}, kind, rel) == want


def test_a_github_ssh_url_is_its_web_page():
    assert registry.untapped_home(
        "x", {"tap": "acme/widgets", "tap_url": "git@github.com:acme/widgets.git"},
        "skill", "skills/x") == GH + "/tree/HEAD/skills/x"


def test_a_local_tap_that_still_exists_is_its_path(tmp_path):
    (tmp_path / "skills" / "solo").mkdir(parents=True)
    entry = {"tap": "fix", "tap_url": str(tmp_path)}
    assert registry.untapped_home("solo", entry, "skill", "skills/solo") == str(
        tmp_path / "skills" / "solo")
    assert registry.untapped_home("solo", entry, "skill", ".") == str(tmp_path)


def test_a_local_tap_that_is_gone_says_so(tmp_path):
    gone = tmp_path / "moved"
    with pytest.raises(BoostError) as e:
        registry.untapped_home("solo", {"tap": "fix", "tap_url": str(gone)},
                               "skill", "skills/solo")
    assert e.value.message == (
        "solo comes from tap fix, which is no longer tapped, and %s no "
        "longer exists" % paths.tilde(gone / "skills" / "solo"))
    assert e.value.hint == ("re-tap the registry from where it is now "
                            "(`boost tap <path>`), or see `boost info solo`")


def test_a_local_item_gone_from_a_tap_dir_that_exists_says_so(tmp_path):
    with pytest.raises(BoostError) as e:
        registry.untapped_home("solo", {"tap": "fix", "tap_url": str(tmp_path)},
                               "skill", "skills/solo")
    assert "no longer exists" in e.value.message


def test_nothing_recorded_names_the_owner_repo_retap():
    with pytest.raises(BoostError) as e:
        registry.untapped_home("house", {"tap": "acme/rules"}, "rule",
                               "rules/house.mdc")
    assert e.value.message == (
        "house comes from tap acme/rules, which is no longer tapped "
        "(it was rules/house.mdc there)")
    assert e.value.hint == "re-tap it with `boost tap acme/rules`"


def test_nothing_recorded_and_no_command_gives_words():
    with pytest.raises(BoostError) as e:
        registry.untapped_home("house", {"tap": "some-tap"}, "rule",
                               "rules/house.mdc")
    assert e.value.hint == ("re-tap some-tap from its original source (its "
                            "URL was not recorded)")


def test_an_ssh_url_with_no_page_points_at_the_retap():
    url = "git@forge.example:acme/widgets.git"
    with pytest.raises(BoostError) as e:
        registry.untapped_home("x", {"tap": "acme/widgets", "tap_url": url},
                               "skill", "skills/x")
    assert e.value.message == (
        "x comes from tap acme/widgets, which is no longer tapped, and %s "
        "has no web page boost can name" % url)
    assert e.value.hint == "re-tap it with `boost tap %s`" % url


def test_a_wheel_url_is_not_a_place_to_point_at():
    # boost's own tap records a `builtin:` URL: no page and no directory, so
    # it is answered like a row that recorded nothing.
    with pytest.raises(BoostError) as e:
        registry.untapped_home("r", {"tap": "boost/builtin",
                                     "tap_url": registry.WHEEL_SCHEME + "boost"},
                               "rule", "r.mdc")
    assert e.value.message == ("r comes from tap boost/builtin, which is no "
                               "longer tapped (it was r.mdc there)")
    assert e.value.hint == ("re-tap boost/builtin from its original source "
                            "(its URL was not recorded)")


def test_a_skill_at_the_tap_root_names_no_path():
    with pytest.raises(BoostError) as e:
        registry.untapped_home("solo", {"tap": "o/r"}, "skill", ".")
    assert e.value.message == "solo comes from tap o/r, which is no longer tapped"
