# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Configuration: ~/.boost/config.json with deep-merged defaults."""
from __future__ import annotations

import difflib
import json
import sys
from collections.abc import Callable
from copy import deepcopy
from typing import Any, cast

from ..errors import BoostError
from . import jsonstate, output, paths, typedvalue, util

DEFAULTS = {
    "agents": {
        "claude-code": {"dir": "~/.claude/skills", "enabled": True},
        # `workflows: False` — Windsurf reads no `commands/` or `agents/` dir.
        # Its docs (docs.windsurf.com/windsurf/cascade/workflows, redirecting
        # to docs.devin.ai/desktop/cascade/workflows, read 2026-10-22) name
        # `.windsurf/workflows/` (or `.devin/workflows/`) in a workspace and
        # `~/.codeium/windsurf/global_workflows/` for the user, and no
        # subagent directory at all. Those paths are documented, not verified
        # against a real install, so boost writes nowhere rather than into
        # `~/.windsurf/{commands,agents}`, which install reported as written
        # and Windsurf never loaded. Rules and skills are unaffected.
        "windsurf": {"dir": "~/.windsurf/skills", "enabled": True,
                     "workflows": False},
        "cursor": {"dir": "~/.cursor/skills", "enabled": True},
        # Gemini CLI discovers boost's canonical store directly: its user tier
        # reads `~/.gemini/skills` **or the `~/.agents/skills` alias**, and that
        # alias is exactly paths.store_dir(). So skills need no symlink —
        # `links_skills: false` — and linking anyway would put the same skill in
        # two of Gemini's discovery tiers, where the alias out-ranks the dir we
        # linked into: the link could never win, it would only cost the user a
        # "Skill conflict detected" line per skill at every session start.
        #
        # The dir is still configured because it anchors everything that is NOT
        # a store symlink: `~/.gemini` is where rules (GEMINI.md) and workflows
        # (commands/, agents/) materialize. Set links_skills true to restore the
        # symlink if that alias is ever narrowed.
        "gemini": {"dir": "~/.gemini/skills", "enabled": True,
                   "links_skills": False},
        # Antigravity CLI (`agy`) is Gemini CLI's successor and shares its
        # `~/.gemini` tree. Since 1.5.16 (2026-11-24) it also reads the
        # canonical store: the CHANGELOG.md of
        # google-antigravity/antigravity-cli says "Added discovery of
        # user-global skills in `~/.agents/skills` ... with skills in
        # `~/.gemini` taking precedence on name collisions", and 1.6.1
        # (2026-12-18) still lists `~/.gemini/antigravity-cli/skills` as a
        # skill root. So, like gemini, it needs no symlink — `links_skills:
        # false` — and a link there would be the same skill in a second tier.
        # Unlike gemini that costs no warning: the documented answer is
        # precedence, and both entries lead to the same store copy. The links
        # boost made before this are named by `boost doctor` as a note, never
        # an issue, and removed by `boost heal --prune-duplicates`
        # (agents.PRECEDENCE_ONLY). An agy older than 1.5.16 reads only its own
        # dir: set links_skills true to link again.
        #
        # The dir is the CLI-scoped one rather than the shared
        # `~/.gemini/skills`, which is one of *Gemini CLI's* user-tier paths:
        # it is where boost's earlier links live and the tier an older agy
        # reads, and a link in the shared dir would cost Gemini a "Skill
        # conflict detected" line per skill per session.
        # `project_scope: false` — its skills dir is two levels under the
        # dotdir, so the repo-local derivation would make a dotless
        # `<repo>/antigravity-cli/` nothing reads. See agents.project_agents.
        # `skills_only`: its rule and workflow formats are unverified, and a
        # rule reaches it anyway through the `gemini` entry above, which writes
        # the ~/.gemini/GEMINI.md Antigravity reads.
        "antigravity": {"dir": "~/.gemini/antigravity-cli/skills",
                        "enabled": True, "links_skills": False,
                        "project_scope": False, "skills_only": True},
        # Codex CLI (`codex`) — and the ChatGPT desktop app, which is the same
        # target: /Applications/ChatGPT.app carries bundle id `com.openai.codex`,
        # ships its own `codex` binary and launches it with CODEX_HOME.
        #
        # `links_skills: False` for the same reason as gemini, verified against
        # Codex CLI 0.156.1: `codex debug prompt-input` renders the literal
        # <skills_instructions> block with its skill-roots table, and
        # `$HOME/.agents/skills` — exactly paths.store_dir() — is one of the
        # roots. Every skill boost has already installed is visible to Codex
        # with no symlink. Proven $HOME-derived rather than hardcoded by
        # re-running under a sandbox HOME: the root moved with it.
        #
        # Unlike gemini, linking anyway would not cost a conflict line — Codex
        # de-duplicates by *resolved* path, so a link to a store skill collapses
        # into the one real entry. Not linking is still right, and for a better
        # reason: the store root follows HOME while `~/.codex/skills` is only
        # the ${CODEX_HOME:-~/.codex} default, so a user who moves CODEX_HOME
        # keeps their skills either way. See agents.dedupes_by_path for what
        # that dedup means for `boost doctor`.
        #
        # The dir still anchors the non-symlink surfaces: `$CODEX_HOME/AGENTS.md`
        # is where a rule materializes (rules.CONTEXT_FILES), and
        # `<repo>/.codex/skills` is a real Codex repo-scope root, so project
        # scope is left on. Hence the `${CODEX_HOME:-~/.codex}` dir rather than
        # a literal `~/.codex` (paths.expand resolves it at call time): skills
        # reach a relocated Codex regardless, but a rule written to the default
        # path would be a file that CLI never opens, reported as installed.
        #
        # `project_dir` is what makes that safe for *project* scope, and it is
        # the one place a movable dir would otherwise leak. scopes.agent_root
        # derives a repo-local dotdir from `basename(dirname(dir))`, which is
        # `.codex` only while CODEX_HOME is unset. Relocate it and two things
        # go wrong, both measured: the project copy lands in a dotless
        # `<repo>/<basename>/skills`, which is not a repo-scope root Codex
        # reads — those are the literal `<project>/.codex/skills` whatever
        # CODEX_HOME says, and `<project>/.agents/skills`, which Codex walks
        # the same way and lists beside it (measured on Codex 0.179.0 and
        # 0.156.1) — so the install reports success over a skill the CLI never
        # sees; and the *committed* project lock records that
        # repo-relative name, so one developer's environment variable is
        # checked in for everyone who clones. The name is known, so it is
        # declared rather than derived. Antigravity answers the same derivation
        # hazard by leaving project scope off; here the path is known, so it is
        # named.
        #
        # `workflows: False` — Codex 0.156.1 has no user-installable slash
        # command format: there is no `~/.codex/prompts` or `~/.codex/commands`,
        # no prompt/command subcommand, and its own plugin importer *rewrites* a
        # Claude `commands/*.md` into a SKILL.md on disk rather than running it.
        # Writing `~/.codex/commands/<name>.md` would be a file the agent
        # silently never loads. Rules are kept because AGENTS.md is verified.
        "codex": {"dir": "${CODEX_HOME:-~/.codex}/skills", "enabled": True,
                  "links_skills": False, "workflows": False,
                  "dedupes_by_path": True, "project_dir": ".codex"},
    },
    "taps": [],  # [{"name": "owner/repo", "url": "...", "curated": bool}]
    "ai": {
        "enabled": True,
        "model": "claude-haiku-4-5-20251001",        # ranking / quick summaries
        "author_model": "claude-sonnet-5",           # authoring (infer/distill/evolve)
    },
    "serve": {"port": 8787},
    # Off: turning it on sends search text to skills.sh (core/skillssh.py).
    "skills_sh": {"enabled": False},
    "policy_enforce": True,
    # Which MCP protocol eras `boost mcp --stdio` speaks: "legacy" (the
    # `initialize` handshake, as every release before this one) or "dual"
    # (also the stateless 2026-07-28 revision: `server/discover` and
    # per-request `_meta`). Legacy by default because answering
    # `server/discover` moves a probing host onto the modern path for every
    # later message; turning it back off is the rollback. Overridden by
    # BOOST_MCP_PROTOCOL. See core/mcpera.py.
    "mcp_protocol": "legacy",
    # A workflow (a subagent, or a slash command with a description) also gets
    # a copy in the canonical store, ``~/.agents/skills/<name>/SKILL.md``, so
    # agents that read skills and no workflow format can reach it: Codex reads
    # the store directly, and the copy is linked into each linking agent that
    # got no workflow file of its own (windsurf, antigravity, a `skills_only`
    # profile) -- never into one that holds the workflow's file, which would
    # show it the procedure twice. `boost install --as-skill/--no-as-skill`
    # overrides it per install, and that choice sticks; with neither flag an
    # install follows this. See store._skill_copy and store.copy_link_targets.
    "workflows_as_skills": True,
    # No `telemetry` key: it sat here for releases with no reader, so `config
    # set telemetry true` reported success for a feature that does not
    # exist. See RETIRED_KEYS.
    "logging": {
        # Console verbosity for the diagnostic log on stderr. "OFF" keeps
        # stderr clean (the default); set DEBUG/INFO/WARNING/ERROR to always
        # surface the trail. The rotating file always records at DEBUG.
        # Overridden by --verbose/--debug/--quiet and BOOST_LOG_LEVEL.
        # See core/logs.py and docs/DEBUGGING.md.
        "level": "OFF",
        "file": True,  # set false (or BOOST_NO_LOG=1) to disable the log file
        # "text" (default) or "json". json emits one JSON object per line —
        # the same fields, but readable by jq or a log collector without a
        # regex. Overridden by BOOST_LOG_FORMAT.
        "format": "text",
    },
}

