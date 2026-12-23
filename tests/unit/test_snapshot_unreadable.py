# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""core.snapshot.archive over a store member it cannot read.

The raw PermissionError from ``tf.add`` used to reach the CLI's catch-all:
exit 70, "boost hit an unexpected error", and a crash report for what is a
file permission. It is now one BoostError line naming the file and the
cause, with no hint, and the partial archive is still removed. Any other
OSError, and a refusal on the archive being written, is a different failure
and is left as it was.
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
    assert ei.value.hint is None   # one line: the file and the cause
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
    assert isinstance(err.__cause__, PermissionError)


@_CHMOD
def test_an_unreadable_directory_is_named(tmp_path):
    root = _store(tmp_path)
    bad = root / "alpha" / "refs"
    bad.chmod(0)
    try:
        err = _refused(root, tmp_path / "d.tar.gz")
    finally:
        bad.chmod(0o755)
    assert err.message == "cannot snapshot %s: Permission denied" % (
        paths.tilde(bad))


@_CHMOD
def test_a_file_in_a_directory_that_cannot_be_entered_is_named(tmp_path):
    # refs at 0o600 lists, so the failure lands on refs/r.md itself.
    root = _store(tmp_path)
    bad = root / "alpha" / "refs"
    bad.chmod(0o600)
    try:
        err = _refused(root, tmp_path / "s.tar.gz")
    finally:
        bad.chmod(0o755)
    assert err.message == "cannot snapshot %s: Permission denied" % (
        paths.tilde(bad / "r.md"))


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


@_CHMOD
@pytest.mark.parametrize("relative", [False, True])
def test_a_link_whose_target_cannot_be_reached_names_the_target(tmp_path,
                                                                relative):
    # The target sits in a directory that lists but cannot be entered, so
    # following the link is refused before anything is read. The error named
    # the link, which chmod cannot follow either; on 3.14+, where
    # Path.exists swallows the refusal, the live skill was skipped as a
    # "dangling symlink" and the save went on without it. A relative link
    # still names the target's full path, not what the link says.
    root = _store(tmp_path)
    dev = tmp_path / "dev"
    (dev / "mydev").mkdir(parents=True)
    (dev / "mydev" / "SKILL.md").write_text("# dev\n", encoding="utf-8")
    (root / "mydev").symlink_to(
        os.path.relpath(dev / "mydev", root) if relative else dev / "mydev")
    dev.chmod(0o600)
    try:
        err = _refused(root, tmp_path / "t.tar.gz")
    finally:
        dev.chmod(0o755)
    assert err.message == "cannot snapshot %s: Permission denied" % (
        paths.tilde((dev / "mydev").resolve()))
    assert isinstance(err.__cause__, PermissionError)
    assert err.__cause__.errno == errno.EACCES
    assert err.__cause__.filename == os.path.realpath(dev / "mydev")


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
def test_a_looping_link_is_still_skipped(tmp_path):
    root = _store(tmp_path)
    (root / "loop").symlink_to(root / "loop")
    res = snapshot.archive(root, tmp_path / "loop.tar.gz")
    assert res.skipped == ["loop"]
    assert res.dereferenced == []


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
    assert err.__cause__.filename == str(member)


def test_eperm_is_framed_too(tmp_path, monkeypatch):
    root = _store(tmp_path)
    member = root / ".skill-lock.json"
    _add_raises(monkeypatch, lambda name: PermissionError(
        errno.EPERM, "Operation not permitted", name))
    err = _refused(root, tmp_path / "e.tar.gz")
    assert err.message == "cannot snapshot %s: Operation not permitted" % (
        paths.tilde(member))


def test_another_read_failure_is_left_as_it_was(tmp_path, monkeypatch):
    # Not a refusal: framing it would trade the crash report for a guess.
    root = _store(tmp_path)
    tar = tmp_path / "io.tar.gz"
    _add_raises(monkeypatch, lambda name: OSError(
        errno.EIO, "Input/output error", name))
    with pytest.raises(OSError) as ei:
        snapshot.archive(root, tar)
    assert not isinstance(ei.value, BoostError)
    assert ei.value.errno == errno.EIO
    assert not tar.exists()


def test_a_refusal_with_no_path_is_not_blamed_on_the_store(tmp_path,
                                                          monkeypatch):
    root = _store(tmp_path)
    tar = tmp_path / "nopath.tar.gz"
    _add_raises(monkeypatch, lambda name: PermissionError(
        errno.EACCES, "Permission denied"))
    with pytest.raises(PermissionError) as ei:
        snapshot.archive(root, tar)
    assert not isinstance(ei.value, BoostError)
    assert ei.value.filename is None
    assert not tar.exists()


def test_a_refusal_on_the_archive_itself_is_not_blamed_on_the_store(
        tmp_path, monkeypatch):
    root = _store(tmp_path)
    tar = tmp_path / "x.tar.gz"

    def refuse(name, *a, **kw):
        raise PermissionError(errno.EACCES, "Permission denied", name)
    monkeypatch.setattr(tarfile, "open", refuse)
    with pytest.raises(PermissionError) as ei:
        snapshot.archive(root, tar)
    assert not isinstance(ei.value, BoostError)
    assert ei.value.filename == str(tar)
