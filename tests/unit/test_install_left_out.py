# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: what an install left out, worded once for every front end.

`boost install` named each thing an install wrote without -- a conversion
that could not carry everything over, a link the copy left out, a submodule
that installed empty, a workflow file an agent was not given, a Claude Code
link a plugin made redundant -- while `boost_install` said "installed" over
the same result and nothing else. The words now come from core
(:func:`store.left_out_lines` and its parts), so both surfaces say the same
thing. The strings are asserted verbatim: they are the CLI's, and the CLI's
output must not move by a byte.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from boost_cli.core import mcp, paths, store
from boost_cli.core.store import InstallResult
from boost_cli.errors import BoostError


def _res(**kw) -> InstallResult:
    return InstallResult(name=kw.pop("name", "demo"), dest=Path("/x/demo"),
                         **kw)


class TestSubmoduleLines:
    def test_each_submodule_is_named_with_the_item(self):
        res = _res(submodules=["vendor", "lib/dep"])
        assert store.submodule_lines(res) == [
            "demo: vendor is a git submodule, which boost does not fetch, "
            "so it is empty",
            "demo: lib/dep is a git submodule, which boost does not fetch, "
            "so it is empty"]

    def test_none_says_nothing(self):
        assert store.submodule_lines(_res()) == []

    def test_a_result_without_the_field_says_nothing(self):
        # The browse TUI hands its own install callable's result through.
        assert store.submodule_lines(SimpleNamespace(name="demo")) == []


class TestOmissionLines:
    def test_render_notes_links_then_submodules_in_that_order(self):
        res = _res(render_notes=["gemini: lost a brace"],
                   skipped_links=["out.md → /etc/hosts leads outside the tap"],
                   submodules=["vendor"])
        assert store.omission_lines(res) == [
            "demo: gemini: lost a brace",
            "demo: not copied — the link out.md → /etc/hosts leads outside "
            "the tap",
            "demo: vendor is a git submodule, which boost does not fetch, "
            "so it is empty"]

    def test_tap_text_is_made_plain(self):
        # A note can quote the tap's file, and a link name is the tap's: an
        # escape byte in either must not reach a terminal.
        res = _res(render_notes=["claude-code: tools \x1b[31mred"],
                   skipped_links=["a\x1b]0;x\x07 → /etc leads outside the tap"])
        assert store.omission_lines(res) == [
            "demo: claude-code: tools [31mred",
            "demo: not copied — the link a]0;x → /etc leads outside the tap"]

    def test_each_kind_alone(self):
        assert store.omission_lines(_res(render_notes=["n"])) == ["demo: n"]
        assert store.omission_lines(_res(skipped_links=["l"])) == [
            "demo: not copied — the link l"]
        assert store.omission_lines(_res(submodules=["s"])) == [
            "demo: s is a git submodule, which boost does not fetch, so it "
            "is empty"]

    def test_nothing_left_out_says_nothing(self):
        assert store.omission_lines(_res()) == []
        assert store.omission_lines(SimpleNamespace(name="demo")) == []


class TestWithheldLines:
    def test_a_users_own_file_is_left_alone_and_named(self, sandbox):
        path = paths.home() / ".claude" / "commands" / "owned.md"
        res = _res(name="owned", kind="workflow", foreign=[str(path)])
        assert store.withheld_lines(res) == [
            "not written: ~/.claude/commands/owned.md exists and is not "
            "managed by boost — left alone; move it aside, then `boost sync` "
            "writes it"]

    def test_a_declined_agent_is_sent_to_the_tap(self):
        res = _res(name="agent-x", kind="workflow",
                   declined=[("gemini", "grants `x`, which Gemini lacks"),
                             ("qwen", "has no \x1b[0mname")])
        assert store.withheld_lines(res) == [
            "not written for gemini: agent-x grants `x`, which Gemini lacks "
            "— fix it in the tap, then `boost reinstall agent-x`",
            "not written for qwen: agent-x has no [0mname — fix it in the "
            "tap, then `boost reinstall agent-x`"]

    def test_foreign_before_declined(self, sandbox):
        path = paths.home() / "f.md"
        res = _res(foreign=[str(path)], declined=[("gemini", "why")])
        lines = store.withheld_lines(res)
        assert [ln.split(":")[0] for ln in lines] == [
            "not written", "not written for gemini"]

    def test_nothing_withheld_says_nothing(self):
        assert store.withheld_lines(_res()) == []
        assert store.withheld_lines(SimpleNamespace(name="demo")) == []


class TestCoveredLines:
    def test_each_plugin_once_in_first_seen_order(self):
        res = _res(covered=["b@m", "a@m", "b@m"])
        assert store.covered_lines(res) == [
            "not linked into Claude Code: plugin b@m already loads the same "
            "files",
            "not linked into Claude Code: plugin a@m already loads the same "
            "files"]

    def test_nothing_covered_says_nothing(self):
        assert store.covered_lines(_res()) == []
        assert store.covered_lines(SimpleNamespace(name="demo")) == []


class TestLeftOutLines:
    def test_every_part_in_the_order_boost_install_says_them(self, sandbox):
        res = _res(render_notes=["r"], skipped_links=["l"], submodules=["s"],
                   foreign=[str(paths.home() / "f.md")],
                   declined=[("gemini", "why")], covered=["p@m"])
        assert store.left_out_lines(res) == [
            *store.omission_lines(res), *store.withheld_lines(res),
            *store.covered_lines(res)]
        assert len(store.left_out_lines(res)) == 6
        assert store.left_out_lines(res)[0] == "demo: r"
        assert store.left_out_lines(res)[-1].startswith(
            "not linked into Claude Code: plugin p@m")

    def test_a_clean_install_says_nothing(self):
        assert store.left_out_lines(_res()) == []


class TestErrorText:
    """How a refused tool call reads: one formatter for the server's own
    reply and for a tool that has more to say before the error."""

    def test_message_and_hint_on_separate_lines(self):
        err = BoostError("nope", hint="try that")
        assert mcp.error_text(err) == "Error: nope\nhint: try that"

    def test_no_hint_no_hint_line(self):
        assert mcp.error_text(BoostError("bare")) == "Error: bare"

    def test_the_server_reply_is_the_same_text(self):
        def refuse(args):
            raise BoostError("refused", hint="do this")
        reg = mcp.Registry()
        reg.register("t", "refuses", {"type": "object", "properties": {}},
                     refuse)
        resp = mcp.handle_request(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "t", "arguments": {}}},
            version="t", registry=reg)
        assert resp is not None
        assert resp["result"]["content"][0]["text"] == mcp.error_text(
            BoostError("refused", hint="do this"))
        assert resp["result"]["isError"] is True