# Recommended public registries, added via `boost tap --defaults` and by the
# seed that runs on `boost mcp` (core/bootstrap.py) so one command is the
# whole setup.
#
# The list covers all THREE item kinds on purpose. The five skills-first repos
# measured 302 skills and 41 workflows between them and — the gap this closes
# — zero rules, so the kind whose entire job is steering toward a better path
# and away from an anti-pattern could not be found by a default install at
# all. Adding one canonical rules repo and one commands/agents repo takes the
# default corpus to 946 items (302 skills, 387 workflows, 257 rules) for about
# 14 MB more on disk than the five, measured end-to-end at 14-45s across runs
# (network-bound, hence the range).
DEFAULT_TAPS = [
    {"name": "anthropics/skills", "url": "https://github.com/anthropics/skills",
     "curated": True,
     "focus": "Official Anthropic skills — docs, artifacts, MCP, agent workflows"},
    {"name": "obra/superpowers", "url": "https://github.com/obra/superpowers",
     "curated": True,
     "focus": "Community powerhouse — TDD, debugging, planning, subagents"},
    {"name": "trailofbits/skills", "url": "https://github.com/trailofbits/skills",
     "curated": True,
     "focus": "Security auditing from Trail of Bits — CodeQL, Semgrep, vuln hunting"},
    {"name": "expo/skills", "url": "https://github.com/expo/skills",
     "curated": True,
     "focus": "Official Expo team skills — EAS builds, app stores, deployments"},
    {"name": "K-Dense-AI/scientific-agent-skills",
     "url": "https://github.com/K-Dense-AI/scientific-agent-skills",
     "curated": True,
     "focus": "Scientific computing — research libraries, databases, analysis"},
    {"name": "PatrickJS/awesome-cursorrules",
     "url": "https://github.com/PatrickJS/awesome-cursorrules",
     "curated": True,
     "focus": "Rules — the canonical .cursorrules/.mdc collection: per-stack "
              "conventions and anti-patterns to avoid"},
    {"name": "qdhenry/Claude-Command-Suite",
     "url": "https://github.com/qdhenry/Claude-Command-Suite",
     "curated": True,
     "focus": "Workflows — slash commands and subagents for review, testing, "
              "refactoring and release"},
]


