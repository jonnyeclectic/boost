# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Which MCP protocol era `boost mcp --stdio` speaks, and the modern era's rules.

MCP revision 2026-07-28 dropped the ``initialize`` handshake: every request
carries its protocol version in ``_meta``, a client discovers a server with
``server/discover``, and every result carries ``resultType``. A stdio client
that speaks both eras probes with ``server/discover`` and treats any error
that is not a recognised modern one (``-32601`` included) as "legacy". That
probe is why the switch exists: the moment boost answers it, a probing host
moves every later message onto the modern path, so the change ships behind a
flag and turning the flag off is the rollback.

``mcp_protocol`` takes two values:

* ``legacy`` (the default) — the server as it was: ``initialize``, ``ping``,
  ``tools/list`` and ``tools/call``, everything else ``-32601``,
  ``server/discover`` included. Byte for byte;
  ``tests/unit/test_mcp_legacy_wire.py`` holds the capture.
* ``dual`` — a dual-era server in the spec's sense. ``initialize`` still
  selects legacy and gets the same reply; ``server/discover`` and any
  request carrying ``_meta["io.modelcontextprotocol/protocolVersion"]`` are
  served statelessly under 2026-07-28; anything else is legacy.

This module holds the pure parts: reading the flag, classifying a request,
the version and metadata checks, and the one function that stamps a modern
result. :func:`mcp.handle_request` does the dispatch.

Sources, read 2026-12-22 (re-check them against a newer revision):
modelcontextprotocol.io/specification/2026-07-28 — ``changelog``,
``basic/index`` (``_meta`` keys, error codes, ``resultType``),
``basic/versioning`` (negotiation, dual-era servers, the compatibility
matrix), ``basic/transports/stdio`` (the probe), ``server/discover`` and
``server/utilities/caching``.
"""
from __future__ import annotations

import os

LEGACY = "legacy"
DUAL = "dual"
#: What ``mcp_protocol`` / ``BOOST_MCP_PROTOCOL`` accept, default first.
MODES = (LEGACY, DUAL)
CONFIG_KEY = "mcp_protocol"
ENV = "BOOST_MCP_PROTOCOL"


def parse_mode(value: object) -> str | None:
    """``value`` as one of :data:`MODES`, or ``None`` if it is not one.

    Case and surrounding whitespace are forgiven, as ``config set`` forgives
    them; anything that is not a string is not a mode.
    """
    if not isinstance(value, str):
        return None
    word = value.strip().lower()
    return word if word in MODES else None


def mode() -> str:
    """The era the server speaks: ``BOOST_MCP_PROTOCOL``, then config, else legacy.

    Never raises. The caller is a server an agent launched, and a server
    that dies at startup over a hand-edited value is no MCP at all, so a
    value neither source can read falls through — the variable to the
    config key, the key to ``legacy``, which is the answer that changes
    nothing on the wire — and is logged on the way.
    """
    from . import config

    raw_env = os.environ.get(ENV)
    if raw_env is not None:
        chosen = parse_mode(raw_env)
        if chosen:
            return chosen
        if raw_env.strip():
            _unreadable("%s=%r" % (ENV, raw_env))
    # Spelled out rather than CONFIG_KEY: test_config's "every default has a
    # reader" check finds readers by the literal key.
    stored = config.get("mcp_protocol", LEGACY)
    chosen = parse_mode(stored)
    if chosen:
        return chosen
    _unreadable("%s %s" % (CONFIG_KEY, _shown(stored)))
    return LEGACY


def _shown(value: object) -> str:
    return repr(value) if isinstance(value, str) else type(value).__name__


def _unreadable(what: str) -> None:
    from . import logs
    logs.get_logger().warning(
        "mcp: ignoring %s — expected one of %s", what, ", ".join(MODES))
