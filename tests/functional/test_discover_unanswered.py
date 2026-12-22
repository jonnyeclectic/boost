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
The bound is patched down to one second so the test does not wait out the
real one.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time

import pytest

from boost_cli.core import discovery as discovery_core
from boost_cli.core import paths

pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="a Python script stands in for gh")

BOUND = 1
RAW = ("Command '[", 'Get "', "context deadline", "timed out after",
       "Traceback")


@pytest.fixture()
def silent_network():
    """A listener on an ephemeral port that accepts and never replies."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(16)
    srv.settimeout(0.2)
    held: list[socket.socket] = []
    stop = threading.Event()

    def serve():
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except OSError:
                continue
            held.append(conn)

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    yield "http://127.0.0.1:%d" % srv.getsockname()[1], held
    stop.set()
    t.join(2)
    for c in held:
        c.close()
    srv.close()


@pytest.fixture()
def hanging_gh(tmp_path, monkeypatch, silent_network):
    """`gh` on PATH that connects to $HTTPS_PROXY and waits for an answer."""
    proxy, held = silent_network
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        "#!%s\n"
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
    monkeypatch.setattr(discovery_core, "GH_SEARCH_TIMEOUT", BOUND)
    return held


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
        assert hanging_gh, "gh never reached the listener — proved nothing"
        assert took < BOUND + 8, took
        assert r.err.splitlines()[-2:] == [
            "Error: GitHub code search failed",
            "  hint: GitHub did not answer within 1 s — check the network "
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
            "hint": "GitHub did not answer within 1 s — check the network "
                    "or proxy"}

    def test_with_an_index_to_show_it_falls_back_and_names_local(
            self, boost, sandbox, hanging_gh):
        _seed_index([{"repo": "octo/reviews", "path": "skills/code-review/"
                      "SKILL.md", "url": "https://github.com/octo/reviews",
                      "description": "code review skills"}])
        r, took = _timed(boost, "discover", "code", "review", expect=0)
        assert took < BOUND + 8, took
        assert "octo/reviews" in r.out
        assert ("GitHub code search failed — falling back to the local index"
                in " ".join(r.err.split()))
        assert ("GitHub did not answer within 1 s — check the network or "
                "proxy; `boost discover --local code review` answers from "
                "the local index without the wait") in r.err
        _assert_plain(r.err)


class TestIndex:
    def test_gives_up_at_the_bound_with_one_plain_line(self, boost, sandbox,
                                                       hanging_gh):
        r, took = _timed(boost, "index", "--limit", "100", expect=1)
        assert hanging_gh
        assert took < BOUND + 8, took
        assert r.err.splitlines()[-2:] == [
            "Error: gh api timed out on page 1",
            "  hint: GitHub did not answer within 1 s — check the network "
            "or proxy"]
        _assert_plain(r.err)
