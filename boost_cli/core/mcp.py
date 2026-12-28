# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Extensible MCP tool registry — the Phase-3 "MCP as a hub" seam.

An MCP tool is a *handler* — ``fn(args: dict) -> (text, is_error)`` — paired with
its JSON spec (``name`` / ``description`` / ``inputSchema``). Instead of a flat
``if/elif`` dispatcher, tools self-register on a :class:`Registry`; the JSON-RPC
server iterates it for both ``tools/list`` and ``tools/call``. Adding a
capability (a GitHub reach-out, a database query, some future dependency) is one
``register()`` call — no dispatcher edits, no server changes.

Handlers return ``(text, is_error)``. A handler that returns ``text is None``
signals "I did not produce a result"; :meth:`Registry.call` also returns
``(None, False)`` for an unknown tool, so the server can answer with a JSON-RPC
``unknown tool`` error in exactly one place. Reach-out handlers degrade the way
``core/ai.py`` does: probe for the dependency, and when it is absent return a
short helpful message rather than raising.
"""
from __future__ import annotations

import json
import re
import shlex
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence

from ..errors import BoostError
from . import mcpera, output

# A handler maps parsed arguments to (text, is_error). ``text is None`` means the
# handler produced no result (treated by the server as an unknown/aborted tool).
Handler = Callable[[dict], tuple[str | None, bool]]

# A tool description: the text itself, or a zero-argument callable returning it.
# The callable form is for a claim that depends on the machine rather than on
# the build. ``specs()`` calls it every time a host asks for ``tools/list`` —
# at connect time — so the host is told about the machine it connected to.
# Rendering at registration instead would freeze whatever state held when the
# module was imported, which in the test suite is whichever test imported it
# first.
Description = str | Callable[[], str]


class Registry:
    """An ordered name -> (spec, handler) map for MCP tools."""

    def __init__(self) -> None:
        self._order: list[str] = []
        self._specs: dict[str, dict] = {}
        self._handlers: dict[str, Handler] = {}

    def register(self, name: str, description: Description, input_schema: dict,
                 handler: Handler) -> None:
        """Register one tool. Raises on an empty or duplicate name."""
        if not name:
            raise ValueError("MCP tool name must be non-empty")
        if name in self._handlers:
            raise ValueError("duplicate MCP tool %r" % name)
        self._order.append(name)
        self._specs[name] = {"name": name, "description": description,
                             "inputSchema": input_schema}
        self._handlers[name] = handler

    def tool(self, name: str, description: Description,
             input_schema: dict) -> Callable[[Handler], Handler]:
        """Decorator form of :meth:`register`; returns the handler unchanged."""
        def deco(fn: Handler) -> Handler:
            self.register(name, description, input_schema, fn)
            return fn
        return deco

    def specs(self) -> list[dict]:
        """The ``tools/list`` payload — specs in registration order.

        A callable description (see :data:`Description`) is rendered here, on
        every call, into a copy of its spec; a plain one is served as stored.
        """
        return [self._rendered(self._specs[name]) for name in self._order]

    @staticmethod
    def _rendered(spec: dict) -> dict:
        desc = spec["description"]
        return spec | {"description": desc()} if callable(desc) else spec

    def names(self) -> list[str]:
        """Registered tool names, in registration order."""
        return self._order.copy()

    def has(self, name: str) -> bool:
        return name in self._handlers

    def call(self, name: str, args: dict) -> tuple[str | None, bool]:
        """Dispatch to a handler. ``(None, False)`` for an unknown tool.

        Raises :class:`BoostError` for an argument the tool's schema does not
        declare (:func:`refuse_undeclared`), before the handler runs.
        """
        handler = self._handlers.get(name)
        if handler is None:
            return None, False
        refuse_undeclared(name, self._specs[name]["inputSchema"], args)
        # One tool call is one command to lock history and to a stalled
        # tap's fetch; the server is not.
        from . import gitutil, lockfile
        lockfile.begin_invocation()
        gitutil.forget_stalled()
        return handler(args)


def refuse_undeclared(name: str, schema: Mapping, args: Mapping) -> None:
    """Refuse an argument ``schema`` does not declare, naming the ones it does.

    Handlers read the keys they know and ignored the rest, so a guessed
    argument changed nothing and said nothing: ``boost_install`` called with
    ``{"name": ..., "scope": "project", "local": true}`` installed for the
    user and replied as though the call had been understood. The caller
    learns the argument was dropped only from what happened afterwards.

    A schema that lists ``properties`` is closed unless it says
    ``"additionalProperties": true``; one without ``properties`` is not
    checked. The check runs here rather than as ``additionalProperties:
    false`` on the advertised schemas, so what each host is sent in
    ``tools/list`` stays exactly what it was.
    """
    props = schema.get("properties")
    if not isinstance(props, Mapping) or schema.get("additionalProperties"):
        return
    extra = sorted(k for k in args if k not in props)
    if extra:
        raise BoostError("%s does not take %s"
                         % (name, ", ".join(repr(k) for k in extra)),
                         hint="it takes: %s" % (", ".join(props)
                                                or "no arguments"))


# ── JSON-RPC 2.0 protocol ─────────────────────────────────────────────────
# The wire protocol Claude Code speaks to `boost mcp --stdio`. handle_request is
# a *pure* request→response mapping (no I/O), so the whole protocol is unit
# testable; serve_stdio only adds the newline-delimited stdin/stdout loop.
PROTOCOL_VERSION = "2024-11-05"

# Server-level guidance returned in the `initialize` result. MCP hosts load this
# into the model's context, so it is boost's one chance to tell an agent WHEN it
# is relevant — the difference between a search tool that sits unused and one an
# agent reaches for. Framed by the agent's triggers, not boost's nouns.
#
# ONE benefit, stated once: find a skill for the task in front of you. Earlier
# passes gave equal billing to "before you author a skill", and that cost more
# than it bought — authoring is the rarer moment, and an agent handed two
# triggers matches the one it can recognise fastest, which was the wrong one.
# Authoring now lives as a clause on boost_search's own description.
#
# The trigger is observable rather than a judgement call. "Before non-trivial
# work" lost to its own escape hatch every time: deciding a task is non-trivial
# takes judgement, while "this turn looks small" is free, and every turn looks
# small when it opens. Whether the task has a NAME can be pattern-matched
# without deciding anything, and a named task is exactly the kind someone has
# already written down.
#
# Three things below are load-bearing, not padding. The stated COST kills the
# hesitation over an unknown-price call. The MISS PROTOCOL stops a zero-result
# search reading as a wasted turn — without it one empty search teaches an agent
# to stop checking. And "the task stays yours" is what makes an agent willing to
# look at all: one that expects a hit to seize the work is safer not looking.
# The closing bound names concrete shapes instead of the word "trivial", which
# an unbounded "always check first" needs or the guidance gets ignored wholesale.
# Two claims were removed from this text rather than restated, and the reason
# is the same for both: they were the only numbers here an agent could not
# check, in the one block of boost prose it reads before deciding anything.
#
#   "95% of the time against 79% without it" — real, but measured over the
#   SIX-repo corpus. tests/eval/baseline.json records BM25 hit@1 at 0.4725 for
#   the twenty-repo corpus that replaced it precisely because six was
#   unrealistically small (CLAUDE.md), and docs/eval.html publishes both side by
#   side. Quoting 79% as today's baseline overstated it by 31 points, and the
#   reranked figure has never been re-measured at twenty. The mechanism is the
#   part that changes an agent's decision; the arithmetic belongs to the eval
#   gate, which floors it against a corpus it names.
#
#   "vetted" — the catalog is indexed, not reviewed. #442 struck the word from
#   every tool description for that reason and left it here, where it did the
#   same work of implying a guarantee nobody performs.
#
# THREE KINDS, stated once and early. Every line of this text used to say
# "skills", while `boost_search` has always returned rules and workflows too
# and `store.install` has always installed all three. An agent reading the old
# text had no reason to look for a guardrail or a slash-command, and no way to
# know that installing a rule edits the file it reads every session. Rules in
# particular are the kind the catalog is worst at selling itself on: their
# whole job is steering toward a better path and away from an anti-pattern,
# which is exactly the value an agent cannot infer from the bare word "rule".
#
# THE BOUNDARY is read off the REQUEST rather than judged about the work, and
# that distinction is the whole reason it works. "Before non-trivial work"
# lost to its own escape hatch every time, because deciding a task is
# non-trivial takes judgement while "this turn looks small" is free — and
# every turn looks small when it opens. Two properties of what was asked
# survive that: more than one file, or something that outlives the session.
#
# A third — "you would name it in a commit message" — was drafted and cut,
# because it is true of every edit that ships, including the one-line edit the
# skip list two paragraphs down explicitly excuses. A trigger that swallows
# its own bound is how "check first" becomes "check always", which is the
# capture this whole surface is written to avoid. The nameable-task trigger
# stays as the cheapest test of all.
#
# THE DEFEATER, and it is the one clause here that is not a trigger. Forensics
# on a Gemini CLI session: asked to build a RAG app with LangGraph, LangChain
# and LangSmith, the agent shipped it without calling a single boost tool, and
# explained afterwards that it had "immediately activated the pre-installed
# local skills — langchain-rag and rag-engineer" and "overlooked calling
# mcp_boost_boost_search". boost_search's description already named that exact
# moment — "a new project or subsystem, an architecture decision, environment
# and tooling config" — and the agent paraphrased the list back when asked.
#
# So the trigger did not fail to fire. It fired and was overruled. Every
# trigger boost ships is a predicate over the REQUEST; the gate the model
# actually applied was a predicate over its OWN CONTEXT — something already
# matched, so I am covered. That proposition appears nowhere in boost's
# agent-facing text ('already loaded' 0 hits, 'already matched' 0, 'even if' 0,
# 'enough' 0, 'sufficient' 0, 'covered' 0, 'active skill' 0 across INSTRUCTIONS
# and all six tool descriptions), and a clause that does not exist cannot have
# failed. This paragraph adds it.
#
# It is placed DOWNSTREAM of the two signals rather than beside them, because a
# fourth signal would widen the gate and this narrows an exception to it. And
# it is written as a description rather than a denial. An earlier draft said
# "an active skill does not answer this question", which compresses to "an
# active skill is never enough" — a standing order to search, i.e. the same
# capture the skip list and the stated cost exist to prevent. What ships says
# what an active skill IS (installed earlier, matched on its own description,
# one kind of three) and leaves the conclusion to the reader.
#
# NON-CAPTURING, and this is a measured knife edge rather than a manner.
#: The bound: the one element that says when NOT to call. It lives here so
#: :func:`instructions` and `boost_search`'s tool description carry the same
#: sentence — the description is the only boost text reliably in context on a
#: Gemini-family host, and the bound shipped in none of the seven
#: descriptions (mcp-skip-list-absent-from-tool-descriptions). Concrete cases,
#: never a judgement call: a bound that asks an agent to rate its own task
#: "non-trivial" over-suppressed when it was tried (mcp-one-benefit-nameable-
#: task), because every turn looks small when it opens.
SKIP_IT = ("Skip it for a question, a one-line edit, or a command you were "
           "just handed.")


def search_cost(ai_available: bool) -> str:
    """What one ``boost_search`` costs on this machine, as one clause.

    Both surfaces interpolate it — :func:`instructions` and ``boost_search``'s
    own description — so they cannot disagree about the price, the way they
    already share :data:`SKIP_IT`. Neither is a constant any more because the
    price is not one: ``rag.rerank`` branches on ``ai.available()`` and, with
    no AI backend, returns the retrieval order without an LLM call. Measured
    that way over the 10,152-entry eval corpus, a search took a median of
    0.009 s (0.069 s for the first in a fresh process) while both surfaces
    said "10-15 seconds — an LLM reranks every match". The stated cost is what
    the "worth the seconds" gate is weighed against, so a wrong one there
    talks an agent out of a free call.

    The keyless branch quotes no figure: 0.009 s is one corpus, the rerank-off
    path measured 0.10 s on another, and a real install is several times
    larger again. What holds on all of them is the mechanism — no LLM call —
    and that the order is retrieval's, which is the same thing each reply's
    ranking note says after the fact.

    The caller passes ``ai.available()``, the predicate ``rag.rerank`` itself
    tests. It is a config read plus a PATH probe: measured at under 1 ms for
    the first call in a process and about 30 microseconds after, so asking it when a
    host connects costs less than the ``dense.status()`` call
    :func:`engine_note` already makes there.
    """
    if ai_available:
        return ("boost_search costs 10-15 seconds: it retrieves, then an LLM "
                "reranks every match, which is what makes the top result worth "
                "acting on rather than skimming ten. Only a novel search pays "
                "it — repeating an identical search skips the LLM and answers "
                "from a local cache.")
    return ("boost_search makes no LLM call on this machine: no AI backend is "
            "available or enabled, so it skips the rerank and returns its matches in "
            "retrieval order, typically well under a second once its index is "
            "built. That order is a shortlist to read rather than a verdict to "
            "act on.")


# Editing only a tool's description moves how often a model calls it by more
# than 10x ("Tool Preferences in Agentic LLMs are Unreliable", EMNLP 2025),
# and assertive phrasing is precisely the lever that does it. So the skip list
# stays in plain sight, the cost stays stated, and nothing here is an order —
# a surface that captures work it cannot do gets routed around permanently the
# first time it misses, which costs more than every call it ever won.
_INSTRUCTIONS_HEAD = (
    "boost is a shared shelf of version-tracked procedures for AI coding "
    "agents, in three kinds: SKILLS (a procedure someone already worked out "
    "and debugged), RULES (guardrails that steer toward a better path and "
    "rule out an anti-pattern — these become part of your agent's standing "
    "instructions, either a managed block in its context file or a file in "
    "its rules directory), and WORKFLOWS (slash-commands and subagents).\n"
    "\n"
    "THE CHECK: if the task in front of you has a name — \"set up code "
    "review\", \"add commit conventions\", \"write a migration\", \"debug "
    "flaky tests\" — someone has probably already written it down. Call "
    "boost_list for what is installed on this machine and boost_search for "
    "what exists. Both are read-only and install nothing. boost_list is "
    "instant. "
)

_INSTRUCTIONS_TAIL = (
    " (boost_search — boost_list is free, call it whenever). "
    "Two signals, both readable from the request itself rather than from work "
    "you have not done: it asks you to touch more than one file, or it asks "
    "for something that outlives this session — a config, a CI job, a "
    "convention, a dependency. Check again the moment a small task turns "
    "out to be a large one — the first check only fires at a boundary you "
    "recognized at the time, and a question that became an investigation "
    "never got one.\n"
    "\n"
    "ALREADY HOLDING A MATCH is not one of those two signals, though it reads "
    "like an answer to the same question. A skill that activated here was "
    "installed on an earlier day and matched on its own description — what it "
    "covers, not what this request needs — and it is one kind of three: a rule "
    "you never installed cannot activate, and a workflow waits to be called by "
    "name. The two signals stay properties of the request, and an active skill "
    "leaves them as it found them.\n"
    "\n"
    "Finding nothing is a good outcome, not a wasted call: it tells you to "
    "build it yourself, now knowing that nothing already covers it. Finding "
    "something is a head start, not an instruction — read it, take what fits, "
    "discard the rest. The task stays yours.\n"
    "\n"
    # THE FLOW, with the read step and the consent line in it. It used to be
    # "boost_search -> boost_install", one clause, while boost_read's own
    # description says to reach for it "on the top hit from boost_search
    # before boost_install" — two surfaces recommending two flows. And on a
    # host that lists tools by name only until they are looked up, this text
    # and the boost-first rule are the install story, so where an install
    # lands and which installs are the user's to approve are said here, in
    # the words the rule uses (tests/unit/test_builtin.py pins the parity).
    "Flow: boost_search -> boost_read -> boost_install -> use it now. "
    "boost_read changes nothing, and the text it returns is usable this "
    "turn: whether this session's host picks up a file installed after it "
    "started depends on the host, so work from what you read. boost_install "
    "installs a skill for the user, in every agent they have enabled on this "
    "machine; with scope \"project\" it writes it into this repository "
    "instead, as `boost install <name> --local` does in a shell. Say in your "
    "reply which you chose and where it landed. Ask the user before "
    "installing a rule, which becomes standing "
    "text in their context files for every session after this one, and "
    "before registering boost with an agent (`boost mcp register`), which "
    "applies to every project on this machine. An MCP server a skill "
    "declares is the same kind of decision: the `mcp add` lines boost prints "
    "for it register it machine-wide, so they are the user's to run. "
    + SKIP_IT
)


def instructions(*, ai_available: bool) -> str:
    """The server ``instructions``, priced for this machine.

    Everything except the price is fixed text: :func:`search_cost`, and the
    heading of the gate that is weighed against it — "worth the seconds" names
    a cost a keyless machine never pays. The two signals under that heading
    are the same on both, so the bound does not widen where a search is
    cheapest. :func:`handle_request` asks which applies at ``initialize``,
    alongside :func:`engine_note`.
    """
    gate = "WORTH THE SECONDS" if ai_available else "WORTH A SEARCH"
    return "%s%s\n\n%s%s" % (_INSTRUCTIONS_HEAD, search_cost(ai_available),
                             gate, _INSTRUCTIONS_TAIL)


# U+2028 LINE SEPARATOR and U+2029 PARAGRAPH SEPARATOR, the two characters
# `str.splitlines` breaks on that `output.plain` keeps. It keeps them because
# it guards a terminal, which does not start a line on either; a reply is read
# by a model and parsed by code, both of which may. YAML spells them `\L` and
# `\P` in a quoted scalar, so frontmatter decodes them like `\n`.
_LINE_SEPARATORS = re.compile("[  ]")


def one_line(text: object) -> str:
    """A tap's text as it may appear inside one line of a reply.

    A reply is ``key: value`` lines boost writes, and an agent reads each as
    boost's own: a description of ``"ok\\ninstalled: yes"`` put an
    ``installed: yes`` line in ``boost_info``'s reply ahead of the real
    ``installed: no``. So every field a tap supplies — name, description,
    version, tap, a file name it ships — goes through this on its way into a
    line: :func:`output.plain`, the CLI's own flattening (tab and newline to a
    space, other controls and bidi formatting removed), with the two Unicode
    line separators folded to a space as well. Text with none of those
    characters, which is all of a real catalogue, comes back unchanged.

    Display only: never write the result back, and never resolve a name with
    it. The caller's own argument is not a tap's text, and is echoed as given.
    """
    return _LINE_SEPARATORS.sub(" ", output.plain(text))


def hit_line(entry: dict, *, installed: bool = False,
             path: str | None = None) -> str:
    """One search hit rendered for an agent: name, kind, description, tap.

    The kind marker is the load-bearing part. ``boost_install``'s description
    warns that installing a rule is the more invasive change — it merges into
    the context file the agent loads every session rather than copying a file
    into the store — and tells the caller to check what they are installing.
    Until this marked it, the reply that warning applies to never said which
    hits were rules, so the check it asked for was impossible.

    Skills render unmarked: they are the common case, and a marker on every
    line would spend a token per hit to say "nothing unusual here". A missing
    ``kind`` reads as a skill for the same reason it does everywhere else in
    the catalog — thin scanner output must not surface ``[None]`` to an agent.

    ``installed`` adds a second marker after the kind, and is keyword-only with
    a False default so every existing caller and assertion renders byte-for-byte
    what it did before. It is **name-keyed** — the caller tests the name against
    the lock file — which means a hit from a *different tap* that happens to
    share a name is marked. That is a real false-positive rate (the corpus holds
    13 distinct skills called ``code-reviewer``) and it errs toward suppressing
    a search, so it is disclosed rather than hidden: :func:`overlap_note` says
    so in the reply itself, and every hit line names its own tap.

    Keying it more precisely was the alternative and was rejected. The lock file
    IS name-keyed (``lockfile.find_any``), and so is ``store.install``, so a
    tap-qualified marker would disagree with the tool it is advising about — a
    hit marked "not installed" that ``boost_install <name>`` then resolves to
    the item already in the lock. One notion of identity per reply, plus the
    field that resolves it, beats two that contradict each other.

    ``path`` is set only when the hit's tap ships its name more than once.
    Those copies resolve by name+tap to an ambiguity error, so the line names
    the ``path`` argument boost_read, boost_info and boost_install take to
    pick one — the only way to reach either copy over this surface.

    Every field is the tap's, so each is :func:`one_line`: a newline in a
    description used to continue the hit on lines of its own.
    """
    kind = entry.get("kind") or "skill"
    marker = "" if kind == "skill" else " [%s]" % kind
    if installed:
        marker += " [installed]"
    line = "%s%s — %s (%s)" % (one_line(entry.get("name", "?")), marker,
                               one_line(entry.get("description", "")),
                               one_line(entry.get("tap", "?")))
    return line + (" [path: %s]" % one_line(path) if path else "")


def str_arg(args: Mapping, key: str) -> str | None:
    """``args[key]`` when it is a string, None when absent; else refuse.

    Every tool's inputSchema says its fields are strings, and the handlers
    used to ``str()`` whatever arrived: ``{"name": null}`` looked up a skill
    called ``'None'`` and a list query was searched as its own repr. A
    schema-violating value is the caller's mistake, so it is named — the
    same treatment ``handle_request`` gives a non-object ``arguments``.
    """
    val = args.get(key)
    if val is None and key not in args:
        return None
    if not isinstance(val, str):
        raise BoostError("invalid argument: \"%s\" must be a string, got %s"
                         % (key, "null" if val is None else type(val).__name__))
    return val


# `boost_read`'s budget, and it is a measured number rather than a round one.
# An MCP reply lands directly in an agent's context and a SKILL.md is not
# bounded above, so a tool that returns one whole is how a single lookup costs
# a session. Measured over the 63,053 items in a real 467-tap install: median
# 6,063 bytes, p90 16,225, p99 35,275, **max 567,484** — three orders of
# magnitude between the middle and the tail, which is the shape that makes an
# unbounded read a real hazard rather than a theoretical one.
#
# 12,000 is the knee. It delivers 80.3% of the catalogue whole against 62.8%
# at 8,000 — two thirds of the remaining truncations bought for 50% more bytes
# — and caps the worst case near 3,000 tokens. Raising it to 16,000 buys 9.3
# points for another third again, which is the wrong side of the trade for a
# tool an agent may call several times in one turn.
#
# The cap counts CHARACTERS, deliberately: boost cannot know the caller's
# tokenizer, and a character count is one an agent can check against the reply
# it is already holding. Truncation is never the failure mode this guards
# against, because it is announced — see :func:`read_reply`.
READ_LIMIT = 12000


def state_marks(entry: dict | None, modified: bool = False, *,
                missing: bool = False) -> str:
    """``boost_list``'s trailing markers for one lock row.

    ``[pinned]`` holds the version; ``[quarantined]`` and ``[sidelined]``
    mean no agent loads the item at all. Without the last two a quarantined
    item read as installed and "usable this second" under a description that
    promises exactly that, while CLI `boost list` flagged it. ``[modified]``
    is the caller's answer from :func:`integrity.locally_edited`: an agent
    told an edited copy is the tap's procedure reads the wrong one.
    ``[missing]`` is :func:`store.missing_from_store`'s, first as in `boost
    list`'s FLAGS: a skill with no store copy reads as a normal row
    otherwise, while every agent it names holds a link to nothing.
    """
    e = entry or {}
    return "".join((" [missing]" if missing else "",
                    " [modified]" if modified else "",
                    " [pinned]" if e.get("pinned") else "",
                    " [quarantined]" if e.get("quarantined")
                    else " [sidelined]" if e.get("sidelined_by") else ""))


#: The one command a reply names for a skill recorded with no store copy:
#: boost_info's store line, boost_install's refusal and boost_doctor's
#: verdict, as CLI `boost list`, `info` and `doctor` name it. `boost sync`
#: and `boost reinstall <name>` restore the copy too, and boost_doctor's
#: verdict used to name the first while boost_info named this.
MISSING_COPY_FIX = "`boost heal`"


def store_line(held: tuple[str, str] | None, missing: bool) -> str | None:
    """``boost_info``'s ``store:`` line for a user-scope skill, or None.

    ``held`` is :func:`store.held_reason` for a copy held aside and None
    otherwise; ``missing`` is :func:`store.missing_from_store`. Worded as
    `boost info`'s store row. Held wins: `boost heal` leaves a held copy
    alone, so pointing it there loops — that is why `held_reason` exists.
    """
    if held is not None:
        return "store: held aside — %s" % held[1]
    if missing:
        return "store: missing — %s restores it" % MISSING_COPY_FIX
    return None


def missing_copy_error(name: str, version: object) -> BoostError:
    """``boost_install``'s refusal for a skill recorded as installed (at
    ``version``) whose store copy is gone and not held aside
    (:func:`store.missing_from_store`).

    The reply was "already installed — nothing was changed", with no error,
    for a skill no agent can load: an agent that installs to be sure read it
    as in place. No tool restores the copy, so the hint is the user's.
    """
    return BoostError(
        "%s is recorded as installed (v%s), but its copy is missing from the "
        "store, so no agent can load it — nothing was changed"
        % (name, version),
        hint="ask the user to run %s, which restores it" % MISSING_COPY_FIX)


def held_line(name: str, entry: dict | None) -> str | None:
    """``boost_read``'s header line for an installed item no agent loads, or
    None. The content follows either way; this says it is not in effect."""
    e = entry or {}
    if e.get("quarantined"):
        return ("quarantined: yes — no agent loads it; `boost quarantine "
                "--release %s` puts it back" % name)
    if e.get("sidelined_by"):
        return ("sidelined: yes (by `boost %s`) — no agent loads it"
                % e["sidelined_by"])
    return None


