# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost absorb` counts repeats in any script, not only in ASCII.

Measured before this fix: five identical Russian requests and five identical
Chinese ones gave "no recurring patterns ... absorb needs the same request
3+ times", because the repeat key kept only `[a-z0-9]` and those sentences
had no key at all. And "используй git push --force на main" typed twice plus
"никогда не используй ..." (never use) once all keyed to "git push force
main", so absorb wrote "use --force on main (seen 3x)" as a standing rule
from an instruction given twice and contradicted once.
"""
from __future__ import annotations

import json

import pytest


def _history(tmp_path, rows: list[str]):
    f = tmp_path / "history.jsonl"
    f.write_text("\n".join(json.dumps({"display": r}, ensure_ascii=False)
                           for r in rows) + "\n", encoding="utf-8")
    return f


RU = "всегда запускай все тесты перед каждым коммитом"
ZH = "始终在每次提交之前运行完整的测试套件"
JA = "コミットする前に必ずすべてのテストを実行してください"


class TestRepeatsInAnyScript:
    def test_cyrillic_and_chinese_repeats_are_found(self, boost, sandbox,
                                                    tmp_path):
        f = _history(tmp_path, [RU] * 5 + [ZH] * 5)
        r = boost("absorb", "--history", f)
        assert "- %s. (seen 5x)" % (RU[:1].upper() + RU[1:]) in r.out
        assert "- %s. (seen 5x)" % ZH in r.out
        assert "no recurring patterns" not in r.out

    def test_japanese_repeats_are_found(self, boost, sandbox, tmp_path):
        r = boost("absorb", "--history", _history(tmp_path, [JA] * 3))
        assert "- %s. (seen 3x)" % JA in r.out

    def test_a_negation_in_cyrillic_is_another_request(self, boost, sandbox,
                                                       tmp_path):
        f = _history(tmp_path, ["используй git push --force на main"] * 2
                     + ["никогда не используй git push --force на main"])
        r = boost("absorb", "--history", f)
        assert "no recurring patterns" in r.out
        assert "seen 3x" not in r.out

    def test_different_cyrillic_verbs_on_one_path_stay_apart(
            self, boost, sandbox, tmp_path):
        # "fix the test" and "delete the test" both keyed to the path alone.
        f = _history(tmp_path, ["почини тест в tests/unit/test_x.py"] * 2
                     + ["удали тест tests/unit/test_x.py"])
        r = boost("absorb", "--history", f)
        assert "no recurring patterns" in r.out

    @pytest.mark.parametrize("short", ["运行单元测试", "继续", "好的"])
    def test_a_short_unspaced_request_is_still_too_short(
            self, boost, sandbox, tmp_path, short):
        # Six CJK characters is "run the unit tests": three words, under the
        # four-word floor an English request has to clear.
        r = boost("absorb", "--history", _history(tmp_path, [short] * 5))
        assert "no recurring patterns" in r.out

    def test_ascii_repeats_are_counted_as_before(self, boost, sandbox,
                                                 tmp_path):
        f = _history(tmp_path, ["Always run all tests before every commit."] * 2
                     + ["always run ALL tests before every commit!"])
        r = boost("absorb", "--history", f)
        assert "- Always run all tests before every commit. (seen 3x)" in r.out
