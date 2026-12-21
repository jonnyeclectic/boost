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

import unicodedata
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


#: zhaoxuya520/reverse-skill, verbatim: Chinese prose around English names,
#: so that most of its letters are Latin (14%, 22% and 31% are CJK), with a
#: CJK when-clause (触发关键词：, 时使用, 时触发) and no English one. Read as
#: English, as on main, so noted: the price of never reading a CJK form in
#: text whose letters are mostly Latin.
REVERSE_SKILL = {
    "edr-bypass-re": (
        "逆向防御方实现 → 红队针对性绕过。把 EDR / Defender / AV 的 hook "
        "表、ETW provider、AMSI 实现先逆向出来， 再写针对性的 unhook / "
        "间接 syscall / ETW patch / call stack spoof。对照 MITRE ATT&CK "
        "T1562 防御规避。 触发关键词：EDR 绕过、AV bypass、免杀、unhook、"
        "direct syscall、indirect syscall、Hell's Gate、Halo's Gate、 "
        "Tartarus Gate、ETW patch、AMSI patch、call stack spoofing、"
        "hardware breakpoint Blindside、MITRE T1562、 ntdll unhook、"
        "kernel callback、CrowdStrike 绕过、Defender 绕过、Sentinel One "
        "绕过、Elastic Defend、 Sysmon 规避、PPID spoof、Sleep mask、"
        "Process Hollowing、Reflective DLL。"),
    "dotnet-reverse": (
        ".NET / C# 二进制逆向。当目标是 .NET assembly（PE 头含 CLR、"
        ".exe/.dll 托管程序）、C# 编译产物（含 NativeAOT）、红队 Sharp* "
        "工具（Rubeus / SharpHound / SharpHound 等）、.NET 混淆程序"
        "（ConfuserEx / SmartAssembly / Babel / Eazfuscator）、.NET "
        "loader / info-stealer / 套壳 malware 时使用。优先用 dnSpyEx + "
        "de4dot，需要 AI 直接操作时联动 dnSpy MCP。不用于纯 native 二进制"
        "（走 reverse-engineering / ida-reverse）。"),
    "src-hunter": (
        "实战 SRC / 众测 / Bug bounty 漏洞挖掘工作流 skill。包含：5 阶段"
        "方法论（intake → recon → enum → hunt → report）、19 个攻击类 "
        "playbook（SQLi/XSS/RCE/SSRF/IDOR/CSRF/Path Traversal/File "
        "Upload/SSTI/XXE/Race/HTTP Smuggling/OAuth/JWT/SAML/GraphQL/"
        "Mobile/LLM/DoS）、305 个结构化 payload、263 个 WAF/EDR 绕过变体、"
        "2887 份 HackerOne 真实 High/Critical 已披露案例、77,000+ WooYun "
        "案例统计、国产 OA / 中间件指纹库、银行 / 电信行业垂直 playbook。"
        '当用户提到 "src 挖洞 / src 漏洞挖掘 / bug bounty / 众测 / '
        'hackerone / 漏洞赏金 / SRC / 任意 X 漏洞 / 渗透测试" 或问"如何挖'
        '某个目标 / 怎么测某个 API / 如何绕过 WAF" 时触发。'),
}


def _past_the_cap_in_cjk(text: str) -> str:
    """``text`` after 1,536 characters of Chinese with no when-clause: where
    most letters are CJK, so CJK_WHEN is read, and at the cap. Text whose
    letters are mostly CJK never gets the no-when-clause note, so a cut
    note is the one thing a CJK form can change, and only here."""
    return HAN * 96 + text


