# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost doctor`'s per-tap checks read less, and answer as they did.

The tap loop parsed every tap's whole catalogue for its one ``commit`` field
and globbed every clone's ``.git`` with pathlib. It now reads a cache's header
and walks ``.git`` with ``os.scandir``. Each test here is a tap a first cut of
that change answered differently for: the report is the one the slow reads
gave, line for line.
"""
from __future__ import annotations

import json
import sys

import pytest

from boost_cli.core import registry

#: Where `catalog.rebuild_tap`'s payload ends its header.
_ROWS = ',\n "skills": '


def _tap_checks(r) -> list[dict]:
    return [c for c in json.loads(r.out)["checks"] if c["name"] == "tap"]


@pytest.mark.skipif(sys.platform == "win32",
                    reason="symlinks need privilege on Windows")
@pytest.mark.parametrize("where", [".", "info", "refs/heads"])
def test_a_lock_symlink_loop_leaves_the_report_alone(boost, tapped, where):
    """``DirEntry.is_file`` raises ELOOP where ``Path.is_file`` answered
    False: one self-loop named ``*.lock`` ended doctor with exit 70, "Too
    many levels of symbolic links", in place of its report."""
    before = boost("doctor", expect=None)
    before_json = boost("doctor", "--json", expect=None)
    git = registry.get("fixture-tap").path / ".git"
    (git / where / "loop.lock").symlink_to("loop.lock")
    after = boost("doctor", expect=None)
    assert after.rc == before.rc
    assert (after.out, after.err) == (before.out, before.err)
    after_json = boost("doctor", "--json", expect=None)
    assert after_json.rc == before_json.rc
    assert _tap_checks(after_json) == _tap_checks(before_json)


def test_a_cache_cut_off_in_its_rows_is_not_called_stale(boost, tapped):
    """Its header names another commit, but the file does not parse, and a
    cache that does not parse records no commit: the tap is counted as it
    was, not sent to `boost heal`."""
    before = boost("doctor", expect=None)
    before_json = boost("doctor", "--json", expect=None)
    tap = registry.get("fixture-tap")
    data = json.loads(tap.cache_file.read_text(encoding="utf-8"))
    data["commit"] = "0" * 40
    data["skills"] = data.pop("skills")
    text = json.dumps(data, indent=1)
    tap.cache_file.write_text(text[:text.index(_ROWS) + len(_ROWS) + 40],
                              encoding="utf-8")
    after = boost("doctor", expect=None)
    assert "catalog is stale" not in after.out
    assert after.rc == before.rc
    assert after.out == before.out
    after_json = boost("doctor", "--json", expect=None)
    assert _tap_checks(after_json) == _tap_checks(before_json)
