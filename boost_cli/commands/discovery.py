# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Discovery & Search commands: search, discover, recommend, browse,
index, trending, stats, count.

Also exports detect_stack(), shared with the Quality commands.
"""
from __future__ import annotations

import contextlib
import gc
import json
import operator
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from .. import cliparse, spin
from ..core import (
    agents,
    ai,
    browse,
    builtin,
    catalog,
    config,
    gitutil,
    installplan,
    installscan,
    integrity,
    journal,
    jsonstate,
    lockfile,
    mcp,
    paths,
    prereq,
    rag,
    recommend,
    registry,
    rules,
    scopes,
    skillssh,
    store,
    util,
)
from ..core import discovery as discovery_core
from ..core import output as out
from ..core.stackprobe import detect_stack  # re-exported: shared with Quality
from ..errors import AlreadyInstalled, BoostError
from ._common import _s

__all__ = ["detect_stack"]


_tilde = paths.tilde


def _json_array(text):
    """Best-effort extraction of the first JSON array in an AI reply."""
    m = re.search(r"\[.*\]", text or "", re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, list) else None


def _discovery_path() -> Path:
    return paths.cache_dir() / "discovery.json"


def _index_item_count(path: Path) -> int:
    """Item count of an existing discovery.json, or 0 if absent/unreadable."""
    if not path.exists():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0
    return len(data.get("items") or [])


def _ai_rank(query: str, scored):
    """Ask Claude to reorder the top hits. Returns a new scored list or None."""
    top = scored[:15]
    listing = "\n".join("- %s: %s" % (e["name"], e["description"])
                        for e, _ in top)
    reply = ai.ask(
        "Query: %s\n\nSkills:\n%s\n\nOrder these skill names best-match-first "
        "for the query. Reply with ONLY a JSON array of names."
        % (query, listing),
        system="You rank AI coding skills by relevance to a search query.",
        max_tokens=400)
    order = _json_array(reply)
    if not order:
        if reply:
            ai.note_bad_reply("no JSON array of names", reply)
        return None
    # A reply naming none of the candidates leaves the order exactly as BM25
    # had it, so crediting the AI with it would be a false label.
    if not rag.names_any(scored, order, lambda t: t[0]["name"]):
        ai.note_bad_reply("named none of the candidates", reply)
        return None
    # Homonyms from different taps are different rows; see reorder_by_names.
    return rag.reorder_by_names(scored, order, lambda t: t[0]["name"])


_ENGINE_LABEL = {"BM25 full-content": "full-content BM25"}


def cmd_search(argv):
    """Search the tap catalogs, optionally AI-reranked with --smart."""
    p = cliparse.parser(
        prog="boost search",
        description="Search skills across tap registries (BM25; --smart reranks with Claude)")
    p.add_argument("query", nargs="+", help="search terms")
    p.add_argument("--smart", action="store_true",
                   help="rerank the top hits with Claude")
    p.add_argument("--category", type=util.nonempty_str,
                   help="only show entries whose category matches (case-insensitive)")
    p.add_argument("--tap", type=util.nonempty_str, metavar="TAP",
                   help="only show entries from this tap (owner/repo, or "
                        "the repo name alone)")
    p.add_argument("--owner", type=util.nonempty_str, metavar="OWNER",
                   help="only show entries from taps this GitHub owner "
                        "publishes")
    p.add_argument("-k", "--limit", type=util.positive_int, default=15,
                   help="max results (default 15)")
    p.add_argument("--collapse-near-duplicates", action="store_true",
                   dest="collapse_dupes",
                   help="collapse near-identical entries (translations, "
                        "paraphrases) via dense embeddings — opt-in, needs a "
                        "built dense index; threshold not yet validated "
                        "against a real corpus, see the roadmap")
    p.add_argument("--json", action="store_true", dest="as_json",
                   help="machine-readable output")
    p.add_argument("--skills-sh", action="store_true", dest="skills_sh",
                   help="also ask skills.sh (sends the query there) for "
                        "install counts and repos not tapped here; "
                        "`boost config set skills_sh.enabled true` makes it "
                        "the default (text output only; --json is unchanged)")
    args = p.parse_args(argv)
    query = " ".join(args.query)
    if not query.strip():
        # `boost search ""` got past `nargs="+"` and was answered as a real
        # miss, with a hint to run a bare `boost discover` — which browses the
        # cache and searches nothing. It is the same mistake as giving no
        # query at all, so it gets the same answer and argparse's rc 2.
        p.error("the query is empty — give at least one search term")
    if not registry.list_taps():
        cfg_err = config.check()
        if isinstance(cfg_err, jsonstate.Unreadable):
            # The taps may all be in it; setup is refused over it.
            raise BoostError("%s — no taps are read, so nothing was searched"
                             % cfg_err,
                             hint=jsonstate.read_remedy(cfg_err, paths.tilde))
        raise BoostError("no taps configured — nothing to search",
                        hint=registry.empty_state_hint())
    _check_source_filters(args)
    # Full-content (RAG) search is the default: build the index on first use so
    # every user gets BM25 ranking without having to know about `boost reindex`.
    # rag.ensure() is incremental, offline, and degrades to frontmatter search
    # if the build fails — so a search never hard-fails on an indexing problem.
    #
    # `and not rag.stale()`, not a bare `rag.ready()`: ready() only asks whether
    # an index exists, so once one did, `boost tap X` followed by a search
    # answered "no matches" for a skill `boost info X` could describe from the
    # same machine — and pointed the user at `boost discover` to go searching
    # GitHub for something already on disk.
    fresh = rag.ready() and not rag.stale()
    use_rag = fresh
    if not fresh:
        # Name which one it is: a first build and a refresh cost the user the
        # same pause, and only one of them is explained by "first run".
        with spin.Spinner("refreshing the search index (taps changed)"
                          if rag.ready() else
                          "building the search index (first run)"):
            use_rag = rag.ensure()
    engine = ""
    hit_cap = False
    k = 0
    # Each row's matched passage, for --json; the substring floor has none.
    snips: dict[tuple[str, str], str] = {}
    # Whether --tap/--owner narrowed the corpus before ranking (the index
    # path), rather than the page after it (the substring floor). Narrowed,
    # an empty page says nothing about the taps outside the scope, and a
    # page the filters emptied was emptied by --category alone.
    scoped = False
    if use_rag:
        # retrieve_any, not retrieve: this picks the dense backend when one is
        # built and floors to BM25 otherwise, so the CLI and the MCP server
        # answer from the same engine instead of the CLI being BM25-only.
        k = max(60, args.limit * 4)
        # --tap/--owner narrow the corpus before ranking, as MCP boost_search
        # does: filtering the ranked page afterwards dropped a tap's copy of a
        # file mirrored elsewhere (the dedupe kept the other copy) and widened
        # round after round to find the tap in a global dense pool.
        scope = catalog.source_scope(args.tap, args.owner)
        scoped = scope is not None
        keep = _category_filter(args)
        if keep is not None or scoped:
            # Widen until --limit rows survive the filter: filtering one
            # page of `k` returned 10 of a category's 20 matches against a
            # --limit of 15, the rest sitting past the cut unmentioned. A
            # scope widens too: a dense pass over the whole store can hold
            # none of a tap's rows in its first pool.
            hits, engine, k, more = rag.retrieve_filtered(
                query, k=k, want=args.limit, keep=keep or _any_entry,
                entries=scope,
                collapse_near_duplicates=args.collapse_dupes)
        else:
            report: dict = {}
            hits, engine = rag.retrieve_any(
                query, k=k, entries=scope,
                collapse_near_duplicates=args.collapse_dupes, report=report)
            more = bool(report.get("more", len(hits or ()) >= k))
        hits = hits or []
        # Whether matches may sit past the page, from the engines rather
        # than the page's length: duplicates leave the page after the
        # engines answer, and "220 matches" was a pool of 240 with its
        # mirrors removed. Recorded before the category filter narrows the
        # count further, because the cap was already in effect at retrieval
        # time either way.
        hit_cap = more
        scored = [(h["entry"], h["score"]) for h in hits]
        snips = rag.snippets_by_key(hits)
    else:
        scored = catalog.search(query)
    # Whether the query matched before --category narrowed it: an empty list
    # the filter produced is a different answer from one the query did.
    matched_before_filter = len(scored)
    keep = _search_filter(args)
    if keep is not None:
        scored = [(e, s) for e, s in scored if keep(e)]
    # One measurement, three branches below: the words the index cannot hold.
    # Two gates, and each excludes an engine that did not drop anything.
    # `catalog.search` is a substring match, so the non-RAG path discards
    # nothing; and `dense.retrieve` embeds the raw query string, so on a
    # machine with vectors built the term reached an index after all.
    tokenized_only = use_rag and rag.tokenizer_is_the_only_reader()
    dropped = rag.dropped_terms(query) if tokenized_only else []
    # Stopwords and bare punctuation are not "dropped" (a notice on every
    # ordinary phrase is noise), so a query of nothing else needs its own test.
    ignored = tokenized_only and rag.ignored_by_design(query)
    # Said once, in place of the generic hint below, which would name the same
    # remedy; on stderr under --json, which prints no hint at all.
    collapse_note = _collapse_ignored(args)
    if collapse_note and args.as_json:
        out.warn(collapse_note, wrap=True, stream=sys.stderr)
    if args.as_json and args.skills_sh:
        # --json stays a bare list, so the skills.sh block has nowhere to go;
        # say so rather than let the flag do nothing silently.
        out.warn("--skills-sh is ignored with --json (its output is a list "
                 "of local hits)", wrap=True, stream=sys.stderr)
    if not scored:
        # The final miss below, on a machine holding only boost's own tap
        # (which the no-taps error counts): the search read two built-in
        # items, so it is a setup state, as mcp.no_results says, not a miss
        # to take to GitHub. One test for both outputs, so they agree.
        setup_state = (not ignored and not (dropped and not rag.tokenize(query))
                       and not matched_before_filter and not scoped
                       and not builtin.configured_tap_count())
        untapped = ("no matches for %r — nothing is tapped yet, so only "
                    "boost's own built-in items were searched" % query)
        if args.as_json:
            print(json.dumps([]))
            _warn_dropped_terms(dropped)
            if ignored:
                out.warn("no searchable terms in %r — %s" % (query, _IGNORED_RULE),
                         wrap=True, stream=sys.stderr)
            if setup_state:
                out.warn("%s; %s" % (untapped, config.setup_hint()),
                         wrap=True, stream=sys.stderr)
            return 0
        if ignored:
            print(out.empty_state("no searchable terms in %r" % query,
                                  _IGNORED_RULE))
        elif dropped and not rag.tokenize(query):
            # Nothing was searched at all, so "no matches" asserts something
            # this command never checked, and `boost discover` spends a network
            # round trip on a query that never reached an index. Measured: a
            # bare `C++` gave the empty state below on a corpus holding 45
            # entries naming the language. A non-ASCII script is the exception
            # (mcp.has_non_ascii_letter): GitHub's code search does read it.
            # Only that longer hint is folded to the pane, so the `C++` state
            # stays byte-identical at every width.
            script = mcp.has_non_ascii_letter(dropped)
            print(out.empty_state(
                "no searchable terms in %r" % query,
                "a term needs 2 or more ASCII letters or digits — %s%s"
                % (_quoted(dropped),
                   "; `boost discover %s` searches GitHub, whose code search "
                   "reads non-ASCII text" % query if script else ""),
                wrap=script))
        elif matched_before_filter and hit_cap:
            # The filter only ever saw the top k: retrieval stopped at its
            # cap, so a match in the category may sit past it, and "it
            # matches outside that category" would be a claim about the
            # whole catalogue made from one page of it.
            # Narrowed before ranking, every one of those matches came from
            # the scope, so it names the scope and only --category failed.
            print(out.empty_state(
                "none of the top %d matches for %s are %s"
                % (matched_before_filter,
                   "%r %s" % (query, _source_words(args)) if scoped
                   else repr(query),
                   "in category %r" % args.category if scoped
                   else _filter_words(args)),
                "narrow the query so those items rank higher, or drop %s"
                % ("--category" if scoped else _filter_flags(args))))
            _note_dropped_terms(dropped)
        elif matched_before_filter:
            # The query matched; only the filter emptied the list. "no
            # matches" plus a `boost discover` hint sent the user to GitHub
            # for something already on disk, never naming the filter.
            print(out.empty_state(
                "no matches for %r %s" % (query, _filter_words(args)),
                "it matches outside that %s — drop %s%s"
                % ("filter" if (args.tap or args.owner) and not scoped
                   else "category",
                   "--category" if scoped else _filter_flags(args),
                   ", or `boost browse --categories` lists them"
                   if args.category else "")))
            _note_dropped_terms(dropped)
        elif scoped:
            # Nothing in the taps the filter selected matched, and the rest of
            # the catalogue was never searched: neither "it matches outside"
            # nor `boost discover` (GitHub, not these taps) would be known.
            print(out.empty_state(
                "no matches for %r %s" % (query, _filter_words(args)),
                "drop %s to widen the search" % _source_flags(args)))
            _note_dropped_terms(dropped)
        elif setup_state:
            print(out.empty_state(untapped, config.setup_hint()))
            _note_dropped_terms(dropped)
        else:
            # The standardized ○/→ empty state, so "nothing here" reads the same
            # as every other command's; both wordings are pinned by tests.
            print(out.empty_state(
                "no matches for %r" % query,
                "try `boost discover %s` to search all of GitHub" % query))
            _note_dropped_terms(dropped)
        _skills_sh_section(query, args)
        _hint_semantic_search(engine, collapse_note)
        # Especially here: "no matches" is exactly the answer an out-of-date
        # tap set produces, and the user has no other way to suspect it.
        _hint_stale_taps()
        return 0
    # The CLI's long-standing wording for the BM25 engine differs from the label
    # rag/eval use ("BM25 full-content"), and both are load-bearing: the latter
    # is pinned in tests/eval/baseline.json. Map instead of moving either.
    ranker = _ENGINE_LABEL.get(engine, engine) if use_rag else rag.HEURISTIC_ENGINE
    # Keyed on `engine`, not `ranker`, which --smart overwrites. `use_rag`
    # means the BM25 index was built and consulted, so dense answering alone
    # can only mean BM25 matched nothing: the rows are k-NN's nearest, which
    # exist for any query. Measured: "asdfghjkl qwertyuiop" read "59 matches"
    # and, piped, offered to install the top row. Not for a query in a script
    # the index cannot read: BM25 keeps ASCII runs only, so `小红书笔记` always
    # reaches dense alone, and its relevant top hit is no keyboard mash.
    meaning_only = (use_rag and engine == rag.DENSE_ONLY_ENGINE
                    and not mcp.has_non_ascii_letter(query.split()))
    if args.smart:
        reranked = None
        if ai.available():
            with spin.Spinner("ranking %d matches with Claude" % len(scored)):
                reranked = _ai_rank(query, scored)
        if reranked:
            # Named for the route that answered, not a model nobody checked.
            scored, ranker = reranked, ai.ranker_label()
        else:
            # Fires whether AI was never available or was tried and failed —
            # a silent unranked list otherwise looks identical to a
            # deliberate BM25-only result. On stderr and unconditional on
            # --json: a script reading stdout as JSON must still learn that
            # --smart silently did nothing.
            out.warn(ai.fallback_note(), wrap=True, stream=sys.stderr)
    if args.as_json:
        # public_entry, not the raw entry: `search_blob` is index fuel
        # precomputed at scan time and can be a third of the payload. #815
        # strips it here; main had since moved this emit below --smart so the
        # rows carry `ranker`. Both hold.
        # `snippet` is the engine's passage for the row (its best chunk's
        # stored head, centred on a query term), or null where the
        # engine kept none (the substring floor), so every row has the key.
        print(json.dumps([catalog.public_entry(e)
                          | {"score": s, "ranker": ranker,
                             "snippet": snips.get(rag.entry_key(e))
                             if snips else None}
                          for e, s in scored[:args.limit]]))
        _warn_dropped_terms(dropped)
        return 0
    shown = scored[:args.limit]
    # The dot marks "a skill by this name is installed" — a name match, with
    # the known homonym caveat (13 real skills share `code-reviewer`). A lock
    # problem must never take search down with it.
    installed: set[str] = set()
    with contextlib.suppress(Exception):
        # Both scopes: a `--local` install in this project is installed too.
        installed = set(store.installed()) | set(integrity.project_skills()[1])
    # The meter reads across the whole shown page, so its fractions are one
    # screen-wide decision rather than a per-row division — see
    # out.relevance_fractions for why the top score alone cannot say it.
    fracs = out.relevance_fractions([s for _e, s in shown])
    # One column plan for the whole screen (name, kind, tap, description with
    # a stated drop order), one assembler per row — both pure and unit-tested
    # in core.output, so this loop only feeds and prints.
    # Against the *pane*: a pipe has none, and planning for `term_width()`'s
    # assumed 80 dropped the TAP column (it needs 84), so `boost search x |
    # grep owner/repo` found nothing the same search shows on a wide pane.
    # No pane (None) plans nothing to fit — see `search_layout`.
    lay = out.search_layout(out.pane_width(),
                            [out.plain(e["name"]) for e, _ in shown],
                            [str(e.get("kind") or "skill") for e, _ in shown],
                            [out.plain(e.get("tap") or "") for e, _ in shown])
    for (e, _sc), frac in zip(shown, fracs, strict=True):
        out.info(out.format_search_row(
            e["name"], e.get("description") or "",
            str(e.get("kind") or "skill"), str(e.get("tap") or ""), frac,
            curated=bool(e.get("curated")),
            installed=e["name"] in installed, lay=lay))
    if meaning_only:
        # Ahead of the cap split: k-NN fills the pool, so "top 3 of 60+
        # retrieved" is the usual shape of this case, not the exception.
        footer = out.meaning_only_footer(
            query, len(shown), searchable=bool(rag.tokenize(query)),
            reranked_by="" if ranker == engine else ranker)
    elif hit_cap:
        # `len(scored)` here is the retrieval cap, not a true count — retrieval
        # stopped at `k` and there may be more matches past it. Say what is
        # actually known (the cap), not a number that reads as exact but is an
        # artifact of `k = max(60, limit * 4)`.
        # The rows retrieval answered, not `k`: a page short of `k` (its
        # mirrors removed, a dense pool at its KNN cap) can still have more
        # past it, and "of 60+" would count the mirrors.
        footer = "top %d of %d+ retrieved · ranked by %s" % (
            len(shown), matched_before_filter, ranker)
    else:
        footer = ("%d match%s · ranked by %s"
                  % (len(scored), "" if len(scored) == 1 else "es", ranker))
    # Chrome, so fitted like the rows `search_layout` just fitted above it —
    # the same wrap-then-colour as `_hint_semantic_search`. Emitted whole it
    # measured 55 columns in a 40-column pane (the cap branch), and the
    # pane-width gate only passed because its fixture returned one match.
    for line in out.wrap(footer, max(out.term_width() - 2, 20)):
        out.info(out.role(line, "muted"))
    _note_reach(args)
    if shown and not (sys.stdout.isatty() or sys.stderr.isatty()):
        # No terminal on either stream: an agent's shell is reading, so say
        # how to read and install the top hit. On stderr, so the rows stay
        # the only stdout lines naming a hit (`boost search x | grep
        # owner/repo`); a command is data, so it is whole and unwrapped.
        # Through out.info, which flushes stdout first: a bare print to stderr
        # reached `boost search x 2>&1` -- how an agent's shell reads -- above
        # the rows still sitting in stdout's pipe buffer.
        # A top row its tap ships more than once also names its --path, or
        # the printed `boost cat tap:name` answers "matches N different".
        top = shown[0][0]
        # No install half when no keyword matched: the top row is the
        # nearest neighbour of whatever was typed, not an answer to it.
        out.info(out.role(out.search_next_step(
            top["name"], top.get("tap") or "", catalog.same_tap_path(top),
            install=not meaning_only),
            "muted", stream=sys.stderr), stream=sys.stderr)
    if use_rag:
        _note_stem_expansions(query)
        _note_dropped_terms(dropped)
    _skills_sh_section(query, args)
    _hint_semantic_search(engine, collapse_note)
    _hint_stale_taps()
    return 0


def _note_reach(args) -> None:
    """How far this search reached, under the footer (``mcp.cli_reach_note``).

    Hit path only, and never under ``--json``: like the footer and the hints
    it is chrome, and stderr there carries only notices that change what
    stdout means. The empty states keep their own wording — the miss already
    names `boost discover`, and the rest searched nothing or matched locally.
    A machine with only boost's own tap reaches this path too (the no-taps
    error counts the builtin), so its line says nothing is tapped yet.
    Wrapped before colouring, as the footer above it is, so the backtick
    command stays whole and every line carries its own reset.
    """
    keep = catalog.source_filter(args.tap, args.owner)
    note = mcp.cli_reach_note(
        builtin.configured_tap_count(),
        kept=None if keep is None else builtin.configured_tap_count(keep))
    for line in out.wrap(note, max(out.term_width() - 2, 20)):
        out.info(out.role(line, "muted"))


def _skills_sh_section(query: str, args) -> None:
    """The opt-in skills.sh block, after the local rows (core/skillssh.py)."""
    for i, line in enumerate(skillssh.section(
            query, force=args.skills_sh, owner=getattr(args, "owner", None),
            tap=getattr(args, "tap", None))):
        out.info(line if i else out.role(line, "muted"))


def _category_filter(args):
    """The --category predicate, or None if unset."""
    if not args.category:
        return None
    categories = _tap_categories()
    return lambda e: catalog.matches_category(e, args.category, categories)


def _search_filter(args):
    """One predicate for --category, --tap and --owner, or None if unset."""
    tests = []
    category = _category_filter(args)
    if category is not None:
        tests.append(category)
    source = catalog.source_filter(args.tap, args.owner)
    if source is not None:
        tests.append(lambda e: source(str(e.get("tap") or "")))
    if not tests:
        return None
    return lambda e: all(t(e) for t in tests)


def _filter_words(args) -> str:
    """The active filters as a phrase: "in category 'x' from tap 'y'"."""
    return " ".join(filter(None, (
        "in category %r" % args.category if args.category else "",
        _source_words(args))))


def _source_words(args) -> str:
    """The source filters as a phrase: "from tap 'y' by owner 'z'"."""
    return " ".join(filter(None, (
        "from tap %r" % args.tap if args.tap else "",
        "by owner %r" % args.owner if args.owner else "")))


def _any_entry(_entry: dict) -> bool:
    """`retrieve_filtered`'s ``keep`` for a scope with no --category."""
    return True