class TestOtherScripts:
    """WHEN reads English everywhere, and CJK_WHEN the common CJK forms only
    where CJK letters outnumber all the others. Text whose letters are
    mostly in another script that matches neither gets no when-clause note:
    whether it has one is not something a regex can tell."""

    PLAIN = TestWhenClause.PLAIN

    # Each form at the cap of text that is mostly CJK: the cut note is how
    # it shows that it was read.
    @pytest.mark.parametrize("clause", [
        "需要读取发票时使用。", "读取发票和收据请使用此技能。",
        "读取发票收据使用时请先登录。", "用户读取发票的时候。",
        "用户上传发票时触发。", "用户上传发票时 触发。",
        "上传发票后应触发此技能。", "触发词：发票、收据。",
        "触发关键词：发票、收据。", "触发条件：上传发票。",
        "触发方式：上传发票。", "触发场景：上传发票。",
        "触发：上传发票、收据。", "触发: 上传发票、收据。",
        "請求書を読む場合に。", "請求書を読む場合は。",
        "請求書を読む場合、使う。", "請求書を読む場合。",
        "請求書を読むときに。", "請求書を読む時に使用。",
        "請求書の読み取り時に。",
        "청구서를 처리할 때.", "청구서를 처리할때.", "청구서를 열 때 사용.",
        "청구서에 사용하세요."],
        ids=["zh-shi-shiyong", "zh-shiyong-ci-jineng", "zh-shiyong-shi",
             "zh-de-shihou", "zh-shi-chufa", "zh-shi-space-chufa",
             "zh-chufa-ci", "zh-chufa-ci-words", "zh-chufa-guanjianci",
             "zh-chufa-tiaojian", "zh-chufa-fangshi", "zh-chufa-changjing",
             "zh-chufa-colon", "zh-chufa-ascii-colon", "ja-baai-ni",
             "ja-baai-wa", "ja-baai-comma", "ja-baai-stop", "ja-tokini",
             "ja-jini-shiyou", "ja-jini", "ko-hal-ttae",
             "ko-hal-ttae-unspaced", "ko-yeol-ttae", "ko-sayonghaseyo"])
    def test_each_cjk_marker_counts(self, clause):
        assert [n["kind"] for n in notes(
            description=_past_the_cap_in_cjk(clause))] == [
            triggerlint.WHEN_CUT]

    @pytest.mark.parametrize("text", [
        "实时处理发票和收据。", "使用工具处理发票。", "이 때문에 청구서를 처리.",
        "그때 청구서를 처리.", "触れる請求書を処理。", "数据库触发器处理发票。",
        "发票反馈闭环触发。", "触发后处理发票。", "請求書の場合の処理方法。",
        "有时候处理发票。"])
    def test_cjk_near_misses_do_not_count(self, text):
        assert notes(description=_past_the_cap_in_cjk(text)) == []

    @pytest.mark.parametrize("text", [
        "统计发票的使用时间。", "统计发票的使用时段。", "配置定时触发器。",
        "显示实时使用量。", "請求書を同時に処理する。", "場合によって処理する。"],
        ids=["shiyong-shijian", "shiyong-shiduan", "dingshi-chufaqi",
             "shishi-shiyongliang", "doji-ni", "baai-ni-yotte"])
    def test_a_noun_built_on_a_form_counts_in_cjk_text(self, text):
        # A limit, pinned so it is not mistaken for coverage: 使用时段
        # ("usage period") holds 使用时, 定时触发器 ("timer trigger") 时触发.
        # Only text mostly in CJK reads the forms, and there the most such a
        # noun can do is call a clause cut that is not there.
        assert [n["kind"] for n in notes(
            description=_past_the_cap_in_cjk(text))] == [
            triggerlint.WHEN_CUT]

    @pytest.mark.parametrize("name", list(REVERSE_SKILL))
    def test_the_catalogue_rows_whose_letters_are_mostly_latin(self, name):
        # Given up on purpose: Latin letters outnumber the CJK ones, so
        # the text is read as English, and noted as on main.
        assert notes(description=REVERSE_SKILL[name]) == [
            note(triggerlint.NO_WHEN, NO_WHEN)]

    def test_cjk_forms_are_read_only_where_most_letters_are_cjk(self):
        # 512 Latin and 512 CJK letters, then 需要时使用 at the cap, then
        # Latin ones. One CJK letter ahead, the form is read and is cut; a
        # tie is read as Latin, so the text has no when-clause.
        body = "表格 ab " * 256 + "需要时使用 "
        assert triggerlint._letters(body + "xxxx") == (516, 517, 0)
        assert notes(description=body + "xxxx") == [_cut(listing.CAP + 3)]
        assert notes(description=body + "xxxxx") == [
            note(triggerlint.NO_WHEN, NO_WHEN)]

    def test_other_scripts_count_against_the_cjk_share(self):
        # The same with Cyrillic in place of Latin: 517 CJK letters to 516
        # Cyrillic read the form; to 517 they do not, and the text, mostly
        # another script, gets no note at all.
        body = "表格 аб " * 256 + "需要时使用 "
        assert triggerlint._letters(body + "абвг") == (0, 517, 516)
        assert notes(description=body + "абвг") == [_cut(listing.CAP + 3)]
        assert notes(description=body + "абвгд") == []

    def test_a_marker_past_the_cap_in_english_is_not_read(self):
        # Five CJK letters after 1,535 characters of English: most letters
        # are Latin, so the text has no when-clause at all.
        assert notes(description=filler(listing.CAP - 1) + " 需要时使用") == [
            note(triggerlint.NO_WHEN, NO_WHEN)]

    def test_a_marker_past_the_cap_is_cut_in_cjk_text(self):
        # Mostly CJK, so with no marker it would get no note at all.
        assert notes(description=HAN * 96 + "需要时使用") == [
            _cut(96 * 16 + 3)]
        assert notes(description=HAN * 96 + "需要审查代码") == []

    @pytest.mark.parametrize("desc", [
        # ForceInjection/domain-driven-design-skills ddd-model-review,
        # verbatim: its 触发 ends a noun phrase ("feedback-loop trigger").
        "全局模型质量评估：一致性、完整性、耦合分析与反馈闭环触发。",
        # Hindi: the vowel signs and viramas inside each word are marks.
        "हिन्दी दस्तावेज़ों का सारांश बनाता है और मुख्य बिंदु निकालता है",
        # luongnv89/claude-howto, Ukrainian, cut short.
        "Систематичний рефакторинг коду на основі методології Мартіна "
        "Фаулера. Використовуйте, коли користувачі просять рефакторити код.",
        # luongnv89/claude-howto, Persian, cut short.
        "نوشتن پیش\u200cنویس پست وبلاگ از ایده\u200cها و منابع. زمانی استفاده "
        "شود که کاربر می\u200cخواهد پست وبلاگ بنویسد."],
        ids=["zh", "hi", "uk", "fa"])
    def test_text_mostly_in_another_script_gets_no_note(self, desc):
        assert notes(description=desc) == []

    def test_cjk_prose_whose_letters_are_mostly_latin_is_noted(self):
        # A limit, pinned so it is not mistaken for coverage: with no form
        # CJK_WHEN knows, Chinese prose around English names (37% of its
        # letters CJK) is read as English. xu-xiang/everything-claude-code-zh
        # security-scan, verbatim.
        assert notes(description=(
            "使用 AgentShield 扫描 Claude Code 配置（.claude/ 目录）中的安全漏洞、"
            "配置错误和注入风险。检查 CLAUDE.md、settings.json、MCP 服务端、钩子"
            "（Hooks）和智能体（Agents）定义。")) == [
            note(triggerlint.NO_WHEN, NO_WHEN)]

    def test_a_quoted_cjk_when_form_in_english_is_not_read(self):
        # English prose quoting a CJK when-form is read as English, as on
        # main, while WHEN still reads the "when" of a quoted English string.
        assert notes(description="Translates UI strings into Japanese, e.g. "
                     "保存する場合は確認してください.") == [
            note(triggerlint.NO_WHEN, NO_WHEN)]
        assert notes(description='Translates UI strings, e.g. "Saved when '
                     'closed".') == [note(triggerlint.THIN, "description "
                     "has 7 content words, fewer than 8 — say more about "
                     "what it does")]

    def test_english_with_names_in_another_script_can_be_mostly_it(self):
        # Letters, not words, decide: 34 Cyrillic letters to 18 Latin.
        assert notes(description="Deploys apps to Яндекс Облако and VK "
                     "Облако Сервисы платформы.") == []

    @pytest.mark.parametrize("other", ["表格を読む", "отчет", "λογος"],
                             ids=["cjk", "cyrillic", "greek"])
    def test_a_tie_of_letters_is_read_as_latin(self, other):
        # Five letters each side: the English half has no clause. One more
        # letter of the other script, and most of the text is in it.
        assert [n["kind"] for n in notes(description="Parse " + other)] == [
            triggerlint.NO_WHEN, triggerlint.THIN]
        assert [n["kind"] for n in notes(
            description="Parse " + other + other[-1])] == [triggerlint.THIN]

    def test_a_lone_letter_counts_like_any_other(self):
        # 5 Latin letters to 4 CJK and one Greek is a tie; a second Greek
        # letter makes the text mostly another script.
        assert [n["kind"] for n in notes(
            description="Parse 表格を読 α")] == [
            triggerlint.NO_WHEN, triggerlint.THIN]
        assert [n["kind"] for n in notes(
            description="Parse 表格を読 α β")] == [triggerlint.THIN]

    @pytest.mark.parametrize("desc", [
        "Fits α, β, γ, δ, λ, μ, σ, ω.", "Maps Й, Ц, У, К, Е, Н, Г, Ш, Щ keys."],
        ids=["greek", "cyrillic"])
    def test_symbols_that_outnumber_the_prose_are_mostly_another_script(
            self, desc):
        # A limit, pinned so it is not mistaken for coverage: 8 Greek
        # letters to 4 Latin, and 9 Cyrillic to 8, are mostly another script
        # whether they are words or symbols, so no when-clause note.
        assert notes(description=desc) == []

    def test_a_combining_mark_is_not_a_letter(self):
        # "q̃q": NFKC has no q̃ to compose, so the tilde stays a mark, and a
        # mark is not a letter: 7 Latin letters, which tie with 7 CJK and
        # lose to 8.
        assert [n["kind"] for n in notes(
            description="Parse q̃q 表格を読む読む")] == [
            triggerlint.NO_WHEN, triggerlint.THIN]
        assert [n["kind"] for n in notes(
            description="Parse q̃q 表格を読む読むむ")] == [
            triggerlint.THIN]

    @pytest.mark.parametrize("text, letters", [
        ("Prüft Änderungen", (15, 0, 0)),   # Latin-1 Supplement
        ("Kiểm thử", (7, 0, 0)),            # Latin Extended Additional
        ("ʃə ðə", (4, 0, 0)),               # IPA: named LATIN, past 024F
        ("ﬁle ｆｌａｇｓ", (8, 0, 0)),     # ﬁ is one Latin letter
        ("ﬄ", (1, 0, 0)),                   # ffl too
        ("𝐩𝐮𝐥𝐥", (4, 0, 0)),                 # mathematical bold: Latin
        ("ｶﾀｶﾅ", (0, 4, 0)),               # halfwidth Katakana: CJK
        ("ｶﾞ", (0, 2, 0)),                 # its voiced mark folds to no
                                            # letter: CJK by its own block
        ("ﷺ", (0, 0, 1)),                   # one Arabic letter, not 15
        ("ﹰ", (0, 0, 1)),                   # folds to a space and a mark:
                                            # Arabic by its own name
        ("・・・゠〜。", (0, 0, 0)),         # CJK punctuation: no letters
        ("Обработка PDF", (3, 0, 9)),
        ("PDF 工具", (3, 2, 0)),
        ("α β x 工", (1, 1, 2)),             # a lone letter counts
        ("Ω µs", (1, 0, 2)),                # µ folds to the Greek μ
        ("q̃q", (2, 0, 0)),            # the tilde is a mark
        ("हिन्दी", (0, 0, 3)),               # ह न द; the rest are marks
        ("２０２４ 2.0", (0, 0, 0))],          # digits are not letters
        ids=["de", "vi", "ipa", "ligature", "ligature-3", "math-bold",
             "halfwidth-kana", "halfwidth-voiced", "honorific",
             "arabic-isolated-mark", "cjk-punctuation", "ru", "zh", "lone",
             "micro", "mark", "hi", "digits"])
    def test_the_letter_count(self, text, letters):
        assert triggerlint._letters(text) == letters

    def test_each_character_counts_once_after_its_script_is_found(self):
        # NFKC only says which script a character belongs to: ﷺ folds to
        # fifteen Arabic letters and is one, ﬃ to three Latin ones and is
        # one.
        assert len(unicodedata.normalize("NFKC", "ﷺ")) == 18
        assert triggerlint._letters("ﷺ ﬃ") == (1, 0, 1)

    def test_cjk_characters_count_one_letter_each(self):
        # "pdf" against 2, 3 and 4 characters: a tie is Latin.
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
    def test_digits_are_not_letters(self, version):
        # "pdf" and a number against 3 CJK letters is a tie, so it is noted;
        # against 4 it is mostly CJK. The digits count on neither side,
        # fullwidth ones included.
        assert [n["kind"] for n in notes(
            description="PDF %s 处理工" % version)] == [
            triggerlint.NO_WHEN, triggerlint.THIN]
        assert [n["kind"] for n in notes(
            description="PDF %s 处理工具" % version)] == [triggerlint.THIN]

    def test_latin_script_in_another_language_is_read_as_english(self):
        # A limit, pinned so it is not mistaken for coverage: "cuando" is not
        # a clause WHEN knows.
        assert notes(description="Revisa solicitudes de cambio y señala "
                     "problemas en el diff. Úsalo cuando el usuario abra un "
                     "pull request.") == [note(triggerlint.NO_WHEN, NO_WHEN)]


