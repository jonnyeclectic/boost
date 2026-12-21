# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""`boost search --tap / --owner`: narrow a search to one source.

`npx skills find` takes an owner; boost could only filter by category, so
"what does anthropics ship for PDFs" meant reading the TAP column by eye.
"""
from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from boost_cli.commands import discovery
from boost_cli.core import catalog, registry, skillssh


def _make_tap(root):
    """A second tap whose `python-style` also answers 'commit'."""
    for name, desc in (("react-patterns", "Component patterns for React"),
                       ("python-style", "Commit formatting for Python")):
        d = root / "skills" / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            "---\nname: %s\ndescription: %s\nversion: 1.0.0\n---\n\n"
            "# %s\n\nBody text.\n" % (name, desc, name), encoding="utf-8")
    for argv in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "skills"]):
        subprocess.run(["git", "-c", "user.email=t@t.test", "-c",
                        "user.name=t", *argv], cwd=root, check=True,
                       capture_output=True)
    return root


@pytest.fixture()
def two_taps(boost, tapped, tmp_path):
    """The fixture tap plus `extra-tap`, which also answers 'commit'."""
    boost("tap", _make_tap(tmp_path / "extra-tap"))
    return {t.name for t in registry.list_taps()}


def _names(r):
    return [e["name"] for e in json.loads(r.out)]


def _taps(r):
    return {e["tap"] for e in json.loads(r.out)}


class TestTapFilter:
    def test_it_keeps_only_that_taps_rows(self, boost, two_taps):
        assert len(two_taps) == 2
        everything = boost("search", "commit", "--json")
        assert len(_taps(everything)) == 2
        r = boost("search", "commit", "--tap", "extra-tap", "--json")
        assert _names(r) == ["python-style"]

    def test_the_tap_is_matched_like_a_tap_qualifier(self, boost, two_taps):
        r = boost("search", "commit", "--tap", "EXTRA-TAP", "--json")
        assert _taps(r) == {"extra-tap"}

    def test_an_unknown_tap_is_an_error_not_an_empty_list(self, boost,
                                                          two_taps):
        r = boost("search", "patterns", "--tap", "nope/nothing", expect=1)
        assert "no tap named 'nope/nothing' is configured" in r.err
        assert "`boost taps` lists them" in r.err

    def test_the_reach_line_counts_the_taps_the_filter_kept(self, boost,
                                                            two_taps):
        # "searched N" is a claim about this search, so a filtered one
        # counts what it read, not everything configured.
        flat = " ".join(boost("search", "commit").out.split())
        assert "searched 2 tapped registries; `boost discover" in flat
        r = boost("search", "commit", "--tap", "extra-tap")
        flat = " ".join(r.out.split())
        assert "searched 1 tapped registry; `boost discover" in flat

    def test_a_filter_to_boosts_own_tap_is_not_called_a_fresh_machine(
            self, boost, two_taps):
        # Zero taps kept is not zero tapped: "nothing is tapped yet" would
        # be false on this machine.
        from boost_cli.core import builtin
        builtin.ensure_tap()
        r = boost("search", "boost", "first", "--tap", builtin.BUILTIN_TAP)
        flat = " ".join(r.out.split())
        assert "ranked by" in flat                # a hit, so the hit path ran
        assert "nothing is tapped yet" not in flat
        assert "tapped registr" not in flat

    def test_a_filter_that_empties_the_list_names_itself(self, boost,
                                                         two_taps):
        r = boost("search", "jira", "--tap", "extra-tap")
        assert ("○ no matches for 'jira' from tap 'extra-tap'"
                in r.out)
        assert "drop --tap" in r.out
        assert "boost browse --categories" not in r.out
        assert "boost discover" not in r.out

    def test_it_composes_with_category(self, boost, two_taps):
        r = boost("search", "workflow", "--category", "testing",
                  "--tap", "extra-tap")
        assert ("no matches for 'workflow' in category 'testing' from tap "
                "'extra-tap'" in r.out)
        # Nothing in the tap matched, so only --tap widens the search.
        assert "drop --tap to widen the search" in r.out


class TestOwnerFilter:
    def test_a_local_tap_has_no_owner(self, boost, tapped):
        r = boost("search", "commit", "--owner", "acme", expect=1)
        assert "no configured tap is owned by 'acme'" in r.err


class TestOwnerMatches:
    @pytest.mark.parametrize("tap, owner", [
        ("anthropics/skills", "anthropics"),
        ("Anthropics/skills", "anthropics"),
        ("anthropics/skills", "ANTHROPICS")])
    def test_the_owner_half_case_folded(self, tap, owner):
        assert catalog.owner_matches(tap, owner) is True

    @pytest.mark.parametrize("tap, owner", [
        ("anthropics/skills", "anthropic"),
        ("anthropics/skills", "skills"),
        ("local-tap", "local-tap"),
        ("", "x"),
        ("a/b", "")])
    def test_anything_else(self, tap, owner):
        assert catalog.owner_matches(tap, owner) is False


def _args(**kw):
    base = {"category": None, "tap": None, "owner": None, "skills_sh": True}
    return SimpleNamespace(**(base | kw))


_ROWS = ({"tap": "acme/one"}, {"tap": "acme/two"}, {"tap": "zed/one"},
         {"tap": "local"})


@pytest.mark.parametrize(("kw", "words", "source"), [
    ({"category": "testing"}, "in category 'testing'", ""),
    ({"tap": "t"}, "from tap 't'", "from tap 't'"),
    ({"owner": "acme"}, "by owner 'acme'", "by owner 'acme'"),
    ({"category": "testing", "tap": "t", "owner": "acme"},
     "in category 'testing' from tap 't' by owner 'acme'",
     "from tap 't' by owner 'acme'"),
])
def test_the_filter_phrases(kw, words, source):
    from boost_cli.commands import discovery
    assert discovery._filter_words(_args(**kw)) == words
    assert discovery._source_words(_args(**kw)) == source


@pytest.mark.parametrize(("kw", "want"), [
    ({"tap": "t"}, "--tap"), ({"owner": "acme"}, "--owner"),
    ({"tap": "t", "owner": "acme", "category": "testing"}, "--tap or --owner"),
])
def test_the_source_flags_leave_the_category_out(kw, want):
    from boost_cli.commands import discovery
    assert discovery._source_flags(_args(**kw)) == want


class TestSearchFilter:

    def _kept(self, **kw):
        keep = discovery._search_filter(_args(**kw))
        return [r["tap"] for r in _ROWS if keep(r)]

    def test_no_filter_is_none(self):
        assert discovery._search_filter(_args()) is None

    def test_owner(self):
        assert self._kept(owner="acme") == ["acme/one", "acme/two"]

    def test_tap(self):
        assert self._kept(tap="zed/one") == ["zed/one"]

    def test_both_must_hold(self):
        assert self._kept(owner="acme", tap="one") == ["acme/one"]

    def test_words_and_flags(self):
        a = _args(category="ai", tap="x/y", owner="x")
        assert discovery._filter_words(a) == (
            "in category 'ai' from tap 'x/y' by owner 'x'")
        assert discovery._filter_flags(a) == "--category or --tap or --owner"


class TestSkillsShNarrowing:
    """skills.sh takes `owner`; `tap` is narrowed by source afterwards."""

    hits = ({"source": "acme/one", "name": "a", "installs": 3},
            {"source": "acme/two", "name": "b", "installs": 2},
            {"source": "zed/one", "name": "c", "installs": 1})

    def _run(self, monkeypatch, **kw):
        seen = {}

        def fetch(query, owner):
            seen["owner"] = owner
            return list(self.hits), None
        monkeypatch.setattr(skillssh, "local_names", lambda sources: {})
        lines = skillssh.section("q", force=True, fetch=fetch, **kw)
        shown = [h["source"] for h in self.hits
                 if any(" %s " % h["source"] in ln for ln in lines)]
        return seen["owner"], shown

    def test_owner_is_sent_to_the_api(self, monkeypatch):
        owner, shown = self._run(monkeypatch, owner="acme")
        assert owner == "acme"
        assert shown == ["acme/one", "acme/two"]

    def test_a_tap_sends_its_owner_and_keeps_only_that_repo(
            self, monkeypatch):
        owner, shown = self._run(monkeypatch, tap="acme/one")
        assert owner == "acme"
        assert shown == ["acme/one"]

    def test_a_bare_repo_tap_sends_no_owner(self, monkeypatch):
        owner, shown = self._run(monkeypatch, tap="one")
        assert owner is None
        assert shown == ["acme/one", "zed/one"]

    def test_unfiltered_shows_everything(self, monkeypatch):
        owner, shown = self._run(monkeypatch)
        assert owner is None and len(shown) == 3

    def test_nothing_left_after_narrowing(self, monkeypatch):
        monkeypatch.setattr(skillssh, "local_names", lambda sources: {})
        lines = skillssh.section(
            "q", force=True, tap="x/y",
            fetch=lambda q, o: ([{"source": "a/b", "name": "x",
                                  "installs": 1}], None))
        assert lines == ["skills.sh: no matches for 'q'"]

    @pytest.mark.parametrize("tap, owner, want", [
        (None, None, None), ("a/b", None, "a"), ("b", None, None),
        ("a/b", "z", "z"), (None, "z", "z")])
    def test_request_owner(self, tap, owner, want):
        assert skillssh.request_owner(tap, owner) == want


class TestSourceFilterCore:
    def test_none_without_a_filter(self):
        assert catalog.source_filter() is None

    def test_unmatched_source(self):
        names = ["acme/one", "local"]
        assert catalog.unmatched_source(None, None, names) is None
        assert catalog.unmatched_source("one", None, names) is None
        assert catalog.unmatched_source(None, "ACME", names) is None
        assert catalog.unmatched_source("two", None, names) == (
            "no tap named 'two' is configured")
        assert catalog.unmatched_source(None, "zed", names) == (
            "no configured tap is owned by 'zed'")
        assert catalog.unmatched_source("one", "zed", names) == (
            "no configured tap is owned by 'zed'")


class TestMcpSearch:
    def _call(self, **args):
        from boost_cli.commands import configuration
        return configuration._tool_search(args)

    def test_tap_narrows_the_corpus(self, two_taps):
        text, err = self._call(query="commit", tap="extra-tap")
        assert err is False
        assert "python-style" in text
        assert "commit-messages" not in text

    def test_unfiltered_sees_both(self, two_taps):
        text, _err = self._call(query="commit")
        assert "python-style" in text and "commit-messages" in text

    def test_the_reach_note_counts_the_taps_the_filter_kept(self, two_taps):
        from boost_cli.core import mcp
        text, _err = self._call(query="commit")
        assert text.splitlines()[-1] == mcp.reach_note(2)
        text, _err = self._call(query="commit", tap="extra-tap")
        assert text.splitlines()[-1] == mcp.reach_note(1)

    def test_a_filter_to_boosts_own_tap_is_not_called_a_fresh_machine(
            self, two_taps):
        from boost_cli.core import builtin
        builtin.ensure_tap()
        text, err = self._call(query="boost first", tap=builtin.BUILTIN_TAP)
        assert err is False
        assert "(boost/builtin)" in text          # a hit, so the hit path ran
        assert text.splitlines()[-1].startswith("(ranked by ")
        assert "nothing is tapped yet" not in text

    def test_a_miss_inside_the_filter_names_it_not_github(self, two_taps):
        # `jira` matches the fixture tap, which the filter left out: the
        # reply used to be the whole-catalogue miss and its GitHub pointer.
        from boost_cli.commands import configuration
        assert "jira-integration" in self._call(query="jira")[0]
        text, err = configuration.REGISTRY.call(
            "boost_search", {"query": "jira", "tap": "extra-tap"})
        assert err is False
        assert text == (
            "no skills, rules or workflows from tap 'extra-tap' match "
            "'jira' — the filter left 1 of 2 tapped registries unsearched; "
            "call boost_search again without \"tap\" to search the rest")

    def test_an_unfiltered_miss_is_unchanged(self, two_taps):
        from boost_cli.commands import configuration
        text, err = configuration.REGISTRY.call(
            "boost_search", {"query": "zzqxjvw"})
        assert err is False
        assert text == (
            "no skills, rules or workflows match 'zzqxjvw' — call "
            "boost_discover_github with the same query to search GitHub for "
            "skill registries nobody here has tapped")

    def test_an_unknown_tap_is_an_error(self, two_taps):
        text, err = self._call(query="commit", tap="nope")
        assert err is True
        assert text.startswith("no tap named 'nope' is configured")

    def test_owner_on_local_taps_is_an_error(self, two_taps):
        text, err = self._call(query="commit", owner="acme")
        assert err is True
        assert "no configured tap is owned by 'acme'" in text

    def test_the_schema_declares_both(self):
        from boost_cli.commands import configuration
        spec = next(s for s in configuration.REGISTRY.specs()
                    if s["name"] == "boost_search")
        props = spec["inputSchema"]["properties"]
        assert props["tap"]["type"] == props["owner"]["type"] == "string"
        assert spec["inputSchema"]["required"] == ["query"]


MIRRORED = ("---\nname: mirror-me\ndescription: Lint commit messages before "
            "a push\n---\n\n# mirror-me\n\nThe same file in two registries.\n")


@pytest.fixture()
def mirrored(boost, tmp_path):
    """Two uncurated taps holding one skill byte for byte. `aaa-tap` wins
    the byte-identical dedupe's tie (same score, then name, then tap), so
    a search of the whole catalogue shows its copy and never `zzz-tap`'s."""
    for tap in ("aaa-tap", "zzz-tap"):
        root = tmp_path / tap
        d = root / "skills" / "mirror-me"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(MIRRORED, encoding="utf-8")
        for argv in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "s"]):
            subprocess.run(["git", "-c", "user.email=t@t.test", "-c",
                            "user.name=t", *argv], cwd=root, check=True,
                           capture_output=True)
        boost("tap", root)
    return "zzz-tap"


