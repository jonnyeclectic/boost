# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: scripts/refresh_corpus_prose.py writes what the check asks for.

The refresh bot moves the corpus; `tests/unit/test_corpus_prose.py` fails until
every QUOTED sentence states the new figures. The writer makes those sentences
current. What can go wrong is the writer missing a sentence someone reworded,
rewriting the wrong one, or breaking a wrapped line, so those are pinned here,
and every shipped sentence is round-tripped through a stale figure and back.
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location(
    "_refresh_corpus_prose", _ROOT / "scripts" / "refresh_corpus_prose.py")
assert _SPEC and _SPEC.loader
rcp = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(rcp)

_WORKFLOW = _ROOT / ".github" / "workflows" / "eval-corpus-refresh.yml"

#: A figure of every field's shape, none equal to a real one.
_STALE = {
    "total": "1,234",
    "targets": "56",
    "bm25": "0.111 / 0.222 / 0.333 / 0.444",
    "natural_bm25": "0.555 / 0.666 / 0.777 / 0.888",
    "recall": "0.999",
    "headroom": "1.1% / 2.2% / 3.3% / 4.4%",
    "spread": "9.99x",
    "slack": "1.5 queries of 91",
}

_HEADROOM = "under their measured values ({headroom}), {binding} the"


def _figures(**over):
    figures = dict(_STALE, binding="MRR")
    figures.update(over)
    return figures


def _written():
    """(path, template) for every QUOTED sentence the writer owns."""
    return [(p, t) for p, t in rcp.check().QUOTED if p not in rcp.GENERATED]


def _read(path):
    """``path``'s text, or a skip where it is not reachable.

    mutmut runs tests/unit inside `mutants/`, which holds only setup.cfg's
    `also_copy`: CLAUDE.md is not in it. A read that raised there would fail
    the stats pass, and with it the PR's only mutation step.
    """
    f = _ROOT / path
    if not f.exists():
        pytest.skip("%s not reachable" % path)
    return f.read_text(encoding="utf-8")


def _corpus():
    """Skip where the figures cannot be derived, as test_corpus_prose does."""
    mod = rcp.check()
    if not (mod._TAPS.exists() and mod._BASELINE.exists()):
        pytest.skip("eval corpus files not reachable")
    return mod


class TestRewrite:
    def test_a_stale_figure_is_replaced_and_nothing_else(self):
        text = "x under their measured values (1.1% / 2.2% / 3.3% / 4.4%), MRR the y"
        new, status = rcp.rewrite(text, _HEADROOM, _figures(
            headroom="7.8% / 17.3% / 13.7% / 11.6%", binding="recall@k"))
        assert status == "written"
        assert new == ("x under their measured values "
                       "(7.8% / 17.3% / 13.7% / 11.6%), recall@k the y")

    def test_a_line_break_inside_the_sentence_is_kept(self):
        text = ("# under their measured values (1.1% / 2.2% /\n"
                "# 3.3% / 4.4%), MRR the\n# tightest\n")
        new, status = rcp.rewrite(text, _HEADROOM, _figures(
            headroom="7.8% / 17.3% / 13.7% / 11.6%"))
        assert status == "written"
        assert new == ("# under their measured values (7.8% / 17.3% /\n"
                       "# 13.7% / 11.6%), MRR the\n# tightest\n")

    def test_a_trailing_space_before_a_line_break_is_one_gap(self):
        text = ("# under their measured values (1.1% / 2.2% / \n"
                "# 3.3% / 4.4%), MRR the\n")
        new, status = rcp.rewrite(text, _HEADROOM, _figures(
            headroom="7.8% / 17.3% / 13.7% / 11.6%"))
        assert status == "written"
        assert new == ("# under their measured values (7.8% / 17.3% / \n"
                       "# 13.7% / 11.6%), MRR the\n")

    def test_a_sentence_already_current_is_left_alone(self):
        text = "under their measured values (1.1% / 2.2% / 3.3% / 4.4%), MRR the"
        assert rcp.rewrite(text, _HEADROOM, _figures()) == (text, "held")

    def test_a_reworded_sentence_is_reported_not_guessed_at(self):
        text = "sitting under the measured values (1.1% / 2.2% / 3.3% / 4.4%)"
        assert rcp.rewrite(text, _HEADROOM, _figures(spread="1.00x")) == (
            text, "missing")

    def test_two_candidates_are_reported_not_guessed_at(self):
        one = "under their measured values (1.1% / 2.2% / 3.3% / 4.4%), MRR the"
        text = one + "\n" + one.replace("MRR", "hit@1")
        new, status = rcp.rewrite(text, _HEADROOM, _figures(
            headroom="5.0% / 5.0% / 5.0% / 5.0%"))
        assert (new, status) == (text, "ambiguous")

    def test_a_count_is_never_read_from_inside_a_longer_one(self):
        # "{total} entries" against "11,115 entries" must take the whole
        # figure, not its tail "115".
        new, status = rcp.rewrite("the 11,115 entries in", "{total} entries in",
                                  _figures(total="9,980"))
        assert (new, status) == ("the 9,980 entries in", "written")

    def test_a_field_with_no_shape_is_an_error(self):
        with pytest.raises(KeyError, match="no shape"):
            rcp.pattern("{unheard_of} entries")

    def test_every_quoted_field_has_a_shape(self):
        for _path, template in rcp.check().QUOTED:
            rcp.pattern(template)


