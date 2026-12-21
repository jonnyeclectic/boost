# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost update` against remotes that answer, stall or refuse, with real git.

tests/functional/test_update_unreachable.py plays the remote with a fake
`git`; here git is git all the way down. A :class:`Router` on a free local
port speaks git:// -- it hands one repository's connections to
``git daemon --inetd`` and holds every other one open without a word, the
way a host mid-outage does -- and a closed port refuses, as a dead
self-hosted remote does.

Two things these pin, both measured with this setup before they were fixed:

* A tap whose probe answered was killed mid-fetch once enough of its host's
  other taps had stalled: the answer only counted when the tap's whole
  update returned. It came out "not checked", the run said no remote
  answered and exited 1, and the tap that git could reach stayed where it
  was.
* Local taps that updated beside a dead remote made a run that "reached no
  remote" -- exit 1, no refresh stamp -- where it used to exit 0 and stamp;
  and a single dead self-hosted remote among them lost its own failure line
  and its `untap` advice to "once the network is back".
"""
from __future__ import annotations

import contextlib
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from boost_cli.core import builtin, config, gitutil, paths

ROOT = Path(__file__).resolve().parents[2]


def _has_git_daemon() -> bool:
    if not shutil.which("git"):
        return False
    try:
        exec_path = subprocess.run(["git", "--exec-path"], check=True,
                                   capture_output=True, text=True,
                                   timeout=30).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return False
    return (Path(exec_path) / "git-daemon").exists()


pytestmark = [
    pytest.mark.skipif(sys.platform == "win32",
                       reason="POSIX process groups and fd passing"),
    pytest.mark.skipif(not _has_git_daemon(), reason="needs `git daemon`"),
]


def _request(conn: socket.socket) -> bytes:
    """The pkt-line a git:// client opens with, read without taking it off
    the socket, so a daemon handed the socket reads it itself."""
    deadline = time.monotonic() + 10
    data = b""
    while time.monotonic() < deadline:
        data = conn.recv(4096, socket.MSG_PEEK)
        if not data:
            return b""
        if len(data) >= 4 and len(data) >= int(data[:4], 16):
            return data[:int(data[:4], 16)]
        time.sleep(0.01)
    return b""


def _path(request: bytes) -> str:
    """``/s00.git`` out of ``0032git-upload-pack /s00.git\\0host=...``."""
    return request[4:].split(b"\0")[0].split(b" ", 1)[-1].decode()


class Router:
    """A git:// server on 127.0.0.1 that answers one repository and stalls
    every other.

    The first connection to ``serve`` -- the probe -- goes to
    ``git daemon --inetd`` at once; every later one -- the fetch -- waits
    for :attr:`release` first. A connection to any other path is read and
    then left unanswered until its client gives up; :attr:`dropped` counts
    those. :meth:`release_after` lets the fetch go once that many stalled
    clients have given up, plus a grace period.

    With ``hold="pack"`` every connection to ``serve`` is relayed instead,
    and only what the daemon sends after the client asks for objects (a
    ``want``) waits for :attr:`release`: refs arrive at once, a pack does
    not -- a remote that answered and is slow to send.
    """

    def __init__(self, srv: Path, serve: str, hold: str = "fetch"):
        self.srv, self.serve, self.hold = srv, "/" + serve, hold
        self.release = threading.Event()
        self.dropped = 0
        self.served = 0
        #: The commit ``serve`` is at, for a test to compare against.
        self.head = ""
        self._after: tuple[int, float] | None = None
        self._closing = threading.Event()
        self._lock = threading.Lock()
        self._conns: list[socket.socket] = []
        self._held: list[socket.socket] = []
        self._procs: list[subprocess.Popen] = []
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def url(self, repo: str) -> str:
        return "git://127.0.0.1:%d/%s" % (self.port, repo)

    def release_after(self, dropped: int, grace: float) -> None:
        self._after = (dropped, grace)

    def held_fetches_closed(self) -> int:
        """How many held fetches their client has hung up on."""
        closed = 0
        for conn in self._held:
            conn.setblocking(False)
            with contextlib.suppress(BlockingIOError, OSError):
                while conn.recv(65536):
                    pass
                closed += 1
        return closed

    def close(self) -> None:
        self._closing.set()
        self.release.set()
        self._listener.close()
        with self._lock:
            conns, procs = self._conns.copy(), self._procs.copy()
        for proc in procs:
            if proc.poll() is None:
                with contextlib.suppress(OSError):
                    os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)
        for conn in conns:
            with contextlib.suppress(OSError):
                conn.close()

    def _accept(self) -> None:
        while not self._closing.is_set():
            try:
                conn, _ = self._listener.accept()
            except OSError:
                return
            with self._lock:
                self._conns.append(conn)
            threading.Thread(target=self._handle, args=(conn,),
                             daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        with contextlib.suppress(OSError, ValueError):
            request = _request(conn)
            if _path(request) != self.serve:
                self._stall(conn, len(request))
                return
            with self._lock:
                self.served += 1
                first = self.served == 1
            if self.hold == "pack":
                self._relay(conn)
                return
            if not first:
                self._held.append(conn)
                while not self.release.wait(0.05):
                    if self._closing.is_set():
                        return
                if self._closing.is_set():
                    return
            proc = subprocess.Popen(
                ["git", "daemon", "--inetd", "--export-all",
                 "--base-path=%s" % self.srv, "--log-destination=none"],
                stdin=conn.fileno(), stdout=conn.fileno(),
                stderr=subprocess.DEVNULL, start_new_session=True)
            with self._lock:
                self._procs.append(proc)
            proc.wait()
            conn.close()

    def _relay(self, conn: socket.socket) -> None:
        """``conn`` to a ``git daemon --inetd`` through this process: the
        client's bytes at once, the daemon's at once until the client has
        sent a ``want``, then not before :attr:`release`."""
        ours, theirs = socket.socketpair()
        proc = subprocess.Popen(
            ["git", "daemon", "--inetd", "--export-all",
             "--base-path=%s" % self.srv, "--log-destination=none"],
            stdin=theirs.fileno(), stdout=theirs.fileno(),
            stderr=subprocess.DEVNULL, start_new_session=True)
        theirs.close()
        with self._lock:
            self._procs.append(proc)
            self._conns.append(ours)
        wanted = threading.Event()

        def upstream() -> None:
            seen = b""
            with contextlib.suppress(OSError):
                while data := conn.recv(65536):
                    # Before the daemon has it, so no reply to it can pass.
                    seen = seen[-8:] + data
                    if b"want " in seen:
                        wanted.set()
                    ours.sendall(data)
                ours.shutdown(socket.SHUT_WR)
        threading.Thread(target=upstream, daemon=True).start()
        held = False
        while data := ours.recv(65536):
            if wanted.is_set() and not held:
                held = True
                self._held.append(conn)
                while not self.release.wait(0.05):
                    if self._closing.is_set():
                        return
            conn.sendall(data)
        conn.close()

    def _stall(self, conn: socket.socket, size: int) -> None:
        conn.recv(size)
        conn.settimeout(0.05)
        while not self._closing.is_set():
            try:
                if conn.recv(4096):
                    continue
            except TimeoutError:
                continue
            with self._lock:
                self.dropped += 1
                dropped = self.dropped
            if self._after is not None and dropped == self._after[0]:
                timer = threading.Timer(self._after[1], self.release.set)
                timer.daemon = True
                timer.start()
            return


def _git(*args) -> str:
    return subprocess.run(["git", *map(str, args)], check=True,
                          capture_output=True, text=True,
                          timeout=60).stdout.strip()


def _upstream(src: Path, work: Path, bare: Path) -> str:
    """``bare``, a copy of ``src`` one commit ahead of it; its new HEAD."""
    _git("clone", "-q", src, work)
    _git("clone", "-q", "--bare", src, bare)
    _git("-C", work, "-c", "user.name=t", "-c", "user.email=t@example.com",
         "commit", "-q", "--allow-empty", "-m", "upstream moved")
    _git("-C", work, "push", "-q", bare, "HEAD")
    return _git("-C", work, "rev-parse", "HEAD")


def _clones(urls: dict[str, str]) -> list[dict]:
    """A real clone per ``{name: url}``, copied from the tapped fixture."""
    src = next(p for p in paths.repos_dir().iterdir() if p.is_dir())
    rows = []
    for name, url in urls.items():
        dest = paths.repos_dir() / name.replace("/", "__")
        shutil.copytree(src, dest, symlinks=True)
        _git("-C", dest, "remote", "set-url", "origin", url)
        rows.append({"name": name, "url": url, "curated": False})
    return rows


def _head(name: str) -> str:
    return _git("-C", paths.repos_dir() / name.replace("/", "__"),
                "rev-parse", "HEAD")


def _fatal(*args) -> str:
    """The ``fatal:`` line a git command that fails prints: the text base
    put after "git fetch failed: " or "git clone failed: "."""
    proc = subprocess.run(["git", *map(str, args)], capture_output=True,
                          text=True, timeout=60, check=False)
    assert proc.returncode != 0
    return next(line for line in proc.stderr.splitlines()
                if line.startswith("fatal: "))


def _closed_port() -> int:
    """A local port nothing listens on: git's connect is refused at once."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _said(r) -> str:
    """Everything printed, its line folds undone."""
    return " ".join((r.out + r.err).split())


