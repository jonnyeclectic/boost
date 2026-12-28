# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: boost_cli/core/mcp.py — the extensible MCP tool registry.

The registry is the Phase-3 "MCP as a hub" seam: tools self-register a spec +
handler, and the JSON-RPC server iterates it. These tests pin registration
order, spec shape, dispatch, and the unknown-tool contract so the mutation gate
has teeth.
"""
from __future__ import annotations

import io
import json
import pathlib
import re
import sys
from typing import ClassVar

import pytest

from boost_cli.core import mcp
from boost_cli.errors import BoostError

#: The reply to a genuine miss on a tapped machine, with the echoed query
#: (already quoted) to fill in.
MISS = ("no skills, rules or workflows match %s — call boost_discover_github "
        "with the same query to search GitHub for skill registries nobody "
        "here has tapped")
#: The 200 characters a miss reply was held to before it named the next tool
#: (184 of them past "no skills match "), plus the sentence that did.
MISS_CAP = len(MISS % "") + 184


def _ok(_args):
    return "ok", False


class TestUndeclaredArgumentsAreRefused:
    """A guessed argument used to be dropped without a word.

    `boost_install {"name": ..., "scope": "project", "local": true}` installed
    for the user and replied as though it had been understood. A schema that
    lists `properties` is now closed: anything else is refused, by name, with
    the arguments the tool does take.
    """

    CLOSED: ClassVar[dict] = {"type": "object",
                              "properties": {"name": {"type": "string"},
                                             "path": {"type": "string"}}}

    def _reg(self, schema, seen=None):
        reg = mcp.Registry()

        def handler(args):
            if seen is not None:
                seen.append(args)
            return "ran", False
        reg.register("t", "does t", schema, handler)
        return reg

    def test_an_undeclared_argument_is_refused_by_name(self):
        seen = []
        with pytest.raises(BoostError) as exc:
            self._reg(self.CLOSED, seen).call("t", {"name": "x", "local": True})
        assert exc.value.message == "t does not take 'local'"
        assert exc.value.hint == "it takes: name, path"
        assert seen == []               # refused before the handler ran

    def test_every_undeclared_argument_is_named_in_order(self):
        with pytest.raises(BoostError) as exc:
            self._reg(self.CLOSED).call("t", {"zeta": 1, "alpha": 2,
                                              "name": "x"})
        assert exc.value.message == "t does not take 'alpha', 'zeta'"

    def test_declared_arguments_reach_the_handler(self):
        seen = []
        reg = self._reg(self.CLOSED, seen)
        assert reg.call("t", {"name": "x", "path": "p"}) == ("ran", False)
        assert reg.call("t", {}) == ("ran", False)
        assert seen == [{"name": "x", "path": "p"}, {}]

    def test_a_tool_with_no_arguments_says_so(self):
        with pytest.raises(BoostError) as exc:
            self._reg({"type": "object", "properties": {}}).call(
                "t", {"verbose": True})
        assert exc.value.message == "t does not take 'verbose'"
        assert exc.value.hint == "it takes: no arguments"

    def test_explicit_false_is_closed_too(self):
        schema = dict(self.CLOSED, additionalProperties=False)
        with pytest.raises(BoostError):
            self._reg(schema).call("t", {"local": True})

    def test_a_schema_that_allows_more_is_left_open(self):
        schema = dict(self.CLOSED, additionalProperties=True)
        assert self._reg(schema).call("t", {"local": True}) == ("ran", False)

    def test_a_schema_without_properties_is_not_checked(self):
        assert self._reg({"type": "object"}).call("t", {"anything": 1}) \
            == ("ran", False)

    def test_the_wire_reply_is_an_error_result_naming_the_fix(self):
        resp = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
             "params": {"name": "t", "arguments": {"name": "x", "local": 1}}},
            version="1", registry=self._reg(self.CLOSED))
        assert resp["result"]["isError"] is True
        assert resp["result"]["content"][0]["text"] == (
            "Error: t does not take 'local'\nhint: it takes: name, path")

    def test_the_advertised_schema_is_unchanged(self):
        # Enforced at call time, so tools/list sends each host what it did.
        assert self._reg(self.CLOSED).specs()[0]["inputSchema"] == self.CLOSED


class TestRegister:
    def test_spec_shape_and_order(self):
        reg = mcp.Registry()
        reg.register("a", "does a", {"type": "object"}, _ok)
        reg.register("b", "does b", {"type": "object", "properties": {}},
                     lambda a: ("b!", False))
        assert reg.names() == ["a", "b"]                 # registration order
        specs = reg.specs()
        assert [s["name"] for s in specs] == ["a", "b"]
        assert specs[0] == {"name": "a", "description": "does a",
                            "inputSchema": {"type": "object"}}
        assert specs[1]["inputSchema"] == {"type": "object", "properties": {}}

    def test_a_callable_description_is_rendered_on_every_listing(self):
        # For a claim that depends on the machine: rendered when a host asks
        # for tools/list, never frozen at registration, and a plain string
        # beside it is served exactly as before.
        seen = iter(["first", "second", "third"])
        reg = mcp.Registry()
        reg.register("live", lambda: next(seen), {"type": "object"}, _ok)
        reg.register("fixed", "static", {"type": "object"}, _ok)
        assert [s["description"] for s in reg.specs()] == ["first", "static"]
        assert [s["description"] for s in reg.specs()] == ["second", "static"]
        assert reg.specs()[1] == {"name": "fixed", "description": "static",
                                  "inputSchema": {"type": "object"}}

    def test_specs_preserve_insertion_not_sorted(self):
        reg = mcp.Registry()
        for n in ("zebra", "alpha", "mid"):
            reg.register(n, n, {"type": "object"}, _ok)
        assert reg.names() == ["zebra", "alpha", "mid"]  # not alphabetized

    def test_empty_name_rejected(self):
        reg = mcp.Registry()
        with pytest.raises(ValueError, match="non-empty"):
            reg.register("", "d", {"type": "object"}, _ok)

    def test_duplicate_name_rejected(self):
        reg = mcp.Registry()
        reg.register("a", "d", {"type": "object"}, _ok)
        with pytest.raises(ValueError, match="duplicate"):
            reg.register("a", "d2", {"type": "object"}, _ok)
        assert reg.names() == ["a"]                       # first wins, unchanged

    def test_decorator_registers_and_returns_fn(self):
        reg = mcp.Registry()

        @reg.tool("greet", "say hi", {"type": "object"})
        def greet(args):
            return "hi %s" % args.get("who", "?"), False

        assert reg.has("greet")
        assert callable(greet)                            # returned unchanged
        assert greet({"who": "x"}) == ("hi x", False)
        assert reg.call("greet", {"who": "y"}) == ("hi y", False)


class TestDispatch:
    def test_call_routes_to_handler(self):
        reg = mcp.Registry()
        seen = {}
        reg.register("echo", "d", {"type": "object"},
                     lambda a: (seen.update(a) or "done", bool(a.get("bad"))))
        assert reg.call("echo", {"x": 1}) == ("done", False)
        assert seen == {"x": 1}
        assert reg.call("echo", {"bad": 1})[1] is True    # is_error propagates

    def test_unknown_tool_is_none_false(self):
        reg = mcp.Registry()
        reg.register("a", "d", {"type": "object"}, _ok)
        assert reg.call("nope", {}) == (None, False)
        assert reg.has("nope") is False
        assert reg.has("a") is True

    def test_handler_none_text_passes_through(self):
        reg = mcp.Registry()
        reg.register("silent", "d", {"type": "object"}, lambda a: (None, True))
        assert reg.call("silent", {}) == (None, True)     # not masked as unknown


def _reg_with(name="echo", handler=None):
    reg = mcp.Registry()
    reg.register(name, "d", {"type": "object"},
                 handler or (lambda a: ("hi %s" % a.get("who", "?"), False)))
    return reg


class TestHandleRequest:
    def test_notification_returns_none(self):
        # no "id" -> a notification, the server sends nothing back
        assert mcp.handle_request({"method": "notifications/initialized"},
                                  version="1.0", registry=_reg_with()) is None

    def test_initialize(self):
        resp = mcp.handle_request({"id": 1, "method": "initialize"},
                                  version="9.9.9", registry=_reg_with())
        assert resp["jsonrpc"] == "2.0" and resp["id"] == 1
        assert resp["result"]["protocolVersion"] == mcp.PROTOCOL_VERSION
        assert resp["result"]["capabilities"] == {"tools": {}}
        assert resp["result"]["serverInfo"] == {"name": "boost", "version": "9.9.9"}

    def test_initialize_returns_server_instructions(self, monkeypatch):
        # MCP hosts load `instructions` into the agent's context — this is where
        # boost earns the "check for a skill before doing the work" reflex.
        from boost_cli.core import ai
        monkeypatch.setattr(ai, "available", lambda: True)
        resp = mcp.handle_request({"id": 1, "method": "initialize"},
                                  version="9.9.9", registry=_reg_with())
        instr = resp["result"]["instructions"]
        assert instr.startswith(mcp.instructions(ai_available=True))
        low = instr.lower()
        # ONE trigger, and it must be observable rather than a judgement call.
        # "Non-trivial work" was the old framing and it lost to its own escape
        # hatch: deciding a task is non-trivial takes judgement, while "this
        # turn looks small" is free — and every turn looks small when it opens.
        # A task having a NAME is something an agent can pattern-match without
        # deciding anything.
        assert "has a name" in low
        assert "boost_list" in instr and "boost_search" in instr
        # The cost has to be stated. An unknown-cost call with an unknown hit
        # rate gets skipped, however good the pitch above it.
        assert "read-only" in low
        # ...as does the miss protocol. Without it a zero-result search reads as
        # a wasted turn, so the next task skips the check to avoid repeating it.
        assert "finding nothing" in low
        # Non-capturing, and load-bearing rather than merely polite: an agent
        # that expects a hit to seize the task is safer not looking.
        assert "the task stays yours" in low
        # Escalation still has to be caught — both other moments fire at a task
        # boundary, so a turn that starts small and grows is never re-checked.
        assert "turns out to be a large one" in low
        # ...and it must stay bounded, or an agent learns to ignore all of it.
        assert "skip it for a question" in low

    def test_instructions_lead_with_using_a_skill_not_authoring_one(self):
        # Authoring used to be a co-equal numbered trigger, which cost the
        # instructions their point: boost's primary benefit is finding a skill
        # for the task in front of you, and "am I about to write a skill?" is
        # both rarer and a different question. It survives only as a clause on
        # boost_search's own description, never as a trigger here.
        low = mcp.instructions(ai_available=True).lower()
        assert "before you write a new skill" not in low
        assert "authoring" not in low

    def test_instructions_do_not_understate_what_a_search_costs(self):
        # The first version of this block said both tools "take about a second".
        # boost_list does; boost_search does NOT -- it reranks with an LLM by
        # default, measured at ~12s median against 0.10s without. Shipping a
        # false cost in the text whose whole job is making the tool worth
        # reaching for is the one lie that discredits the rest of it, and an
        # agent that budgeted a second gets a surprise instead of a decision.
        low = mcp.instructions(ai_available=True).lower()
        assert "about a second" not in low
        # State it, and state why it is worth paying rather than just warning.
        assert "seconds" in low
        assert "ranks them with an llm" in low or "reranks" in low
        assert "read-only" in low          # the part that WAS true stays

    def test_instructions_quote_no_retrieval_percentage(self):
        # "95% of the time against 79% without it" was real and measured — over
        # the SIX-repo corpus. tests/eval/baseline.json records BM25 hit@1 at
        # 0.4725 for the twenty-repo corpus that replaced it because six was
        # unrealistically small, so 79% overstated today's baseline by 31
        # points at the one moment an agent cannot check it. #442 kept these
        # figures out of every tool description for exactly this reason and
        # left them here; this closes the gap rather than re-deriving it.
        low = mcp.instructions(ai_available=True).lower()
        for stale in ("95%", "79%", "0.945", "0.791"):
            assert stale not in low, (
                "INSTRUCTIONS quotes %r, a six-repo-corpus figure the eval "
                "gate no longer measures" % stale)
        # The claim that survives is the mechanism, which is what an agent
        # actually acts on and what the eval gate does floor.
        assert "reranks" in low

    def test_instructions_do_not_call_the_catalog_vetted(self):
        # The catalog is indexed, not reviewed. #442 struck "vetted" from every
        # tool description and missed this copy, which implies the same
        # guarantee nobody performs.
        assert "vetted" not in mcp.instructions(ai_available=True).lower()

    def test_instructions_and_tool_descriptions_agree_on_the_cost(self):
        # Two surfaces, one connect: an agent sees INSTRUCTIONS and the
        # boost_search description in the same context window, so a disagreement
        # about what a search costs is visible in a way a single wrong number
        # is not. #442 set the descriptions to "10-15 seconds" while this text
        # still said "a few seconds".
        # Pinned for a machine where the rerank runs; the keyless half is
        # TestTheStatedCostIsPricedPerMachine's.
        desc = _descriptions(ai_available=True)
        assert "10-15 seconds" in mcp.instructions(ai_available=True)
        assert "10-15 seconds" in desc["boost_search"]
        assert "a few seconds" not in mcp.instructions(ai_available=True).lower()
        # The repeat-search cost claim is backed by rag's rerank cache; both
        # surfaces must state it, or an agent budgets 15 s for a lookup that
        # would have been free.
        assert "answers from a local cache" in mcp.instructions(ai_available=True)
        assert "answers from a local cache" in desc["boost_search"]

    def test_instructions_still_separate_the_free_tool_from_the_slow_one(self):
        # boost_list really is instant, and collapsing the two costs into one
        # number is what produced the wrong claim. Naming them separately is
        # what lets an agent reach for the cheap one freely.
        low = mcp.instructions(ai_available=True).lower()
        assert "boost_list" in low and "boost_search" in low
        assert "instant" in low

    def test_instructions_route_search_through_read_to_install(self):
        # boost_info sat between search and install in the advertised flow and
        # was cut: it echoes the description search already returned, so the
        # hop bought a round-trip and nothing else. It stays a registered tool
        # for looking up a name from elsewhere; it is not a step.
        #
        # boost_read is a step. The description is one line written by the
        # publisher, and the catalog is indexed rather than reviewed, so the
        # body is what tells a debugged procedure from a stub. boost_read's own
        # description already said "on the top hit from boost_search before
        # boost_install"; the flow said search -> install, and the two
        # surfaces disagreed.
        text = mcp.instructions(ai_available=True)
        assert "boost_search -> boost_read -> boost_install" in text
        assert "boost_info" not in text

    def test_the_flow_says_where_an_install_lands(self):
        # Without a scope, an agent cannot tell the user what changed, and
        # without the CLI's --local it has no route to the repository at all.
        low = mcp.instructions(ai_available=True).lower()
        assert "for the user, in every agent they have enabled" in low
        assert "`boost install <name> --local`" in low
        assert 'with scope "project" it writes it into this repository' in low
        assert "say in your reply which you chose and where it landed" in low

    def test_the_flow_draws_the_consent_line(self):
        # A rule becomes standing text every later session reads, and
        # `boost mcp register` applies to every project on this machine: those
        # are the user's call. A skill install is the agent's, reported
        # afterwards.
        low = mcp.instructions(ai_available=True).lower()
        assert "ask the user before installing a rule" in low
        assert "`boost mcp register`" in low
        # Said as what it does — a user-scope registration with each agent
        # CLI — not as "changes their whole machine", which it does not.
        assert "applies to every project on this machine" in low
        assert "whole machine" not in low

    def test_protocol_version_constant(self):
        assert mcp.PROTOCOL_VERSION == "2024-11-05"

    def test_ping(self):
        resp = mcp.handle_request({"id": 2, "method": "ping"},
                                  version="1.0", registry=_reg_with())
        assert resp["result"] == {} and resp["id"] == 2

    def test_tools_list_echoes_registry_specs(self):
        reg = _reg_with()
        resp = mcp.handle_request({"id": 3, "method": "tools/list"},
                                  version="1.0", registry=reg)
        assert resp["result"] == {"tools": reg.specs()}

    def test_tools_call_success(self):
        resp = mcp.handle_request(
            {"id": 4, "method": "tools/call",
             "params": {"name": "echo", "arguments": {"who": "x"}}},
            version="1.0", registry=_reg_with())
        assert resp["result"] == {"content": [{"type": "text", "text": "hi x"}]}
        assert "isError" not in resp["result"]

    def test_tools_call_is_error_flag(self):
        reg = _reg_with(handler=lambda a: ("boom", True))
        resp = mcp.handle_request(
            {"id": 5, "method": "tools/call", "params": {"name": "echo"}},
            version="1.0", registry=reg)
        assert resp["result"]["content"][0]["text"] == "boom"
        assert resp["result"]["isError"] is True

    def test_tools_call_unknown_tool(self):
        resp = mcp.handle_request(
            {"id": 6, "method": "tools/call", "params": {"name": "ghost"}},
            version="1.0", registry=_reg_with())
        assert resp["error"] == {"code": -32602,
                                 "message": "unknown tool 'ghost'"}
        assert "result" not in resp

    def test_tools_call_boost_error_becomes_error_result(self):
        def boom(_a):
            raise BoostError("nope", hint="try that")
        resp = mcp.handle_request(
            {"id": 7, "method": "tools/call", "params": {"name": "echo"}},
            version="1.0", registry=_reg_with(handler=boom))
        assert resp["result"]["isError"] is True
        assert resp["result"]["content"][0]["text"] == "Error: nope\nhint: try that"

    def test_tools_call_boost_error_without_hint(self):
        def boom(_a):
            raise BoostError("bare")
        resp = mcp.handle_request(
            {"id": 8, "method": "tools/call", "params": {"name": "echo"}},
            version="1.0", registry=_reg_with(handler=boom))
        assert resp["result"]["content"][0]["text"] == "Error: bare"

    def test_tools_call_generic_exception_kept_alive(self):
        def boom(_a):
            raise RuntimeError("kaboom")
        resp = mcp.handle_request(
            {"id": 9, "method": "tools/call", "params": {"name": "echo"}},
            version="1.0", registry=_reg_with(handler=boom))
        assert resp["result"]["isError"] is True
        assert "kaboom" in resp["result"]["content"][0]["text"]

    def test_unknown_method(self):
        resp = mcp.handle_request({"id": 10, "method": "no/such"},
                                  version="1.0", registry=_reg_with())
        assert resp["error"] == {"code": -32601,
                                 "message": "method not found: no/such"}

    def test_missing_arguments_default_empty(self):
        seen = {}
        reg = _reg_with(handler=lambda a: (seen.update(a) or "ok", False))
        mcp.handle_request(
            {"id": 11, "method": "tools/call", "params": {"name": "echo"}},
            version="1.0", registry=reg)
        assert seen == {}   # no 'arguments' -> {}


# Valid JSON that is not a JSON-RPC request object — the shapes a host can put
# on the wire that used to end the session.
_NOT_OBJECTS = [
    pytest.param([{"jsonrpc": "2.0", "id": 1, "method": "ping"}],
                 id="batch-array"),
    pytest.param(5, id="bare-int"),
    pytest.param("hello", id="string"),
    pytest.param(None, id="null"),
    pytest.param(True, id="bool"),
    pytest.param([], id="empty-array"),
]


class TestRequestShape:
    """A line that parses as JSON but is not a JSON-RPC request object.

    Every one of these used to reach ``req.get("method")`` unguarded: the
    AttributeError escaped handle_request, landed in boost's top-level crash
    handler, and took the whole session down — measured at rc 70 with zero
    bytes on stdout and no answer to anything sent afterwards. JSON-RPC 2.0 §5
    asks for one -32600 Invalid Request, which is what boost already gets right
    for a line that does not parse at all (-32700).
    """

    @pytest.mark.parametrize("req", _NOT_OBJECTS)
    def test_a_non_object_message_is_one_invalid_request(self, req):
        resp = mcp.handle_request(req, version="1.0", registry=_reg_with())
        # Never None: None means "notification, send nothing", and a host that
        # sent a request id is waiting for a line.
        assert resp is not None
        assert resp["jsonrpc"] == "2.0"
        assert resp["error"] == {
            "code": -32600,
            "message": "invalid request: expected a JSON-RPC request object"}
        assert "result" not in resp

    @pytest.mark.parametrize("req", _NOT_OBJECTS)
    def test_a_message_with_no_readable_id_answers_with_a_null_id(self, req):
        # §5: when the id cannot be detected it MUST be null — and it is what
        # serve_stdio already sends for -32700, so a host sees one convention.
        resp = mcp.handle_request(req, version="1.0", registry=_reg_with())
        assert resp["id"] is None

    def test_a_missing_method_is_invalid_request_not_method_not_found(self):
        # Measured before the fix: -32601 "method not found: " — the same
        # unguarded-shape assumption, reported as the wrong thing.
        resp = mcp.handle_request({"jsonrpc": "2.0", "id": 1}, version="1.0",
                                  registry=_reg_with())
        assert resp["error"] == {
            "code": -32600, "message": 'invalid request: "method" must be a string'}
        assert "result" not in resp

    def test_a_non_string_method_is_invalid_request(self):
        resp = mcp.handle_request({"jsonrpc": "2.0", "id": 2, "method": 5},
                                  version="1.0", registry=_reg_with())
        assert resp["error"]["code"] == -32600
        assert resp["error"]["message"] == 'invalid request: "method" must be a string'

    def test_a_readable_id_is_echoed_rather_than_nulled(self):
        # The other half of the id decision: a malformed *object* still has an
        # id the host can correlate, so nulling it would lose the correlation.
        resp = mcp.handle_request({"jsonrpc": "2.0", "id": "abc"},
                                  version="1.0", registry=_reg_with())
        assert resp["id"] == "abc"

    def test_a_methodless_notification_is_still_answered_with_silence(self):
        # No id means notification, and a notification is never replied to —
        # the shape check must not turn one into a line on stdout.
        assert mcp.handle_request({"jsonrpc": "2.0"}, version="1.0",
                                  registry=_reg_with()) is None

    @pytest.mark.parametrize("params", [
        pytest.param(["echo"], id="array"),
        pytest.param("echo", id="string"),
        pytest.param(5, id="int"),
        pytest.param(True, id="bool"),
    ])
    def test_non_object_params_is_invalid_params(self, params):
        resp = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params},
            version="1.0", registry=_reg_with())
        assert resp["error"] == {
            "code": -32602, "message": 'invalid params: "params" must be an object'}
        assert resp["id"] == 1
        assert "result" not in resp

    @pytest.mark.parametrize("params", [
        pytest.param(None, id="null"),
        pytest.param({}, id="empty-object"),
    ])
    def test_absent_params_is_not_malformed(self, params):
        # `params` is optional in JSON-RPC; only a present non-object is bad.
        # Missing `name` is a params error, not "unknown tool ''".
        resp = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params},
            version="1.0", registry=_reg_with())
        assert resp["error"] == {
            "code": -32602, "message": 'invalid params: "name" must be a string'}

    def test_a_non_string_tool_name_is_invalid_params(self):
        # Before: str()-ed into the reply as `unknown tool "{'x': 1}"`, which
        # tells the agent the wrong thing about what it sent.
        resp = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": {"x": 1}}},
            version="1.0", registry=_reg_with())
        assert resp["error"] == {
            "code": -32602, "message": 'invalid params: "name" must be a string'}

    @pytest.mark.parametrize("arguments", [
        pytest.param(["x"], id="array"),
        pytest.param("x", id="string"),
        pytest.param(5, id="int"),
    ])
    def test_non_object_arguments_is_invalid_params(self, arguments):
        # Before: the handler's own `args.get` raised, the generic except turned
        # it into an isError result reading "'list' object has no attribute
        # 'get'" — a Python traceback fragment handed to an agent as advice —
        # and a handler that ignores its arguments reported plain success.
        resp = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "echo", "arguments": arguments}},
            version="1.0", registry=_reg_with())
        assert resp["error"] == {
            "code": -32602,
            "message": 'invalid params: "arguments" must be an object'}
        assert "result" not in resp

    def test_null_arguments_still_calls_the_tool(self):
        resp = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "echo", "arguments": None}},
            version="1.0", registry=_reg_with())
        assert resp["result"]["content"][0]["text"] == "hi ?"


class TestServeStdio:
    def _run(self, lines, registry=None, version="1.0"):
        out = io.StringIO()
        code = mcp.serve_stdio(registry or _reg_with(), version=version,
                               stdin=io.StringIO("".join(l + "\n" for l in lines)),
                               stdout=out)
        return code, [json.loads(x) for x in out.getvalue().splitlines()]

    def test_eof_returns_zero_with_no_output(self):
        code, resps = self._run([])
        assert code == 0 and resps == []

    def test_blank_lines_skipped(self):
        _code, resps = self._run(["", "   ", json.dumps({"id": 1, "method": "ping"})])
        assert [r["id"] for r in resps] == [1]

    def test_notification_produces_no_line(self):
        _code, resps = self._run([
            json.dumps({"method": "notifications/initialized"}),
            json.dumps({"id": 1, "method": "ping"}),
        ])
        assert len(resps) == 1 and resps[0]["id"] == 1

    def test_invalid_json_emits_parse_error(self):
        _code, resps = self._run(["this is not json",
                                 json.dumps({"id": 2, "method": "ping"})])
        assert resps[0]["error"]["code"] == -32700
        assert resps[0]["id"] is None
        assert resps[1]["id"] == 2

    @pytest.mark.parametrize("bad", [
        pytest.param('[{"jsonrpc":"2.0","id":1,"method":"ping"}]', id="batch-array"),
        pytest.param("5", id="bare-int"),
        pytest.param('"hello"', id="string"),
        pytest.param("null", id="null"),
    ])
    def test_a_non_object_line_answers_and_the_loop_survives(self, bad):
        # The whole point of the card: measured at rc 70 / 0 bytes / no answer
        # to the next line. One error out, and the next request still served.
        code, resps = self._run([bad, json.dumps({"id": 99, "method": "ping"})])
        assert code == 0
        assert len(resps) == 2
        assert resps[0]["error"]["code"] == -32600
        assert resps[0]["id"] is None
        assert resps[1] == {"jsonrpc": "2.0", "id": 99, "result": {}}

    def test_a_malformed_params_line_answers_and_the_loop_survives(self):
        code, resps = self._run([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": ["echo"]}),
            json.dumps({"id": 99, "method": "ping"}),
        ])
        assert code == 0
        assert [r["id"] for r in resps] == [1, 99]
        assert resps[0]["error"]["code"] == -32602
        assert "result" not in resps[0]

    def test_full_sequence_and_version_passthrough(self):
        _code, resps = self._run([
            json.dumps({"id": 1, "method": "initialize"}),
            json.dumps({"id": 2, "method": "tools/list"}),
            json.dumps({"id": 3, "method": "tools/call",
                        "params": {"name": "echo", "arguments": {"who": "z"}}}),
        ], version="7.7.7")
        assert resps[0]["result"]["serverInfo"]["version"] == "7.7.7"
        assert [t["name"] for t in resps[1]["result"]["tools"]] == ["echo"]
        assert resps[2]["result"]["content"][0]["text"] == "hi z"

    @pytest.mark.parametrize("first", [
        pytest.param(json.dumps({"id": 1, "method": "ping"}), id="a-request"),
        pytest.param("x" * ((1 << 20) + 10), id="an-oversized-line"),
        pytest.param("[" * 500_000 + "1" + "]" * 500_000, id="a-deep-line"),
    ])
    def test_send_failure_stops_loop(self, first):
        # Every path that writes has to notice a dead stdout, including the two
        # refusals on the read path: a host that hung up is the loop's cue to
        # stop, not a second thing to fail on.
        class BrokenOut:
            def write(self, _s):
                raise BrokenPipeError()
            def flush(self):
                pass
        code = mcp.serve_stdio(
            _reg_with(), version="1.0",
            stdin=io.StringIO(first + "\n" + json.dumps({"id": 2, "method": "ping"}) + "\n"),
            stdout=BrokenOut())
        assert code == 0   # a dead stdout ends the loop cleanly


class TestEngineNote:
    """`initialize` must tell the agent which retrieval engine it is talking to.

    An agent that cannot distinguish a keyword index from a semantic one phrases
    queries for the wrong engine — the exact failure the natural-language eval
    set measures, where BM25 hit@1 collapses on paraphrased queries. The note is
    appended at connect time because the answer is machine state, not build state.
    """

    def test_bm25_only_says_so_and_names_the_upgrade(self, sandbox, monkeypatch):
        from boost_cli.core import dense
        monkeypatch.setattr(dense, "status",
                            lambda: {"ready": False, "reason": "no-store"})
        note = mcp.engine_note()
        assert "BM25 keyword matching only" in note
        assert "boost reindex --dense" in note        # the one next action

    def test_ready_says_hybrid_and_names_the_model(self, sandbox, monkeypatch):
        from boost_cli.core import dense
        monkeypatch.setattr(dense, "status",
                            lambda: {"ready": True, "model": "bge-small"})
        note = mcp.engine_note()
        assert "hybrid" in note
        assert "bge-small" in note
        assert "not configured" not in note

    def test_note_is_appended_to_instructions_not_baked_in(self, sandbox,
                                                           monkeypatch):
        # Guards the reason it lives at initialize: two hosts on one machine
        # must be able to get different answers as the store is built.
        from boost_cli.core import dense
        monkeypatch.setattr(dense, "status", lambda: {"ready": False,
                                                      "reason": "no-store"})
        off = mcp.handle_request({"id": 1, "method": "initialize"},
                                 version="9.9.9", registry=_reg_with())
        monkeypatch.setattr(dense, "status", lambda: {"ready": True,
                                                      "model": "bge-small"})
        on = mcp.handle_request({"id": 1, "method": "initialize"},
                                version="9.9.9", registry=_reg_with())
        assert off["result"]["instructions"] != on["result"]["instructions"]
        # the fixed text names no engine; the note is appended at connect
        assert "SEARCH ENGINE" not in mcp.instructions(ai_available=True)

    def test_note_never_claims_a_key_is_required(self, sandbox, monkeypatch):
        # Same stale-advice trap fix_hint exists to prevent, on a second surface.
        from boost_cli.core import dense
        monkeypatch.setattr(dense, "status",
                            lambda: {"ready": False, "reason": "no-backend"})
        note = mcp.engine_note()
        assert "pip install" in note
        assert "VOYAGE_API_KEY" not in note


class TestInstructionsCoverAllThreeKinds:
    """The catalog holds three kinds; the guidance used to describe one.

    `boost_search` returns skills, rules and workflows — `store.install`
    dispatches all three — but every line of MCP prose said "skills". An agent
    reading it has no reason to search for a guardrail or a slash-command, and
    no way to know that installing a rule edits the context file it loads every
    session. Naming the three is what makes two of them reachable at all.
    """

    def test_instructions_name_the_three_kinds(self):
        low = mcp.instructions(ai_available=True).lower()
        assert "rule" in low and "workflow" in low and "skill" in low

    def test_instructions_say_what_a_rule_does(self):
        # A rule is the kind that steers: it recommends a better path and
        # rules out an anti-pattern. That is the whole reason to search for
        # one, and it is not guessable from the word "rule".
        low = mcp.instructions(ai_available=True).lower()
        assert "anti-pattern" in low

    def test_the_bound_ships_in_the_description_too(self):
        # Six of the instructions' seven load-bearing elements were
        # duplicated into boost_search's description; the seventh — the one
        # that says when NOT to call — was in none of the seven descriptions.
        # On a Gemini-family host the description is the only boost text
        # reliably in context, so the persuasion shipped without the bound.
        desc = _descriptions()
        # one sentence, two homes
        assert mcp.SKIP_IT in mcp.instructions(ai_available=True)
        assert mcp.SKIP_IT in desc["boost_search"]
        # Concrete cases, not a judgement call: asking an agent to rate its
        # own task over-suppressed when it was tried.
        assert "non-trivial" not in mcp.SKIP_IT.lower()
        for case in ("a question", "a one-line edit", "a command you were"):
            assert case in mcp.SKIP_IT

    def test_install_description_still_flags_the_invasive_kind(self):
        # Pre-existing contract, restated here because this change is what
        # makes it actionable: search output now marks kind, so the warning
        # names something the caller can actually see.
        from boost_cli.commands import configuration
        desc = {s["name"]: s["description"]
                for s in configuration.REGISTRY.specs()}["boost_install"]
        assert "rule" in desc.lower()

    def test_install_description_names_each_default_agent_by_its_mechanism(
            self):
        # Written when boost had four targets, and Antigravity CLI — a fifth,
        # and a linking one — went unnamed for weeks after it landed. It is
        # also an MCP host (`agy`), so it reads this very string. Derived from
        # the defaults, so a sixth target fails here instead of going unsaid.
        from boost_cli.commands import configuration
        from boost_cli.core import agents, config
        desc = {s["name"]: s["description"]
                for s in configuration.REGISTRY.specs()}["boost_install"]
        linked, rest = desc.split(" by symlink, ", 1)
        native = rest.split(" by reading that same store directly", 1)[0]
        for name, spec in config.DEFAULTS["agents"].items():
            if not spec.get("enabled", True):
                continue
            links = spec.get("links_skills", True)
            side, other = (linked, native) if links else (native, linked)
            label = agents.display_name(name)
            assert label in side and label not in other, (name, desc)


class TestInstructionsBoundIsATestNotAFeeling:
    """"Non-trivial" is only usable if it decides itself.

    The trigger that shipped before this — does the task have a NAME — stays,
    because it is free to evaluate. What it missed is the task that has no
    tidy name and is still large. The fix is not to ask the agent to judge
    difficulty (it will say "this looks small", and every turn looks small
    when it opens) but to give it properties it can read off the REQUEST:
    more than one file, or something that outlives the session.
    """

    # EMNLP 2025 ("Tool Preferences in Agentic LLMs are Unreliable"): editing
    # only a description moves call rates >10x, and assertive phrasing is the
    # lever. Every boost surface is deliberately invitational.
    COERCIVE = ("always call", "you must", "never skip", "required before",
                "do not proceed")

    def test_the_boundary_is_stated_as_observable_properties(self):
        low = mcp.instructions(ai_available=True).lower()
        assert "more than one file" in low
        assert "outlives" in low or "outlast" in low

    def test_no_trigger_swallows_the_skip_list(self):
        # "you would name it in a commit message" was drafted as a third
        # signal and cut: it is true of every edit that ships, INCLUDING the
        # one-line edit the skip list excuses by name. A trigger that
        # contradicts its own bound turns "check first" into "check always",
        # which is the capture this surface exists to avoid.
        low = mcp.instructions(ai_available=True).lower()
        assert "commit message" not in low

    def test_the_original_nameable_trigger_survives(self):
        # Regression guard: the observable boundary is ADDITIVE. The name test
        # is the cheapest one an agent has and predates this change.
        assert "has a name" in mcp.instructions(ai_available=True).lower()

    def test_the_skip_list_stays_in_plain_sight(self):
        # An unbounded "check first" gets ignored wholesale. The bound is what
        # buys the rest of the guidance its credibility.
        low = mcp.instructions(ai_available=True).lower()
        assert "skip it for a question" in low

    def test_nothing_in_the_guidance_orders_the_agent(self):
        low = mcp.instructions(ai_available=True).lower()
        for coercive in self.COERCIVE:
            assert coercive not in low, (
                "coercive framing %r: an agent that is ordered rather than "
                "persuaded routes around the tool the first time it misses"
                % coercive)

    def test_no_tool_description_orders_the_agent_either(self):
        # Widened from INSTRUCTIONS alone. Gemini CLI never delivers server
        # `instructions` in interactive mode — Config.initialize() does not
        # await mcpInitializationPromise, so getMcpInstructions() returns ""
        # and the context entry is stamped once and short-circuited. The
        # declarations are therefore the only boost text reliably in context
        # on every host, which is why the trigger, the cost and now the
        # already-loaded defeater are all repeated into them. A clause that
        # moved from INSTRUCTIONS into a description must not shed the rule
        # INSTRUCTIONS was held to on the way. All seven are clean today; this
        # keeps them that way.
        from boost_cli.commands import configuration
        for spec in configuration.REGISTRY.specs():
            low = spec["description"].lower()
            for coercive in self.COERCIVE:
                assert coercive not in low, (
                    "%s's description uses coercive framing %r"
                    % (spec["name"], coercive))


class TestSearchDescriptionNamesTheLockInMoments:
    """Where a check pays most is where a choice gets frozen.

    Trigger design wants indirect signals, not just direct ones: "user asks
    about pricing" is direct, "a decision is about to be locked in" is the
    class an agent recognises on its own. These are the moments where the
    cost of the wrong path is paid for the rest of the project.
    """

    def _search(self):
        return _descriptions()["boost_search"].lower()

    def test_names_setup_shaped_moments(self):
        desc = self._search()
        hits = [m for m in ("new project", "architecture", "linter", "test",
                            "ci", "environment") if m in desc]
        assert len(hits) >= 4, (
            "the description names %r of the lock-in moments; an agent that "
            "cannot recognise the moment will not reach for the tool at it"
            % hits)

    def test_states_what_a_match_contains(self):
        # tool-design's fourth question — "what does it return?" — went
        # unanswered on every tool. An agent that knows a match carries the
        # kind does not need an info round-trip to decide.
        desc = self._search()
        assert "kind" in desc

    def test_keeps_every_existing_guardrail(self):
        desc = self._search()
        assert "the task stays yours" in desc      # non-capture
        assert "10-15 seconds" in desc             # honest cost
        assert "vetted" not in desc                # no unperformed guarantee
        assert "thousands" not in desc             # no unbacked corpus size


class TestHitLinesCarryTheKind:
    """A search reply that hides kind makes `boost_install`'s warning useless.

    Installing a skill copies a file into the store. Installing a RULE merges
    text into the context file the agent loads every session — boost_install's
    own description calls that "the more invasive change" and tells the caller
    to check what kind of thing they are installing. Until the reply said so,
    there was nowhere to check: every hit rendered `name — description (tap)`.
    """

    def test_a_skill_renders_without_a_marker(self):
        # Skills are the common case and the historical shape; marking them
        # too would cost a token on every line to say "nothing unusual here".
        line = mcp.hit_line({"name": "brainstorming", "kind": "skill",
                             "description": "diverge then converge",
                             "tap": "anthropics/skills"})
        assert line == "brainstorming — diverge then converge (anthropics/skills)"

    def test_a_rule_is_marked(self):
        line = mcp.hit_line({"name": "python-style", "kind": "rule",
                             "description": "format before commit",
                             "tap": "PatrickJS/awesome-cursorrules"})
        assert "[rule]" in line
        assert line.startswith("python-style [rule] — ")

    def test_a_workflow_is_marked(self):
        line = mcp.hit_line({"name": "ship-it", "kind": "workflow",
                             "description": "release checklist", "tap": "t"})
        assert "[workflow]" in line

    def test_a_missing_kind_reads_as_a_skill(self):
        # Catalog entries predating the kind field, and any tap whose scanner
        # output is thin, must not render "[None]" at an agent.
        assert mcp.hit_line({"name": "n", "description": "d", "tap": "t"}) == \
            "n — d (t)"

    def test_a_missing_description_still_renders_the_name_and_tap(self):
        line = mcp.hit_line({"name": "n", "kind": "rule", "tap": "t"})
        assert "n [rule]" in line and "(t)" in line


class TestTheEmptyCatalogAnswersDifferentlyFromAMiss:
    """"no skills match X" on a fresh machine is a true sentence that teaches
    the wrong thing. Nothing matched because nothing is *there* — and an agent
    that reads it as "boost has nothing on this" has no reason to ask again.
    tool-design's rule for agent-facing errors applies: say what went wrong
    AND the move that fixes it.
    """

    def test_a_real_miss_names_every_kind_and_the_next_tool(self):
        # A tapped machine that genuinely has no match must not start blaming
        # setup. It names all three kinds, because the index holds all three,
        # and the tool this server offers for exactly this reply: "no skills
        # match" alone gave the agent nowhere to go.
        assert mcp.no_results("widgets", tapped=4) == MISS % "'widgets'"

    def test_nothing_tapped_says_so_and_names_the_fix(self):
        reply = mcp.no_results("widgets", tapped=0)
        assert "no skills, rules or workflows match" not in reply
        assert "boost tap --defaults" in reply

    def test_nothing_tapped_does_not_blame_the_query(self):
        # The query is fine. Repeating it back framed as a failed search is
        # exactly what makes the reply indistinguishable from a real miss.
        assert "widgets" not in mcp.no_results("widgets", tapped=0)

    def test_an_unsearchable_query_is_not_reported_as_a_miss(self):
        # Worse here than on the CLI: an agent told "no skills match 'C++'"
        # has no second query to try, and it is the answer a machine holding
        # 45 C++ entries used to give. The agent has to learn that the term
        # never reached the index, not that the catalogue is empty.
        reply = mcp.no_results("R", tapped=4, dropped=["R"])
        assert "no skills, rules or workflows match" not in reply
        assert "'R'" in reply

    def test_it_names_the_rule_so_the_agent_can_retry(self):
        reply = mcp.no_results("R", tapped=4, dropped=["R"])
        assert "2 or more" in reply

    def test_an_ascii_drop_keeps_its_wording_and_stays_off_github(self):
        # `boost discover` on a query that never reached an index spends a
        # network round trip on nothing (commands/discovery.py's empty state).
        assert mcp.no_results("C++", tapped=4, dropped=["C++"]) == (
            "'C++' did not reach the index, so nothing was searched — a term "
            "needs 2 or more ASCII letters or digits. Retry with a plain-word "
            "description of the task.")

    def test_a_non_ascii_query_is_pointed_at_github(self):
        # GitHub's code search answered a Chinese query with Chinese-language
        # skills; the local tokenizer reads none of it.
        assert mcp.no_results("代码审查", tapped=4, dropped=["代码审查"]) == (
            "'代码审查' did not reach the index, so nothing was searched — a "
            "term needs 2 or more ASCII letters or digits. Retry with a "
            "plain-word description of the task, or call "
            "boost_discover_github with the same query — GitHub's code "
            "search reads non-ASCII text.")

    def test_one_non_ascii_term_among_ascii_drops_is_enough(self):
        reply = mcp.no_results("R 代码", tapped=4, dropped=["R", "代码"])
        assert "boost_discover_github" in reply

    def test_setup_state_outranks_a_non_ascii_query(self):
        reply = mcp.no_results("代码", tapped=0, dropped=["代码"])
        assert "boost tap --defaults" in reply
        assert "boost_discover_github" not in reply

    def test_a_real_miss_is_unchanged_by_the_new_argument(self):
        assert (mcp.no_results("widgets", tapped=4, dropped=[])
                == MISS % "'widgets'")

    def test_setup_state_still_outranks_an_unsearchable_query(self):
        # A machine with no taps could not have matched anything, whatever the
        # query looked like — that branch stays first.
        reply = mcp.no_results("R", tapped=0, dropped=["R"])
        assert "boost tap --defaults" in reply

    def test_a_stopword_only_query_says_nothing_was_searched(self):
        assert mcp.no_results("the and of", tapped=4, ignored=True) == (
            "'the and of' holds only common words and punctuation, which the "
            "index ignores, so nothing was searched. Retry with a plain-word "
            "description of the task.")

    def test_setup_state_outranks_an_ignored_query(self):
        reply = mcp.no_results("the", tapped=0, ignored=True)
        assert "boost tap --defaults" in reply

    def test_dropped_terms_outrank_ignored(self):
        reply = mcp.no_results("R", tapped=4, dropped=["R"], ignored=True)
        assert reply.startswith("'R' did not reach the index")

    def test_ignored_query_echo_is_bounded(self):
        reply = mcp.no_results("the " * 100000, tapped=4, ignored=True)
        assert len(reply) < 400


class TestTheMissReplyDoesNotCostWhatTheQueryCost:
    """The miss is the reply an agent hits repeatedly while it rephrases, and
    it echoed the query back whole. That made the one *recurring* reply on this
    surface the only unbounded one — a 1:1 amplifier beside a body capped at
    READ_LIMIT and a line capped at MAX_LINE_CHARS. (`chat.DESC_CHARS` is the
    same shape of cut and is where the word-boundary handling comes from, but
    it bounds the AI prompt in `core/chat.py`, not anything on this surface.)
    """

    def test_a_real_query_is_echoed_unchanged(self):
        # 120 sits above the longest query this repo grades itself on (87
        # characters, over 141 rows of tests/eval/golden*.jsonl), so the cap
        # must never fire on a question anyone actually asks. The functional
        # suite pins the short form byte for byte.
        q = "x" * mcp.QUERY_ECHO_CHARS
        assert mcp.no_results(q, tapped=4) == MISS % repr(q)

    def test_a_huge_query_comes_back_bounded(self):
        reply = mcp.no_results("word " * 40000, tapped=4)
        assert len(reply) < MISS_CAP, len(reply)
        assert "…' — call" in reply

    def test_the_bound_holds_for_a_query_with_no_spaces_to_cut_on(self):
        # rsplit(" ") finds no boundary inside the budget, so the cut has to
        # fall back to a hard one rather than returning the whole string.
        reply = mcp.no_results("z" * 100000, tapped=4)
        assert len(reply) < MISS_CAP, len(reply)

    def test_newlines_are_collapsed_before_the_cut_not_after(self):
        # repr expands what it cannot print, so a bound applied to text that
        # still holds newlines is not a bound: 120 of them render as 240
        # characters of backslash-n.
        reply = mcp.no_results("\n" * 100000, tapped=4)
        assert "\\n" not in reply
        assert len(reply) < MISS_CAP, len(reply)

    def test_an_unsearchable_term_is_bounded_too(self):
        # Same amplifier by the other road: `dropped` holds words split off
        # the query, so a query with no whitespace is one enormous term.
        reply = mcp.no_results("q", tapped=4, dropped=["!" * 100000])
        assert len(reply) < 400, len(reply)

    def test_many_unsearchable_terms_are_counted_not_listed(self):
        reply = mcp.no_results("q", tapped=4,
                               dropped=["!%d" % i for i in range(500)])
        assert "and 492 more" in reply
        assert len(reply) < 400, len(reply)

    def test_a_short_dropped_list_is_still_listed_in_full(self):
        reply = mcp.no_results("q", tapped=4, dropped=["c++", "R"])
        assert "'c++', 'R'" in reply
        # "2 or more ASCII letters" is in the same sentence, so count the
        # quoted terms rather than grepping for the word "more".
        assert reply.count("'") == 4, reply

    def test_echo_cuts_on_a_word_boundary_when_there_is_one(self):
        cut = mcp.echo("alpha bravo charlie delta", limit=12)
        assert cut == "alpha bravo …"

    def test_echo_leaves_text_inside_the_budget_alone(self):
        assert mcp.echo("alpha bravo", limit=12) == "alpha bravo"

    def test_a_word_ending_exactly_on_the_budget_survives(self):
        # The cut looks one character PAST the budget, so a space sitting on
        # the boundary is seen. Cutting at the budget hides it, and "cde" —
        # which fits exactly — would be thrown away for an ellipsis.
        assert mcp.echo("ab cde fgh", limit=6) == "ab cde …"

    def test_exactly_the_listed_number_is_listed_not_counted(self):
        # The boundary `len(dropped) > ECHO_TERMS` decides. At exactly the
        # limit there is no remainder, and a reply ending "and 0 more" would
        # be both noise and false.
        terms = ["!%d" % i for i in range(mcp.ECHO_TERMS)]
        reply = mcp.no_results("q", tapped=4, dropped=terms)
        assert "and 0 more" not in reply
        assert reply.count("'") == 2 * mcp.ECHO_TERMS, reply

    def test_one_over_the_listed_number_counts_the_remainder(self):
        terms = ["!%d" % i for i in range(mcp.ECHO_TERMS + 1)]
        reply = mcp.no_results("q", tapped=4, dropped=terms)
        assert "and 1 more" in reply

    def test_an_unprintable_query_cannot_grow_the_reply(self):
        # Collapsing whitespace is not enough to make the budget a budget:
        # repr renders a NUL as the four characters \x00, so 120 of them
        # inside the cut are a 480-character reply. `str.isprintable` is the
        # predicate repr escapes on, so it is the one that has to be applied.
        reply = mcp.no_results("\x00" * 100000, tapped=4)
        assert "\\x00" not in reply
        assert len(reply) < 200, len(reply)

    def test_an_unprintable_inside_real_text_is_dropped_not_escaped(self):
        assert mcp.echo("ab\x00cd") == "abcd"


def _descriptions(ai_available: bool = True):
    """Every tool description, rendered for a stated machine.

    boost_search's is priced per machine (`mcp.search_cost`), so reading it
    without fixing `ai.available` would make these pins depend on whether the
    box running the suite has `claude` on PATH or a key exported.
    """
    from unittest import mock

    from boost_cli.commands import configuration
    from boost_cli.core import ai
    with mock.patch.object(ai, "available", return_value=ai_available):
        return {s["name"]: s["description"]
                for s in configuration.REGISTRY.specs()}


class TestTheAlreadyLoadedDefeater:
    """The trigger fired, and a proposition boost never wrote down overruled it.

    Forensics on a Gemini CLI session: asked to build a RAG app with LangGraph,
    LangChain and LangSmith, the agent shipped it without calling one boost
    tool. Asked why, it said it had "immediately activated the pre-installed
    local skills — langchain-rag and rag-engineer" and "overlooked calling
    mcp_boost_boost_search". boost_search's description already named that
    exact moment ("a new project or subsystem, an architecture decision,
    environment and tooling config"), and the agent paraphrased the list back.

    So the trigger did not fail to fire — it fired and was overruled. Every
    trigger boost ships is a predicate over the REQUEST. The gate the model
    applied was a predicate over its OWN CONTEXT: something already matched,
    so I am covered.

    Measured on the parent commit, over INSTRUCTIONS plus all six tool
    descriptions (6,346 characters), that proposition appears nowhere:
    'already have' 0, 'already loaded' 0, 'already matched' 0, 'even if' 0,
    'even when' 0, 'enough' 0, 'sufficient' 0, 'covered' 0, 'active skill' 0.
    A clause that does not exist cannot have failed.

    These pin the missing clause. It is a DEFEATER placed downstream of the
    existing gate, not a fourth trigger — the two signals are unchanged and
    the skip list is untouched.
    """

    def test_the_instructions_address_what_is_already_loaded(self):
        low = mcp.instructions(ai_available=True).lower()
        assert "already holding a match" in low

    def test_it_says_what_an_active_skill_is_rather_than_what_it_is_not(self):
        # Deliberately a scope statement, not a contradiction. An earlier draft
        # said "an active skill does not answer this question", which a model
        # compresses to "an active skill is never enough" — a standing order to
        # search, i.e. exactly the capture this whole surface is written to
        # avoid. What survives is the description an agent can check against
        # its own situation: installed earlier, matched on its own description,
        # one kind of three. The conclusion is left to the reader.
        low = mcp.instructions(ai_available=True).lower()
        assert "installed on an earlier day" in low
        assert "matched on its own description" in low
        assert "one kind of three" in low
        assert "does not answer this question" not in low
        assert "never enough" not in low

    def test_it_sits_downstream_of_the_two_signals_not_beside_them(self):
        # Order is the argument. A fourth trigger would widen the gate; this
        # narrows an exception to it, so it has to be read after the gate it
        # defeats and before the miss protocol that keeps the tool honest.
        text = mcp.instructions(ai_available=True)
        gate = text.index("WORTH THE SECONDS")
        defeater = text.index("ALREADY HOLDING A MATCH")
        miss = text.index("Finding nothing")
        assert gate < defeater < miss

    def test_it_leaves_the_two_signals_and_the_skip_list_exactly_as_they_were(self):
        # Regression guard on the shape of the change: a defeater that quietly
        # widened the trigger, or ate the bound, would be the same failure in
        # the other direction.
        low = mcp.instructions(ai_available=True).lower()
        assert "more than one file" in low
        assert "outlives this session" in low
        assert "skip it for a question" in low
        assert "the task stays yours" in low

    def test_the_search_description_repeats_it(self):
        # Gemini CLI never delivers server `instructions` in interactive mode:
        # Config.initialize() does not await mcpInitializationPromise, so
        # getMcpInstructions() returns "" and startChat stamps the context
        # entry once, under a stable id, and short-circuits; the later
        # refreshMcpContext() re-renders Tier 1 only and excludes project
        # memory. The failing session's log has an empty ${environmentMemory}
        # slot and zero hits for "start of server instructions". Claude Code
        # does deliver them. The declarations are the only text present on
        # every host, which is why the trigger and the cost are already
        # duplicated there — the defeater has to be too, or it is absent on
        # the host where the failure was observed.
        low = _descriptions()["boost_search"].lower()
        assert "one kind of three" in low
        assert "[installed]" in low

    def test_the_defeater_sits_against_the_trigger_list_it_protects(self):
        # It defends the lock-in list specifically — "a new project or
        # subsystem, an architecture decision, environment and tooling config"
        # is what the failing session matched and then discounted. Sentences
        # that qualify each other and sit paragraphs apart do not get read as
        # one thought.
        #
        # The one sentence allowed between them is the authoring trigger, which
        # is the last item of the same enumeration and shares its verb ("Reach
        # for it..."). Putting the defeater ahead of it read as a topic change
        # mid-list and stranded "Also before writing a skill" from the clause
        # it continues. 400 is that sentence plus headroom, not a free budget.
        desc = _descriptions()["boost_search"]
        lock_in = desc.index("architecture decision")
        defeater = desc.index("one kind of three")
        assert lock_in < defeater
        assert desc.index("Also before writing") < defeater
        assert defeater - lock_in < 400, (
            "the defeater drifted %d characters from the trigger list it "
            "qualifies" % (defeater - lock_in))

    def test_boost_list_no_longer_only_looks_inward(self):
        # boost_list was the crowd-out amplifier. Its description said an
        # installed item is "capability you own and may not know you own" —
        # true, and purely inward-facing. Had the failing agent called the free
        # tool, that sentence would have CONFIRMED the belief that stopped it.
        # The inward half stays; it is the only half that used to be said.
        low = _descriptions()["boost_list"].lower()
        assert "capability you own" in low            # the half that was right
        assert "not what exists" in low               # the half that was missing
        assert "boost_search" in low                  # and where the rest lives


class TestListDescriptionCarriesItsOwnTrigger:
    """`boost_list` has to sell itself on the host that drops INSTRUCTIONS.

    Same mechanism as the defeater above: Gemini CLI never delivers server
    `instructions` in interactive mode, so a function declaration is the only
    boost text reliably in context at the moment an agent picks a tool.
    INSTRUCTIONS says "boost_list is free, call it whenever"; the declaration
    has to carry that itself, or on that host the one tool the guidance calls
    free arrives with no stated reason to reach for it.

    The cost half is deliberately NOT symmetrical with boost_search's. This
    tool is a local file read — the lock file and the tap list, no catalog
    scan, which `test_it_never_reads_the_catalog` holds true — so it names
    that mechanism and stays silent about "10-15 seconds", which is the other
    tool's price and would be an invented one here.
    """

    def test_it_says_why_it_is_free_and_not_only_that_it_is_fast(self):
        # "instant" is a claim about the clock; "a local file read" is the
        # reason for it, and the reason is the part an agent can check against
        # its own model of what a call costs. Both ship, and so does the word
        # INSTRUCTIONS uses for this tool — free.
        low = _descriptions()["boost_list"].lower()
        assert "local file read" in low
        assert "free" in low
        assert "instant" in low
        assert "read-only" in low

    def test_it_states_the_threshold_and_the_mistake(self):
        # The trigger, in the same three beats as the guidance: no threshold,
        # the moment it applies to, and what happens to an agent that skips it.
        low = _descriptions()["boost_list"].lower()
        assert "no threshold worth applying" in low
        assert "about to plan something" in low
        assert "sits on disk" in low

    def test_it_does_not_borrow_the_price_of_the_slow_tool(self):
        # boost_list reranks nothing and reads no catalog. Quoting the other
        # tool's cost here would talk an agent out of the one call the whole
        # surface wants it to make without deliberating.
        low = _descriptions()["boost_list"].lower()
        assert "10-15 seconds" not in low
        assert "reranks" not in low

    def test_it_stays_far_shorter_than_the_tool_that_costs_time(self):
        # boost_search earns 2,000 characters by being the expensive call that
        # needs justifying. A free tool that grew to match it would be spending
        # context it never earned.
        desc = _descriptions()
        assert len(desc["boost_list"]) < len(desc["boost_search"]) / 2


class TestStoreStateIsDeclared:
    """A marker or line a reply can carry is named where the agent reads it.

    boost_list marks a skill whose store copy is gone `[missing]`, and
    boost_info adds a `store:` line for it and for a copy held aside, and a
    `sidelined:` line. An agent never told a marker exists reads it as noise.
    """

    def test_boost_list_names_the_missing_marker(self):
        low = _descriptions()["boost_list"].lower()
        assert "[missing] where its store copy is gone" in low
        assert "boost heal" in low

    def test_boost_info_names_the_store_line(self):
        low = _descriptions()["boost_info"].lower()
        assert "a store line when its copy is missing or held aside" in low
        assert "a sidelined line when it was unlinked on purpose" in low


class TestCoverageLine:
    """`boost_list`'s footer: the exact half of the answer, and no more.

    A machine showing `0 rules` cannot have loaded the guardrail that would
    have steered this task — that inference is what the footer is for, and the
    installed counts are enough to support it on their own.
    """

    def test_it_counts_the_three_kinds_from_the_lock_sections(self):
        line = mcp.coverage_line(
            {"skill": {"a": {}, "b": {}}, "rule": {}, "workflow": {"w": {}}},
            tapped=3)
        assert "2 skills · 0 rules · 1 workflow installed here" in line

    def test_a_kind_at_zero_is_printed_rather_than_omitted(self):
        # The zero is the signal. Dropping empty kinds to tidy the line would
        # delete the only evidence that a whole kind is missing from the
        # machine, which is the inference the footer exists to make available.
        line = mcp.coverage_line({"skill": {}, "rule": {}, "workflow": {}},
                                 tapped=2)
        assert "0 skills · 0 rules · 0 workflows" in line

    def test_it_quotes_no_number_it_cannot_compute_exactly(self):
        # The draft this replaced ended with "the tapped catalog holds 57,119
        # skills · 3,016 rules · 11,520 workflows". Those are un-de-duplicated
        # index entries, and CLAUDE.md's own eval section is the refutation:
        # the ranked list de-duplicates on CONTENT HASH precisely because 13
        # distinct skills named `code-reviewer` collapsing into one slot was
        # "crediting the ranker with a compression that existed only in the
        # scoring code". 57,119 entries is not 57,119 distinct capabilities.
        # It was also the only new text with no bound attached — the closest
        # thing in the surface to a sales pitch — in the one place an agent
        # cannot check it. The installed counts cannot inflate; nothing else
        # numeric belongs here.
        line = mcp.coverage_line(
            {"skill": {"a": {}, "b": {}}, "rule": {}, "workflow": {"w": {}}},
            tapped=57119)
        assert re.findall(r"\d+", line) == ["2", "0", "1"], (
            "coverage_line leaked a number that is not an installed count: %r"
            % line)

    def test_one_of_a_kind_is_singular(self):
        line = mcp.coverage_line({"skill": {"a": {}}, "rule": {"r": {}},
                                  "workflow": {"w": {}}}, tapped=1)
        assert "1 skill · 1 rule · 1 workflow installed here" in line

    def test_a_tapped_machine_is_pointed_at_the_catalog_not_at_setup(self):
        line = mcp.coverage_line({"skill": {"a": {}}}, tapped=4)
        # Case-exact, and each clause is a claim rather than a copy of the
        # sentence: the outward half, who answers it, and that it spans every
        # kind (a footer that pointed at skills alone would reproduce the bug
        # in a smaller font).
        assert "installed here — what this machine holds, not what exists. " in line
        assert "boost_search reads the tapped registries themselves, across " in line
        assert "all three kinds." in line
        assert "boost tap" not in line

    def test_one_tap_is_a_tapped_machine(self):
        # The boundary, and mutation testing is what found it missing: with
        # `tapped > 1` in place of `tapped > 0`, every single-tap machine — the
        # shape of a fresh `boost tap <one repo>` — is told to run
        # `boost tap --defaults`, which is advice for a machine that has none.
        line = mcp.coverage_line({"skill": {"a": {}}}, tapped=1)
        assert "not what exists" in line
        assert "boost tap --defaults" not in line

    def test_an_untapped_machine_names_the_same_command_as_the_other_two(self):
        # `mcp.no_results` and `_tool_doctor` both key their setup message on
        # tapped == 0 and both name `boost tap --defaults` first. The comment
        # at configuration.py:1015-1020 says why: an agent calling two of these
        # in one session must not see the recommendation flip and read it as
        # two different fixes. `boost mcp --seed` is the wrong one to name — it
        # re-registers the server with every agent CLI on PATH as a side
        # effect, and overrides a BOOST_NO_SEED the user set deliberately.
        line = mcp.coverage_line({"skill": {}, "rule": {}, "workflow": {}},
                                 tapped=0)
        assert "Nothing is tapped yet" in line
        assert "boost tap --defaults" in line
        assert "boost mcp --seed" not in line

    def test_the_untapped_branch_keys_on_taps_not_on_an_empty_lock(self):
        # These two states are different and used to be confusable: a machine
        # with items installed can still have had its taps removed, and a
        # freshly tapped machine has nothing installed yet. The counts and the
        # setup note answer different questions, so each keys on its own input.
        installed_untapped = mcp.coverage_line(
            {"skill": {"a": {}}, "rule": {}, "workflow": {}}, tapped=0)
        assert "1 skill" in installed_untapped
        assert "boost tap --defaults" in installed_untapped
        empty_but_tapped = mcp.coverage_line(
            {"skill": {}, "rule": {}, "workflow": {}}, tapped=9)
        assert "boost tap --defaults" not in empty_but_tapped

    def test_a_missing_lock_section_counts_as_zero(self):
        # lockfile.all_installed() always returns all three, but a caller
        # passing a partial dict must not crash the one tool that is supposed
        # to be free to call.
        assert "0 rules" in mcp.coverage_line({"skill": {"a": {}}}, tapped=1)


class TestOverlapNote:
    """How much of a search reply is already on the machine.

    The defeater's other half, and the only place the `[installed]` marker's
    imprecision is disclosed to the agent that reads it.
    """

    def test_no_hits_no_note(self):
        # The empty reply is mcp.no_results' job; a second sentence about zero
        # overlap on top of it would be noise.
        assert mcp.overlap_note(0, 0) == ""

    def test_nothing_installed_says_so(self):
        # Directly refutes "something already matched, so I am covered": every
        # line on screen is something this machine does not have. Byte-exact
        # because it is one short sentence, the way no_results' miss branch is.
        assert mcp.overlap_note(0, 8) == \
            "\n(none of these are installed on this machine.)"

    def test_a_partial_overlap_counts_both_sides(self):
        note = mcp.overlap_note(3, 10)
        assert "3 of 10" in note
        assert "[installed]" in note

    def test_a_total_overlap_is_still_reported_as_a_count(self):
        # No special case: "10 of 10" is a true and useful sentence, and a
        # bespoke "you have all of these" line would be the one shape an agent
        # could read as "stop here".
        assert "10 of 10" in mcp.overlap_note(10, 10)

    def test_it_discloses_that_the_marker_matches_on_the_name_alone(self):
        # The marker is name-keyed, matching lockfile.find_any and
        # store.install. That is a real false-positive rate — the corpus holds
        # 13 different skills called `code-reviewer` — and it errs in the
        # direction that suppresses a search, so it cannot go unsaid.
        #
        # Keying it more precisely was the alternative and was rejected: the
        # lock file IS name-keyed, so a tap-qualified marker would disagree
        # with the tool it is advising about. A hit marked "not installed"
        # that `boost_install <name>` then resolves to the item already in the
        # lock is a second, contradicting notion of identity inside one reply.
        # Disclosing the imprecision keeps one identity and hands the agent
        # the field that resolves it — every hit line already names its tap.
        #
        # Case-exact, clause by clause. Each is a separate load-bearing claim —
        # what the match is on, which tools share it, what the consequence is,
        # and the field that resolves it — and losing any one of them leaves an
        # agent trusting a marker it has not been told the limits of.
        note = mcp.overlap_note(2, 5)
        assert "already installed here, marked [installed]. The match " in note
        assert "is on the name alone — the same test boost_install and " in note
        assert "so an item from a different tap that shares a name is " in note
        assert "marked too; each line names its tap.)" in note

    def test_it_never_claims_more_overlap_than_there_were_hits(self):
        assert "5 of 5" in mcp.overlap_note(5, 5)


class TestReachNote:
    """Every search reply says how far it reached, and what reaches further.

    The search -> discover handoff fired only on a literally empty result,
    which never happens once dense vectors are built: it pointed at discover
    for 0 of 10 true misses on the 7 default taps. So the hit reply carries
    the pointer unconditionally, with the count that bounds what it saw.
    """

    def test_one_registry_is_singular(self):
        assert mcp.reach_note(1) == (
            "searched 1 tapped registry; boost_discover_github searches "
            "GitHub for SKILL.md repositories beyond them")

    def test_many_registries_are_plural(self):
        assert mcp.reach_note(471) == (
            "searched 471 tapped registries; boost_discover_github searches "
            "GitHub for SKILL.md repositories beyond them")

    def test_two_is_already_plural(self):
        assert mcp.reach_note(2).startswith("searched 2 tapped registries; ")

    SETUP = ("searched only boost's own built-in items — nothing is tapped "
             "yet, so ask the user to run `boost tap --defaults` to add the "
             "recommended registries; boost_discover_github searches GitHub "
             "for SKILL.md repositories beyond them")
    CLI_SETUP = ("searched only boost's own built-in items — nothing is "
                 "tapped yet, so add the recommended registries with `boost "
                 "quickstart`; `boost discover <terms>` searches GitHub for "
                 "SKILL.md repositories beyond them")

    @pytest.mark.parametrize("n", [0, -1])
    def test_nothing_tapped_says_what_it_searched(self, n):
        # boost's own tap still answers, and its two long descriptions match
        # almost any task, so the hit reply is the one that most needs to
        # say the shelf behind it is empty. The empty reply is no_results'.
        assert mcp.reach_note(n) == self.SETUP
        assert mcp.cli_reach_note(n) == self.CLI_SETUP

    def test_each_surface_names_its_own_setup_command(self):
        # MCP keys on the command no_results and coverage_line relay to the
        # user; the CLI on config.setup_hint, the one CLI spelling.
        from boost_cli.core import config
        assert "`boost tap --defaults`" in mcp.no_results("q", tapped=0)
        assert "`boost tap --defaults`" in mcp.reach_note(0)
        assert config.setup_hint() in mcp.cli_reach_note(0)
        assert "tap --defaults" not in mcp.cli_reach_note(0)

    def test_a_filter_counts_the_taps_it_kept(self):
        assert mcp.reach_note(5, kept=2) == mcp.reach_note(2)
        assert mcp.reach_note(5, kept=1) == mcp.reach_note(1)
        assert mcp.reach_note(3, kept=None) == mcp.reach_note(3)
        assert mcp.cli_reach_note(5, kept=2) == mcp.cli_reach_note(2)
        assert mcp.cli_reach_note(3, kept=None) == mcp.cli_reach_note(3)

    @pytest.mark.parametrize("tapped", [1, 5])
    @pytest.mark.parametrize("kept", [0, -1])
    def test_a_filter_that_kept_only_the_builtin_says_nothing(self, tapped,
                                                              kept):
        # `tap="boost/builtin"` on a tapped machine: "nothing is tapped yet"
        # would be false there, and the agent named the source itself.
        assert mcp.reach_note(tapped, kept=kept) == ""
        assert mcp.cli_reach_note(tapped, kept=kept) == ""

    def test_nothing_tapped_wins_over_the_filter(self):
        assert mcp.reach_note(0, kept=0) == self.SETUP
        assert mcp.cli_reach_note(0, kept=0) == self.CLI_SETUP

    @pytest.mark.parametrize("tapped", [0, 3])
    def test_an_unreadable_config_says_nothing(self, tapped):
        # The tap list then reads as empty while an index built from the
        # user's real taps may still answer, and the setup command is the
        # advice config_problem exists to refuse.
        assert mcp.reach_note(tapped, config_error="invalid JSON") == ""

    def test_the_cli_names_its_own_command(self):
        assert mcp.cli_reach_note(1) == (
            "searched 1 tapped registry; `boost discover <terms>` searches "
            "GitHub for SKILL.md repositories beyond them")
        assert mcp.cli_reach_note(471) == (
            "searched 471 tapped registries; `boost discover <terms>` "
            "searches GitHub for SKILL.md repositories beyond them")

    def test_the_cli_line_names_no_mcp_tool(self):
        assert "boost_discover_github" not in mcp.cli_reach_note(3)


class TestNonAsciiLetter:
    """The dropped terms a GitHub search could still read.

    `rag.tokenize` keeps ASCII runs only, so a Chinese or Cyrillic query
    tokenizes to nothing and is a guaranteed local miss; GitHub's code search
    answered a Chinese query with Chinese-language skills. `C++` is a different
    case: nothing reads it, so it is not sent anywhere.
    """

    def test_a_cjk_term_is_one(self):
        assert mcp.has_non_ascii_letter(["代码审查"]) is True

    def test_cyrillic_is_one(self):
        assert mcp.has_non_ascii_letter(["тест"]) is True

    def test_ascii_punctuation_and_short_words_are_not(self):
        assert mcp.has_non_ascii_letter(["C++", "R", "c#"]) is False

    def test_one_term_in_a_list_is_enough(self):
        assert mcp.has_non_ascii_letter(["C++", "R", "代码"]) is True

    def test_one_letter_inside_a_term_is_enough(self):
        assert mcp.has_non_ascii_letter(["++é"]) is True

    def test_a_non_ascii_digit_or_symbol_is_not_a_letter(self):
        # Arabic-Indic digits and an em dash: non-ASCII, and not words.
        assert mcp.has_non_ascii_letter(["١٢", "—", "★"]) is False

    def test_nothing_is_nothing(self):
        assert mcp.has_non_ascii_letter([]) is False


class TestHitLineMarksWhatIsAlreadyInstalled:
    """A search reply that cannot tell you what you already have is what makes
    "I already have something" a guess rather than a reading."""

    def test_the_default_is_byte_identical_to_before(self):
        # `installed` is keyword-only and defaults False precisely so every
        # existing assertion on this function keeps passing unchanged.
        assert mcp.hit_line({"name": "n", "description": "d", "tap": "t"}) == \
            "n — d (t)"

    def test_an_installed_skill_is_marked(self):
        line = mcp.hit_line({"name": "rag-engineer", "kind": "skill",
                             "description": "d", "tap": "t"}, installed=True)
        assert line == "rag-engineer [installed] — d (t)"

    def test_an_installed_rule_keeps_both_markers_kind_first(self):
        # The kind marker is what boost_install's warning about the invasive
        # kind is checked against, so it keeps its position next to the name.
        line = mcp.hit_line({"name": "python-style", "kind": "rule",
                             "description": "d", "tap": "t"}, installed=True)
        assert line == "python-style [rule] [installed] — d (t)"

    def test_an_entry_missing_every_field_still_renders(self):
        # scan_dir output is thin for some taps, and a hit line is the only
        # place an agent sees a candidate at all. Every placeholder is pinned:
        # a `None` leaking into any of the three slots renders "None" at an
        # agent as if it were the item's real name, description or tap.
        assert mcp.hit_line({}) == "? —  (?)"
        assert mcp.hit_line({}, installed=True) == "? [installed] —  (?)"

    def test_installed_is_keyword_only(self):
        # Positional would make `hit_line(entry, True)` legal, which reads as
        # nothing at the call site and is one refactor away from meaning the
        # opposite.
        with pytest.raises(TypeError):
            mcp.hit_line({"name": "n", "description": "d", "tap": "t"}, True)


class TestListReportsTheShapeOfWhatIsThere:
    """`boost_list` was the crowd-out amplifier: it answered "what do I have"
    and nothing else, so the one free tool an agent could have called on the
    way to being wrong would have agreed with it. The footer is the second
    half — same call, same cost, no catalog read."""

    def test_the_empty_state_still_gets_the_footer(self, sandbox):
        # The empty machine is where the footer matters most and where a
        # short-circuit `return "nothing installed"` would silently skip it.
        from boost_cli.commands import configuration
        text, is_err = configuration._tool_list({})
        assert is_err is False
        assert text.startswith("nothing installed")
        assert "0 skills · 0 rules · 0 workflows" in text

    def test_a_populated_list_ends_with_the_footer(self, sandbox, monkeypatch):
        from boost_cli.commands import configuration
        monkeypatch.setattr(configuration.lockfile, "all_installed", lambda: {
            "skill": {"brainstorming": {"version": "1.4.0", "tap": "a/b"}},
            "rule": {}, "workflow": {}})
        text, _ = configuration._tool_list({})
        assert text.splitlines()[0].startswith("brainstorming v1.4.0")
        assert text.splitlines()[-1].startswith("1 skill · 0 rules · 0 workflows")

    def test_it_never_reads_the_catalog(self, sandbox, monkeypatch):
        # INSTRUCTIONS ships the claim that boost_list is "instant" (pinned by
        # test_instructions_still_separate_the_free_tool_from_the_slow_one),
        # and that claim is what buys it "no threshold worth applying". A
        # footer that quoted catalog totals would have cost a full tap scan —
        # 423 ms for 71,655 entries on a real install — and made the shipped
        # claim false. Cutting the catalog half of the footer is what pays for
        # this; the counts that remain come from the lock file alone.
        from boost_cli.commands import configuration

        def boom(*_a, **_k):
            raise AssertionError("boost_list read the catalog")

        monkeypatch.setattr(configuration.catalog, "all_entries", boom)
        monkeypatch.setattr(configuration.catalog, "kind_counts", boom)
        configuration._tool_list({})


class TestSearchSaysHowTheOrderWasProduced:
    """`_tool_search` has two branches and only one of them told the truth.

    The RAG branch appends `_ranking_note`, which says in plain words when the
    LLM rerank named in the tool's own description did not run. The frontmatter
    fallback — taken when no index exists — appended nothing at all, so an
    agent on that path got ten confident lines produced by a name-and-
    description scorer and was told nothing about where the order came from.
    Both branches now carry the marker, the overlap note and a ranking note.
    """

    def _entry(self, name, kind="skill"):
        return {"name": name, "kind": kind, "description": "d", "tap": "t"}

    def _run(self, monkeypatch, *, rag_result, frontmatter=(), installed=()):
        from boost_cli.commands import configuration
        monkeypatch.setattr(configuration.rag, "ensure", lambda: True)
        monkeypatch.setattr(configuration.rag, "search",
                            lambda *_a, **_k: rag_result)
        monkeypatch.setattr(configuration.catalog, "search",
                            lambda _q: [(e, 1) for e in frontmatter])
        # A real Tap, not a bare string: the reply now asks each tap whether
        # it is boost's OWN builtin (which must not answer "has this user
        # configured anything"), so a stand-in without a name is no longer a
        # faithful stub of list_taps.
        monkeypatch.setattr(
            configuration.registry, "list_taps",
            lambda: [configuration.registry.Tap(name="t", url="https://x/y")])
        self.lock_reads = []
        monkeypatch.setattr(
            configuration.lockfile, "all_installed",
            lambda: self.lock_reads.append(1) or {
                "skill": {n: {} for n in installed},
                "rule": {}, "workflow": {}})
        text, is_err = configuration._tool_search({"query": "rag"})
        assert is_err is False
        return text

    def _both_branches(self, monkeypatch, entries, **kw):
        rag_hits = ([{"entry": e} for e in entries], "BM25 full-content")
        return (self._run(monkeypatch, rag_result=rag_hits, **kw),
                self._run(monkeypatch, rag_result=None, frontmatter=entries,
                          **kw))

    def test_both_branches_close_with_a_ranking_note_then_the_reach(
            self, monkeypatch):
        # The ranking note used to be the last line; the reach note
        # (`mcp.reach_note`, one tap here) now follows it on both branches.
        for text in self._both_branches(monkeypatch,
                                        [self._entry("langchain-rag")]):
            lines = text.strip().splitlines()
            assert lines[-1] == mcp.reach_note(1)
            assert lines[-2] == ""
            assert lines[-3].startswith("(ranked by ")

    def test_the_fallback_names_the_scorer_that_actually_ran(self, monkeypatch):
        # Naming a specific wrong engine is worse than naming none — rag.rerank
        # says so in its own comment, having once labelled a dense result
        # "BM25 full-content" and sent debugging somewhere else. The fallback
        # is neither engine: it is catalog.search over frontmatter, taken
        # because no index exists yet.
        text = self._run(monkeypatch, rag_result=None,
                         frontmatter=[self._entry("langchain-rag")])
        assert "frontmatter" in text
        assert "no index" in text
        assert "did NOT run" in text          # the rerank the description sells

    def test_the_note_does_not_say_the_description_promised_it(self,
                                                               monkeypatch):
        # On a keyless machine the description now says the rerank is off
        # (mcp.search_cost), so a note calling it "the LLM rerank named in this
        # tool's description" would contradict the text it points at. The note
        # is the per-call truth on both kinds of machine.
        text = self._run(monkeypatch, rag_result=None,
                         frontmatter=[self._entry("langchain-rag")])
        assert "did NOT run" in text
        ranking = [ln for ln in text.splitlines()
                   if ln.startswith("(ranked by ")]
        assert len(ranking) == 1
        assert "description" not in ranking[0]

    def test_the_fallback_does_not_borrow_the_reranked_shape(self, monkeypatch):
        # The whole risk: ten lines that look exactly like a reranked ten, so
        # an agent acts on the top one because the description told it to.
        text = self._run(monkeypatch, rag_result=None,
                         frontmatter=[self._entry("langchain-rag")])
        assert "Claude relevance" not in text

    def test_both_branches_mark_a_hit_that_is_already_installed(self,
                                                                monkeypatch):
        entries = [self._entry("langchain-rag"), self._entry("something-else")]
        for text in self._both_branches(monkeypatch, entries,
                                        installed=["langchain-rag"]):
            assert "langchain-rag [installed] — " in text
            assert "something-else [installed]" not in text

    def test_both_branches_carry_the_overlap_note(self, monkeypatch):
        entries = [self._entry("langchain-rag"), self._entry("something-else")]
        for text in self._both_branches(monkeypatch, entries,
                                        installed=["langchain-rag"]):
            assert "1 of 2" in text

    def test_a_reply_with_no_overlap_says_that_too(self, monkeypatch):
        for text in self._both_branches(monkeypatch, [self._entry("a")]):
            assert "none of these are installed" in text.lower()

    def test_the_lock_file_is_read_once_for_the_whole_reply(self, monkeypatch):
        # `lockfile.find_any` re-reads and re-parses the lock on every call, so
        # the obvious `find_any(name)` inside the marker comprehension is ten
        # reads of the same bytes per search. The union of the three sections
        # is the same name-keyed predicate, once.
        entries = [self._entry("a"), self._entry("b"), self._entry("c")]
        self._run(monkeypatch,
                  rag_result=([{"entry": e} for e in entries], "BM25"))
        assert self.lock_reads == [1]

    def test_an_empty_reply_reads_no_lock_at_all(self, monkeypatch):
        # Nothing to mark, so nothing to look up. mcp.no_results returns before
        # the marker pass on both branches.
        self._run(monkeypatch, rag_result=([], "BM25"))
        assert self.lock_reads == []

    def test_an_empty_reply_is_untouched_on_both_branches(self, monkeypatch):
        # mcp.no_results owns the empty reply, including the untapped-machine
        # branch. Neither the marker nor the overlap note may bolt onto it.
        for text in self._both_branches(monkeypatch, []):
            assert text == MISS % "'rag'"


class TestSearchSaysHowFarItReached:
    """`_tool_search` closes a hit reply with `mcp.reach_note`.

    The count is the user's configured taps, the same number `no_results`
    keys its setup sentence on, narrowed to the ones a ``tap``/``owner``
    filter kept, since that is all the search read.
    """

    def _run(self, monkeypatch, *, taps, entries, **args):
        from boost_cli.commands import configuration
        monkeypatch.setattr(configuration.rag, "ensure", lambda: True)
        monkeypatch.setattr(
            configuration.rag, "search", lambda *_a, **_k: (
                [{"entry": e} for e in entries], "BM25 full-content"))
        monkeypatch.setattr(
            configuration.registry, "list_taps",
            lambda: [configuration.registry.Tap(name=n, url="https://x/" + n)
                     for n in taps])
        monkeypatch.setattr(configuration.catalog, "load_tap", lambda _t: [])
        monkeypatch.setattr(configuration.lockfile, "all_installed", lambda: {
            "skill": {}, "rule": {}, "workflow": {}})
        text, is_err = configuration._tool_search({"query": "rag", **args})
        assert is_err is False
        return text

    HIT: ClassVar[dict] = {"name": "langchain-rag", "kind": "skill",
                           "description": "d", "tap": "a/x"}

    def test_the_hit_reply_closes_with_it(self, monkeypatch):
        text = self._run(monkeypatch, taps=["a/x"], entries=[self.HIT])
        assert text.splitlines()[-1] == mcp.reach_note(1)
        assert text.splitlines()[-2] == ""

    def test_it_counts_the_user_taps_not_the_builtin(self, monkeypatch):
        from boost_cli.core import builtin
        text = self._run(monkeypatch,
                         taps=[builtin.BUILTIN_TAP, "a/x", "b/y"],
                         entries=[self.HIT])
        assert text.splitlines()[-1] == mcp.reach_note(2)

    def test_a_builtin_only_machine_is_told_what_it_searched(self,
                                                             monkeypatch):
        # boost's own tap answers almost any query, and no_results never runs
        # on a hit: without this line the reply read as "the shelf has these
        # two" on a machine whose shelf is empty.
        from boost_cli.core import builtin
        text = self._run(monkeypatch, taps=[builtin.BUILTIN_TAP],
                         entries=[self.HIT])
        lines = text.splitlines()
        assert lines[-1] == mcp.reach_note(0)
        assert lines[-2] == ""
        assert lines[-3].startswith("(ranked by ")
        assert text.count("boost tap --defaults") == 1

    def test_a_filter_to_the_builtin_on_a_tapped_machine_says_nothing(
            self, monkeypatch):
        from boost_cli.core import builtin
        text = self._run(monkeypatch, taps=[builtin.BUILTIN_TAP, "a/x"],
                         entries=[self.HIT], tap=builtin.BUILTIN_TAP)
        assert text.splitlines()[-1].startswith("(ranked by ")
        assert "nothing is tapped yet" not in text

    def test_an_unreadable_config_never_names_the_setup_command(
            self, monkeypatch):
        # An index built before the file broke can still answer while the tap
        # list reads empty; config_problem is why the setup command is wrong.
        from boost_cli.commands import configuration
        monkeypatch.setattr(configuration.config, "check",
                            lambda: "invalid JSON")
        text = self._run(monkeypatch, taps=[], entries=[self.HIT])
        assert text.splitlines()[-1].startswith("(ranked by ")
        assert "boost tap --defaults" not in text

    def test_a_tap_filter_counts_the_taps_it_searched(self, monkeypatch):
        taps = ["a/x", "b/y", "a/z"]
        text = self._run(monkeypatch, taps=taps, entries=[self.HIT],
                         tap="a/x")
        assert text.splitlines()[-1] == mcp.reach_note(1)
        text = self._run(monkeypatch, taps=taps, entries=[self.HIT],
                         owner="a")
        assert text.splitlines()[-1] == mcp.reach_note(2)

    def test_an_empty_reply_does_not_repeat_the_pointer(self, monkeypatch):
        # The miss already names boost_discover_github; a second sentence
        # saying so is the duplicate the empty branch must not carry.
        text = self._run(monkeypatch, taps=["a/x"], entries=[])
        assert text == MISS % "'rag'"
        assert text.count("boost_discover_github") == 1


class TestDoctorCountsWithoutBuildingTheList:
    """`len(catalog.all_entries())` materialised every tap's cache — 71,655
    entries on a real install — to produce one integer. Same reads, no
    accumulation."""

    def test_it_asks_for_counts_not_for_entries(self, sandbox, monkeypatch):
        from boost_cli.commands import configuration

        def boom():
            raise AssertionError("boost_doctor materialised the whole catalog")

        monkeypatch.setattr(configuration.catalog, "all_entries", boom)
        monkeypatch.setattr(configuration.catalog, "kind_counts",
                            lambda: {"skill": 40, "rule": 2, "workflow": 0})
        text, _ = configuration._tool_doctor({})
        assert "42 items available" in text

    def test_the_reported_total_is_still_every_kind(self, sandbox, monkeypatch):
        # "items", not "skills": the comment on this line is explicit that
        # counting rules and workflows as skills overstates one kind and hides
        # the other two in the same breath. Summing the counts keeps that true.
        from boost_cli.commands import configuration
        monkeypatch.setattr(configuration.catalog, "kind_counts",
                            lambda: {"skill": 1, "rule": 1, "workflow": 1})
        text, _ = configuration._tool_doctor({})
        assert "3 items available" in text


class TestDoctorTapLine:
    """The one line `boost_doctor` opens its verdict with.

    Its leading number is what an agent reads as "how many registries can
    answer me", so it is the CONFIGURED count — the same number
    `mcp.no_results` and `mcp.coverage_line` key their setup sentence on. The
    items count stays the whole catalog, boost's own tap included, so the two
    numbers have to explain each other rather than contradict.
    """

    def test_the_ordinary_machine_reads_exactly_as_before(self):
        assert mcp.tap_line(tapped=3, total=3, items=120) == \
            "taps: 3 (120 items available)"

    def test_none_of_them_the_users(self):
        # `boost mcp` leaves this behind: boost's own tap, nothing else.
        assert mcp.tap_line(tapped=0, total=1, items=1) == \
            "taps: 0 + boost's own (1 items available)"

    def test_the_builtin_sits_beside_real_taps(self):
        assert mcp.tap_line(tapped=5, total=6, items=900) == \
            "taps: 5 + boost's own (900 items available)"

    def test_the_empty_machine_is_unchanged(self):
        assert mcp.tap_line(tapped=0, total=0, items=0) == \
            "taps: 0 (0 items available)"

    def test_a_failing_tap_is_not_counted_as_reachable(self):
        # The CLI calls the same count "synced": a clone that lost its .git,
        # sits off its pin, or holds a catalog from another commit.
        assert mcp.tap_line(tapped=3, total=3, items=120, failing=1) == \
            "taps: 2 of 3 synced (120 items available)"

    def test_every_tap_failing_still_says_how_many_there_are(self):
        assert mcp.tap_line(tapped=1, total=1, items=5, failing=1) == \
            "taps: 0 of 1 synced (5 items available)"

    def test_a_failing_tap_beside_the_builtin(self):
        assert mcp.tap_line(tapped=5, total=6, items=900, failing=2) == \
            "taps: 3 of 5 synced + boost's own (900 items available)"

    def test_none_failing_is_the_line_it_always_was(self):
        assert mcp.tap_line(tapped=3, total=3, items=120, failing=0) == \
            mcp.tap_line(tapped=3, total=3, items=120)


class TestDoctorToolOnACorruptConfig:
    """The MCP twin of CLI doctor's `config` issue: with config.json
    unreadable, "no registries tapped — run `boost tap --defaults`" would send
    the agent to re-tap the defaults over the user's real list."""

    def test_it_is_an_issue_with_the_repair_not_a_setup_note(self, sandbox):
        from boost_cli.commands import configuration
        from boost_cli.core import paths
        paths.ensure_dirs()
        paths.config_path().write_text('{"taps": [', encoding="utf-8")
        text, is_error = configuration._tool_doctor({})
        assert is_error is True
        assert "invalid JSON" in text and "re-add their taps" in text
        assert "boost tap --defaults" not in text
        assert text.splitlines()[-1] == "1 issue(s) — run `boost doctor` for details"

    def test_a_healthy_config_is_untouched(self, sandbox):
        from boost_cli.commands import configuration
        text, is_error = configuration._tool_doctor({})
        assert is_error is False and "boost tap --defaults" in text


class TestDoctorToolOnAnItemMaterializedNowhere:
    """The MCP twin of CLI doctor's unreachable item.

    `sync_plan` filters an unwritten row out by design -- nothing wrote that
    file and nothing will -- so an item whose *every* row is unwritten is
    invisible to the plan this tool reports. It reached no agent and the only
    doctor an agent ever reads called the machine healthy. Asserted through
    `_tool_doctor` rather than `boost doctor`, because the two derive the
    count from different code and a fix to one is not a fix to the other.
    """

    def _seed(self, name="house", agent="cursor"):
        from boost_cli.core import config, lockfile, paths
        rp = paths.home() / (".%s" % agent) / "rules" / ("%s.mdc" % name)
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text("# %s\n" % name, encoding="utf-8")
        lockfile.set_rule(name, {"kind": "rule", "materializations": [
            {"agent": agent, "mode": "file", "path": str(rp)}]})
        cfg = config.load()
        cfg["agents"][agent]["enabled"] = False
        config.save(cfg)
        return rp

    def test_it_is_counted_and_named(self, sandbox):
        from boost_cli.commands import configuration
        self._seed()
        text, is_error = configuration._tool_doctor({})
        assert "rule house: reaches no agent boost writes" in text
        assert is_error is True
        assert "0 issue" not in text

    def test_it_is_not_reported_as_modified(self, sandbox):
        """Nothing was tampered with -- no artifact was ever written. The two
        share a label map precisely so they cannot be confused for one
        another."""
        from boost_cli.commands import configuration
        self._seed()
        text, _ = configuration._tool_doctor({})
        assert "modified since install" not in text

    def test_an_item_that_still_reaches_one_agent_is_silent(self, sandbox):
        from boost_cli.commands import configuration
        from boost_cli.core import lockfile, paths
        rp = paths.home() / ".cursor" / "rules" / "house.mdc"
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text("# house\n", encoding="utf-8")
        gone = paths.home() / ".windsurf" / "rules" / "house.mdc"
        lockfile.set_rule("house", {"kind": "rule", "materializations": [
            {"agent": "cursor", "mode": "file", "path": str(rp)},
            {"agent": "windsurf", "mode": "file", "path": str(gone)}]})
        text, _ = configuration._tool_doctor({})
        # cursor stays enabled, so the item reaches somewhere; whatever the
        # windsurf row reports, it is not *unreachable*
        assert "reaches no agent boost writes" not in text

    def test_the_label_map_covers_every_status_this_tool_can_see(self):
        """A status added to CLI doctor and not here drops out of the count on
        the one doctor surface with no human reading it."""
        from boost_cli.commands import configuration
        from boost_cli.core import integrity
        src = pathlib.Path(configuration.__file__).read_text(encoding="utf-8")
        assert "integrity.STATUS_UNREACHABLE:" in src
        assert integrity.STATUS_UNREACHABLE == "unreachable"


class TestDoctorToolOnStoreDirsBoostDidNotInstall:
    """The MCP doctor counts these as CLI doctor does, and words them as sync.

    It printed every plan bucket as an issue and as a ``repr``; a dir boost
    leaves alone by design held it red, and a copy read as a Python tuple.
    """

    @pytest.fixture()
    def installed(self, sandbox, fixture_tap_src):
        from boost_cli.core import catalog, registry, store
        catalog.rebuild_tap(registry.add(str(fixture_tap_src)))
        store.install(catalog.resolve_one("brainstorming"))

    def test_a_dir_that_is_not_a_skill_is_listed_and_not_counted(self, installed):
        from boost_cli.commands import configuration
        from boost_cli.core import paths
        (paths.store_dir() / "synced").mkdir()
        text, is_error = configuration._tool_doctor({})
        assert ("~/.agents/skills/synced holds no SKILL.md, so it is not a skill "
                "— left alone") in text
        assert text.splitlines()[-1] == configuration.DOCTOR_CLEAN
        assert is_error is False

    def test_a_copy_is_worded_and_its_prune_left_to_the_user(self, installed):
        from boost_cli.commands import configuration
        from boost_cli.core import paths
        for d in (paths.home() / ".cursor" / "skills-cursor", paths.store_dir()):
            (d / "automate").mkdir(parents=True, exist_ok=True)
            (d / "automate" / "SKILL.md").write_text("# a\n", encoding="utf-8")
        text, is_error = configuration._tool_doctor({})
        assert ("automate copies a skill from Cursor's built-ins "
                "(~/.cursor/skills-cursor), not boost's — remove with "
                "`boost sync --prune`") in text
        assert "('automate'" not in text
        assert ("1 issue(s) — 1 needs `boost sync --prune`, which deletes or "
                "unlinks, so ask the user first") in text
        assert is_error is True

    def test_a_skill_added_by_hand_is_one_issue_sync_fixes(self, installed):
        from boost_cli.commands import configuration
        from boost_cli.core import paths
        (paths.store_dir() / "pr-me").mkdir()
        (paths.store_dir() / "pr-me" / "SKILL.md").write_text("# m\n",
                                                              encoding="utf-8")
        text, _ = configuration._tool_doctor({})
        assert ("pr-me was added outside boost — `boost sync` records it as a "
                "local skill and links it") in text
        assert "1 issue(s) — run `boost sync` to fix" in text
        assert "--prune" not in text

    def test_a_blocked_link_is_worded_with_who_moves_it(self, installed):
        from boost_cli.commands import configuration
        from boost_cli.core import paths
        link = paths.home() / ".cursor" / "skills" / "brainstorming"
        link.unlink()
        link.mkdir()
        text, is_error = configuration._tool_doctor({})
        assert ("brainstorming not linked for cursor: ~/.cursor/skills/"
                "brainstorming is in the way and is not boost's — ask the user "
                "to move or delete it, then run `boost sync`") in text
        assert "('brainstorming'" not in text and is_error is True

    def test_a_link_outside_the_scope_is_worded_with_its_prune(self, installed):
        from boost_cli.commands import configuration
        from boost_cli.core import lockfile
        e = lockfile.get_skill("brainstorming")
        e["only_agents"] = ["cursor"]
        lockfile.set_skill("brainstorming", e)
        text, _ = configuration._tool_doctor({})
        assert ("brainstorming is linked for claude-code, outside its declared "
                "scope — `boost sync --prune` removes the link") in text
        assert "('brainstorming'" not in text

    def test_a_dir_boost_cannot_name_a_skill_by_is_a_note(self, installed):
        import shutil

        from boost_cli.commands import configuration
        from boost_cli.core import paths
        shutil.copytree(paths.store_dir() / "brainstorming",
                        paths.store_dir() / "brainstorming copy")
        text, is_error = configuration._tool_doctor({})
        assert ("~/.agents/skills/brainstorming copy: boost cannot record a "
                "skill by that name") in text
        assert is_error is False

    def test_a_lost_lock_is_one_sync_re_records(self, installed):
        from boost_cli.commands import configuration
        from boost_cli.core import paths
        paths.lockfile_path().unlink()
        text, _ = configuration._tool_doctor({})
        assert ("1 store dir the lock file has lost (brainstorming) — `boost "
                "sync` re-records it") in text
        assert "boost replay" not in text

    def test_a_corrupt_lock_is_the_users_to_restore(self, installed):
        from boost_cli.commands import configuration
        from boost_cli.core import lockfile, paths
        paths.lockfile_path().write_text("{oops", encoding="utf-8")
        text, is_error = configuration._tool_doctor({})
        # One install, so no snapshot before it: nothing to roll back to.
        assert not lockfile.has_history()
        fix = "rebuild it from the store with `boost sync --rebuild-lock`"
        assert ("the lock file is corrupt — ask the user to %s" % fix) in text
        assert ("1 store dir the lock file cannot be read about (brainstorming) "
                "— %s, and it will know whose they are" % fix) in text
        assert "boost replay" not in text
        # Neither is sync's to fix, so the verdict must not prescribe it.
        assert ("2 issue(s) — 2 are the user's to change, and `boost sync` "
                "leaves them") in text
        assert "re-records" not in text and is_error is True

    def test_a_schema_lock_that_records_everything_is_not_healthy(self, installed):
        # It answered "healthy" while CLI `doctor` and `heal` exited 1.
        import json

        from boost_cli.commands import configuration
        from boost_cli.core import paths
        lock = paths.lockfile_path()
        raw = json.loads(lock.read_text(encoding="utf-8"))
        raw["version"] = 4
        lock.write_text(json.dumps(raw), encoding="utf-8")
        text, is_error = configuration._tool_doctor({})
        assert ("the lock file is schema v4, newer than this boost's v3 — ask "
                "the user to upgrade boost with `boost self-update`") in text
        assert "boost replay" not in text
        assert ("1 issue(s) — 1 is the user's to change, and `boost sync` "
                "leaves it") in text
        assert "healthy" not in text and is_error is True

    def test_a_plugin_variant_is_listed_and_not_counted(self, installed,
                                                        claude_plugin):
        from boost_cli.commands import configuration
        claude_plugin(body="# theirs\n")
        text, is_error = configuration._tool_doctor({})
        assert "ships a different skill by that name" in text
        assert is_error is False


class TestDoctorVerdict:
    """Which issues `boost sync` fixes, named per kind.

    "Run `boost sync` to fix" over a lock only `boost replay` restores and a
    file only the user can move sent an agent round a loop: it ran sync, saw
    nothing change, and was told the same again.
    """

    @staticmethod
    def _verdict(total, lock_bad=False, lost=False, **buckets):
        from boost_cli.commands import configuration
        return configuration._doctor_verdict(buckets, total, lock_bad, lost)

    def test_only_what_sync_fixes(self, sandbox):
        assert self._verdict(2, missing_links=[1, 2]) == (
            "2 issue(s) — run `boost sync` to fix")

    def test_a_lost_lock_is_sync_s_to_re_record(self, sandbox):
        assert self._verdict(1, lost=True, unrecorded_store=["a"]) == (
            "1 issue(s) — run `boost sync` to fix")

    def test_each_kind_present_is_named(self, sandbox):
        got = self._verdict(
            7, lock_bad=True, missing_links=[1],
            foreign_store=[("a", "o", "/x/a", "identical")],
            out_of_scope_links=[("b", "cursor")],
            plugin_duplicates=[("c", "p@m", "/y", "identical"),
                               ("d", "p@m", "/z", "differs")],
            blocked_links=[("e", "cursor", "/w")],
            unreadable_store=[("f", "/v")])
        assert got == (
            "7 issue(s) — `boost sync` fixes 1; 3 need `boost sync --prune`, "
            "which deletes or unlinks, so ask the user first; 3 are the "
            "user's to change, and `boost sync` leaves them")

    def test_a_newer_plugin_copy_is_prunes_and_an_older_one_is_a_note(self, sandbox):
        got = self._verdict(1, plugin_duplicates=[
            ("c", "p@m", "/y", "newer-in-plugin:git"),
            ("d", "p@m", "/z", "newer-in-boost:upper-bound")])
        assert got == ("1 issue(s) — 1 needs `boost sync --prune`, which "
                       "deletes or unlinks, so ask the user first")

    def test_one_of_each_reads_in_the_singular(self, sandbox):
        assert self._verdict(2, foreign_store=[("a", "o", "/x/a", "differs")],
                             unrecorded_store=["b"]) == (
            "2 issue(s) — 1 needs `boost sync --prune`, which deletes or "
            "unlinks, so ask the user first; 1 is the user's to change, and "
            "`boost sync` leaves it")

    def test_a_repository_is_the_users_not_prunes(self, sandbox):
        from boost_cli.core import paths
        (paths.store_dir() / "r" / ".git").mkdir(parents=True)
        assert self._verdict(1, foreign_store=[("r", "Codex", "/x/r", "differs")]) == (
            "1 issue(s) — 1 is the user's to change, and `boost sync` leaves it")


class TestTheStatedCostIsPricedPerMachine:
    """boost_search quoted "10-15 seconds — an LLM reranks every match" on every
    machine, while `rag.rerank` returns the retrieval order without an LLM call
    wherever `ai.available()` is False.

    Measured with no AI backend over the 10,152-entry eval corpus: a median of
    0.009 s per search, 0.069 s for the first in a fresh process. The stated
    cost is what the "worth the seconds" gate is weighed against, so quoting
    the rerank's price where no rerank runs talks an agent out of a free call.

    Driven through `handle_request`, the path a host takes, with
    `ai.available` fixed rather than read off the machine running the suite.
    """

    def _connect(self, monkeypatch, ai_available):
        from boost_cli.commands import configuration
        from boost_cli.core import ai
        monkeypatch.setattr(ai, "available", lambda: ai_available)
        init = mcp.handle_request({"id": 1, "method": "initialize"},
                                  version="9.9.9",
                                  registry=configuration.REGISTRY)
        listing = mcp.handle_request({"id": 2, "method": "tools/list"},
                                     version="9.9.9",
                                     registry=configuration.REGISTRY)
        search = next(t for t in listing["result"]["tools"]
                      if t["name"] == "boost_search")
        return init["result"]["instructions"], search["description"]

    def test_a_keyless_machine_is_not_quoted_the_rerank_price(self,
                                                              monkeypatch):
        instr, desc = self._connect(monkeypatch, False)
        for text in (instr, desc):
            assert "10-15 seconds" not in text
            assert "reranks every match" not in text
            assert "no LLM call" in text
            assert "shortlist to read" in text
        # The gate's heading named the rerank's currency too. Its two signals
        # stay; the heading stops pricing them in seconds nobody spends here.
        # Scoped to the text before the engine note, whose install hint is
        # machine state this test does not fix.
        assert "seconds" not in instr.split("SEARCH ENGINE:")[0].lower()
        assert "WORTH A SEARCH" in instr

    def test_a_machine_with_ai_is_still_quoted_it(self, monkeypatch):
        # The regression guard in the other direction: the rerank is the
        # largest measured quality lever in the stack, and its price stays
        # stated wherever it is paid.
        instr, desc = self._connect(monkeypatch, True)
        for text in (instr, desc):
            assert "10-15 seconds" in text
            assert "answers from a local cache" in text
            assert "no LLM call" not in text
        assert "WORTH THE SECONDS" in instr

    def test_the_price_is_read_when_the_host_connects(self, monkeypatch):
        # One registry, two machine states, two answers — so nothing froze the
        # description when `configuration` was imported.
        _, keyless = self._connect(monkeypatch, False)
        _, with_ai = self._connect(monkeypatch, True)
        assert keyless != with_ai

    def test_both_surfaces_quote_one_clause(self, monkeypatch):
        # An agent sees both texts in one context window, so they must agree
        # on the price in either state. One clause, interpolated twice.
        for state in (True, False):
            for text in self._connect(monkeypatch, state):
                assert mcp.search_cost(state) in text

    def test_only_the_price_changes(self):
        # The triggers, the two signals, the defeater and the skip list are the
        # same on both machines — only the price and the gate's heading move. A
        # keyless variant that also dropped the bound would widen the gate
        # exactly where each search is cheapest.
        def strip(text, state):
            for moving in (mcp.search_cost(state), "WORTH THE SECONDS",
                           "WORTH A SEARCH"):
                text = text.replace(moving, "")
            return text
        assert (strip(mcp.instructions(ai_available=True), True)
                == strip(mcp.instructions(ai_available=False), False))
        with_ai, keyless = _descriptions(True), _descriptions(False)
        assert (strip(with_ai.pop("boost_search"), True)
                == strip(keyless.pop("boost_search"), False))
        assert with_ai == keyless

    def test_the_keyless_price_quotes_no_figure(self):
        # 0.009 s is one corpus; the rerank-off path measured 0.10 s on
        # another, and a real install is several times larger. A number here
        # would be the one claim an agent could not check.
        assert not re.search(r"\d", mcp.search_cost(False))


# The bound the read path enforces, written out as a literal so these tests
# describe the same number from the outside; `mcp.MAX_LINE_CHARS` is pinned to
# it separately.
_LIMIT = 1 << 20


class TestServeStdioWithoutAStream:
    """`boost mcp --stdio <&-` (or `>&-`) starts with that stream as None."""

    _PING = '{"jsonrpc": "2.0", "id": 1, "method": "ping"}\n'

    def test_no_stdin_is_the_end_of_input(self, monkeypatch):
        monkeypatch.setattr(sys, "stdin", None)
        out = io.StringIO()
        assert mcp.serve_stdio(_reg_with(), version="1.0", stdout=out) == 0
        assert out.getvalue() == ""

    def test_no_stdout_serves_nothing_and_reads_nothing(self, monkeypatch):
        monkeypatch.setattr(sys, "stdout", None)
        asked = io.StringIO(self._PING)
        assert mcp.serve_stdio(_reg_with(), version="1.0", stdin=asked) == 0
        assert asked.tell() == 0

    @pytest.mark.parametrize("closed", ["stdin", "stdout"])
    def test_the_command_exits_0_with_no_crash_report(
            self, sandbox, monkeypatch, closed):
        from boost_cli import cli
        from boost_cli.core import paths
        monkeypatch.setattr(sys, "stdin", io.StringIO(self._PING))
        monkeypatch.setattr(sys, closed, None)
        assert cli.main(["mcp", "--stdio"]) == 0
        assert not list(paths.logs_dir().glob("crash-*"))


class TestServeStdioReadPath:
    """Reading a client line is its own failure surface, separate from the shape.

    The shape guards in :func:`mcp.handle_request` only run on a line that
    parsed. Everything here happens before that: a line too deeply nested for
    the decoder, a line too long to hold in memory, a stdin that stopped being
    readable. Each of these took the session down at exit 70 with nothing on
    stdout, which to a host is indistinguishable from the crashes the shape
    card just closed.
    """

    def _run(self, text, registry=None):
        out = io.StringIO()
        code = mcp.serve_stdio(registry or _reg_with(), version="1.0",
                               stdin=io.StringIO(text), stdout=out)
        return code, [json.loads(x) for x in out.getvalue().splitlines()]

    def test_a_deeply_nested_line_answers_and_the_loop_survives(self):
        # Measured on this tree: `boost mcp --stdio` fed one such line exited
        # 70 with 0 bytes of stdout and a crash report, and never answered the
        # well-formed request on the next line.
        #
        # Array nesting, not object nesting: both hit the same decoder
        # cliff, and `[`/`]` costs 2 chars per level against `{"a":`/`}`'s 6,
        # so the same 1 MiB bound buys 4.5x the depth. 500_000 deep is far
        # past the cliff on both interpreters measured here — 3.13.15 fails
        # from depth 9_999, 3.14.7 from 116_161 — and, at 1_000_001 chars, is
        # still inside the bound, so it exercises the catch, not the bound.
        # A runner whose cliff sits higher than ours still lands inside it.
        deep = "[" * 500_000 + "1" + "]" * 500_000
        assert len(deep) < _LIMIT
        code, resps = self._run(
            deep + "\n" + json.dumps({"id": 99, "method": "ping"}) + "\n")
        assert code == 0
        assert len(resps) == 2
        assert resps[0]["error"]["code"] == -32700
        assert resps[0]["id"] is None
        assert resps[1] == {"jsonrpc": "2.0", "id": 99, "result": {}}

    def test_an_oversized_line_is_refused_once_and_the_loop_survives(self):
        # Valid JSON, and a request the server would otherwise answer — the
        # bound is a deliberate refusal of a message that is simply too big,
        # not a second spelling of "malformed".
        fat = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping",
                          "pad": "x" * (_LIMIT + 1000)})
        assert len(fat) > _LIMIT
        code, resps = self._run(
            fat + "\n" + json.dumps({"id": 99, "method": "ping"}) + "\n")
        assert code == 0
        assert len(resps) == 2          # answered once, not once per chunk read
        assert resps[0]["error"]["code"] == -32700
        assert resps[0]["id"] is None
        assert str(_LIMIT) in resps[0]["error"]["message"]
        assert resps[1] == {"jsonrpc": "2.0", "id": 99, "result": {}}

    def test_the_bound_caps_what_one_line_can_buffer(self):
        """The half of the fix the exception catch cannot buy.

        Catching the decode failure still lets a client hand the server an
        arbitrarily long line first; only a bounded read caps what one line
        costs in memory.
        """
        class Recorder:
            def __init__(self, text):
                self.buf = io.StringIO(text)
                self.sizes = []

            def readline(self, size=-1):
                self.sizes.append(size)
                return self.buf.readline(size)

        stdin = Recorder("x" * (5 * _LIMIT) + "\n"
                         + json.dumps({"id": 9, "method": "ping"}) + "\n")
        out = io.StringIO()
        code = mcp.serve_stdio(_reg_with(), version="1.0",
                               stdin=stdin, stdout=out)
        assert code == 0
        assert stdin.sizes                       # the loop did read
        assert all(0 < s <= _LIMIT + 1 for s in stdin.sizes), stdin.sizes
        resps = [json.loads(x) for x in out.getvalue().splitlines()]
        assert resps[-1] == {"jsonrpc": "2.0", "id": 9, "result": {}}

    def test_a_final_line_without_a_newline_is_still_answered(self):
        # A host that closes its pipe straight after writing the last request
        # leaves the final line unterminated; it is a whole message and is
        # answered as one.
        code, resps = self._run(json.dumps({"id": 1, "method": "ping"}))
        assert code == 0
        assert resps == [{"jsonrpc": "2.0", "id": 1, "result": {}}]

    def test_a_line_of_nul_bytes_is_one_parse_error(self):
        code, resps = self._run(
            "\x00" * 64 + "\n" + json.dumps({"id": 2, "method": "ping"}) + "\n")
        assert code == 0
        assert [r["id"] for r in resps] == [None, 2]
        assert resps[0]["error"]["code"] == -32700

    def test_a_stdin_that_stops_being_readable_ends_the_loop_cleanly(self):
        """A closed stdin mid-session is an ordinary end, not a crash.

        ``readline`` on a closed stream raises ``ValueError`` — not
        ``OSError`` — so it escaped the read guard into the top-level handler,
        turning "the host went away" into exit 70 and a crash report.
        """
        class ClosedAfterOne:
            def __init__(self):
                self.n = 0

            def readline(self, size=-1):
                self.n += 1
                if self.n == 1:
                    return json.dumps({"id": 1, "method": "ping"}) + "\n"
                raise ValueError("I/O operation on closed file")

        out = io.StringIO()
        code = mcp.serve_stdio(_reg_with(), version="1.0",
                               stdin=ClosedAfterOne(), stdout=out)
        assert code == 0
        assert [json.loads(x)["id"]
                for x in out.getvalue().splitlines()] == [1]


