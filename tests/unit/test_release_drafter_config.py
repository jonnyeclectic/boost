# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""The release-drafter config must use only variables the pinned release uses.

publish.yml runs release-drafter with ``publish: true`` on every merge to main,
and the release it drafts is where the tag, and therefore the PyPI version,
comes from. v8 rejects the unprefixed per-change variables v7 used
(``$TITLE``, ``$NUMBER``, ...) and exits without drafting anything, so a
template left on them stops every release, and nothing fails before main.
The pattern is v8's own removed-variable check.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / ".github" / "release-drafter.yml"
PUBLISH = ROOT / ".github" / "workflows" / "publish.yml"

# v8.0.0 merge-input-and-config.ts: variables removed from change-entry templates.
REMOVED = re.compile(
    r"\$(?:CATEGORY|TITLE|NUMBERS|NUMBER|AUTHORS|AUTHOR|AUTHOR_URL|BODY|URL"
    r"|BASE_REF_NAME|HEAD_REF_NAME)\b")
TEMPLATE_KEYS = ("change-template", "pr-template", "commit-template")


def _templates(text: str) -> dict[str, str]:
    """Each change-entry template's value, from a top-level ``key: value`` line."""
    out = {}
    for line in text.splitlines():
        m = re.match(r"^(%s):\s*(.+?)\s*$" % "|".join(TEMPLATE_KEYS), line)
        if m:
            out[m.group(1)] = m.group(2).strip("'\"")
    return out


def test_publish_pins_release_drafter_v8():
    # The check below is v8's; if the pin moves, re-read the new release's
    # template rules before trusting it.
    assert re.search(r"release-drafter/release-drafter@[0-9a-f]{40} # v8\.",
                     PUBLISH.read_text(encoding="utf-8"))


def test_change_template_is_present():
    assert "change-template" in _templates(CONFIG.read_text(encoding="utf-8"))


@pytest.mark.parametrize("key", TEMPLATE_KEYS)
def test_no_template_uses_a_variable_v8_removed(key):
    value = _templates(CONFIG.read_text(encoding="utf-8")).get(key, "")
    assert not REMOVED.findall(value), (
        f"{key} uses {REMOVED.findall(value)}; release-drafter v8 rejects them "
        "and publish.yml then cuts no release. Use $CHANGE_* ($PR_* / $COMMIT_*).")


def test_the_pattern_catches_the_v7_template():
    # The template this repo shipped until v8: it must be refused.
    assert REMOVED.findall("- $TITLE (#$NUMBER)") == ["$TITLE", "$NUMBER"]
    assert not REMOVED.findall("- $CHANGE_TITLE ($CHANGE_REFERENCE)")
