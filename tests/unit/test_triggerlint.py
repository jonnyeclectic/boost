# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost lint --triggers`: descriptions that give an agent nothing to pick on.

An agent decides whether to load a skill from its listing text alone — the
``description``, with ``when_to_use`` appended — and a quarter of catalogue
descriptions say what a skill is but never when to use it. These pin each of
the four notes `triggerlint.notes` gives, on both sides of every boundary,
and the cases it stays quiet on.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from boost_cli.core import listing, triggerlint

#: Nine content words, a when-clause and nothing pushy: no notes.
GOOD = ("Extract text and tables from PDF files. Use when the user asks to "
        "read or fill a PDF form.")
NO_WHEN = 'no when-clause ("Use when ...") — an agent may never pick it'


def meta(**fields) -> dict:
    """A frontmatter, with ``fields`` laid over it (``_`` -> ``-`` except
    in ``when_to_use``, which Claude Code spells with underscores)."""
    out: dict = {"name": "pdf-tools", "description": GOOD}
    out.update({(k if k == "when_to_use" else k.replace("_", "-")): v
                for k, v in fields.items()})
    return out


def note(kind: str, text: str) -> dict:
    return {"kind": kind, "note": text}


def filler(n: int) -> str:
    """Exactly ``n`` characters of plain words, no space at either end."""
    s = ("parse pdf tables " * 200)[:n]
    return s[:-1] + "x" if s.endswith(" ") else s


def notes(**fields) -> list[dict]:
    return triggerlint.notes(meta(**fields), "pdf-tools")


class TestQuiet:
    def test_a_good_description_has_no_notes(self):
        assert notes() == []

    def test_a_missing_description_is_left_to_lint(self):
        # lint already errors "missing required field: description".
        m = meta()
        del m["description"]
        assert triggerlint.notes(m, "pdf-tools") == []

    @pytest.mark.parametrize("value", [42, {"text": "x"}, ["a"], "   "])
    def test_a_non_string_or_blank_description_is_left_to_lint(self, value):
        assert notes(description=value) == []

    def test_a_skill_hidden_from_the_model_gets_no_notes(self):
        # `disable-model-invocation: true` keeps the description out of the
        # listing, so nothing routes on it.
        assert notes(description="PDF tools",
                     disable_model_invocation=True) == []

    def test_only_a_real_true_hides_it(self):
        # A quoted "true" is a string; listing.cost does not read it as true.
        assert notes(description="PDF tools",
                     disable_model_invocation="true") == [
            note(triggerlint.NO_WHEN, NO_WHEN),
            note(triggerlint.THIN, "description only repeats the name — "
                 "say what it does")]


class TestWhenClause:
    PLAIN = "Extract text and tables from PDF files, then fill PDF forms."

    def test_no_clause_is_noted(self):
        assert notes(description=self.PLAIN) == [
            note(triggerlint.NO_WHEN, NO_WHEN)]

    @pytest.mark.parametrize("clause", [
        "Use when reading them.", "Whenever a form arrives.",
        "Use this to read them.", "Use it for invoices.", "Use for invoices.",
        "Use if invoices arrive.", "Ask if the user sends one.",
        "Triggers on invoice uploads.", "Use\n  when reading them.",
        "USE THIS TO READ THEM.", "Use this skill for invoices.",
        "Use this skill to read them.", "Use it skill if invoices arrive.",
        "Use this\n  skill\n  for invoices."])
    def test_each_clause_form_counts(self, clause):
        assert notes(description=self.PLAIN + " " + clause) == []

    def test_the_catalogue_use_this_skill_for(self):
        # Microck/ordinary-claude-skills langgraph-docs, verbatim.
        assert notes(description="Use this skill for requests related to "
                     "LangGraph in order to fetch relevant documentation to "
                     "provide accurate, up-to-date guidance.") == []

    @pytest.mark.parametrize("text", [
        "Documents the user model.", "Helps reuse to cut builds.",
        "The usefulness of forms.", "Somewhen soon.", "Use those for forms.",
        "Use those skill for forms.", "Use this skills for forms.",
        "Use skill for forms.", "Use this skill daily."])
    def test_near_misses_do_not_count(self, text):
        assert notes(description=self.PLAIN + " " + text) == [
            note(triggerlint.NO_WHEN, NO_WHEN)]

    def test_when_to_use_is_a_clause_whatever_its_wording(self):
        assert notes(description=self.PLAIN,
                     when_to_use="Reading invoices or filling forms") == []

    @pytest.mark.parametrize("value", [42, {"a": "b"}, "  "])
    def test_a_non_string_or_blank_when_to_use_is_no_clause(self, value):
        assert notes(description=self.PLAIN, when_to_use=value) == [
            note(triggerlint.NO_WHEN, NO_WHEN)]


