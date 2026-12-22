# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""core.snapshot.archive over a store member it cannot read.

The raw PermissionError from ``tf.add`` used to reach the CLI's catch-all:
exit 70, "boost hit an unexpected error", and a crash report for what is a
file permission. It is now a BoostError naming the file and the cause, and
the partial archive is still removed. An OSError on the archive being
written is a different failure and is left as it was.
"""
from __future__ import annotations

import errno
import os
import sys
import tarfile

import pytest

from boost_cli.core import paths, snapshot
from boost_cli.errors import BoostError

_CHMOD = pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="mode 000 does not stop root, and Windows ignores it")


def _store(tmp_path):
    root = tmp_path / "unread-store"
    (root / "alpha" / "refs").mkdir(parents=True)
    (root / "alpha" / "SKILL.md").write_text("# alpha\n", encoding="utf-8")
    (root / "alpha" / "refs" / "r.md").write_text("r\n", encoding="utf-8")
    (root / ".skill-lock.json").write_text("{}\n", encoding="utf-8")
    return root


def _refused(root, tar, **kw):
    with pytest.raises(BoostError) as ei:
        snapshot.archive(root, tar, **kw)
    assert not tar.exists()
    return ei.value


@_CHMOD
def test_an_unreadable_file_is_named_with_its_cause(tmp_path):
    root = _store(tmp_path)
    bad = root / "alpha" / "SKILL.md"
    bad.chmod(0)
    try:
        err = _refused(root, tmp_path / "u.tar.gz")
    finally:
        bad.chmod(0o644)
    assert err.message == "cannot snapshot %s: Permission denied" % (
        paths.tilde(bad))
    assert err.hint == ("make it readable with `chmod u+r %s`, then save "
                        "again" % paths.shell_path(bad))
    assert isinstance(err.__cause__, PermissionError)


@_CHMOD
def test_an_unreadable_directory_needs_search_too(tmp_path):
    root = _store(tmp_path)
    bad = root / "alpha" / "refs"
    bad.chmod(0)
    try:
        err = _refused(root, tmp_path / "d.tar.gz")
    finally:
        bad.chmod(0o755)
    assert err.message == "cannot snapshot %s: Permission denied" % (
        paths.tilde(bad))
    assert "`chmod u+rx %s`" % paths.shell_path(bad) in err.hint


@_CHMOD
def test_a_linked_member_names_the_target_it_could_not_read(tmp_path):
    root = _store(tmp_path)
    dev = tmp_path / "dev-skill"
    dev.mkdir()
    target = dev / "SKILL.md"
    target.write_text("# dev\n", encoding="utf-8")
    (root / "dev").symlink_to(dev)
    target.chmod(0)
    try:
        err = _refused(root, tmp_path / "l.tar.gz")
    finally:
        target.chmod(0o644)
    assert err.message == "cannot snapshot %s: Permission denied" % (
        paths.tilde(target.resolve()))


def _add_raises(monkeypatch, exc_for):
    """Make ``TarFile.add`` raise ``exc_for(name)`` on every call."""
    def add(self, name, *a, **kw):
        raise exc_for(name)
    monkeypatch.setattr(tarfile.TarFile, "add", add)


def test_a_refused_read_is_framed_on_any_platform(tmp_path, monkeypatch):
    root = _store(tmp_path)
    member = root / ".skill-lock.json"
    _add_raises(monkeypatch, lambda name: PermissionError(
        errno.EACCES, "Permission denied", name))
    err = _refused(root, tmp_path / "p.tar.gz")
    assert err.message == "cannot snapshot %s: Permission denied" % (
        paths.tilde(member))
    assert err.hint == ("make it readable with `chmod u+r %s`, then save "
                        "again" % paths.shell_path(member))
    assert err.__cause__.filename == str(member)


def test_eperm_gets_the_permission_hint_too(tmp_path, monkeypatch):
    root = _store(tmp_path)
    _add_raises(monkeypatch, lambda name: PermissionError(
        errno.EPERM, "Operation not permitted", name))
    err = _refused(root, tmp_path / "e.tar.gz")
    assert err.message.endswith(": Operation not permitted")
    assert "chmod u+r" in err.hint


def test_another_read_failure_names_the_file_without_a_chmod(tmp_path,
                                                             monkeypatch):
    root = _store(tmp_path)
    member = root / ".skill-lock.json"
    _add_raises(monkeypatch, lambda name: OSError(
        errno.EIO, "Input/output error", name))
    err = _refused(root, tmp_path / "io.tar.gz")
    assert err.message == "cannot snapshot %s: Input/output error" % (
        paths.tilde(member))
    assert err.hint == "fix or remove it, then save again"


def test_a_write_failure_with_no_path_is_not_blamed_on_the_store(
        tmp_path, monkeypatch):
    root = _store(tmp_path)
    tar = tmp_path / "full.tar.gz"
    _add_raises(monkeypatch, lambda name: OSError(
        errno.ENOSPC, "No space left on device"))
    with pytest.raises(OSError) as ei:
        snapshot.archive(root, tar)
    assert not isinstance(ei.value, BoostError)
    assert ei.value.errno == errno.ENOSPC
    assert not tar.exists()


def test_a_failure_on_the_archive_itself_is_not_blamed_on_the_store(
        tmp_path):
    root = _store(tmp_path)
    tar = tmp_path / "missing-dir" / "x.tar.gz"
    with pytest.raises(FileNotFoundError) as ei:
        snapshot.archive(root, tar)
    assert ei.value.filename == str(tar)


@_CHMOD
def test_a_directory_that_cannot_be_entered_gets_the_chmod_for_it(tmp_path):
    # refs at 0o600 lists, so the failure lands on refs/r.md — and
    # `chmod u+r refs/r.md` cannot run: the missing bit is refs' search.
    root = _store(tmp_path)
    bad = root / "alpha" / "refs"
    bad.chmod(0o600)
    try:
        err = _refused(root, tmp_path / "s.tar.gz")
    finally:
        bad.chmod(0o755)
    assert err.message == "cannot snapshot %s: Permission denied" % (
        paths.tilde(bad / "r.md"))
    assert err.hint == ("its directory cannot be entered — run `chmod u+rx "
                        "%s`, then save again" % paths.shell_path(bad))


def test_an_unenterable_parent_is_what_the_hint_names(tmp_path, monkeypatch):
    root = _store(tmp_path)
    refs = root / "alpha" / "refs"
    _add_raises(monkeypatch, lambda name: PermissionError(
        errno.EACCES, "Permission denied", str(refs / "r.md")))
    monkeypatch.setattr(paths, "not_searchable", lambda d: d == refs)
    err = _refused(root, tmp_path / "np.tar.gz")
    assert err.message == "cannot snapshot %s: Permission denied" % (
        paths.tilde(refs / "r.md"))
    assert err.hint == ("its directory cannot be entered — run `chmod u+rx "
                        "%s`, then save again" % paths.shell_path(refs))


def test_a_refused_directory_needs_rx_on_any_platform(tmp_path, monkeypatch):
    root = _store(tmp_path)
    refs = root / "alpha" / "refs"
    _add_raises(monkeypatch, lambda name: PermissionError(
        errno.EACCES, "Permission denied", str(refs)))
    err = _refused(root, tmp_path / "dx.tar.gz")
    assert err.hint == ("make it readable with `chmod u+rx %s`, then save "
                        "again" % paths.shell_path(refs))
