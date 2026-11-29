# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""The one tap boost ships itself, and the rule inside it.

boost's whole product is asking a user to accept standing text written by
strangers, under ``boost install`` and reversible with ``boost uninstall``. Its
OWN standing text has to be the same kind of thing, subject to the same
commands — a privileged block that ``boost list`` cannot see and
``boost uninstall`` cannot remove is exactly the asymmetry a user is entitled
to resent. So ``boost-first`` is not a special case bolted onto the register
path: it is an ordinary rule, in an ordinary tap, that happens to arrive with
the wheel instead of over the network.

**The tap directory is under ``~/.boost/repos/`` and never inside the wheel.**
That is not an implementation detail, it is the whole safety argument. A
``Tap`` whose ``path`` pointed at package data would sit one ``boost untap``
away from :func:`registry.remove`, which ends in ``util.remove_path(tap.path)`` —
deleting part of the user's installed package. Here the worst case is that a
recreatable directory goes away and :func:`ensure_tap` rebuilds it.

The shipped files are therefore *copied out* of the wheel when something is
installed from it, and the copy is what install, the lock file and uninstall
see. Copying out is a write, though: two files under ``~/.boost/repos/`` and a
row in ``config.json``. So a *lookup* never does it. :func:`shipped_entries`
answers :func:`catalog.find` from the wheel itself, and :func:`wheel_source`
tells the read paths (``store.source_file_for``, ``rag.entry_path``) where to
open a file the unregistered tap does not hold. ``boost info``, ``boost cat``,
``boost_read`` and ``boost_info`` read boost's own items and write nothing.
``store.install`` registers the tap, because an install is a write anyway.
"""
from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path, PureWindowsPath

from . import config, paths, registry

#: The tap name. Contains a ``/`` like any other, so ``Tap.safe_name`` maps it
#: to ``boost__builtin`` under ``~/.boost/repos/``.
BUILTIN_TAP = "boost/builtin"

#: A sentinel URL rather than a real one. ``boost update`` must not try to
#: fetch this tap: its source of truth is the installed wheel, so it refreshes
#: when boost itself does. The scheme is deliberately not ``https`` so any code
#: that hands it to git fails loudly instead of reaching the network.
BUILTIN_URL = "builtin:boost"

#: The rule boost authors. One entry today; the list is what makes adding a
#: second a data change rather than a code change.
BUILTIN_RULES = ("boost-first",)

#: The skill boost authors: the same search -> read -> install -> use-now
#: guidance as the rule, as the one item kind every agent reads. A rule is
#: offered only to hosts boost registered and defaults to No; a skill's name
#: and description sit wherever the host lists its skills, and the body loads
#: only when the agent reaches for it. Shipped as ``data/skills/<name>/
#: SKILL.md`` and copied into the tap at ``skills/<name>/SKILL.md``. ``boost
#: update`` refreshes an installed skill when its ``version:`` moves, so the
#: text and the version change together.
BUILTIN_SKILLS = ("boost-find-and-install",)

#: MCP host id -> the boost agent whose rule file that host reads. The two
#: vocabularies genuinely differ (``mcphost.CLAUDE`` is ``"claude"``; the agent
#: is ``"claude-code"``), and the offer is scoped through this so standing text
#: naming ``boost_search`` only reaches an agent boost actually registered a
#: server with. Cursor and Windsurf are absent on purpose: boost registers no
#: MCP server for them, so the rule would advertise tools they do not have.
#:
#: Every host ``boost mcp register`` registers is here. Codex reads
#: ``$CODEX_HOME/AGENTS.md``, which the ``codex`` agent writes
#: (``rules.CONTEXT_FILES``). Antigravity CLI (``agy``) has no rule surface of
#: its own — its agent is ``skills_only`` because its rule format is
#: unverified — and reads the ``~/.gemini/GEMINI.md`` the ``gemini`` agent
#: writes (core/config.py), so it maps there, and ``agy`` with ``gemini``
#: offers that one file once. Both used to be registered and never offered
#: the rule, so an agy-only machine got no offer at all.
AGENT_FOR_HOST = {"claude": "claude-code", "gemini": "gemini",
                  "agy": "gemini", "codex": "codex"}


def rule_offer_agents(hosts) -> list[str]:
    """The agents the boost-first offer would add the rule for, sorted.

    The agents ``hosts`` map to (:data:`AGENT_FOR_HOST`), less the ones an
    installed copy already covers. The offer used to stop at "installed", so
    the rule stayed with whichever hosts were registered first: install it
    for Claude Code, add Gemini CLI, Codex and Antigravity a week later, and
    `boost mcp register` registered all four and offered nothing — GEMINI.md
    and AGENTS.md never existed, and `boost sync` said everything was in
    sync, because the lock's ``only_agents`` said ``["claude-code"]``.

    Covered means the lock's declared scope (:func:`store.effective_scope`).
    An install that declares none reaches every agent already, and a
    ``--local`` copy is a choice about one repository; neither is offered.
    Nor is a pinned or quarantined one: widening reinstalls, and the user
    froze that record.
    """
    from . import lockfile, scopes, store  # store -> catalog -> builtin
    wanted = {AGENT_FOR_HOST[h] for h in hosts if h in AGENT_FOR_HOST}
    rec = lockfile.get_rule(BUILTIN_RULES[0])
    if not rec:
        return sorted(wanted)
    if (rec.get("scope") == scopes.SCOPE_PROJECT or rec.get("pinned")
            or rec.get("quarantined")):
        return []
    covered = store.effective_scope(rec)
    if not covered:
        return []
    return sorted(wanted - set(covered))


def source_dir() -> Path:
    """The shipped rules inside the installed package. **Read-only.**

    Never returned as a ``Tap.path`` and never written to — a wheel is not
    guaranteed writable, and on a system install it is not guaranteed to be
    the user's to modify.
    """
    return Path(__file__).resolve().parent.parent / "data" / "rules"


def skills_source_dir() -> Path:
    """The shipped skills inside the installed package. **Read-only**, as
    :func:`source_dir` is, for the same reasons."""
    return Path(__file__).resolve().parent.parent / "data" / "skills"


def is_builtin(tap_name: str) -> bool:
    """Whether ``tap_name`` is boost's own tap rather than a user's."""
    return tap_name == BUILTIN_TAP


def ships(name: str) -> bool:
    """Whether ``name`` (bare) is an item boost's own tap carries.

    What :func:`catalog.find` asks before it answers a miss from the wheel
    (:func:`shipped_entries`), so ``boost install boost-first`` resolves on a
    machine that never accepted an offer. Only names that are actually in
    this wheel answer True: a rule or skill missing from package data has
    nothing to answer with.
    """
    if name in BUILTIN_RULES:
        return (source_dir() / (name + ".mdc")).is_file()
    if name in BUILTIN_SKILLS:
        return (skills_source_dir() / name / "SKILL.md").is_file()
    return False


def shipped_entries() -> list[dict]:
    """The catalog rows boost's own tap holds, scanned from the wheel.

    **Writes nothing.** :func:`catalog.find` answers a miss on a shipped name
    with these, so a read-only caller (``boost info``, ``boost cat``,
    ``boost_read``, ``boost_info``) can describe and read boost's own items
    without registering the tap. It used to register it: a lookup ran
    :func:`ensure_tap` and a rescan, so the MCP tools whose descriptions say
    they change nothing wrote ``config.json`` and ``~/.boost/repos/``.

    The same scanner, over roots chosen so every row is the row the
    registered tap's scan produces: the rule sits at the tap root and a skill
    under ``skills/<name>/`` (:func:`ensure_tap`'s layout). Scanning ``data/``
    whole would catalog the rule as ``rules/boost-first.mdc``, a different
    row identity from the tap copy, so a lock written from one would not
    match the other. Only shipped names come back, as :func:`ensure_tap`
    copies only those.
    """
    from . import catalog  # catalog imports this module
    rules = {name + ".mdc" for name in BUILTIN_RULES}
    skills = {"skills/" + name for name in BUILTIN_SKILLS}
    found = [e for e in catalog.scan_dir(source_dir(), BUILTIN_TAP, curated=True)
             if e["skill_md"] in rules]
    found += [e for e in catalog.scan_dir(skills_source_dir().parent,
                                          BUILTIN_TAP, curated=True)
              if e["kind"] == catalog.KIND_SKILL and e["rel_dir"] in skills]
    return found


def shipped_path(rel: str) -> Path | None:
    """The wheel's copy of ``rel``, a path inside boost's own tap. Read-only.

    :func:`ensure_tap`'s layout inverted: a file at the tap root is
    ``data/rules/<file>`` and anything under ``skills/`` is
    ``data/skills/<rest>``. None for any other shape, and for a path that is
    absolute or climbs with ``..``, so a catalog row can never point a read
    outside the package. Whether the file exists is the caller's question.

    Split the way Windows splits it, on every platform, because that is
    where a stray spelling bites: ``PurePosixPath`` read
    ``skills\\..\\..\\x`` and ``C:x.mdc`` as one harmless component, and
    joined onto a ``WindowsPath`` the first climbs out of the package and
    the second resets to another drive. A ``:`` anywhere does the same from
    any position, and no shipped name has one.
    """
    win = PureWindowsPath(rel)
    parts = win.parts
    # A drive always brings a root or a colon with it, so these two cover it.
    if (not parts or win.root or ".." in parts
            or any(":" in part for part in parts)):
        return None
    if parts[0] == "skills":
        return skills_source_dir().joinpath(*parts[1:]) if len(parts) > 1 \
            else None
    return source_dir() / parts[0] if len(parts) == 1 else None


def wheel_source(tap: str, rel: str) -> Path | None:
    """Where a READ of ``rel`` in tap ``tap`` goes instead of the tap clone.

    None, meaning read the clone as for any tap, unless ``tap`` is boost's
    own and the registered tap does not hold ``rel``. Then the wheel's copy
    (:func:`shipped_path`): the tap is not registered because nothing was
    installed from it yet, or it was registered by an older wheel that did
    not ship the file. Either way :func:`shipped_entries` described the item
    from the wheel, so its body comes from there too.
    """
    if not is_builtin(tap):
        return None
    if any(t.name == BUILTIN_TAP and (t.path / rel).exists()
           for t in registry.list_taps()):
        return None
    return shipped_path(rel)


def no_history_note(name: str) -> str:
    """What ``boost log`` and ``boost changelog`` say about a shipped item.

    The tap is package data, not a clone: it has no git history, and until
    something is installed from it it is not registered at all. Both
    commands used to go to the registry for it, so one said "no longer
    tapped" and the other failed with "no such tap: boost/builtin".
    """
    return ("no upstream history (%s ships with boost and changes when boost "
            "does)" % name)


def configured_tap_count(keep: Callable[[str], bool] | None = None) -> int:
    """Taps the USER configured — the builtin does not count.

    ``keep`` narrows the count to the taps a ``--tap``/``--owner`` filter
    kept (``catalog.source_filter``), which is what a filtered search read:
    the search reach note says "searched N", and N must be this search's.

    Every surface that asks "has this user configured anything yet" counts
    here and prints the one-command setup path when the answer is zero:
    ``mcp.no_results`` (boost_search), ``mcp.coverage_line`` (boost_list),
    ``commands.configuration._tool_doctor`` (boost_doctor), CLI
    ``boost doctor``, ``boost list``'s empty state and ``catalog.resolve_one``'s
    miss hint. boost's own tap must not answer that question for them: a
    machine holding nothing but ``boost-first`` has an effectively empty
    catalog, and suppressing the setup message there would strand a new user
    with a search that can never match.

    That list is the point of the helper, and it was once aspirational — this
    docstring named ``boost_doctor`` while ``boost_doctor`` counted with
    ``registry.list_taps()``, so one session got ``taps: 1`` and *healthy*
    from one tool and *nothing is tapped yet* from the next. Anything asking
    about the literal clone list — is it cloned, is its cache built, what is
    its commit — still wants :func:`registry.list_taps`.
    """
    return sum(1 for tap in registry.list_taps() if not is_builtin(tap.name)
               and (keep is None or keep(tap.name)))


def ensure_tap() -> registry.Tap:
    """Materialize the shipped rules and skills on disk and register the tap.

    Idempotent. Copies each shipped ``.mdc``, and each shipped skill's
    ``SKILL.md`` under ``skills/``, into ``~/.boost/repos/boost__builtin/`` and
    appends the config row if it is not already there. Safe to call on every
    install: an existing file is overwritten from the wheel, which is what
    makes the rule track boost's own version rather than drifting once written.
    """
    tap = registry.Tap(name=BUILTIN_TAP, url=BUILTIN_URL, curated=True)
    paths.ensure_dirs()
    tap.path.mkdir(parents=True, exist_ok=True)
    src = source_dir()
    for rule in BUILTIN_RULES:
        origin = src / (rule + ".mdc")
        if origin.is_file():
            shutil.copyfile(origin, tap.path / (rule + ".mdc"))
    _copy_skills(tap.path)
    if not any(t.name == BUILTIN_TAP for t in registry.list_taps()):
        config.mutate(_register)    # checked unlocked first: the common case
    return tap


def _copy_skills(tap_dir: Path) -> None:
    """Copy each shipped skill to ``skills/<name>/SKILL.md`` under the tap.

    A wheel without the skill (a package-data regression) copies nothing,
    and :func:`skill_is_available` keeps the offer from being made.
    """
    for skill in BUILTIN_SKILLS:
        origin = skills_source_dir() / skill / "SKILL.md"
        if origin.is_file():
            dest = tap_dir / "skills" / skill
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(origin, dest / "SKILL.md")


def _register(cfg: dict) -> bool:
    """Append the built-in tap's row to a fresh config, unless it is there."""
    rows = cfg.setdefault("taps", [])
    if any(isinstance(row, dict) and row.get("name") == BUILTIN_TAP
           for row in rows):
        return False
    rows.append({"name": BUILTIN_TAP, "url": BUILTIN_URL, "curated": True})
    return True


def rule_is_available() -> bool:
    """Whether the wheel actually carries the rule.

    Package data is a packaging decision that can regress silently — a missing
    ``package-data`` entry makes this a dev-checkout-only feature that is
    simply absent for every pip and pipx user. The offer checks this rather
    than assuming, so a packaging mistake degrades to "no offer" instead of a
    traceback on the one command new users are told to run.
    """
    return (source_dir() / (BUILTIN_RULES[0] + ".mdc")).is_file()


def skill_is_available() -> bool:
    """Whether the wheel carries the skill — :func:`rule_is_available`'s
    guard, for the same packaging reason: no file means no offer."""
    return (skills_source_dir() / BUILTIN_SKILLS[0] / "SKILL.md").is_file()
