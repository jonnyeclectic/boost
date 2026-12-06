# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Functional: `tag list`, `quarantine list`, `focus list` and `pin list`.

Eight commands (`config`, `policy`, `profile`, `cohort`, `replay`, `trust`,
`hooks`, `snapshot`) take `list` as an action. These four took it as an item
name and answered "list is not installed — see what is with `boost list`",
which sent the user to installed skills rather than to the listing they had
asked for. The word now runs the command's own listing (`tag --list`,
`quarantine --list`, `focus --status`); `pin` has none, so it says where pins
are shown. An item really installed under that name keeps the old meaning.
"""
from __future__ import annotations

import json

import pytest

from boost_cli.core import lockfile


def _flat(text: str) -> str:
    return " ".join(text.split())


def _drop_since(doc: dict) -> dict:
    # `since` is "3s ago" rendered at call time; two runs a second apart
    # differ there and nowhere else.
    return {"quarantined": [{k: v for k, v in row.items() if k != "since"}
                            for row in doc["quarantined"]]}


class TestTag:
    @pytest.mark.parametrize("word", ["list", "ls"])
    def test_the_word_is_tag_list(self, boost, installed, word):
        boost("tag", "brainstorming", "+alpha")
        want = boost("tag", "--list")
        got = boost("tag", word)
        assert got.out == want.out
        assert "#alpha" in got.out and "brainstorming" in got.out
        assert "not installed" not in got.err

    def test_the_word_with_json_is_tag_list_json(self, boost, installed):
        boost("tag", "brainstorming", "+alpha")
        r = boost("tag", "list", "--json")
        assert json.loads(r.out) == {"alpha": ["brainstorming"]}

    def test_with_no_tags_it_is_the_empty_listing(self, boost, sandbox):
        r = boost("tag", "list")
        assert "no tags yet" in r.out

    def test_with_tag_mods_it_is_still_a_name(self, boost, sandbox):
        # `tag list +x` asks to tag something called list.
        r = boost("tag", "list", "+x", expect=1)
        assert "list is not installed" in r.err
        assert "see what is with `boost list`" in r.err

    def test_an_installed_skill_called_list_is_shown_not_listed(
            self, boost, sandbox):
        lockfile.set_skill("list", {"tap": "t", "version": "1.0.0",
                                    "tags": ["mine"]})
        r = boost("tag", "list")
        assert "list  #mine" in r.out
        assert "TAG" not in r.out

    def test_another_unknown_name_keeps_its_hint(self, boost, sandbox):
        r = boost("tag", "nope", expect=1)
        assert "nope is not installed" in r.err
        assert "see what is with `boost list`" in r.err


class TestQuarantine:
    def test_the_word_is_quarantine_list(self, boost, installed):
        boost("quarantine", "brainstorming")
        want = boost("quarantine", "--list", "--json")
        got = boost("quarantine", "list", "--json")
        assert _drop_since(json.loads(got.out)) == _drop_since(json.loads(want.out))
        assert [i["name"] for i in json.loads(got.out)["quarantined"]] == [
            "brainstorming"]
        r = boost("quarantine", "ls")
        assert "brainstorming" in r.out and "NAME" in r.out

    def test_with_nothing_quarantined_it_is_the_empty_listing(self, boost,
                                                              sandbox):
        r = boost("quarantine", "list")
        assert "nothing in quarantine" in r.out
        r = boost("quarantine", "list", "--json")
        assert json.loads(r.out) == {"quarantined": []}

    def test_json_without_a_listing_is_still_refused(self, boost, sandbox):
        r = boost("quarantine", "brainstorming", "--json", expect=2)
        assert "--json is only supported with --list" in r.err

    def test_an_installed_skill_called_list_is_quarantined(self, boost,
                                                           sandbox):
        lockfile.set_skill("list", {"tap": "t", "version": "1.0.0"})
        r = boost("quarantine", "list")
        assert "nothing in quarantine" not in r.out
        assert lockfile.get_skill("list")["quarantined"] is True

    def test_another_unknown_name_keeps_its_hint(self, boost, sandbox):
        r = boost("quarantine", "nope", expect=1)
        assert "nope is not installed" in r.err
        assert "see what is with `boost list`" in r.err


class TestFocus:
    @pytest.mark.parametrize("word", ["list", "ls", "status"])
    def test_the_word_is_focus_status(self, boost, sandbox, word):
        want = boost("focus", "--status")
        got = boost("focus", word)
        assert got.out == want.out
        assert "no focus session" in got.out

    def test_the_word_with_json_is_focus_status_json(self, boost, installed):
        boost("focus", "brainstorming")
        want = boost("focus", "--status", "--json")
        got = boost("focus", "list", "--json")
        assert json.loads(got.out) == json.loads(want.out)
        assert json.loads(got.out)["active"] == ["brainstorming"]
        boost("focus", "--clear")

    def test_with_more_names_it_is_still_a_name(self, boost, installed):
        r = boost("focus", "list", "brainstorming", expect=1)
        assert "list is not installed" in r.err
        assert lockfile.get_skill("brainstorming").get("sidelined_by") is None

    def test_clear_with_the_word_is_still_refused(self, boost, sandbox):
        r = boost("focus", "--clear", "list", expect=1)
        assert "--clear takes no skill arguments" in r.err

    def test_a_rule_called_list_keeps_its_answer(self, boost, sandbox):
        lockfile.set_rule("list", {"kind": "rule", "tap": "t"})
        r = boost("focus", "list", expect=1)
        assert "list is a rule — boost focus applies to skills" in r.err


class TestPin:
    @pytest.mark.parametrize("verb", ["pin", "unpin"])
    @pytest.mark.parametrize("word", ["list", "ls", "status"])
    def test_the_word_names_where_pins_are_shown(self, boost, sandbox, verb,
                                                 word):
        r = boost(verb, word, expect=1)
        err = _flat(r.err)
        assert "`boost %s` takes a name and has no listing" % verb in err
        assert "pinned items show `pinned` in `boost list`'s FLAGS column" in err
        assert "see what is with" not in err

    def test_the_hint_is_the_same_with_a_scope_flag(self, boost, sandbox):
        r = boost("pin", "list", "--global", expect=1)
        assert "FLAGS column" in _flat(r.err)

    def test_boost_list_shows_the_pin_the_hint_names(self, boost, installed):
        boost("pin", "brainstorming")
        r = boost("list")
        assert "FLAGS" in r.out
        row = next(ln for ln in r.out.splitlines() if "brainstorming" in ln)
        assert "pinned" in row

    def test_an_installed_skill_called_list_is_pinned(self, boost, sandbox):
        lockfile.set_skill("list", {"tap": "t", "version": "1.0.0"})
        r = boost("pin", "list")
        assert "pinned list at v1.0.0" in r.out
        assert lockfile.get_skill("list")["pinned"] is True

    def test_another_unknown_name_keeps_its_hint(self, boost, sandbox):
        r = boost("pin", "nope", expect=1)
        assert "nope is not installed" in r.err
        assert "see what is with `boost list`" in r.err
