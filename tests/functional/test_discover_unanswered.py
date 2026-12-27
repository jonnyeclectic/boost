# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost discover` / `boost index` on a network that accepts and never answers.

Behind a proxy that takes the connection and then says nothing, `gh` waits
out its own 60-second deadline. boost's bound was 120 s, so it never fired:
both commands sat silent for a minute and then printed Go's
``Get "https://api.github.com/search/code?…": context deadline exceeded`` as
the hint. A refused port fails in a fifth of a second; this is the case that
hangs.

A real socket plays the network here — it accepts every connection and never
writes a byte — and a stand-in `gh` first on PATH dials it through
``HTTPS_PROXY`` the way gh does, then waits for an answer that never comes.
The bound is patched down to two seconds so the test does not wait out the
real one.

The bound is on silence, not on the whole call: a second socket answers, but
slowly — a byte at a time, well inside the bound of each other, for more than
twice the bound in all — and `discover`, `index` and the MCP tool must each
wait it out and succeed, as they did when the bound was 120 s.
"""
from __future__ import annotations

import contextlib
import json
import os
import socket
import sys
import threading
import time

import pytest

from boost_cli.commands import configuration
from boost_cli.core import discovery as discovery_core
from boost_cli.core import paths

pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="a Python script stands in for gh")

#: Two seconds, not one: the stand-in gh is an interpreter that must start
#: and dial the listener inside the bound, or the test proves nothing.
BOUND = 2
RAW = ("Command '[", 'Get "', "context deadline", "timed out after",
       "Traceback")


@pytest.fixture()
def silent_network():
    """A listener on an ephemeral port that accepts and never replies.

    It keeps the first bytes of every connection, because two clients dial
    it: boost's own liveness probe and the stand-in gh. Only the stand-in's
    request proves gh ran (:func:`_gh_reached`)."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(16)
    srv.settimeout(0.2)
    held: list[socket.socket] = []
    got: list[bytes] = []
    stop = threading.Event()

    def note(conn):
        with contextlib.suppress(OSError):
            got.append(conn.recv(4096))

    def serve():
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except OSError:
                continue
            held.append(conn)
            threading.Thread(target=note, args=(conn,), daemon=True).start()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    yield "http://127.0.0.1:%d" % srv.getsockname()[1], got
    stop.set()
    t.join(2)
    for c in held:
        c.close()
    srv.close()


def _gh_reached(got: list[bytes]) -> bool:
    """Whether the stand-in gh's request reached the listener. Its CONNECT
    carries no Host line; the probe's does, so the probe alone is not it."""
    return any(d.startswith(b"CONNECT ") and b"Host:" not in d for d in got)


@pytest.fixture()
def hanging_gh(tmp_path, monkeypatch, silent_network):
    """`gh` on PATH that connects to $HTTPS_PROXY and waits for an answer."""
    proxy, got = silent_network
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        "#!%s -IS\n"
        "import os, socket, urllib.parse\n"
        "u = urllib.parse.urlsplit(os.environ['HTTPS_PROXY'])\n"
        "s = socket.create_connection((u.hostname, u.port))\n"
        "s.sendall(b'CONNECT api.github.com:443 HTTP/1.1\\r\\n\\r\\n')\n"
        "s.recv(1)\n"
        "print('answered')\n" % sys.executable, encoding="utf-8")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", "%s%s%s" % (bin_dir, os.pathsep,
                                           os.environ.get("PATH", "")))
    monkeypatch.setenv("HTTPS_PROXY", proxy)
    monkeypatch.setenv("GH_TOKEN", "ghp_not_a_real_token")
    # boost runs in-process here, and an earlier test's cli.main may have
    # seeded no_proxy=* (nethttp.harden_fork_safety, when no proxy is set).
    # That exempts every host, so the probe would dial GitHub directly.
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setattr(discovery_core, "GH_SEARCH_TIMEOUT", BOUND)
    return got


#: The slow network's pace: a byte every STEP seconds, STEPS times, so each
#: gap is well inside BOUND and the whole answer takes 2.4 x BOUND.
STEP = 0.4 * BOUND
STEPS = 6

PAGE = json.dumps({"total_count": 1, "incomplete_results": False, "items": [
    {"name": "SKILL.md", "path": "skills/slow/SKILL.md",
     "html_url": "https://github.com/octo/slow/blob/main/skills/slow/SKILL.md",
     "repository": {"full_name": "octo/slow",
                    "description": "slow but answering"}}]})


