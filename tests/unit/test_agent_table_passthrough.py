# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: the write-set helpers answer from an agent table they are handed.

`boost list` asked :func:`agents.known_agents` once per agent per row: with 92
installed skills that was 469 reads of the agent table, 6,572 ``Path.resolve``
calls and 59,611 ``lstat`` calls, for one table that cannot change mid-command.
Each helper on that chain now takes ``known=`` -- a table the command read once
-- and still reads a fresh one when given none, because ``boost mcp`` is
long-lived and an agent dir can appear between two calls.

The table here contradicts the sandbox config (none of its agents exist there)
and ``known_agents`` raises, so an answer that fell back to a fresh read fails
instead of passing by coincidence.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from boost_cli.commands import info
from boost_cli.core import agents, integrity

BASE = "/some/repo"


def _row(name: str, **flags) -> dict:
    return {"dir": Path("/t") / name / "skills", "enabled": True,
            "links_skills": True, "store_alias": False, "project_scope": True,
            "skills_only": False, "workflows": True, "dedupes_by_path": False,
            **flags}


TABLE = {
    "linker": _row("linker"),
    "reader": _row("reader", links_skills=False),
    "off": _row("off", enabled=False),
    "skillsonly": _row("skillsonly", skills_only=True),
    "nocmd": _row("nocmd", workflows=False),
    "useronly": _row("useronly", project_scope=False),
}


def _dirs(*names: str) -> dict[str, Path]:
    return {n: TABLE[n]["dir"] for n in names}


@pytest.fixture()
def no_fresh_read(sandbox, monkeypatch):
    """Fail any read of the live agent table."""
    def refuse():
        raise AssertionError("known_agents() read although a table was passed")
    monkeypatch.setattr(agents, "known_agents", refuse)


class TestWriteSets:
    def test_enabled(self, no_fresh_read):
        assert agents.enabled_agents(known=TABLE) == _dirs(
            "linker", "reader", "skillsonly", "nocmd", "useronly")

    def test_linking(self, no_fresh_read):
        assert agents.linking_agents(known=TABLE) == _dirs(
            "linker", "skillsonly", "nocmd", "useronly")

    def test_project(self, no_fresh_read):
        assert agents.project_agents(known=TABLE) == _dirs(
            "linker", "reader", "skillsonly", "nocmd")

    def test_native_store(self, no_fresh_read):
        assert agents.native_store_agents(known=TABLE) == _dirs("reader")

    def test_for_scope(self, no_fresh_read):
        assert agents.agents_for_scope(None, known=TABLE) == \
            agents.enabled_agents(known=TABLE)
        assert agents.agents_for_scope(BASE, known=TABLE) == \
            agents.project_agents(known=TABLE)

    def test_materializing(self, no_fresh_read):
        assert agents.materializing_agents(known=TABLE) == _dirs(
            "linker", "reader", "nocmd", "useronly")
        assert agents.materializing_agents(BASE, known=TABLE) == _dirs(
            "linker", "reader", "nocmd")

    def test_workflow(self, no_fresh_read):
        assert agents.workflow_agents(known=TABLE) == _dirs(
            "linker", "reader", "useronly")
        assert agents.workflow_agents(BASE, known=TABLE) == _dirs(
            "linker", "reader")

    def test_an_empty_table_is_a_table(self, no_fresh_read):
        # `{}` is falsy; a truthiness test would read a fresh one instead.
        for helper in (agents.enabled_agents, agents.linking_agents,
                       agents.project_agents, agents.native_store_agents,
                       agents.materializing_agents, agents.workflow_agents):
            assert helper(known={}) == {}

    def test_no_table_reads_a_fresh_one(self, sandbox):
        known = agents.known_agents()
        assert agents.linking_agents() == agents.linking_agents(known=known)
        assert agents.workflow_agents(BASE) == \
            agents.workflow_agents(BASE, known=known)
        assert agents.native_store_agents() == \
            agents.native_store_agents(known=known)


class TestMaterializationIsWritten:
    @pytest.mark.parametrize("kind, base, agent, written", [
        ("skill", None, "linker", True),
        ("skill", None, "reader", False),       # reads the store, no link
        ("skill", None, "off", False),
        ("skill", BASE, "reader", True),        # a project copy, not a link
        ("skill", BASE, "useronly", False),
        ("workflow", None, "nocmd", False),
        ("workflow", None, "linker", True),
        ("workflow", BASE, "useronly", False),
        ("rule", None, "skillsonly", False),
        ("rule", None, "nocmd", True),
        ("rule", BASE, "useronly", False),
        ("rule", None, None, True),             # a row from before `agent`
    ])
    def test_answers_from_the_table(self, no_fresh_read, kind, base, agent,
                                    written):
        assert agents.materialization_is_written(
            kind, base, agent, known=TABLE) is written


class TestIntegrityReaders:
    def test_written_agent_names_for_a_skill(self, no_fresh_read):
        entry = {"kind": "skill", "agents": ["off", "reader", "linker"]}
        assert integrity.written_agent_names("skill", entry,
                                             known=TABLE) == ["linker"]

    @pytest.mark.parametrize("kind, named", [
        ("rule", ["linker", "nocmd"]),
        ("workflow", ["linker"]),
    ])
    def test_written_agent_names_for_a_materialized_kind(self, no_fresh_read,
                                                         kind, named):
        entry = {"kind": kind, "materializations": [
            {"agent": "linker"}, {"agent": "skillsonly"}, {"agent": "nocmd"}]}
        assert integrity.written_agent_names(kind, entry, known=TABLE) == named

    def test_store_reader_names(self, no_fresh_read):
        entry = {"kind": "skill", "agents": ["linker"]}
        assert integrity.store_reader_names("skill", entry,
                                            known=TABLE) == ["reader"]

    def test_the_list_cell(self, no_fresh_read):
        entry = {"kind": "skill", "agents": ["linker", "off"]}
        assert info._materialized_agents("skill", entry,
                                         known=TABLE) == "linker +reader"