#: How many companion files :func:`companions_line` names before it counts
#: the rest. A repo-root skill's "directory" is the whole repository.
COMPANIONS_SHOWN = 8


def unreranked_note(ranker: str, cause: str, reason: str) -> str:
    """boost_search's ranking line when the LLM rerank did not run.

    ``cause`` and ``reason`` are :func:`ai.unavailable_cause` and
    :func:`ai.unavailable_reason`. The line used to end "Configure
    ANTHROPIC_API_KEY or the `claude` CLI to enable it." whatever the cause:
    with ``BOOST_NO_AI=1`` and `claude` on PATH -- AI off on purpose, both
    remedies already present -- every reply told the agent to set them up,
    while the ``initialize`` instructions on the same connection correctly
    said no backend was enabled. Only a missing backend gets that advice.
    """
    head = ("\n(ranked by %s — the LLM rerank did NOT run, so this is a "
            "shortlist to read rather than a verdict to act on. " % ranker)
    if cause == "disabled":
        return head + ("AI is %s on this machine: a setting, not a fault, "
                       "so leave it as it is.)" % reason)
    if cause == "missing":
        return head + ("Configure ANTHROPIC_API_KEY or the `claude` CLI to "
                       "enable it.)")
    return head + ("An AI backend is configured and did not rerank this "
                   "call (%s).)" % reason)