class TestReadLine:
    """`mcp.read_line` — one bounded, newline-delimited read."""

    def test_the_documented_bound_is_one_mebibyte(self):
        # ~1000x the largest message any boost tool schema can receive (a
        # search query, a skill name), and small enough that one hostile line
        # cannot be a memory cost worth worrying about.
        assert mcp.MAX_LINE_CHARS == 1 << 20

    def test_a_normal_line_comes_back_whole(self):
        assert mcp.read_line(io.StringIO("hi\nthere\n")) == ("hi\n", False)

    def test_eof_is_not_an_over_limit_line(self):
        assert mcp.read_line(io.StringIO("")) == (None, False)

    def test_a_line_exactly_at_the_limit_is_returned(self):
        assert mcp.read_line(io.StringIO("a" * 9 + "\n"),
                             limit=10) == ("a" * 9 + "\n", False)

    def test_one_character_over_the_limit_is_refused(self):
        s = io.StringIO("a" * 10 + "\nnext\n")
        assert mcp.read_line(s, limit=10) == (None, True)
        assert mcp.read_line(s, limit=10) == ("next\n", False)   # resynced

    def test_a_long_line_is_drained_so_the_next_line_is_a_message(self):
        s = io.StringIO("a" * 500 + "\nnext\n")
        assert mcp.read_line(s, limit=10) == (None, True)
        assert mcp.read_line(s, limit=10) == ("next\n", False)

    def test_a_line_that_never_ends_drains_to_eof(self):
        s = io.StringIO("a" * 500)
        assert mcp.read_line(s, limit=10) == (None, True)
        assert mcp.read_line(s, limit=10) == (None, False)

    def test_an_unreadable_stream_reads_as_end_of_input(self):
        class Bad:
            def readline(self, size=-1):
                raise ValueError("I/O operation on closed file")

        assert mcp.read_line(Bad()) == (None, False)

    def test_a_stream_that_dies_during_the_drain_still_reports_the_long_line(self):
        class DiesOnDrain:
            def __init__(self):
                self.n = 0

            def readline(self, size=-1):
                self.n += 1
                if self.n == 1:
                    return "a" * (size or 0)
                raise OSError("pipe went away")

        assert mcp.read_line(DiesOnDrain(), limit=10) == (None, True)

    def test_ctrl_c_during_the_drain_still_ends_the_session(self):
        # Ctrl-C ends the session on every other read path. Catching it here
        # too would answer -32700 and keep serving, so the same key would
        # mean two different things depending on how long the client's line
        # happened to be.
        class InterruptedOnDrain:
            def __init__(self):
                self.n = 0

            def readline(self, size=-1):
                self.n += 1
                if self.n == 1:
                    return "a" * (size or 0)
                raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            mcp.read_line(InterruptedOnDrain(), limit=10)

    def test_bytes_that_are_not_utf8_end_the_session_cleanly(self):
        # The documented `ValueError` arm covers `UnicodeDecodeError` by
        # subclass; a text stream's decoder state after that failure is not
        # defined, so the session ends rather than resyncing.
        class NotUtf8:
            def readline(self, size=-1):
                raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

        assert mcp.read_line(NotUtf8()) == (None, False)


