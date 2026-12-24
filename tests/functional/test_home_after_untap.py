# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost home` after the item's tap is untapped.

It printed the bare relative path -- ``skills/brainstorming`` -- with exit 0:
neither a URL nor a file anywhere, while the lock still recorded the tap's URL
and `info` displayed it.
"""
from __future__ import annotations

import json
import shutil

from boost_cli.core import paths


def test_a_local_tap_still_on_disk_prints_the_same_path(boost, installed):
    before = boost("home", "brainstorming", "--print").out
    boost("untap", "fixture-tap", "-y")
    after = boost("home", "brainstorming", "--print").out
    assert after == before
    assert after.strip().endswith("skills/brainstorming")
    assert after.strip() != "skills/brainstorming"


def test_a_tap_dir_that_is_gone_is_an_error(boost, tmp_path, fixture_tap_src):
    tap = tmp_path / "gone-tap"
    shutil.copytree(fixture_tap_src, tap, symlinks=True)
    boost("tap", tap)
    boost("install", "brainstorming")
    boost("untap", "gone-tap", "-y")
    shutil.rmtree(tap)
    r = boost("home", "brainstorming", "--print", expect=1)
    flat = " ".join(r.err.split())
    assert ("brainstorming comes from tap gone-tap, which is no longer "
            "tapped, and %s no longer exists"
            % paths.tilde(tap / "skills" / "brainstorming")) in flat
    assert r.out == ""


def test_a_github_tap_prints_its_page(boost, installed, monkeypatch):
    # The lock records the URL the tap had at install time.
    cfg = json.loads(paths.config_path().read_text(encoding="utf-8"))
    cfg["taps"][0]["url"] = "https://github.com/acme/widgets"
    paths.config_path().write_text(json.dumps(cfg), encoding="utf-8")
    boost("reinstall", "brainstorming")
    boost("untap", "fixture-tap", "-y")
    opened: list[str] = []
    monkeypatch.setattr("boost_cli.commands.info.webbrowser.open",
                        opened.append)
    r = boost("home", "brainstorming", "--print")
    assert r.out.strip() == ("https://github.com/acme/widgets/tree/HEAD/"
                             "skills/brainstorming")
    assert opened == []
