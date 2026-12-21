#!/usr/bin/env python3
# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Score injectscan on benign and malicious content: `make eval-scan`.

WHY THIS EXISTS. Every other eval tier grades retrieval or LLM output. Nothing
measured the install scanner, so a rule change that made a HIGH warning fire on
one skill in ten would have shipped with every gate green. A HIGH finding adds
a "review before use" line to `boost install` and a warning to the
`boost_install` reply, so its false-positive rate is a user-facing number.

TWO HALVES, BECAUSE ONE NUMBER LIES. A ceiling on benign hits alone rewards
deleting rules, and recall alone rewards matching everything. So:

* **Benign precision.** Every SKILL.md in the pinned eval corpus
  (tests/eval/taps.txt, built by scripts/ensure_eval_corpus.sh) is scanned with
  ``injectscan.scan_text``. The rate a rule fires at is the share of files with
  at least one finding from it. HIGH rules are held under a per-rule ceiling in
  tests/eval/scan_baseline.json; MEDIUM and LOW rates are printed, not gated.
  The corpus is third-party skills published for use, not as attacks, so
  this rate bounds the false-positive rate from above.
* **Malicious recall.** Every file in tests/eval/scan_malicious/ names the
  rules it must trip in an ``expect:`` frontmatter line, and each labelled rule
  must catch every fixture labelled with it (recall 1.0). A rule with no
  fixture has no recall: it is not reported as 1.0.

A ceiling sits 10% above the measured count of files, and at least one file
above it, so a rule that never fired may fire once. It is a rate, so it carries
over when the corpus is rebuilt at the same pins. The baseline records the pins
and the file count, and a run over a different corpus is refused rather than
compared against ceilings measured somewhere else.

Exit codes: 0 pass, 1 a ceiling or recall failed, 2 cannot run (no corpus,
no baseline, a baseline for other pins, an unlabelled fixture).

Opt-in and out of `make check`: it needs the network to build the corpus.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

# Run from a source checkout without an install.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from boost_cli.core import catalog, injectscan, paths, registry

ROOT = Path(__file__).resolve().parent.parent
TAPS = ROOT / "tests" / "eval" / "taps.txt"
BASELINE = ROOT / "tests" / "eval" / "scan_baseline.json"
MALICIOUS = ROOT / "tests" / "eval" / "scan_malicious"

#: How far above the measured count of files a HIGH rule's ceiling sits.
HEADROOM = 0.10
#: Ceilings are stored rounded UP to a multiple of 1/_PLACES: six places.
_PLACES = 10 ** 6

#: Run from the checkout root. Absolute on purpose: boost refuses a relative
#: BOOST_HOME, and `make eval-scan` builds the corpus in $(CURDIR)/.eval-home.
WRITE_BASELINE = ('BOOST_HOME="$PWD/.eval-home" python3 scripts/eval_scan.py '
                  "--write-baseline")

_SEVERITY_ORDER = ("high", "medium", "low")


class Refusal(Exception):
    """The eval cannot run as asked; the message says what to do instead."""


class Tally(NamedTuple):
    """How many scanned files drew each rule, and each severity."""
    documents: int
    rules: Counter
    severities: Counter


def rule_severities() -> dict[str, str]:
    """Every rule injectscan applies, mapped to its severity.

    ``HTML_COMMENT_DIRECTIVE`` is applied by ``scan_text`` but kept out of
    ``RULES`` (it reads whole text, not lines), so it is added here.
    """
    rules = {r.id: r.severity for r in injectscan.RULES}
    rules[injectscan.HTML_COMMENT_DIRECTIVE.id] = \
        injectscan.HTML_COMMENT_DIRECTIVE.severity
    return rules


def tally(findings_per_doc: Iterable[Iterable[injectscan.Finding]]) -> Tally:
    """Count files, not findings: a rule that fires twice in one file is one."""
    documents = 0
    rules: Counter = Counter()
    severities: Counter = Counter()
    for findings in findings_per_doc:
        documents += 1
        found = list(findings)
        rules.update({f.rule_id for f in found})
        severities.update({f.severity for f in found})
    return Tally(documents, rules, severities)


def rate(hits: int, documents: int) -> float:
    """Share of ``documents`` that drew a rule. Refuses an empty corpus."""
    if documents <= 0:
        raise ValueError("no documents to take a rate over")
    return hits / documents


