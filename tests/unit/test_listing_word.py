# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`integrity.listing_word` — `list`/`ls`/`status` typed where a name goes.

`tag`, `quarantine`, `pin` and `focus` take an item name where eight sibling
commands take an action word, so `boost tag list` answered "list is not
installed". The word means "show me" only while nothing installed is called
that, in either lock and of any kind.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from boost_cli.core import integrity, lockfile, projectlock


class TestListingWord:
    @pytest.mark.parametrize("word", ["list", "ls", "status"])
    def test_each_word_reads_as_a_listing_when_nothing_has_its_name(
            self, sandbox, word):
        assert integrity.listing_word(word) is True

    @pytest.mark.parametrize("name", ["brainstorming", "List", "lists", "",
                                      None])
    def test_any_other_name_is_a_name(self, sandbox, name):
        assert integrity.listing_word(name) is False

    def test_an_installed_skill_called_list_keeps_its_name(self, sandbox):
        lockfile.set_skill("list", {"tap": "t", "version": "1.0.0"})
        assert integrity.listing_word("list") is False
        # Only the installed word is taken; the others still mean "show me".
        assert integrity.listing_word("ls") is True

    def test_a_rule_or_workflow_called_status_keeps_its_name(self, sandbox):
        lockfile.set_rule("status", {"kind": "rule", "tap": "t"})
        lockfile.set_workflow("ls", {"kind": "workflow", "tap": "t"})
        assert integrity.listing_word("status") is False
        assert integrity.listing_word("ls") is False
        assert integrity.listing_word("list") is True

    def test_a_project_skill_called_list_keeps_its_name(self, sandbox):
        projectlock.set_skill(Path.cwd(), "list", {"tap": "t"})
        assert integrity.listing_word("list") is False

    def test_the_words_are_the_three_documented(self):
        assert sorted(integrity.LISTING_WORDS) == ["list", "ls", "status"]