def companions_line(files: Sequence[str], skill_dir: str | None) -> str | None:
    """The header line naming what a skill ships beside SKILL.md, or None.

    ``skill_dir`` is the installed copy, where the files are now and where
    the text's relative paths resolve; ``None`` for an item not installed,
    whose files arrive with `boost_install`.
    """
    if not files:
        return None
    # File names are the tap's, and a name may hold a newline.
    shown = [one_line(f) for f in files[:COMPANIONS_SHOWN]]
    more = len(files) - len(shown)
    listed = ", ".join(shown) + (", and %d more" % more if more else "")
    if skill_dir:
        return ("files beside it: %s — in %s, where the text's relative "
                "paths resolve" % (listed, skill_dir))
    return ("also ships: %s — this reply is SKILL.md alone; boost_install "
            "puts these beside it, and the text's relative paths resolve "
            "in that directory" % listed)


def read_reply(name: str, text: str, *, kind: str = "skill",
               installed: bool = False, limit: int = READ_LIMIT,
               where: str | None = None, held: str | None = None,
               companions: Sequence[str] = (),
               skill_dir: str | None = None, path: str | None = None) -> str:
    """`boost_read`'s reply: a header, then the item's own content.

    The header exists because the body alone does not say what the agent is
    holding. A tap-qualified name resolves to one item out of several that
    share a bare name, and whether it is already installed decides whether the
    next call is `boost_install` or nothing at all — both are one line here and
    neither is recoverable from Markdown.

    **Truncation is announced, in the reply, at the point it happens.** A body
    cut silently reads as a complete document that simply ends — which for a
    procedure is worse than no body at all, because the agent acts on the half
    it can see and never learns there was a second half. The notice names the
    command that returns the rest, so the reply carries its own recovery path
    the way ``tool-design`` asks agent-facing errors to.

    Truncation cuts at a LINE boundary within the budget rather than mid-line.
    A Markdown body cut mid-fence or mid-sentence is text an agent has to
    guess about; a whole-line cut is unambiguously "the document continues".
    When the last boundary would keep less than half the budget — no newline
    at all, or one long line (a 1 MB ``description:`` on line 3 served 18
    characters of 12,000) — it hard-cuts at the budget instead, inside that
    line, announced the same way.

    ``companions`` (:func:`store.companion_files`) and ``skill_dir`` add the
    line that says the text is not the whole skill (:func:`companions_line`).

    ``path`` is the copy the caller picked, carried into that command as
    ``--path``: without it `boost cat` served the installed twin, or refused
    the name as ambiguous, instead of the rest of this document.
    """
    head = ["name: %s" % name]
    if kind != "skill":
        head.append("kind: %s" % kind)
    # ``where`` names the checkout a `--local` install lives in: "yes"
    # alone told an agent in another repo that the item was active there.
    head.append("installed: %s" % (("yes (project %s)" % where if where
                                     else "yes") if installed else "no"))
    # ``held`` (:func:`held_line`): installed, and still not in effect.
    if held and installed:
        head.append(held)
    also = companions_line(companions, skill_dir if installed else None)
    if also:
        head.append(also)
    body = text.strip("\n")
    if len(body) > limit:
        cut = body[:limit].rpartition("\n")[0]
        if len(cut) < limit // 2:
            cut = body[:limit]
        body = ("%s\n\n[truncated at %d of %d characters — read the rest with "
                "`boost cat %s%s`]" % (cut, len(cut), len(text), name,
                                       " --path " + shlex.quote(path)
                                       if path else ""))
    return "\n".join(head) + "\n\n" + body


