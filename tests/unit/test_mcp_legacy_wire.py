# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""The legacy MCP wire, byte for byte, as 803372d0 (1.2.275) wrote it.

``mcp_protocol`` decides whether `boost mcp --stdio` also speaks the
2026-07-28 revision. Its default, ``legacy``, is a promise that nothing on
the wire moved: every client that talks to boost today — Claude Code before
it probes, Gemini CLI, agy — must read the same bytes after the dual-era code
lands as before it. A dict comparison would not hold that promise, because
``serve_stdio`` writes ``json.dumps(msg)`` and key order is part of the
bytes. So the replies in ``data/mcp_legacy_wire.jsonl`` were captured from
the unmodified tree, one line per reply, and are compared as text. The
session, the registry and the pins live in ``tests/_mcp_wire_support.py``,
which the dual-era tests share.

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

import json

import pytest
from _mcp_wire_support import (
    GOLDEN,
    LEGACY_CLIENT,
    MODERN_CLIENT,
    PLACEHOLDER,
    golden_lines,
    golden_text,
    pin_machine,
    replay,
)

from boost_cli.core import paths


@pytest.fixture()
def pinned(sandbox, monkeypatch):
    pin_machine(monkeypatch)
    return sandbox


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