def _source_flags(args) -> str:
    """The source flags to drop when nothing in the scope matched: dropping
    --category returns the same empty page."""
    return " or ".join(f for f, v in (("--tap", args.tap),
                                      ("--owner", args.owner)) if v)


def _filter_flags(args) -> str:
    """The flags to drop to widen the search: "--category" or "--tap"."""
    return " or ".join(f for f, v in (("--category", args.category),
                                      ("--tap", args.tap),
                                      ("--owner", args.owner)) if v)


def _check_source_filters(args) -> None:
    """Refuse a --tap/--owner no configured tap answers to."""
    why = catalog.unmatched_source(args.tap, args.owner,
                                   (t.name for t in registry.list_taps()))
    if why:
        raise BoostError(why, hint="`boost taps` lists them" + (
            "; `boost tap %s` adds it" % args.tap
            if args.tap and why.startswith("no tap named") else ""))


def _collapse_ignored(args) -> str | None:
    """The note for a ``--collapse-near-duplicates`` this search dropped.

    The collapse reads stored vectors, so with no dense index `retrieve_any`
    skips it (``dense.ready()``, the same gate) and the output was identical
    to a run without the flag. The remedy is :func:`dense.fix_hint`'s, the
    table `boost doctor` and the hint below read too.
    """
    if not args.collapse_dupes:
        return None
    from ..core import dense
    if dense.ready():
        return None
    st = dense.status()
    return ("--collapse-near-duplicates needs the dense index, so this search "
            "ignored it — %s" % dense.fix_hint(st.get("reason", ""), st))


def _note_stem_expansions(query: str) -> None:
    """Say when a query term was widened to the word actually indexed.

    Staying quiet would be a worse answer than the old empty one: the user
    asked for `brainstorm` and is looking at results for `brainstorming`, and
    only one of those is a word they typed.
    """
    subs = rag.stem_expansions(rag.tokenize(query))
    if not subs:
        return
    said = ", ".join("%r" % term for term in subs)
    shown = ", ".join("%r" % term for term in subs.values())
    out.info(out.role(out.truncate(
        "no exact match for %s — showing %s" % (said, shown),
        max(0, out.term_width() - 2)), "muted"))


#: How the index's own rule reads to someone who just lost a word to it.
_TERM_RULE = "a term needs 2 or more ASCII letters or digits"


#: Why a query of only stopwords or punctuation searched nothing.
_IGNORED_RULE = ("common words (the, and, how, …) and punctuation are not "
                 "indexed — add a word that names the task")


def _quoted(terms: list[str]) -> str:
    return ", ".join("%r" % t for t in terms)


def _note_dropped_terms(dropped: list[str]) -> None:
    """Say which words were not searched, next to the results they are not in.

    The erasure was the defect. `boost search 'c++ testing'` answered with
    results for `testing` and said nothing, so it was byte-identical to
    `boost search 'c# testing'` and to `boost search testing` — three
    questions, one answer, no way to tell from the output. Aliasing rescues
    the languages boost can name (`rag.SYMBOL_ALIASES`); this is for the rest,
    where the honest answer is that the word never reached an index.
    """
    if not dropped:
        return
    out.info(out.role(out.truncate(
        "not searched: %s — %s" % (_quoted(dropped), _TERM_RULE),
        max(0, out.term_width() - 2)), "muted"))


def _warn_dropped_terms(dropped: list[str]) -> None:
    """The same fact on stderr, so `--json` cannot swallow it.

    Same contract as this command's `--smart` fallback note: a script reading
    stdout as JSON must still learn that half its query was discarded, and an
    empty `[]` is exactly what a genuine miss looks like.
    """
    if not dropped:
        return
    out.warn("not searched: %s — %s" % (_quoted(dropped), _TERM_RULE),
             wrap=True, stream=sys.stderr)


def _hint_stale_taps() -> None:
    """Mention old tap clones. One `stat`, and never a network call.

    Search deliberately does not refresh the taps themselves. A refresh is a
    `git fetch` per tap — ~1.6 s each, minutes across a real install — so doing
    it inline would turn a sub-second command into a wait, and doing it in the
    background would mean unannounced network egress plus writes to the very
    caches the search is reading. Worse, a tap's commit is load-bearing for
    dense vectors, so a silent update would strand imported shards as stale.

    So: say it, do not do it. The marker's mtime answers "how long ago" for the
    price of one stat, and a machine that has never refreshed says nothing at
    all rather than inventing an age.
    """
    if _hint_stale_shards():
        return
    age = registry.refresh_age_days()
    if age is None or age < registry.STALE_TAPS_DAYS:
        return
    out.info(out.role(
        "taps last refreshed %d days ago — `boost update --taps-only`"
        % int(age), "muted"))


def _hint_stale_shards() -> bool:
    """Mention un-ingested published vectors. One `stat`, and never a network call.

    The published manifest is ~170 KB, so checking it inline would be cheap —
    and cheapness is not the argument. Acting on the answer means moving taps
    and downloading hundreds of megabytes, which cannot happen inside a
    sub-second search, so the most an inline check could ever produce is this
    one line: the same line, for the price of a network round trip on every
    query and unannounced egress at that. The marker's mtime answers it for
    free, and a machine that has never ingested a shard says nothing rather
    than inventing an age.

    Returns True when it printed, so the tap-age hint stays quiet. The remedy
    named here moves the taps as well, and two staleness lines under one set of
    results is how a hint turns into noise.
    """
    from ..core import shards
    age = shards.sync_age_days()
    if age is None or age < shards.STALE_SHARDS_DAYS:
        return False
    from ..core import dense
    if not dense.status().get("ready"):
        # Vectors that are not serving queries cannot be stale in a way the
        # user can act on; `_hint_semantic_search` owns that conversation.
        return False
    out.info(out.role(
        "prebuilt vectors last refreshed %d days ago — `boost update --shards`"
        % int(age), "muted"))
    return True


def _hint_semantic_search(engine: str, note: str | None = None) -> None:
    """Say that a better engine exists, when BM25 answered alone.

    ``note`` replaces the hint when a flag that needs the dense index was
    ignored (:func:`_collapse_ignored`): it names the same remedy, so the
    two together would say it twice.

    `boost search` reported which engine *ran* and never that a better one was
    available, so a user who installed the extra but never reindexed had no way
    to learn the semantic search they think they enabled has never once run.
    That is the silent half of the three-things-must-line-up problem, and
    `boost doctor` was the only surface that said anything about it.

    Deliberately quiet: one muted line, only when dense contributed nothing, and
    naming the ONE next action rather than the whole setup. The remedy comes
    from core.dense.fix_hint — the same table doctor reads — so the two surfaces
    can never disagree about whether an API key is needed.
    """
    msg = note or _semantic_hint(engine)
    if not msg:
        return
    # Wrap to the pane like every other row here: at COLUMNS=60 the longest
    # remedy is 82 characters and would be the one line in this output that
    # blows the terminal width. `break_long_words=False` keeps the shell command
    # runnable — a copy-pasteable `pip install ...` matters more than a hard
    # clamp, and _FIX is tested to hold no token long enough to overflow.
    # `- 2` pays for the indent `out.info` adds: wrapping to the full width and
    # then indenting is what put this hint one column over the pane. Wrap
    # first, colour each line after — `out.role` brackets its argument with a
    # start code and a reset, so colouring first and splitting after leaves the
    # first line unterminated and the second uncoloured.
    for line in out.wrap(msg, max(out.term_width() - 2, 20)):
        out.info(out.role(line, "muted"))


def _semantic_hint(engine: str) -> str | None:
    """:func:`_hint_semantic_search`'s line, or None when it has nothing to
    say."""
    if engine != "BM25 full-content":
        # Anything else either already used vectors ("dense vectors", "hybrid
        # RRF") or is the frontmatter fallback, where the BM25 index failed to
        # build — a louder problem that this hint would only paper over.
        return None
    from ..core import dense
    st = dense.status()
    if st.get("ready"):
        return None
    return "semantic search is off — %s" % dense.fix_hint(st.get("reason", ""),
                                                         st)


def _shard_io(args) -> int:
    """`--export-shard` / `--import-shard`, the two halves of a prebuilt shard.

    Embedding is ~1.2 s/chunk on CPU — 74 minutes for 743 entries — so without
    a way to move vectors between machines the keyless tier is available in
    principle and unreachable in practice. Import validates rather than trusts;
    see `dense.import_shard` for why a mismatched shard must be refused instead
    of merged.
    """
    from ..core import dense
    if args.export_shard:
        shard = dense.export_shard(args.export_shard)
        if not shard.get("chunks"):
            raise BoostError("no vectors for %r" % args.export_shard,
                            hint="build them first with `boost reindex --dense`")
        print(json.dumps(shard))
        return 0
    path = Path(args.import_shard)
    try:
        shard = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BoostError("cannot read shard %s: %s" % (path, exc)) from exc
    tap = str(shard.get("tap") or "")
    commit = rag._tap_commits().get(tap.replace("/", "__"), "")
    ok, reason = dense.import_shard(shard, commit=commit)
    if not ok:
        raise BoostError("shard refused — %s" % reason,
                        hint="`boost reindex --dense` embeds it locally instead")
    out.ok("%s: %s" % (tap, reason))
    return 0


def _fetch_shards(args) -> int:
    """`--fetch-shards`: the published half of the keyless tier, on demand.

    Separate from `boost quickstart` because the two answer different
    questions. Quickstart sets a machine up; this refreshes vectors on one that
    is already tapped, including taps quickstart never touches.
    """
    from ..core import dense, shards
    if not registry.list_taps():
        raise BoostError("no taps configured — nothing to fetch",
                        hint=registry.empty_state_hint(
                            "`boost quickstart` taps the defaults and fetches "
                            "their vectors in one pass"))
    manifest = shards.fetch_manifest()
    why = shards.incompatible(manifest)
    if why:
        # `wrap=True`: this refusal is a sentence, not a label and a
        # path, and it printed at 111 columns with a 173-column hint
        # under it at every pane width.
        raise BoostError("published shards cannot serve this machine — %s"
                        % why, hint=shards.remedy(manifest), wrap=True)
    commits = rag._tap_commits()
    stored = dense.tap_commits()
    by_name = {t.name: commits.get(t.safe_name, "") for t in registry.list_taps()}
    built = {t.name: stored.get(t.safe_name, "") for t in registry.list_taps()}
    results = shards.sync(
        list(by_name), by_name, manifest=manifest, built=built,
        # Progress goes to stdout, and so does the JSON: emitting both left
        # `--json` printing "fetching ..." lines ahead of the document, which
        # no parser can read past.
        on_event=None if args.as_json else _shard_event)
    if args.as_json:
        print(json.dumps({"shards": results}, indent=2))
        return 0
    got = [r for r in results if r["status"] == "imported"]
    current = [r for r in results if r["status"] == "current"]
    total = sum(int(r.get("chunks") or 0) for r in got)
    if got:
        out.ok("imported %d shard(s), %s chunks — no embedding needed"
               % (len(got), format(total, ",")))
    if current:
        # Nothing to download: the store already holds vectors for exactly
        # the commit the manifest publishes. Reported alongside `got` rather
        # than instead of it — a run that imports some shards and finds the
        # rest already current has two things to say, and an `elif` here said
        # only the first.
        out.info(out.role("%d shard(s) already up to date — nothing to fetch"
                          % len(current), "muted"))
    if not got and not current:
        # Not a success line. Nothing landed, and saying "imported 0" with a
        # tick reads as a job well done to the one user who most needs to know
        # their vectors are still missing.
        out.warn("no published vectors matched your taps")
    missing = [r["tap"] for r in results
               if r["status"] not in ("imported", "current")]
    if missing:
        out.info(out.role("%d tap(s) without usable vectors: %s"
                          % (len(missing), ", ".join(missing[:5])
                             + (" …" if len(missing) > 5 else "")), "muted"))
        if any(r["status"] == "refused" for r in results):
            # A refusal here is almost always "the tap has moved past the
            # commit these vectors describe", which local embedding is the
            # expensive answer to and `--shards` is the cheap one: it moves the
            # tap back onto a published commit instead.
            out.info("taps that moved past their vectors: `boost update --shards`")
        out.info("embed those locally with `boost reindex --dense`")
    return 0