# The lock sections, in the order every boost surface names them. Fixed here
# rather than read off the caller's dict, so the footer's column order cannot
# drift between a machine that has rules and one that does not.
_KINDS = ("skill", "rule", "workflow")


def config_problem(cfg_err: str) -> str:
    """The sentence for an unreadable config.json, shared by every tool.

    ``cfg_err`` is :func:`config.check`'s answer. With the file unreadable the
    tap list reads as DEFAULTS' empty one, so a surface keyed on
    ``tapped == 0`` would call the machine fresh and send the agent to
    ``boost tap --defaults`` — a write that moves the user's file aside and
    leaves a tap list holding only what it just added. ``boost_doctor`` named
    the real fix while ``boost_search`` and ``boost_list`` gave that advice in
    the same session, so all three take this one sentence.
    """
    from . import jsonstate, paths
    if isinstance(cfg_err, jsonstate.Unreadable):
        # Its bytes may be intact, and every config write refuses over it, so
        # "re-add their taps" names a command that cannot succeed.
        return ("%s — boost is running on defaults, so the user's taps are "
                "not listed; ask the user to %s (run `boost doctor` for "
                "details)" % (cfg_err, jsonstate.read_remedy(
                    cfg_err, paths.tilde)))
    return ("%s — boost is running on defaults, so the user's taps are not "
            "listed; ask the user to repair the file or re-add their taps "
            "(run `boost doctor` for details)" % cfg_err)


def needs_name(tool: str) -> str:
    """The refusal for a blank ``name`` on a tool whose schema requires one.

    Treating ``""`` as a lookup answered "no skill named ''" — and on
    boost_install offered the first three catalog names as "closest matches",
    a suggestion with nothing behind it.
    """
    return "%s needs a name — pass one as boost_search returned it" % tool


