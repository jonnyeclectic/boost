# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost lint --triggers`: the CLI over `core.triggerlint`.

The notes are opt-in, so the first class pins the default path byte for
byte — stdout, stderr and exit code — against what `boost lint` printed
before the flag existed, on skills that draw every note once it is given.
"""
from __future__ import annotations

import json
import os

import pytest

from boost_cli.core import paths

#: 1,540 characters of plain words with no when-clause in them.
LONG = ("Keeps long meeting notes tidy, splits them into sections, adds "
        "headings, links action items to owners and dates. " * 14)[:1540]
BODY = ("# Notes\n\n## Steps\n1. Read the input file.\n2. Split it into "
        "sections by heading.\n3. Write each section back out with its "
        "action items listed under it.\n\n```\nexample\n```\n")


def _skills(root):
    """Two skills that, between them, draw every `--triggers` note."""
    short = root / "pdf-tools"
    short.mkdir()
    (short / "SKILL.md").write_text(
        "---\nname: pdf-tools\ndescription: PDF tools. You must use it.\n"
        "version: 1.0.0\n---\n" + BODY, encoding="utf-8")
    long = root / "long-notes"
    long.mkdir()
    (long / "SKILL.md").write_text(
        "---\nname: long-notes\ndescription: %s\nwhen_to_use: Use when the "
        "user asks to tidy notes.\nversion: 1.0.0\n---\n%s" % (LONG, BODY),
        encoding="utf-8")
    return short, long


_PDF_ROW = ('{"name": "pdf-tools", "score": 75, "notes": ["description is '
            'thin (<40 chars)", "body is short (<200 chars)"], "errors": [], '
            '"path": "<TMP>/pdf-tools"}')
_LONG_ROW = ('{"name": "long-notes", "score": 70, "notes": ["description '
             'exceeds 1024 chars \\u2014 agent hosts truncate it", "body is '
             'short (<200 chars)"], "errors": [], "path": "<TMP>/long-notes"}')
_TWO_TEXT = ("  pdf-tools   75/100\n"
             "    description is thin (<40 chars)\n"
             "    body is short (<200 chars)\n"
             "  long-notes  70/100\n"
             "    description exceeds 1024 chars — agent hosts truncate it\n"
             "    body is short (<200 chars)\n")


def _tap_row(name, score, notes):
    return ('{"name": "%s", "score": %d, "notes": %s, "errors": [], "path": '
            '"<REPOS>/fixture-tap/skills/%s"}' % (name, score,
                                                  json.dumps(notes), name))


_TAP_TEXT = ("  brainstorming     95/100\n"
             "  commit-messages   95/100\n"
             "  cowboy-coding     80/100\n"
             "    body is short (<200 chars)\n"
             "  jira-integration  90/100\n"
             "    description is thin (<40 chars)\n"
             "  tdd-workflow      95/100\n"
             "  ✓ 5 skills pass lint (min 40)\n")
_TAP_JSON = ('{"min": 40, "skills": [%s], "skipped": [], "failed": 0}\n'
             % ", ".join([
                 _tap_row("brainstorming", 95, []),
                 _tap_row("commit-messages", 95, []),
                 _tap_row("cowboy-coding", 80, ["body is short (<200 chars)"]),
                 _tap_row("jira-integration", 90,
                          ["description is thin (<40 chars)"]),
                 _tap_row("tdd-workflow", 95, [])]))
_SPEC_TEXT = ("  pdf-tools  75/100\n"
              "    description is thin (<40 chars)\n"
              "    body is short (<200 chars)\n"
              "    `version` is not an Agent Skills field — the spec keeps it "
              "under `metadata`, as `metadata.version`\n"
              "  ✓ 1 skill passes lint (min 40)\n")

#: `boost lint` before `--triggers` existed: (argv, exit code, stdout).
#: <TMP> stands for the test's tmp dir, <REPOS> for boost's clone dir.
#: `--t` and `--s` were unique prefixes of `--tap` and `--spec` then, and
#: argparse accepts a unique prefix, so they are pinned as well.
BASE = [
    (("--tap", "fixture-tap"), 0, _TAP_TEXT),
    (("--t", "fixture-tap"), 0, _TAP_TEXT),
    (("--tap", "fixture-tap", "--json"), 0, _TAP_JSON),
    (("--t=fixture-tap", "--json"), 0, _TAP_JSON),
    (("<TMP>/pdf-tools", "<TMP>/long-notes"), 0,
     _TWO_TEXT + "  ✓ 2 skills pass lint (min 40)\n"),
    (("<TMP>/pdf-tools", "<TMP>/long-notes", "--json"), 0,
     '{"min": 40, "skills": [%s, %s], "skipped": [], "failed": 0}\n'
     % (_PDF_ROW, _LONG_ROW)),
    (("<TMP>/pdf-tools", "<TMP>/long-notes", "--min", "90"), 1,
     _TWO_TEXT + "  ! 2 of 2 skills below 90 or with errors\n"),
    (("<TMP>/pdf-tools", "<TMP>/long-notes", "--min", "90", "--json"), 1,
     '{"min": 90, "skills": [%s, %s], "skipped": [], "failed": 2}\n'
     % (_PDF_ROW, _LONG_ROW)),
    (("<TMP>/pdf-tools", "--spec"), 0, _SPEC_TEXT),
    (("<TMP>/pdf-tools", "--s"), 0, _SPEC_TEXT),
]


def _run(boost, tmp_path, argv, expect):
    """`boost lint argv`, with the placeholders put back in the argv and
    taken out of stdout.

    A path in --json is JSON-escaped, so on Windows each ``\\`` in it is
    doubled; both spellings are swapped out, then each doubled separator
    below the placeholder is written as ``/``. No pinned line holds a
    doubled backslash of its own (``\\u2014`` is one, and is left alone).
    """
    r = boost("lint", *[a.replace("<TMP>/", str(tmp_path) + os.sep)
                        for a in argv], expect=expect)
    out = r.out
    for real, mark in ((paths.repos_dir(), "<REPOS>"), (tmp_path, "<TMP>")):
        out = out.replace(json.dumps(str(real))[1:-1], mark)
        out = out.replace(str(real), mark)
    if os.sep == "\\":
        out = out.replace("\\\\", "/")
    r.out = out
    return r


class TestTheDefaultPathIsUnchanged:
    @pytest.mark.parametrize("argv, rc, out", BASE,
                             ids=[" ".join(a) for a, _, _ in BASE])
    def test_byte_for_byte(self, boost, tapped, tmp_path, argv, rc, out):
        _skills(tmp_path)
        r = _run(boost, tmp_path, argv, rc)
        assert r.out == out
        assert r.err == ""

    @pytest.mark.parametrize("argv, err", [
        (("--s=1",), "Error: argument --spec: ignored explicit argument '1'"),
        (("--t=",), "Error: argument --tap: must not be empty"),
        (("--min", "--t"), "Error: argument --min: expected one argument"),
    ])
    def test_a_prefix_misused_names_the_option_it_always_did(
            self, boost, sandbox, argv, err):
        # The usage line under it lists the new flags; the error does not
        # change.
        r = boost("lint", *argv, expect=2)
        assert (r.out, r.err.splitlines()[0]) == ("", err)

    @pytest.mark.parametrize("argv, out", [
        ((), "  ○ no skills installed\n  → boost install <skill> to start\n"),
        (("--json",), '{"min": 40, "skills": [], "skipped": [], '
                      '"failed": 0}\n')])
    def test_with_nothing_to_lint(self, boost, sandbox, argv, out):
        r = boost("lint", *argv)
        assert (r.out, r.err) == (out, "")


NO_WHEN = 'no when-clause ("Use when ...") — an agent may never pick it'
PDF_TRIGGERS = [
    {"kind": "no-when-clause", "note": NO_WHEN},
    {"kind": "thin-description",
     "note": "description has 2 content words, fewer than 8 — say more "
             "about what it does"},
    {"kind": "selection-pushing",
     "note": '"must use it" can make an agent pick it for requests it does '
             'not fit — drop those words and let a when-clause decide'}]
LONG_TRIGGERS = [
    {"kind": "when-clause-cut",
     "note": "when-clause starts at character 1542, past the 1536 Claude "
             "Code shows — move it earlier"}]


class TestTriggers:
    def test_each_note_prints_under_its_skill(self, boost, sandbox,
                                              tmp_path):
        _skills(tmp_path)
        r = _run(boost, tmp_path, ("<TMP>/pdf-tools", "<TMP>/long-notes",
                                   "--triggers"), 0)
        assert r.out.splitlines() == [
            "  pdf-tools   75/100",
            "    description is thin (<40 chars)",
            "    body is short (<200 chars)",
            *("    " + t["note"] for t in PDF_TRIGGERS),
            "  long-notes  70/100",
            "    description exceeds 1024 chars — agent hosts truncate it",
            "    body is short (<200 chars)",
            *("    " + t["note"] for t in LONG_TRIGGERS),
            "  ✓ 2 skills pass lint (min 40)"]
        assert r.err == ""

    def test_json_adds_a_triggers_array_to_each_row(self, boost, sandbox,
                                                    tmp_path):
        _skills(tmp_path)
        r = _run(boost, tmp_path, ("<TMP>/pdf-tools", "<TMP>/long-notes",
                                   "--triggers", "--json"), 0)
        doc = json.loads(r.out)
        assert [list(row) for row in doc["skills"]] == [
            ["name", "score", "notes", "errors", "path", "triggers"]] * 2
        assert [row["triggers"] for row in doc["skills"]] == [
            PDF_TRIGGERS, LONG_TRIGGERS]
        # Everything else is what the default path reports.
        for row in doc["skills"]:
            del row["triggers"]
        assert doc == json.loads('{"min": 40, "skills": [%s, %s], '
                                 '"skipped": [], "failed": 0}'
                                 % (_PDF_ROW, _LONG_ROW))

    def test_strict_fails_a_skill_with_notes(self, boost, sandbox, tmp_path):
        _skills(tmp_path)
        r = _run(boost, tmp_path, ("<TMP>/pdf-tools", "<TMP>/long-notes",
                                   "--triggers", "--strict"), 1)
        assert r.out.splitlines()[-1] == (
            "  ! 2 of 2 skills below 40, with errors or with trigger notes")
        doc = json.loads(_run(boost, tmp_path, (
            "<TMP>/pdf-tools", "--triggers", "--strict", "--json"), 1).out)
        assert doc["failed"] == 1
        assert doc["skills"][0]["triggers"] == PDF_TRIGGERS

    def test_strict_labels_the_notes_that_fail_it(self, boost, sandbox,
                                                  tmp_path):
        # Each trigger note is a reason the run fails, so it says so; the
        # score's "description is thin" goes where the trigger note gives
        # the same advice.
        _skills(tmp_path)
        r = _run(boost, tmp_path, ("<TMP>/pdf-tools", "<TMP>/long-notes",
                                   "--triggers", "--strict"), 1)
        assert r.out.splitlines() == [
            "  pdf-tools   75/100",
            "    body is short (<200 chars)",
            *("    trigger: " + t["note"] for t in PDF_TRIGGERS),
            "  long-notes  70/100",
            "    description exceeds 1024 chars — agent hosts truncate it",
            "    body is short (<200 chars)",
            *("    trigger: " + t["note"] for t in LONG_TRIGGERS),
            "  ! 2 of 2 skills below 40, with errors or with trigger notes"]
        assert r.err == ""

    def test_strict_keeps_a_thin_score_note_no_trigger_note_repeats(
            self, boost, sandbox, tmp_path):
        # Eight content words in 31 characters: thin by length, not by
        # word count, so the score's note is the only one that says so.
        d = tmp_path / "acronyms"
        d.mkdir()
        (d / "SKILL.md").write_text(
            "---\nname: acronyms\ndescription: PDF OCR CSV XLS ZIP TAR GIT "
            "SSH\nversion: 1.0.0\n---\n" + BODY, encoding="utf-8")
        r = boost("lint", str(d), "--triggers", "--strict", expect=1)
        assert r.out.splitlines() == [
            "  acronyms  75/100",
            "    description is thin (<40 chars)",
            "    body is short (<200 chars)",
            "    trigger: " + NO_WHEN,
            "  ! 1 of 1 skill below 40, with errors or with trigger notes"]

    def test_strict_paints_trigger_notes_in_the_warn_role(
            self, boost, sandbox, tmp_path, monkeypatch):
        from boost_cli.core import output
        monkeypatch.setenv("BOOST_COLOR", "always")
        _skills(tmp_path)
        lines = boost("lint", str(tmp_path / "long-notes"), "--triggers",
                      "--strict", expect=1).out.splitlines()
        note = "trigger: " + LONG_TRIGGERS[0]["note"]
        assert "    " + output.role(note, "warn") in lines
        assert "    " + output.role("body is short (<200 chars)",
                                    "muted") in lines
        # Without --strict nothing fails on them: muted, as before.
        lines = boost("lint", str(tmp_path / "long-notes"),
                      "--triggers").out.splitlines()
        assert "    " + output.role(LONG_TRIGGERS[0]["note"],
                                    "muted") in lines

    def test_strict_passes_a_skill_without_notes(self, boost, sandbox,
                                                 tmp_path):
        d = tmp_path / "pdf-forms"
        d.mkdir()
        (d / "SKILL.md").write_text(
            "---\nname: pdf-forms\ndescription: Extract text and tables from "
            "PDF files. Use when the user asks to read or fill a PDF form.\n"
            "version: 1.0.0\n---\n" + BODY, encoding="utf-8")
        r = boost("lint", str(d), "--triggers", "--strict")
        assert r.out.splitlines() == ["  pdf-forms  80/100",
                                      "    body is short (<200 chars)",
                                      "  ✓ 1 skill passes lint (min 40)"]
        doc = json.loads(boost("lint", str(d), "--triggers", "--strict",
                               "--json").out)
        assert (doc["failed"], doc["skills"][0]["triggers"]) == (0, [])

    @pytest.mark.parametrize("desc", [
        "Computes α, β, γ, δ, ε, ζ, η, θ risk statistics for equity "
        "portfolios.",
        "Parses ﬁle ﬂags from conﬁg ﬁles, oﬄine proﬁles, workﬂow "
        "deﬁnitions and ﬁnal outputs.",
        "".join(chr(ord(c) + 0xfee0) if c.isalpha() else c for c in
                "Reviews pull requests and flags risky diffs in backend "
                "service code."),
        "Translates UI strings into Japanese, e.g. 設定を保存しました and "
        "ファイルが見つかりません.",
        "Explains database 触发器 objects and their firing order in "
        "PostgreSQL schemas for backend developers.",
        "Documents the Japanese grammar noun 場合 and its usage patterns for "
        "learners writing business emails.",
        "Fits α, β, γ, δ, λ, μ, σ, ω parameters of GARCH volatility models.",
        "Checks Chinese copy such as 欢迎使用我们的产品请先登录您的账户 for "
        "tone.",
        "Exports 使用时段 and 使用频率 reports per tenant for billing "
        "analysts.",
        "Configures Azure Functions 定时触发器 and 队列触发器 bindings, "
        "retries and logging.",
        "Shows 实时使用量 and 剩余配额 dashboards for cloud GPU quota planning "
        "teams.",
        "Explains the phrase 場合によって in business Japanese for language "
        "learners.",
        "Adds ﷺ ﷺ ﷺ ﷺ after names in hadith exports and sermon notes.",
        "Translates UI strings, e.g. 保存する場合は確認してください, for mobile "
        "apps and websites.",
        "Tidies " + "・" * 40 + " bullet menus for docs pages."],
        ids=["greek", "ligature", "fullwidth", "i18n-ja", "en-marker-zh",
             "en-marker-ja", "greek-math", "i18n-zh", "zh-usage-period",
             "zh-timer-trigger", "zh-realtime-usage", "ja-depending",
             "ar-honorific4", "quoted-ja-when", "cjk-bullets"])
    def test_strict_fails_english_with_other_letters_in_it(
            self, boost, sandbox, tmp_path, desc):
        # English prose that has no when-clause, whatever other letters it
        # holds: noted, and --strict fails on it.
        d = tmp_path / "english"
        d.mkdir()
        (d / "SKILL.md").write_text(
            "---\nname: english\ndescription: %s\nversion: 1.0.0\n---\n%s"
            % (desc, BODY), encoding="utf-8")
        r = boost("lint", str(d), "--triggers", "--strict", expect=1)
        assert r.out.splitlines() == [
            "  english  80/100", "    body is short (<200 chars)",
            "    trigger: " + PDF_TRIGGERS[0]["note"],
            "  ! 1 of 1 skill below 40, with errors or with trigger notes"]

    def test_strict_fails_a_cjk_when_clause_among_latin_names(
            self, boost, sandbox, tmp_path):
        # zhaoxuya520/reverse-skill dotnet-reverse, verbatim: 22% of its
        # letters are CJK, so it is read as English, as on main, and its
        # when-clause, 时使用, is not read.
        d = tmp_path / "dotnet-reverse"
        d.mkdir()
        (d / "SKILL.md").write_text(
            "---\nname: dotnet-reverse\ndescription: .NET / C# 二进制逆向。"
            "当目标是 .NET assembly（PE 头含 CLR、.exe/.dll 托管程序）、C# "
            "编译产物（含 NativeAOT）、红队 Sharp* 工具（Rubeus / SharpHound "
            "/ SharpHound 等）、.NET 混淆程序（ConfuserEx / SmartAssembly / "
            "Babel / Eazfuscator）、.NET loader / info-stealer / 套壳 "
            "malware 时使用。优先用 dnSpyEx + de4dot，需要 AI 直接操作时联动 "
            "dnSpy MCP。不用于纯 native 二进制（走 reverse-engineering / "
            "ida-reverse）。\nversion: 1.0.0\n---\n" + BODY,
            encoding="utf-8")
        r = boost("lint", str(d), "--triggers", "--strict", expect=1)
        assert r.out.splitlines() == [
            "  dotnet-reverse  80/100", "    body is short (<200 chars)",
            "    trigger: " + PDF_TRIGGERS[0]["note"],
            "  ! 1 of 1 skill below 40, with errors or with trigger notes"]

    @pytest.mark.parametrize("desc", [
        "プルリクエストをレビューし、差分の問題点を指摘します。ユーザーがプル"
        "リクエストを開いたときに使用してください。",
        "풀 리퀘스트를 검토하고 변경 사항의 문제를 지적합니다. 사용자가 풀 "
        "리퀘스트를 열 때 사용하세요."], ids=["ja", "ko"])
    def test_strict_passes_cjk_text(self, boost, sandbox, tmp_path, desc):
        # Most of its letters are CJK: neither thin by character count nor
        # noted for a when-clause WHEN cannot read.
        d = tmp_path / "cjk"
        d.mkdir()
        (d / "SKILL.md").write_text(
            "---\nname: cjk\ndescription: %s\nversion: 1.0.0\n---\n%s"
            % (desc, BODY), encoding="utf-8")
        r = boost("lint", str(d), "--triggers", "--strict")
        assert r.out.splitlines() == [
            "  cjk  80/100", "    body is short (<200 chars)",
            "  ✓ 1 skill passes lint (min 40)"]

    def test_strict_also_reports_a_low_score_the_same_way(
            self, boost, sandbox, tmp_path):
        _skills(tmp_path)
        r = _run(boost, tmp_path, ("<TMP>/long-notes", "--triggers",
                                   "--strict", "--min", "90"), 1)
        assert r.out.splitlines()[-1] == (
            "  ! 1 of 1 skill below 90, with errors or with trigger notes")

    def test_strict_needs_triggers(self, boost, sandbox, tmp_path):
        short, _ = _skills(tmp_path)
        r = boost("lint", str(short), "--strict", expect=2)
        assert r.out == ""
        assert r.err.splitlines()[0] == "Error: --strict needs --triggers"

    def test_over_a_tap(self, boost, tapped):
        doc = json.loads(boost("lint", "--tap", "fixture-tap", "--triggers",
                               "--json").out)
        assert {r["name"]: [t["kind"] for t in r["triggers"]]
                for r in doc["skills"]} == {
            name: ["no-when-clause", "thin-description"]
            for name in ("brainstorming", "commit-messages", "cowboy-coding",
                         "jira-integration", "tdd-workflow")}
        assert doc["failed"] == 0
        row = next(r for r in doc["skills"] if r["name"] == "cowboy-coding")
        assert row["triggers"][1]["note"] == (
            "description has 7 content words, fewer than 8 — say more "
            "about what it does")

    def test_nothing_to_lint_is_unchanged(self, boost, sandbox):
        r = boost("lint", "--json", "--triggers")
        assert r.out == ('{"min": 40, "skills": [], "skipped": [], '
                         '"failed": 0}\n')