def _fetch_index(args) -> int:
    """`--fetch-index`: download the published keyword index for every tap.

    The keyword twin of `--fetch-shards`, and the one every machine can use:
    a keyword shard needs no embedding backend and no key. It is also the only
    way a machine restored with `boost catalog --import` — catalogues, no
    clones — gets an index of item *bodies* rather than of their labels.
    """
    from ..core import shards
    if not registry.list_taps():
        raise BoostError("no taps configured — nothing to fetch",
                        hint=registry.empty_state_hint())
    manifest = shards.fetch_manifest()
    why = shards.keyword_incompatible(manifest)
    if why:
        raise BoostError("the published keyword index cannot serve this "
                        "machine — %s" % why,
                        hint="`boost reindex` builds it locally instead",
                        wrap=True)
    commits = rag._tap_commits()
    by_name = {t.name: commits.get(t.safe_name, "") for t in registry.list_taps()}
    results = shards.sync_keyword(
        list(by_name), by_name, manifest=manifest,
        built=rag.complete_tap_commits(),
        on_event=None if args.as_json else _shard_event)
    if args.as_json:
        print(json.dumps({"keyword": results}, indent=2))
        return 0
    got = [r for r in results if r["status"] == "imported"]
    current = [r for r in results if r["status"] == "current"]
    if got:
        out.ok("imported the keyword index for %d tap(s), %s items"
               % (len(got), format(sum(int(r.get("docs") or 0) for r in got),
                                   ",")))
    if current:
        out.info(out.role("%d tap(s) already indexed at the published commit"
                          % len(current), "muted"))
    if not got and not current:
        out.warn("no published keyword index matched your taps")
    missing = [r["tap"] for r in results
               if r["status"] not in ("imported", "current")]
    if missing:
        out.info(out.role("%d tap(s) without a usable published index: %s"
                          % (len(missing), ", ".join(missing[:5])
                             + (" …" if len(missing) > 5 else "")), "muted"))
        out.info("`boost reindex` indexes those locally")
    return 0


def _shard_event(tap: str, status: str, detail: str) -> None:
    """Progress for one shard, quiet enough to run over forty taps."""
    if status == "downloading":
        out.info(out.role("fetching %s %s" % (tap, detail), "muted"))
    elif status in ("failed", "refused"):
        out.info(out.role("%s: %s%s" % (tap, status,
                                        " (%s)" % detail if detail else ""),
                          "muted"))


def cmd_reindex(argv):
    """Build/refresh the full-content (RAG) search index over tapped items."""
    p = cliparse.parser(
        prog="boost reindex",
        description="Build/refresh the full-content search index")
    p.add_argument("--force", action="store_true",
                   help="reindex every tap, ignoring cached commits")
    p.add_argument("--dense", action="store_true",
                   help="also embed chunks into the opt-in dense vector store "
                        "(needs the `rag` extra; no API key required)")
    p.add_argument("--export-shard", type=util.nonempty_str, metavar="TAP",
                   help="write TAP's prebuilt vectors to stdout as JSON, for "
                        "publishing so others need not re-embed them")
    p.add_argument("--import-shard", type=util.nonempty_str, metavar="FILE",
                   help="merge a prebuilt vector shard, skipping the embed "
                        "cost; refused unless it matches this store's backend "
                        "and the tap's current commit")
    p.add_argument("--fetch-shards", action="store_true",
                   help="download and import published vectors for every tap "
                        "that has them, instead of embedding locally")
    p.add_argument("--fetch-index", action="store_true",
                   help="download and import the published keyword index for "
                        "every tap at its published commit, instead of "
                        "building it locally (no key or extra needed)")
    p.add_argument("--json", action="store_true", dest="as_json",
                   help="machine-readable output")
    args = p.parse_args(argv)
    if args.export_shard or args.import_shard:
        return _shard_io(args)
    if args.fetch_shards:
        return _fetch_shards(args)
    if args.fetch_index:
        return _fetch_index(args)
    if not registry.list_taps():
        raise BoostError("no taps configured — nothing to index",
                        hint=registry.empty_state_hint())
    with spin.Spinner("building full-content index"):
        stats = rag.build(force=args.force)
    dense_stats = None
    if args.dense:
        # Imported lazily (only on `--dense`) so the optional dense/embedding
        # stack never loads for the common offline commands this module also
        # holds — count, stats, trending, plain search. See the import-budget
        # gate (scripts/import_budget.py).
        from ..core import embed
        with spin.Spinner("embedding chunks into the dense store") as sp:
            dense_stats = _reindex_dense(args.force, spinner=sp)
    if args.as_json:
        print(json.dumps({"bm25": stats, "dense": dense_stats}
                         if args.dense else stats))
        return 0
    out.ok("indexed %d passages across %d items from %d tap%s"
           % (stats["docs"], stats["entries"], stats["taps"],
              "" if stats["taps"] == 1 else "s"))
    if stats["reused"]:
        out.info(out.role("reused %d unchanged tap%s; reindexed: %s"
                       % (len(stats["reused"]),
                          "" if len(stats["reused"]) == 1 else "s",
                          ", ".join(stats["reindexed"]) or "none"), "muted"))
    # The line that was missing. `boost catalog --import` restores catalogues
    # with no repositories cloned, so every entry indexes from its frontmatter
    # and the count above reads exactly as it does for a full corpus. Say what
    # the index actually holds, in the share of TEXT rather than of documents —
    # a document share reads 100% until it reads 0%.
    #
    # The share quoted is of the tokens THIS INDEX holds, and the sentence says
    # so. It used to read "this index holds N% of the searchable text", which
    # is a share of the corpus — a number nothing here can compute, because the
    # bodies that were never read have no token count to compare against. Since
    # a body runs about an order of magnitude longer than the metadata standing
    # in for it, that reading overstated badly in exactly the partly-cloned case
    # this warning exists for: a half-cloned index announced itself as 94%
    # complete, and one unreadable file among a thousand rendered as "100.0% of
    # the searchable text" inside a warning about missing text.
    if stats["metadata_only"]:
        share = rag.index_completeness() or {}
        tokens = share.get("tokens") or 0
        meta_tokens = share.get("metadata_only_tokens") or 0
        # No tokens at all means nothing but metadata got as far as the index,
        # so 100% is the honest reading rather than a division to protect.
        meta_pct = (100.0 * meta_tokens / tokens) if tokens else 100.0
        out.warn("%d of %d indexed items have no body text — their registries "
                 "are not cloned here, so only their catalog metadata was "
                 "indexed, and that metadata is %.1f%% of everything this "
                 "index holds. `boost reindex --fetch-index` downloads "
                 "their published index; or clone them with `boost update` "
                 "and re-run `boost reindex --force`."
                 % (stats["metadata_only"], stats["docs"], meta_pct),
                 wrap=True)
    if args.dense:
        if dense_stats is None:
            from ..core import dense
            st = dense.status()
            # The extra is here and cannot load, or is here without the
            # model runtime this interpreter has no wheel for: "install the
            # extra" would name the step this machine already took.
            note = (dense.fix_hint(st["reason"], st)
                    if st["reason"] in ("no-extension-load", "no-local-wheel")
                    else embed.fallback_note())
            out.warn("dense index skipped — %s" % note, wrap=True)
        elif dense_stats.get("refused"):
            from ..core import dense
            msg, fix = dense.refusal_text(dense_stats)
            out.warn(msg, wrap=True)
            out.dim("hint: %s" % fix, wrap=True, indent=2)
        else:
            failed = dense_stats.get("failed") or []
            model_error = dense_stats.get("model_error")
            if model_error:
                # Before the per-tap line, and instead of its guess at a
                # cause: "rate limit, quota" describes an API provider, and
                # sent a local-model user looking for an account they lack.
                # A load failure is not a network problem, so it is not told
                # to find a better network.
                tail = ("" if model_error.get("stage") == "load" else
                        "; rerun `boost reindex --dense` on a network that "
                        "reaches huggingface.co")
                out.warn("%s — searches use BM25 until it works%s"
                         % (embed.local_failure_text(model_error), tail),
                         wrap=True)
            if failed:
                cause = ("The local model could not be used"
                         if model_error else
                         "The provider rejected those batches (rate limit, "
                         "quota, or oversized input)")
                out.warn("embedding failed for %d tap(s) — %d passages stored. "
                         "%s; their commits were not recorded, so a rerun "
                         "retries them." % (len(failed), dense_stats["chunks"],
                                            cause))
            elif not dense_stats["chunks"]:
                # Reporting success with an empty store sent a real user chasing
                # the wrong cause: a stale run can mark every tap "built", so the
                # reuse path skips everything and stores nothing.
                out.warn("the dense vector store is empty — %d tap(s) were "
                         "reused as already-built. Rebuild with "
                         "`boost reindex --dense --force`."
                         % len(dense_stats["reused"]))
            else:
                # `chunks` is the store TOTAL, not this run's work, so on an
                # incremental run "embedded 657,587 passages" described an
                # afternoon of CPU that did not happen. `added` is what this
                # run actually paid for.
                added = dense_stats.get("added", dense_stats["chunks"])
                out.ok("embedded %d passage%s (%s) — the dense store holds %d"
                       % (added, "" if added == 1 else "s",
                          dense_stats["provider"], dense_stats["chunks"]))
                # The saving the tap-level line cannot show: a tap appears in
                # `reindexed` the moment its commit moves, so a run that reused
                # every entry inside three moved taps otherwise reads as three
                # taps fully re-embedded.
                kept = dense_stats.get("reused_entries") or 0
                if kept:
                    out.info(out.role(
                        "reused %d unchanged item%s inside %d moved tap%s — "
                        "only %d item%s changed"
                        % (kept, "" if kept == 1 else "s",
                           len(dense_stats["reindexed"]),
                           "" if len(dense_stats["reindexed"]) == 1 else "s",
                           dense_stats.get("embedded_entries") or 0,
                           "" if dense_stats.get("embedded_entries") == 1
                           else "s"), "muted"))
            if dense_stats.get("quantized"):
                out.ok("quantized %d existing vectors — dense search no longer "
                       "scans the whole store on every query"
                       % dense_stats["quantized"])
            if dense_stats.get("deduplicated"):
                out.ok("reclaimed %d duplicate vector%s — registries paste the "
                       "same text, and the store now holds one copy of each"
                       % (dense_stats["deduplicated"],
                          "" if dense_stats["deduplicated"] == 1 else "s"))
    journal.log("reindex", "%d passages" % stats["docs"],
                entries=stats["entries"])
    return 0


def _embed_progress(spinner):
    """A callback that rewrites the spinner's label with real numbers.

    Embedding is the longest thing boost does — tens of thousands of distinct
    chunks at roughly a second each for a full catalogue — and it ran under a
    fixed label for hours. "embedding chunks into the dense store" is
    indistinguishable from a hang, which is exactly how it was reported.

    The rate comes from this run rather than a constant, because the two
    backends differ by an order of magnitude and a local model's throughput
    depends on the machine. Until a batch has finished there is nothing to
    estimate from, so it says the total and nothing else rather than guessing.
    """
    started = time.monotonic()

    def report(done: int, total: int) -> None:
        if spinner is None or not total:
            return
        pct = 100.0 * done / total
        # The bar first, because it is the part that answers the question the
        # user actually has — "is this moving?" — at a glance, before any of
        # the digits are read. `spin.bar` is the same determinate bar the rest
        # of the CLI draws, so this looks like boost rather than like a
        # second progress convention.
        label = "embedding %s %d%% · %s/%s chunks" % (
            spin.bar(done, total, width=16), int(pct),
            format(done, ","), format(total, ","))
        elapsed = time.monotonic() - started
        if done and elapsed > 1:
            remaining = (total - done) * (elapsed / done)
            if remaining >= 1:
                label += " · ~%s left" % util.human_duration(remaining)
        spinner.label = label

    return report


def _reindex_dense(force, spinner=None):
    """Build the dense vector store; returns stats or None when unavailable."""
    # Local import: the dense/embedding engines are opt-in (`search --dense`),
    # so they stay out of startup for every other command in this module.
    from ..core import dense, embed
    if not dense.have_backend() or not embed.available():
        return None
    # Convert a pre-quantization store first, so a user who reindexes gets the
    # speedup without having to know the word "quantize". It re-encodes vectors
    # already on disk — no provider call, no cost — and `build` below then adds
    # only what changed. Doing it after would quantize, then write float32 rows
    # into a store that no longer has a float32 table.
    migrated = dense.quantize()
    # Then collapse the byte-identical copies, in that order and not the other:
    # `quantize` moves vectors out of `vec_chunks` one rowid at a time and
    # would refuse a store whose vector rows no longer match its chunk rows,
    # which is exactly what deduplicating first produces. Both are offline and
    # free — they re-encode and re-key what is already on disk — so a user gets
    # the disk back without having to know either word.
    collapsed = dense.deduplicate()
    # This command is the remedy `dense.fix_hint` names for a local model that
    # could not be fetched, so it must actually try: searches hold a retry
    # back for an hour after a failure, and a build whose taps are all reused
    # embeds nothing and would otherwise never touch the model at all.
    embed.retry_local()
    stats = dense.build(force=force, on_progress=_embed_progress(spinner))
    if isinstance(stats, dict) and stats.get("refused"):
        return stats            # nothing was written; the caller words it
    if migrated and isinstance(stats, dict):
        stats = stats | {"quantized": migrated["chunks"]}
    if collapsed and isinstance(stats, dict) and collapsed["freed"]:
        stats = stats | {"deduplicated": collapsed["freed"]}
    # Read after the build, not from the retry: a first build on a machine
    # that cannot fetch the model has nothing to retry and fails inside it.
    failure = embed.local_failure() if embed.provider() == "local" else None
    if failure and isinstance(stats, dict):
        stats = stats | {"model_error": failure}
    return stats