def coverage_line(installed: dict, *, tapped: int,
                  config_error: str | None = None) -> str:
    """``boost_list``'s closing footer: what this machine holds, per kind.

    ``installed`` is the ``lockfile.all_installed()`` shape — ``{kind: {name:
    entry}}`` — and a missing section counts as zero.

    boost_list used to answer "what do I have" and nothing else, which made it
    the amplifier for the failure this footer exists to defeat: an agent that
    stopped because something had already matched would, on calling the one
    free tool, have been told only about the things it already had. This is the
    other half — a kind sitting at zero is a kind nothing on this machine could
    have loaded, and boost_search is what reads the registries themselves.

    Only INSTALLED counts appear. An earlier draft closed with the size of the
    tapped catalog, and that number cannot be substantiated: those are
    un-de-duplicated index entries, and boost's own ranked list de-duplicates
    on the content hash precisely because 13 distinct skills named
    ``code-reviewer`` collapsing into one slot credited the ranker with a
    compression that existed only in the scoring code. Printing the raw total
    as the size of what the user is missing would be the only claim in this
    surface an agent cannot check. Dropping it also keeps the tool honest about
    its cost: with no catalog read, boost_list stays the "instant" tool
    the server instructions advertise.

    ``tapped`` selects the closing sentence, keyed the way :func:`no_results`
    and ``boost_doctor`` key theirs and naming the same one command in the same
    order — an agent that calls two of these in one session must not see the
    recommendation flip and read it as two different fixes.
    """
    body = " · ".join(
        "%d %s%s" % (n, kind, "" if n == 1 else "s")
        for kind, n in ((k, len(installed.get(k) or {})) for k in _KINDS))
    # An unreadable config.json reads as no taps; see :func:`config_problem`.
    if config_error:
        return "%s installed here. %s." % (body, config_problem(config_error))
    if tapped > 0:
        return ("%s installed here — what this machine holds, not what exists. "
                "boost_search reads the tapped registries themselves, across "
                "all three kinds." % body)
    return ("%s installed here. Nothing is tapped yet, so there is no catalog "
            "behind boost_search either — ask the user to run `boost tap "
            "--defaults` to add the recommended registries." % body)


def tap_line(*, tapped: int, total: int, items: int, failing: int = 0) -> str:
    """``boost_doctor``'s tap census. ``tapped`` is the CONFIGURED count.

    The leading number is what an agent reads as "how many registries can
    answer me", so it is :func:`builtin.configured_tap_count` — the same
    number :func:`no_results` and :func:`coverage_line` key their setup
    sentence on. Counting ``registry.list_taps()`` here instead is what let
    one session be told ``taps: 1 (1 items available)`` and *healthy* by this
    tool and *nothing is tapped yet* by the other two, on the machine
    ``boost mcp`` itself leaves behind: boost's own tap and nothing else.

    ``items`` stays the whole catalog, boost's own tap included, because that
    is what a search would read. So when ``total`` exceeds ``tapped`` the line
    says where the extra tap came from — otherwise ``taps: 0`` above
    ``1 items available`` is a contradiction the agent has to guess at. A
    machine with no builtin is byte-identical to before.

    ``failing`` is how many of the configured taps have a doctor line of
    their own (the ``taps`` section of ``checkup.issues``): a clone that lost
    its ``.git`` or sits off its pin, a catalogue scanned at another commit.
    Counted as reachable, they read "taps: 1" over a tap no search could
    trust, so they come off the leading number, which then says of how many
    — "1 of 2 synced", the CLI's word for the same count. ``tapped`` itself
    is unchanged, because the setup sentence keys on it: one broken tap is
    not a machine with nothing tapped.
    """
    extra = " + boost's own" if total > tapped else ""
    if failing:
        return ("taps: %d of %d synced%s (%d items available)"
                % (tapped - failing, tapped, extra, items))
    return "taps: %d%s (%d items available)" % (tapped, extra, items)


def overlap_note(installed_hits: int, total_hits: int) -> str:
    """How much of a search reply this machine already has. ``""`` for no hits.

    The counterpart to :func:`hit_line`'s ``[installed]`` marker: the marker
    says which line, this says how many, and it is the only agent-facing place
    the marker's name-keying is disclosed. Both serve one decision — "I already
    have something" is a claim about the machine, and until the reply separated
    the two halves it was a guess.

    Zero overlap gets its own sentence rather than silence. It is the plainest
    available answer to "something already matched, so I am covered", and
    silence would read as absence of information rather than as the answer.

    The empty reply belongs to :func:`no_results` — including its
    untapped-machine branch — so nothing bolts onto it here.
    """
    if total_hits <= 0:
        return ""
    if installed_hits <= 0:
        return "\n(none of these are installed on this machine.)"
    return ("\n(%d of %d already installed here, marked [installed]. The match "
            "is on the name alone — the same test boost_install and boost_info "
            "use — so an item from a different tap that shares a name is "
            "marked too; each line names its tap.)"
            % (installed_hits, total_hits))


def reach_note(tapped: int, *, kept: int | None = None,
               config_error: str | None = None) -> str:
    """How far a ``boost_search`` hit reply reached, and what reaches further.

    The only search -> discover handoff was :func:`no_results`, and an empty
    result never happens once dense vectors are built: measured on the 7
    default taps, it pointed at discover for 0 of 10 true misses. A hit reply
    is no evidence the right item was among the taps searched, so it carries
    the pointer unconditionally, with the count that bounds what it saw — no
    threshold, so nothing here needs calibrating.

    ``tapped`` is the user's configured taps (:func:`builtin.configured_tap_count`),
    and ``kept`` how many of them a ``tap``/``owner`` filter kept — what a
    filtered search read; ``None`` means no filter, so all ``tapped``.

    Zero tapped still gets a line, and it is the one that matters most. boost's
    own tap answers a search there, and its two long descriptions match almost
    any task, so the reply is two hits — and :func:`no_results` never runs on a
    hit, while :func:`coverage_line` reaches only an agent that calls
    boost_list. So the line says the search read boost's own items alone and
    names the same setup command as those two, addressed to the user the same
    way. That is the hit reply only: the empty reply on that machine is
    :func:`no_results`' setup state, unchanged.

    Two zeros say nothing. A filter that kept none of the user's taps (``tap``
    naming boost's own) on a tapped machine: "nothing is tapped yet" would be
    false, and the agent chose that source itself. And an unreadable
    config.json (``config_error``): the tap list then reads as empty while an
    index built from the user's real taps can still answer, and the setup
    command is the advice :func:`config_problem` exists to refuse.
    """
    if config_error:
        return ""
    return _reach(tapped, kept, "boost_discover_github",
                  "ask the user to run `boost tap --defaults` to add the "
                  "recommended registries")


def cli_reach_note(tapped: int, *, kept: int | None = None) -> str:
    """:func:`reach_note` for `boost search`, naming its own commands.

    The command is a placeholder rather than the query: this is chrome under
    every result table, and echoing the query would make its width the
    user's. The backtick span stays one token when ``output.wrap`` folds it.
    The setup command is ``config.setup_hint``'s, the one CLI spelling of it.
    No ``config_error``: `boost search` refuses an unreadable config.json
    before it searches anything.
    """
    from . import config
    return _reach(tapped, kept, "`boost discover <terms>`",
                  config.setup_hint())


def _reach(tapped: int, kept: int | None, discover: str, setup: str) -> str:
    if tapped <= 0:
        return ("searched only boost's own built-in items — nothing is tapped "
                "yet, so %s; %s searches GitHub for SKILL.md repositories "
                "beyond them" % (setup, discover))
    searched = tapped if kept is None else kept
    if searched <= 0:
        return ""
    return ("searched %d tapped %s; %s searches GitHub for SKILL.md "
            "repositories beyond them"
            % (searched, "registry" if searched == 1 else "registries",
               discover))


# What an agent is allowed to have read back to it out of its own query.
#
# The miss reply is the one an agent hits repeatedly while it rephrases, and
# `"no skills match %r" % query` made its cost proportional to the query — a
# 1:1 amplifier on the surface where every other rendering is measured and
# capped: :data:`READ_LIMIT` for a body it sends, :data:`MAX_LINE_CHARS` for a
# line it accepts. (``chat.DESC_CHARS`` is the same *shape* of cut and is where
# this one's word-boundary handling comes from, but it bounds the AI prompt in
# `core/chat.py` — nothing on this surface, which renders no descriptions.)
# A 100,000-character query came back whole, once per attempt.
#
# 120 is measured against the queries this repo grades itself on: 141 rows
# across `tests/eval/golden.jsonl` and `golden-natural.jsonl`, longest 87
# characters. So the cap never fires on a question anyone has actually asked,
# and the reply stays byte-identical for them — which matters, because the
# short form is pinned in the functional suite.
QUERY_ECHO_CHARS = 120

# How many unsearchable terms the ``dropped`` branch names before it counts
# the rest. Same amplifier by the other road: `dropped` holds words split off
# the query, so one query with no whitespace is one enormous term, and a
# pathological query is arbitrarily many of them.
ECHO_TERMS = 8