# The one sentence that names where setup lives, and the command it names is
# `quickstart` rather than `tap --defaults` on purpose: the two setup paths are
# not equivalent. `quickstart` pins each registry to the commit its published
# vectors describe and can import those vectors; `tap --defaults` does neither.
# README leads with quickstart while ~15 source sites routed to tap --defaults
# and none of the newcomer-plausible surfaces (search, doctor, taps, browse,
# list) named quickstart at all. Those surfaces now build their hint from
# `setup_hint` below, so the command is spelled in one place.
SETUP_CMD = "boost quickstart"
FIRST_RUN_HINT = ("new here? `%s` taps the starter registries "
                  "and indexes them for search" % SETUP_CMD)


def setup_hint(lead: str = "add the recommended registries with") -> str:
    """The hint for a command that found nothing tapped: names `boost quickstart`.

    ``lead`` is the words before the command, for the one surface whose
    sentence reads differently (doctor's "add the recommended ones with").
    """
    return "%s `%s`" % (lead, SETUP_CMD)


def first_run() -> bool:
    """True when config.json names no registry, so nothing is searchable yet.

    Lives here rather than beside `registry.list_taps` because `boost --help`
    asks it, and help already loads this module for its log level: answering
    through `registry` pulled gitutil, lockfile, policy and subprocess onto the
    help path for a question this file can answer alone.

    A config.json that exists but cannot be used is **not** a first run.
    `get` folds it into DEFAULTS, where the tap list is empty, but the file
    being there means boost was set up here and its clones may still be on
    disk — unknown state, and "new here?" would be a guess dressed as a fact.
    Read through `_read_file`, not `_read_raw`, which would print the
    corrupt-file warning a second time on the same screen.
    """
    data, err = _read_file()
    if err is not None:
        return False
    return not (data or {}).get("taps")


# Path to the bundled curated registry catalog (skills + rules + workflows).
REGISTRY_CATALOG = paths.package_root() / "data" / "registries.json"


#: ``(path, mtime_ns, size) -> rows`` for the last parse of the registry data.
_REGISTRY_MEMO: tuple[tuple[str, int, int], list] | None = None