def cmd_index(argv):
    """Build ~/.boost/cache/discovery.json via `gh api` code search."""
    p = cliparse.parser(
        prog="boost index",
        description="Build the discovery registry via GitHub Code Search")
    p.add_argument("query", nargs="*",
                   help="narrow the sample to these terms (default: any SKILL.md)")
    p.add_argument("--limit", type=util.positive_int, default=300,
                   help="max skill files to index (default 300)")
    p.add_argument("--json", action="store_true", dest="as_json",
                   help="machine-readable output")
    args = p.parse_args(argv)
    if not shutil.which("gh"):
        raise BoostError("the GitHub CLI (gh) is required to build the index",
                        hint="brew install gh && gh auth login")
    query = " ".join(t for t in args.query if t.strip())
    # Unqueried, this samples whatever code search happens to rank first, so an
    # untargeted build is a lucky draw rather than a corpus. Callers who know
    # what they are after can now aim it.
    q = "filename:SKILL.md" + ((" " + query) if query else "")
    items: list[dict] = []
    total = 0
    pages = min((max(1, args.limit) + 99) // 100, 10)  # code search caps at 1000
    for page in range(1, pages + 1):
        spin.progress(page, pages, "searching GitHub for SKILL.md")
        if page > 1:
            time.sleep(1)  # stay under the code-search rate limit
        proc: subprocess.CompletedProcess[str] | None
        silent_for: float = 0
        try:
            # Bounded on silence, not on length (discovery_core.run_gh).
            proc = discovery_core.run_gh(
                util.resolve_exe(
                    ["gh", "api", "-H", "Accept: application/vnd.github+json",
                     "search/code?q=%s&per_page=100&page=%d"
                     % (urllib.parse.quote(q, safe=":"), page)]),
                timeout=discovery_core.GH_SEARCH_TIMEOUT)
        except subprocess.TimeoutExpired as e:
            # Handled as gh failing the page, which is what its own 60 s
            # deadline did before this bound came under it: the same
            # headline, and a later page keeps what the earlier ones fetched.
            # Only the hint differs — gh's Go error named no cause.
            proc, silent_for = None, float(e.timeout)
        except OSError as e:
            spin.progress_clear()
            raise BoostError("gh api timed out on page %d" % page, hint=str(e)) from e
        if proc is None or proc.returncode != 0:
            spin.progress_clear()
            if not items:
                raise BoostError("GitHub code search failed",
                                 hint=discovery_core.gh_timeout_hint(
                                     silent_for)
                                 if proc is None
                                 else discovery_core.gh_failure_hint(
                                     proc.stderr or proc.stdout or "",
                                     proc.returncode))
            out.warn("page %d failed — keeping the %d items fetched so far"
                     % (page, len(items)))
            break
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError:
            spin.progress_clear()
            raise BoostError("gh api returned unparseable JSON",
                            hint="try `boost index` again, or `gh auth status`") from None
        if page == 1:
            total = int(data.get("total_count") or 0)
        batch = data.get("items") or []
        for it in batch:
            # `filename:SKILL.md` also matches `flutter-skill.md`; the index
            # keeps only the file a tap would index as a skill.
            if not discovery_core.is_skill_file(it.get("path", "")):
                continue
            repo = it.get("repository") or {}
            items.append({
                "repo": repo.get("full_name", "?"),
                "path": it.get("path", ""),
                "url": it.get("html_url", ""),
                "description": repo.get("description") or "",
            })
            if len(items) >= args.limit:
                break
        if len(items) >= args.limit or len(batch) < 100:
            break
    dpath = _discovery_path()
    if not discovery_core.should_write_index(len(items), dpath.exists()):
        prev = _index_item_count(dpath)
        # stderr under --json: the notice has to survive, and putting it on
        # stdout would corrupt the payload it accompanies. Same rule out.warn
        # documents for the commands that speak JSON there.
        out.warn("no SKILL.md files match %s — keeping the previous index "
                 "of %d entries" % (query or "your query", prev),
                 stream=sys.stderr if args.as_json else None)
        if args.as_json:
            print(json.dumps({"written": False, "indexed": 0, "repos": 0,
                              "github_total": total, "query": query,
                              "previous": prev}, indent=2))
        return 0
    paths.ensure_dirs()
    dpath.write_text(json.dumps(
        {"generated": util.now_iso(), "github_total": total, "query": query,
         "items": items}, indent=1), encoding="utf-8")
    repos = len({it["repo"] for it in items})
    journal.log("index", "%d skill files" % len(items), total=total)
    if args.as_json:
        print(json.dumps({"written": True, "indexed": len(items),
                          "repos": repos, "github_total": total,
                          "query": query, "path": str(dpath)}, indent=2))
        return 0
    out.ok("indexed %d skill files across %d repos (GitHub reports %d total)"
           % (len(items), repos, total))
    return 0


# What the last :func:`github_skill_search` failure said, for its caller to
# word. Beside the return value rather than in it: the function's `list | None`
# shape is what the tests (and any caller) patch, and the MCP server is long
# running, so every call resets it before it can fail.
_last_failure = ""
# Its exit status, when `gh` ran and failed: 4 is "not logged in" whatever
# words a gh release prints with it.
_last_returncode: int | None = None
# The bound, in seconds, when the last search ran out of it rather than fail:
# GitHub said nothing at all, and the hint says so instead of quoting Python.
_last_timed_out: float | None = None


def github_skill_search_error() -> str:
    """What `gh` said when the last :func:`github_skill_search` returned None.

    `gh`'s stderr (or stdout, or the exec error), for
    :func:`discovery_core.gh_failure_hint` to word: a rate limit and a missing
    login used to read alike, as "check `gh auth status`". Empty after a
    success, and when `gh` is not installed — callers check that themselves.
    """
    return _last_failure


def github_skill_search_hint() -> str:
    """:func:`github_skill_search_error`, worded as the one-line next step."""
    if _last_timed_out is not None:
        return discovery_core.gh_timeout_hint(_last_timed_out)
    return discovery_core.gh_failure_hint(_last_failure, _last_returncode)


def github_skill_search_timed_out() -> float | None:
    """The bound the last :func:`github_skill_search` ran out of, else None."""
    return _last_timed_out


def github_skill_search(query="", limit=20):
    """One-shot GitHub code search for SKILL.md repos (Phase-3 MCP reach-out).

    Returns a list of ``{repo, path, url, description, fragment}`` dicts, or
    ``None`` when the `gh` CLI is unavailable or the search fails — so callers
    degrade gracefully instead of raising; :func:`github_skill_search_error`
    then says why. Unlike :func:`cmd_index` this fetches a single page and
    writes no cache: it is sized for an interactive call, not a full corpus
    build.

    It asks for the text-match media type, which adds GitHub's excerpt of
    each matched file to the same response. ``fragment`` is the first
    non-empty one, raw, or ``""``: :func:`discovery_core.clean_fragment`
    decides what of it may be shown.
    """
    global _last_failure, _last_returncode, _last_timed_out
    _last_failure, _last_returncode, _last_timed_out = "", None, None
    if not shutil.which("gh"):
        return None
    q = "filename:SKILL.md"
    if query and query.strip():
        q += " " + query.strip()
    per_page = max(1, min(int(limit), 100))
    try:
        # Bounded on silence, not on length (discovery_core.run_gh); the
        # bound is read at call time, one constant in core for every path.
        proc = discovery_core.run_gh(
            util.resolve_exe(
                ["gh", "api", "-H",
                 "Accept: application/vnd.github.text-match+json",
                 "search/code?q=%s&per_page=%d&page=1"
                 % (urllib.parse.quote(q, safe=":"), per_page)]),
            timeout=discovery_core.GH_SEARCH_TIMEOUT)
    except subprocess.TimeoutExpired as e:
        _last_timed_out = float(e.timeout)
        _last_failure = discovery_core.gh_timeout_hint(_last_timed_out)
        return None
    except OSError as e:
        _last_failure = str(e)
        return None
    if proc.returncode != 0:
        _last_failure = proc.stderr or proc.stdout or ""
        _last_returncode = proc.returncode
        return None
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        _last_failure = "gh api returned unparseable JSON"
        return None
    items = []
    for it in (data.get("items") or [])[:per_page]:
        repo = it.get("repository") or {}
        items.append({
            "repo": repo.get("full_name", "?"),
            "path": it.get("path", ""),
            "url": it.get("html_url", ""),
            "description": repo.get("description") or "",
            "fragment": _first_fragment(it.get("text_matches")),
        })
    return items


def _first_fragment(matches) -> str:
    """The first non-empty string ``fragment`` in a hit's ``text_matches``.

    Parsed JSON from the network: a list is expected, and anything else in
    it (a non-dict entry, a null or numeric fragment) is skipped, not fatal.
    """
    if not isinstance(matches, list):
        return ""
    for m in matches:
        fragment = m.get("fragment") if isinstance(m, dict) else None
        if isinstance(fragment, str) and fragment:
            return fragment
    return ""


def _with_path(rows):
    """Give each :func:`discovery_core.group_by_repo` row its ``path`` column.

    The table's path cell and a ``--json`` row's ``path`` key predate
    ``paths``: both name the shallowest match, which ``paths`` leads with.
    """
    return [r | {"path": r["paths"][0]} for r in rows]


def _by_repo(hits):
    """Collapse per-file hits into one row per repository (with ``path``).

    Code search returns a row per matching SKILL.md, so a repo carrying several
    skills — or mirroring them into per-agent plugin directories — can fill the
    whole limit with itself. What `discover` is for is naming a repo worth
    tapping, so the repo is the unit that belongs on screen. The grouping is
    :func:`discovery_core.group_by_repo`, shared with the MCP tool.
    """
    return _with_path(discovery_core.group_by_repo(hits))


def tapped_predicate():
    """``repo -> bool``: whether a GitHub ``owner/repo`` is tapped here.

    The test :func:`registry.untapped_repos` applies, as a predicate for
    :func:`discovery_core.shape`, with the tap list read once per call rather
    than once per hit. Same key, so `Octo/Skills` from GitHub is the tap of
    `https://github.com/octo/skills.git` on both paths.
    """
    keys = registry.tapped_source_keys()
    return lambda repo: registry._source_key(
        "https://github.com/%s" % repo) in keys


# Code search caps a page at 100, and the whole page is what we want. `--limit`
# counts ROWS, and a row is a repo — but code search ranks per *file* with no
# per-repo cap, so one large registry routinely owns the top 25 hits. Spending
# the budget on files and collapsing afterwards returned a single row for
# `--limit 25`.
_GH_PAGE = 100


def _fall_back(why: str, hint: str) -> None:
    """Explain the fall-through to the local index, then return None.

    On stderr, so it survives ``--json``: suppressing it was the defect. A
    script piping stdout still gets clean JSON, and nobody is left unable to
    tell "GitHub has no matches" from "GitHub was never searched".
    """
    out.warn("%s — falling back to the local index" % why, stream=sys.stderr)
    out.info(out.role(hint, "muted", stream=sys.stderr), stream=sys.stderr)
    return None


def _repo_cell(it: dict, archived: frozenset[str]) -> str:
    """The repo cell: the name, its "(N)" file count, and the archived marker.

    out.plain because the name is a GitHub string. The marker follows the
    count, so the name `boost tap` takes still leads the cell. It is the
    catalogue's verdict, so a repository the catalogue does not carry gets
    none whatever GitHub says.
    """
    cell = out.plain(it.get("repo", "?")) + (
        " (%d)" % it["files"] if it.get("files", 1) > 1 else "")
    if isinstance(it.get("repo"), str) and it["repo"] in archived:
        cell += out.role(" (%s)" % config.ARCHIVED_NOTE, "warn")
    return cell


def _note_tapped(n: int) -> None:
    """Say how many matching repos were left out for being tapped already."""
    if n:
        out.info(out.role("%d already-tapped repo(s) not shown — `boost search` "
                          "covers them" % n, "muted"))


def _note_dropped(n: int) -> None:
    """Say how many code-search hits were dropped for not being a SKILL.md."""
    if n:
        out.info(out.role("%d file(s) not named SKILL.md dropped" % n, "muted"))


_SEARCH_FAILED = "GitHub code search failed"


def _discover_live(args, tokens):
    """Search GitHub itself — the same reach-out the MCP tool makes.

    Returns ``(exit_code, fallback_reason, failure_hint)``. ``exit_code`` is
    ``None`` to fall through to the cached index, in which case
    ``fallback_reason`` is a short phrase naming *why* — fed straight into the
    local-index miss footer, which otherwise cannot tell "gh is missing" from
    "the search failed" apart from "no query was given at all", and used to
    blame all three on the same ("GitHub could not be reached").
    ``failure_hint`` is set when gh ran and the search failed: the caller
    announces the fall-back only once the index has something to show, and
    otherwise fails with it (:func:`_search_failed`).
    """
    if not shutil.which("gh"):
        _fall_back("GitHub search needs the `gh` CLI",
                   "install it with `brew install gh && gh auth login` "
                   "to search GitHub itself")
        return None, "the `gh` CLI is not installed", None
    hits = github_skill_search(" ".join(tokens), _GH_PAGE)
    if hits is None:
        # gh's own words, worded: a missing login and a rate limit differ.
        return None, _SEARCH_FAILED, github_skill_search_hint()
    # One shaping path with the MCP tool: SKILL.md basenames only, tapped repos
    # out, one row per repo, and the cut to --limit last.
    rows, tapped, dropped = discovery_core.shape(hits, tapped_predicate(),
                                                 args.limit)
    rows = _with_path(rows)
    if args.as_json:
        # `source` on every row, in both paths, because the fall-through above
        # switches corpus *and* row shape. Without it a script cannot tell
        # "GitHub has no matches" from "GitHub was never searched".
        print(json.dumps([r | {"source": "github"} for r in rows]))
        return 0, None, None
    if not rows:
        out.info("no SKILL.md repositories on GitHub match %r"
                 % " ".join(tokens))
        _note_tapped(tapped)
        _note_dropped(dropped)
        out.info(out.role("try broader terms, or `boost search` for the "
                          "registries already tapped", "muted"))
        return 0, None, None
    # The count rides the repo column, which is short: appended to the path it
    # was the first thing a narrow terminal truncated away. out.plain because
    # every field here is a GitHub string — a repo name or path carrying a
    # cursor-movement escape would rewrite the rows printed above it.
    archived = config.archived_registries()
    out.table([(_repo_cell(it, archived),
                out.plain(it.get("path", "")),
                out.role(out.plain(it.get("url", "")), "muted")) for it in rows],
              headers=("repo", "path", "url"), whole=("repo",))  # `boost tap`
    # "(N)" counts files in THIS page, not the repo's skills — say so, rather
    # than letting a capped sample read as a total.
    out.info(out.role("%d repo(s) across the top %d code-search hits · live "
                      "GitHub Code Search" % (len(rows), len(hits)), "muted"))
    _note_tapped(tapped)
    _note_dropped(dropped)
    out.info(out.role("add one with `boost tap <repo>`, then `boost install "
                      "<skill>`", "muted"))
    return 0, None, None


def _search_failed(hint: str):
    """The live search failed and the local index has nothing to show.

    `discover code review --json` printed `[]` and exited 0 here — the shape
    of "GitHub has no matches" — while `index --json` exits 1 with
    ``{"error", "hint"}``. Raised, it gets that envelope from the CLI's
    `--json` error path; the "build it with `boost index`" line it replaces
    named a command that fails the same way.
    """
    raise BoostError(_SEARCH_FAILED, hint=hint)


def cmd_discover(argv):
    """Search GitHub for SKILL.md repos to tap — live, no index required."""
    p = cliparse.parser(
        prog="boost discover",
        description="Search GitHub for skill repositories you have not tapped yet")
    p.add_argument("query", nargs="*",
                   help="search terms (topic, language, name); a query searches "
                        "GitHub live through `gh`, while none or --local reads "
                        "the cached index")
    p.add_argument("--limit", type=util.positive_int, default=25,
                   help="max rows (default 25)")
    p.add_argument("--json", action="store_true", dest="as_json",
                   help="machine-readable output")
    p.add_argument("--local", action="store_true",
                   help="search only the cached index, never the network")
    args = p.parse_args(argv)
    tokens = [t for t in args.query if t.strip()]
    # A query is a question about GitHub, not about whatever `boost index`
    # happened to sample — so ask GitHub. The cached index stays the answer for
    # bare browsing and for --local, where being offline is the point.
    fallback_reason = failure_hint = None
    if tokens and not args.local:
        code, fallback_reason, failure_hint = _discover_live(args, tokens)
        if code is not None:
            return code
    dpath = _discovery_path()
    if failure_hint is not None and not dpath.exists():
        _search_failed(failure_hint)
    if not dpath.exists():
        # These lines must reach the user under --json too — stdout has to stay
        # parseable, but "index not built" and "nothing matched" are different
        # facts and a script deserves to be able to tell them apart, same as
        # the live fall-back notice below.
        stream = sys.stderr if args.as_json else None
        out.info("the discovery index has not been built yet", stream=stream)
        if shutil.which("gh"):
            out.info("build it with `boost index` (GitHub Code Search)",
                     stream=stream)
        else:
            out.info("install the GitHub CLI first (`brew install gh && "
                     "gh auth login`), then run `boost index`", stream=stream)
        if args.as_json:
            print(json.dumps([]))
        return 0
    def corrupt() -> BoostError:
        if failure_hint is not None:
            # Two faults, both said: the search that failed, then why the
            # index cannot stand in for it.
            _fall_back(_SEARCH_FAILED, failure_hint)
        return BoostError("the discovery index is corrupt",
                          hint="rebuild it with `boost index`")
    try:
        data = json.loads(dpath.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        raise corrupt() from None
    # A row that is not an object is not an index row: such a file reached
    # here through `catalog --import` and crashed every lookup at rc 70.
    all_items = (data.get("items") or []) if isinstance(data, dict) else None
    if (not isinstance(all_items, list)
            or not all(isinstance(it, dict) for it in all_items)):
        raise corrupt()
    query_tokens = [t.lower() for t in args.query if t.strip()]
    matched = [it for it in all_items
               if all(t in ("%s %s %s" % (it.get("repo", ""), it.get("path", ""),
                                          it.get("description", ""))).lower()
                      for t in query_tokens)]
    # The index is a snapshot from before any tap made since: reconcile it
    # with the tap list now, as the help promises (`registry.untapped_repos`).
    # After the query filter, so "N already-tapped not shown" counts only
    # repos this query would otherwise have shown.
    items, tapped = registry.untapped_repos(matched)
    if failure_hint is not None:
        if not items:
            _search_failed(failure_hint)
        bound = github_skill_search_timed_out()
        if bound is not None:
            # These rows are exactly what `--local` shows, at once; a retry
            # would wait out the bound again. Only here: with no index, or
            # nothing in it for these terms, `--local` answers nothing.
            failure_hint = discovery_core.gh_timeout_hint(bound,
                                                          local_terms=tokens)
        # Announced only now: with nothing to fall back on, the notice
        # promised a second answer that never came.
        _fall_back(_SEARCH_FAILED, failure_hint)
    if args.as_json:
        # Tagged like the live rows above: this is the branch a script reaches
        # after a silent fall-through, and the two row shapes differ. Rows stay
        # per-file here — a script asked for the raw matches, and repo
        # collapsing is a table-rendering concern, not a data-shape one.
        shown = items[:args.limit]
        print(json.dumps([it | {"source": "local-index"} for it in shown]))
        return 0
    # One row per repository, same as the live table: code search (and a
    # mirrored registry) can return several files from one repo, and a repo is
    # what `boost tap` acts on.
    repo_rows = _by_repo(items)[:args.limit]
    if not repo_rows:
        out.info("no locally indexed skills match %r" % " ".join(args.query))
        # Say what was actually consulted. The old wording blamed "GitHub could
        # not be reached" whatever the real reason — including a bare browse
        # that never contacted GitHub at all. The next line depends on WHY we
        # are here: told to stay local, a real fall-back with a known cause, or
        # no query (so no live attempt) at all. "drop --local" to someone who
        # never typed it is advice they cannot act on.
        if args.local:
            note = ("this searched a local sample of %d entries, not GitHub — "
                     "drop --local to search GitHub itself" % len(all_items))
        elif fallback_reason:
            note = ("this searched a local sample of %d entries because %s"
                     % (len(all_items), fallback_reason))
        else:
            note = ("this searched a local sample of %d entries — GitHub was "
                     "not searched" % len(all_items))
        out.info(out.role(note, "muted"))
        _note_tapped(tapped)
        return 0
    # out.plain: these rows came from GitHub too, by way of `boost index`. The
    # "(N)" cell mirrors the live table for the same reason it exists there.
    archived = config.archived_registries()
    out.table([(_repo_cell(it, archived),
                out.plain(it.get("path", "")),
                out.role(out.plain(it.get("url", "")), "muted")) for it in repo_rows],
              headers=("repo", "path", "url"), whole=("repo",))  # `boost tap`
    # `github_total` is the match count for the query `boost index` was built
    # with, which since that command took a query is not "all of GitHub".
    scope = (" matching %r" % data["query"]) if data.get("query") else ""
    out.info(out.role("%d repo(s) across %d of %d indexed skill files · GitHub "
                      "reported ~%d total%s when this index was built"
                      % (len(repo_rows), len(items), len(all_items),
                         int(data.get("github_total") or 0), scope), "muted"))
    _note_tapped(tapped)
    return 0


def _ai_picks(stack: dict, cands):
    """Ask Claude for its top-5 picks with reasons. Returns list or None."""
    listing = "\n".join("- %s: %s" % (e["name"], e["description"])
                        for e in cands)
    reply = ai.ask(
        "Project stack: %s\n\nCandidate skills:\n%s\n\nPick the 5 best skills "
        "for this project. Reply with ONLY a JSON array like "
        '[{"name": "...", "reason": "one short line"}].'
        % (json.dumps(stack), listing),
        system="You recommend AI coding skills for a software project.",
        max_tokens=500)
    picks = _json_array(reply)
    if not picks:
        if reply:
            ai.note_bad_reply("no JSON array of picks", reply)
        return None
    usable = [pk for pk in picks if isinstance(pk, dict) and pk.get("name")][:5]
    if not usable:
        ai.note_bad_reply("no pick carried a name", reply)
    return usable or None


def cmd_recommend(argv):
    """Match the detected tech stack against the catalog."""
    p = cliparse.parser(
        prog="boost recommend",
        description="Suggest skills based on your project's tech stack")
    p.add_argument("--path", type=util.nonempty_str, default=".", help="project directory (default: cwd)")
    p.add_argument("--category", type=util.nonempty_str,
                   help="only recommend entries whose category matches (case-insensitive)")
    p.add_argument("--limit", type=util.positive_int, default=8,
                   help="max suggestions (default 8)")
    p.add_argument("--json", action="store_true", dest="as_json",
                   help="machine-readable output")
    args = p.parse_args(argv)
    target = paths.expand(args.path).resolve()
    if not target.is_dir():
        raise BoostError("no such directory: %s" % args.path)
    entries = everything = catalog.all_entries()
    if args.category:
        entries = catalog.filter_by_category(entries, args.category,
                                             _tap_categories())
        if not entries:
            raise BoostError("no entries in category %r" % args.category,
                            hint="try `boost recommend` with no --category")
    elif not entries:
        raise BoostError("no skills in any tap to recommend from",
                        hint=registry.empty_state_hint())
    stack = detect_stack(target)
    # What is already installed is not a suggestion, and leaving it in spent
    # --limit slots on it: excluded by name across every kind and both scopes
    # (the project being the one --path names), the match search's installed
    # dot makes. A lock problem must not take recommend down with it.
    have: frozenset[str] = frozenset()
    with contextlib.suppress(Exception):
        have = prereq.installed_names(
            scopes.resolve_base(scopes.SCOPE_PROJECT, start=target))
    # One row per (kind, name), scored by its strongest copy: summed per
    # catalogue row, a skill vendored five times or translated into six
    # languages scored five or six times.
    ranked = recommend.rank(stack["keywords"], entries, exclude=have)
    # The shown set (curated fallback included) is computed once, before the
    # --json/text split, so both modes report the same recommendations — the
    # bug this replaced returned `[]` from --json whenever the fallback below
    # was what a human would actually see.
    shown: list[dict[str, Any]] = ranked[:args.limit]
    used_curated_fallback = not shown
    if used_curated_fallback:
        # Annotated rather than inlined: an unannotated literal of mixed value
        # types infers dict[str, object], which then makes every r["entry"][…]
        # read below an error about indexing `object`.
        curated: list[dict[str, Any]] = [
            {"entry": e, "score": 0, "because": {"curated"}}
            for e in catalog.curated_entries(entries) if e["name"] not in have]
        shown = curated[:args.limit]
    # A command per row that installs that row: the bare name was refused for
    # 7 of the 8 rows a FastAPI project got on the 20-repo eval corpus (copies
    # under one tap, or one name in two). Ambiguity is a question about the
    # whole catalogue, so the pool is never the --category slice.
    names = {r["entry"]["name"] for r in shown}
    pool = [e for e in everything if e.get("name") in names]
    installs = ["boost install " + recommend.install_args(r["entry"], pool)
                for r in shown]
    if args.as_json:
        print(json.dumps({"stack": stack, "recommendations": [
            catalog.public_entry(r["entry"]) | {"score": r["score"],
                                                "because": sorted(r["because"]),
                                                "install": cmd}
            for r, cmd in zip(shown, installs, strict=True)]}))
        return 0
    line = "stack: " + (", ".join(stack["languages"]) or "unknown")
    if stack["frameworks"]:
        line += " · frameworks: " + ", ".join(stack["frameworks"])
    extra_kw = sorted(set(stack["keywords"]) - set(stack["languages"])
                      - set(stack["frameworks"]))
    if extra_kw:
        line += " · also: " + ", ".join(extra_kw)
    out.info(out.role("%s  (%s)" % (line, _tilde(target)), "muted"))
    if not shown:
        print(out.empty_state("no recommendations for this stack",
                              hint="try `boost search <keyword>`", wrap=True))
        return 0
    if used_curated_fallback:
        out.info("no stack-specific matches — curated picks instead:")
    width = min(max(len(r["entry"]["name"]) for r in shown), 32)
    reasons = ["because: %s" % ", ".join(sorted(r["because"])) for r in shown]
    # One description width for every row, from the widest reason. Sized per
    # row from that row's own `because:` tag, the clip point swung 20 columns
    # between rows (34-54 at COLUMNS=100) and neither column lined up.
    desc_w = max(out.term_width() - 2 - width - 2
                 - (max(map(len, reasons)) + 2), 8)
    for r, because, cmd in zip(shown, reasons, installs, strict=True):
        e = r["entry"]
        name_cell = out.role(out.truncate(e["name"], width).ljust(width), "accent")
        desc = out.truncate(e["description"] or "", desc_w)
        out.info(name_cell + "  " + desc + " " * (desc_w - out.visible_len(desc))
                 + "  " + out.role(because, "muted"))
        # A command is data: whole, never clipped to the pane or wrapped.
        out.info("  " + out.role(cmd, "muted"))
    if ai.available():
        # A spinner, as search --smart has: the table above already looks
        # finished, and a hung CLI otherwise sat silent until the timeout.
        with spin.Spinner("asking AI for its picks"):
            picks = _ai_picks(stack, [r["entry"] for r in ranked[:20]])
        if picks:
            out.heading("AI picks")
            for pk in picks:
                out.info(out.role(str(pk.get("name", "?")), "accent") + "  "
                         + str(pk.get("reason", "")))
        else:
            # Same contract as every other AI-assisted command: a dropped
            # "AI picks" section says why instead of vanishing.
            out.warn(ai.fallback_note(), wrap=True, stream=sys.stderr)
    return 0


def _browse_plain(entries, why: str):
    # stderr: piping is the only scripted use of browse, so stdout's first
    # line must be the table header, not this notice.
    out.warn(why + " — showing the full catalog", stream=sys.stderr)
    # Same collapse the TUI does: a registry renders one skill into
    # .claude/, .cursor/, .gemini/ and a plugin root, and this fallback used
    # to list every copy with nothing to tell them apart.
    unique = [e for e, _n in browse.dedupe(entries)]
    show_curated = any(e.get("curated") for e in unique)
    headers = ["name", "version", "tap", "kind"]
    rows = [[out.plain(e["name"]), "v" + out.plain(e["version"]),
             out.plain(e["tap"]), out.kind_label(e.get("kind", "skill"))]
            for e in unique]
    if show_curated:
        headers.append("")
        for row, e in zip(rows, unique, strict=True):
            row.append("★" if e.get("curated") else "")
    # name is what the footer's `boost install <name>` takes.
    out.table([tuple(row) for row in rows], headers=tuple(headers),
              whole=("name",))
    out.info(out.role(
        "%s · install with `boost install <name>` · narrow with `boost search <query>`"
        % browse.plain_footer(unique), "muted"))
    return 0


def _tap_categories() -> dict:
    """tap name ('owner/repo') -> curated category, from the bundled registry
    catalog (data/registries.json). Fallback only: a catalog entry's own
    stamped `category` (`catalog.CACHE_FORMAT` 2+) is preferred wherever one is
    available; this is what `_row_badges` falls back to for a cache written
    before that field existed."""
    return config.registry_categories()


_KIND_BADGE_KEYS = {"skill": "badge_skill", "rule": "badge_rule",
                    "workflow": "badge_workflow"}


def _kind_theme_key(kind: str) -> str:
    return _KIND_BADGE_KEYS.get(kind, "badge_skill")


def _row_badges(e: dict, categories: dict):
    """Ordered (text, theme-key) badges for a browse row: kind, #category,
    tap, version. Most-important-first, so a narrow terminal drops from the
    tail — the version goes first (it is in the detail chips, and on most
    registries it is ``v0.0.0`` on every row), then the tap, then the
    category; the kind survives longest.

    The kind keeps its bracketed ``[skill]`` label — one vocabulary with the
    search rows — and gains its hue from the theme. The tap is the repo name
    alone (:func:`browse.short_tap`); the owner is in the detail pane. The
    category is a ``#chip`` from :func:`browse.entry_category`, the same
    lookup the ``category`` scope searches, so a chip is always findable."""
    kind = e.get("kind", "skill")
    badges = [(out.kind_label(kind), _kind_theme_key(kind))]
    category = browse.entry_category(e, categories)
    if category:
        badges.append(("#" + category, "badge_category"))
    badges.extend(((browse.short_tap(e["tap"]), "tap"),
                   ("v" + e["version"], "version")))
    return badges


def _desc_key(e: dict):
    return (e.get("tap", ""), e["name"])


def _entry_source_path(e: dict):
    """On-disk path of the file backing a catalog entry, or None when its tap
    isn't cloned/known — used to fall back to a `boost explain`-style summary
    for entries whose frontmatter has no description."""
    try:
        tap = registry.get(e["tap"])
    except BoostError:
        return None
    path = tap.path / e.get("skill_md", "")
    return path if path.is_file() else None


def _lazy_description(e: dict) -> str:
    """A one-line fallback description for an entry with no frontmatter
    description — the `boost explain` idea, sized for a picker row. Meant to
    run off the UI thread since it may shell out to `claude`/the Anthropic API."""
    path = _entry_source_path(e)
    text = ""
    if path is not None:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
    if text and ai.available():
        reply = ai.ask(
            "In ONE short plain sentence (max 18 words, no markdown), describe "
            "what this %s named %r does, based on its file:\n\n%s"
            % (e.get("kind", "skill"), e["name"], text[:4000]),
            system="You summarize AI coding skills, rules, and workflows in "
                   "one plain sentence for a picker UI.",
            max_tokens=60)
        if reply:
            return reply.strip().splitlines()[0][:200]
    return "no description available"


# --- Aurora palette for the curses browser -----------------------------------
# The full-screen browser paints itself in the same Aurora tokens as the rest
# of the CLI. curses can't reuse the ANSI escapes from core.output, so these
# helpers translate the single-source palette (out.TOKENS) into curses colour
# pairs, degrading to the 8 base colours — then to monochrome — when a terminal
# (or the test fake) can't do better.

def _curses_rgb1000():
    """out.TOKENS scaled from 0..255 to curses' 0..1000 RGB range.

    Parity-locked to the web palette: whatever style/boost.css defines, the
    browser renders, so the TUI can never drift from the design system.
    """
    return {name: tuple(round(c / 255 * 1000) for c in rgb)
            for name, rgb in out.TOKENS.items()}


def _nearest_base(curses):
    """Each Aurora token mapped to its closest of the 8 base curses colours.

    Used when the terminal can't redefine colours (mirrors the 16-colour
    fallback in core.output._AURORA).
    """
    return {"cyan": curses.COLOR_CYAN, "violet": curses.COLOR_MAGENTA,
            "pink": curses.COLOR_MAGENTA, "green": curses.COLOR_GREEN,
            "yellow": curses.COLOR_YELLOW}


# Geometry that used to live here moved into core.browse, under the mutation
# gate; the thin aliases keep the draw code (and its pinned tests) reading the
# same while making "both panes share one implementation" provable by `is`.
_scrollbar = browse.scrollbar
_grad_segments = browse.rule_segments


def _aurora_pairs(curses):
    """Allocate Aurora curses colour pairs.

    Returns ``(pairs, level)``: token-name -> attr int (0 if none), plus the
    :func:`browse.palette_level` achieved. The theme needs the level, because
    the gradient rule and the kind hues are only honest when the hues are
    distinct (on the 8/16-colour fallback violet and pink both map to
    magenta, and cyan/magenta/magenta reads as confetti, not a gradient).

    Three levels, best first: ``custom`` redefines palette slots to the exact
    Aurora values; ``256`` picks the nearest xterm-cube index for each (tmux
    without ``Tc`` lands here, and used to fall all the way to 8 colours);
    ``base`` maps each to its nearest of the 8. The slate selection background
    exists on the first two only — ``base`` keeps reverse video.
    """
    names = ("cyan", "violet", "pink", "green", "yellow")
    try:
        level = browse.palette_level(bool(curses.can_change_color()),
                                     int(curses.COLORS))
    except (curses.error, AttributeError):
        level = browse.BASE
    fg = dict(_nearest_base(curses))
    slate = None
    if level == browse.CUSTOM:
        rgb = _curses_rgb1000()
        rgb["slate"] = tuple(round(c / 255 * 1000) for c in browse.SLATE)
        for idx, nm in enumerate((*names, "slate")):
            slot = 16 + idx
            try:
                curses.init_color(slot, *rgb[nm])
            except curses.error:
                continue
            if nm == "slate":
                slate = slot
            else:
                fg[nm] = slot
    elif level == browse.XTERM256:
        for nm in names:
            fg[nm] = browse.xterm256(out.TOKENS[nm])
        slate = browse.xterm256(browse.SLATE)
    fg["red"] = curses.COLOR_RED
    pairs = {}
    plan = [(nm, fg[nm], -1) for nm in
            ("cyan", "violet", "pink", "green", "yellow", "red")]
    if slate is not None:
        # The selected row: bright text and the accent bar, both on slate. An
        # explicit foreground, not the terminal default — on a light theme the
        # default is black, and black on slate is unreadable.
        plan += [("sel", getattr(curses, "COLOR_WHITE", 7), slate),
                 ("sel_bar", fg["cyan"], slate)]
    for i, (nm, f, b) in enumerate(plan, start=1):
        try:
            curses.init_pair(i, f, b)
            pairs[nm] = curses.color_pair(i)
        except curses.error:
            pairs[nm] = 0
    return pairs, level


_NAME_X = 4  # column, inside the list pane, the name (and its description) start


def _browse_theme(curses):
    """Role -> curses attr for the browser, built grayscale-first.

    Hierarchy comes from weight — BOLD / normal / DIM — and colour is layered
    on top for meaning only, so a monochrome terminal (or ``NO_COLOR``) keeps
    the whole structure. The meanings, and nothing else:

      accent (cyan)   focus, the selection bar, section heads, the mode pill
      kind hues       skill cyan · rule violet · workflow pink — kind is the
                      first thing a reader sorts by, so it earns a hue; three
                      and no more (see browse.KIND_HUES for the 8-colour map)
      ok (green)      installed; the only "this succeeded" signal
      warn (yellow)   a failed install, and the curated star
      everything else plain for values, DIM for labels, taps, versions and
                      chrome

    An earlier pass stripped the kind hues along with four others because six
    hues at once read as confetti. The kinds came back on their own: bounded
    to one badge per row, they sort the list at a glance without competing
    with the accent.
    """
    B, D, N, R = curses.A_BOLD, curses.A_DIM, curses.A_NORMAL, curses.A_REVERSE
    t = {
        # structural tiers
        "primary": B, "value": N, "muted": D,
        "accent": B, "accent_dim": N,
        "ok": B, "warn": N, "err": B,
        # chrome
        "border": D, "border_focus": B, "title": B, "help": D,
        "prompt": B, "query": B, "count": D,
        "row_sel": R, "row_sel_name": R | B, "sel_bar": R | B, "scroll": D,
        "pill": R | B, "key": B, "hint": D,
        # rows
        "name": B, "desc": D, "match": B, "star": N, "check": B, "state": N,
        "version": D, "tap": D,
        "badge_skill": N, "badge_rule": N, "badge_workflow": N,
        "badge_category": D,
        # detail pane
        "detail_name": B, "head": B, "field": N, "label": D,
        "kind_skill": B, "kind_rule": B, "kind_workflow": B,
        "category": N,
        "busy": B, "failed": B,
        "dot_r": N, "dot_y": N, "dot_g": N,
        "rule": [D, D, D],
    }
    if not hasattr(curses, "start_color") or os.environ.get("NO_COLOR"):
        # NO_COLOR (no-color.org) is honoured here as everywhere else in the
        # CLI; the tiers above are the whole design, so nothing goes missing.
        return t
    try:
        curses.start_color()
        curses.use_default_colors()
    except curses.error:
        return t
    p, level = _aurora_pairs(curses)

    def P(nm, bold=False):
        a = p.get(nm, 0)
        return (a | curses.A_BOLD) if bold else a

    def hue(kind, bold=False):
        return P(browse.kind_hue(kind, level), bold)

    # Colour is layered ON the tiers, never instead of them: every role below
    # keeps the weight it had, so removing colour changes nothing structural.
    t.update({
        "accent": P("cyan", True), "accent_dim": P("cyan"),
        "ok": P("green", True), "warn": P("yellow"), "err": P("red", True),
        "title": P("cyan", True), "prompt": P("cyan", True),
        "border": P("cyan"), "border_focus": P("cyan", True),
        "scroll": P("cyan"),
        "pill": P("cyan", True) | R, "key": P("cyan", True),
        "match": P("cyan", True), "star": P("yellow"), "check": P("green", True),
        "state": P("green"), "detail_name": P("cyan", True),
        "head": P("cyan", True), "busy": P("cyan", True),
        "ok_line": P("green", True), "failed": P("yellow", True),
        "dot_r": P("red"), "dot_y": P("yellow"), "dot_g": P("green"),
        "badge_skill": hue("skill"), "badge_rule": hue("rule"),
        "badge_workflow": hue("workflow"),
        "kind_skill": hue("skill", True), "kind_rule": hue("rule", True),
        "kind_workflow": hue("workflow", True),
        # The browser's one gradient moment: the top rule runs cyan → violet
        # → pink, but only when the terminal can render distinct hues. The
        # 8/16-colour fallback keeps a single-hue rule (mirroring
        # out.gradient's basic-level behaviour) rather than the cyan/magenta/
        # magenta confetti the base palette would produce.
        "rule": ([P("cyan"), P("violet"), P("pink")] if level != browse.BASE
                 else [P("cyan")] * 3),
    })
    if p.get("sel"):
        # Slate under the selected row, the accent in its bar. Where there is
        # no slate (base colours) the row keeps reverse video from the tiers.
        t.update({"row_sel": p["sel"], "row_sel_name": p["sel"] | B,
                  "sel_bar": p["sel_bar"] | B})
    return t


def _install_targets() -> dict[str, str]:
    """What Enter will write, by item kind, for the browse detail pane.

    Stated before the key is pressed, because a rule edits a file the user
    reads every session — the highest-stakes of the three.

    Each line has to name the set the *install* uses, or the pane promises a
    destination the install then refuses:

    * skills — `agents.linking_agents()`. A native-store agent reads
      `~/.agents/skills` itself and is deliberately not linked to.
    * rules — `agents.materializing_agents()`, the set `store._install_rule`
      narrows to, and ``d.parent`` because ``d`` is the agent's *skills* dir
      and a context file sits beside it. The pane used to advertise
      ``~/.claude/skills/CLAUDE.md``, a path nothing reads.
    * workflows — `agents.workflow_agents()`, narrower again. Codex is enabled
      and takes rules but has no user-installable slash-command format at all,
      so "each agent's commands dir" named a destination that cannot exist.

    A module-level function rather than a block inside the curses loop so it
    can be asserted on without a terminal.
    """
    link_names = ", ".join(agents.display_name(a)
                           for a in agents.linking_agents()) or "no agents"
    context_files = " · ".join(sorted(
        _tilde(d.parent / rules.CONTEXT_FILES[a][0])
        for a, d in agents.materializing_agents().items()
        if a in rules.CONTEXT_FILES))
    wf_names = ", ".join(agents.display_name(a)
                         for a in agents.workflow_agents()) or "no agents"
    return {
        "skill": "%s · linked to %s" % (_tilde(paths.store_dir()), link_names),
        "rule": context_files or "each agent's rules directory",
        "workflow": "commands dir of %s (TOML for gemini)" % wf_names,
    }


def _installed_rows() -> set:
    """``(tap, name)`` for every installed skill — row identity, not a name.

    By name, a same-named skill from another tap drew as installed and Enter
    on it was a silent no-op. A lock row that records no tap is kept as
    ``("", name)`` and matches any tap (:func:`_row_installed`), so an older
    lock still shows what it holds."""
    return {(str(rec.get("tap") or ""), name)
            for name, rec in store.installed().items()}


def _row_installed(e: dict, installed) -> bool:
    """Whether this catalog row is the copy the lock holds."""
    return (_desc_key(e) in installed) or (("", e["name"]) in installed)


def _browse_tui(curses, entries, install=None, category=""):
    """Run the curses UI. Returns a :class:`browse.InstallSession` saying what
    Enter installed, refused and (on ^C) cancelled, or None if the user quit
    without asking for anything.

    An install takes ``boost install``'s plan (:func:`installplan.plan`: the
    look-alike warning and the ``requires:`` closure, dependencies first) and
    its refusals (``store.check_existing``, policy inside ``store.install``),
    and the pane shows the injection/secret scan. What prompts — the MCP offer
    — cannot prompt under curses, so the caller runs it after the browser
    exits, from the session.

    Layout is a single framed surface — title tab, query, scope toggles, then
    a list pane and a detail pane divided by a rule — with a status bar under
    it. Matches are ranked (:func:`browse.rank`). All of the geometry and all
    of the matching come from :mod:`core.browse`, which is where they can be
    tested — this function only draws and dispatches keys.

    ``category`` opens the browser already narrowed to one category. ^G,
    ^R and ^K open the category, tap and kind pickers (one facet picker, see
    :class:`browse.Picker`); their filters AND together and with the query.
    """
    categories = _tap_categories()
    desc_cache: dict = {}
    loading: set = set()
    installed_rows = _installed_rows()
    do_install = install or store.install
    from .pkg import _skipped_agent_lines  # imported here: pkg is large
    # Collapse rows that say the same thing. A registry renders one skill into
    # .claude/, .cursor/, .gemini/ and a plugin root, so 37% of a real 60,047
    # entry catalogue is a duplicate of another row. Kept as (entry, copies) so
    # the count can be shown — hiding rows silently is worse than showing them.
    deduped = browse.dedupe(entries)
    copies = {id(e): n for e, n in deduped}
    unique_entries = [e for e, _n in deduped]
    hidden = len(entries) - len(unique_entries)
    # (tap, name) -> (state, message). Item 1: an install runs without leaving
    # the browser, and the detail pane reports it. Threaded so the draw loop
    # keeps answering keys while files are written — an install that freezes
    # the UI reads as a crash. Keyed by row, not name: two taps' `brainstorming`
    # are two rows, and one installing must not mark the other.
    status: dict[tuple, tuple[str, str]] = {}
    session = browse.InstallSession()
    workers: list = []
    queue: list = []                      # one list of picked roots per Enter
    queue_lock = threading.Lock()
    draining = [False]                    # a worker owns the queue
    cancel = threading.Event()
    # What Enter will touch, by kind. Built once: the paths cannot change
    # mid-session, and browse.install_target stays pure by receiving them.
    targets = _install_targets()

    def fail(item, err):
        msg, hint = ((err.message, err.hint or "") if isinstance(err, BoostError)
                     else (str(err) or type(err).__name__, ""))
        session.failed.append((item, msg, hint))
        status[_desc_key(item)] = (browse.FAILED,
                                   " — ".join(p for p in (msg, hint) if p))

    def install_one(item, notes):
        key = _desc_key(item)
        status[key] = (browse.BUSY, "")
        try:
            res = do_install(item)
        except Exception as e:                  # never kill the TUI
            fail(item, e)
            return
        installed_rows.add(key)
        session.installed.append((item, res))
        # An agent the install skipped rides on the message, and so do the
        # plan's warnings and the injection/secret scan `boost install`
        # prints: the pane is the only report an in-place install gets while
        # the browser is open, and a bare path there read as "nothing to see".
        conflicts, refused = _skipped_agent_lines(res)
        scan = (installscan.scan(res)
                if isinstance(res, store.InstallResult) else [])
        status[key] = (browse.OK, " · ".join(
            [_tilde(getattr(res, "dest", "")), *conflicts, *refused,
             *("! " + n for n in notes),
             *("! " + rep.headline for rep in scan)]))

    def run_request(roots):
        """One Enter: refuse what `boost install` refuses, plan the closure,
        install it dependencies first.

        A root already installed at the version offered is `boost install`'s
        no-op: its row says so, the exit report warns, the exit stays 0, and
        its missing `requires:` are still planned and installed."""
        ok_roots = []
        already: dict = {}                      # row key -> AlreadyInstalled
        for e in roots:
            try:
                store.check_existing(e)
            except AlreadyInstalled as err:
                session.already.append(err)
                key = _desc_key(e)
                already[key] = err
                installed_rows.add(key)
                status[key] = (browse.OK, "%s — nothing was changed"
                               % err.message)
            except BoostError as err:
                fail(e, err)
                continue
            ok_roots.append(e)
        if not ok_roots:
            return
        try:
            the_plan = installplan.plan(ok_roots)
        except BoostError as err:
            # Each pick reported once: a failed plan is the outcome for an
            # installed pick too (its requirements were not installed), so
            # it leaves the no-op list rather than being said both ways.
            for e in ok_roots:
                noop = already.get(_desc_key(e))
                if noop is not None:
                    session.already.remove(noop)
                fail(e, err)
            return
        session.notes.extend(the_plan.notes())
        warnings = [text for role, text in the_plan.notes() if role == "warn"]
        root_keys = {_desc_key(e) for e in ok_roots}
        for i, item in enumerate(the_plan.entries):
            if cancel.is_set():
                session.cancelled.extend(the_plan.entries[i:])
                return
            key = _desc_key(item)
            if key in already:
                continue                        # installed: nothing to do
            if key not in root_keys and \
                    status.get(key, ("", ""))[0] == browse.OK:
                continue                        # landed earlier this session
            install_one(item, warnings if key in root_keys else [])

    def start_install(picked):
        """Queue one Enter's picks. Requests run one at a time, in a single
        worker.

        Serial on purpose. Running them in parallel threads was a lost update:
        every `store.install` does a read-modify-write of `.skill-lock.json`, so
        two at once raced and one entry vanished from the lock — a Tab-select of
        two skills installed both to disk and recorded one. It showed up as a
        test that passed alone and failed 3 runs in 5 in the suite. The plan's
        `requires:` closure reads that lock too, which serial keeps honest.

        One background worker still keeps the draw loop answering keys, which is
        the property that actually mattered. It is *not* a daemon: a daemon dies
        with the process, and ^C mid-install left a store copy and agent links
        with no lock row behind them.
        """
        with queue_lock:
            fresh = [e for e in picked
                     if status.get(_desc_key(e), ("", ""))[0]
                     not in (browse.BUSY, browse.OK)]
            if not fresh:
                return
            for e in fresh:
                status[_desc_key(e)] = (browse.BUSY, "")
            queue.append(fresh)
            # A flag, not `is_alive()`: a worker that has just found the queue
            # empty is still alive for a moment, and a request queued then was
            # stranded with its rows spinning.
            if draining[0]:
                return                                  # a worker is draining
            draining[0] = True

        def worker():
            while True:
                with queue_lock:
                    if not queue:
                        draining[0] = False
                        return
                    req = queue.pop(0)
                try:
                    run_request(req)
                except Exception as e:          # the plan, not an install
                    # A dead worker would leave every later Enter ignored and
                    # these rows spinning, reported nowhere.
                    for root in req:
                        if status.get(_desc_key(root), ("", ""))[0] == \
                                browse.BUSY:
                            fail(root, e)

        t = threading.Thread(target=worker, daemon=False)
        workers.append(t)
        t.start()

    def describe(e):
        """Description text for a row, kicking off a background lazy-load
        (the `boost explain` fallback) the first time an entry with no
        frontmatter description is shown — never blocks the draw loop."""
        if e.get("description"):
            return e["description"]
        key = _desc_key(e)
        if key in desc_cache:
            return desc_cache[key]
        if key not in loading:
            loading.add(key)

            def worker(entry=e, cache_key=key):
                desc_cache[cache_key] = _lazy_description(entry)
                loading.discard(cache_key)

            threading.Thread(target=worker, daemon=True).start()
        return "loading description…"

    def ui(scr):
        with contextlib.suppress(curses.error):
            curses.curs_set(0)
        scr.timeout(80)  # short poll so a finished lazy-load redraws promptly
        th = _browse_theme(curses)

        def put(y, x, s, attr=0):  # clip-safe cell writer
            # `x < _w`, not `_w - 1`: the right-hand border lives in the last
            # column, and the old bound made it unwritable — the frame drew
            # with three sides. Writing the very last cell can make curses
            # scroll, which is what the suppressed error covers. out.plain:
            # every cell the TUI draws passes here, and its colors are curses
            # attributes, never in-band escapes — so no byte of a tap's
            # frontmatter can address the terminal through a row.
            s = out.plain(s)
            if 0 <= y < _h and 0 <= x < _w and s:
                with contextlib.suppress(curses.error):
                    scr.addnstr(y, x, s, _w - x, attr)

        filt, sel, detail = "", 0, True
        focus, scope, dscroll = "list", browse.SCOPES[0], 0
        collapse = True
        # facet -> value; "" is no filter. Every facet is always present so
        # the cache keys below have one fixed shape.
        filters = dict.fromkeys(browse.FACETS, "")
        filters["category"] = category.strip().lower()
        picker: browse.Picker | None = None   # while ^G / ^R / ^K is open
        order = browse.ORDERS[0]       # the picker's sort, kept across opens
        selected: set = set()
        # One haystack per entry per scope, built on first use and reused for
        # every keystroke: re-deriving it inside the filter cost 125 ms per key
        # over 71,700 entries, which is slower than the draw poll.
        index: dict = {}
        pools: dict = {}
        # The result list, recomputed only when something it depends on
        # changes. The loop wakes every 80 ms to redraw a finished lazy-load;
        # re-filtering 42,000 rows on each of those ticks spent the CPU on
        # an answer it already had.
        memo: tuple = (None, [])

        def pool_for(coll, fl):
            pk = (coll, *(fl[f] for f in browse.FACETS))
            if pk not in pools:
                pools[pk] = browse.narrow(unique_entries if coll else entries,
                                          fl, categories)
            return pools[pk]

        def open_facet(facet):
            # Counted over the rows the browser is showing — collapsed or
            # not — narrowed by every *other* active filter but not this
            # facet's own, so each count is what picking that row would leave
            # (the faceted-search convention). The text query is left out on
            # purpose: honouring it means a second haystack index per filter
            # combination, rebuilt on every open, over 71,700 rows — and a
            # count that moved under every keystroke would describe the query
            # rather than the facet. One walk per open, never per draw.
            base = pool_for(collapse, filters | {facet: ""})
            return browse.open_picker(
                facet, browse.facet_counts(base, facet, categories).items(),
                len(base), filters[facet], order)

        # Key codes the picker understands, by name; browse.picker_step
        # decides what each does. ←/→ and Tab both walk the facets — the
        # picker has no horizontal motion of its own to give them.
        pkeys = {27: "esc", 10: "enter", 13: "enter",
                 curses.KEY_ENTER: "enter", curses.KEY_UP: "up",
                 curses.KEY_DOWN: "down", curses.KEY_PPAGE: "pgup",
                 curses.KEY_NPAGE: "pgdn", curses.KEY_BACKSPACE: "backspace",
                 127: "backspace", 8: "backspace", 9: "next",
                 getattr(curses, "KEY_BTAB", 353): "prev",
                 curses.KEY_RIGHT: "next", curses.KEY_LEFT: "prev",
                 20: "sort"}
        facet_codes = {7: "category", 18: "tap", 11: "kind"}  # ^G ^R ^K
        while True:
            _h, _w = scr.getmaxyx()
            fkey = tuple(filters[f] for f in browse.FACETS)
            pool = pool_for(collapse, filters)
            key = (scope, collapse, fkey)
            if key not in index:
                index[key] = browse.index_entries(pool, scope, categories)
            if memo[0] != (key, filt):
                memo = ((key, filt),
                        browse.matches_indexed(index[key], filt, scope))
            found = memo[1]
            sel = max(0, min(sel, len(found) - 1))
            lay = browse.layout(_w, _h, detail=detail)
            try:
                scr.erase()
                # status.copy(): the worker thread owns the mapping; a shallow
                # copy keeps the fold safe from a mid-iteration mutation.
                _draw_frame(put, th, lay, focus)
                _draw_status(put, th, lay, "picker" if picker else focus,
                             browse.session_summary(status.copy()),
                             browse.FACET_MODES.get(picker.facet)
                             if picker else None)
                _draw_query(put, th, lay, filt, focus, len(found), len(pool),
                            len(selected), hidden if collapse else 0,
                            browse.query_chips(filters))
                _draw_scopes(put, th, lay, scope, focus)
                if picker:
                    rows = _draw_picker(put, th, lay, picker)
                else:
                    rows = _draw_rows(put, th, lay, found, sel, selected,
                                      filt, focus, describe, categories,
                                      installed_rows,
                                      copies if collapse else None, status,
                                      scope, hidden if collapse else 0,
                                      filters)
                if lay.has_detail and found:
                    dscroll = _draw_detail(
                        put, th, lay, found[sel], dscroll, focus,
                        installed_rows, status,
                        browse.install_target(found[sel], targets), categories)
                scr.refresh()
            except curses.error:
                pass  # terminal too small mid-draw; retry on next key
                rows = 1
            key = scr.getch()
            if key == -1:                                 # poll tick, no key
                continue
            if picker is not None:
                # The picker owns every key while it is open: Esc closes it
                # rather than quitting the browser behind it.
                name = pkeys.get(key) or (
                    "facet:" + facet_codes[key] if key in facet_codes
                    else chr(key) if 32 <= key <= 126 else "")
                if not name:
                    continue
                picker, act = browse.picker_step(picker, name, max(1, rows))
                order = picker.order
                if act == "apply":
                    filters[picker.facet] = browse.picker_value(picker) or ""
                    picker, sel, dscroll = None, 0, 0
                elif act == "cancel":
                    picker = None
                elif act in ("next", "prev"):
                    picker = open_facet(browse.next_facet(
                        picker.facet, 1 if act == "next" else -1))
                elif act:                                 # facet:<name>
                    picker = open_facet(act.split(":", 1)[1])
                continue
            if key in facet_codes:                        # ^G ^R ^K
                picker = open_facet(facet_codes[key])
                continue
            if key == 9 and found:                        # TAB: multi-select
                selected.symmetric_difference_update({_desc_key(found[sel])})
                continue
            if key == 27:                                 # ESC: quit
                return
            if key in (10, 13, curses.KEY_ENTER) and found:
                # Enter confirms, the way every other picker does. `i` used to
                # install and `q` used to quit; both are printable, and once
                # space types into the query every printable key has to.
                #
                # It installs in place rather than exiting: the browser is for
                # finding several things, and dropping to a shell after the
                # first one makes the user re-run and re-type to get the next.
                start_install([e for e in entries if _desc_key(e) in selected]
                              if selected else [found[sel]])
                selected.clear()
                continue
            if key in (curses.KEY_LEFT, curses.KEY_RIGHT) and \
                    browse.scope_step(focus, "left" if key == curses.KEY_LEFT
                                      else "right"):
                # Item 2: on the toggle row the horizontal arrows pick a scope.
                scope = browse.next_scope(
                    scope, browse.scope_step(
                        focus, "left" if key == curses.KEY_LEFT else "right"))
                sel, dscroll = 0, 0
                continue
            if key == curses.KEY_UP:
                focus, sel = browse.move_focus(focus, "up", sel, len(found),
                                               lay.has_detail)
                if focus == "detail":
                    dscroll -= 1
            elif key == curses.KEY_DOWN:
                focus, sel = browse.move_focus(focus, "down", sel, len(found),
                                               lay.has_detail)
                if focus == "detail":
                    dscroll += 1
            elif key == curses.KEY_RIGHT:
                focus, sel = browse.move_focus(focus, "right", sel, len(found),
                                               lay.has_detail)
            elif key == curses.KEY_LEFT:
                focus, sel = browse.move_focus(focus, "left", sel, len(found),
                                               lay.has_detail)
            elif key == curses.KEY_NPAGE:
                sel = min(sel + max(1, rows), max(0, len(found) - 1))
            elif key == curses.KEY_PPAGE:
                sel = max(0, sel - max(1, rows))
            elif key in (curses.KEY_BACKSPACE, 127, 8):
                filt, sel, dscroll = filt[:-1], 0, 0
            elif key == 20:                               # ^T: cycle scope
                scope, sel = browse.next_scope(scope), 0
            elif key == 4:                                # ^D: show duplicates
                collapse, sel, dscroll = not collapse, 0, 0
            elif 32 <= key <= 126:
                # 32 is SPACE, and it belongs to the query: the range used to
                # start at 33 with space bound to select, so two words could
                # never be searched for at once. Selection moved to TAB.
                filt, sel, dscroll = filt + chr(key), 0, 0
                focus = "search" if focus == "search" else focus

    # Everything allocated so far lives as long as the browser does, and the
    # collector would otherwise walk all of it — every catalogue dict — on
    # each gen-2 pass, which the ranking's per-keystroke tuples trigger.
    # Measured over a 61,801-entry catalogue: a one-letter query 122 ms
    # unfrozen, 52 ms frozen. Frozen here, right before the try whose finally
    # undoes it: freezing ~350 lines earlier meant anything raising in the
    # setup between (``_install_targets``, say) left the collector frozen for
    # the rest of the process. And only when nothing else froze it, because
    # ``gc.unfreeze()`` releases every frozen object, not just this call's.
    froze = gc.get_freeze_count() == 0
    if froze:
        gc.freeze()
    try:
        curses.wrapper(ui)  # wrapper guards drawing with try/finally endwin()
    except KeyboardInterrupt as exc:
        # ^C. The install in flight finishes (the join below) — killing it
        # between the copy and the lock write is what left an unrecorded store
        # dir — and nothing queued behind it starts. The caller reports both
        # and re-raises, so the exit code stays the interrupt's.
        session.interrupted = exc
        cancel.set()
        with queue_lock:
            for req in queue:
                session.cancelled.extend(req)
            queue.clear()
    finally:
        if froze:
            gc.unfreeze()
        # Join on every way out. Quitting right after Enter must not leave an
        # install half-written, nor its result unreported.
        for t in workers:
            t.join()
    return session if session.requested() or session.interrupted else None


def _draw_frame(put, th, lay, focus):
    """Outer box, column divider, and the title tab sitting in the top rule.

    The key hints and the session chip used to live in here too — the hints
    on a chrome row of their own, the chip in the bottom rule. Both moved to
    the status bar under the frame (:func:`_draw_status`), which gave a
    result row back to the list and stopped the chip fighting the divider's
    tee for the same cells.
    """
    w, h = lay.w, lay.h
    if w < 4 or h < 6:
        return
    inner = w - 2
    bottom = lay.bottom
    put(0, 0, "╭" + "─" * inner + "╮", th["border"])
    # ╭─ ●●● ─┤ ◆ boost browse ├──── the title is a tab set into the rule,
    # with the window dots grouped ahead of it so they read as one cluster of
    # controls rather than as part of the rule.
    put(0, 2, " ", th["border"])
    put(0, 3, "●", th["dot_r"])
    put(0, 4, "●", th["dot_y"])
    put(0, 5, "●", th["dot_g"])
    put(0, 6, " ─┤ ", th["border"])
    put(0, 10, "◆", th["accent"])
    title = " boost browse "
    put(0, 11, title, th["title"])
    put(0, 11 + len(title), "├", th["border"])
    # The one gradient moment: the rest of the top rule runs cyan → violet →
    # pink (glyphs unchanged — repainted in place, so monochrome loses
    # nothing). The theme decides whether the stops are distinct hues or
    # collapse to a single accent; see _browse_theme.
    grad_x = 12 + len(title)
    # Tolerate a theme without the stop list (the draw loop never raises on a
    # frame): anything short falls back to the plain border attr.
    stops = th["rule"] if isinstance(th["rule"], (list, tuple)) else ()
    for i, (start, length) in enumerate(browse.rule_segments(
            max(0, w - 1 - grad_x))):
        put(0, grad_x + start, "─" * length,
            stops[i] if i < len(stops) else th["border"])
    # Item 1: the focused pane is obvious. Its border brightens and it gets a
    # caption in the divider — a scrollable pane with no focus affordance is a
    # pane the user cannot tell they are driving.
    list_edge = th["border_focus"] if focus in ("list", "search", "scopes") \
        else th["border"]
    detail_edge = th["border_focus"] if focus == "detail" else th["border"]
    for y in range(1, bottom):
        put(y, 0, "│", list_edge if y >= lay.body_y else th["border"])
        put(y, w - 1, "│",
            detail_edge if lay.has_detail and y >= lay.body_y else th["border"])
    # rule between the chrome and the body, tee'd where the divider lands
    sep = lay.body_y - 1
    put(sep, 0, "├" + "─" * inner + "┤", th["border"])
    if lay.has_detail:
        put(sep, lay.detail_x - 1, "┬", th["border"])
        for y in range(lay.body_y, bottom):
            put(y, lay.detail_x - 1, "│", detail_edge)
        cap = " details " if focus != "detail" else " details · ↑↓ scroll "
        if lay.detail_w > len(cap) + 2:
            put(sep, lay.detail_x + 1, cap,
                th["accent"] if focus == "detail" else th["muted"])
    put(bottom, 0, "╰" + "─" * inner + "╯", th["border"])
    if lay.has_detail:
        put(bottom, lay.detail_x - 1, "┴", th["border"])


def _draw_status(put, th, lay, focus, summary=None, mode=None):
    """The tmux-style status bar under the frame: mode pill, the hints for
    that mode, and the session's install chip at the right.

    The hints change with focus because the keys do — ``←`` picks a scope on
    the toggle row and leaves the detail pane everywhere else, and a single
    hint line could only ever describe one of those. All of the placement is
    :func:`browse.status_spans`; this only paints it.
    """
    if not lay.has_status:
        return
    for x, role, text in browse.status_spans(focus, lay.w, summary, mode):
        put(lay.status_y, x, text, th.get(role) or th.get("ok") or 0)


def _draw_query(put, th, lay, filt, focus, n_found, n_all, n_sel, hidden=0,
                chips=()):
    """The query row: chevron, a chip per active facet filter, text, cursor
    when focused, right-aligned count.

    ``hidden`` is stated, never implied: a browser that quietly drops a third of
    the catalogue and shows a smaller total is indistinguishable from one with a
    broken filter. The category chip sits where the query starts for the same
    reason — it narrows as much as the text does, so it reads as part of it.
    The count's denominator is the pool after every filter, so ``n/m`` stays
    the share of what the chips allow rather than of the whole catalogue.
    """
    active = focus == "search"
    put(1, 2, "❯", th["prompt"] if active else th["border"])
    qx = 4
    for chip in chips:
        put(1, qx, chip, th["category"])
        qx += len(chip) + 1
    put(1, qx, filt or "type to filter…",
        th["query"] if filt else th["help"])
    if active:
        put(1, qx + len(filt), "▏", th["prompt"])
    tail = browse.count_tail(n_found, n_all, n_sel, hidden)
    put(1, max(qx + len(filt) + 2, lay.w - 2 - len(tail)), tail, th["count"])


def _draw_scopes(put, th, lay, scope, focus):
    """Toggle row — which field the query is matched against.

    ``● all  name  descr  tap  category``: the active scope carries the dot
    *and* the accent, so it reads with the colour off. Item 2: reachable by
    arrow; when the row holds focus the active toggle underlines and the row
    says that left/right pick, rather than leaving ^T as the only way in.
    """
    active = focus == "scopes"
    x = 2
    for name in browse.SCOPES:
        on = name == scope
        label = browse.scope_label(name)
        if on:
            put(2, x, "●", th["accent"])
            # The active toggle is underlined while the row is focused, so
            # "which one is selected" and "which pane am I in" stay separate.
            put(2, x + 2, label, th["accent"] | (4 if active else 0))
        else:
            put(2, x + 2, label, th["muted"])
        x += 4 + len(label)
        if x > lay.w - 6:
            break
    if active and x + 10 < lay.w - 2:
        put(2, x, "← → pick", th["help"])


def _draw_rows(put, th, lay, found, sel, selected, filt, focus,
               describe, categories, installed, copies=None,
               status=None, scope="all", hidden=0, filters=None):
    """The result list. Returns how many rows fit, for page-up/down.

    Columns inside the pane: the ``▌`` selection bar, the ✓ multi-select
    mark, the install-state glyph, then the name at ``_NAME_X``. The ★ column
    is gone — on a curated catalogue it marked every row — and curated lives
    in the detail chips.
    """
    rows = max(1, lay.body_h // 2)
    lw = lay.list_w
    bottom = lay.bottom
    if not found:
        # A silent void is indistinguishable from a hung draw; the pane says
        # what happened and which keys widen the net (see browse.empty_lines).
        for i, (role, text) in enumerate(browse.empty_lines(
                filt, scope, hidden, filters=filters or {})):
            y = lay.body_y + 1 + i
            if y >= bottom:
                break
            put(y, lay.list_x + 2, text[:max(0, lw - 4)], th[role])
        return rows
    top = max(0, min(sel - rows + 1, max(0, len(found) - rows)))
    if sel < top:
        top = sel
    view = found[top:top + rows]
    has_bar = len(found) > rows
    # The rail keeps a one-column gutter to the pane edge, plus the scrollbar
    # column when the list overflows.
    railw = lw - (2 if has_bar else 1)
    for i, e in enumerate(view):
        y = lay.body_y + i * 2
        if y + 1 >= bottom:
            break
        chosen = top + i == sel
        # Item 5: the whole row highlights, not just its marker. Painting the
        # full span first means the badges and description inherit it too —
        # a soft slate where the terminal has one, reverse video where not.
        row_attr = th["row_sel"] if chosen else 0
        if chosen:
            put(y, lay.list_x, " " * lw, row_attr)
            put(y + 1, lay.list_x, " " * lw, row_attr)
            put(y, lay.list_x, "▌", th["sel_bar"])
            put(y + 1, lay.list_x, "▌", th["sel_bar"])
        x = lay.list_x + 1
        put(y, x, "✓" if _desc_key(e) in selected else " ",
            row_attr or th["check"])
        # The state mark carries the whole install lifecycle (◐ / ✗ / ●),
        # from the same glyph table the detail pane reports with.
        st = (status or {}).get(_desc_key(e), (None, ""))[0]
        glyph, role = browse.state_glyph(st, _row_installed(e, installed))
        put(y, x + 1, glyph, row_attr or th[role])
        nx = lay.list_x + _NAME_X
        namew = max(4, min(len(e["name"]), lw - _NAME_X - 2))
        nm = out.truncate(e["name"], namew)
        put(y, nx, nm, th["row_sel_name"] if chosen else th["name"])
        if not chosen:
            for pos in browse.highlight_positions(filt, nm):
                if pos < len(nm):
                    put(y, nx + pos, nm[pos], th["match"])
        # The badge rail right-aligns to the pane edge so kind/category/tap
        # stop wandering with every name length. A collapsed row's ×N count
        # leads the rail and is the last badge to drop — copies are accounted
        # for, never disappeared.
        rail = []
        n_copies = (copies or {}).get(id(e), 1)
        if n_copies > 1:
            rail.append(("×%d" % n_copies, "accent_dim"))
        rail += _row_badges(e, categories)
        name_end = _NAME_X + len(nm) + 2
        for bx, text, tkey in browse.badge_positions(name_end, rail, railw):
            put(y, lay.list_x + bx, text, row_attr or th[tkey])
        put(y + 1, nx, out.truncate(describe(e),
                                    max(4, lw - _NAME_X - (3 if has_bar else 2))),
            row_attr or th["desc"])
    if has_bar:
        # The detail pane always had one; a 70,000-row list deserves to know
        # where it is too. Same track/thumb vocabulary as the detail edge.
        bar = browse.scrollbar(len(found), rows, top)
        if bar:
            bstart, blen = bar
            attr = th["border_focus"] if focus == "list" else th["border"]
            bx = lay.list_x + lw - 1
            for j in range(rows):
                thumb = bstart <= j < bstart + blen
                for dy in (0, 1):
                    y = lay.body_y + j * 2 + dy
                    if y >= bottom:
                        break
                    put(y, bx, "█" if thumb else "│", attr)
    return rows


def _draw_picker(put, th, lay, p):
    """The facet picker, drawn over the list pane. Returns how many rows fit,
    for page-up/down.

    Over the list rather than in a window of its own: the query, the count and
    the detail pane stay where they were, so picking a filter reads as
    changing a filter, not as leaving the browser. Row one names the facets —
    the open one dotted, as the scope toggles are, so it reads with the colour
    off — and the sort; row two is the picker's own query.
    """
    lw = lay.list_w
    x = lay.list_x + 2
    for facet in browse.FACETS:
        on = facet == p.facet
        put(lay.body_y, x, ("● " if on else "  ") + facet,
            th["head"] if on else th["muted"])
        x += len(facet) + 4
    sort = "^T " + browse.order_label(p.order)
    if x + len(sort) < lay.list_x + lw - 1:
        put(lay.body_y, lay.list_x + lw - 1 - len(sort), sort, th["muted"])
    vis = browse.picker_visible(p)
    qy = lay.body_y + 1
    put(qy, lay.list_x + 2, "❯", th["prompt"])
    put(qy, lay.list_x + 4, p.query or "type to filter…",
        th["query"] if p.query else th["help"])
    put(qy, lay.list_x + 4 + len(p.query), "▏", th["prompt"])
    tail = browse.picker_tail(p)
    put(qy, max(lay.list_x + 6 + len(p.query), lay.list_x + lw - 1 - len(tail)),
        tail, th["count"])
    visible = max(1, lay.bottom - lay.body_y - 2)
    if not vis:
        for i, (role, text) in enumerate(browse.picker_empty(p.query)):
            if lay.body_y + 2 + i < lay.bottom:
                put(lay.body_y + 2 + i, lay.list_x + 2,
                    text[:max(0, lw - 4)], th[role])
        return visible
    sel = max(0, min(p.sel, len(vis) - 1))
    top = browse.picker_top(sel, len(vis), visible)
    width = max(0, lw - 3)
    for i, (value, n) in enumerate(vis[top:top + visible]):
        y = lay.body_y + 2 + i
        if y >= lay.bottom:
            break
        chosen = top + i == sel
        line = browse.picker_line(value, n, width, value == p.active)
        if chosen:
            put(y, lay.list_x, " " * lw, th["row_sel"])
            put(y, lay.list_x, "▌", th["sel_bar"])
        put(y, lay.list_x + 2, line,
            th["row_sel_name"] if chosen else th["value"])
        if not chosen:
            for col in browse.picker_marks(p.query, value, n, width):
                put(y, lay.list_x + 2 + col, line[col], th["match"])
    return visible


#: Detail-pane role -> theme key, for roles whose names differ.
_DETAIL_ROLE_KEYS = {"title": "detail_name", "desc": "value", "ok": "ok_line"}


def _draw_detail(put, th, lay, entry, dscroll, focus, installed,
                 status=None, install_to=None, categories=None):
    """The right-hand panel. Returns the clamped scroll offset."""
    st, msg = (status or {}).get(_desc_key(entry), (None, ""))
    # -3, not -2: one column of left padding, and one on the right reserved for
    # the scrollbar. At -2 a wrapped sentence ran into the thumb.
    lines = browse.detail_lines(entry, width=max(8, lay.detail_w - 3),
                                installed=_row_installed(entry, installed),
                                state=st, message=msg, install_to=install_to,
                                categories=categories)
    visible = max(0, lay.body_h)
    dscroll = browse.clamp_scroll(dscroll, len(lines), visible)
    active = focus == "detail"
    for i, line in enumerate(lines[dscroll:dscroll + visible]):
        y = lay.body_y + i
        if y >= lay.bottom:
            break
        if browse.line_role(line) == "rule":
            put(y, lay.detail_x, "─" * max(0, lay.detail_w), th["border"])
            continue
        x = lay.detail_x + 1
        for role, text in line:
            key = _DETAIL_ROLE_KEYS.get(role, role)
            put(y, x, text, th[key] if key in th else th["field"])
            # Columns, not codepoints: after a CJK label span the next span
            # started inside it, half a line to the left of where it drew.
            x += out.visible_len(text)
    if len(lines) > visible and visible > 0:
        bar = _scrollbar(len(lines), visible, dscroll)
        if bar:
            bstart, blen = bar
            for i in range(visible):
                y = lay.body_y + i
                if y >= lay.bottom:
                    break
                thumb = bstart <= i < bstart + blen
                put(y, lay.detail_x + lay.detail_w - 1,
                    "█" if thumb else "│",
                    th["border_focus"] if active else th["border"])
    return dscroll


def _print_categories(entries, categories, by_count=False) -> int:
    """``boost browse --categories``: each category and its item count, over
    the deduplicated catalogue — the numbers and the order the ^G picker
    shows (A–Z, ``uncategorized`` last; ``--by-count`` for largest first)."""
    unique = [e for e, _n in browse.dedupe(entries)]
    rows = browse.picker_rows(unique, categories,
                              order="count" if by_count else "az")[1:]
    out.heading("%d categories · %s items" % (len(rows),
                                              format(len(unique), ",")))
    # plain(): a category is frontmatter, and its ESC/BEL bytes both reached
    # the terminal and counted as columns, pushing that row's count out of line.
    out.table([(out.plain(c), format(n, ",")) for c, n in rows],
              headers=("category", "items"), whole=("category",))
    out.info(out.c("open one with `boost browse --category <name>`", out.DIM))
    return 0


def _report_browse_session(session: browse.InstallSession) -> int:
    """What the browser's in-place installs did, said once the curses screen
    is gone, in ``boost install``'s words.

    Each landed item gets the canonical install report
    (:func:`pkg._report_result`) — the injection and secret scan, and the MCP
    offer, which prompts and so could not run under curses. A pick already
    installed at the version offered gets ``boost install``'s warning and
    hint and leaves the exit 0. A refused or
    failed pick is named on stderr with its hint and makes the exit 1, as
    ``boost install`` does; before this the refusal lived only in a pane that
    had already closed, and the exit was 0. An interrupt names what it
    cancelled, then re-raises so the exit code stays the interrupt's.
    """
    from .pkg import _report_prerequisites, _report_result, _say_already_installed
    for role, text in dict.fromkeys(session.notes):
        (out.warn if role == "warn" else out.info)(text, wrap=True)
    for entry, res in session.installed:
        out.ok("installed %s v%s (%s)" % (entry["name"],
                                          out.plain(entry.get("version", "?")),
                                          entry.get("tap", "")))
        _report_result(res)
    if session.installed:
        _report_prerequisites(session.landed())
    for err in session.already:
        _say_already_installed(err)
    for entry, message, hint in session.failed:
        out.warn("%s: %s" % (entry["name"], message), stream=sys.stderr,
                 wrap=True)
        if hint:
            out.info("  " + hint, stream=sys.stderr, wrap=True)
    if session.cancelled:
        out.warn("interrupted — not installed: %s"
                 % ", ".join(e["name"] for e in session.cancelled),
                 stream=sys.stderr, wrap=True)
    if session.interrupted is not None:
        raise session.interrupted
    return session.exit_code()


def cmd_browse(argv):
    """Full-screen fuzzy browser over every catalog entry."""
    p = cliparse.parser(
        prog="boost browse",
        description="Interactive full-screen TUI with fuzzy search")
    p.add_argument("--category", type=util.nonempty_str,
                   help="open on one category (case-insensitive); ^G switches")
    p.add_argument("--categories", action="store_true",
                   help="list the categories and how many items each holds, A–Z")
    p.add_argument("--by-count", action="store_true",
                   help="with --categories: largest first instead of A–Z")
    args = p.parse_args(argv)
    if args.by_count and not args.categories:
        p.error("--by-count only applies with --categories")
    entries = sorted(catalog.all_entries(), key=operator.itemgetter("name"))
    if not entries:
        raise BoostError("no skills available to browse",
                        hint=registry.empty_state_hint())
    categories = _tap_categories()
    if args.categories:
        return _print_categories(entries, categories, args.by_count)
    narrowed = entries
    if args.category:
        # By its stamped category *or* its tap's — the same test search and
        # recommend apply (catalog.matches_category delegates here), so no
        # flag rejects a category the ^G picker lists.
        narrowed = [e for e in entries
                    if browse.in_category(e, args.category, categories)]
        if not narrowed:
            raise BoostError("no entries in category %r" % args.category,
                            hint="`boost browse --categories` lists them")
    if not (out.stdin_is_tty(sys.stdin) and sys.stdout.isatty()):
        return _browse_plain(narrowed, "interactive mode needs a TTY")
    try:
        import curses
    except ImportError:
        return _browse_plain(narrowed, "curses is unavailable on this Python")
    try:
        # The whole catalogue, not `narrowed`: the category is a filter the
        # browser can lift, so it needs the rows outside it too.
        session = _browse_tui(curses, entries, category=args.category or "")
    except curses.error as e:
        # An fd that claims isatty() but isn't a real pty (IDE run consoles,
        # `script`, TERM=dumb) can fail deep inside curses.wrapper's own
        # setup/teardown rather than at the isatty() check above. wrapper
        # already ran its finally block (endwin() included), so the screen is
        # restored by the time this is caught — printing here lands on a
        # normal terminal, not a hosed one.
        return _browse_plain(narrowed,
                             "the terminal does not support curses (%s)" % e)
    if session is None:
        return 0
    return _report_browse_session(session)


def cmd_trending(argv):
    """Rank items (skills, rules, workflows) by local install events from
    the journal."""
    p = cliparse.parser(
        prog="boost trending",
        description="Show trending items by install count")
    p.add_argument("--limit", type=util.positive_int, default=10,
                   help="max rows (default 10)")
    p.add_argument("--json", action="store_true", dest="as_json",
                   help="machine-readable output")
    args = p.parse_args(argv)
    # New installs only: `boost update` and `boost reinstall` journal an
    # "install" per refresh, and counting them ranked an item by how often its
    # tap moved rather than by how often anyone chose it.
    evs = [ev for ev in journal.events(action="install")
           if journal.is_new_install(ev)]
    # setdefault, not a dict comprehension: a comprehension keeps the LAST
    # entry per name (whichever tap sorts last in catalog.all_entries()),
    # while cmd_recommend's equivalent aggregation (agg.setdefault) keeps the
    # first — so the two commands showed different descriptions for a name
    # shipped by more than one tap. First-wins here matches that convention.
    by_name: dict[str, dict] = {}
    # (tap, name) too: a ranked row was installed from one particular tap,
    # which its journal event names, and that tap's entry is the one to
    # describe. First-wins is only the fallback for an event with no tap.
    by_tap_name: dict[tuple[str, str], dict] = {}
    for e in catalog.all_entries():
        by_name.setdefault(e["name"], e)
        by_tap_name.setdefault((e["tap"], e["name"]), e)
    if not evs:
        curated = sorted((e for e in by_name.values() if e.get("curated")),
                         key=operator.itemgetter("name"))[:args.limit]
        if args.as_json:
            # `source` names which of the two lists this is. They answer
            # different questions — what this machine installs versus what the
            # catalogue recommends — and a consumer that could not tell them
            # apart would read curated picks as local activity.
            print(json.dumps(
                {"source": "curated", "items": [
                    {"name": e["name"], "version": e["version"],
                     "kind": e.get("kind", "skill"),
                     "description": e.get("description", "")}
                    for e in curated]}, indent=2))
            return 0
        out.heading("curated picks (no local install data yet)")
        if not curated:
            print(out.empty_state("no curated skills available",
                                  hint=registry.empty_state_hint(),
                                  wrap=True))
            return 0
        # reserve name/version/kind columns
        descw = max(out.term_width() - 34, 24)
        # Sanitised before the truncate, so it clips printable columns.
        out.table([(out.plain(e["name"]), "v" + out.plain(e["version"]),
                    out.plain(e.get("kind", "skill")),
                    out.truncate(out.plain(e["description"]), descw))
                   for e in curated],
                  headers=("name", "version", "kind", "description"),
                  whole=("name",))  # `boost install <name>`
        return 0
    agg: dict[str, Any] = {}
    for ev in evs:  # most-recent-first, so first ts per subject is the latest
        name = ev.get("subject") or "?"
        rec = agg.setdefault(name, {"count": 0, "last": ev.get("ts", ""),
                                    "tap": ev.get("tap")})
        rec["count"] += 1
    ranked = sorted(agg.items(), key=lambda kv: (-kv[1]["count"], kv[0]))
    entry_for = {name: by_tap_name.get((rec["tap"], name))
                 or by_name.get(name, {}) for name, rec in ranked}
    if args.as_json:
        # `kind` is carried so rules and workflows stay distinguishable —
        # the prose table shows it, and a payload that dropped it would make
        # every row look like a skill.
        print(json.dumps(
            {"source": "installs", "items": [
                {"name": name, "installs": rec["count"], "last": rec["last"],
                 "kind": entry_for[name].get("kind", "skill"),
                 "description": entry_for[name].get("description", "")}
                for name, rec in ranked[:args.limit]]}, indent=2))
        return 0
    # reserve name/installs/last/kind columns
    descw = max(out.term_width() - 54, 24)
    out.table([(out.plain(name), str(rec["count"]), util.rel_time(rec["last"]),
                out.plain(entry_for[name].get("kind", "skill")),
                out.truncate(out.plain(entry_for[name].get("description", "")),
                             descw))
               for name, rec in ranked[:args.limit]],
              headers=("name", "installs", "last", "kind", "description"),
              whole=("name",))  # `boost install <name>`
    out.info(out.role("based on local install activity", "muted"))
    return 0


def cmd_stats(argv):
    """Lock-file, journal, and upstream stats for one skill."""
    p = cliparse.parser(
        prog="boost stats",
        description="Install statistics & trend for a single skill")
    p.add_argument("name", type=util.nonempty_str, help="skill name")
    p.add_argument("--json", action="store_true", dest="as_json",
                   help="machine-readable output")
    args = p.parse_args(argv)
    # `args.name` may be tap-qualified (`owner/repo:skill`); resolve to the
    # bare name the lock, journal and store dir key on, honoring the
    # qualifier against the installed tap — `store.skill_store_dir` rejects
    # the qualified string outright since ":" is not a safe path component.
    # `find_any`-backed resolution: a rule's lock facts are the answer, not
    # "no skill named X". `catalog.find` keeps the original string so a
    # qualifier still narrows a not-yet-installed lookup.
    name, kind, lock = store.resolve_lock_entry(args.name)
    # A skill installed `--local` into the current project is installed —
    # `boost list` shows it — and its copy is in the repo, not the store.
    prow = None
    if lock is None:
        prow = integrity.resolve_skill(args.name)
        if prow is not None:
            kind, lock = "skill", prow.entry
    kind = kind or "skill"
    qualifier, _bare = catalog.split_name(args.name)
    matches = catalog.find_installed(args.name, lock)
    cat: dict | None
    if lock is None and matches:
        # Nothing installed to narrow by, so the row is picked the way `info`
        # picks it: `matches[0]` described whichever tap sorted first — and
        # suggested an install that then refused the same name as ambiguous.
        cat = catalog.resolve_one(args.name)
    else:
        cat = catalog.for_lock(matches, lock)
    if not lock and not cat:
        raise BoostError("no skill named %r installed or in any tap" % args.name,
                        hint=catalog.join_hints(catalog.search_hint(name),
                                                catalog.stale_commit_hint()))
    acts = journal.activity_counts(catalog.events_for_tap(
        journal.events(subject=name), qualifier, lock))
    latest = cat["version"] if cat else None
    upstream = None
    if cat:
        with contextlib.suppress(BoostError):
            tap = registry.get(cat["tap"])
            if tap.is_cloned:
                lines = gitutil.log_for_path(tap.path, cat["rel_dir"], n=1)
                upstream = lines[0] if lines else None
    # Only a skill has a canonical store dir — a rule/workflow materializes
    # into shared agent files instead of a directory boost owns, so `sdir`
    # is never even looked up for those and `size` stays None rather than
    # needing its own kind check below.
    if prow is not None:
        sdir = prow.dir
    else:
        sdir = store.skill_store_dir(name) if kind == "skill" else None
    size = util.dir_size(sdir) if sdir and lock and sdir.is_dir() else None
    scope = (scopes.SCOPE_PROJECT if prow is not None
             else scopes.SCOPE_USER if lock else None)
    # Edited since install, by doctor's and verify's own check, as `list`
    # and `info` report it.
    edited = (lock is not None and kind == "skill"
              and integrity.locally_edited(
                  "skill", name, lock,
                  base=prow.base if prow is not None else None))
    if args.as_json:
        print(json.dumps({
            "name": name, "kind": kind, "installed": bool(lock), "lock": lock,
            "scope": scope, "modified": edited,
            "size": size, "activity": acts,
            "catalog": ({"latest": latest, "tap": cat["tap"],
                         "description": cat["description"],
                         "upstream": upstream} if cat else None)}))
        return 0
    # Display copies from here on: the lock and catalogue rows, the latest
    # version and the upstream commit subject are all tap-authored text. The
    # update check compares the raw versions, before they are sanitised.
    newer = bool(lock and latest
                 and util.semver_gt(latest, lock.get("version", "0")))
    name, lock, cat = out.plain(name), out.plain_fields(lock), out.plain_fields(cat)
    latest = out.plain(latest) if latest else latest
    upstream = out.plain(upstream) if upstream else upstream
    out.heading(name if kind == "skill" else "%s (%s)" % (name, kind))
    if lock:
        out.kv("version", lock.get("version", "?"))
        out.kv("tap", lock.get("tap", "?"))
        if prow is not None:
            out.kv("scope", "project (%s)" % paths.tilde(prow.base))
        out.kv("installed", util.rel_time(lock.get("installed_at", "")))
        out.kv("updated", util.rel_time(lock.get("updated_at", "")))
        # Sorted for both kinds — before this, a rule/workflow's agents line
        # was sorted and a skill's printed raw lock/install order, which read
        # like two commands disagreeing about the same fact rather than one
        # command describing two kinds of item.
        # Written agents only: a row boost no longer writes is kept so an
        # uninstall can reverse it, not because the item reaches that agent.
        out.kv("agents", integrity.reach_line(kind, lock, name), wrap=True)
        out.kv("pinned", "yes" if lock.get("pinned") else "no")
        if lock.get("quarantined"):
            out.kv("quarantined", "yes")
        out.kv("sha256", str(lock.get("sha256", ""))[:12])
        if edited:
            out.kv("modified", out.role("yes", "warn")
                   + out.role("  (edited since install)", "muted"))
        if size is not None:
            out.kv("size", util.human_size(size))
        if cat and cat.get("description"):
            out.kv("description", cat["description"], wrap=True)
    elif cat:   # no lock means the guard above found a catalog entry
        out.kv("version", cat["version"])
        out.kv("tap", cat["tap"])
        out.kv("description", cat["description"], wrap=True)
        # As typed: a bare name can resolve to another tap's copy, or not at
        # all, where the qualified spelling just resolved to this one.
        out.info(out.role("not installed — `boost install %s`"
                          % out.plain(args.name), "muted"))
    out.kv("activity", "%d installs · %d updates · %d reinstalls · "
           "%d uninstalls" % (acts["install"], acts["update"],
                              acts["reinstall"], acts["uninstall"]),
           wrap=True)
    if lock and latest:
        if newer:
            out.kv("latest", "%s %s" % (latest, out.role("(update available)", "warn")))
        else:
            out.kv("latest", "%s %s" % (latest, out.role("(up to date)", "muted")))
    if upstream:
        out.kv("upstream", upstream, wrap=True)
    return 0


def cmd_count(argv):
    """One-line inventory: installed / available / taps / discovery index."""
    p = cliparse.parser(
        prog="boost count",
        description="Quick summary of installed / available / taps")
    p.add_argument("--json", action="store_true", dest="as_json",
                   help="machine-readable output")
    args = p.parse_args(argv)
    by_kind = {kind: len(section)
               for kind, section in lockfile.all_installed().items()}
    # The current project's `--local` skills are installed too: the count
    # is of what `boost list` shows, so both scopes' rows add up here.
    by_kind["skill"] += len(integrity.project_skills()[1])
    installed_n = sum(by_kind.values())
    taps_n = len(registry.list_taps())
    available_n = len(catalog.all_entries())
    discovery = None
    dpath = _discovery_path()
    if dpath.exists():
        try:
            data = json.loads(dpath.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            data = None
        if isinstance(data, dict):
            items = data.get("items")
            discovery = len(items) if isinstance(items, list) else None
    if args.as_json:
        print(json.dumps({"installed": installed_n,
                          "skills": by_kind["skill"], "rules": by_kind["rule"],
                          "workflows": by_kind["workflow"],
                          "available": available_n,
                          "taps": taps_n, "discovery": discovery}))
        return 0
    # The breakdown appears exactly when it carries information: with only
    # skills installed, "installed 2" already means two skills.
    detail = ("" if not (by_kind["rule"] or by_kind["workflow"])
              else " (%d skill%s · %d rule%s · %d workflow%s)"
              % (by_kind["skill"], _s(by_kind["skill"]),
                 by_kind["rule"], _s(by_kind["rule"]),
                 by_kind["workflow"], _s(by_kind["workflow"])))
    summary = ("installed %d%s · available %d (across %d tap%s) · discovery index %s"
               % (installed_n, detail, available_n, taps_n,
                  "" if taps_n == 1 else "s",
                  discovery if discovery is not None else "not built"))
    print(out.panel(summary, title="inventory"))
    return 0
