# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost explain` on a not-installed rule or workflow with no description.

The ``describe`` fallback ran for skills only and the catalogue fallback for
installed items only, so a rule with ``description:`` blank and a body with no
heading and no English always/never line printed nothing to stdout at exit 0
-- a "using the heuristic fallback" warning, then silence -- while `info` and
`search` showed a description for the same item. Installing it made the
description appear, the reverse of what a reader expects.
"""
from __future__ import annotations

import shutil
import subprocess

import pytest

BLANK = ("---\ndescription: \nglobs:\nalwaysApply: false\n---\n\n"
         "- 使用带有推荐的 ESLint 配置\n- 保持代码整洁\n")


@pytest.fixture()
def rule_tap(boost, sandbox, fixture_tap_src, tmp_path):
    dest = tmp_path / "rule-tap"
    shutil.copytree(fixture_tap_src, dest)
    (dest / "rules").mkdir()
    (dest / "rules" / "blank-desc.mdc").write_text(BLANK, encoding="utf-8")
    (dest / "rules" / "empty-rule.mdc").write_text(
        "---\ndescription:\nalwaysApply: false\n---\n", encoding="utf-8")
    (dest / "rules" / "plain.mdc").write_text(
        "---\ndescription: Keep it tidy.\n---\n\n- 保持代码整洁\n",
        encoding="utf-8")
    # Its whole text indented: the frontmatter never parses, and the
    # catalogue's description for it is the literal first line, "---".
    (dest / "commands").mkdir()
    (dest / "commands" / "indented.md").write_text(
        "  ---\n  name: indented\n  description: an SQS expert\n  ---\n\n"
        "  你是一名专家\n", encoding="utf-8")
    for argv in (["add", "-A"], ["commit", "-qm", "rules"]):
        subprocess.run(["git", "-C", str(dest), *argv], check=True,
                       capture_output=True)
    boost("tap", dest)
    return dest


def test_a_blank_description_falls_back_to_what_info_shows(boost, rule_tap):
    info = boost("info", "blank-desc").out
    assert "使用带有推荐的 ESLint 配置" in info
    r = boost("explain", "blank-desc")
    assert r.out.strip() == "- 使用带有推荐的 ESLint 配置"


def test_nothing_to_say_points_at_cat(boost, rule_tap):
    r = boost("explain", "empty-rule")
    assert r.out.strip() == ("nothing to summarise — read it with "
                             "`boost cat empty-rule`")


def test_a_description_of_punctuation_is_not_one(boost, rule_tap):
    r = boost("explain", "indented")
    assert "---" not in r.out
    assert "nothing to summarise — read it with `boost cat indented`" in r.out


def test_a_real_description_is_unchanged(boost, rule_tap):
    assert boost("explain", "plain").out.strip() == "Keep it tidy."


def test_the_pointer_keeps_the_qualifier(boost, rule_tap):
    r = boost("explain", "rule-tap:empty-rule")
    assert "`boost cat rule-tap:empty-rule`" in r.out