def load_registry_catalog() -> list:
    """The bundled curated registries, or [] if the data file is missing.

    Memoised on the file's stat stamp, because `catalog._cached_tap` now asks
    for a tap's category on every cache file it parses: 468 parses of a
    541-row file measured 201 ms (13 ms memoised), a cost every `boost search` would pay to
    learn the same answer 468 times. Keyed on the stamp rather than held for
    the process, so a rewritten (or monkeypatched) file is still re-read.
    """
    global _REGISTRY_MEMO
    try:
        st = REGISTRY_CATALOG.stat()
        stamp = (str(REGISTRY_CATALOG), st.st_mtime_ns, st.st_size)
        if _REGISTRY_MEMO is not None and _REGISTRY_MEMO[0] == stamp:
            return list(_REGISTRY_MEMO[1])
        data = json.loads(REGISTRY_CATALOG.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    rows = data.get("registries", []) if isinstance(data, dict) else []
    _REGISTRY_MEMO = (stamp, rows)
    return list(rows)


def catalog_category_miss(category: str,
                          rows: list | None = None) -> str | None:
    """Why ``tap --catalog --category`` selected nothing, when the name is why.

    None when some catalog row carries ``category`` (another filter emptied
    the selection) or there is no catalog to compare against. Otherwise a
    line naming the closest category and every category the catalog has:
    `--category Testing` used to get only "no catalog registries match that
    filter", and no command lists these — `boost browse --categories` lists
    the categories of tapped items, a different set.
    """
    rows = load_registry_catalog() if rows is None else rows
    known = sorted({str(r["category"]) for r in rows if r.get("category")})
    if not known or category in known:
        return None
    line = "no catalog category is named %r — " % category
    close = difflib.get_close_matches(category.lower(), known, n=1)
    if close:
        line += "did you mean %r? The catalog's" % close[0]
    else:
        line += "the catalog's"
    return line + " categories are " + ", ".join(known)


#: ``(rows, by_name, categories)``: the rows :func:`load_registry_catalog`
#: last handed back and the two views derived from them.
_REGISTRY_VIEWS: tuple[list, dict[str, dict], dict[str, str]] | None = None


def _registry_views() -> tuple[dict[str, dict], dict[str, str]]:
    """``(by_name, categories)`` for the current rows, derived once per parse.

    `catalog._cache_record` asks for a tap's category on every cache file it
    parses — 471 times in one search on a real install — and each call
    re-keyed all 686 rows. The views are kept while the loader hands back the
    *same row objects*, which :func:`load_registry_catalog` does exactly as
    long as the file's stat stamp holds; a rewritten file, or a loader
    swapped for other rows, derives them again. Callers get copies.
    """
    global _REGISTRY_VIEWS
    rows = load_registry_catalog()
    memo = _REGISTRY_VIEWS
    if (memo is not None and len(memo[0]) == len(rows)
            and all(a is b for a, b in zip(memo[0], rows, strict=True))):
        return memo[1], memo[2]
    by_name = _rows_by_name(rows)
    categories = {name: row["category"] for name, row in by_name.items()
                  if row.get("category")}
    _REGISTRY_VIEWS = (rows, by_name, categories)
    return by_name, categories


def registry_rows_by_name() -> dict[str, dict]:
    """Each bundled registry row under its name and under every name it had.

    A tap is named from its URL, so a machine that tapped a row before the
    repository was renamed upstream holds it under the row's ``formerly``
    name. Every lookup keyed by the current name alone missed that tap: the
    category of `leogallego/claude-ansible-skills` read as none where it had
    been `infra`. Ask here, by tap name, instead of keying the rows yourself.

    Only a GitHub ``owner/repo`` former name aliases — the name such a tap
    derives — so a local tap, named after its directory, never becomes a
    catalogued row. A former name never shadows another row's current name:
    that row is the repository the name points at now. Malformed rows are
    skipped, so a damaged data file reads as fewer rows, not a crash.
    """
    return dict(_registry_views()[0])


def _rows_by_name(rows: list) -> dict[str, dict]:
    """:func:`registry_rows_by_name` over ``rows``, uncached."""
    out: dict[str, dict] = {}
    moved: list[dict] = []
    for row in rows:
        if isinstance(row, dict) and row.get("name"):
            out[str(row["name"])] = row
            if row.get("formerly"):
                moved.append(row)
    # After every current name is in, so `setdefault` cannot let a former
    # name take one, whichever order the rows come in.
    for row in moved:
        for old in row["formerly"]:
            if str(old).count("/") == 1:
                out.setdefault(str(old), row)
    return out


def registry_categories() -> dict:
    """tap name ('owner/repo') -> curated category, from the bundled registry
    catalog (`data/registries.json`) — the only place a *tap-level* category
    lives. A catalog entry's own stamped category (`catalog._entry_category`)
    falls back to this when the item declares none of its own. A tap held
    under a row's former name has the row's category
    (:func:`registry_rows_by_name`)."""
    return dict(_registry_views()[1])


#: What every surface prints beside a catalogue row whose repository GitHub
#: has archived. One phrase, so `tap --catalog --dry-run`, quickstart, `info`
#: and `discover` cannot word the same fact four ways.
ARCHIVED_NOTE = "archived upstream"


def archived_registries() -> frozenset[str]:
    """Every name of a bundled row whose repository GitHub has archived.

    An archived repository still clones and still ships its items, so the
    catalogue keeps the row; what the user is owed is being told that nothing
    upstream will change it again. Names, not rows, because the callers hold
    a tap name or a GitHub ``owner/repo``, and a tap made under a row's former
    name is that row (:func:`registry_rows_by_name`). Only a literal ``true``
    counts: a row without the key is live, and a damaged value is not a
    verdict about GitHub. Ask once per command and test membership, rather
    than re-keying 587 rows for every line printed.
    """
    return frozenset(name for name, row in registry_rows_by_name().items()
                     if row.get("archived") is True)


def self_installing_command(tap: str, url: str = "") -> str | None:
    """The repo's own install command, when boost must not copy its items.

    Some registries are real catalogues of Markdown and some are programs that
    happen to ship Markdown entry points. For the second kind boost's install —
    copy the item's directory into the canonical store, symlink it out — yields
    a skill that *looks* installed and cannot run, because the step that makes
    it work is the repo's own build, not a fetch. Returns the upstream command
    so the caller can name it instead of pretending; None for every other tap.

    The repo is matched by identity, never by its bare name: ``tap`` equal to
    the row's full ``owner/repo`` (a name only a remote URL derives), or the
    tap's configured ``url`` naming that GitHub repository. Matching the bare
    tail refused every tap whose directory happened to be called ``gstack`` —
    the user's own local repo included — and told them to clone garrytan's.
    A row's former names (:func:`registry_rows_by_name`) are its identity too.
    """
    if not tap:
        return None
    for name, row in registry_rows_by_name().items():
        cmd = row.get("self_installing")
        if not cmd:
            continue
        if tap == name:
            return cmd
        if url:
            from . import registry  # registry imports config
            if registry.same_source(url, "https://github.com/%s" % name):
                return cmd
    return None


def _merge(base: dict, override: dict) -> dict:
    out = deepcopy(base)
    # `or {}`: the only caller feeds this json.loads() of config.json, so a file
    # holding `null` (or `[]`, or any falsy scalar) arrives here as a non-dict —
    # a malformed config must read as "no overrides", never crash the CLI.
    for k, v in (override or {}).items():  # noqa: FURB143
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


# In-process cache of the merged config. get() is on many hot paths
# (ai.enabled, per-skill enabled_agents, log level, policy) and every call
# used to re-read config.json and re-merge/deep-copy DEFAULTS. We cache the
# merged result keyed on the config path + its stat stamp, so any write —
# save(), an external edit, or a HOME/BOOST_HOME switch between tests — is
# picked up automatically without an explicit invalidation call.
_cache: dict | None = None
_cache_key: tuple | None = None


def _stat_stamp(p: Any) -> tuple:
    """Identity of the config file: (path, mtime_ns, size).

    A missing file stamps as (path, None, None); any create/modify/delete
    changes the stamp, which is what invalidates the cache.
    """
    try:
        st = p.stat()
    except OSError:
        return (str(p), None, None)
    return (str(p), st.st_mtime_ns, st.st_size)


def _warn_corrupt(err: str) -> None:
    if isinstance(err, jsonstate.Unreadable):
        # Not corrupt, so no promise to move it aside: a file boost could not
        # read may hold every tap and setting, and `save` refuses over it.
        output.warn(
            "%s — reading as empty for this command; boost will not write "
            "config.json until it can read it: %s"
            % (err, jsonstate.read_remedy(err, paths.tilde)),
            stream=sys.stderr)
        return
    # Every write goes through `save`, so "the next `config set`" undersold
    # it: `boost tap` and `boost quickstart` move the file aside too, and
    # leave a config holding only what they just added.
    output.warn(
        "%s — reading as empty for this command; the file on disk is left "
        "untouched, but the next write (`boost tap`, `boost quickstart`, "
        "`boost config set`) will move it aside to '<name>.corrupt' before "
        "writing a fresh one" % err,
        stream=sys.stderr)


def _read_file() -> tuple[dict | None, str | None]:
    """config.json's own contents, or why boost cannot use them.

    `jsonstate.read_object` plus the one shape rule this file needs: `taps`,
    when present, is a list. `boost tap` appends to it and `list_taps` reads
    anything else as no taps, so `"taps": "x"` crashed the one, emptied the
    other, and — being truthy — told `first_run` the machine was configured,
    while doctor called it "ready to set up". Refusing it here, the one read
    every surface shares, makes it the same broken file as invalid JSON
    everywhere: doctor and heal report it, `get` reads DEFAULTS with one
    warning, `first_run` is False, and the next `save` moves it aside.

    Never prints: `_read` and `_read_raw` warn, `check` and `first_run`
    must not.
    """
    p = paths.config_path()
    data, err = jsonstate.read_object(p)
    if data and not isinstance(data.get("taps", []), list):
        return None, '%s: expected "taps" to be a list, found %s' % (
            p, type(data["taps"]).__name__)
    return data, err


def _shown(value: Any) -> str:
    """``value`` as config.json spells it, and its JSON type."""
    kind = {bool: "a boolean", int: "a number", float: "a number",
            str: "a string", list: "a list", dict: "an object",
            type(None): "null"}.get(type(value), type(value).__name__)
    return "%s (%s)" % (json.dumps(value), kind) if value is not None else "null"


def tap_row_issue(row: Any) -> str | None:
    """Why config.json ``taps`` row ``row`` is skipped, or None when it is used.

    The one test of a usable tap row, shared by the reader (:func:`_sanitize`)
    and the writer (``registry._append_rows``): a writer that counted a row
    the reader skips reported "tapped" over a config still holding only the
    row nothing reads.
    """
    if not isinstance(row, dict):
        return "is %s, not an object" % _shown(row)
    if not isinstance(row.get("name"), str) or not row["name"]:
        return ('has no "name"' if "name" not in row
                else '"name" is %s, not a non-empty string'
                % _shown(row["name"]))
    if "url" in row and not isinstance(row["url"], str):
        return '"url" is %s, not a string' % _shown(row["url"])
    return None


def _sanitize(user: dict) -> tuple[dict, list[str]]:
    """``user`` without the values no reader can use, and why each went.

    The two shapes every surface indexes without asking: a ``taps`` row is an
    object whose ``name`` is a non-empty string and whose ``url``, when
    present, is a string; ``agents`` is an object of objects. A hand-edited
    ``"name": 7`` reached ``registry.safe_name`` and ``"url": null`` the
    ``update`` pool worker, ``"agents": "x"`` reached ``known_agents`` —
    each an AttributeError at exit 70 from taps, search, info, update, doctor
    and install. Here the bad value is left out of the *merged* view only:
    writers go through :func:`mutate`, which reads :func:`_read_raw`, so a
    row skipped here is written back exactly as the user left it rather
    than silently lost on the next ``boost tap``. A `taps` that is not a list
    is :func:`_read_file`'s refusal, not this.
    """
    issues: list[str] = []
    out = user.copy()
    taps = user.get("taps")
    if isinstance(taps, list):
        keep = []
        for i, row in enumerate(taps):
            why = tap_row_issue(row)
            if why is None:
                keep.append(row)
                continue
            issues.append("taps[%d] %s, so boost skips that tap — repair or "
                          "remove the row in %s" % (i, why, paths.tilde(
                              paths.config_path())))
        out["taps"] = keep
    if "agents" in user:
        section = user["agents"]
        if not isinstance(section, dict):
            del out["agents"]
            issues.append("agents is %s, not an object, so boost reads the "
                          "default agents — `boost config unset agents` "
                          "restores them" % _shown(section))
        else:
            specs = {}
            for name, spec in section.items():
                if isinstance(spec, dict):
                    specs[name] = spec
                    continue
                issues.append("agents.%s is %s, not an object, so boost %s — "
                              "`boost config unset agents.%s` removes it"
                              % (name, _shown(spec),
                                 "reads its default" if name in
                                 cast(dict, DEFAULTS["agents"])
                                 else "skips that agent", name))
            out["agents"] = specs
    return out, issues


def shape_issues() -> list[str]:
    """Each config.json value :func:`_sanitize` leaves out, for doctor.

    Never prints, like :func:`check`; the ordinary read warns once instead.
    """
    data = _read_file()[0]
    return _sanitize(data)[1] if data else []


#: Issues :func:`_read` has already warned about in this process. A write
#: changes the stat stamp, so the read after `config set` would otherwise
#: repeat every line it printed before it.
_WARNED_SHAPE: set[str] = set()


def _read() -> dict:
    user, err = _read_file()
    if err:
        _warn_corrupt(err)
    if user is None:
        return deepcopy(DEFAULTS)
    user, issues = _sanitize(user)
    for issue in issues:
        if issue in _WARNED_SHAPE:
            continue
        _WARNED_SHAPE.add(issue)
        output.warn("config.json: %s" % issue, stream=sys.stderr, wrap=True)
    return _merge(DEFAULTS, user)


def _read_raw() -> dict:
    """The on-disk overrides only, with no DEFAULTS merged in.

    A missing or corrupt file reads as no overrides — the same "absent" the
    merged view falls back to, so a caller walking this dict never has to
    special-case the file not existing. Corruption is warned about, not
    silenced: see :func:`_warn_corrupt`.
    """
    data, err = _read_file()
    if err:
        _warn_corrupt(err)
    return data if data is not None else {}


def _cached() -> dict:
    """The merged config, re-read from disk only when the file changes."""
    global _cache, _cache_key
    key = _stat_stamp(paths.config_path())
    cache = _cache
    if cache is None or _cache_key != key:
        cache = _read()
        _cache = cache
        _cache_key = key
    return cache


def check() -> str | None:
    """Why config.json cannot be read, or None when it reads or is absent.

    `load()` degrades a corrupt file to DEFAULTS with one stderr warning, which
    is right for an ordinary command and wrong for `doctor`: with the tap list
    gone, every check passed and the verdict read "ready to set up" on a
    machine with clones on disk, while `heal` found "nothing to heal". This
    reports the raw state instead, as `lockfile.check()` does for the lock.
    """
    return _read_file()[1]


def load() -> dict:
    """Return a deep copy of the merged config, safe for callers to mutate."""
    # A defensive copy so callers can mutate the result (set_value/unset do)
    # without corrupting the shared cache.
    return deepcopy(_cached())


def refuse_unreadable() -> None:
    """Raise while config.json exists but cannot be read at all.

    An unreadable file (mode 000, a directory on the name) reads as DEFAULTS,
    whose tap list is empty — so a write built on that view, `config set` or
    `boost tap` (doctor's own remedy), set the user's whole config aside and
    left one value or one tap in its place. Its bytes may be intact, so the
    fix is the permission, never a fresh file. Callers that clone first
    (`registry.add`) ask before the clone, so a refusal leaves nothing behind.
    """
    err = _read_file()[1]
    if isinstance(err, jsonstate.Unreadable):
        raise BoostError(
            "could not read %s (%s) — boost will not write over a config it "
            "cannot read" % (paths.tilde(err.path), err.reason),
            hint="%s, then re-run" % jsonstate.read_remedy(err, paths.tilde),
            wrap=True)


def save(cfg: dict) -> None:
    """Atomically write `cfg` to `~/.boost/config.json`, creating dirs first.

    A config.json that exists but cannot be used (see `_read_file`) is
    quarantined to `config.json.corrupt` first, so this never overwrites bytes
    the read path already warned about with a fresh file built from an
    in-memory view that silently dropped them — see `jsonstate.quarantine`.
    One that exists but cannot be *read* is not corrupt and is not moved:
    the write is refused (:func:`refuse_unreadable`).

    A directory that refuses the write is a :class:`BoostError` naming it.
    This used ``ensure_dirs``, so a cache dir a read-only ``~/.boost`` would
    not create failed `boost untap` at exit 70 before its config was even
    tried, and the config write itself would have failed the same way.
    """
    refuse_unreadable()
    paths.create_dirs(paths.boost_dirs())
    p = paths.config_path()
    try:
        if _read_file()[1] is not None:
            dest = jsonstate.quarantine(p)
            output.warn("%s was corrupt and has been moved to %s before "
                        "writing the new config" % (p, dest), stream=sys.stderr)
        util.atomic_write_text(
            p, json.dumps(cfg, indent=2, sort_keys=False) + "\n")
    except OSError as e:
        raise paths.save_refused(p, e) from e


def guard_path():
    """The sidecar :func:`mutate` locks: beside config.json, never it."""
    p = paths.config_path()
    return p.with_name(p.name + ".lock")


def mutate(fn: Callable[[dict], bool | None]) -> bool:
    """Apply ``fn`` to a fresh read of config.json and save it, atomically.

    Every `load()` -> change -> `save()` used to run with nothing between
    processes: `boost config set` in two shells reverted each other's values
    behind a check mark, and a `boost tap` overlapping one lost its row while
    the clone stayed on disk — so `untap` then said "no such tap". The read
    happens *inside* an exclusive cross-process lock and bypasses the
    stat-stamp cache, which can miss a rewrite that kept the size and the
    mtime tick.

    ``fn`` sees the on-disk overrides only (:func:`_read_raw`), never the
    DEFAULTS-merged view. Every writer used to get the merged view, so one
    `config set policy_enforce true` — or any `boost tap` — wrote the whole of
    DEFAULTS to disk, and a default a later release changed (a new
    ``ai.model``, an agent's ``links_skills``) never reached that user. A
    file already written that way still reads; it just stops growing.
    ``fn`` returning False skips the write; returns whether it wrote. Not
    re-entrant: ``fn`` must not call another config writer.
    """
    with util.file_lock(guard_path(), what="the config file", strict=False):
        cfg = _read_raw()
        if fn(cfg) is False:
            return False
        save(cfg)
        return True


def get(dotted: str, default=None):
    """Look up a dotted key (`ai.model`) in the merged config.

    
    Returns a deep copy of the value, or `default` if any part is missing.
    """
    node = _cached()
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return deepcopy(node)


def peek(dotted: str, default=None):
    """:func:`get` without the copy: the cached node itself, read-only.

    For a hot reader that only reads the value and keeps none of it.
    ``registry.list_taps`` runs once per ``registry.get``, 59-115 times in
    one `boost health`, and :func:`get` deep-copied every tap row (472 on a
    real install) each time. Anything a caller mutates or holds on to here
    is the cache every later :func:`get` copies from, so a caller that might
    do either uses :func:`get`.
    """
    node = _cached()
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def spec_for(dotted: str) -> str:
    """The value type of a dotted key, derived from :data:`DEFAULTS`.

    A key DEFAULTS does not describe types as :data:`typedvalue.ANY`: `boost
    config set` accepts keys boost has never heard of (integrations write their
    own), and inventing a type for those would refuse values that work today.
    """
    node: Any = DEFAULTS
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return typedvalue.ANY
        node = node[part]
    return typedvalue.spec_for(node)


#: Every per-agent setting `agents.known_agents` reads. DEFAULTS spells out
#: only the ones an agent departs from, so a key absent from one agent's
#: defaults (``links_skills`` on claude-code) is still a real setting there.
AGENT_KEYS = ("dir", "enabled", "links_skills", "project_scope", "skills_only",
              "workflows", "dedupes_by_path", "project_dir")


def _did_you_mean(dotted: str, prefix: list[str], part: str, rest: list[str],
                  known) -> str:
    close = difflib.get_close_matches(part, list(known), n=1)
    msg = "%r is not a key boost reads" % dotted
    if close:
        msg += " — did you mean %r?" % ".".join(prefix + close + rest)
    return msg + " (saved anyway)"


#: Top-level keys boost once listed in DEFAULTS and no longer reads, with why.
#: An old config.json holding one still loads (an unknown key is kept, as for
#: any integration's section); `config set` saves it and says it does nothing.
RETIRED_KEYS: dict[str, str] = {
    "telemetry": "boost collects no telemetry, so nothing reads this key",
}


def unknown_key_warning(dotted: str) -> str | None:
    """Why `config set <dotted>` probably did not do what was meant, or None.

    `set_value` stores keys DEFAULTS does not describe, on purpose:
    integrations write their own top-level sections. But a typo under a
    section boost owns — ``agents.claude-code.enable`` — was stored the same
    way, reported with a check mark, and changed nothing. So this stays
    silent for an invented top-level key and speaks up only below a section
    boost reads, or for a :data:`RETIRED_KEYS` entry. ``agents`` is the one
    open section — a user may add an agent
    — so a name there is a typo only when it is close to a known agent, and a
    new agent is named when it still has no ``dir``, without which boost has
    nowhere to put its skills. Reads the saved config, so call it after the
    write.
    """
    parts = dotted.split(".")
    if parts[0] in RETIRED_KEYS:
        return "%r has no effect — %s (saved anyway)" % (
            dotted, RETIRED_KEYS[parts[0]])
    if parts[0] == "agents" and len(parts) >= 2:
        name, rest = parts[1], parts[2:]
        defaults: dict = cast(dict, DEFAULTS["agents"])
        if name not in defaults:
            spec = (get("agents") or {}).get(name)
            has_dir = isinstance(spec, dict) and bool(spec.get("dir"))
            if not has_dir and difflib.get_close_matches(name, list(defaults),
                                                         n=1):
                return _did_you_mean(dotted, ["agents"], name, rest, defaults)
            if not has_dir:
                return ("agent %r has no dir, so boost will not use it — "
                        "`boost config set agents.%s.dir <path>`"
                        % (name, name))
        if rest and rest[0] not in AGENT_KEYS:
            return _did_you_mean(dotted, parts[:2], rest[0], rest[1:],
                                 AGENT_KEYS)
        return None
    node: Any = DEFAULTS
    for i, part in enumerate(parts):
        if not isinstance(node, dict):
            return None
        if part not in node:
            # i == 0 is an invented top-level section — the lenient path.
            return (None if i == 0 else
                    _did_you_mean(dotted, parts[:i], part, parts[i + 1:], node))
        node = node[part]
    return None


def get_int(dotted: str, default: int) -> int:
    """Read a config key as an int, or raise :class:`typedvalue.ValueTypeError`.

    The consumers of a numeric setting used to call `int()` on whatever was
    stored, so a hand-edited `serve.port: "abc"` crashed `boost serve --help`
    with a traceback and exit 70 — before argparse had even run. Callers catch
    this and frame it instead.
    """
    value = get(dotted, default)
    if value is None:
        return default
    return typedvalue.adapt(dotted, value, typedvalue.INT)


MANAGED_KEYS = ("taps",)
"""Top-level keys only their own commands may write.

`taps` is the tap registry: `registry.add`/`remove` keep it a list of
``{name, url, curated, ...}`` records. `config set taps foo` replaced every
record with a value `_read_file` then refused as a corrupt file, so `boost
taps` said none were configured and `boost clean` offered to delete their
catalog caches — all behind a check mark. `config unset taps` drops them all
just as silently.
"""


def _refuse_managed(dotted: str, verb: str) -> None:
    head = dotted.split(".", 1)[0]
    if head in MANAGED_KEYS:
        raise BoostError(
            "config key %r is managed by `boost tap` — `config %s` would "
            "rewrite the tap registry" % (dotted, verb),
            hint="add or remove registries with `boost tap <spec>` / "
                 "`boost untap <name>`")


def _choices(dotted: str) -> tuple[str, ...] | None:
    """The fixed set a key's value must come from, or None for any value.

    Compared case-insensitively and stored in the spelling listed. A string
    key otherwise takes any text, so `logging.level verbose` was saved behind
    a check mark and then silently read as OFF. Imported lazily from
    :mod:`logs` and :mod:`mcpera`, which own the vocabularies their readers
    accept.
    """
    from . import logs, mcpera
    return {"logging.level": logs.LEVEL_CHOICES,
            "logging.format": logs.FORMAT_CHOICES,
            mcpera.CONFIG_KEY: mcpera.MODES}.get(dotted)


#: Inclusive bounds for numeric keys. `serve.port 99999` used to be saved and
#: then refused by `boost serve`, which blamed a `--port` never passed.
RANGES: dict[str, tuple[int, int]] = {"serve.port": (0, 65535)}


def placeholder(dotted: str) -> str:
    """The ``<...>`` a hint shows for a key's value: its choices, range or type."""
    # Lazy: rules imports this module. Typed "any" by DEFAULTS, but
    # `check_value` takes only an absolute path there.
    from . import rules
    if dotted == rules.CLAUDE_CONFIG_KEY:
        return "absolute dir"
    choices = _choices(dotted)
    if choices:
        return "|".join(choices)
    if dotted in RANGES:
        return "%d-%d" % RANGES[dotted]
    return spec_for(dotted)


def check_value(dotted: str, value: Any, raw: Any = None) -> Any:
    """``value`` if the key's :func:`_choices` / :data:`RANGES` allow it.

    Returns the canonical spelling of a choice. Raises
    :class:`typedvalue.ValueTypeError` naming what is allowed; ``raw`` is
    what the user typed (or what was stored), for the error, defaulting to
    ``value``. Used by `set_value` and by readers of a stored value. An
    ``agents.<name>.dir`` must not be relative (:func:`agents.check_dir`),
    and neither may ``claude_config_dir`` (:func:`rules.claude_config_dir`),
    which every reader would ignore as Claude Code refuses it.
    """
    shown = value if raw is None else raw
    # Lazy: rules imports this module.
    from . import rules
    # The test lives in `rules`: written inline, its isinstance narrowed
    # ``value`` to ``Any | str`` for the range check below (pyright).
    if dotted == rules.CLAUDE_CONFIG_KEY and not rules.absolute_dir(value):
        raise typedvalue.ValueTypeError(
            dotted, shown, spec_for(dotted),
            expected="an absolute path, as Claude Code reads %s"
            % rules.CLAUDE_CONFIG_ENV)
    parts = dotted.split(".")
    if len(parts) == 3 and parts[0] == "agents" and parts[2] == "dir":
        # Lazy: agents imports this module.
        from . import agents
        why = agents.check_dir(value)
        if why:
            raise typedvalue.ValueTypeError(dotted, shown, spec_for(dotted),
                                            expected=why)
    choices = _choices(dotted)
    if choices is not None:
        for choice in choices:
            if isinstance(value, str) and value.strip().lower() == choice.lower():
                return choice
        raise typedvalue.ValueTypeError(
            dotted, shown, spec_for(dotted),
            expected="one of %s" % ", ".join(choices))
    bounds = RANGES.get(dotted)
    if bounds is not None and not bounds[0] <= value <= bounds[1]:
        raise typedvalue.ValueTypeError(
            dotted, shown, spec_for(dotted),
            expected="a whole number from %d to %d" % bounds)
    return value


def _check_section(dotted: str, value: dict) -> dict:
    """``value`` with every leaf read and checked as if set by its dotted key.

    `config set ai '{"enabled": "off"}'` used to store the string ``"off"``,
    which :func:`ai.enabled` reads as truthy, so AI stayed on behind a check
    mark; `logging {"level": "verbose"}` and `serve {"port": 99999}` were
    stored too, while their dotted forms are refused. Each leaf goes through
    :func:`typedvalue.adapt` at its own spec and then :func:`check_value`, so
    a section and its dotted keys accept exactly the same values, stored in
    the same canonical form. Nested dicts are walked whatever their spec:
    ``agents.<new>.dir`` is described by no default but still checked.
    Raises :class:`typedvalue.ValueTypeError` keyed by the offending leaf.
    """
    checked: dict = {}
    for key, leaf in value.items():
        sub = "%s.%s" % (dotted, key)
        # adapt first: a section given as a JSON *string* is parsed here,
        # and its leaves must be walked like any other dict's.
        adapted = typedvalue.adapt(sub, leaf, spec_for(sub))
        checked[key] = (_check_section(sub, adapted)
                        if isinstance(adapted, dict)
                        else check_value(sub, adapted, leaf))
    return checked


def set_value(dotted: str, raw: str) -> None:
    """Set a dotted key, reading the value at the type :data:`DEFAULTS` declares.

    Raises :class:`typedvalue.ValueTypeError` when the text cannot be read at
    that type. Keys with no default keep the old lenient behaviour: JSON when
    it parses, the string otherwise. A :data:`MANAGED_KEYS` path is a
    :class:`BoostError`, before anything is written. A key with
    :func:`_choices` or :data:`RANGES` is checked against them too, and so
    is every leaf of a JSON object (:func:`_check_section`).

    Writes the one key into the on-disk overrides (see :func:`mutate`). A
    parent that holds a plain value is a :class:`TypeError` whether that
    value is on disk or only a default: ``serve.port.x`` must not turn the
    defaulted port into a section.
    """
    _refuse_managed(dotted, "set")
    value = check_value(dotted,
                        typedvalue.coerce(dotted, raw, spec_for(dotted)), raw)
    if isinstance(value, dict):
        value = _check_section(dotted, value)
    parts = dotted.split(".")
    missing = object()
    for i in range(1, len(parts)):
        parent = get(".".join(parts[:i]), missing)
        if parent is not missing and not isinstance(parent, dict):
            raise TypeError("config key %r is not a section" % parts[i - 1])

    def put(cfg: dict) -> None:
        node: Any = cfg
        for part in parts[:-1]:
            node = node.setdefault(part, {})
            if not isinstance(node, dict):
                raise TypeError("config key %r is not a section" % part)
        node[parts[-1]] = value
    mutate(put)


def unset(dotted: str) -> bool:
    """Delete a dotted key and save; True if removed, False (no write) if absent.

    Walks the raw on-disk overrides, not the DEFAULTS-merged view `load()`
    returns. A key that is only present via DEFAULTS has nothing on disk to
    remove — walking the merged view instead made every defaulted key
    `in node` forever, so a repeat `unset` (or a first one on a pristine
    machine with no config.json at all) reported success and wrote the whole
    of DEFAULTS to disk, freezing them against future default changes.
    A :data:`MANAGED_KEYS` path is a :class:`BoostError`, before any read.
    """
    _refuse_managed(dotted, "unset")
    parts = dotted.split(".")

    def drop(cfg: dict) -> bool:
        node: Any = cfg
        for part in parts[:-1]:
            node = node.get(part)
            if not isinstance(node, dict):
                return False
        if parts[-1] not in node:
            return False
        del node[parts[-1]]
        return True
    return mutate(drop)