class TestTheShippedProse:
    def test_the_writer_owns_some_sentences(self):
        # An empty list would make the round trip below vacuous.
        assert len(_written()) >= 10

    @pytest.mark.parametrize("path,template", _written(),
                             ids=["%s:%s" % q for q in _written()])
    def test_each_sentence_is_found_exactly_once(self, path, template):
        # The writer refuses a sentence that is missing or matches twice, so
        # rewording one fails here, in the PR that reworded it, rather than
        # in a refresh a month later.
        text = _read(path)
        found = len(rcp.pattern(template).findall(text))
        assert found == 1, "%s: %r matches %d sentences" % (path, template, found)

    @pytest.mark.parametrize("path", sorted({p for p, _t in _written()}))
    def test_a_stale_file_round_trips_to_itself(self, path):
        real = _corpus()._figures()
        stale = _figures(binding=next(m for m in ("MRR", "hit@1")
                                      if m != real["binding"]))
        original = text = _read(path)
        templates = [t for p, t in _written() if p == path]
        for template in templates:
            text, status = rcp.rewrite(text, template, stale)
            assert status == "written", (path, template, status)
        assert text != original
        for template in templates:
            text, status = rcp.rewrite(text, template, real)
            assert status in ("written", "held"), (path, template, status)
        assert text == original

    def test_the_shipped_prose_is_current(self, capsys):
        _corpus()
        assert rcp.main(["--check"]) == 0, capsys.readouterr().err


class TestTheBot:
    def _text(self):
        if not _WORKFLOW.exists():
            pytest.skip("eval-corpus-refresh.yml not reachable")
        return _WORKFLOW.read_text(encoding="utf-8")

    def test_it_rewrites_the_prose_after_re_baselining(self):
        text = self._text()
        assert "scripts/refresh_corpus_prose.py" in text
        assert text.index("--save-baseline") < text.index(
            "scripts/refresh_corpus_prose.py")

    def test_it_installs_what_the_writer_imports(self):
        # The writer loads the check, which imports pytest.
        text = self._text()
        assert text.index("requirements/test-tools.txt") < text.index(
            "scripts/refresh_corpus_prose.py")

    def test_it_commits_every_file_the_writer_may_rewrite(self):
        text = self._text()
        block = text[text.index("add-paths:"):]
        block = block[:block.index("branch:")]
        listed = set(re.findall(r"^\s+(\S+)\s*$", block, re.M))
        missing = sorted({p for p, _t in rcp.check().QUOTED} - listed)
        assert not missing, (
            "eval-corpus-refresh.yml rewrites %s but leaves it out of "
            "add-paths, so the rewrite never leaves the runner" % missing)
