# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""``mcp_protocol``: which MCP eras `boost mcp --stdio` speaks.

``legacy`` (the default) is the server as it has always been. ``dual`` also
answers the 2026-07-28 revision (``server/discover``, per-request ``_meta``).
Every merge cuts a release, so the flag — not a branch — is how the modern
protocol ships dark, and turning it back off is the rollback.

The flag is read like ``logging.format``: ``BOOST_MCP_PROTOCOL`` first, then
the config key, then the default. A value neither knows is not an error at
read time — the reader is a server a host launched, and a server that dies on
a hand-edited config is no MCP at all — so it falls back to ``legacy``,
which is the answer that changes nothing on the wire.
"""
from __future__ import annotations

import json
import os
import sys

import pytest

from boost_cli.core import config, mcpera, paths, typedvalue


class TestTheConfigKey:

    def test_the_default_is_legacy(self, sandbox):
        assert config.DEFAULTS["mcp_protocol"] == "legacy"
        assert config.get("mcp_protocol") == "legacy"

    @pytest.mark.parametrize(("raw", "stored"), [
        ("dual", "dual"), ("DUAL", "dual"), (" Legacy ", "legacy")])
    def test_set_takes_a_mode_in_canonical_case(self, sandbox, raw, stored):
        config.set_value("mcp_protocol", raw)
        assert config.get("mcp_protocol") == stored

    @pytest.mark.parametrize("raw", ["modern", "on", "true", "2026-07-28"])
    def test_set_refuses_anything_else(self, sandbox, raw):
        with pytest.raises(typedvalue.ValueTypeError) as exc:
            config.set_value("mcp_protocol", raw)
        assert exc.value.expected == "one of legacy, dual"
        assert config.get("mcp_protocol") == "legacy"   # nothing written

    def test_placeholder_names_both_modes(self):
        assert config.placeholder("mcp_protocol") == "legacy|dual"

    def test_the_modes_are_the_ones_the_server_reads(self):
        assert mcpera.CONFIG_KEY == "mcp_protocol"
        assert mcpera.MODES == ("legacy", "dual")
        assert (mcpera.LEGACY, mcpera.DUAL) == mcpera.MODES

    def test_cli_set_get_and_list(self, boost):
        boost("config", "set", "mcp_protocol", "dual")
        assert boost("config", "get", "mcp_protocol").out.strip() == "dual"
        listed = json.loads(boost("config", "list", "--json").out)
        assert listed["mcp_protocol"] == "dual"

    def test_cli_list_shows_the_default(self, boost):
        listed = json.loads(boost("config", "list", "--json").out)
        assert listed["mcp_protocol"] == "legacy"

    def test_cli_names_the_choices(self, boost):
        r = boost("config", "set", "mcp_protocol", "modern", expect=1)
        assert "mcp_protocol expects one of legacy, dual" in r.err
        assert ('got "modern" — try `boost config set mcp_protocol '
                '<legacy|dual>`') in r.err

    def test_cli_set_is_not_called_an_unknown_key(self, boost):
        r = boost("config", "set", "mcp_protocol", "dual")
        assert "not a key boost reads" not in r.err


class TestWhichModeTheServerRuns:

    def test_default(self, sandbox):
        assert mcpera.mode() == "legacy"

    def test_config(self, sandbox):
        config.set_value("mcp_protocol", "dual")
        assert mcpera.mode() == "dual"

    @pytest.mark.parametrize(("env", "want"), [
        ("dual", "dual"), (" DUAL ", "dual"), ("legacy", "legacy")])
    def test_the_environment_wins_over_config(self, sandbox, monkeypatch,
                                              env, want):
        config.set_value("mcp_protocol",
                         "legacy" if want == "dual" else "dual")
        monkeypatch.setenv(mcpera.ENV, env)
        assert mcpera.mode() == want

    def test_the_variable_is_named_for_the_key(self):
        assert mcpera.ENV == "BOOST_MCP_PROTOCOL"

    @pytest.mark.parametrize("env", ["", "  ", "modern", "1"])
    def test_an_unknown_environment_value_defers_to_config(
            self, sandbox, monkeypatch, env):
        config.set_value("mcp_protocol", "dual")
        monkeypatch.setenv(mcpera.ENV, env)
        assert mcpera.mode() == "dual"

    @pytest.mark.parametrize("stored", ["modern", 1, True, None, ["dual"]])
    def test_a_hand_edited_value_reads_as_legacy(self, sandbox, stored):
        # Written around `config set`, which would have refused it.
        config.mutate(lambda cfg: cfg.__setitem__("mcp_protocol", stored))
        assert mcpera.mode() == "legacy"

    def test_a_hand_edited_value_in_canonical_spelling_is_read(self, sandbox):
        config.mutate(lambda cfg: cfg.__setitem__("mcp_protocol", " Dual"))
        assert mcpera.mode() == "dual"

    def test_a_value_it_cannot_read_is_logged(self, sandbox, monkeypatch,
                                              caplog):
        monkeypatch.setenv(mcpera.ENV, "modern")
        config.mutate(lambda cfg: cfg.__setitem__("mcp_protocol", "dual"))
        with caplog.at_level("WARNING", logger="boost"):
            assert mcpera.mode() == "dual"
        assert [r.getMessage() for r in caplog.records] == [
            "mcp: ignoring BOOST_MCP_PROTOCOL='modern' — expected one of "
            "legacy, dual"]

    @pytest.mark.parametrize(("stored", "shown"), [
        ("modern", "'modern'"), (7, "int"), (None, "NoneType")])
    def test_a_config_value_it_cannot_read_is_logged(self, sandbox, caplog,
                                                     stored, shown):
        config.mutate(lambda cfg: cfg.__setitem__("mcp_protocol", stored))
        with caplog.at_level("WARNING", logger="boost"):
            assert mcpera.mode() == "legacy"
        assert [r.getMessage() for r in caplog.records] == [
            "mcp: ignoring mcp_protocol %s — expected one of legacy, dual"
            % shown]

    def test_a_corrupt_config_file_reads_as_legacy(self, sandbox, capsys):
        # The server reads config before its first message now, so a broken
        # file must cost it nothing: config already reads one as empty (and
        # says so on stderr, as it did before this key existed).
        paths.ensure_dirs()
        paths.config_path().write_text('{bad', encoding="utf-8")
        assert mcpera.mode() == "legacy"
        assert capsys.readouterr().out == ""

    @pytest.mark.skipif(
        sys.platform == "win32"
        or (hasattr(os, "geteuid") and os.geteuid() == 0),
        reason="chmod 000 does not stop root, and Windows ignores the mode")
    def test_an_unreadable_config_file_reads_as_legacy(self, sandbox, capsys):
        paths.ensure_dirs()
        cfg = paths.config_path()
        cfg.write_text('{"mcp_protocol": "dual"}', encoding="utf-8")
        cfg.chmod(0)
        try:
            assert mcpera.mode() == "legacy"
        finally:
            cfg.chmod(0o600)
        assert capsys.readouterr().out == ""

    def test_a_readable_value_logs_nothing(self, sandbox, monkeypatch,
                                           caplog):
        monkeypatch.setenv(mcpera.ENV, "dual")
        with caplog.at_level("WARNING", logger="boost"):
            mcpera.mode()
        assert caplog.text == ""


class TestParseMode:

    @pytest.mark.parametrize(("value", "want"), [
        ("legacy", "legacy"), ("dual", "dual"), ("DuAl", "dual"),
        ("\tlegacy\n", "legacy"), ("", None), ("du al", None),
        ("dualx", None), (None, None), (0, None), (b"dual", None)])
    def test_canonical_or_none(self, value, want):
        assert mcpera.parse_mode(value) == want