def _cut(at: int) -> dict:
    return note(triggerlint.WHEN_CUT,
                "when-clause starts at character %d, past the %d Claude "
                "Code shows — move it earlier"
                % (at, listing.CAP))


class TestWhenClauseCut:
    def test_cap_is_claude_codes(self):
        assert listing.CAP == 1536

    def test_a_clause_starting_just_inside_the_cap_is_shown(self):
        # "when" starts at offset CAP - 1: the last character shown.
        assert notes(description=filler(listing.CAP - 2)
                     + " when the user asks") == []

    def test_a_clause_starting_at_the_cap_is_cut(self):
        assert notes(description=filler(listing.CAP - 1)
                     + " when the user asks") == [_cut(listing.CAP + 1)]

    def test_when_to_use_just_inside_the_cap_is_shown(self):
        # joined = description + " " + when_to_use, as listing.cost builds it.
        assert notes(description=filler(listing.CAP - 2),
                     when_to_use="Reading invoices") == []

    def test_when_to_use_past_the_cap_is_cut(self):
        assert notes(description=filler(listing.CAP - 1),
                     when_to_use="Reading invoices") == [
            _cut(listing.CAP + 1)]

    def test_the_earliest_clause_decides(self):
        # A clause early in the description is shown, whatever comes after.
        assert notes(description="Use when reading. " + filler(listing.CAP),
                     when_to_use="Reading invoices") == []


class TestThinDescription:
    def test_a_description_that_only_repeats_the_name(self):
        for desc in ("PDF Tools", "pdf-tools.", "pdf_tools", "  Pdf   tools! "):
            assert notes(description=desc) == [
                note(triggerlint.NO_WHEN, NO_WHEN),
                note(triggerlint.THIN, "description only repeats the name — "
                     "say what it does")], desc

    def test_the_name_is_read_before_the_directory(self):
        # Both ways round, in a directory named otherwise: `name` decides.
        assert triggerlint.notes(meta(description="PDF Tools"),
                                 "other-dir") == [
            note(triggerlint.NO_WHEN, NO_WHEN),
            note(triggerlint.THIN, "description only repeats the name — "
                 "say what it does")]
        assert triggerlint.notes(meta(description="Other Dir"),
                                 "other-dir") == [
            note(triggerlint.NO_WHEN, NO_WHEN),
            note(triggerlint.THIN, "description has 2 content words, fewer "
                 "than 8 — say more about what it does")]

    def test_the_name_falls_back_to_the_directory(self):
        m = meta(description="My Tool")
        del m["name"]
        assert triggerlint.notes(m, "my-tool") == [
            note(triggerlint.NO_WHEN, NO_WHEN),
            note(triggerlint.THIN, "description only repeats the name — "
                 "say what it does")]

    def test_seven_content_words_is_thin(self):
        # use/when/the/to/a/or are function words; seven remain.
        desc = "Use when the user asks to read a PDF or scanned invoice form."
        assert notes(description=desc) == [
            note(triggerlint.THIN, "description has 7 content words, fewer than 8 — "
                 "say more about what it does")]

    def test_eight_content_words_is_not(self):
        desc = ("Use when the user asks to read a PDF or scanned invoice "
                "form quickly.")
        assert notes(description=desc) == []

    def test_one_content_word_is_singular(self):
        assert notes(description="Use when converting.") == [
            note(triggerlint.THIN, "description has 1 content word, fewer than 8 — "
                 "say more about what it does")]

    def test_hyphens_split_words_and_apostrophes_do_not(self):
        assert triggerlint.content_words("test-driven user's don\u2019t") == [
            "test", "driven", "user's", "don\u2019t"]
        # red, green, refactor, test, driven, loop, user's, asks: eight.
        assert notes(description="Red-green-refactor test-driven loop. Use "
                     "when the user's asks") == []

    def test_when_to_use_words_join_the_count(self):
        # reads, pdfs + invoices, receipts, scanned, forms, tax: seven.
        assert notes(description="Reads PDFs.",
                     when_to_use="Invoices, receipts, scanned forms, tax") == [
            note(triggerlint.THIN, "description has 7 content words, fewer than 8 — "
                 "say more about what it does")]

    def test_when_to_use_words_count(self):
        assert notes(description="Reads PDFs.",
                     when_to_use="Invoices, receipts, scanned forms, tax "
                     "returns or statements") == []

    def test_cjk_characters_are_not_words_in_the_word_list(self):
        # An unspaced run used to come back as one "word" — a whole clause.
        assert triggerlint.content_words("构建Obsidian知识库时 parse 표") == [
            "obsidian", "parse"]


