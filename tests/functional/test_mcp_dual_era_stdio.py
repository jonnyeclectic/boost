# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost mcp --stdio` under both ``mcp_protocol`` values, with boost's own tools.

The unit tests hold the dispatcher to a golden capture over a fixed
two-tool registry. These drive the real command — the seven tools, the
machine-priced descriptions, the real ``instructions`` — and compare the two
modes with each other rather than with a file, so editing a tool description
never touches them:

* a legacy client reads the same bytes whether the flag is ``legacy`` or
  ``dual`` (Gemini CLI, agy and Claude Code before it probes);
* a modern client under ``dual`` gets the same tools and the same tool
  output, inside the 2026-07-28 envelope;
* on fresh processes, as a stdio host runs them, a probe reads ``legacy``
  as legacy (``-32601``) and ``dual`` as modern (a ``DiscoverResult``), and
  the client's next process is served in the era the probe chose.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientInfo": {"name": "probe",
                                               "version": "0"},
        "io.modelcontextprotocol/clientCapabilities": {}}


def _rpc(rid, method, **params):
    msg = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params:
        msg["params"] = params
    return msg


LEGACY_SESSION = [
    _rpc(1, "initialize", protocolVersion="2024-11-05", capabilities={},
         clientInfo={"name": "probe", "version": "0"}),
    {"jsonrpc": "2.0", "method": "notifications/initialized"},
    _rpc(2, "tools/list"),
    _rpc(3, "tools/call", name="boost_list", arguments={}),
    _rpc(4, "tools/call", name="boost_info", arguments={"name": "zzz"}),
    _rpc(5, "ping"),
    _rpc(6, "no/such"),
]
MODERN_SESSION = [
    _rpc(1, "server/discover", _meta=META),
    _rpc(2, "tools/list", _meta=META),
    _rpc(3, "tools/call", name="boost_list", arguments={}, _meta=META),
    _rpc(4, "tools/call", name="boost_info", arguments={"name": "zzz"},
         _meta=META),
]


def _wire(messages) -> str:
    return "".join(json.dumps(m) + "\n" for m in messages)


def _in_process(boost, monkeypatch, messages) -> str:
    monkeypatch.setattr(sys, "stdin", io.StringIO(_wire(messages)))
    return boost("mcp", "--stdio").out


def _replies(text: str) -> dict:
    return {m["id"]: m for m in map(json.loads, text.splitlines())}


class TestInProcess:

    def test_a_legacy_client_reads_the_same_bytes_under_dual(
            self, boost, monkeypatch):
        legacy = _in_process(boost, monkeypatch, LEGACY_SESSION)
        monkeypatch.setenv("BOOST_MCP_PROTOCOL", "dual")
        dual = _in_process(boost, monkeypatch, LEGACY_SESSION)
        assert dual == legacy
        assert len(legacy.splitlines()) == 6

    def test_a_modern_client_gets_the_same_tools_in_the_new_envelope(
            self, boost, monkeypatch):
        old = _replies(_in_process(boost, monkeypatch, LEGACY_SESSION))
        monkeypatch.setenv("BOOST_MCP_PROTOCOL", "dual")
        new = _replies(_in_process(boost, monkeypatch, MODERN_SESSION))
        disc = new[1]["result"]
        assert disc["supportedVersions"] == ["2026-07-28"]
        assert disc["instructions"] == old[1]["result"]["instructions"]
        assert disc["_meta"]["io.modelcontextprotocol/serverInfo"] == \
            old[1]["result"]["serverInfo"]
        assert new[2]["result"]["tools"] == old[2]["result"]["tools"]
        for rid in (3, 4):
            want = old[rid]["result"]
            got = new[rid]["result"]
            assert got["content"] == want["content"]
            assert got.get("isError") == want.get("isError")
            assert got["resultType"] == "complete"
            assert "ttlMs" not in got
        for rid in (1, 2):
            assert new[rid]["result"]["ttlMs"] == 300000
            assert new[rid]["result"]["cacheScope"] == "private"

    def test_config_set_reaches_the_server(self, boost, monkeypatch):
        probe = [MODERN_SESSION[0]]
        before = _replies(_in_process(boost, monkeypatch, probe))[1]
        assert before["error"]["code"] == -32601
        boost("config", "set", "mcp_protocol", "dual")
        after = _replies(_in_process(boost, monkeypatch, probe))[1]
        assert after["result"]["resultType"] == "complete"
        boost("config", "set", "mcp_protocol", "legacy")    # the rollback
        again = _replies(_in_process(boost, monkeypatch, probe))[1]
        assert again == before


class TestFreshProcesses:
    """One process per connection, as a stdio host runs them."""

    def _serve(self, messages, **env) -> dict:
        proc = subprocess.run(
            [sys.executable, "-m", "boost_cli", "mcp", "--stdio"],
            input=_wire(messages), capture_output=True, text=True,
            encoding="utf-8", timeout=120,
            env=dict(os.environ, PYTHONPATH=str(ROOT),
                     PYTHONIOENCODING="utf-8", **env))
        assert proc.returncode == 0, proc.stderr
        return _replies(proc.stdout)

    def test_legacy_probe_falls_back_to_initialize(self, sandbox):
        probe = self._serve(MODERN_SESSION[:1])
        assert probe[1]["error"]["code"] == -32601    # non-modern -> legacy
        session = self._serve(LEGACY_SESSION[:3])
        assert session[1]["result"]["protocolVersion"] == "2024-11-05"
        assert "resultType" not in session[2]["result"]

    def test_dual_probe_stays_modern(self, sandbox):
        probe = self._serve(MODERN_SESSION[:1], BOOST_MCP_PROTOCOL="dual")
        assert probe[1]["result"]["supportedVersions"] == ["2026-07-28"]
        session = self._serve(MODERN_SESSION[1:], BOOST_MCP_PROTOCOL="dual")
        assert [session[r]["result"]["resultType"] for r in (2, 3, 4)] == \
            ["complete"] * 3

    def test_a_flag_value_boost_cannot_read_serves_legacy(self, sandbox):
        # A typo in the variable must not cost the host its server.
        probe = self._serve(MODERN_SESSION[:1], BOOST_MCP_PROTOCOL="modern")
        assert probe[1]["error"]["code"] == -32601