def _unstamp() -> None:
    """Drop the refresh stamp the tap's first clone left, so a stamp seen
    after the update is the update's."""
    paths.tap_refresh_marker().unlink(missing_ok=True)


def _git_locks() -> list[str]:
    return sorted(str(p) for p in paths.repos_dir().rglob("*.lock")
                  if p.name != "boost-sparse.lock")


@contextlib.contextmanager
def _router(tmp_path, tapped, hold):
    srv = tmp_path / "srv"
    srv.mkdir()
    head = _upstream(tapped, tmp_path / "work", srv / "s00.git")
    r = Router(srv, "s00.git", hold=hold)
    r.head = head
    try:
        yield r
    finally:
        r.close()


@pytest.fixture()
def router(tmp_path, tapped):
    """s00 answers, one commit ahead of the clones; anything else stalls."""
    with _router(tmp_path, tapped, "fetch") as r:
        yield r


@pytest.fixture()
def pack_router(tmp_path, tapped):
    """As :func:`router`, but s00 sends its refs at once and holds a pack."""
    with _router(tmp_path, tapped, "pack") as r:
        yield r


class TestAnAnsweredTapIsNeverStopped:
    def test_its_slow_fetch_outlives_a_wave_of_stalled_siblings(
            self, boost, router, monkeypatch):
        """Two workers, five taps on one git:// host. s00's probe answers
        and its fetch is held until two of its siblings' probes have timed
        out -- the host's whole first wave, every one unreachable -- and a
        second more. Before: s00 was "not checked", rc 1, no stamp."""
        monkeypatch.setenv("BOOST_TAP_JOBS", "2")
        monkeypatch.setattr(gitutil, "PROBE_TIMEOUT", 2)
        router.release_after(dropped=2, grace=1.5)
        stalled = ["st/%d" % i for i in range(1, 5)]
        rows = _clones({"s/00": router.url("s00.git"),
                        **{n: router.url(n.replace("/", "") + ".git")
                           for n in stalled}})
        config.save({"taps": rows})
        before = _head("s/00")
        _unstamp()
        r = boost("update", "--taps-only", expect=0)
        assert router.dropped >= 2
        assert router.served >= 2
        assert _head("s/00") == router.head != before
        assert "✓ s/00: %s → %s" % (before[:7], router.head[:7]) in r.out
        assert "could not reach" not in _said(r)
        assert "not checked" not in _said(r)
        for name in stalled:
            assert "! %s: git ls-remote timed out after 2s" % name in r.out
        assert paths.tap_refresh_marker().exists()

    def test_ctrl_c_still_stops_it(self, router, monkeypatch):
        """An answered host is never given up on, and Ctrl-C is not a
        give-up: s00's fetch, held for good, is killed with the rest."""
        monkeypatch.setenv("BOOST_TAP_JOBS", "2")
        rows = _clones({"s/00": router.url("s00.git"),
                        "st/1": router.url("st1.git")})
        config.save({"taps": rows})
        env = os.environ | {"PYTHONPATH": str(ROOT),
                            "PYTHONIOENCODING": "utf-8"}
        proc = subprocess.Popen(
            [sys.executable, "-m", "boost_cli", "update", "--taps-only"],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 60
            while router.served < 2 and time.monotonic() < deadline:
                time.sleep(0.05)
            assert router.served == 2, "s00's fetch never arrived"
            proc.send_signal(signal.SIGINT)
            t0 = time.monotonic()
            proc.communicate(timeout=60)
            took = time.monotonic() - t0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
        assert took < gitutil.PROBE_TIMEOUT / 2
        assert proc.returncode == 130
        assert router.held_fetches_closed() == 1
        assert not _git_locks()


def _uncloned(name: str, url: str) -> dict:
    return {"name": name, "url": url, "curated": False}


class TestAnUnclonedTapIsProbedFirst:
    """A tap with no clone is cloned, and before this nothing in a clone
    counted as its remote answering until it exited 0."""

    def test_its_slow_clone_outlives_a_wave_of_stalled_siblings(
            self, boost, pack_router, monkeypatch):
        """Two workers, five taps on one git:// host, s00 with no clone.
        s00's refs arrive at once and its pack is held until two siblings'
        probes have timed out -- the host's whole first wave -- and a
        second more. Before: s00's clone was killed with the wave, "not
        checked", rc 1 and no stamp, where base cloned it and exited 0."""
        monkeypatch.setenv("BOOST_TAP_JOBS", "2")
        monkeypatch.setattr(gitutil, "PROBE_TIMEOUT", 2)
        pack_router.release_after(dropped=2, grace=1.5)
        stalled = ["st/%d" % i for i in range(1, 5)]
        rows = _clones({n: pack_router.url(n.replace("/", "") + ".git")
                        for n in stalled})
        config.save({"taps": [_uncloned("s/00", pack_router.url("s00.git")),
                              *rows]})
        _unstamp()
        r = boost("update", "--taps-only", expect=0)
        assert pack_router.dropped >= 2
        assert len(pack_router._held) >= 1
        assert "✓ s/00: cloned" in r.out
        assert _head("s/00") == pack_router.head
        assert "could not reach" not in _said(r)
        for name in stalled:
            assert "! %s: git ls-remote timed out after 2s" % name in r.out
        assert paths.tap_refresh_marker().exists()

    def test_a_dead_one_reads_as_base_s_failed_clone(self, boost, tapped,
                                                     tmp_path):
        """The probe fails where base's clone did, with git's same line."""
        url = "git://127.0.0.1:%d/d0.git" % _closed_port()
        config.save({"taps": [*_clones({"local": str(tapped)}),
                              _uncloned("d/0", url)]})
        _unstamp()
        r = boost("update", "--taps-only", expect=0)
        assert "! d/0: git clone failed: %s\n" % _fatal(
            "clone", "--quiet", "--", url, tmp_path / "d0") in r.out
        assert ("1 of 2 taps could not be refreshed — the rest are up to "
                "date. Drop a dead one with `boost untap <name>`.") in _said(r)
        assert paths.tap_refresh_marker().exists()


@pytest.fixture()
def local2(tmp_path, tapped):
    """A local-path tap whose source is one commit ahead of its clone."""
    head = _upstream(tapped, tmp_path / "local2-src", tmp_path / "unused.git")
    rows = _clones({"local1": str(tapped),
                    "local2": str(tmp_path / "local2-src")})
    return rows, head


class TestLocalWorkBesideADeadRemote:
    """Taps that ask no remote did work: today's exit code and stamp."""

    def test_local_taps_that_updated_beside_a_dead_host(self, boost, local2,
                                                        monkeypatch):
        monkeypatch.setenv("BOOST_TAP_JOBS", "4")
        port = _closed_port()
        local, head = local2
        dead = _clones({"o/r%02d" % i: "git://127.0.0.1:%d/r%02d.git"
                        % (port, i) for i in range(6)})
        config.save({"taps": [local[0], *dead[:3], local[1], *dead[3:]]})
        _unstamp()
        r = boost("update", "--taps-only", expect=0)
        assert _head("local2") == head
        assert "✓ local2: " in r.out
        assert _said(r).count("could not reach git://127.0.0.1:%d" % port) == 1
        assert "untap" not in r.out + r.err
        assert paths.tap_refresh_marker().exists()

    @pytest.mark.parametrize("beside", ["local", "builtin"])
    def test_one_dead_self_hosted_remote_reads_as_today(
            self, boost, local2, beside):
        """One tap on a dead host is no evidence the network is down: its
        own failure line, `untap` advice, exit 0 and a stamp, as before.
        boost's own tap re-copied from the wheel is work too: on a machine
        that has it, base never exited 1 for a dead network either."""
        port = _closed_port()
        rows = (local2[0][:1] if beside == "local"
                else [{"name": builtin.BUILTIN_TAP,
                       "url": builtin.BUILTIN_URL, "curated": True}])
        dead = _clones({"d/0": "git://127.0.0.1:%d/d0.git" % port})
        config.save({"taps": [*rows, *dead]})
        _unstamp()
        r = boost("update", "--taps-only", expect=0)
        assert "could not reach" not in _said(r)
        # Base's line, word for word: its fetch failed with git's own text.
        assert "! d/0: git fetch failed: %s\n" % _fatal(
            "-C", paths.repos_dir() / "d__0", "fetch", "--quiet",
            "origin") in r.out
        assert ("1 of 2 taps could not be refreshed — the rest are up to "
                "date. Drop a dead one with `boost untap <name>`.") in _said(r)
        assert paths.tap_refresh_marker().exists()

    def test_a_local_tap_that_failed_did_no_work(self, boost, tapped,
                                                 tmp_path):
        """Nothing refreshed and the one host given up: the run reached
        nothing, as base said too (every tap failed: exit 1, no stamp)."""
        port = _closed_port()
        rows = _clones({"local": str(tmp_path / "gone"),
                        **{"o/r%02d" % i: "git://127.0.0.1:%d/r%02d.git"
                           % (port, i) for i in range(2)}})
        config.save({"taps": rows})
        _unstamp()
        r = boost("update", "--taps-only", expect=1)
        assert _said(r).count("could not reach git://127.0.0.1:%d" % port) == 1
        assert "! local: " in r.out
        assert not paths.tap_refresh_marker().exists()