#: Sixteen Han characters, then Hiragana, Katakana and Hangul ones, each
#: string exactly sixteen long ("extract text and tables from a file ...").
HAN = "从文件中提取文本和表格并填写表单"
KANA = "ふぁいるをよみこむでーたベースへ"
HANGUL = "파일에서텍스트와표를추출하고양식"
SCRIPTS = ["han", "kana", "hangul"]


def _cjk_thin(words: int, chars: int) -> dict:
    return note(triggerlint.THIN, "description has %d content word%s and %d "
                "CJK character%s (2 count as a word), fewer than 8 — say "
                "more about what it does" % (words, "" if words == 1 else "s",
                                             chars, "" if chars == 1 else "s"))


class TestCjkByCharacter:
    """Chinese and Japanese put no space between words, so a whole clause
    used to count as one content word; CJK text counts by character."""

    def test_the_sample_strings(self):
        assert [len(s) for s in (HAN, KANA, HANGUL)] == [16, 16, 16]

    def test_the_constant(self):
        assert triggerlint.CHARS_PER_WORD == 2

    # Both ends of every block counted: Hangul Jamo, Hiragana to Katakana,
    # compatibility Jamo, Han extension A, unified Han, Hangul syllables,
    # compatibility ideographs, halfwidth Katakana.
    @pytest.mark.parametrize("code", [
        0x1100, 0x11ff, 0x3041, 0x30ff, 0x3131, 0x318e, 0x3400, 0x4dbf,
        0x4e00, 0x9fff, 0xac00, 0xd7a3, 0xf900, 0xfaff, 0xff66, 0xff9f],
        ids=hex)
    def test_each_block_counts_by_character(self, code):
        assert notes(description="Use when " + chr(code) * 16) == []
        assert notes(description="Use when " + chr(code) * 15) == [
            _cjk_thin(0, 15)]

    @pytest.mark.parametrize("code", [0x10ff, 0x1200, 0x303f, 0x3100,
                                      0xa000, 0xd7b0, 0xfb00, 0xffa0],
                             ids=hex)
    def test_just_outside_a_block_is_not_counted(self, code):
        # A run of sixteen letters there is one word, and of symbols or
        # unassigned points none: thin either way.
        assert [n["kind"] for n in notes(
            description="Use when " + chr(code) * 16)] == [triggerlint.THIN]

    @pytest.mark.parametrize("text", [HAN, KANA, HANGUL], ids=SCRIPTS)
    def test_sixteen_characters_are_eight_words(self, text):
        assert notes(description="Use when " + text) == []

    @pytest.mark.parametrize("text", [HAN, KANA, HANGUL], ids=SCRIPTS)
    def test_fifteen_characters_are_thin(self, text):
        assert notes(description="Use when " + text[:15]) == [
            _cjk_thin(0, 15)]

    def test_spaces_between_hangul_do_not_count(self):
        spaced = " ".join(HANGUL[i:i + 4] for i in range(0, 16, 4))
        assert notes(description="Use when " + spaced) == []
        assert notes(description="Use when " + spaced[:-1]) == [
            _cjk_thin(0, 15)]

    def test_cjk_punctuation_does_not_count(self):
        assert notes(description="Use when " + HAN[:15] + "。、！（）「」") == [
            _cjk_thin(0, 15)]

    def test_latin_words_and_characters_add_up(self):
        # parsing, pdf, tables + 10 characters (5 words): eight.
        assert notes(description="Use when parsing PDF tables "
                     + HAN[:10]) == []
        assert notes(description="Use when parsing PDF tables "
                     + HAN[:9]) == [_cjk_thin(3, 9)]

    def test_one_of_each_is_singular(self):
        assert notes(description="Use when parsing " + HAN[:1]) == [
            _cjk_thin(1, 1)]

    def test_when_to_use_characters_join_the_count(self):
        assert notes(description="Reads PDFs.",
                     when_to_use=HAN[:12]) == []
        assert notes(description="Reads PDFs.",
                     when_to_use=HAN[:11]) == [_cjk_thin(2, 11)]

    def test_the_catalogue_description_is_not_thin(self):
        # anbeime/skill obsidian-markdown, verbatim: 117 characters, once
        # told it had "6 content words".
        desc = ("技术写作员与内容创作者在构建Obsidian知识库时，当需要编写带双向"
                "链接、Callout或Frontmatter的复杂笔记，使用此技能可精准生成标准"
                "Markdown文档，完美支持wikilinks与嵌入，大幅提升知识管理与排版"
                "效率！")
        assert triggerlint.THIN not in [
            n["kind"] for n in notes(description=desc)]

    def test_text_without_cjk_keeps_the_word_note(self):
        # Byte for byte what it printed before CJK counted by character.
        assert notes(description="Use when converting.") == [
            note(triggerlint.THIN, "description has 1 content word, fewer "
                 "than 8 — say more about what it does")]