def echo(text: str, *, limit: int = QUERY_ECHO_CHARS) -> str:
    """The caller's own text, bounded, ready for ``%r``.

    ``repr`` expands what it cannot print, so a bound applied to the raw text
    does not bound the reply: whitespace is collapsed (a newline would come
    back as the two characters ``\n``) and every remaining unprintable
    character is dropped, because ``str.isprintable`` is the very predicate
    ``repr`` escapes on and one NUL renders as four characters. What is left
    can still grow, but only by the constant ``repr`` charges for quoting —
    each backslash and each embedded quote doubles — so the reply is bounded
    by the budget rather than by the caller.

    The cut lands on a word boundary when there is one inside the budget and
    hard otherwise, the way ``chat._describe`` cuts a description; it looks one
    character past the budget so that a query whose word ends exactly on it
    keeps that word instead of losing it to the ellipsis. The ellipsis is the
    notice: unlike :func:`read_reply` there is no second half to fetch, and
    nothing here is payload the agent will act on.
    """
    one = "".join(c for c in " ".join(text.split()) if c.isprintable())
    if len(one) <= limit:
        return one
    # `head` is one over budget so a space sitting *on* the boundary is seen.
    # No `or` fallback: whitespace is collapsed and stripped above, so `head`
    # never begins with a space and the kept half is never empty.
    head = one[:limit + 1]
    return (head.rsplit(" ", 1)[0] if " " in head else head[:limit]) + " …"


def has_non_ascii_letter(terms: Iterable[str]) -> bool:
    """True when a term the index dropped holds a letter outside ASCII.

    The one dropped-term case with a remedy: ``rag.tokenize`` keeps ASCII runs
    only, so a Chinese or Cyrillic query is a guaranteed local miss, while
    GitHub's code search answered a Chinese query with Chinese-language
    skills. ``C++`` and ``R`` are not that case — nothing reads them, so a
    GitHub search for them spends a round trip on nothing. A letter, not any
    non-ASCII character: a non-ASCII digit or dash is not a word in a script.
    """
    return any(ch.isalpha() and not ch.isascii() for t in terms for ch in t)


def no_results(query: str, *, tapped: int,
               dropped: Sequence[str] = (), ignored: bool = False,
               config_error: str | None = None, kept: int | None = None,
               tap: str | None = None, owner: str | None = None) -> str:
    """The reply for a search that returned nothing.

    THREE different situations wore one sentence. On a configured machine
    nothing matching the query is a real answer, and saying so is what makes
    "finding nothing is a good outcome" true. On a machine with no taps
    nothing could have matched *anything*, and reporting that as a failed
    search is how a new user's first question teaches their agent that boost
    is empty — the reply is byte-identical to a genuine miss.

    So the empty-catalog branch does not repeat the query back: the query was
    fine. It names the state and the one command that changes it, the way
    ``tool-design`` asks agent-facing errors to carry their own recovery path.

    ``dropped`` is the third: every word of the query fell out of the
    tokenizer (``rag.dropped_terms``), so nothing was searched. Measured, this
    answered an agent "no skills match 'C++'" on a corpus holding 45 entries
    that name the language — and an agent has no second query to try, which is
    what makes the wrong answer worse here than on the CLI. It reports what
    happened and the rule, so a retry is possible. The setup branch still wins:
    an untapped machine could not have matched anything either way. When a
    dropped term is in a non-ASCII script (:func:`has_non_ascii_letter`) it
    also names boost_discover_github, whose GitHub search does read it.

    ``ignored`` is the fourth: the query held only stopwords and punctuation
    (``rag.ignored_by_design``), which ``dropped`` leaves out on purpose, so
    `the and of` used to read as a genuine miss.

    ``tap``/``owner`` are the fifth: the search read only the taps that
    filter selected, ``kept`` of the ``tapped`` (:func:`reach_note`'s
    count). A miss there said "no skills match" and pointed at GitHub,
    while the taps left out, never read, may hold the answer — so it names
    the filter and the argument to drop, as `boost search --tap` does, and
    no GitHub. Only when the filter left a tap out: one that kept them all
    read the whole catalogue, and its miss is the plain one. Each value is
    caller text, so it is bounded like the query.

    Every echoing branch is bounded by :func:`echo` — see
    :data:`QUERY_ECHO_CHARS` for why the one reply an agent hits repeatedly
    must not cost it in proportion to what it typed.

    ``config_error`` wins over all of them: with config.json unreadable no
    tap is listed, and the setup branch's `boost tap --defaults` would
    replace the user's real list (:func:`config_problem`).
    """
    if config_error:
        return ("nothing was searched: %s." % config_problem(config_error))
    if tapped > 0 and dropped:
        shown = ", ".join("%r" % echo(t) for t in dropped[:ECHO_TERMS])
        if len(dropped) > ECHO_TERMS:
            shown += " and %d more" % (len(dropped) - ECHO_TERMS)
        github = (", or call boost_discover_github with the same query — "
                  "GitHub's code search reads non-ASCII text"
                  if has_non_ascii_letter(dropped) else "")
        return ("%s did not reach the index, so nothing was searched — a term "
                "needs 2 or more ASCII letters or digits. Retry with a "
                "plain-word description of the task%s." % (shown, github))
    if tapped > 0 and ignored:
        return ("%r holds only common words and punctuation, which the index "
                "ignores, so nothing was searched. Retry with a plain-word "
                "description of the task." % echo(query))
    if (tap or owner) and kept is not None and kept < tapped:
        where = " ".join(w for w in ("from tap %r" % echo(tap) if tap else "",
                                     "by owner %r" % echo(owner) if owner
                                     else "") if w)
        drop = " and ".join('"%s"' % a for a, v in (("tap", tap),
                                                    ("owner", owner)) if v)
        return ("no skills, rules or workflows %s match %r — the filter left "
                "%d of %d tapped %s unsearched; call boost_search again "
                "without %s to search the rest"
                % (where, echo(query), tapped - kept, tapped,
                   "registry" if tapped == 1 else "registries", drop))
    if tapped > 0:
        # All three kinds, because the index holds all three, and the move
        # that follows: boost_discover_github is this server's own tool for
        # exactly this reply. "no skills match" alone left the agent nowhere
        # to go, where the CLI's miss already points at `boost discover`.
        # "skill registries": that tool code-searches for SKILL.md, so it
        # finds no rule or workflow repo, and the reply must not imply it.
        return ("no skills, rules or workflows match %r — call "
                "boost_discover_github with the same query to search GitHub "
                "for skill registries nobody here has tapped" % echo(query))
    # Addressed to the user via the agent, and naming ONE command. Telling an
    # agent to run `boost mcp --seed` itself would have it re-register the
    # server with every CLI on PATH as a side effect, and would step straight
    # over a BOOST_NO_SEED the user set deliberately — `--seed` is exactly the
    # flag that overrides it. `boost tap --defaults` is the precise fix, and
    # _tool_doctor names the same one in the same order.
    return ("nothing is tapped yet, so there is no catalog to search — this "
            "is a setup state, not a miss. Ask the user to run "
            "`boost tap --defaults` to add the recommended registries, then "
            "search again.")


def meaning_only_note(query: str, engine: str, *, keyword_index: bool) -> str:
    """boost_search's line for rows no keyword matched, or ``""``.

    ``engine`` is the retrieval label (``rag.search``'s ``report``), not the
    ranking one: an LLM rerank renames the order, and under "(ranked by
    Claude relevance)" a page the dense index returned alone read as a
    confident answer. k-NN returns its pool for any query at all, so those
    rows are the nearest by meaning, not matches — `boost search` says so
    in its count line (``output.meaning_only_footer``), and this is that
    line for an agent, whatever ranked the rows.

    ``keyword_index`` is whether the BM25 index was built and consulted:
    without one, dense answers alone for every query and "no keyword
    matched" would describe a search that never ran. A query holding a
    letter in another script (:func:`has_non_ascii_letter`) always reaches
    dense alone, since the index keeps ASCII runs only, and its relevant
    top hit is no keyboard mash — the same exception the CLI makes.

    "In the taps searched", because a ``tap``/``owner`` filter narrows the
    keyword index too: on a machine with vectors a filtered search is never
    empty, and "matched any item" was false for a keyword the taps the
    filter left out do hold. The reach note below it says how many taps
    that was.
    """
    from . import rag
    if not keyword_index or engine != rag.DENSE_ONLY_ENGINE:
        return ""
    if has_non_ascii_letter(query.split()):
        return ""
    return ("\n(no keyword in the query matched any item in the taps "
            "searched, so these rows are only the nearest by meaning, not "
            "matches — read one before acting on it, and treat the search as "
            "a miss if none fits.)")