@pytest.fixture()
def slow_network():
    """A listener that answers every connection a byte at a time."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(16)
    srv.settimeout(0.2)
    stop = threading.Event()

    def answer(conn):
        with conn:
            try:
                conn.recv(4096)
                for _ in range(STEPS):
                    time.sleep(STEP)
                    conn.sendall(b".")
            except OSError:
                pass

    def serve():
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except OSError:
                continue
            threading.Thread(target=answer, args=(conn,), daemon=True).start()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    yield "http://127.0.0.1:%d" % srv.getsockname()[1]
    stop.set()
    t.join(2)
    srv.close()


@pytest.fixture()
def slow_gh(tmp_path, monkeypatch, slow_network):
    """`gh` that reads $HTTPS_PROXY's whole slow answer, then prints a page."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        "#!%s -IS\n"
        "import os, socket, urllib.parse\n"
        "u = urllib.parse.urlsplit(os.environ['HTTPS_PROXY'])\n"
        "s = socket.create_connection((u.hostname, u.port))\n"
        "s.sendall(b'CONNECT api.github.com:443 HTTP/1.1\\r\\n\\r\\n')\n"
        "while s.recv(64):\n"
        "    pass\n"
        "print(%r)\n" % (sys.executable, PAGE), encoding="utf-8")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", "%s%s%s" % (bin_dir, os.pathsep,
                                           os.environ.get("PATH", "")))
    monkeypatch.setenv("HTTPS_PROXY", slow_network)
    monkeypatch.setenv("GH_TOKEN", "ghp_not_a_real_token")
    # boost runs in-process here, and an earlier test's cli.main may have
    # seeded no_proxy=* (nethttp.harden_fork_safety, when no proxy is set).
    # That exempts every host, so the probe would dial GitHub directly.
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setattr(discovery_core, "GH_SEARCH_TIMEOUT", BOUND)


def _timed(boost, *argv, expect):
    t0 = time.monotonic()
    r = boost(*argv, expect=expect)
    return r, time.monotonic() - t0


def _seed_index(items):
    paths.ensure_dirs()
    (paths.cache_dir() / "discovery.json").write_text(json.dumps(
        {"generated": "2026-12-01T00:00:00Z", "github_total": len(items),
         "query": "", "items": items}), encoding="utf-8")


def _assert_plain(text: str):
    for raw in RAW:
        assert raw not in text, text


class TestDiscover:
    def test_gives_up_at_the_bound_with_one_plain_line(self, boost, sandbox,
                                                       hanging_gh):
        r, took = _timed(boost, "discover", "code", "review", expect=1)
        assert _gh_reached(hanging_gh), "gh never reached the listener"
        assert took < BOUND + 8, took
        assert r.err.splitlines()[-2:] == [
            "Error: GitHub code search failed",
            "  hint: GitHub did not answer within 2s — check the network "
            "or proxy"]
        _assert_plain(r.err)
        # No index to read: `--local` would answer "not built yet", and
        # `boost index` needs the same network, so neither is offered.
        assert "--local" not in r.err

    def test_json_carries_the_same_plain_hint(self, boost, sandbox,
                                              hanging_gh):
        r = boost("discover", "code", "review", "--json", expect=1)
        assert json.loads(r.out) == {
            "error": "GitHub code search failed",
            "hint": "GitHub did not answer within 2s — check the network "
                    "or proxy"}

    def test_with_an_index_to_show_it_falls_back_and_names_local(
            self, boost, sandbox, hanging_gh):
        _seed_index([{"repo": "octo/reviews", "path": "skills/code-review/"
                      "SKILL.md", "url": "https://github.com/octo/reviews",
                      "description": "code review skills"}])
        r, took = _timed(boost, "discover", "code", "review", expect=0)
        assert _gh_reached(hanging_gh)
        assert took < BOUND + 8, took
        assert "octo/reviews" in r.out
        assert ("GitHub code search failed — falling back to the local index"
                in " ".join(r.err.split()))
        assert ("GitHub did not answer within 2s — check the network or "
                "proxy; `boost discover --local code review` answers from "
                "the local index without the wait") in r.err
        _assert_plain(r.err)


class TestIndex:
    def test_gives_up_at_the_bound_with_one_plain_line(self, boost, sandbox,
                                                       hanging_gh):
        r, took = _timed(boost, "index", "--limit", "100", expect=1)
        assert _gh_reached(hanging_gh)
        assert took < BOUND + 8, took
        assert r.err.splitlines()[-2:] == [
            "Error: GitHub code search failed",
            "  hint: GitHub did not answer within 2s — check the network "
            "or proxy"]
        _assert_plain(r.err)


class TestSlowButAnswering:
    """Each gap well inside the bound, the whole answer 2.4 x the bound."""

    def test_discover_waits_it_out(self, boost, sandbox, slow_gh):
        r, took = _timed(boost, "discover", "slow", "answer", expect=0)
        assert took > BOUND * 2, took
        assert "octo/slow" in r.out
        assert "did not answer" not in r.err

    def test_index_waits_it_out(self, boost, sandbox, slow_gh):
        _r, took = _timed(boost, "index", "--limit", "100", expect=0)
        assert took > BOUND * 2, took
        data = json.loads((paths.cache_dir() / "discovery.json").read_text(
            encoding="utf-8"))
        assert [it["repo"] for it in data["items"]] == ["octo/slow"]

    def test_the_mcp_tool_waits_it_out(self, sandbox, slow_gh):
        t0 = time.monotonic()
        text, is_err = configuration._mcp_tool("boost_discover_github",
                                               {"query": "slow"})
        assert time.monotonic() - t0 > BOUND * 2
        assert is_err is False, text
        assert "octo/slow" in text


class TestMcpSilent:
    def test_the_mcp_tool_gives_up_at_the_bound_with_the_plain_line(
            self, sandbox, hanging_gh):
        t0 = time.monotonic()
        text, is_err = configuration._mcp_tool("boost_discover_github",
                                               {"query": "code review"})
        assert time.monotonic() - t0 < BOUND + 8
        assert _gh_reached(hanging_gh)
        assert is_err is True
        assert text == ("GitHub code search failed — GitHub did not answer "
                        "within 2s — check the network or proxy")
