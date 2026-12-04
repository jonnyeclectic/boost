#!/usr/bin/env python3
# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Rewrite the corpus figures that prose quotes, after the corpus moves.

WHY. `tests/unit/test_corpus_prose.py` holds every sentence that quotes a
figure the monthly corpus refresh moves (its ``QUOTED``) and fails, naming each
one, until the sentence states the current figure. The refresh bot moved the
corpus and left those sentences alone, so every refresh pull request arrived
failing that check until a person retyped the figures by hand: #1438 went red
on nine of them. This writes them instead, so the bot's pull request states
the corpus it carries.

The templates and the figures are read from the check itself, not restated
here, so the writer and the check cannot disagree about what a sentence must
say. The check stays the authority: this writes only what it would ask for.

A sentence is rewritten only when it can be found unambiguously. Its template
is turned into a pattern whose fields match the SHAPE of a figure (a count, four
scores, four margins...), so the old figure is found wherever it sits, and
only the figures are replaced: the words around them, and any line break or
comment marker inside the sentence, are left as written. A sentence that is
missing or that matches twice is reported, not guessed at, and the exit status
is 1, so a reworded sentence goes to a person rather than to a regex.

    python3 scripts/refresh_corpus_prose.py           # rewrite in place
    python3 scripts/refresh_corpus_prose.py --check   # exit 1 if anything is stale
"""
from __future__ import annotations

import argparse
import functools
import importlib.util
import re
import string
import sys
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType

_ROOT = Path(__file__).resolve().parents[1]
_CHECK = _ROOT / "tests" / "unit" / "test_corpus_prose.py"

#: One space of a folded sentence, as it can appear in the file: a space, or a
#: line break with the indentation and comment marker the check folds away
#: (`test_corpus_prose._folded`). The line break comes first: tried second, a
#: trailing space before it would split as two separators, not one.
_SPACE = r"(?:[ \t]*\n[ \t]*(?:#[ \t]*)?| )"

_COUNT = r"(?<![\d,.])\d{1,3}(?:,\d{3})*(?![\d,])"
_SCORE = r"\d\.\d{3}"
_MARGIN = r"-?\d+\.\d%"

#: QUOTED files that their own generator writes, before this runs:
#: `eval_corpus.py --refresh` writes taps.txt's size block and
#: `build_scale_corpus.py` writes the scale list's header. They are checked
#: here, never written: two writers of one line is how a figure ends up stating
#: whichever ran last. ("{total} entries in" also matches taps.txt's sixrepo
#: line, so it could not be written unambiguously anyway.)
GENERATED = frozenset({"tests/eval/taps.txt", "tests/eval/taps-scale.txt"})

#: The shape of each field a template names. A field missing here is an error
#: rather than a guess: a new figure in QUOTED needs its shape written down.
SHAPES: Mapping[str, str] = {
    "total": _COUNT,
    "targets": _COUNT,
    "bm25": " / ".join([_SCORE] * 4),
    "natural_bm25": " / ".join([_SCORE] * 4),
    "recall": _SCORE,
    "headroom": " / ".join([_MARGIN] * 4),
    "binding": r"(?:recall@k|hit@1|MRR|nDCG@k)",
    "spread": r"\d+\.\d{2}x",
    "slack": r"-?\d+\.\d queries of \d+",
}


@functools.cache
def check() -> ModuleType:
    """`tests/unit/test_corpus_prose.py`, loaded by path for QUOTED and figures."""
    spec = importlib.util.spec_from_file_location("_corpus_prose_check", _CHECK)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load %s" % _CHECK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _spaced(pattern: str) -> str:
    return pattern.replace(" ", _SPACE)


def pattern(template: str) -> re.Pattern[str]:
    """``template``'s sentence as it may sit in a file, one group per field."""
    out = []
    for i, (literal, field, _spec, _conv) in enumerate(
            string.Formatter().parse(template)):
        out.append(_spaced(re.escape(literal).replace("\\ ", " ")))
        if field is None:
            continue
        if field not in SHAPES:
            raise KeyError("no shape for {%s}: add one to SHAPES" % field)
        out.append("(?P<f%d_%s>%s)" % (i, field, _spaced(SHAPES[field])))
    return re.compile("".join(out))


def _replace_tokens(old: str, new: str) -> str:
    """``new``'s words in ``old``'s places, keeping ``old``'s line breaks."""
    parts = re.split("(%s)" % _SPACE, old)
    words = new.split(" ")
    if len(parts[0::2]) != len(words):
        raise ValueError("%r and %r have different shapes" % (old, new))
    parts[0::2] = words
    return "".join(parts)


def rewrite(text: str, template: str,
            figures: Mapping[str, str]) -> tuple[str, str]:
    """``text`` with ``template``'s figures made current, and what happened.

    The status is ``held`` (it already says it), ``written``, ``missing`` (no
    sentence of that shape) or ``ambiguous`` (more than one). Only ``written``
    changes the text.
    """
    if template.format(**figures) in check()._folded(text):
        return text, "held"
    found = list(pattern(template).finditer(text))
    if not found:
        return text, "missing"
    if len(found) > 1:
        return text, "ambiguous"
    (m,) = found
    out, last = [], m.start()
    for name, value in m.groupdict().items():
        start, end = m.span(name)
        out.append(text[last:start])
        out.append(_replace_tokens(value, figures[name.split("_", 1)[1]]))
        last = end
    out.append(text[last:m.end()])
    return text[:m.start()] + "".join(out) + text[m.end():], "written"


def refresh(root: Path, write: bool) -> list[str]:
    """Bring every QUOTED sentence under ``root`` up to date; the problems."""
    mod = check()
    figures = mod._figures()
    problems = []
    for path in sorted({p for p, _t in mod.QUOTED}):
        f = root / path
        if not f.exists():
            continue
        text = before = f.read_text(encoding="utf-8")
        for p, template in mod.QUOTED:
            if p != path:
                continue
            if path in GENERATED:
                if template.format(**figures) not in mod._folded(text):
                    problems.append("%s: stale %r; regenerate it with its "
                                    "script" % (path, template))
                continue
            try:
                text, status = rewrite(text, template, figures)
            except ValueError as exc:
                text, status = text, "unwritable (%s)" % exc
            if status not in ("held", "written"):
                problems.append("%s: %s sentence for %r" % (path, status, template))
            elif status == "written":
                print("%s: %s" % (path, template.format(**figures)))
        if text != before:
            if write:
                f.write_text(text, encoding="utf-8")
            else:
                problems.append("%s: stale figures" % path)
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true",
                    help="write nothing; exit 1 if any quoted figure is stale")
    args = ap.parse_args(argv)
    problems = refresh(_ROOT, write=not args.check)
    for line in problems:
        print("refresh_corpus_prose: %s" % line, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
