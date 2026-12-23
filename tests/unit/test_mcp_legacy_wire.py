# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""The legacy MCP wire, byte for byte, as 803372d0 (1.2.275) wrote it.

``mcp_protocol`` decides whether `boost mcp --stdio` also speaks the
2026-07-28 revision. Its default, ``legacy``, is a promise that nothing on
the wire moved: every client that talks to boost today — Claude Code before
it probes, Gemini CLI, agy — must read the same bytes after the dual-era code
lands as before it. A dict comparison would not hold that promise, because
``serve_stdio`` writes ``json.dumps(msg)`` and key order is part of the
bytes. So the replies below were captured from the unmodified tree, one line
per reply, and are compared as text.

Every input that is not the dispatcher is pinned, so the golden moves only
when the protocol does:

* the server version is a fixed string, not setuptools-scm's;
* the tool registry is a fixed two-tool :class:`mcp.Registry`, not
  `boost`'s own, whose descriptions are priced for the machine and edited
  often;
* the ``instructions`` text is substituted in from the live tree at
  comparison time (``@INSTRUCTIONS@`` in the file, once per ``initialize``
  reply), with ``ai.available``
  and ``dense.status`` pinned, so an edit to that prose does not churn this
  file while every byte around it is still held.

The session mixes legacy messages with modern-shaped ones (``server/discover``
and requests carrying ``_meta["io.modelcontextprotocol/protocolVersion"]``):
under ``legacy`` those get exactly today's answers, ``-32601`` for discover
included, which is what keeps a probing client on legacy.
"""
from __future__ import annotations

import io
import json
import pathlib

import pytest

from boost_cli.core import ai, dense, mcp, paths
from boost_cli.errors import BoostError

GOLDEN = pathlib.Path(__file__).parent / "data" / "mcp_legacy_wire.jsonl"
VERSION = "0.0.0+golden"
PLACEHOLDER = '"@INSTRUCTIONS@"'

#: A dense store that was never built: the commonest machine, and one whose
#: `engine_note` reads no file the test does not control.
UNBUILT = {"ready": False, "degraded": False, "reason": "no-store",
           "provider": None, "store_exists": False}

MODERN = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
          "io.modelcontextprotocol/clientInfo": {"name": "probe",
                                                 "version": "0"},
          "io.modelcontextprotocol/clientCapabilities": {}}

INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                         "clientInfo": {"name": "probe", "version": "0"}}}

#: What a legacy client sends. Under either flag value these answers are the
#: golden's, byte for byte.
LEGACY_CLIENT = [
    INITIALIZE,
    {"jsonrpc": "2.0", "method": "notifications/initialized"},
    {"jsonrpc": "2.0", "id": 2, "method": "ping"},
    {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
    {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
     "params": {"name": "echo", "arguments": {"text": "hi"}}},
    {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
     "params": {"name": "refuse", "arguments": {}}},
    {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
     "params": {"name": "nope", "arguments": {}}},
    {"jsonrpc": "2.0", "id": 7, "method": "resources/list"},
    {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": []},
    {"jsonrpc": "2.0", "id": 9, "method": "initialize",
     "params": {"_meta": MODERN}},
]

#: What a modern client sends. Under ``legacy`` each is answered as today.
MODERN_CLIENT = [
    {"jsonrpc": "2.0", "id": 10, "method": "server/discover",
     "params": {"_meta": MODERN}},
    {"jsonrpc": "2.0", "id": 11, "method": "server/discover"},
    {"jsonrpc": "2.0", "id": 12, "method": "tools/list",
     "params": {"_meta": MODERN}},
    {"jsonrpc": "2.0", "id": 13, "method": "tools/call",
     "params": {"name": "echo", "arguments": {"text": "hi"},
                "_meta": MODERN}},
    {"jsonrpc": "2.0", "id": 14, "method": "ping",
     "params": {"_meta": MODERN}},
    {"jsonrpc": "2.0", "id": 15, "method": "resources/list",
     "params": {"_meta": MODERN}},
    {"jsonrpc": "2.0", "id": 16, "method": "tools/list",
     "params": {"_meta": dict(
         MODERN, **{"io.modelcontextprotocol/protocolVersion":
                    "1900-01-01"})}},
]


def fixed_registry() -> mcp.Registry:
    """Two tools: one that answers, one that refuses."""
    reg = mcp.Registry()
    reg.register("echo", "says its text back",
                 {"type": "object",
                  "properties": {"text": {"type": "string"}}},
                 lambda args: (args.get("text", ""), False))

    def refuse(_args):
        raise BoostError("refused on purpose", hint="this is the hint")
    reg.register("refuse", "always refuses", {"type": "object"}, refuse)
    return reg


def pin_machine(monkeypatch) -> None:
    """The machine state the golden was captured under."""
    monkeypatch.setattr(ai, "available", lambda: False)
    monkeypatch.setattr(dense, "status", lambda **_kw: dict(UNBUILT))


@pytest.fixture()
def pinned(sandbox, monkeypatch):
    pin_machine(monkeypatch)
    return sandbox


def live_instructions() -> str:
    return mcp.instructions(ai_available=False) + mcp.engine_note()


def replay(messages, **kw) -> str:
    """Run the real stdio loop over ``messages``; return what it wrote."""
    stdin = io.StringIO("".join(json.dumps(m) + "\n" for m in messages))
    stdout = io.StringIO()
    rc = mcp.serve_stdio(fixed_registry(), version=VERSION,
                         stdin=stdin, stdout=stdout, **kw)
    assert rc == 0
    return stdout.getvalue()


def golden_text() -> str:
    return GOLDEN.read_text(encoding="utf-8").replace(
        PLACEHOLDER, json.dumps(live_instructions()))


def golden_lines() -> dict[object, str]:
    """Each golden reply line, keyed by the id it answers."""
    return {json.loads(line)["id"]: line + "\n"
            for line in golden_text().splitlines()}


class TestTheLegacyWireIsByteIdentical:

    def test_the_placeholder_stands_only_for_instructions(self):
        # Two `initialize` requests in the session (ids 1 and 9), so two
        # instructions fields, and the placeholder appears nowhere else.
        raw = GOLDEN.read_text(encoding="utf-8")
        assert raw.count(PLACEHOLDER) == 2
        replies = {json.loads(line)["id"]: json.loads(line)
                   for line in raw.splitlines()}
        for rid in (1, 9):
            assert replies[rid]["result"]["instructions"] == "@INSTRUCTIONS@"

    def test_every_reply_matches_the_capture_from_803372d0(self, pinned):
        assert replay(LEGACY_CLIENT + MODERN_CLIENT) == golden_text()

    def test_a_corrupt_config_file_changes_no_byte(self, pinned):
        # serve_stdio reads `mcp_protocol` before the first message; over a
        # config.json that does not parse it must still be legacy, exactly.
        paths.ensure_dirs()
        paths.config_path().write_text('{bad', encoding="utf-8")
        assert replay(LEGACY_CLIENT + MODERN_CLIENT) == golden_text()

    def test_server_discover_is_still_method_not_found(self, pinned):
        # The one answer that keeps a probing client on legacy.
        lines = golden_lines()
        for rid in (10, 11):
            assert json.loads(lines[rid])["error"] == {
                "code": -32601, "message": "method not found: server/discover"}

    def test_the_initialize_reply_names_the_2024_revision(self, pinned):
        first = json.loads(golden_lines()[1])
        assert first["result"]["protocolVersion"] == "2024-11-05"
        assert first["result"]["capabilities"] == {"tools": {}}
        assert "resultType" not in first["result"]
