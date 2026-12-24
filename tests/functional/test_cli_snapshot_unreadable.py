# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost snapshot save` with a store file it cannot read.

It exited 70 with "boost hit an unexpected error: PermissionError" and wrote
a crash report. Now it is one error naming the file and the cause, exit 1,
no crash report, and no snapshot left half-written.
"""
from __future__ import annotations

import os
import sys

import pytest

from boost_cli.core import paths

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="mode 000 does not stop root, and Windows ignores it")


def _crash_reports():
    return sorted(paths.logs_dir().glob("crash-*"))


def test_save_names_the_unreadable_file_and_exits_1(boost, installed):
    bad = paths.store_dir() / installed / "SKILL.md"
    before = _crash_reports()
    bad.chmod(0)
    try:
        r = boost("snapshot", "save", "t1", expect=1)
    finally:
        bad.chmod(0o644)
    assert r.err.strip().splitlines() == [
        "Error: cannot snapshot ~/.agents/skills/brainstorming/SKILL.md: "
        "Permission denied"]
    assert "unexpected error" not in r.err
    assert "saved" not in r.out
    assert _crash_reports() == before
    assert list(paths.snapshots_dir().glob("snap-*")) == []
    boost("snapshot", "save", "ok")


def test_a_linked_skill_out_of_reach_names_its_target(boost, installed):
    # A dev skill linked into the store from a directory that cannot be
    # entered. The error named the link, and the chmod it suggested for
    # the link could not run.
    dev = paths.home() / "dev"
    (dev / "mydev").mkdir(parents=True)
    (dev / "mydev" / "SKILL.md").write_text(
        "---\nname: mydev\ndescription: dev skill\n---\n# mydev\n",
        encoding="utf-8")
    (paths.store_dir() / "mydev").symlink_to(dev / "mydev")
    before = _crash_reports()
    dev.chmod(0o600)
    try:
        r = boost("snapshot", "save", "t2", expect=1)
    finally:
        dev.chmod(0o755)
    assert r.err.strip().splitlines() == [
        "Error: cannot snapshot ~/dev/mydev: Permission denied"]
    assert _crash_reports() == before
    assert list(paths.snapshots_dir().glob("snap-*")) == []
    boost("snapshot", "save", "ok")