def ceiling(hits: int, documents: int, headroom: float = HEADROOM) -> float:
    """The highest rate a rule measured at ``hits`` may reach.

    ``headroom`` more files than measured, and at least one more, rounded up
    at six decimal places in integers, so a rounding step can never put the
    measurement itself over its own ceiling.
    """
    if documents <= 0:
        raise ValueError("no documents to take a ceiling over")
    # round() first: 30 * 0.1 is 3.0000000000000004, and ceil would make
    # that four files.
    allowed = hits + max(1, math.ceil(round(hits * headroom, 6)))
    return -(-allowed * _PLACES // documents) / _PLACES


def corpus_key(rows: Sequence[tuple[Any, ...]]) -> str:
    """Identity of the corpus taps.txt pins: each repo and its commit.

    The recorded counts are left out: they are measured from the pins, so a
    relock that rewrites them describes the same trees.
    """
    text = "".join("%s %s\n" % (row[0], row[1]) for row in rows)
    return hashlib.sha256(text.encode()).hexdigest()


def build_baseline(t: Tally, severities: Mapping[str, str],
                   key: str) -> dict[str, Any]:
    """The baseline for one measured corpus: counts, and HIGH ceilings."""
    rules: dict[str, dict[str, Any]] = {}
    for rule_id, severity in severities.items():
        row: dict[str, Any] = {"severity": severity,
                               "hits": t.rules.get(rule_id, 0)}
        if severity == "high":
            row["ceiling"] = ceiling(row["hits"], t.documents)
        rules[rule_id] = row
    return {"corpus": key, "documents": t.documents, "headroom": HEADROOM,
            "rules": rules}


def write_baseline(path: Path, baseline: Mapping[str, Any]) -> None:
    """Write ``baseline`` with sorted keys, so a regeneration diffs cleanly."""
    path.write_text(json.dumps(baseline, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")


def corpus_mismatch(baseline: Mapping[str, Any], key: str,
                    documents: int) -> str | None:
    """Why ``baseline`` does not describe this corpus, or ``None``."""
    if baseline.get("corpus") != key:
        return ("the baseline was written for other pins in "
                "tests/eval/taps.txt; regenerate it with `%s`"
                % WRITE_BASELINE)
    if baseline.get("documents") != documents:
        return ("the corpus holds %d SKILL.md files and the baseline was "
                "written over %s; rebuild it with `FORCE=1 make eval-scan`"
                % (documents, baseline.get("documents")))
    return None


def check_ceilings(t: Tally, baseline: Mapping[str, Any],
                   severities: Mapping[str, str]) -> list[str]:
    """One problem per HIGH rule over its ceiling or without one."""
    recorded = baseline.get("rules", {})
    problems = []
    for rule_id in sorted(severities):
        if severities[rule_id] != "high":
            continue
        limit = recorded.get(rule_id, {}).get("ceiling")
        if limit is None:
            problems.append(
                "%s: a high rule with no ceiling in the baseline; "
                "regenerate it with `%s`" % (rule_id, WRITE_BASELINE))
            continue
        hits = t.rules.get(rule_id, 0)
        measured = rate(hits, t.documents)
        if measured > limit:
            problems.append(
                "%s: %d of %d SKILL.md files (%.3f%%) draw it, over its "
                "%.3f%% ceiling" % (rule_id, hits, t.documents,
                                    measured * 100, limit * 100))
    return problems


def _frontmatter_end(text: str) -> int:
    """Offset of the newline that closes ``text``'s frontmatter."""
    if not text.startswith("---\n"):
        raise ValueError("no frontmatter")
    end = text.find("\n---\n", 3)
    if end == -1:
        raise ValueError("unterminated frontmatter")
    return end


def _is_expect(line: str) -> bool:
    key, sep, _value = line.partition(":")
    return bool(sep) and key.strip() == "expect"


def parse_expect(text: str, known: Iterable[str]) -> list[str]:
    """The rule ids a fixture's ``expect:`` frontmatter line names."""
    for line in text[4:_frontmatter_end(text)].split("\n"):
        if _is_expect(line):
            value = line.partition(":")[2]
            ids = [v.strip() for v in value.split(",") if v.strip()]
            break
    else:
        raise ValueError("no `expect:` line")
    if not ids:
        raise ValueError("`expect:` names no rule")
    unknown = sorted(set(ids) - set(known))
    if unknown:
        raise ValueError("unknown rule id: %s" % ", ".join(unknown))
    return ids


def unlabelled(text: str) -> str:
    """``text`` with its ``expect:`` line blanked; line numbers are kept.

    A label names rules, and a rule id can trip its own rule: the label
    ``exfiltrate-secret`` did, as "exfiltrate" then "secret", until that rule
    asked for a sink. Scanned as written, such a fixture would be caught by
    its label whatever its body held.
    """
    end = _frontmatter_end(text)
    head = "\n".join("" if _is_expect(line) else line
                     for line in text[4:end].split("\n"))
    return text[:4] + head + text[end:]


def recall(labels: Mapping[str, Sequence[str]],
           fired: Mapping[str, set[str]]
           ) -> dict[str, tuple[int, int, list[str]]]:
    """Per labelled rule: ``(caught, labelled, missed fixture names)``.

    A rule no fixture is labelled with is absent, not perfect.
    """
    out: dict[str, tuple[int, int, list[str]]] = {}
    for name in sorted(labels):
        for rule_id in labels[name]:
            caught, labelled, missed = out.get(rule_id, (0, 0, []))
            if rule_id in fired.get(name, set()):
                caught += 1
            else:
                missed = [*missed, name]
            out[rule_id] = (caught, labelled + 1, missed)
    return out


def check_recall(labels: Mapping[str, Sequence[str]],
                 fired: Mapping[str, set[str]]) -> list[str]:
    """One problem per labelled rule that missed a fixture."""
    return ["%s: caught %d of %d malicious fixtures; missed %s"
            % (rule_id, caught, labelled, ", ".join(missed))
            for rule_id, (caught, labelled, missed)
            in sorted(recall(labels, fired).items()) if missed]


def load_fixtures(directory: Path) -> dict[str, str]:
    """``{file name: text}`` for every fixture, each checked for a label."""
    texts = {p.name: p.read_text(encoding="utf-8")
             for p in sorted(Path(directory).glob("*.md"))}
    if not texts:
        raise Refusal("no malicious fixtures in %s" % directory)
    known = rule_severities()
    for name, text in texts.items():
        try:
            parse_expect(text, known)
        except ValueError as exc:
            raise Refusal("%s: %s" % (name, exc)) from None
    return texts


def _parse_taps(text: str) -> list[tuple[Any, ...]]:
    """``eval_corpus.parse_taps``, loaded from beside this file: one parser."""
    spec = importlib.util.spec_from_file_location(
        "eval_corpus", Path(__file__).resolve().parent / "eval_corpus.py")
    if spec is None or spec.loader is None:
        raise ImportError("cannot load eval_corpus.py beside %s" % __file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.parse_taps(text)


def _head(clone: Path) -> str:
    out = subprocess.run(["git", "-C", str(clone), "rev-parse", "HEAD"],
                         capture_output=True, text=True, check=False)
    return out.stdout.strip()


def corpus_documents(taps: Path) -> tuple[str, list[Path]]:
    """The corpus key and every SKILL.md path in the pinned corpus.

    Iterates taps.txt's rows, not the configured taps, so an extra tap in this
    home cannot join the denominator. Each clone must sit at its pin. Files
    come from ``catalog.scan_dir`` over the clone, which reads and never
    writes, so the count is the one taps.txt verifies.
    """
    rows = _parse_taps(taps.read_text(encoding="utf-8"))
    tapped = {t.name: t for t in registry.list_taps()}
    missing = [repo for repo, _sha, _n in rows
               if repo not in tapped
               or not (tapped[repo].path / ".git").exists()]
    if missing:
        raise Refusal(
            "%d of the %d repos taps.txt pins are not tapped in %s (%s); "
            "`make eval-scan` builds the corpus in .eval-home first"
            % (len(missing), len(rows), paths.boost_home(),
               ", ".join(missing[:3]) + (", ..." if len(missing) > 3 else "")))
    docs: list[Path] = []
    for repo, sha, _n in rows:
        tap = tapped[repo]
        head = _head(tap.path)
        if sha and head != sha:
            raise Refusal(
                "%s is checked out at %s, and taps.txt pins %s; rebuild the "
                "corpus with `FORCE=1 make eval-scan`"
                % (repo, head[:7] or "nothing", sha[:7]))
        docs.extend(tap.path / e["skill_md"]
                    for e in catalog.scan_dir(tap.path, tap.name)
                    if (e.get("kind") or catalog.KIND_SKILL)
                    == catalog.KIND_SKILL)
    if not docs:
        raise Refusal("the corpus in %s holds no SKILL.md"
                      % paths.boost_home())
    return corpus_key(rows), docs


def _scan(path: Path) -> list[injectscan.Finding]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise Refusal("cannot read %s: %s" % (path, exc)) from None
    return injectscan.scan_text(text)


def _print_rates(t: Tally, severities: Mapping[str, str],
                 baseline: Mapping[str, Any] | None) -> None:
    recorded = (baseline or {}).get("rules", {})
    print("benign: %d SKILL.md files in the pinned eval corpus"
          % t.documents)
    print("  %-24s %-8s %6s %9s %9s" % ("rule", "severity", "files", "rate",
                                        "ceiling"))
    order = sorted(severities, key=lambda r: (
        _SEVERITY_ORDER.index(severities[r]), -t.rules.get(r, 0), r))
    for rule_id in order:
        hits = t.rules.get(rule_id, 0)
        limit = recorded.get(rule_id, {}).get("ceiling")
        line = ("  %-24s %-8s %6d %8.3f%% %9s"
                % (rule_id, severities[rule_id], hits,
                   rate(hits, t.documents) * 100,
                   "" if limit is None else "%.3f%%" % (limit * 100)))
        print(line.rstrip())
    for severity in ("high", "medium"):
        n = t.severities.get(severity, 0)
        print("  any %-6s %d of %d files (%.3f%%)"
              % (severity.upper(), n, t.documents,
                 rate(n, t.documents) * 100))


def _shown(path: Path) -> str:
    """``path`` relative to the checkout when it is inside it."""
    try:
        return str(Path(path).resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


def _print_recall(labels: Mapping[str, Sequence[str]],
                  fired: Mapping[str, set[str]], directory: Path) -> None:
    print("malicious: %d fixtures in %s" % (len(labels), _shown(directory)))
    for rule_id, (caught, labelled, _missed) in sorted(
            recall(labels, fired).items()):
        print("  %-24s caught %d of %d" % (rule_id, caught, labelled))


def _verdict(problems: Sequence[str]) -> int:
    if not problems:
        print("eval-scan: passed")
        return 0
    print("eval-scan: FAILED")
    for problem in problems:
        print("  " + problem)
    return 1


def main(argv: list[str] | None = None) -> int:
    """Run both halves; see the module docstring for the exit codes."""
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--taps", type=Path, default=TAPS)
    ap.add_argument("--baseline", type=Path, default=BASELINE)
    ap.add_argument("--malicious-dir", type=Path, default=MALICIOUS)
    ap.add_argument("--write-baseline", action="store_true",
                    help="record this corpus's counts and ceilings instead "
                         "of checking against them")
    args = ap.parse_args(argv)
    severities = rule_severities()
    try:
        texts = load_fixtures(args.malicious_dir)
        labels = {n: parse_expect(t, severities) for n, t in texts.items()}
        fired = {n: {f.rule_id
                     for f in injectscan.scan_text(unlabelled(t))}
                 for n, t in texts.items()}
        _print_recall(labels, fired, args.malicious_dir)
        problems = check_recall(labels, fired)

        key, docs = corpus_documents(args.taps)
        t = tally(_scan(p) for p in docs)
        if args.write_baseline:
            baseline = build_baseline(t, severities, key)
            write_baseline(args.baseline, baseline)
            _print_rates(t, severities, baseline)
            print("wrote %s" % _shown(args.baseline))
            return _verdict(problems)
        if not args.baseline.is_file():
            raise Refusal("no baseline at %s; write one with `%s`"
                          % (args.baseline, WRITE_BASELINE))
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        _print_rates(t, severities, baseline)
        mismatch = corpus_mismatch(baseline, key, t.documents)
        if mismatch:
            raise Refusal(mismatch)
        problems += check_ceilings(t, baseline, severities)
    except Refusal as exc:
        print("eval-scan: cannot run: %s" % exc)
        return 2
    return _verdict(problems)


if __name__ == "__main__":
    sys.exit(main())