class TestOtherScripts:
    """WHEN reads English and the common CJK forms. Text mostly in another
    script that matches none of them gets no when-clause note: whether it
    has one is not something the regex can tell."""

    PLAIN = TestWhenClause.PLAIN

    # Each marker after English text, so that the English decides the
    # script and only the marker can stand for the clause.
    @pytest.mark.parametrize("clause", [
        "需要读取发票时使用。", "读取发票请使用此技能。", "触发词：发票。",
        "請求書を読む場合。", "請求書を読むときに。", "請求書を読む時に使用。",
        "청구서를 처리할 때.", "청구서를 처리할때.", "청구서에 사용하세요."],
        ids=["zh-use-when", "zh-use-this-skill", "zh-trigger", "ja-baai",
             "ja-tokini", "ja-jini-shiyou", "ko-hal-ttae",
             "ko-hal-ttae-unspaced", "ko-sayonghaseyo"])
    def test_each_cjk_marker_counts(self, clause):
        assert notes(description=self.PLAIN + " " + clause) == []

    @pytest.mark.parametrize("text", [
        "实时处理。", "使用工具。", "同時に処理。", "이 때문에.", "触れる。"])
    def test_cjk_near_misses_do_not_count(self, text):
        assert notes(description=self.PLAIN + " " + text) == [
            note(triggerlint.NO_WHEN, NO_WHEN)]

    def test_the_catalogue_mixed_text_with_a_marker(self):
        # zhaoxuya520/reverse-skill dotnet-reverse, cut short: more Latin
        # words than CJK, so only 时使用 stands for the clause.
        assert notes(description=(
            ".NET / C# 二进制逆向。当目标是 .NET assembly（PE 头含 CLR、"
            ".exe/.dll 托管程序）、C# 编译产物（含 NativeAOT）、红队 Sharp* "
            "工具（Rubeus / SharpHound 等）、.NET 混淆程序（ConfuserEx / "
            "SmartAssembly / Babel / Eazfuscator）、.NET loader / "
            "info-stealer / 套壳 malware 时使用。")) == []

    def test_a_marker_past_the_cap_is_cut(self):
        assert notes(description=filler(listing.CAP - 1) + " 需要时使用") == [
            _cut(listing.CAP + 3)]

    def test_a_marker_past_the_cap_is_cut_in_cjk_text_too(self):
        # Mostly CJK, so with no marker it would get no note at all.
        assert notes(description=HAN * 96 + "需要时使用") == [
            _cut(96 * 16 + 3)]

    @pytest.mark.parametrize("desc", [
        # xu-xiang/everything-claude-code-zh security-scan, verbatim.
        "使用 AgentShield 扫描 Claude Code 配置（.claude/ 目录）中的安全漏洞、"
        "配置错误和注入风险。检查 CLAUDE.md、settings.json、MCP 服务端、钩子"
        "（Hooks）和智能体（Agents）定义。",
        # luongnv89/claude-howto, Ukrainian, cut short.
        "Систематичний рефакторинг коду на основі методології Мартіна "
        "Фаулера. Використовуйте, коли користувачі просять рефакторити код.",
        # luongnv89/claude-howto, Persian, cut short.
        "نوشتن پیش\u200cنویس پست وبلاگ از ایده\u200cها و منابع. زمانی استفاده "
        "شود که کاربر می\u200cخواهد پست وبلاگ بنویسد."],
        ids=["zh", "uk", "fa"])
    def test_text_mostly_in_another_script_gets_no_note(self, desc):
        assert notes(description=desc) == []

    def test_a_tie_is_read_as_latin(self):
        # One word each side: the English half has no clause.
        assert notes(description="Обработка PDF") == [
            note(triggerlint.NO_WHEN, NO_WHEN),
            note(triggerlint.THIN, "description has 2 content words, fewer "
                 "than 8 — say more about what it does")]
        assert notes(description="Обработка файлов PDF") == [
            note(triggerlint.THIN, "description has 3 content words, fewer "
                 "than 8 — say more about what it does")]

    def test_cjk_characters_weigh_in_words(self):
        # 2 or 3 characters are one word against "pdf"; 4 are two.
        for text in ("PDF 工具", "PDF 工具箱"):
            assert [n["kind"] for n in notes(description=text)] == [
                triggerlint.NO_WHEN, triggerlint.THIN], text
        assert [n["kind"] for n in notes(description="PDF 处理工具")] == [
            triggerlint.THIN]

    def test_latin_letters_with_marks_are_latin(self):
        # Vietnamese: ể, ử, ồ sit in Latin Extended Additional.
        assert notes(description="Kiểm thử mã nguồn") == [
            note(triggerlint.NO_WHEN, NO_WHEN),
            note(triggerlint.THIN, "description has 4 content words, fewer "
                 "than 8 — say more about what it does")]

    @pytest.mark.parametrize("desc", [
        "Prüft Änderungen für Übersetzungen",   # Latin-1 Supplement
        "Łączy źródła współdzielone ręcznie",     # Latin Extended-A
        "Șterge țintele dintr-o ședință"],        # Latin Extended-B
        ids=["de", "pl", "ro"])
    def test_accented_latin_is_latin(self, desc):
        assert [n["kind"] for n in notes(description=desc)] == [
            triggerlint.NO_WHEN, triggerlint.THIN]

    @pytest.mark.parametrize("version", [
        "2.0", "".join(chr(0xff10 + int(d)) for d in "2024")],
        ids=["ascii", "fullwidth"])
    def test_digits_are_not_another_script(self, version):
        # pdf and a number against two words' worth of CJK: no more of it
        # is in another script than in Latin, so it is noted. Fullwidth
        # digits sit outside the Latin blocks and are still not letters.
        assert [n["kind"] for n in notes(
            description="PDF %s 处理工具" % version)] == [
            triggerlint.NO_WHEN, triggerlint.THIN]

    def test_latin_script_in_another_language_is_read_as_english(self):
        # A limit, pinned so it is not mistaken for coverage: "cuando" is not
        # a clause WHEN knows.
        assert notes(description="Revisa solicitudes de cambio y señala "
                     "problemas en el diff. Úsalo cuando el usuario abra un "
                     "pull request.") == [note(triggerlint.NO_WHEN, NO_WHEN)]


