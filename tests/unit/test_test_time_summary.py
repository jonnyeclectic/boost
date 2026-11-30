# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: scripts/test_time_summary.py -- where a test cell's time goes.

Every ``tests`` cell writes a junit report and this script turns it into the
cell's step summary: per-tier totals, then every file ranked by summed time.
The step runs under ``if: always()`` in required cells, so a missing,
truncated or oddly encoded report must still end in one line and exit 0 --
the pytest step already decided the job.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "test_time_summary.py"
spec = importlib.util.spec_from_file_location("test_time_summary", SCRIPT)
assert spec is not None and spec.loader is not None
tts = importlib.util.module_from_spec(spec)
sys.modules["test_time_summary"] = tts
spec.loader.exec_module(tts)


def _report(tmp_path: Path, cases: list[tuple[str, str, str]]) -> Path:
    """A pytest junit report holding ``(classname, name, time)`` testcases."""
    body = "".join('<testcase classname="%s" name="%s" time="%s" />' % case
                   for case in cases)
    path = tmp_path / "junit.xml"
    path.write_text('<?xml version="1.0" encoding="utf-8"?>'
                    '<testsuites name="pytest tests"><testsuite name="pytest" '
                    'tests="%d">%s</testsuite></testsuites>' % (len(cases), body),
                    encoding="utf-8")
    return path


def _rows(markdown: str) -> list[list[str]]:
    """The body rows of every Markdown table, as stripped cells."""
    out = []
    for line in markdown.splitlines():
        if not line.startswith("|") or set(line) <= set("|-: "):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cells[0] in ("Tier", "#"):
            continue
        out.append(cells)
    return out


def _tier(markdown: str, name: str) -> list[str]:
    rows = [r for r in _rows(markdown) if r[0] == name]
    assert len(rows) == 1, (name, markdown)
    return rows[0]


def _files(markdown: str) -> list[str]:
    """File names in ranked order, from every file table."""
    return [r[1] for r in _rows(markdown) if r[0].isdigit()]


def test_totals_split_unit_and_functional(tmp_path):
    report = _report(tmp_path, [
        ("tests.unit.test_a", "test_one", "3.000"),
        ("tests.unit.test_b", "test_two", "1.000"),
        ("tests.functional.test_c", "test_three", "4.000"),
        ("tests.langchain.test_d", "test_four", "2.000"),
    ])
    md = tts.summarise(report)
    assert _tier(md, "tests/unit") == ["tests/unit", "4.0", "40.0%", "2"]
    assert _tier(md, "tests/functional") == ["tests/functional", "4.0", "40.0%", "1"]
    assert _tier(md, "other") == ["other", "2.0", "20.0%", "1"]
    assert "10.0 s" in md
    # Summed across xdist workers, so it is not the step's wall clock, and
    # the summary must not let a reader take it for one.
    assert "wall" in md


def test_files_are_ranked_by_summed_time(tmp_path):
    # Many cheap tests outrank one slow one: the cost being looked for is
    # spread thin (fixture setups), not concentrated in a single test.
    cases = [("tests.unit.test_many", "test_%d" % i, "0.500") for i in range(10)]
    cases.append(("tests.unit.test_slow", "test_one", "4.000"))
    cases += [("tests.functional.test_f%02d" % i, "test_x", "%d.000" % (i % 3))
              for i in range(22)]
    md = tts.summarise(_report(tmp_path, cases))
    files = _files(md)
    assert files[:2] == ["tests/unit/test_many.py", "tests/unit/test_slow.py"]
    # Every file exactly once, numbered on, the slowest first, ties by name.
    ranked = [r for r in _rows(md) if r[0].isdigit()]
    assert [r[0] for r in ranked] == [str(n) for n in range(1, 25)]
    assert len(set(files)) == 24
    keys = [(-float(r[2]), r[1]) for r in ranked]
    assert keys == sorted(keys)
    assert ranked[0] == ["1", "tests/unit/test_many.py", "5.0", "16.7%", "10"]
    # The 20 largest in the open table, the rest folded away -- with the blank
    # line GitHub needs after </summary> to render the table inside it.
    head, _, folded = md.partition("<details>")
    assert len(_files(head)) == 20 and len(_files(folded)) == 4
    assert "</summary>\n\n|" in folded and folded.rstrip().endswith("</details>")


def test_a_class_method_maps_to_its_module_file(tmp_path):
    md = tts.summarise(_report(tmp_path, [
        ("tests.unit.test_store.TestX", "test_one", "1.000"),
        ("tests.unit.test_store.TestX.TestNested", "test_two", "2.000"),
        ("tests.unit.test_store", "test_three", "3.000"),
    ]))
    assert _files(md) == ["tests/unit/test_store.py"]
    assert [r for r in _rows(md) if r[0].isdigit()] == [
        ["1", "tests/unit/test_store.py", "6.0", "100.0%", "3"]]


def test_a_collection_level_skip_maps_by_its_name(tmp_path):
    # A module-level importorskip or a collection error has no class: pytest
    # writes `classname=""` and the dotted module as the testcase's name.
    md = tts.summarise(_report(tmp_path, [
        ("", "tests.unit.test_optional", "0.500"),
        ("tests.functional.test_cli", "test_one", "1.500"),
    ]))
    assert sorted(_files(md)) == ["tests/functional/test_cli.py",
                                  "tests/unit/test_optional.py"]
    assert _tier(md, "tests/unit") == ["tests/unit", "0.5", "25.0%", "1"]
    assert _tier(md, "other") == ["other", "0.0", "0.0%", "0"]


def test_a_missing_report_prints_one_line_and_exits_0(tmp_path, capsys):
    assert tts.main([str(tmp_path / "absent.xml")]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1 and lines[0].strip()
    # No argument at all is the same answer, never a traceback.
    assert tts.main([]) == 0
    assert len(capsys.readouterr().out.splitlines()) == 1


def test_an_unparsable_report_prints_one_line_and_exits_0(tmp_path, capsys):
    whole = _report(tmp_path, [("tests.unit.test_a", "test_one", "1.000")])
    text = whole.read_text(encoding="utf-8")
    for broken in (text[: len(text) // 2], "", "not xml at all"):
        whole.write_text(broken, encoding="utf-8")
        assert tts.main([str(whole)]) == 0
        lines = capsys.readouterr().out.splitlines()
        assert len(lines) == 1 and lines[0].strip(), broken


def test_output_is_utf8_safe(tmp_path):
    # Windows Python writes a pipe in cp1252, which cannot encode this name;
    # without the reconfigure the table is lost to a UnicodeEncodeError.
    report = _report(tmp_path, [("tests.unit.test_日本語", "test_one", "1.000")])
    env = dict(os.environ, PYTHONIOENCODING="cp1252")
    proc = subprocess.run([sys.executable, str(SCRIPT), str(report)], capture_output=True,
                          env=env, check=False, stdin=subprocess.DEVNULL, timeout=60)
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout.decode("utf-8")
    assert "tests/unit/test_日本語.py" in out
    assert _tier(out, "tests/unit")[1] == "1.0"
