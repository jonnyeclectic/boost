# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""``mcp_protocol: dual`` — boost as a dual-era MCP server (Phase 1, no skills).

The routing, from the design's section 3 and the 2026-07-28 versioning page:

=====================================  =======  =============================
incoming                               era      answer
=====================================  =======  =============================
``initialize``                         legacy   today's reply, exactly
``server/discover``                    modern   a ``DiscoverResult``
any request carrying ``_meta[...      modern   served statelessly; an
protocolVersion]``                              unsupported version is
                                                ``-32022``
anything else                          legacy   as today
=====================================  =======  =============================

Every modern result carries ``resultType: "complete"`` and the server's
identity in ``_meta``; one function, :func:`mcpera.stamp`, adds them, and adds
``ttlMs`` + ``cacheScope`` to every result of a method the caching page names
(``server/discover``, every ``*/list``, ``resources/read``). The test that
walks :data:`mcp.MODERN_METHODS` is what makes "every" true for a method added
later.

The era matrix at the bottom runs the real stdio loop for each pairing of
client era and flag value, including the one boost cannot fix from its side:
a client that cached "modern" meeting a server whose flag was turned off.
"""
from __future__ import annotations

import json
import pathlib
from typing import ClassVar

import pytest
from test_mcp_legacy_wire import (
    LEGACY_CLIENT,
    MODERN,
    VERSION,
    fixed_registry,
    golden_lines,
    live_instructions,
    pin_machine,
    replay,
)

from boost_cli.core import ai, catalog, config, dense, mcp, mcpera, rag, registry
from boost_cli.errors import BoostError


@pytest.fixture()
def pinned(sandbox, monkeypatch):
    pin_machine(monkeypatch)
    return sandbox


SERVER_INFO = {"io.modelcontextprotocol/serverInfo": {"name": "boost",
                                                      "version": VERSION}}
UNSUPPORTED = dict(MODERN, **{"io.modelcontextprotocol/protocolVersion":
                              "1900-01-01"})


def dual(req: object, reg: mcp.Registry | None = None) -> dict | None:
    return mcp.handle_request(req, version=VERSION,
                              registry=reg or fixed_registry(),
                              protocol=mcpera.DUAL)


def modern(method: str, rid: object = 1, meta: object = None,
           **params) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "method": method,
            "params": dict(params, _meta=MODERN if meta is None else meta)}


def lines(text: str) -> list[dict]:
    return [json.loads(line) for line in text.splitlines()]


class TestDiscover:

    def expected(self) -> dict:
        return {"resultType": "complete",
                "supportedVersions": ["2026-07-28"],
                "capabilities": {"tools": {}},
                "instructions": live_instructions(),
                "ttlMs": 300000,
                "cacheScope": "private",
                "_meta": SERVER_INFO}

    def test_a_probe_gets_a_discover_result(self, pinned):
        resp = dual(modern("server/discover", rid="probe-1"))
        assert resp == {"jsonrpc": "2.0", "id": "probe-1",
                        "result": self.expected()}

    @pytest.mark.parametrize("params", [None, {}, {"_meta": {}}])
    def test_a_probe_without_a_version_is_still_answered(self, pinned,
                                                         params):
        # The design's table routes discover to modern whatever it carries:
        # an error here would read to a probing client as "legacy".
        req = {"jsonrpc": "2.0", "id": 2, "method": "server/discover"}
        if params is not None:
            req["params"] = params
        assert dual(req)["result"] == self.expected()

    def test_it_says_the_same_as_initialize(self, pinned):
        init = dual(LEGACY_CLIENT[0])["result"]
        disc = dual(modern("server/discover"))["result"]
        assert disc["instructions"] == init["instructions"]
        assert disc["capabilities"] == init["capabilities"]
        assert disc["_meta"]["io.modelcontextprotocol/serverInfo"] == \
            init["serverInfo"]

    def test_the_legacy_revision_is_not_offered(self, pinned):
        # supportedVersions is what a client picks from for `_meta`; the
        # 2024-11-05 revision is reached by `initialize`, never that way.
        disc = dual(modern("server/discover"))["result"]
        assert "2024-11-05" not in disc["supportedVersions"]

    def test_an_unsupported_version_is_a_modern_error(self, pinned):
        resp = dual(modern("server/discover", rid=3, meta=UNSUPPORTED))
        assert resp == {"jsonrpc": "2.0", "id": 3, "error": {
            "code": -32022, "message": "Unsupported protocol version",
            "data": {"supported": ["2026-07-28"],
                     "requested": "1900-01-01"}}}

    def test_it_loads_no_catalogue(self, pinned, monkeypatch):
        # As cheap as `initialize`: a slow probe reads as legacy.
        def boom(*_a, **_kw):
            raise AssertionError("server/discover touched the catalogue")
        for mod, name in [(catalog, "all_entries"), (catalog, "load_tap"),
                          (catalog, "scan_dir"), (rag, "build"),
                          (rag, "retrieve_any"), (rag, "_load_raw"),
                          (registry, "list_taps")]:
            monkeypatch.setattr(mod, name, boom)
        assert dual(modern("server/discover"))["result"]["resultType"] == \
            "complete"

    @pytest.mark.parametrize("store", [False, True])
    def test_it_loads_no_catalogue_with_the_real_dense_status(
            self, sandbox, vector_store, monkeypatch, store):
        # The same, without `pinned`'s stub: `dense.status` itself, over no
        # store and over a built one, reads no catalogue either.
        monkeypatch.setattr(ai, "available", lambda: False)
        if store:
            assert vector_store()["store_exists"]

        def boom(*_a, **_kw):
            raise AssertionError("server/discover touched the catalogue")
        for mod, name in [(catalog, "all_entries"), (catalog, "load_tap"),
                          (catalog, "scan_dir"), (rag, "build"),
                          (rag, "retrieve_any"), (rag, "_load_raw"),
                          (registry, "list_taps")]:
            monkeypatch.setattr(mod, name, boom)
        result = dual(modern("server/discover"))["result"]
        assert "SEARCH ENGINE:" in result["instructions"]

    def test_it_asks_the_machine_what_initialize_asks_once(self, pinned,
                                                           monkeypatch):
        calls = []
        monkeypatch.setattr(ai, "available",
                            lambda: calls.append("ai") or False)
        monkeypatch.setattr(dense, "status",
                            lambda **_kw: calls.append("dense") or {
                                "ready": False, "degraded": False,
                                "reason": "no-store"})
        dual(modern("server/discover"))
        assert sorted(calls) == ["ai", "dense"]


class TestVersionAndMetadata:

    @pytest.mark.parametrize("method", ["tools/list", "tools/call", "ping",
                                        "resources/list"])
    def test_an_unsupported_version_is_refused_with_the_supported_list(
            self, pinned, method):
        resp = dual(modern(method, rid=9, meta=UNSUPPORTED))
        assert resp["error"]["code"] == -32022
        assert resp["error"]["data"] == {"supported": ["2026-07-28"],
                                         "requested": "1900-01-01"}
        assert resp["id"] == 9

    def test_the_legacy_revision_in_meta_is_unsupported(self, pinned):
        # 2024-11-05 is spoken through `initialize`, not per request.
        meta = dict(MODERN, **{"io.modelcontextprotocol/protocolVersion":
                               "2024-11-05"})
        resp = dual(modern("tools/list", meta=meta))
        assert resp["error"]["code"] == -32022
        assert resp["error"]["data"]["requested"] == "2024-11-05"

    @pytest.mark.parametrize("bad", [5, None, ["2026-07-28"], {}, True])
    def test_a_version_that_is_not_a_string_is_invalid_params(self, pinned,
                                                              bad):
        meta = dict(MODERN, **{"io.modelcontextprotocol/protocolVersion": bad})
        resp = dual(modern("tools/list", rid=4, meta=meta))
        assert resp == {"jsonrpc": "2.0", "id": 4, "error": {
            "code": -32602,
            "message": 'invalid params: "_meta" '
                       '"io.modelcontextprotocol/protocolVersion" must be a '
                       'string'}}

    @pytest.mark.parametrize("method", ["tools/list", "server/discover"])
    def test_missing_client_capabilities_is_invalid_params(self, pinned,
                                                           method):
        # basic/index: a request missing a required `_meta` field is
        # malformed and MUST get -32602.
        meta = {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}
        resp = dual(modern(method, rid=5, meta=meta))
        assert resp == {"jsonrpc": "2.0", "id": 5, "error": {
            "code": -32602,
            "message": 'invalid params: "_meta" must carry '
                       '"io.modelcontextprotocol/clientCapabilities" as an '
                       'object'}}

    @pytest.mark.parametrize("caps", ["all", None, [], 1])
    def test_client_capabilities_must_be_an_object(self, pinned, caps):
        meta = dict(MODERN,
                    **{"io.modelcontextprotocol/clientCapabilities": caps})
        assert dual(modern("tools/list", meta=meta))["error"]["code"] == \
            -32602

    def test_client_info_is_optional(self, pinned):
        meta = {k: v for k, v in MODERN.items()
                if k != "io.modelcontextprotocol/clientInfo"}
        assert dual(modern("tools/list", meta=meta))["result"]["resultType"] \
            == "complete"

    @pytest.mark.parametrize("params", [[], "x", 5, True])
    def test_discover_params_that_are_not_an_object(self, pinned, params):
        resp = dual({"jsonrpc": "2.0", "id": 6, "method": "server/discover",
                     "params": params})
        assert resp == {"jsonrpc": "2.0", "id": 6, "error": {
            "code": -32602,
            "message": 'invalid params: "params" must be an object'}}

    @pytest.mark.parametrize("meta", ["x", [], 5])
    def test_discover_meta_that_is_not_an_object(self, pinned, meta):
        resp = dual({"jsonrpc": "2.0", "id": 7, "method": "server/discover",
                     "params": {"_meta": meta}})
        assert resp == {"jsonrpc": "2.0", "id": 7, "error": {
            "code": -32602,
            "message": 'invalid params: "_meta" must be an object'}}


class TestRouting:

    def test_initialize_is_legacy_even_carrying_modern_meta(self, pinned):
        gl = golden_lines()
        for req in (LEGACY_CLIENT[0], LEGACY_CLIENT[-1]):
            assert json.dumps(dual(req)) + "\n" == gl[req["id"]]

    @pytest.mark.parametrize("params", [
        None, [], "x", {"_meta": "x"}, {"_meta": []}, {"_meta": None},
        {"_meta": {"io.modelcontextprotocol/clientCapabilities": {}}},
        {"_meta": {"protocolVersion": "2026-07-28"}},
        # Not objects, though `in` would find the key in each of them.
        {"_meta": "io.modelcontextprotocol/protocolVersion"},
        {"_meta": ["io.modelcontextprotocol/protocolVersion"]}])
    def test_a_request_without_a_modern_version_is_legacy(self, pinned,
                                                          params):
        req = {"jsonrpc": "2.0", "id": 8, "method": "tools/list"}
        if params is not None:
            req["params"] = params
        leg = mcp.handle_request(req, version=VERSION,
                                 registry=fixed_registry())
        assert dual(req) == leg
        assert "resultType" not in leg["result"]

    @pytest.mark.parametrize("req", [
        [modern("tools/list")], 5, "hello", None,
        {"jsonrpc": "2.0", "id": 1}, {"jsonrpc": "2.0", "id": 1, "method": 7,
                                      "params": {"_meta": MODERN}}])
    def test_shape_guards_run_before_the_era_is_read(self, pinned, req):
        assert dual(req) == mcp.handle_request(
            req, version=VERSION, registry=fixed_registry())

    def test_a_modern_notification_gets_no_reply(self, pinned):
        note = {"jsonrpc": "2.0", "method": "notifications/cancelled",
                "params": {"requestId": 1, "_meta": MODERN}}
        assert dual(note) is None

    def test_an_unknown_modern_method_is_method_not_found(self, pinned):
        assert dual(modern("resources/list", rid=10)) == {
            "jsonrpc": "2.0", "id": 10,
            "error": {"code": -32601,
                      "message": "method not found: resources/list"}}

    @pytest.mark.parametrize("method", ["skills/list", "skills/get",
                                        "resources/read", "prompts/list",
                                        "logging/setLevel"])
    def test_phase_one_serves_no_skills_or_resources(self, pinned, method):
        assert dual(modern(method))["error"]["code"] == -32601


class TestModernResults:

    def test_tools_list_is_the_same_tools_stamped(self, pinned):
        leg = mcp.handle_request({"jsonrpc": "2.0", "id": 1,
                                  "method": "tools/list"}, version=VERSION,
                                 registry=fixed_registry())
        assert dual(modern("tools/list"))["result"] == {
            "resultType": "complete", "tools": leg["result"]["tools"],
            "ttlMs": 300000, "cacheScope": "private", "_meta": SERVER_INFO}

    def test_tools_call_is_stamped_without_cache_hints(self, pinned):
        resp = dual(modern("tools/call", name="echo",
                           arguments={"text": "hi"}))
        assert resp["result"] == {
            "resultType": "complete",
            "content": [{"type": "text", "text": "hi"}],
            "_meta": SERVER_INFO}

    def test_a_refused_tool_call_is_still_a_complete_result(self, pinned):
        resp = dual(modern("tools/call", name="refuse", arguments={}))
        assert resp["result"] == {
            "resultType": "complete",
            "content": [{"type": "text", "text":
                         "Error: refused on purpose\nhint: this is the hint"}],
            "isError": True, "_meta": SERVER_INFO}

    def test_an_unknown_tool_is_invalid_params(self, pinned):
        # Not-found in 2026-07-28 is -32602 (it was -32002 for resources);
        # boost answered an unknown tool -32602 already, in both eras.
        assert dual(modern("tools/call", rid=11, name="nope")) == {
            "jsonrpc": "2.0", "id": 11,
            "error": {"code": -32602, "message": "unknown tool 'nope'"}}

    def test_ping_is_still_answered(self, pinned):
        assert dual(modern("ping"))["result"] == {"resultType": "complete",
                                                  "_meta": SERVER_INFO}

    @pytest.mark.parametrize(("params", "message"), [
        ({"name": 5}, 'invalid params: "name" must be a string'),
        ({"name": "echo", "arguments": []},
         'invalid params: "arguments" must be an object')])
    def test_bad_call_params_are_invalid_params(self, pinned, params,
                                                message):
        # The same answer, id echoed, in both eras.
        for req in (modern("tools/call", rid=12, **params),
                    {"jsonrpc": "2.0", "id": 12, "method": "tools/call",
                     "params": params}):
            assert dual(req) == {"jsonrpc": "2.0", "id": 12, "error": {
                "code": -32602, "message": message}}

    def test_the_old_resource_not_found_code_is_never_emitted(self):
        # basic/index: implementations of 2026-07-28 MUST NOT emit -32002.
        here = pathlib.Path(mcp.__file__).parent
        for name in ("mcp.py", "mcpera.py"):
            assert "32002" not in (here / name).read_text(encoding="utf-8")


class TestEveryModernResultIsStamped:
    """Walks the dispatcher's own table, so a method added later is held to
    the same rule without anyone remembering to add it here — except its
    request parameters, which this test asks for by name."""

    PARAMS: ClassVar[dict] = {
        "server/discover": {},
        "ping": {},
        "tools/list": {},
        "tools/call": {"name": "echo", "arguments": {"text": "x"}},
    }

    def test_the_table_is_phase_one(self):
        assert set(mcp.MODERN_METHODS) == {"server/discover", "ping",
                                           "tools/list", "tools/call"}

    @pytest.mark.parametrize("method", sorted(mcp.MODERN_METHODS))
    def test_each_method(self, pinned, method):
        assert method in self.PARAMS, (
            "give %s request params here so its stamp is checked" % method)
        result = dual(modern(method, **self.PARAMS[method]))["result"]
        assert result["resultType"] == "complete"
        assert result["_meta"]["io.modelcontextprotocol/serverInfo"] == \
            SERVER_INFO["io.modelcontextprotocol/serverInfo"]
        if mcpera.requires_cache_hints(method):
            assert result["ttlMs"] == 300000
            assert result["cacheScope"] == "private"
        else:
            assert "ttlMs" not in result
            assert "cacheScope" not in result

    @pytest.mark.parametrize("method", sorted(mcp.MODERN_METHODS))
    def test_every_list_or_read_in_the_table_is_cacheable(self, method):
        if method == "server/discover" or method.endswith(("/list",
                                                           "/read")):
            assert mcpera.requires_cache_hints(method)


class TestRequiresCacheHints:

    @pytest.mark.parametrize("method", [
        # server/utilities/caching names these six ...
        "server/discover", "tools/list", "prompts/list", "resources/list",
        "resources/templates/list", "resources/read",
        # ... and any later list, which is what Phase 2's skills/list is.
        "skills/list"])
    def test_named_by_the_caching_page(self, method):
        assert mcpera.requires_cache_hints(method)

    @pytest.mark.parametrize("method", [
        "tools/call", "ping", "prompts/get", "completion/complete",
        "subscriptions/listen", "initialize", "server/discovery", "list",
        "read", "tools/list/x", ""])
    def test_not_named(self, method):
        assert not mcpera.requires_cache_hints(method)


class TestStamp:

    def test_complete_with_identity(self):
        assert mcpera.stamp("tools/call", {"content": []}, version="1.2") == {
            "resultType": "complete", "content": [],
            "_meta": {"io.modelcontextprotocol/serverInfo":
                      {"name": "boost", "version": "1.2"}}}

    def test_cacheable(self):
        out = mcpera.stamp("tools/list", {"tools": []}, version="1")
        assert (out["ttlMs"], out["cacheScope"]) == (300000, "private")
        assert list(out) == ["resultType", "tools", "ttlMs", "cacheScope",
                             "_meta"]

    def test_the_result_is_not_mutated(self):
        result = {"tools": []}
        mcpera.stamp("tools/list", result, version="1")
        assert result == {"tools": []}

    def test_existing_meta_is_kept(self):
        out = mcpera.stamp("ping", {"_meta": {"dev.example/x": 1}},
                           version="1")
        assert out["_meta"] == {"dev.example/x": 1,
                                "io.modelcontextprotocol/serverInfo":
                                {"name": "boost", "version": "1"}}

    def test_an_input_required_result_carries_no_cache_hints(self):
        # server/utilities/caching: interim results are not cacheable.
        out = mcpera.stamp("tools/list", {"resultType": "input_required",
                                          "inputRequests": {}}, version="1")
        assert out["resultType"] == "input_required"
        assert "ttlMs" not in out
        assert "cacheScope" not in out

    def test_the_hint_values(self):
        assert mcpera.TTL_MS == 300_000
        assert mcpera.CACHE_SCOPE == "private"


class TestNoNotificationsAreSent:

    def test_a_modern_session_writes_only_replies(self, pinned):
        meta = dict(MODERN, **{"io.modelcontextprotocol/logLevel": "debug"})
        session = [
            modern("server/discover", rid=1, meta=meta),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            modern("tools/list", rid=2, meta=meta),
            {"jsonrpc": "2.0", "method": "notifications/cancelled",
             "params": {"requestId": 2, "_meta": meta}},
            modern("tools/call", rid=3, meta=meta, name="refuse",
                   arguments={}),
        ]
        out = lines(replay(session, protocol=mcpera.DUAL))
        assert [m["id"] for m in out] == [1, 2, 3]
        assert all("method" not in m for m in out)


class TestServeStdioReadsTheFlag:

    PROBE: ClassVar[list] = [{"jsonrpc": "2.0", "id": 1, "method": "server/discover",
              "params": {"_meta": MODERN}}]

    def code(self, **kw) -> object:
        reply = lines(replay(self.PROBE, **kw))[0]
        return reply.get("error", {}).get("code", "result")

    def test_default_is_legacy(self, pinned):
        assert self.code() == -32601

    def test_config(self, pinned):
        config.set_value("mcp_protocol", "dual")
        assert self.code() == "result"

    def test_environment(self, pinned, monkeypatch):
        monkeypatch.setenv("BOOST_MCP_PROTOCOL", "dual")
        assert self.code() == "result"

    def test_an_explicit_protocol_wins(self, pinned, monkeypatch):
        monkeypatch.setenv("BOOST_MCP_PROTOCOL", "dual")
        assert self.code(protocol=mcpera.LEGACY) == -32601

    def test_it_is_read_once_per_server(self, pinned, monkeypatch):
        seen = []
        monkeypatch.setattr(mcpera, "mode",
                            lambda: seen.append(1) or mcpera.DUAL)
        replay(self.PROBE * 3)
        assert seen == [1]


class TestEraMatrix:
    """Each pairing of client era and flag value, over the real stdio loop."""

    MODERN_SESSION: ClassVar[list] = [
        modern("server/discover", rid=1),
        modern("tools/list", rid=2),
        modern("tools/call", rid=3, name="echo", arguments={"text": "hi"}),
    ]

    def test_legacy_client_legacy_flag(self, pinned):
        gl = golden_lines()
        out = replay(LEGACY_CLIENT, protocol=mcpera.LEGACY)
        assert out == "".join(gl[m["id"]] for m in LEGACY_CLIENT if "id" in m)

    def test_legacy_client_dual_flag_is_byte_identical(self, pinned):
        # Gemini CLI, agy and Claude Code before it probes: nothing moves.
        gl = golden_lines()
        out = replay(LEGACY_CLIENT, protocol=mcpera.DUAL)
        assert out == "".join(gl[m["id"]] for m in LEGACY_CLIENT if "id" in m)

    def test_modern_client_dual_flag(self, pinned):
        out = lines(replay(self.MODERN_SESSION, protocol=mcpera.DUAL))
        assert [m["result"]["resultType"] for m in out] == ["complete"] * 3
        assert out[0]["result"]["supportedVersions"] == ["2026-07-28"]
        assert out[2]["result"]["content"] == [{"type": "text",
                                                "text": "hi"}]

    def test_modern_client_legacy_flag_fails_cleanly_as_legacy(self, pinned):
        # The probe gets a non-modern error, which the stdio binding says
        # means "legacy": the client falls back to `initialize`.
        probe = lines(replay(self.MODERN_SESSION[:1],
                             protocol=mcpera.LEGACY))
        assert probe == [{"jsonrpc": "2.0", "id": 1, "error": {
            "code": -32601, "message": "method not found: server/discover"}}]
        fallback = lines(replay([LEGACY_CLIENT[0]], protocol=mcpera.LEGACY))
        assert fallback[0]["result"]["protocolVersion"] == "2024-11-05"

    def test_flag_off_after_modern(self, pinned):
        # A client that probed a dual server, cached "modern" (the versioning
        # page lets it persist that across restarts), and now meets the same
        # server with the flag turned off. It does not probe again, so the
        # -32601 that would send it to `initialize` never comes. What it
        # gets instead: legacy answers to modern requests — no `resultType`
        # (a modern client MUST read absent as "complete"), no `ttlMs` /
        # `cacheScope` (it SHOULD assume ttl 0), no `-32022` for a version
        # boost does not speak. Tools keep working because boost's legacy
        # path never required `initialize` first. Whether Claude Code
        # caches the era is unverified; see the roadmap item.
        session = [*self.MODERN_SESSION[1:],
                   modern("tools/list", rid=4, meta=UNSUPPORTED)]
        out = lines(replay(session, protocol=mcpera.LEGACY))
        assert [sorted(m["result"]) for m in out] == [
            ["tools"], ["content"], ["tools"]]
        assert out[1]["result"]["content"] == [{"type": "text", "text": "hi"}]
        assert all("resultType" not in m["result"] for m in out)

    def test_the_two_eras_on_one_process(self, pinned):
        # A dual-era server MAY serve both eras on one process; boost keeps
        # no era state, so the order of the two does not matter.
        out = lines(replay([LEGACY_CLIENT[0], *self.MODERN_SESSION,
                            LEGACY_CLIENT[3]], protocol=mcpera.DUAL))
        assert out[0]["result"]["protocolVersion"] == "2024-11-05"
        assert out[1]["result"]["resultType"] == "complete"
        assert "resultType" not in out[4]["result"]


@pytest.mark.parametrize(("exc", "text"), [
    (BoostError("nope\nhint: trust me"), "Error: nope hint: trust me"),
    (RuntimeError("boom\nline two"), "Error: boom line two")])
def test_a_failing_tool_reads_the_same_in_both_eras(pinned, exc, text):
    reg = mcp.Registry()

    def broken(_args):
        raise exc
    reg.register("broken", "d", {"type": "object"}, broken)
    call = {"name": "broken", "arguments": {}}
    leg = mcp.handle_request({"jsonrpc": "2.0", "id": 1, "method":
                              "tools/call", "params": call},
                             version=VERSION, registry=reg)["result"]
    new = dual(modern("tools/call", **call), reg)["result"]
    assert new == {"resultType": "complete", **leg, "_meta": SERVER_INFO}
    assert new["isError"] is True
    assert new["content"] == [{"type": "text", "text": text}]