def _fullwidth(text: str) -> str:
    """``text`` with each ASCII letter in its fullwidth form."""
    return "".join(chr(ord(c) + 0xfee0) if c.isascii() and c.isalpha()
                   else c for c in text)


#: English prose with no when-clause, with other letters in it, and those
#: letters no more than the Latin ones: each is read as English, as on main.
LATIN_MAJORITY = {
    # Symbols, ligatures and fullwidth forms, one letter per character.
    "greek": "Computes α, β, γ, δ, ε, ζ, η, θ risk statistics for equity "
             "portfolios.",
    "greek-math": "Fits α, β, γ, δ, λ, μ, σ, ω parameters of GARCH "
                  "volatility models.",
    "ligature8": "Parses ﬁle ﬂags from conﬁg ﬁles, oﬄine proﬁles, workﬂow "
                 "deﬁnitions and ﬁnal outputs.",
    "fullwidth8": _fullwidth("Reviews pull requests and flags risky diffs in "
                             "backend service code."),
    "fullwidth-ligature": _fullwidth(
        "Checks config files and flags stale workflow definitions in "
        "repos.").replace("ｆｉ", "ﬁ"),
    # ﷺ folds to fifteen Arabic letters, and is one.
    "ar-honorific4": "Adds ﷺ ﷺ ﷺ ﷺ after names in hadith exports and sermon "
                     "notes.",
    # Forty ・ are punctuation, not letters: 29 Latin letters to none.
    "cjk-bullets": "Tidies " + "・" * 40 + " bullet menus for docs pages.",
    # Quoted CJK strings: 34 CJK letters to 36 Latin at the most.
    "i18n-ja": "Translates UI strings into Japanese, e.g. 設定を保存しました "
               "and ファイルが見つかりません.",
    "i18n-zh": "Checks Chinese copy such as 欢迎使用我们的产品请先登录您的账户 "
               "for tone.",
    "i18n-ja-longer": "Translates UI strings into Japanese, e.g. 設定を保存し"
                      "ました, ファイルが見つかりません and 接続できません.",
    "i18n-ja3": "Translates UI strings into Japanese, e.g. 設定を保存しました, "
                "ファイルが見つかりません and 接続がタイムアウトしました.",
    "i18n-ko": "Reviews Korean release notes such as 새 버전이 출시되었습니다 "
               "for tone.",
    # CJK nouns that hold, or are, a CJK when-form: 触发器 ("a trigger"),
    # 場合 ("case"), 使用时段 ("usage period", 使用时), 定时触发器 ("timer
    # trigger", 时触发), 实时使用量 ("real-time usage", 时使用), 場合によって
    # ("depending on the case", 場合に).
    "en-marker-zh": "Explains database 触发器 objects and their firing order "
                    "in PostgreSQL schemas for backend developers.",
    "en-marker-ja": "Documents the Japanese grammar noun 場合 and its usage "
                    "patterns for learners writing business emails.",
    "zh-nouns": "Explains 数据库触发器 objects, 存储过程 and views.",
    "ja-nouns": "Teaches 場合 and 時間 as nouns, with 例文 for business email "
                "learners.",
    "zh-usage-time": "Tracks iOS and Android 应用使用时间 per user and per "
                     "day.",
    "zh-usage-period": "Exports 使用时段 and 使用频率 reports per tenant for "
                       "billing analysts.",
    "zh-timer-trigger": "Configures Azure Functions 定时触发器 and 队列触发器 "
                        "bindings, retries and logging.",
    "zh-realtime-usage": "Shows 实时使用量 and 剩余配额 dashboards for cloud "
                         "GPU quota planning teams.",
    "ja-depending": "Explains the phrase 場合によって in business Japanese "
                    "for language learners.",
    # A CJK when-form quoted in English prose.
    "zh-quoted-form": "Explains how Chinese copywriters phrase 需要时使用 on "
                      "product pages for international marketing teams.",
    "ja-quoted-form": "Shows learners how the phrase 書く場合は is used in "
                      "formal Japanese business correspondence and email "
                      "etiquette.",
    "quoted-ja-when": "Translates UI strings, e.g. 保存する場合は確認してくだ"
                      "さい, for mobile apps and websites.",
}


class TestLatinMajority:
    """Where the Latin letters are at least as many as all the others, each
    character counted once, the text is read as English and WHEN alone
    decides: what main read, with "Use this skill for/to" added. No other
    script's letters, no CJK form and no fold can tip it."""

    @pytest.mark.parametrize("name", list(LATIN_MAJORITY))
    def test_is_noted(self, name):
        desc = LATIN_MAJORITY[name]
        latin, cjk, other = triggerlint._letters(desc)
        assert latin >= cjk + other, desc
        assert notes(description=desc) == [note(triggerlint.NO_WHEN, NO_WHEN)]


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