class TestAMirroredCopyIsTheTapsOwn:
    """--tap narrows the corpus before the dedupe, not the page after it.

    Filtering afterwards folded the tap's copy into the other tap's and then
    dropped that one: on a real install, `--tap JetBrains/skills "web design
    guidelines"` showed neither of the tap's own `web-design-guidelines`.
    """

    def test_unfiltered_shows_one_copy(self, boost, mirrored):
        r = boost("search", "lint commit messages", "--json")
        rows = [e for e in json.loads(r.out) if e["name"] == "mirror-me"]
        assert [e["tap"] for e in rows] == ["aaa-tap"]

    def test_the_cli_finds_the_taps_copy(self, boost, mirrored):
        r = boost("search", "lint commit messages", "--tap", mirrored,
                  "--json")
        assert [(e["name"], e["tap"]) for e in json.loads(r.out)] == [
            ("mirror-me", mirrored)]

    def test_with_a_category_too(self, boost, mirrored, monkeypatch):
        """--category takes the widening path; the scope still applies."""
        monkeypatch.setattr(catalog, "matches_category",
                            lambda e, c, cats=None: True)
        r = boost("search", "lint commit messages", "--tap", mirrored,
                  "--category", "git", "--json")
        assert [(e["name"], e["tap"]) for e in json.loads(r.out)] == [
            ("mirror-me", mirrored)]

    def test_mcp_answers_alike(self, mirrored):
        from boost_cli.commands import configuration
        text, err = configuration._tool_search(
            {"query": "lint commit messages", "tap": mirrored})
        assert err is False
        assert "mirror-me" in text and mirrored in text


