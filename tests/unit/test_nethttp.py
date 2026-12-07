# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Tests for the fork-safe HTTP opener (``core/nethttp``).

The whole point of the module is to keep proxy resolution on the pure-env
``getproxies_environment()`` path and off the macOS ``_scproxy`` Obj-C path
(``getproxies()`` / ``getproxies_macosx_sysconf()``), which aborts on the child
side of a ``fork()``. These tests pin that contract.
"""
import os
import urllib.request

import pytest

from boost_cli.core import nethttp


def _proxy_handler(opener):
    for h in opener.handlers:
        if isinstance(h, urllib.request.ProxyHandler):
            return h
    return None


class TestBuildOpener:
    def test_seeds_proxyhandler_from_environment(self, monkeypatch):
        monkeypatch.setattr(urllib.request, "getproxies_environment",
                            lambda: {"https": "http://proxy.example:8080"})
        opener = nethttp.build_opener()
        handler = _proxy_handler(opener)
        assert handler is not None
        assert handler.proxies == {"https": "http://proxy.example:8080"}

    def test_no_env_proxies_installs_no_proxy_handler(self, monkeypatch):
        # No *_proxy vars -> empty map -> stdlib build_opener registers no proxy
        # handler at all. So at request time nothing consults proxy_bypass /
        # the macOS sysconf Obj-C path: the fork-safe outcome.
        monkeypatch.setattr(urllib.request, "getproxies_environment", dict)
        assert _proxy_handler(nethttp.build_opener()) is None

    def test_never_calls_getproxies_sysconf_fallback(self, monkeypatch):
        # getproxies() is the fork-unsafe entry point (its macOS branch hits
        # _scproxy). If build_opener ever routed through it, this blows up.
        def _forbidden():
            raise AssertionError("build_opener used getproxies() (fork-unsafe)")

        monkeypatch.setattr(urllib.request, "getproxies", _forbidden)
        monkeypatch.setattr(urllib.request, "getproxies_environment", dict)
        opener = nethttp.build_opener()
        assert isinstance(opener, urllib.request.OpenerDirector)

    def test_returns_opener_director(self, monkeypatch):
        monkeypatch.setattr(urllib.request, "getproxies_environment", dict)
        assert isinstance(nethttp.build_opener(),
                          urllib.request.OpenerDirector)


class TestUrlopen:
    def test_delegates_to_opener_open_with_timeout(self, monkeypatch):
        calls = {}

        class FakeOpener:
            def open(self, req, timeout):
                calls["req"] = req
                calls["timeout"] = timeout
                return "RESP"

        monkeypatch.setattr(nethttp, "build_opener", FakeOpener)
        out = nethttp.urlopen("http://x.invalid", timeout=17)
        assert out == "RESP"
        assert calls == {"req": "http://x.invalid", "timeout": 17}

    def test_forwards_the_request_object_unchanged(self, monkeypatch):
        seen = {}

        class FakeOpener:
            def open(self, req, timeout):
                seen["req"] = req
                return None

        req = urllib.request.Request("http://x.invalid")
        monkeypatch.setattr(nethttp, "build_opener", FakeOpener)
        nethttp.urlopen(req, timeout=1)
        assert seen["req"] is req

    def test_timeout_is_required(self):
        with pytest.raises(TypeError):
            nethttp.urlopen("http://x.invalid")  # type: ignore[call-arg]


class TestHardenForkSafety:
    def test_seeds_no_proxy_when_no_env_proxy(self, monkeypatch):
        # No *_proxy vars configured -> the default getproxies() would fall
        # through to the fork-unsafe macOS sysconf path. harden seeds no_proxy
        # so getproxies_environment() wins instead.
        monkeypatch.setattr(urllib.request, "getproxies_environment", dict)
        monkeypatch.delenv("no_proxy", raising=False)
        assert nethttp.harden_fork_safety() is True
        assert os.environ["no_proxy"] == "*"

    def test_respects_existing_proxy_config(self, monkeypatch):
        # A real proxy is set -> getproxies_environment() already wins and the
        # sysconf branch is unreachable, so harden must not touch the env.
        monkeypatch.setattr(urllib.request, "getproxies_environment",
                            lambda: {"https": "http://proxy.example:8080"})
        monkeypatch.delenv("no_proxy", raising=False)
        assert nethttp.harden_fork_safety() is False
        assert "no_proxy" not in os.environ

    def test_does_not_clobber_existing_no_proxy(self, monkeypatch):
        # setdefault semantics: a user's own no_proxy value survives untouched.
        monkeypatch.setattr(urllib.request, "getproxies_environment", dict)
        monkeypatch.setenv("no_proxy", "example.com")
        assert nethttp.harden_fork_safety() is True
        assert os.environ["no_proxy"] == "example.com"

    def test_idempotent(self, monkeypatch):
        monkeypatch.setattr(urllib.request, "getproxies_environment", dict)
        monkeypatch.delenv("no_proxy", raising=False)
        assert nethttp.harden_fork_safety() is True
        assert nethttp.harden_fork_safety() is True
        assert os.environ["no_proxy"] == "*"


class TestMainHardensBeforeServing:
    """`boost mcp --stdio` reaches the guard through `cli.main` alone.

    `boost mcp register` no longer writes `no_proxy=*` into a host's config
    (it disabled a user's HTTPS_PROXY), so this call is the only thing that
    keeps the no-proxy case off the macOS `_scproxy` path. Asserted on the
    environment `_route` (and so the server) actually starts with.
    """

    def _serve(self, monkeypatch, **proxies):
        from boost_cli import cli
        # Every *_proxy var, so an ambient proxy (a sandbox, a CI runner)
        # cannot decide the case. setenv first so teardown restores or
        # removes the no_proxy the guard is about to seed.
        monkeypatch.setenv("no_proxy", "")
        for key in [k for k in os.environ if k.lower().endswith("_proxy")]:
            monkeypatch.delenv(key)
        for key, value in proxies.items():
            monkeypatch.setenv(key, value)
        seen = {}

        def route(argv):
            seen["argv"] = argv
            seen["no_proxy"] = os.environ.get("no_proxy")
            return 0

        monkeypatch.setattr(cli, "_route", route)
        assert cli.main(["mcp", "--stdio"]) == 0
        assert seen["argv"] == ["mcp", "--stdio"]
        return seen["no_proxy"]

    def test_no_proxy_configured_is_seeded_before_the_server_runs(
            self, sandbox, monkeypatch):
        assert self._serve(monkeypatch) == "*"

    def test_a_configured_proxy_reaches_the_server_untouched(
            self, sandbox, monkeypatch):
        assert self._serve(monkeypatch,
                           HTTPS_PROXY="http://proxy.example:3128") is None
