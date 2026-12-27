# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`repeatkey`: the key and size floor `boost absorb` counts repeats by.

The end-to-end cases (five Russian requests found, a Cyrillic negation kept
apart) are in tests/functional/test_absorb_non_ascii.py.
"""
from __future__ import annotations

import random
import re
import string

import pytest

from boost_cli.core import repeatkey


def _old_key(chunk: str) -> str:
    """The ASCII-only key absorb used before, verbatim."""
    key = re.sub(r"[^a-z0-9\s']", " ", chunk.lower())
    return re.sub(r"\s+", " ", key).strip()


class TestKey:
    @pytest.mark.parametrize("text,key", [
        ("Fix THE tests!", "fix the tests"),
        ("don't push", "don't push"),
        ("run tests/unit/test_x.py", "run tests unit test x py"),
        ("  a\t\n b  ", "a b"),
        ("v3.12 -- ok", "v3 12 ok"),
        ("Используй git push --force на main",
         "используй git push force на main"),
        ("никогда не используй", "никогда не используй"),
        ("始终在每次提交之前运行", "始终在每次提交之前运行"),
        ("テストを実行。", "テストを実行"),
        ("हिन्दी में", "हिन्दी में"),
        ("Exécuter LES tests", "exécuter les tests"),
        ("Straße", "straße"),
        ("it’s", "it s"),
        ("Ωμέγα ΣΊΣΥΦΟΣ", "ωμέγα σίσυφος"),
        ("x²", "x²"),
        ("", ""),
        ("!!! ...", ""),
    ])
    def test_value(self, text, key):
        assert repeatkey.key(text) == key

    def test_composed_and_decomposed_accents_are_one_key(self):
        assert repeatkey.key("café au lait") == repeatkey.key(
            "café au lait") == "café au lait"

    def test_a_negation_changes_the_key(self):
        assert (repeatkey.key("используй git push --force на main")
                != repeatkey.key("никогда не используй git push --force на main"))

    def test_ascii_keys_are_what_they_always_were(self):
        rng = random.Random(1234)  # noqa: S311 -- a fixed test corpus
        alphabet = string.printable
        corpus = ["".join(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))
                  for _ in range(2000)]
        corpus += ["Always run ruff before committing.", "test_x_y", "a'b''c",
                   "\x1c\x1d\x1e\x1f\x0b\x0c", string.printable]
        for text in corpus:
            assert repeatkey.key(text) == _old_key(text), repr(text)


class TestLongEnough:
    @pytest.mark.parametrize("k,ok", [
        ("aaa bbb ccc", False),             # 3 words
        ("aaa bbb ccc dd", False),          # 4 words, 14 characters
        ("aaa bbb ccc ddd", True),          # 4 words, 15 characters
        (" ".join(["word"] * 30), True),
        (" ".join(["word"] * 31), False),
    ])
    def test_spaced_text_counts_words_and_characters(self, k, ok):
        assert repeatkey.long_enough(k) is ok

    @pytest.mark.parametrize("n,ok", [
        (6, False),     # three words
        (7, False),     # four words, but 14 characters' worth
        (8, True),
        (60, True),     # thirty words
        (61, False),    # thirty-one
    ])
    def test_unspaced_characters_count_half_a_word_and_two_characters(
            self, n, ok):
        assert repeatkey.long_enough("测" * n) is ok

    @pytest.mark.parametrize("ch", [
        "ก", "ກ", "က", "ក", "々", "あ", "カ",
        "㐀", "一", "鿿", "豈", "ｦ", "\U00020000",
        "\U0003134f",
        # Each range's last character, so a range cut short is caught.
        "\u0eff", "\u109f", "\u17ff", "\u3007", "\u30ff", "\u4dbf",
        "\ufaff", "\uff9f", "\uff71",
    ])
    def test_each_unspaced_script_is_counted_so(self, ch):
        assert repeatkey.long_enough(ch * 8)
        assert not repeatkey.long_enough(ch * 7)

    @pytest.mark.parametrize("ch", ["ж", "é", "ω", "가", "a"])
    def test_spaced_scripts_are_counted_by_word(self, ch):
        # One unbroken run is one word, whatever its length.
        assert not repeatkey.long_enough(ch * 40)

    def test_code_tokens_beside_unspaced_text_count_as_words(self):
        # pytest: one word; seven characters: four words; 13 + 7 >= 15.
        assert repeatkey.long_enough("用pytest运行所有测试")
        # tests: one word; three characters: two words. Three in all.
        assert not repeatkey.long_enough("运行tests测")