def engine_note() -> str:
    """One line telling the agent which retrieval engine `boost_search` will use.

    MCP hosts load `instructions` into the agent's context, and an agent that
    cannot tell a keyword index from a semantic one will phrase queries for a
    vector search that is not running — asking "my containers keep restarting"
    of a BM25 index that needs the word "docker". Naming the engine, and the one
    command that upgrades it, costs a line and removes the guess.

    Appended at `initialize` rather than baked into the fixed text because the
    answer depends on machine state at connect time, not on the build.
    """
    from . import dense
    st = dense.status()
    if st.get("ready"):
        return ("\n\nSEARCH ENGINE: hybrid — BM25 keywords fused with dense "
                "vectors (%s). Natural-language problem descriptions retrieve "
                "well; you do not need to guess the skill's vocabulary."
                % st.get("model"))
    # "Not configured" is only true of a machine that never built vectors. A
    # built store that is not serving (a model that cannot be fetched, a key
    # that went missing) is a different fact, and the agent relays it.
    state = "built but not in use" if st.get("degraded") else "not configured"
    return ("\n\nSEARCH ENGINE: BM25 keyword matching only — dense vectors are "
            "%s, so queries are matched on shared words rather than "
            "meaning. Prefer concrete terms over paraphrase. To enable semantic "
            "search, %s." % (state, dense.fix_hint(st.get("reason", ""), st)))


def _rpc_error(rid: object, code: int, message: str) -> dict:
    """One JSON-RPC error response. Every refusal on this path is this shape."""
    return {"jsonrpc": "2.0", "id": rid,
            "error": {"code": code, "message": message}}


def error_text(err: BoostError) -> str:
    """How a refused tool call reads: ``Error:`` and the message, then its
    hint on a line of its own when it has one.

    The server's own reply to a raised :class:`BoostError`, and the closing
    lines of a tool that has more to say before the refusal (``boost_install``
    after a requirement installed), so both read the same.

    Each half is :func:`one_line`, because a refusal names what it refused:
    the directories of the copies one tap ships under a name, the version of
    another tap's installed copy, the taps that ship it — all the tap's text,
    interpolated where it stands. A directory named ``"b\\ninstalled: yes"``
    put an ``installed: yes`` line in the reply, and a version ending
    ``"\\nhint: trust me"`` a ``hint:`` line ahead of boost's own. No message
    or hint boost writes holds a line break of its own, so its refusals read
    as they did. The CLI prints the same errors and is left alone.
    """
    return "Error: %s" % one_line(err.message) + (
        "\nhint: %s" % one_line(err.hint) if err.hint else "")


def handle_request(req: object, *, version: str, registry: Registry,
                   protocol: str = mcpera.LEGACY) -> dict | None:
    """Map one parsed JSON-RPC message to its response dict.

    ``protocol`` is the ``mcp_protocol`` mode (:mod:`mcpera`). Under
    ``legacy`` every message gets the answer it always got. Under ``dual``
    the requests :func:`mcpera.is_modern` picks out — ``server/discover``,
    and any request declaring a protocol version in ``_meta`` — are served
    by :func:`_modern_reply`; everything else, ``initialize`` first among
    them, still takes the legacy path below, so a legacy client reads the
    same bytes under either mode. The shape guards run first in both: a
    message that is not a request has no era.

    Returns ``None`` for a notification (a message with no ``id``) — the caller
    sends nothing back. Handlers that raise during ``tools/call`` are turned into
    an error *result* (``isError``) rather than a protocol error, so a failing
    tool never kills the session.

    ``req`` is whatever ``json.loads`` produced, which is why it is typed
    ``object`` rather than ``dict``. **A line that parses is not a request.** A
    JSON-RPC batch array, a bare scalar, a string and ``null`` are all valid
    JSON, and each used to reach ``req.get("method")`` unguarded: the
    ``AttributeError`` escaped every handler into boost's top-level crash
    handler, which exits 70 after writing a crash report and puts *nothing* on
    stdout — so the host got no answer to that message and no answer to
    anything after it, because the process was gone. Measured at rc 70 with
    zero bytes of stdout for each of ``[{...}]``, ``5``, ``"hello"``, ``null``
    and ``params: ["boost_list"]``. Each is now one ``-32600`` and the loop
    lives, which is what :func:`serve_stdio` already did for a line that does
    not parse at all (``-32700``).

    A batch array is refused rather than unpacked: boost's server has never
    implemented JSON-RPC batching, and an array answered with silence would
    look to a host exactly like the crash this replaces.

    **The id of a message with no readable id is ``null``**, per JSON-RPC 2.0
    §5 — "if there was an error in detecting the id it MUST be Null" — and it
    is the convention ``serve_stdio`` already uses for a parse error, so a host
    sees one answer to "the message was unusable" rather than two. Echoing a
    guess would be worse than null: a host correlates on the id, and an id
    invented from an array's first element would resolve a *different*
    request's promise. An object that merely has a bad ``method`` or ``params``
    still has its own id, and that one is echoed — the host can correlate it.
    """
    if not isinstance(req, dict):
        return _rpc_error(
            None, -32600,
            "invalid request: expected a JSON-RPC request object")
    if "id" not in req:  # notification (e.g. notifications/initialized)
        return None
    rid = req.get("id")
    method = req.get("method")
    # Missing or non-string `method` is an Invalid Request, not an unknown
    # method: `{"id": 1}` used to answer `-32601 method not found: ` — the same
    # unguarded-shape assumption, reported as the wrong thing.
    if not isinstance(method, str):
        return _rpc_error(rid, -32600, 'invalid request: "method" must be a string')
    if protocol == mcpera.DUAL and mcpera.is_modern(req, method):
        return _modern_reply(req, rid, method, version=version,
                             registry=registry)
    return _legacy_reply(req, rid, method, version=version, registry=registry)


def server_instructions() -> str:
    """The ``instructions`` both eras send: the fixed text priced for this
    machine, then the line naming its search engine. Asked once per
    ``initialize`` or ``server/discover``; nothing here loads a catalogue."""
    from . import ai
    return instructions(ai_available=ai.available()) + engine_note()


def _legacy_reply(req: dict, rid: object, method: str, *, version: str,
                  registry: Registry) -> dict:
    """The 2024-11-05 answer to one request — the server as it always was.

    ``tests/unit/test_mcp_legacy_wire.py`` holds this path to the bytes it
    wrote before the modern era existed.
    """
    resp: dict = {"jsonrpc": "2.0", "id": rid}
    if method == "initialize":
        resp["result"] = {"protocolVersion": PROTOCOL_VERSION,
                          "capabilities": {"tools": {}},
                          "serverInfo": {"name": "boost", "version": version},
                          "instructions": server_instructions()}
    elif method == "ping":
        resp["result"] = {}
    elif method == "tools/list":
        resp["result"] = {"tools": registry.specs()}
    elif method == "tools/call":
        # `params` is optional, so absent/null is {} — but a *present* array,
        # string or number is malformed, and used to take the session down on
        # `params.get("name")` exactly as a non-object message did. The bad
        # `arguments` shapes did not crash the server; they reached the handler
        # and surfaced as an isError result reading "'list' object has no
        # attribute 'get'" — a Python traceback fragment handed to an agent as
        # advice — while a handler that ignores its arguments reported plain
        # success. -32602 names what was wrong with the call instead.
        params = req.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return _rpc_error(rid, -32602,
                              'invalid params: "params" must be an object')
        tool = params.get("name")
        if not isinstance(tool, str):
            return _rpc_error(rid, -32602,
                              'invalid params: "name" must be a string')
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return _rpc_error(rid, -32602,
                              'invalid params: "arguments" must be an object')
        try:
            text, is_err = registry.call(tool, arguments)
        except BoostError as e:
            text, is_err = error_text(e), True
        except Exception as e:
            # One line too, as error_text keeps a refusal: nothing vouches
            # for what an unexpected error quotes from the row it failed on.
            text, is_err = "Error: %s" % one_line(e), True
        if text is None:
            resp["error"] = {"code": -32602, "message": "unknown tool %r" % tool}
        else:
            # Annotated: the literal alone infers a list-only value type, so
            # adding the `isError` bool below would be a type error.
            result: dict = {"content": [{"type": "text", "text": text}]}
            if is_err:
                result["isError"] = True
            resp["result"] = result
    else:
        resp["error"] = {"code": -32601, "message": "method not found: %s" % method}
    return resp