class TestSearchAndListOnACorruptConfig:
    """boost_search and boost_list read a corrupt config.json as "nothing is
    tapped" and told the agent to run `boost tap --defaults` — a write that
    moves the user's file aside and leaves a tap list holding only the
    defaults. They now say what boost_doctor says, in its words."""

    ERR = "/x/config.json: invalid JSON"
    SENTENCE = ("/x/config.json: invalid JSON — boost is running on defaults, "
                "so the user's taps are not listed; ask the user to repair the "
                "file or re-add their taps (run `boost doctor` for details)")

    def test_config_problem_is_the_doctor_sentence(self):
        assert mcp.config_problem(self.ERR) == self.SENTENCE

    def test_no_results_names_the_file_not_the_setup_command(self):
        assert mcp.no_results("widgets", tapped=0, config_error=self.ERR) == (
            "nothing was searched: " + self.SENTENCE + ".")

    def test_it_outranks_every_other_branch(self):
        for kw in ({"tapped": 3}, {"tapped": 3, "dropped": ["R"]},
                   {"tapped": 3, "ignored": True}):
            assert mcp.no_results("R", config_error=self.ERR, **kw) == (
                "nothing was searched: " + self.SENTENCE + ".")

    def test_no_error_keeps_the_old_replies(self):
        assert mcp.no_results("widgets", tapped=4, config_error=None) == \
            MISS % "'widgets'"
        assert "boost tap --defaults" in mcp.no_results(
            "widgets", tapped=0, config_error="")

    def test_coverage_line_names_the_file(self):
        line = mcp.coverage_line({"skill": {"a": {}}}, tapped=0,
                                 config_error=self.ERR)
        assert line == ("1 skill · 0 rules · 0 workflows installed here. "
                        + self.SENTENCE + ".")

    def test_coverage_line_without_an_error_is_unchanged(self):
        assert "boost tap --defaults" in mcp.coverage_line(
            {"skill": {}}, tapped=0, config_error=None)

    def test_the_tools_carry_it_end_to_end(self, sandbox):
        from boost_cli.commands import configuration
        from boost_cli.core import paths
        paths.ensure_dirs()
        paths.config_path().write_text("{not json", encoding="utf-8")
        for text, is_error in (configuration._tool_search({"query": "testing"}),
                               configuration._tool_list({})):
            assert is_error is False
            assert "invalid JSON" in text and "config.json" in text
            assert "repair the file or re-add their taps" in text
            assert "boost tap --defaults" not in text


class TestBlankNameIsRefused:
    """boost_info and boost_install treated a missing name as a lookup for
    '' — install even offered three "closest matches". Every tool whose
    schema requires a name now refuses a blank one the way boost_read did."""

    def test_the_sentence(self):
        assert mcp.needs_name("boost_info") == (
            "boost_info needs a name — pass one as boost_search returned it")

    @pytest.mark.parametrize("tool", ["boost_info", "boost_install",
                                      "boost_read"])
    @pytest.mark.parametrize("args", [{}, {"name": "   "}, {"name": ""}])
    def test_each_tool_refuses_it(self, sandbox, tool, args):
        from boost_cli.commands import configuration
        handler = getattr(configuration, "_tool_" + tool.removeprefix("boost_"))
        assert handler(args) == (mcp.needs_name(tool), True)