class TestSourceScope:
    def test_no_filter_is_none(self):
        assert catalog.source_scope() is None

    def test_the_taps_rows(self, two_taps):
        rows = catalog.source_scope(tap="extra-tap")
        assert {e["tap"] for e in rows} == {"extra-tap"}
        assert {e["name"] for e in rows} == {"react-patterns", "python-style"}

    def test_a_tap_that_holds_nothing_is_an_empty_scope(self, monkeypatch):
        """Not None: None means "no filter", and the search would rank the
        whole catalogue for a tap that has nothing in it."""
        monkeypatch.setattr(catalog, "tap_entries", lambda keep: [])
        assert catalog.source_scope(tap="empty/tap") == []


class TestScopedEmptyStates:
    """Narrowed before ranking, an emptied page was emptied by --category."""

    def _flat(self, r):
        return " ".join(r.out.split())

    def test_a_category_that_empties_a_matching_tap(self, boost, two_taps):
        r = boost("search", "commit", "--tap", "extra-tap",
                  "--category", "testing")
        flat = self._flat(r)
        assert ("no matches for 'commit' in category 'testing' from tap "
                "'extra-tap'" in flat)
        assert "it matches outside that category — drop --category" in flat
        assert "--category or --tap" not in flat

    def test_past_the_cap_only_the_category_is_named(self, boost, two_taps,
                                                     monkeypatch):
        from boost_cli.core import rag
        real = rag.retrieve_filtered

        def capped(*a, **k):
            hits, engine, kk, _more = real(*a, **k)
            return hits, engine, kk, True
        monkeypatch.setattr(rag, "retrieve_filtered", capped)
        r = boost("search", "commit", "--tap", "extra-tap",
                  "--category", "testing")
        flat = self._flat(r)
        assert "none of the top" in flat
        # Every match came from the tap; only the category failed.
        assert ("matches for 'commit' from tap 'extra-tap' are in category "
                "'testing'" in flat)
        assert "or drop --category" in flat
        assert "--category or --tap" not in flat

    def test_nothing_in_the_tap_names_only_the_tap(self, boost, two_taps):
        """Nothing in the tap matched, so dropping --category returns the
        same empty page: only the source flag widens the search."""
        r = boost("search", "jira", "--tap", "extra-tap",
                  "--category", "testing")
        flat = self._flat(r)
        assert "drop --tap to widen the search" in flat
        assert "--category or --tap" not in flat


class TestANarrowedSearchWidens:
    """A narrowed search the global dense pass answered (a store that is not
    quantized, or a scope past dense.SCOPE_EXACT_MAX) can find none of the
    scope's rows in the store's nearest pool. The engine says a larger k
    reaches further, and the search must ask, with or without --category."""

    def test_without_a_category(self, boost, two_taps, monkeypatch):
        from boost_cli.core import rag
        asked = []

        def far(query, k=60, entries=None, report=None, **_kw):
            asked.append(k)
            hits = [{"entry": e, "score": 1.0, "snippet": ""}
                    for e in entries or () if e["name"] == "python-style"]
            if report is not None:
                report.update(more=True, widen=k < 960)
            return (hits if k >= 960 else []), "hybrid RRF (BM25 + dense)"
        monkeypatch.setattr(rag, "retrieve_any", far)
        r = boost("search", "代码审查", "--tap", "extra-tap")
        assert "python-style" in r.out
        assert asked == [60, 240, 960]

