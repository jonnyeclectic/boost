# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: `gh api` is bounded on silence, not on how long it takes.

A bound on the whole call failed a slow GitHub that was answering all along.
`gh` prints nothing until the response body arrives, and it holds back the
first few kilobytes of that (measured on gh 2.108.0: no output during the
headers or the first 4 KB chunk), so its output is a late and partial view of
the network. :func:`discovery.run_gh` therefore takes two signs of life, and
either is enough: :func:`discovery.network_answers` — the network path gh
takes answering a connection at all — or a byte from gh itself. With neither
inside :data:`discovery.GH_SEARCH_TIMEOUT`, the call is given up; with
either, it runs to :data:`discovery.GH_CALL_TIMEOUT`, base's bound.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time

import pytest

from boost_cli.core import discovery


@pytest.fixture()
def listener():
    """Start TCP listeners on ephemeral ports; ``reply(conn, data)`` decides
    what each connection gets once its first bytes arrive (None: silence)."""
    servers: list[socket.socket] = []
    held: list[socket.socket] = []
    stop = threading.Event()

    def start(reply=None):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        srv.settimeout(0.1)
        servers.append(srv)
        got: list[bytes] = []

        def serve_one(conn):
            try:
                conn.settimeout(5)
                data = conn.recv(4096)
            except OSError:
                return
            got.append(data)
            if reply is not None:
                reply(conn, data)

        def serve():
            while not stop.is_set():
                try:
                    conn, _ = srv.accept()
                except OSError:
                    continue
                held.append(conn)
                threading.Thread(target=serve_one, args=(conn,),
                                 daemon=True).start()

        threading.Thread(target=serve, daemon=True).start()
        return srv.getsockname()[1], got

    yield start
    stop.set()
    for s in held + servers:
        s.close()


def _env(**kw):
    return {k: v for k, v in kw.items() if v is not None}


class TestApiHost:
    @pytest.mark.parametrize(("env", "want"), [
        ({}, ("api.github.com", 443)),
        ({"GH_HOST": "github.com"}, ("api.github.com", 443)),
        ({"GH_HOST": " GitHub.com "}, ("api.github.com", 443)),
        ({"GH_HOST": "ghe.corp"}, ("ghe.corp", 443)),
        ({"GH_HOST": "GHE.Corp:8443"}, ("ghe.corp", 8443)),
        ({"GH_HOST": ""}, ("api.github.com", 443)),
    ])
    def test_the_host_gh_api_talks_to(self, env, want):
        assert discovery.gh_api_host(env) == want


