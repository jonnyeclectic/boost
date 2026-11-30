#!/usr/bin/env python3
# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Where a test cell's time goes: a pytest junit report as a step summary.

    python3 scripts/test_time_summary.py junit.xml | tee -a "$GITHUB_STEP_SUMMARY"

Every ``tests`` cell runs the suite with ``--junitxml`` and pipes this into its
step summary (and, through ``tee``, its log: step summaries have no REST
endpoint). The slowest single tests are already in ``--durations=30``; what
that list cannot show is a cost spread thin -- hundreds of fixture setups at a
fraction of a second each -- so this reports totals: per tier, then every file
ranked by the summed ``time`` of its testcases.

A testcase's ``time`` is setup + call + teardown, and under xdist the cases
run on several workers at once, so the total is worker time, not the step's
wall clock. The summary says so, so no reader takes one for the other.

It runs under ``if: always()`` in required cells and must never redden one:
the pytest step has already decided the job. A missing or unparsable report
prints one line and exits 0, and stdout is forced to UTF-8 because Windows
Python writes a pipe in cp1252.
"""
from __future__ import annotations

import contextlib
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

#: The tiers reported, in order; a file under neither is ``other``.
TIERS = ("tests/unit", "tests/functional")
OTHER = "other"
#: Files in the open table; the rest are folded into a ``<details>`` block.
TOP = 20


def module_file(dotted: str) -> str:
    """``tests.unit.test_store.TestX`` -> ``tests/unit/test_store.py``.

    The components up to and including the first that starts with ``test_``
    are the module; anything after is a class (or a nested one). A path with
    no such component is returned joined as it is, without a suffix, rather
    than guessed at.
    """
    parts = dotted.split(".")
    for i, part in enumerate(parts):
        if part.startswith("test_"):
            return "/".join(parts[: i + 1]) + ".py"
    return "/".join(parts)


def tier_of(path: str) -> str:
    for tier in TIERS:
        if path.startswith(tier + "/"):
            return tier
    return OTHER


def _seconds(value: str | None) -> float:
    try:
        return float(value or 0)
    except ValueError:
        return 0.0


def _share(part: float, whole: float) -> str:
    return "%.1f%%" % (100.0 * part / whole if whole else 0.0)


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def _file_table(rows: list[tuple[str, float, int]], start: int, total: float) -> list[str]:
    out = ["| # | File | Seconds | Share | Tests |",
           "| ---: | --- | ---: | ---: | ---: |"]
    for n, (path, secs, count) in enumerate(rows, start):
        out.append("| %d | %s | %.1f | %s | %d |"
                   % (n, _cell(path), secs, _share(secs, total), count))
    return out


def summarise(junit_xml: Path) -> str:
    """The report as Markdown: per-tier totals, then every file by summed time."""
    # stdlib only, so no defusedxml: the file is the report pytest wrote on
    # this runner a step earlier, not input from anywhere else.
    root = ET.parse(junit_xml).getroot()  # noqa: S314
    seconds: dict[str, float] = defaultdict(float)
    counts: dict[str, int] = defaultdict(int)
    for case in root.iter("testcase"):
        # A collection-level skip or error has no class: pytest writes an
        # empty classname and the dotted module as the testcase's name.
        path = module_file(case.get("classname") or case.get("name") or "")
        seconds[path] += _seconds(case.get("time"))
        counts[path] += 1

    total = sum(seconds.values())
    tier_secs: dict[str, float] = defaultdict(float)
    tier_counts: dict[str, int] = defaultdict(int)
    for path, secs in seconds.items():
        tier_secs[tier_of(path)] += secs
        tier_counts[tier_of(path)] += counts[path]

    lines = ["### Test time", "",
             "%d testcases in %d files, **%.1f s** of summed testcase time "
             "(setup + call + teardown, added up across xdist workers: "
             "not the step's wall clock)." % (sum(counts.values()), len(seconds), total),
             "",
             "| Tier | Seconds | Share | Tests |",
             "| --- | ---: | ---: | ---: |"]
    lines += ["| %s | %.1f | %s | %d |" % (tier, tier_secs[tier],
                                          _share(tier_secs[tier], total), tier_counts[tier])
              for tier in (*TIERS, OTHER)]

    ranked = sorted(((path, secs, counts[path]) for path, secs in seconds.items()),
                    key=lambda row: (-row[1], row[0]))
    lines += ["", "#### Slowest files (top %d of %d)" % (min(TOP, len(ranked)), len(ranked)), ""]
    lines += _file_table(ranked[:TOP], 1, total)
    rest = ranked[TOP:]
    if rest:
        # The blank line after </summary> is what makes GitHub render the
        # table inside the block rather than print its pipes.
        lines += ["", "<details><summary>The other %d files</summary>" % len(rest), ""]
        lines += _file_table(rest, TOP + 1, total)
        lines += ["", "</details>"]
    return "\n".join(lines) + "\n"


def _unavailable(exc: Exception) -> str:
    """The one line printed in place of the summary."""
    reason = " ".join(("%s: %s" % (type(exc).__name__, exc)).split())
    return "test time summary unavailable (%s)\n" % reason


def main(argv: list[str] | None = None) -> int:
    """Print the summary, or one line saying why there is none. Always 0."""
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    with contextlib.suppress(Exception):    # a stream that cannot is written as is
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    args = sys.argv[1:] if argv is None else argv
    try:
        if not args:
            raise ValueError("no junit report named")
        text = summarise(Path(args[0]))
    except Exception as exc:
        text = _unavailable(exc)
    try:
        sys.stdout.write(text)
    except Exception as exc:
        with contextlib.suppress(Exception):    # a closed stdout: nowhere to say it
            sys.stdout.write(_unavailable(exc))
    with contextlib.suppress(Exception):
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