class TestStopwords:
    def test_the_stopword_list(self):
        # Every one, spelled out: a word dropped from the set is a word
        # counted, and this is the test that notices.
        assert triggerlint.content_words(
            "A an the and or but nor of to for in on at by with from into as "
            "is are was were be been it its this that these those you your "
            "we our they their I me my use uses used using when whenever if "
            "then than so do does can could will would should may might must "
            "not no any all every each some via PDFs") == ["pdfs"]
        assert len(triggerlint.STOPWORDS) == 67


class TestSelectionPushing:
    @staticmethod
    def pushy(phrase: str) -> dict:
        # True of a scoped hit too ("Always use this when X"): the advice is
        # to drop the words, not to add a when-clause it may already have.
        return note(triggerlint.PUSHY,
                    '"%s" can make an agent pick it for requests it does not '
                    'fit — drop those words and let a when-clause decide'
                    % phrase)

    @pytest.mark.parametrize("text, phrase", [
        ("Always use this when reading PDFs.", "Always use this"),
        ("You MUST use it before editing.", "MUST use it"),
        ("You must\n  use this when editing.", "must use this"),
        ("Use this skill first when editing.", "Use this skill first"),
        ("Use it first when editing.", "Use it first"),
        ("Use when editing, for any task.", "for any task"),
        ("Use when editing, for every request.", "for every request"),
        ("Use when editing, for all tasks.", "for all tasks"),
        ("Use when editing, before any response.", "before any response"),
        ("Use when starting any conversation.", "starting any conversation"),
        ("Use when starting any conversation - it sets the rules.",
         "starting any conversation"),
        ("Use when editing, for any task — even small ones.", "for any task"),
        ("Use when editing, for any task -- even small ones.", "for any task"),
        ("Use when editing, for any task \u2013 even small ones.",
         "for any task"),
        ("Use when editing, for every request: no exceptions.",
         "for every request"),
        ("Use when editing, for any task; it is cheap.", "for any task"),
        ("Use when editing, for any task", "for any task"),
        ("Use when editing (for every request).", "for every request"),
        ("Always use this skill when editing.", "Always use this"),
        ("You must use it for every edit.", "must use it"),
    ])
    def test_each_pushing_phrase(self, text, phrase):
        assert notes(description=GOOD + " " + text) == [self.pushy(phrase)]

    # What the review of this check quoted from the catalogue, each with its
    # verdict. "always"/"must use this" stays a note even when a when-clause
    # follows it: that emphasis is what makes an agent over-pick, and the
    # note says to drop it, which is true of a scoped use as well.
    @pytest.mark.parametrize("text, phrase", [
        ("ALWAYS USE THIS SKILL when the user mentions Pinecone.",
         "ALWAYS USE THIS"),
        ("You MUST use this when asked to review code.", "MUST use this"),
        ("Activate for any request to audit, review, health-check or "
         "harden an EKS cluster.", None),
        ("Use for any task involving PDFs.", None),
        ("Use for any task requiring a real browser.", None),
        ("Use when deploying; teams must use it with care.", None),
        ("Use when planning. Track progress for all tasks in a sprint "
         "board.", None),
    ])
    def test_the_reviewed_catalogue_phrases(self, text, phrase):
        assert notes(description=GOOD + " " + text) == (
            [self.pushy(phrase)] if phrase else [])

    @pytest.mark.parametrize("text", [
        "Use when editing, for any task involving forms.",
        "Use when editing, for any request that names a PDF.",
        "Use when editing, for every task with a scanned page.",
        "Use when editing, for every request to audit a cluster.",
        "Use when editing, for any task-specific form.",
        "Use when editing, for all tasks in a sprint board.",
        "Use when editing, for any task\n  that names a form.",
        "You must use this only when editing.",
        "You must use it sparingly when editing.",
        "Always use it carefully when editing.",
        "You must use this skill with care when editing.",
        "It is always useful when editing.",
        "You must use those first.",
        "Use this firstly when editing.",
    ])
    def test_scoped_or_unrelated_phrasing_is_not_pushing(self, text):
        assert notes(description=GOOD + " " + text) == []

    def test_one_note_for_the_first_phrase(self):
        assert notes(description=GOOD + " Always use this, for any task.") \
            == [self.pushy("Always use this")]


