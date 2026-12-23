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
    # reader" check finds readers by the literal key. No default argument:
    # DEFAULTS holds the key, so the merged config always has it.
    stored = config.get("mcp_protocol")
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


# ── the modern era (2026-07-28) ───────────────────────────────────────────
MODERN_VERSION = "2026-07-28"
#: What `server/discover` offers and what a request's `_meta` may name. The
#: 2024-11-05 revision is not here: it is reached through `initialize`, and a
#: client that put it in `_meta` would be asking for per-request semantics
#: that revision never had.
SUPPORTED_VERSIONS = (MODERN_VERSION,)

DISCOVER = "server/discover"
VERSION_KEY = "io.modelcontextprotocol/protocolVersion"
CAPABILITIES_KEY = "io.modelcontextprotocol/clientCapabilities"
SERVER_INFO_KEY = "io.modelcontextprotocol/serverInfo"

INVALID_PARAMS = -32602
#: `UnsupportedProtocolVersion`, renumbered from -32004 late in the revision
#: (changelog, minor change 12). A stdio client reads it as "modern, but not
#: this version" and retries rather than falling back to `initialize`.
UNSUPPORTED_PROTOCOL_VERSION = -32022

#: Freshness hints on every result of a method :func:`requires_cache_hints`
#: names. Private because every answer describes this user's machine (the
#: tool descriptions are priced for it, the instructions name its search
#: engine); five minutes because that is how long `tools/list` is fair to
#: reuse, and a client can always re-fetch sooner.
TTL_MS = 300_000
CACHE_SCOPE = "private"


def request_meta(req: dict) -> dict | None:
    """``params._meta`` when both are objects, else ``None``."""
    params = req.get("params")
    meta = params.get("_meta") if isinstance(params, dict) else None
    return meta if isinstance(meta, dict) else None


def is_modern(req: dict, method: str) -> bool:
    """Whether a dual-era server serves ``req`` under 2026-07-28.

    ``initialize`` selects legacy whatever it carries — the spec's rule, and
    the one that keeps every legacy client's first reply what it was.
    ``server/discover`` is modern whatever it carries: it is the probe, and
    an error to a probe reads as "legacy". Anything else is modern exactly
    when it declares a protocol version in ``_meta``; a request without one
    is a legacy client's, answered as before.
    """
    if method == "initialize":
        return False
    if method == DISCOVER:
        return True
    meta = request_meta(req)
    return meta is not None and VERSION_KEY in meta


def refusal(req: dict) -> tuple[int, str, dict | None] | None:
    """Why a modern request cannot be served: ``(code, message, data)``, or None.

    Checked in the order the spec's answers depend on each other. A version
    boost does not speak is ``-32022`` naming the ones it does, and is
    decided before the other ``_meta`` rules, which belong to a version.
    Under 2026-07-28 ``clientCapabilities`` is required on every request
    and a request without it is malformed (``-32602``, basic/index); a
    request that names no version at all can only be ``server/discover``
    here (:func:`is_modern`), which is answered so a probe never mistakes
    boost for a legacy server.
    """
    if "params" not in req or req["params"] is None:
        return None
    params = req["params"]
    if not isinstance(params, dict):
        return INVALID_PARAMS, 'invalid params: "params" must be an object', None
    if "_meta" not in params:
        return None
    meta = params["_meta"]
    if not isinstance(meta, dict):
        return INVALID_PARAMS, 'invalid params: "_meta" must be an object', None
    if VERSION_KEY not in meta:
        return None
    requested = meta[VERSION_KEY]
    if not isinstance(requested, str):
        return (INVALID_PARAMS,
                'invalid params: "_meta" "%s" must be a string' % VERSION_KEY,
                None)
    if requested not in SUPPORTED_VERSIONS:
        return (UNSUPPORTED_PROTOCOL_VERSION, "Unsupported protocol version",
                {"supported": list(SUPPORTED_VERSIONS),
                 "requested": requested})
    if not isinstance(meta.get(CAPABILITIES_KEY), dict):
        return (INVALID_PARAMS,
                'invalid params: "_meta" must carry "%s" as an object'
                % CAPABILITIES_KEY, None)
    return None


def requires_cache_hints(method: str) -> bool:
    """Whether a complete result of ``method`` must carry ``ttlMs`` + ``cacheScope``.

    server/utilities/caching names ``server/discover``, ``tools/list``,
    ``prompts/list``, ``resources/list``, ``resources/templates/list`` and
    ``resources/read``. Written as the rule those follow — discover, any
    list, any read — rather than as the six names, so a list boost adds
    later (the skills extension's ``skills/list``) is covered by the same
    stamp without anyone remembering to add it. Whether ``skills/get``
    needs them too is Phase 2's call: the extension overview says MUST,
    the SEP leaves it open.
    """
    return method == DISCOVER or method.endswith(("/list", "/read"))


def server_info(version: str) -> dict:
    return {"name": "boost", "version": version}


def stamp(method: str, result: dict, *, version: str) -> dict:
    """``result`` as a 2026-07-28 result of ``method``. The one place it is done.

    * ``resultType`` — required on every result; ``"complete"`` unless the
      handler already chose one (an MRTR ``"input_required"``).
    * ``ttlMs`` + ``cacheScope`` — on a complete result of a method
      :func:`requires_cache_hints` names, and never on an interim one,
      which the caching page says is not cacheable.
    * ``_meta["io.modelcontextprotocol/serverInfo"]`` — servers SHOULD
      identify themselves in every result, since there is no handshake to
      do it once.

    Returns a new dict; ``result`` is not changed.
    """
    out = {"resultType": "complete", **result}
    if out["resultType"] == "complete" and requires_cache_hints(method):
        out["ttlMs"] = TTL_MS
        out["cacheScope"] = CACHE_SCOPE
    out["_meta"] = {**result.get("_meta", {}),
                    SERVER_INFO_KEY: server_info(version)}
    return out
