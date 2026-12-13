# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""One command adds a requirement to the environment *this* boost runs in.

`boost run` imports the OpenAI Agents SDK in boost's own interpreter, and its
hint said `pip install "openai-agents[litellm]"` — which, under the pipx
install the README leads with, lands the SDK in some other Python while boost
run goes on failing. `dense.install_extra` had already learned this for the
`[rag]` extra; :func:`selfupdate.add_package_command` is that switch with the
requirement as an argument, so both answers come from one place.

The uv tool rows were measured with uv 0.13.15 on hand-built wheels: an
existing tool reinstalled as `uv tool install --with X "pkg[rag]"` keeps the
extra and adds X, while `uv tool install --with X pkg` removes the extra's
dependencies. So the requirement uv recorded is replayed, not the bare name.
"""
from __future__ import annotations

import shlex
import sys
from pathlib import Path

import pytest

from boost_cli.core import dense, selfupdate

DIST = selfupdate.DIST
SDK = "openai-agents[litellm]"
PY = "/opt/py/bin/python3"


@pytest.fixture()
def installed_with(monkeypatch):
    """Answer `selfupdate.detect` as though boost came from `method`."""
    monkeypatch.setattr(selfupdate.sys, "executable", PY)

    def use(method: str) -> None:
        monkeypatch.setattr(selfupdate, "detect", lambda *a, **k: method)
    return use


def _receipt(prefix: Path, body: str) -> Path:
    (prefix / "uv-receipt.toml").write_text(body, encoding="utf-8")
    return prefix


class TestAnotherPackage:
    def test_pipx_injects_it_into_boosts_venv(self, installed_with):
        installed_with(selfupdate.PIPX)
        assert selfupdate.add_package_command(SDK) == (
            'pipx inject boost-skill-cli "openai-agents[litellm]"')

    def test_uv_tool_adds_it_with_with_and_keeps_the_recorded_extra(
            self, installed_with, tmp_path):
        installed_with(selfupdate.UV_TOOL)
        _receipt(tmp_path, '[tool]\nrequirements = [{ name = "%s", extras = '
                           '["rag"], specifier = ">=1.2" }]\n' % DIST)
        cmd = selfupdate.add_package_command(SDK, prefix=tmp_path)
        assert cmd == ('uv tool install --with "openai-agents[litellm]" '
                       '"boost-skill-cli[rag]>=1.2"')
        # `>=` is a redirect and `[` a glob: both stay inside one word.
        assert shlex.split(cmd) == ["uv", "tool", "install", "--with", SDK,
                                    DIST + "[rag]>=1.2"]

    def test_uv_tool_reads_this_interpreters_receipt_by_default(
            self, installed_with, tmp_path, monkeypatch):
        installed_with(selfupdate.UV_TOOL)
        _receipt(tmp_path, '[tool]\nrequirements = [{ name = "%s", extras = '
                           '["rag"] }]\n' % DIST)
        monkeypatch.setattr(selfupdate.sys, "prefix", str(tmp_path))
        assert selfupdate.add_package_command(SDK) == (
            'uv tool install --with "openai-agents[litellm]" '
            '"boost-skill-cli[rag]"')

    def test_uv_tool_without_a_replayable_receipt_names_boost(
            self, installed_with, tmp_path):
        installed_with(selfupdate.UV_TOOL)
        assert selfupdate.add_package_command(SDK, prefix=tmp_path) == (
            'uv tool install --with "openai-agents[litellm]" "boost-skill-cli"')

    def test_pip_uses_this_interpreters_pip(self, installed_with):
        # Never a bare `pip`: the one on PATH can belong to another Python.
        installed_with(selfupdate.PIP)
        assert selfupdate.add_package_command(SDK) == (
            '/opt/py/bin/python3 -m pip install "openai-agents[litellm]"')

    def test_uv_pip_targets_this_interpreter(self, installed_with):
        installed_with(selfupdate.UV_PIP)
        assert selfupdate.add_package_command(SDK) == (
            'uv pip install --python /opt/py/bin/python3 '
            '"openai-agents[litellm]"')

    def test_a_checkout_installs_it_into_its_own_venv(self, installed_with,
                                                      monkeypatch):
        # Not editable: the requirement is not the checkout.
        monkeypatch.setattr(selfupdate.paths, "repo_root",
                            lambda: Path("/src/boost"))
        installed_with(selfupdate.GIT)
        assert selfupdate.add_package_command(SDK) == (
            '/opt/py/bin/python3 -m pip install "openai-agents[litellm]"')

    def test_an_unrecorded_install_gets_plain_pip(self, installed_with):
        installed_with(selfupdate.UNKNOWN)
        assert selfupdate.add_package_command(SDK) == (
            'pip install "openai-agents[litellm]"')

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell quoting")
    def test_an_awkward_interpreter_path_is_one_word(self, installed_with,
                                                     monkeypatch):
        python = "/x/o'brien/my venv/bin/python"
        monkeypatch.setattr(selfupdate.sys, "executable", python)
        installed_with(selfupdate.PIP)
        assert shlex.split(selfupdate.add_package_command(SDK)) == [
            python, "-m", "pip", "install", SDK]
        installed_with(selfupdate.UV_PIP)
        assert shlex.split(selfupdate.add_package_command(SDK)) == [
            "uv", "pip", "install", "--python", python, SDK]

    def test_a_named_method_is_not_detected(self, monkeypatch):
        # `boost run --help` names the pipx line; asking how this boost was
        # installed would make the generated command reference differ by
        # machine.
        def boom(*a, **k):
            raise AssertionError("detect() must not run")
        monkeypatch.setattr(selfupdate, "detect", boom)
        assert selfupdate.add_package_command(SDK, selfupdate.PIPX) == (
            'pipx inject boost-skill-cli "openai-agents[litellm]"')

    def test_a_name_that_only_starts_like_boost_is_another_package(
            self, installed_with, tmp_path):
        installed_with(selfupdate.UV_TOOL)
        spec = DIST + "-extras[x]"
        assert selfupdate.add_package_command(spec, prefix=tmp_path) == (
            'uv tool install --with "%s" "boost-skill-cli"' % spec)


class TestBoostsOwnExtra:
    """`[rag]` goes through the same switch, and its commands did not move."""

    @pytest.mark.parametrize("method, want", [
        (selfupdate.PIPX, 'pipx inject boost-skill-cli "boost-skill-cli[rag]"'),
        (selfupdate.UV_TOOL, 'uv tool install "boost-skill-cli[rag]"'),
        (selfupdate.PIP,
         '/opt/py/bin/python3 -m pip install "boost-skill-cli[rag]"'),
        (selfupdate.UV_PIP,
         'uv pip install --python /opt/py/bin/python3 "boost-skill-cli[rag]"'),
        (selfupdate.UNKNOWN, 'pip install "boost-skill-cli[rag]"'),
    ])
    def test_the_extra_reads_as_it_did(self, installed_with, method, want):
        installed_with(method)
        assert selfupdate.add_package_command(dense.EXTRA_SPEC) == want
        assert dense.install_extra() == want

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell quoting")
    def test_a_checkout_installs_its_own_extra_editable(self, installed_with,
                                                        monkeypatch):
        monkeypatch.setattr(selfupdate.paths, "repo_root",
                            lambda: Path("/src/$HOME/boost"))
        installed_with(selfupdate.GIT)
        want = "/opt/py/bin/python3 -m pip install -e '/src/$HOME/boost[rag]'"
        assert selfupdate.add_package_command(dense.EXTRA_SPEC) == want
        assert dense.install_extra() == want

    def test_a_checkout_on_windows_double_quotes_the_target(
            self, installed_with, monkeypatch):
        monkeypatch.setattr(selfupdate.sys, "platform", "win32")
        monkeypatch.setattr(selfupdate.paths, "repo_root",
                            lambda: Path("/src/boost"))
        installed_with(selfupdate.GIT)
        assert selfupdate.add_package_command(dense.EXTRA_SPEC) == (
            '/opt/py/bin/python3 -m pip install -e "%s[rag]"'
            % Path("/src/boost"))

    def test_uv_tool_reinstalls_with_the_extra_whatever_the_receipt(
            self, installed_with, tmp_path):
        # Unchanged on purpose: the extra *is* boost's requirement, so there
        # is nothing to replay.
        installed_with(selfupdate.UV_TOOL)
        _receipt(tmp_path, '[tool]\nrequirements = [{ name = "%s", '
                           'specifier = "==1.0" }]\n' % DIST)
        assert selfupdate.add_package_command(
            dense.EXTRA_SPEC, prefix=tmp_path) == (
            'uv tool install "boost-skill-cli[rag]"')