class TestOrder:
    def test_every_kind_at_once_in_a_fixed_order(self):
        assert notes(description="You must use it.") == [
            note(triggerlint.NO_WHEN, NO_WHEN),
            note(triggerlint.THIN, "description has 0 content words, fewer than 8 — "
                 "say more about what it does"),
            note(triggerlint.PUSHY, '"must use it" can make an agent pick '
                 'it for requests it does not fit — drop those words and let '
                 'a when-clause decide')]

    def test_kinds_are_distinct_slugs(self):
        assert [triggerlint.NO_WHEN, triggerlint.WHEN_CUT, triggerlint.THIN,
                triggerlint.PUSHY] == ["no-when-clause", "when-clause-cut",
                                       "thin-description",
                                       "selection-pushing"]
        assert triggerlint.MIN_CONTENT_WORDS == 8


class TestCheck:
    def _write(self, root: Path, dirname: str, text: str) -> Path:
        d = root / dirname
        d.mkdir()
        (d / "SKILL.md").write_text(text, encoding="utf-8")
        return d

    def test_reads_the_skill_md(self, tmp_path):
        d = self._write(tmp_path, "my-tool",
                        "---\ndescription: My Tool\n---\n# T\n")
        assert triggerlint.check(d) == [
            note(triggerlint.NO_WHEN, NO_WHEN),
            note(triggerlint.THIN, "description only repeats the name — "
                 "say what it does")]

    def test_folded_yaml_keeps_its_clause(self, tmp_path):
        d = self._write(tmp_path, "pdf-tools",
                        "---\nname: pdf-tools\ndescription: Extract text and "
                        "tables from PDF files.\n  Use when the user asks to "
                        "read a form.\n---\n# T\n")
        assert triggerlint.check(d) == []

    def test_undecodable_bytes_are_replaced_not_fatal(self, tmp_path):
        d = tmp_path / "pdf-tools"
        d.mkdir()
        (d / "SKILL.md").write_bytes(b"---\nname: pdf-tools\ndescription: "
                                     b"Reads \xff PDF files\n---\n# T\n")
        assert triggerlint.check(d) == [
            note(triggerlint.NO_WHEN, NO_WHEN),
            note(triggerlint.THIN, "description has 3 content words, fewer than 8 — "
                 "say more about what it does")]

    def test_a_missing_skill_md_gives_nothing(self, tmp_path):
        assert triggerlint.check(tmp_path) == []

    def test_an_unreadable_skill_md_gives_nothing(self, tmp_path):
        (tmp_path / "SKILL.md").mkdir()
        assert triggerlint.check(tmp_path) == []

    def test_an_unclosed_fence_gives_nothing(self, tmp_path):
        d = self._write(tmp_path, "pdf-tools",
                        "---\nname: pdf-tools\ndescription: PDF tools\n# T\n")
        assert triggerlint.check(d) == []

    def test_the_name_falls_back_to_the_real_directory(self, tmp_path,
                                                       monkeypatch):
        d = self._write(tmp_path, "my-tool",
                        "---\ndescription: My Tool\n---\n# T\n")
        monkeypatch.chdir(d)
        assert triggerlint.check(Path()) == triggerlint.check(d)