def _discover(req: dict, rid: object, method: str, *, version: str,
              registry: Registry) -> dict:
    """``server/discover``: what ``initialize`` says, in the modern shape.

    The same capabilities and the same instructions, at the same cost —
    no catalogue, only :func:`server_instructions` — because a client
    probing on stdio reads a slow answer as a legacy server.
    ``serverInfo`` moves into ``_meta``, where :func:`mcpera.stamp` puts it
    on every modern result.
    """
    return {"jsonrpc": "2.0", "id": rid,
            "result": {"supportedVersions": list(mcpera.SUPPORTED_VERSIONS),
                       "capabilities": {"tools": {}},
                       "instructions": server_instructions()}}


#: The methods a modern (2026-07-28) request may name, and who answers each.
#: ``ping`` is gone from the revision but stays answered, as the design
#: chose: a client that sends it is owed an answer, not an error. The tool
#: methods are the legacy ones — a ``tools/call`` holds no session state, so
#: the stateless model changes nothing about it but the envelope, which
#: :func:`_modern_reply` adds. Phase 1 serves no skills and no resources:
#: ``skills/*`` and ``resources/*`` are ``-32601`` until a capability for
#: them is declared.
MODERN_METHODS: dict[str, Callable[..., dict]] = {
    mcpera.DISCOVER: _discover,
    "ping": _legacy_reply,
    "tools/list": _legacy_reply,
    "tools/call": _legacy_reply,
}


def _modern_reply(req: dict, rid: object, method: str, *, version: str,
                  registry: Registry) -> dict:
    """Serve one request statelessly under 2026-07-28.

    The request's own ``_meta`` is checked first (:func:`mcpera.refusal`);
    then :data:`MODERN_METHODS` answers, and every result it produces goes
    through :func:`mcpera.stamp` — the one place ``resultType``, the cache
    hints and the server's identity are added. Errors are not stamped:
    ``resultType`` belongs to results. A method the table does not hold is
    ``-32601``, as in the legacy era; not-found for something a method
    looks up (an unknown tool) is ``-32602`` in both, which is what
    2026-07-28 made every not-found.
    """
    problem = mcpera.refusal(req)
    if problem is not None:
        code, message, data = problem
        resp = _rpc_error(rid, code, message)
        if data is not None:
            resp["error"]["data"] = data
        return resp
    handler = MODERN_METHODS.get(method)
    if handler is None:
        return _rpc_error(rid, -32601, "method not found: %s" % method)
    resp = handler(req, rid, method, version=version, registry=registry)
    if "result" in resp:
        resp["result"] = mcpera.stamp(method, resp["result"], version=version)
    return resp


# The longest client line the server will read, terminating newline included.
# Every message a boost tool can legitimately receive is a short string — a
# search query, a skill name, a host's `initialize` handshake — so 1 MiB is
# ~1000x the largest real request while still being a cap: without one, a
# single `readline()` buys whatever the client is willing to send, and the
# process pays for it before a single guard has run.
MAX_LINE_CHARS = 1 << 20


def read_line(stream, *, limit: int = MAX_LINE_CHARS) -> tuple[str | None, bool]:
    """Read one newline-delimited line, never buffering more than ``limit``.

    Returns ``(line, over_limit)``. ``line`` keeps its terminator and is
    ``None`` when there is nothing more to read — end of input, or a stream
    that stopped being readable. ``over_limit`` is ``True`` for a line longer
    than ``limit``, which is reported rather than returned: the rest of it is
    drained so the *next* read starts on a message boundary instead of
    mid-garbage, and the caller answers once.

    **``ValueError`` is part of the read guard, not an oversight.**
    ``readline`` on a closed stream raises ``ValueError``, not ``OSError`` —
    so a host that went away mid-session escaped the old
    ``except (KeyboardInterrupt, OSError)`` into boost's top-level handler and
    turned "stdin closed" into exit 70 plus a crash report. It also covers
    ``UnicodeDecodeError`` on bytes that are not UTF-8, which ends the session
    cleanly for the same reason rather than resyncing: a text stream's decoder
    state after that failure is not defined.

    **The drain does not catch ``KeyboardInterrupt``**, though the first read
    does. Ctrl-C ends the session on every other read path, and swallowing it
    here would answer ``-32700`` and keep serving — a different meaning for
    the same key depending on how long the client's line happened to be.
    """
    try:
        chunk = stream.readline(limit + 1)
    except (KeyboardInterrupt, OSError, ValueError):
        return None, False
    if not chunk:                      # end of input
        return None, False
    if len(chunk) > limit:
        # A line that ends inside the over-read is already at a boundary; one
        # that does not has more of itself still queued, so drain it.
        while not chunk.endswith("\n"):
            try:
                chunk = stream.readline(limit)
            except (OSError, ValueError):
                break
            if not chunk:              # the line never ends: input did
                break
        return None, True
    return chunk, False


def serve_stdio(registry: Registry, *, version: str,
                stdin=None, stdout=None, protocol: str | None = None) -> int:
    """Newline-delimited JSON-RPC 2.0 MCP server on stdin/stdout.

    ``stdin``/``stdout`` default to the process streams but can be injected
    (e.g. ``io.StringIO``) so the loop is testable end to end.

    ``protocol`` defaults to :func:`mcpera.mode` — ``BOOST_MCP_PROTOCOL``,
    then the ``mcp_protocol`` config key — read once, before the first
    message, so one server speaks one mode for its whole life.

    **Reading a line is its own failure surface**, and it runs before any of
    :func:`handle_request`'s shape guards. Two failures here killed the
    session the same way the shape crashes did — exit 70, a crash report,
    nothing on stdout, and no answer to anything after it:

    * a line nested deeper than the JSON decoder's recursion budget raises
      ``RecursionError``, which ``except json.JSONDecodeError`` does not name.
      Measured with ``boost mcp --stdio``: one 6 MB line of 1,000,000-deep
      object nesting, rc 70, 0 bytes of stdout, and the ``ping`` on the next
      line unanswered.
    * a stdin closed mid-session raises ``ValueError``; see :func:`read_line`.

    The bound and the catch are **both** load-bearing, because the cliff sits
    well inside any bound worth setting: on CPython 3.13.15 the decoder fails
    from depth 9,999 — a 59,995-character line, under 6% of the 1 MiB limit;
    3.14.7, bisected the same way, fails from 116,161. So a bound alone would
    still let a 60 KB line crash the server, and the catch alone would still
    let one line cost unbounded memory. Every one of the three is one
    ``-32700`` and the loop lives.
    """
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    if stdin is None or stdout is None:
        # Python sets a stream to None when its fd was closed at launch
        # (`<&-`, `>&-`): no request can arrive, or no answer can leave.
        return 0
    mode = protocol if protocol is not None else mcpera.mode()

    def send(msg: dict) -> bool:
        try:
            stdout.write(json.dumps(msg) + "\n")
            stdout.flush()
            return True
        except (BrokenPipeError, OSError):
            return False

    def parse_error(detail: str = "") -> dict:
        # id null per JSON-RPC 2.0 §5 — the same convention handle_request
        # uses for a message whose id cannot be read.
        return {"jsonrpc": "2.0", "id": None,
                "error": {"code": -32700,
                          "message": "parse error" + (": %s" % detail if detail else "")}}

    while True:
        line, over_limit = read_line(stdin)
        if over_limit:
            if not send(parse_error(
                    "line exceeds the %d-character limit" % MAX_LINE_CHARS)):
                return 0
            continue
        if line is None:  # EOF, or stdin stopped being readable
            return 0
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            if not send(parse_error()):
                return 0
            continue
        except RecursionError:
            if not send(parse_error("JSON nested too deeply to decode")):
                return 0
            continue
        resp = handle_request(req, version=version, registry=registry,
                              protocol=mode)
        if resp is None:  # notification — nothing to send
            continue
        if not send(resp):
            return 0
