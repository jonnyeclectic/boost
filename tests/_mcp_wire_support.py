# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""What the MCP wire tests share: the pinned session and the 803372d0 golden.

``tests/unit/test_mcp_legacy_wire.py`` holds the legacy wire to these bytes and
``tests/unit/test_mcp_dual_era.py`` replays the same sessions under ``dual``.
They live here rather than in either test module because a test module that
imports another is one pytest never meant to share — and the dependency
canary (``test_canary_deps``) would rightly ask what ``test_mcp_legacy_wire``
is. See the legacy test's docstring for why every input is pinned.
"""
from __future__ import annotations

import io
import json
import pathlib

from boost_cli.core import ai, dense, mcp
from boost_cli.errors import BoostError

GOLDEN = (pathlib.Path(__file__).parent / "unit" / "data"
          / "mcp_legacy_wire.jsonl")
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