class TestNetworkAnswers:
    def test_a_proxy_that_accepts_and_says_nothing_is_silence(self, listener):
        port, got = listener()
        t0 = time.monotonic()
        assert discovery.network_answers(
            0.5, _env(HTTPS_PROXY="http://127.0.0.1:%d" % port)) is False
        took = time.monotonic() - t0
        assert 0.4 < took < 3, took
        # It asked the proxy for the host gh would ask it for.
        assert got == [b"CONNECT api.github.com:443 HTTP/1.1\r\n"
                       b"Host: api.github.com:443\r\n\r\n"]

    def test_a_proxy_that_answers_anything_is_an_answer(self, listener):
        port, _ = listener(lambda c, d: c.sendall(
            b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n"))
        t0 = time.monotonic()
        assert discovery.network_answers(
            5, _env(HTTPS_PROXY="http://127.0.0.1:%d" % port)) is True
        assert time.monotonic() - t0 < 2

    def test_a_proxy_that_hangs_up_is_an_answer(self, listener):
        port, _ = listener(lambda c, d: c.close())
        assert discovery.network_answers(
            5, _env(HTTPS_PROXY="http://127.0.0.1:%d" % port)) is True

    def test_a_refused_proxy_is_an_answer_gh_will_word(self, listener):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.close()
        t0 = time.monotonic()
        # Windows retries a refused SYN and reports it after ~2 s, so the
        # bound is wide and the check is only that the refusal, not the
        # bound, ended the wait.
        assert discovery.network_answers(
            10, _env(HTTPS_PROXY="http://127.0.0.1:%d" % port)) is True
        assert time.monotonic() - t0 < 5

    def test_a_proxy_without_a_scheme_is_http(self, listener):
        port, got = listener()
        assert discovery.network_answers(
            0.3, _env(HTTPS_PROXY="127.0.0.1:%d" % port)) is False
        assert got[0].startswith(b"CONNECT api.github.com:443 ")

    def test_upper_case_wins_as_it_does_for_gh(self, listener):
        silent, _ = listener()
        talks, _ = listener(lambda c, d: c.sendall(b"H"))
        assert discovery.network_answers(0.3, _env(
            HTTPS_PROXY="http://127.0.0.1:%d" % silent,
            https_proxy="http://127.0.0.1:%d" % talks)) is False
        assert discovery.network_answers(0.3, _env(
            https_proxy="http://127.0.0.1:%d" % talks)) is True

    def test_gh_host_is_the_target_asked_for(self, listener):
        port, got = listener()
        discovery.network_answers(0.3, _env(
            HTTPS_PROXY="http://127.0.0.1:%d" % port, GH_HOST="ghe.corp:8443"))
        assert got[0].startswith(b"CONNECT ghe.corp:8443 HTTP/1.1\r\n")

    def test_no_proxy_sends_it_direct_and_a_connect_is_the_answer(
            self, listener):
        silent, got = listener()
        target, _ = listener()
        env = _env(HTTPS_PROXY="http://127.0.0.1:%d" % silent,
                   GH_HOST="127.0.0.1:%d" % target, NO_PROXY="127.0.0.1")
        assert discovery.network_answers(0.3, env) is True
        assert got == []
        env["no_proxy"] = env.pop("NO_PROXY")
        assert discovery.network_answers(0.3, env) is True
        assert got == []

    def test_no_proxy_for_another_host_still_uses_the_proxy(self, listener):
        silent, got = listener()
        assert discovery.network_answers(0.3, _env(
            HTTPS_PROXY="http://127.0.0.1:%d" % silent,
            NO_PROXY="example.com")) is False
        assert len(got) == 1

    def test_a_socks_proxy_is_greeted_and_must_reply(self, listener):
        silent, got = listener()
        assert discovery.network_answers(0.3, _env(
            HTTPS_PROXY="socks5://127.0.0.1:%d" % silent)) is False
        assert got == [b"\x05\x01\x00"]
        talks, _ = listener(lambda c, d: c.sendall(b"\x05\x00"))
        assert discovery.network_answers(0.3, _env(
            HTTPS_PROXY="socks5h://127.0.0.1:%d" % talks)) is True

    def test_a_proxy_it_cannot_speak_to_counts_its_connect(self, listener):
        # An https:// proxy wants TLS first; a connection accepted is all
        # this can see, so it does not claim silence.
        silent, _got = listener()
        assert discovery.network_answers(0.3, _env(
            HTTPS_PROXY="https://127.0.0.1:%d" % silent)) is True

    def test_a_connect_that_times_out_is_silence(self, monkeypatch):
        seen = []

        def blackhole(addr, timeout):
            seen.append((addr, timeout))
            raise TimeoutError("timed out")

        monkeypatch.setattr(discovery.socket, "create_connection", blackhole)
        assert discovery.network_answers(7, {}) is False
        assert seen == [(("api.github.com", 443), 7)]

    @pytest.mark.parametrize(("proxy", "want"), [
        ("http://proxy.corp", ("proxy.corp", 80)),
        ("proxy.corp", ("proxy.corp", 80)),
        ("https://proxy.corp", ("proxy.corp", 443)),
        ("socks5://proxy.corp", ("proxy.corp", 1080)),
        ("socks5h://proxy.corp", ("proxy.corp", 1080)),
        ("socks5://proxy.corp:9050", ("proxy.corp", 9050)),
    ])
    def test_a_proxy_without_a_port_is_dialled_where_gh_dials_it(
            self, monkeypatch, proxy, want):
        # Go's default port for the proxy's scheme, which gh follows.
        seen = []

        def blackhole(addr, timeout):
            seen.append(addr)
            raise TimeoutError("timed out")

        monkeypatch.setattr(discovery.socket, "create_connection", blackhole)
        assert discovery.network_answers(1, {"HTTPS_PROXY": proxy}) is False
        assert seen == [want]

    def test_the_wait_for_a_reply_is_what_the_connect_left_of_the_bound(
            self, monkeypatch):
        # One bound for the whole probe: a connect that took 0.6 s of a 1 s
        # bound leaves at most 0.4 s to hear back, not another full second.
        waits = []

        class Sock:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def settimeout(self, s):
                waits.append(s)

            def sendall(self, data):
                pass

            def recv(self, n):
                raise TimeoutError("timed out")

        def slow_connect(addr, timeout):
            time.sleep(0.6)
            return Sock()

        monkeypatch.setattr(discovery.socket, "create_connection",
                            slow_connect)
        assert discovery.network_answers(
            1, {"HTTPS_PROXY": "http://proxy.corp:3128"}) is False
        assert len(waits) == 1
        # 0.45, not 0.4: Windows' clock ticks every ~16 ms, so a 0.6 s sleep
        # can measure 0.594 there. Still far from another full second.
        assert 0 < waits[0] <= 0.45, waits

    def test_a_failed_lookup_is_an_answer_not_silence(self, monkeypatch):
        def no_dns(addr, timeout):
            raise socket.gaierror(8, "nodename nor servname provided")

        monkeypatch.setattr(discovery.socket, "create_connection", no_dns)
        assert discovery.network_answers(7, {}) is True

    def test_it_reads_os_environ_by_default(self, monkeypatch, listener):
        port, got = listener()
        monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:%d" % port)
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        monkeypatch.delenv("GH_HOST", raising=False)
        assert discovery.network_answers(0.3) is False
        assert len(got) == 1


def _child(code: str) -> list[str]:
    return [sys.executable, "-I", "-S", "-c", code]


class TestRunGh:
    def test_silence_everywhere_gives_up_at_the_bound(self, tmp_path):
        mark = tmp_path / "late"
        t0 = time.monotonic()
        with pytest.raises(subprocess.TimeoutExpired) as e:
            discovery.run_gh(
                _child("import time; time.sleep(30); open(%r, 'w')"
                       % str(mark)),
                timeout=0.6, total=30, probe=lambda s: time.sleep(30))
        took = time.monotonic() - t0
        assert e.value.timeout == 0.6
        assert 0.5 < took < 5, took
        time.sleep(0.2)
        assert not mark.exists()

    def test_a_network_that_answers_lets_a_slow_call_finish(self):
        t0 = time.monotonic()
        proc = discovery.run_gh(
            _child("import time; time.sleep(1.5); print('{\"items\": []}')"),
            timeout=0.5, total=30, probe=lambda s: True)
        assert time.monotonic() - t0 > 1.4
        assert (proc.returncode, proc.stdout, proc.stderr) == (
            0, '{"items": []}\n', "")

    def test_a_byte_from_gh_is_a_sign_of_life_too(self):
        proc = discovery.run_gh(
            _child("import sys, time; sys.stderr.write('.'); sys.stderr.flush();"
                   " time.sleep(1.5); print('done')"),
            timeout=0.6, total=30, probe=lambda s: False)
        assert (proc.returncode, proc.stdout, proc.stderr) == (0, "done\n",
                                                               ".")

    def test_a_probe_that_finds_silence_does_not_end_a_call_already_heard(
            self):
        proc = discovery.run_gh(
            _child("import time; print('x', flush=True); time.sleep(1.2)"),
            timeout=0.5, total=30, probe=lambda s: False)
        assert proc.returncode == 0

    def test_gh_failing_fast_is_its_own_answer(self):
        t0 = time.monotonic()
        proc = discovery.run_gh(
            _child("import sys; sys.stderr.write('gh: not logged in');"
                   " sys.exit(4)"),
            timeout=5, total=30, probe=lambda s: time.sleep(30))
        assert time.monotonic() - t0 < 4
        assert (proc.returncode, proc.stderr) == (4, "gh: not logged in")

    def test_the_total_bound_still_holds_behind_an_answering_network(self):
        with pytest.raises(subprocess.TimeoutExpired) as e:
            discovery.run_gh(_child("import time; time.sleep(30)"),
                             timeout=0.3, total=1, probe=lambda s: True)
        assert e.value.timeout == 1

    def test_a_probe_that_raises_does_not_claim_silence(self):
        def broken(seconds):
            raise RuntimeError("probe bug")

        proc = discovery.run_gh(
            _child("import time; time.sleep(1); print('ok')"),
            timeout=0.4, total=30, probe=broken)
        assert proc.stdout == "ok\n"

    def test_the_probe_gets_the_bound(self):
        seen = []
        discovery.run_gh(_child("pass"), timeout=3, total=30,
                         probe=lambda s: seen.append(s) or True)
        time.sleep(0.1)
        assert seen == [3]

    def test_output_is_utf8_whatever_the_locale(self):
        proc = discovery.run_gh(
            _child("import sys; sys.stdout.buffer.write("
                   "'revisión \\u2192'.encode() + b'\\xff')"),
            timeout=5, total=30, probe=lambda s: True)
        assert proc.stdout == "revisión \u2192\ufffd"

    def test_line_endings_read_as_subprocess_run_text_mode_read_them(self):
        # What base's subprocess.run(text=True) handed on: universal newlines.
        proc = discovery.run_gh(
            _child("import sys; sys.stdout.buffer.write(b'a\\r\\nb\\rc\\n');"
                   " sys.stderr.buffer.write(b'gh: no\\r\\n')"),
            timeout=5, total=30, probe=lambda s: True)
        assert (proc.stdout, proc.stderr) == ("a\nb\nc\n", "gh: no\n")

    def test_gh_reads_nothing_of_boosts_own_stdin(self):
        # Under `boost mcp serve` stdin is the client's JSON-RPC stream; gh
        # gets an empty one, so it can neither take from it nor wait on it.
        r, w = os.pipe()
        os.write(w, b'{"jsonrpc": "2.0"}\n')
        os.close(w)
        saved = os.dup(0)
        try:
            os.dup2(r, 0)
            proc = discovery.run_gh(
                _child("import sys; print(len(sys.stdin.buffer.read()))"),
                timeout=5, total=5, probe=lambda s: True)
        finally:
            os.dup2(saved, 0)
            os.close(saved)
            os.close(r)
        assert proc.stdout == "0\n"

    def test_output_is_read_to_its_end_before_the_call_returns(
            self, monkeypatch):
        # gh exiting is not its output having been read: a reader still
        # draining the pipe is waited for.
        drain = discovery._drain

        def late(stream, sink, heard):
            time.sleep(0.3)
            drain(stream, sink, heard)

        monkeypatch.setattr(discovery, "_drain", late)
        proc = discovery.run_gh(_child("print('tail')"), timeout=5, total=30,
                                probe=lambda s: True)
        assert proc.stdout == "tail\n"

    def test_a_large_answer_is_read_whole(self):
        proc = discovery.run_gh(
            _child("import sys; sys.stdout.write('x' * 300000)"),
            timeout=5, total=30, probe=lambda s: True)
        assert len(proc.stdout) == 300000

    def test_the_bounds_default_to_the_module_constants(self, monkeypatch):
        monkeypatch.setattr(discovery, "GH_SEARCH_TIMEOUT", 0.4)
        monkeypatch.setattr(discovery, "GH_CALL_TIMEOUT", 30)
        with pytest.raises(subprocess.TimeoutExpired) as e:
            discovery.run_gh(_child("import time; time.sleep(30)"),
                             probe=lambda s: False)
        assert e.value.timeout == 0.4

    def test_a_missing_program_raises_oserror_as_subprocess_run_did(self):
        with pytest.raises(OSError):
            discovery.run_gh(["/nonexistent/gh-for-boost-tests"], timeout=1,
                             total=2, probe=lambda s: True)


def test_the_call_bound_is_bases_and_above_the_idle_one():
    assert discovery.GH_CALL_TIMEOUT == 120
    assert discovery.GH_SEARCH_TIMEOUT < discovery.GH_CALL_TIMEOUT
