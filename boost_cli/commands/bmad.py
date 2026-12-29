# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""boost bmad — the BMAD Method as a one-command, global autopilot.

There are two surfaces here, and the split is the whole design.

**The autopilot** is `boost bmad on`. One command, global by default, no Node
and no network: it writes the seven BMAD persona subagents into
`~/.claude/agents/`, and installs two hooks — a `SessionStart` briefing and a
`UserPromptSubmit` router. After that, every substantive prompt arrives already
carrying the persona that should lead it, the support personas to spawn
alongside, the BMAD skill for that track, and a definition of done read off the
repo in front of it (its test dir, its docs, its roadmap items, its gate
command). Trivial asks get no banner. All
of the thinking lives in :mod:`boost_cli.core.bmad`; this module is glue.

    boost bmad on                          # <- the one command. global.
    boost bmad off                         # remove hooks + boost-written personas
    boost bmad personas                    # the roster + whether installed, both scopes
    boost bmad route [PROMPT] [--plain]    # hook target; pipeable for debugging
    boost bmad on --host claude            # hooks for one host, not every one in use

**The full method** is `boost bmad install`, unchanged: it delegates to the
canonical `npx bmad-method install` (Node.js 20.12+) for the `bmad-*` workflow
skills and the per-project `_bmad/` runtime they read on activation.

    boost bmad install --scope project     # skills + _bmad/ runtime in this repo
    boost bmad install --scope global      # skills into ~/.claude/skills
    boost bmad init                        # add _bmad/ runtime to the current repo
    boost bmad startup on|off|status       # just the SessionStart briefing
    boost bmad disable / enable            # quarantine / restore skills (recoverable)
    boost bmad uninstall                   # delete skills (quarantined too) + _bmad/
    boost bmad doctor                      # what's installed where

The two compose: the autopilot routes at `bmad-build` and friends whether or
not they are installed, and says so — with the skills present you get BMAD's
full workflow, without them you get the persona's own playbook. Global installs
stage the installer in a temp dir and copy only the `bmad-*` skills into
~/.claude/skills, so $HOME never gets a stray `_bmad/`; the runtime is
per-project by design.

The **hooks fan out; the personas do not**, and the split is not arbitrary.

A subagent definition is a Claude Code contract, and BMAD's own installer takes
`--tools claude-code`, so personas stay in `~/.claude/agents/`. Copying them
into Gemini's `agents/` slot would also ship files its schema rejects — that
slot validates, and a Claude-dialect persona fails it.

The hooks are a different case, and an earlier version of this docstring got it
wrong by lumping them together: it claimed `SessionStart` and
`UserPromptSubmit` had "no equivalent in the other three agents", which stopped
being true when `core/hookhost.py` learned Gemini's vocabulary. They map to
`SessionStart` and `BeforeAgent`, so `bmad on` now installs them on every host
with evidence of use, translating the event names and the timeout units on the
way. Matchers are *not* translated — `hookhost` passes them through
host-native — so Claude's `startup|resume|clear` source matcher is applied only
on Claude.

What that buys on a second host is prompt shaping, not full parity. Gemini's
hooks pass `--host gemini`, so `route` and `orient` answer in the JSON Gemini
adds to the model's context and name the personas as roles rather than
subagents; `--host` on `on`/`startup` picks the hosts explicitly.
"""
from __future__ import annotations

import getpass
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from contextlib import suppress
from pathlib import Path

from .. import cliparse
from ..core import bmad as core
from ..core import claude_settings as cs
from ..core import hookhost, journal, jsonstate, paths, scopes, util
from ..core import output as out
from ..errors import BoostError

DEFAULT_MODULES = "bmm"
HOOK_NAME = "bmad"
HOOK_MATCHER = "startup|resume|clear|compact"
ROUTE_HOOK_NAME = "bmad-route"

_ACTIONS = ("on", "off", "route", "personas", "install", "init", "startup",
            "orient", "uninstall", "disable", "enable", "doctor", "status")


def cmd_bmad(argv) -> int:
    p = cliparse.parser(
        prog="boost bmad",
        description="BMAD Method autopilot: personas, prompt routing, workflows")
    # metavar="ACTION": the auto-generated {on,off,...,status} metavar (13
    # entries) is one unbreakable token and overflowed the usage line up to
    # 100 columns wide. The full list still shows in `help=` below.
    p.add_argument("action", choices=_ACTIONS, metavar="ACTION",
                   help=" | ".join(_ACTIONS))
    p.add_argument("value", nargs="?",
                   help="startup: on | off | status · route: the prompt to classify")
    p.add_argument("-s", "--scope", choices=("project", "global"), default=None,
                   help="target scope (on/off default: global; personas and "
                        "status: both; others: project)")
    p.add_argument("--modules", type=util.nonempty_str, default=DEFAULT_MODULES,
                   help="BMAD modules to install (default: %s)" % DEFAULT_MODULES)
    p.add_argument("-y", "--yes", action="store_true",
                   help="skip confirmation prompts")
    p.add_argument("--startup", action="store_true",
                   help="enable the startup toggle right after install")
    p.add_argument("--plain", action="store_true",
                   help="route: print the banner as text, not as hook JSON")
    p.add_argument("--force", action="store_true",
                   help="reach hosts whose settings file lies outside this "
                        "$HOME (a relocated $CODEX_HOME), which on/off/"
                        "startup/uninstall/disable otherwise skip")
    p.add_argument("--host", metavar="H", default=None,
                   choices=(*hookhost.hosts(), "auto"),
                   help="on/startup: hosts to hook (%s; default auto: "
                        "claude + any in use) · route/orient: output format"
                        % " | ".join(hookhost.hosts()))
    args = p.parse_args(argv)

    if args.action == "on":
        return _autopilot_on(args.scope, args.host, args.force)
    if args.action == "off":
        return _autopilot_off(args.scope, args.force)
    if args.action == "route":
        return _route(args.value, args.plain, args.scope, _one_host(args.host))
    if args.action == "personas":
        return _personas(args.scope)
    if args.action == "install":
        return _install(args.scope, args.modules, args.startup)
    if args.action == "init":
        return _init(args.modules, args.startup)
    if args.action == "startup":
        return _startup(args.value or "status", args.scope, args.host,
                        args.force)
    if args.action == "orient":
        return _orient(args.scope, _one_host(args.host))
    if args.action == "uninstall":
        return _uninstall(args.scope, args.yes, args.force)
    if args.action == "disable":
        return _disable(args.scope, args.force)
    if args.action == "enable":
        return _enable(args.scope)
    return _doctor()  # doctor | status


# ------------------------------------------------------------------- autopilot

def _on_off(value) -> str:
    """Render any truthy/falsy value as ``"on"``/``"off"``.

    `doctor` used to format some booleans as ``on``/``off`` and others as
    Python's ``True``/``False`` in the same block of output — "installed=False"
    printed right beside "autopilot=off". One helper keeps every boolean field
    in one vocabulary.
    """
    return "on" if value else "off"


def _project_root() -> Path:
    """The directory project-scope personas, hooks and state all belong to.

    The same root ``cs.settings_path("project")`` writes hooks under: the
    enclosing repo when there is one. Personas and state used to follow the
    raw cwd while hooks followed the repo root, so ``bmad on --scope project``
    from ``src/deep`` split one install across two directories and ``doctor``
    at the root and in the subdirectory disagreed about it. The cwd fallback
    only answers in ``$HOME``, where a project write refuses anyway.

    BMAD's skills and ``_bmad/`` are not routed here: ``npx bmad-method
    install`` lays them out under the cwd it is given, and ``_skills_dir``
    has to look where the installer put them.
    """
    return cs.project_base() or Path.cwd()


def _repo_of(root: Path) -> Path:
    """The project a hook's reported cwd is in: what `_project_root` is for ours.

    Not ``cs.project_base(root)``: an explicit directory comes back from that
    one unchanged, so ``src/deep`` would answer for itself.
    """
    return scopes.project_root(root) or root


def _agents_dir(scope) -> Path:
    """Where Claude Code reads subagent definitions for a scope."""
    base = paths.home() if scope == "global" else _project_root()
    return base / ".claude" / "agents"


def _never_fails(command: str) -> str:
    """Make a hook command structurally incapable of reporting failure.

    `_route` is careful to always exit 0 — but argparse never gets that far. The
    hook is installed against :func:`paths.launcher`, i.e. whatever `boost` is on
    PATH, which is not necessarily the build that wrote the hook: a stale pipx
    install, or a later downgrade, reaches `bmad route`, does not recognise the
    action, and exits **2**. On UserPromptSubmit exit 2 does not merely log — it
    blocks the prompt and erases it from the transcript, so every message the
    user typed would vanish until they found the hook.

    `|| true` closes that at the shell, outside any version of boost. The
    `# boost:<name>` ownership marker `claude_settings` appends still parses as a
    trailing comment.
    """
    return command + " || true"


def _one_host(host) -> str:
    """The host a hook runs under. Hooks written before `--host` are Claude's."""
    return hookhost.CLAUDE if host in (None, "auto") else host


def _hook_hosts(scope: str, requested=None, force: bool = False) -> list[str]:
    """Hosts to write hooks into: Claude always, others on evidence of use.

    Claude is unconditional. It is boost's primary host and the behaviour every
    release before this one had, and the check cannot be `shutil.which` the way
    `boost mcp register`'s is: that command *shells out* to `claude mcp add` and
    genuinely cannot work without the binary, while this one only writes a
    settings.json. A user running inside Claude Code whose launcher is not on
    boost's PATH would otherwise silently get no hooks at all.

    A second host earns its hooks by evidence that it is actually in use —
    its CLI on PATH, or its dotdir already present. Writing into
    `~/.gemini/settings.json` for someone who has never run Gemini is litter in
    a file boost does not own. A host that appears later is picked up by the
    next `boost bmad on`, which is idempotent.

    ``requested`` (`--host`) overrides the rule: naming one host writes that
    host only, so Claude-only no longer means hand-editing Gemini's settings
    after every `on`. It does **not** override the escape guard — naming a
    host whose file lies outside this `$HOME` raises here, before the caller
    has written anything, rather than from `add_hook` half a command later.
    `--force` is what gets past it, on either path.

    Resolved once per command and passed around, not recomputed per hook:
    `on` installs two hooks, and a host list that decided itself twice said
    "skipping Codex CLI" twice for one decision.
    """
    # A path computation that refuses project scope with no project, asked
    # for Claude because every branch below writes somewhere: the other hosts
    # are only probed when they are candidates, and an explicit `--host`
    # never probed at all, so `on --scope project` from $HOME wrote personas
    # into ~/.claude/agents before `add_hook` refused.
    cs.settings_path(scope, host=hookhost.CLAUDE)
    if requested not in (None, "auto"):
        cs.refuse_escape(scope, str(requested), force=force)
        return [str(requested)]
    chosen = [hookhost.CLAUDE]
    for host in hookhost.hosts():
        if host == hookhost.CLAUDE:
            continue
        dotdir = cs.settings_path(scope, host=host).parent
        if not (shutil.which(hookhost.cli(host)) or dotdir.is_dir()):
            continue
        # After the evidence check: warning about a host that was never a
        # candidate is noise, and it is the only thing this warning is for.
        if _skip_escaping(scope, host, force):
            continue
        chosen.append(host)
    return chosen


def _skip_escaping(scope: str, host: str, force: bool = False) -> bool:
    """True — and says so — when `host`'s file lies outside this `$HOME`.

    `bmad on`/`off` sweep every host they find, so one host boost must not
    write is a reason to leave that host alone, not to abort the sweep: an
    unguarded `add_hook` raises and Claude's hook never gets installed either.

    The deliberate case is `--force`, on `bmad` itself and not only on `boost
    hooks`. Without it here, `bmad doctor` could report a hook in a relocated
    `$CODEX_HOME` — it reads what will actually run — that `bmad off` then
    refused to remove, with nothing in the command able to reconcile the two.
    """
    if force:
        return False
    target = cs.escaping_path(scope, host)
    if target is None:
        return False
    out.warn("skipping %s — %s is outside this $HOME"
             % (hookhost.label(host), target), wrap=True)
    return True


#: (Claude event, hook name, matcher). The matcher is Claude's own
#: `SessionStart` source vocabulary, and `hookhost` deliberately does not
#: translate matchers — they pass through host-native — so it is applied only
#: on the host it was written for. Omitting it elsewhere means "every start",
#: which is what a session briefing wants anyway.
_ORIENT_HOOK = ("SessionStart", HOOK_NAME, HOOK_MATCHER)
_ROUTE_HOOK = ("UserPromptSubmit", ROUTE_HOOK_NAME, None)


#: `_refuse_left`'s verb for every command that takes hooks out.
_REMOVING = "remove BMAD's hooks from"


def _host_command(host: str, command: str) -> str:
    """``command`` as ``host``'s hook runs it, made incapable of failing.

    Claude's bytes are what every earlier release wrote. Another host's hook
    names its host, so `route`/`orient` answer in the format that host reads,
    and drops stderr: Gemini shows stderr to the user when stdout is empty, so
    a launcher too old to know the action printed its usage error into the
    session despite `|| true`.
    """
    if host == hookhost.CLAUDE:
        return _never_fails(command)
    return _never_fails("%s --host %s 2>/dev/null" % (command, host))


def _add_hooks_everywhere(scope: str, hooks: list[tuple[tuple, str]],
                          hosts: list[str], requested=None,
                          force: bool = False) -> tuple[list[str], list[str]]:
    """Install ``(spec, command)`` hooks on `hosts`: ``(written, left)``.

    Takes the list rather than resolving it, because resolving it is where
    the escape guard and its warning live.

    A settings file boost will not rewrite (it has comments, it is read-only)
    costs that host its hooks and nothing else: it is warned about once and
    returned in ``left``. Claude's refusal is raised instead, as is that of
    the host ``--host`` named, since there the command has nothing to go on
    with. Either is first in the list, so nothing has been written yet.
    """
    written, left = [], []
    for host in hosts:
        native = []
        for (event, name, matcher), command in hooks:
            target = hookhost.translate(host, event)
            if target is None:
                # Refused out loud rather than dropped: a hook the user asked
                # for and silently never got is worse than one that cannot
                # exist.
                out.warn("%s has no counterpart for %s — skipped"
                         % (hookhost.label(host), event))
                continue
            native.append(cs.Hook(
                target, name, _host_command(host, command),
                matcher if host == hookhost.CLAUDE else None))
        if not native:
            continue
        try:
            cs.add_hooks(scope, native, host=host, force=force)
        except (BoostError, OSError) as e:
            refusal = _as_refusal(scope, host, e)
            if host in (hookhost.CLAUDE, requested):
                raise refusal from None
            _warn_left(host, refusal)
            left.append(host)
            continue
        written.append(host)
    return written, left


def _remove_hook_everywhere(scope: str, *specs: tuple,
                            force: bool = False) -> tuple[int, list[str]]:
    """Remove hooks from every host, installed or not: ``(removed, left)``.

    Unlike install this does not filter on `shutil.which`: someone who removed
    an agent CLI still wants boost's hooks gone from its settings.json, and
    `remove_hook` against a file that was never written is a no-op — which is
    exactly why the count matters: a caller that hardcodes "both hooks" in its
    report is claiming work that a second, no-op `off` never did.

    ``left`` is every host whose file refused the change, Claude included.
    Each is warned about once and the sweep goes on; the caller finishes its
    own work and then ends in :func:`_refuse_left`.
    """
    removed = 0
    left = []
    for host in hookhost.hosts():
        if _skip_escaping(scope, host, force):
            continue
        try:
            for event, name, _matcher in specs:
                target = hookhost.translate(host, event)
                if target is not None:
                    removed += cs.remove_hook(scope, target, name, host=host,
                                              force=force)
        except (BoostError, OSError) as e:
            _warn_left(host, _as_refusal(scope, host, e))
            left.append(host)
    return removed, left


def _as_refusal(scope: str, host: str, e: BoostError | OSError) -> BoostError:
    """``e``, or the refusal it amounts to for a file boost could not open.

    A host directory only root may read (one `sudo gemini` leaves it) fails
    the *read* with a bare OSError, before `cs.save` can name file and fix.
    """
    if isinstance(e, BoostError):
        return e
    return paths.save_refused(cs.settings_path(scope, host=host), e)


def _warn_left(host: str, e: BoostError) -> None:
    """Say why ``host``'s settings file was not changed, and the remedy."""
    out.warn("could not update %s — %s" % (hookhost.label(host), e.message),
             wrap=True)
    if e.hint:
        out.dim("    hint: %s" % e.hint, wrap=True)


def _refuse_left(left: list[str], doing: str, action: str, scope: str,
                 force: bool) -> None:
    """End the command in an error when any host in ``left`` was missed.

    Last, once everything else is done and recorded: exit 1 has to say the
    job is unfinished without being the reason it is.
    """
    if left:
        raise BoostError(
            "could not %s %s"
            % (doing, ", ".join(hookhost.label(h) for h in left)),
            hint="fix what is named above, then run `boost bmad %s --scope %s%s` "
                 "again" % (action, scope, " --force" if force else ""))


def _autopilot_on(scope, requested_host=None, force: bool = False) -> int:
    """The one command. Personas + orientation + router, in one idempotent pass.

    Global by default: the point of the autopilot is that a task arriving in
    *any* repo already knows which persona owns it, and per-project setup would
    make that a per-repo chore.

    The host list is resolved and the hooks written **before** the personas.
    Those are the steps that can refuse — a `--host` whose settings file lies
    outside this `$HOME`, or one boost cannot rewrite — and refusing after
    `write_personas` left persona files on disk that `_set_scope_state` never
    got to record. Until that state is recorded the hooks print nothing.
    """
    scope = scope or "global"
    chosen = _hook_hosts(scope, requested_host, force)
    agents = _agents_dir(scope)
    # Asked before writing: whether this run *creates* the directory decides
    # what running sessions can see (see the restart line below).
    fresh = not agents.is_dir()
    launcher = shlex.quote(str(paths.launcher()))
    hosts, left = _add_hooks_everywhere(
        scope,
        [(_ORIENT_HOOK, "%s bmad orient --scope %s" % (launcher, scope)),
         (_ROUTE_HOOK, "%s bmad route --scope %s" % (launcher, scope))],
        chosen, requested_host, force)
    _written, skipped = core.write_personas(agents)
    # A skipped (edited) persona file is still on disk and Claude Code still
    # loads it — only the ones neither written nor present at all are truly
    # "not installed", so the reported count is managed + edited, not just
    # what this run happened to (re)write.
    present = len(core.present_personas(agents))

    _set_scope_state(scope, autopilot=True, startup=True, personas=present,
                     enabled_at=util.now_iso())
    journal.log("bmad-autopilot", "on", scope=scope, personas=present)

    out.ok("BMAD autopilot ON (%s) — %d persona subagent(s) + prompt router"
           % (scope, present))
    if skipped:
        out.warn("kept your edits to %d persona(s): %s"
                 % (len(skipped), ", ".join(skipped)))
        out.dim("  delete the file to let `boost bmad on` restore the stock version", wrap=True)
    out.dim("  personas → %s" % paths.tilde(agents))
    for host in hosts:
        out.dim("  hooks    → %s (%s + %s)"
                % (paths.tilde(cs.settings_path(scope, host=host)),
                   hookhost.translate(host, "SessionStart"),
                   hookhost.translate(host, "UserPromptSubmit")))
    out.dim("  every substantive prompt now names its lead persona and its "
            "definition of done; trivial asks are left alone", wrap=True)
    # Hook edits reach open sessions through the settings watcher, but Claude
    # Code only watches an agents dir that existed when the session started. So
    # a run that creates the dir starts banners before their personas can load;
    # one that finds it already there is picked up live and needs no restart.
    if fresh:
        out.info("routing banners can start in open sessions now; restart "
                 "them to use the new subagents")
    out.dim("  full BMAD workflow skills (needs Node): boost bmad install")
    _refuse_left(left, "write BMAD's hooks for", "on", scope, force)
    return 0


def _autopilot_off(scope, force: bool = False) -> int:
    scope = scope or "global"
    hooks_removed, left = _remove_hook_everywhere(
        scope, _ORIENT_HOOK, _ROUTE_HOOK, force=force)
    removed = core.remove_personas(_agents_dir(scope))
    _set_scope_state(scope, autopilot=False, startup=False, personas=0)
    journal.log("bmad-autopilot", "off", scope=scope, personas=len(removed))
    out.ok("BMAD autopilot OFF (%s) — removed %d persona(s) and %d hook(s)"
           % (scope, len(removed), hooks_removed))
    out.dim("  hand-edited personas were left in place", wrap=True)
    _refuse_left(left, _REMOVING, "off", scope, force)
    return 0


def _read_hook_stdin() -> dict:
    """Claude Code's UserPromptSubmit payload, or {} for anything unreadable.

    One reader for every host, because the payload keys are the same on all
    three. Measured for Codex, not assumed: its
    ``user-prompt-submit.command.input`` schema requires ``prompt``,
    ``session_id``, ``cwd`` and ``hook_event_name`` under exactly Claude's
    snake_case spellings (plus ``model``/``permission_mode``/``turn_id`` of
    its own). A different spelling would have reached ``_route`` as an empty
    prompt, classified TRIVIAL, and printed nothing — silently, because
    ``_host_command`` ends the hook in ``2>/dev/null || true``.

    Accepts plain text too, so `echo "add tests for the scanner" | boost bmad
    route` works for a human debugging the routing table. (Give it a real
    prompt: anything under `core.MIN_WORDS` words classifies as trivial and
    prints nothing, which reads like a broken install.)
    """
    try:
        if out.stdin_is_tty() or sys.stdin is None:
            # Interactive: don't block waiting for an EOF. None: fd 0 was
            # closed at launch (`<&-`), so there is nothing to read.
            return {}
        raw = sys.stdin.read().strip()
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {"prompt": raw}
    return data if isinstance(data, dict) else {"prompt": raw}


def _route(prompt, plain, scope=None, host=hookhost.CLAUDE) -> int:
    """UserPromptSubmit hook target: classify, then emit the routing banner.

    This runs on every single prompt, so it has exactly one hard rule: **always
    exit 0**. On UserPromptSubmit an exit code of 2 blocks the prompt and erases
    it from the transcript — a crash here would eat the user's message. Every
    failure mode therefore degrades to silence.

    Run as a hook (no positional prompt, no ``--plain``) it speaks only while
    the autopilot is on, the same rule `_orient` applies. `off` works by
    deleting the hook, so without this any copy it missed kept routing: a
    committed `.claude/settings.json` in a second checkout, or a settings
    snapshot restored from boost's own history. A human asking what a prompt
    would route to gets the answer whatever the state.
    """
    try:
        payload = {} if prompt else _read_hook_stdin()
        text = prompt or str(payload.get("prompt") or "")
        cwd = payload.get("cwd")
        root = Path(cwd) if cwd else Path.cwd()
        if prompt or plain:
            banner = core.route_context(text, root, None, host)
        elif _autopilot_live(scope, root):
            banner = _session_banner(payload, text, root, host)
        else:
            return 0
    except Exception:                     # a hook must never break the session
        return 0
    if not banner:
        return 0
    if plain:
        print(banner)
        return 0
    print(hookhost.context_output(host, "UserPromptSubmit", banner))
    return 0


def _session_banner(payload: dict, text: str, root: Path,
                    host: str = hookhost.CLAUDE) -> str:
    """The hook's banner, or ``""`` when this session already holds it.

    Keyed by ``session_id``. Gemini's `BeforeAgent` carries one too, but its
    reference says hook context is appended "for this turn only", so a banner
    skipped there would simply be missing; the check applies to Claude alone.
    """
    session = str(payload.get("session_id") or "")
    if host != hookhost.CLAUDE or payload.get("hook_event_name") == "BeforeAgent":
        session = ""
    track = core.classify(text, root)
    if track == core.TRIVIAL:
        return ""
    sessions = _sessions_read() if session else {}
    if session and not core.banner_is_news(sessions.get(session), text, track,
                                           str(root)):
        return ""
    banner = core.route_context(
        text, root,
        (_agents_dir("global"), _repo_of(root) / ".claude" / "agents"), host)
    if session and banner:
        sessions[session] = {"track": track, "root": str(root),
                             "at": util.now_iso()}
        # Best effort: a state dir that cannot be written (full disk, a
        # root-owned ~/.boost after one `sudo boost`) must cost one repeated
        # banner, not every banner — the write happens after the banner is
        # built, so an escaping OSError silenced the router outright.
        with suppress(OSError):
            _sessions_write(sessions)
    return banner


_PERSONA_STATE_LABEL = {
    "managed": "installed",
    "edited": "installed (edited)",
    "absent": "not installed",
}


def _personas(scope) -> int:
    """List personas: one scope if asked, otherwise both.

    This is a query, so with no ``--scope`` it reports BOTH — exactly what
    ``bmad status`` already does, and for the same reason. Picking one scope by
    default made the answer wrong whenever the personas lived in the other: it
    defaulted to global, so after `boost bmad on --scope project` it read
    ``~/.claude/agents``, found nothing, and reported seven personas sitting on
    disk as "not installed" — contradicting `boost bmad status` run a moment
    later in the same directory. Flipping the default to project would only
    move the false statement to the global install, which is the more common
    one; a query that inspects both places cannot be wrong about either.
    """
    for sc in (scope,) if scope else ("global", "project"):
        _personas_scope(sc)
    return 0


def _personas_scope(scope) -> None:
    """Report the persona roster for exactly one scope."""
    agents = _agents_dir(scope)
    states = core.persona_states(agents)
    out.heading("BMAD personas — %s" % scope)
    for p in core.PERSONAS:
        mark = _PERSONA_STATE_LABEL[states[p.slug]]
        # width 16: `bmad-architect` is exactly the default 14, which leaves no
        # gap between the key and the value.
        out.kv(p.slug, "%s, %s (%s) — %s"
               % (p.character, p.title, p.module, mark), width=16)
    out.dim("  → %s" % paths.tilde(agents))
    if all(state == "absent" for state in states.values()):
        out.dim("  install them with `boost bmad on`", wrap=True)


# ------------------------------------------------------------------- provisioning

def _require_npx() -> None:
    if not shutil.which("npx"):
        raise BoostError(
            "npx not found — BMAD is provisioned via `npx bmad-method install`",
            hint="install Node.js 20.12+ (e.g. `brew install node`), then retry")


def _run_installer(directory: Path, modules: str,
                   hint: str | None = None) -> subprocess.CompletedProcess:
    """Run the BMAD installer into `directory`.

    ``hint`` replaces the default "run it yourself" one: a global install
    stages into a temp dir that is deleted before the error is printed, so a
    command naming it would install into nothing the user keeps.
    """
    cmd = ["npx", "--yes", "bmad-method@%s" % core.BMAD_VERSION, "install",
           "--yes", "--directory", str(directory),
           "--tools", "claude-code", "--modules", modules,
           "--user-name", _whoami()]
    try:
        # The resolved path, not the bare name: npx is an npx.cmd shim on
        # Windows, which CreateProcess cannot launch by its bare name.
        proc = subprocess.run(util.resolve_exe(cmd), capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              timeout=900)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise BoostError("bmad install failed: %s" % e,
                         hint=hint or _run_it_yourself(cmd)) from e
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise BoostError(
            "bmad install failed: %s" % (tail[-1] if tail else "unknown error"),
            hint=hint or _run_it_yourself(cmd))
    return proc


def _run_it_yourself(cmd: list[str]) -> str:
    """The hint naming the installer argv, quoted so it pastes as one command.

    Backticked because the hint folds to the pane and only a backtick span is
    atomic: a fold at the space inside `'/h/my proj'` pastes as a dangling quote.
    """
    return "run it yourself: `%s`" % util.shell_join(cmd)


def _global_retry_hint(modules: str) -> str:
    """What to re-run after a failed global install, whose stage is gone."""
    argv = ["boost", "bmad", "install", "--scope", "global"]
    if modules != DEFAULT_MODULES:
        argv += ["--modules", modules]
    return "once npx works, re-run `%s`" % util.shell_join(argv)


def _whoami() -> str:
    try:
        return getpass.getuser()
    except Exception:
        return "developer"


def _parse_version(text: str) -> str:
    m = re.search(r"v(\d+\.\d+\.\d+)", text)
    return m.group(1) if m else "unknown"


def _install(scope, modules, do_startup) -> int:
    scope = scope or "project"
    _require_npx()
    if scope == "global":
        before = _get_scope_state("global")
        ver, names = _copy_global_skills(modules)
        dropped = _drop_retired_skills(before, names, modules)
        _set_scope_state("global", installed=True, skills=len(names),
                         skill_list=names, version=ver,
                         modules=modules.split(","), installed_at=util.now_iso())
        out.ok("installed %d BMAD skill(s) globally → %s (v%s)"
               % (len(names), _skills_dir("global"), ver))
        if dropped:
            out.info("removed %d skill(s) this BMAD release no longer installs: %s"
                     % (len(dropped), ", ".join(dropped)))
        needs_runtime = [n for n in core.RUNTIME_SKILLS if n in names]
        if needs_runtime:
            out.warn("%s halt without a per-repo _bmad/ runtime — run "
                     "`boost bmad init` in each repo that uses them"
                     % " and ".join(needs_runtime))
        else:
            out.dim("  run `boost bmad init` in a project for its _bmad/ workflow runtime", wrap=True)
    else:
        ver, n = _install_project_runtime(modules)
        out.ok("installed BMAD in %s (%d skills, v%s)" % (Path.cwd(), n, ver))
    if do_startup:
        _startup("on", scope)
    return 0


def _init(modules, do_startup) -> int:
    _require_npx()
    ver, n = _install_project_runtime(modules)
    out.ok("BMAD runtime ready in %s (_bmad/, %d skills, v%s)"
           % (Path.cwd(), n, ver))
    if do_startup:
        _startup("on", "project")
    return 0


def _install_project_runtime(modules):
    target = Path.cwd()
    proc = _run_installer(target, modules)
    ver = _parse_version((proc.stdout or "") + (proc.stderr or ""))
    n = _count_skills(_skills_dir("project"))
    _set_scope_state("project", installed=True, skills=n, version=ver,
                     modules=modules.split(","), installed_at=util.now_iso())
    return ver, n


def _copy_global_skills(modules) -> tuple[str, list[str]]:
    """Stage the installer in a temp dir; copy only bmad-* skills into ~/.claude.

    Returns ``(version, skill names copied)``. The names are recorded so the
    next global install knows which skills are boost's to retire.
    """
    stage = Path(tempfile.mkdtemp(prefix="boost-bmad-"))
    try:
        proc = _run_installer(stage, modules,
                              hint=_global_retry_hint(modules))
        ver = _parse_version((proc.stdout or "") + (proc.stderr or ""))
        src = stage / ".claude" / "skills"
        dest = _skills_dir("global")
        dest.mkdir(parents=True, exist_ok=True)
        names = []
        for d in sorted(src.glob("bmad-*")):
            if not d.is_dir():
                continue
            t = dest / d.name
            util.remove_path(t)
            shutil.copytree(d, t)
            names.append(d.name)
        return ver, names
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _drop_retired_skills(before: dict, installed: list[str],
                         modules: str) -> list[str]:
    """Remove skills the last global install recorded and this one did not ship.

    The copy only replaces directories the new stage has, and upstream's own
    cleanup runs inside the empty stage, never against `~/.claude/skills` — so
    a skill a release retired (`bmad-document-project` in 6.12.0) survived
    every reinstall. Only *recorded* names go: another `bmad-*` directory may
    be the user's own.

    **A narrower module set retires nothing.** `--modules` defaults to `bmm` on
    every run, so `boost bmad install --scope global` after an earlier
    `--modules bmm,cis` stages only bmm — and every cis skill would read as
    "retired by the release" and be deleted. A run can only retire within the
    modules it actually installed.
    """
    previous = before.get("skill_list")
    if not isinstance(previous, list):
        return []
    had = before.get("modules")
    if isinstance(had, list) and set(had) - set(modules.split(",")):
        return []
    dest = _skills_dir("global")
    dropped = []
    for name in sorted({n for n in previous if isinstance(n, str)} - set(installed)):
        # A hand-edited state file must not steer the delete out of the dir.
        if not (name.startswith("bmad-") and Path(name).name == name):
            continue
        if util.remove_path(dest / name):
            dropped.append(name)
    return dropped


# ----------------------------------------------------------------------- toggle

def _startup(value, scope, requested_host=None, force: bool = False) -> int:
    scope = scope or "project"
    if value == "on":
        cmd = "%s bmad orient --scope %s" % (
            shlex.quote(str(paths.launcher())), scope)
        started, left = _add_hooks_everywhere(
            scope, [(_ORIENT_HOOK, cmd)],
            _hook_hosts(scope, requested_host, force), requested_host, force)
        _set_scope_state(scope, startup=True)
        journal.log("bmad-startup", "on", scope=scope)
        out.ok("BMAD startup ON (%s) — new sessions get orientation" % scope)
        for host in started:
            out.dim("  hook → %s" % cs.settings_path(scope, host=host))
        _refuse_left(left, "write BMAD's hooks for", "startup on", scope,
                     force)
        return 0
    if value == "off":
        _removed, left = _remove_hook_everywhere(scope, _ORIENT_HOOK,
                                                 force=force)
        _set_scope_state(scope, startup=False)
        journal.log("bmad-startup", "off", scope=scope)
        out.ok("BMAD startup OFF (%s) — skills stay installed" % scope)
        _refuse_left(left, _REMOVING, "startup off", scope, force)
        return 0
    if value == "status":
        return _status(scope)
    raise BoostError("unknown startup value %r" % value,
                     hint="use 'on', 'off' or 'status'")


def _orient(scope, host=hookhost.CLAUDE) -> int:
    """SessionStart hook target: print the briefing iff enabled (else silent).

    On `clear` and `compact` it also forgets the session's last routing banner:
    the conversation that held it is gone, so the next routed prompt needs it
    again rather than being skipped as a repeat.
    """
    scope = scope or "project"
    with suppress(Exception):  # a hook must never break the session
        payload = _read_hook_stdin()
        session = str(payload.get("session_id") or "")
        if session and payload.get("source") in ("clear", "compact"):
            sessions = _sessions_read()
            if sessions.pop(session, None) is not None:
                _sessions_write(sessions)
    with suppress(Exception):
        if _get_scope_state(scope).get("startup"):
            print(hookhost.context_output(host, "SessionStart",
                                          core.orientation(host)))
    return 0


def _status(scope) -> int:
    st = _get_scope_state(scope)
    hosts = _hosts_with(scope, "SessionStart", HOOK_NAME)
    skills_dir = _skills_dir(scope)
    block = _locked(skills_dir)
    n = "unknown (%s is not searchable)" % paths.tilde(block) if block \
        else str(_count_skills(skills_dir))
    out.heading("BMAD startup — %s" % scope)
    out.kv("enabled", str(bool(st.get("startup"))))
    out.kv("hook", "present (%s)" % ", ".join(hosts) if hosts else "absent")
    out.kv("skills", n)
    _say_extra_copies(scope, "set aside")
    out.kv("installed", str(bool(st.get("installed"))))
    return 1 if block or cs.unreadable(scope) else 0


# ------------------------------------------------------------------- teardown

def _uninstall(scope, yes, force: bool = False) -> int:
    scope = scope or "project"
    skills, kept = core.skill_dirs(_skills_dir(scope))
    # `disable` moved these aside; left there, `enable` brought them back.
    aside: list[Path] = []
    aside_kept: list[Path] = []
    legacy, claimed = _legacy_quarantine(scope)
    for folder in _quarantine_folders(scope):
        more, more_kept = core.skill_dirs(folder)
        aside += more
        aside_kept += more_kept
    extras: list[Path] = []
    linked_extras: list[Path] = []
    for extra in ("_bmad", "_bmad-output") if scope == "project" else ():
        pth = Path.cwd() / extra
        if pth.is_symlink():
            linked_extras.append(pth)    # remove_dirs never follows a link
        elif pth.is_dir():
            extras.append(pth)
    # The confirm names what it deletes: "deletes bmad-* skills" was all a
    # user approved, which hid both a count of nothing and a symlink the run
    # then could not remove.
    doomed = [*skills, *aside, *extras]
    what = ("deletes %s" % ", ".join(paths.tilde(p) for p in doomed)
            if doomed else "no bmad-* skills to delete")
    if not (yes or out.confirm("Remove BMAD (%s)? %s" % (scope, what))):
        out.info("aborted")
        return 1
    hooks, left = _remove_hook_everywhere(scope, _ORIENT_HOOK, _ROUTE_HOOK,
                                          force=force)
    removed = len(core.remove_dirs([*skills, *aside]))
    removed += len(core.remove_personas(_agents_dir(scope)))
    removed += len(core.remove_dirs(extras))
    stuck = [d for d in doomed if d.exists()]
    for entry in stuck:
        out.warn("could not delete %s — fix its permissions, then run `boost "
                 "bmad uninstall --scope %s` again"
                 % (paths.tilde(entry), scope), wrap=True)
    for entry in kept:
        out.info(out.role("kept %s — not a BMAD install (a %s); `boost "
                          "uninstall %s` removes one boost installed"
                          % (paths.tilde(entry), "symlink" if entry.is_symlink()
                             else "file", entry.name), "muted"), wrap=True)
    core.prune_older(_quarantine_dir(scope))
    extra_copies = _extra_copies(scope)
    for entry in aside_kept:
        # Not in a skills dir, so `boost uninstall` would not find it there.
        out.info(out.role("kept %s — not a BMAD install (a %s); %s"
                          % (paths.tilde(entry), "symlink" if entry.is_symlink()
                             else "file",
                             "delete it yourself if you do not want it"
                             if entry in extra_copies else
                             "`boost bmad enable --scope %s` puts it back"
                             % scope), "muted"), wrap=True)
    for entry in linked_extras:
        # Not a skill, so `boost uninstall <name>` is no answer for it: the
        # link may well lead to the user's real BMAD runtime elsewhere.
        out.info(out.role("kept %s — a symlink, and uninstall never deletes "
                          "through one; remove it yourself if it is BMAD's"
                          % paths.tilde(entry), "muted"), wrap=True)
    if legacy and not claimed:
        _name_unclaimed(legacy, _skills_dir(scope))
    keep = _legacy_claim_stands(scope)
    _clear_scope_state(scope)
    if keep:
        _set_scope_state(scope, disabled=True)
    _end_cwd_claim(scope)
    if removed or hooks:
        journal.log("bmad-uninstall", scope, count=removed)
        out.ok("removed BMAD (%s): %d item(s)%s" % (
            scope, removed, ", %d hook(s)" % hooks if hooks else ""))
    elif not (left or stuck):
        out.info("nothing of BMAD's to remove (%s)" % scope)
    _refuse_left(left, _REMOVING, "uninstall", scope, force)
    return 0


def _disable(scope, force: bool = False) -> int:
    """Quarantine: turn startup off and move skills aside (recoverable).

    A different copy already in quarantine is kept and named.
    """
    scope = scope or "project"
    _removed, left = _remove_hook_everywhere(scope, _ORIENT_HOOK, force=force)
    qdir = _quarantine_dir(scope)
    qdir.mkdir(parents=True, exist_ok=True)
    legacy, claimed = _legacy_quarantine(scope)
    old = _bmad_entries(legacy) if legacy and claimed else []
    moved = 0
    for d in sorted(_skills_dir(scope).glob("bmad-*")):
        earlier = core.set_aside(d, qdir)
        moved += 1
        for copy in (*([earlier] if earlier else []),
                     *(e for e in old if e.name == d.name
                       and not core.same_entry(e, qdir / d.name))):
            out.warn("kept %s — an earlier copy of %s"
                     % (paths.tilde(copy), d.name))
    patch = {"startup": False, "disabled": True}
    if scope != "global" and not _legacy_disabled(_get_scope_state(scope)):
        patch["own_quarantine"] = True
    _set_scope_state(scope, **patch)
    journal.log("bmad-disable", scope, count=moved)
    out.ok("quarantined %d BMAD skill(s) (%s)" % (moved, scope))
    out.dim("  restore with `boost bmad enable --scope %s`" % scope, wrap=True)
    _refuse_left(left, _REMOVING, "disable", scope, force)
    return 0


def _enable(scope) -> int:
    """Restore the newest quarantined copy of each skill.

    A copy already in use is newer than any of them, so it stays, and a
    quarantined one that differs from it is left where it is and named.
    """
    scope = scope or "project"
    qdir = _quarantine_dir(scope)
    legacy, claimed = _legacy_quarantine(scope)
    dest = _skills_dir(scope)
    restored = 0
    kept = False
    seen: set[str] = set()
    for d in _quarantined(scope):
        dest.mkdir(parents=True, exist_ok=True)
        target = dest / d.name
        first = d.name not in seen
        seen.add(d.name)
        if _replaceable(d, target, scope):
            core.replace_link(d, target)
        elif not os.path.lexists(target):
            core.move_entry(d, target)
        elif core.same_entry(d, target):
            core.drop_copy(d)
        else:
            out.warn("kept %s — %s already exists"
                     % (paths.tilde(d), paths.tilde(target)))
            kept = True
            continue
        restored += first
    core.prune_older(qdir)
    if legacy and not claimed:
        _name_unclaimed(legacy, dest)
    _set_scope_state(scope, disabled=_legacy_claim_stands(scope))
    _end_cwd_claim(scope)
    if restored:
        journal.log("bmad-enable", scope, count=restored)
        out.ok("restored %d BMAD skill(s) (%s)" % (restored, scope))
    elif not kept:
        out.warn("nothing quarantined for %s scope" % scope)
    return 0


def _doctor() -> int:
    out.heading("BMAD status")
    # Node is only needed by `install`/`init`; the autopilot never shells out,
    # so MISSING here is a limitation, not a fault.
    out.kv("npx", shutil.which("npx") or "MISSING (only `install` needs it)")
    out.kv("node", shutil.which("node") or "MISSING (only `install` needs it)")
    locked: list[Path] = []

    def count(directory: Path, counter) -> str:
        """How many ``counter`` finds, or ``?`` when boost may not look."""
        block = _locked(directory)
        if block is None:
            return str(counter(directory))
        if block not in locked:
            locked.append(block)
        return "?"

    for scope in ("global", "project"):
        st = _get_scope_state(scope)
        agents = _agents_dir(scope)
        # managed + edited: an edited persona file is still on disk and
        # Claude Code still loads it, same as core.present_personas().
        personas = count(agents, lambda d: len(core.present_personas(d)))
        router_hosts = _hosts_with(scope, "UserPromptSubmit", ROUTE_HOOK_NAME)
        briefing_hosts = _hosts_with(scope, "SessionStart", HOOK_NAME)
        router = bool(router_hosts)
        live = bool(st.get("autopilot")) and router
        briefing = _where(briefing_hosts)
        if briefing_hosts and _stale_matcher(scope):
            # The matcher lives in the user's settings.json from whenever they
            # last ran `on`, while the code that depends on it ships with the
            # binary — so an old install silently misses newer sources.
            briefing += " (stale matcher: re-run `boost bmad on`)"
        out.kv(scope, "autopilot=%s  %s personas  router=%s  briefing=%s"
               % (_on_off(live), personas, _where(router_hosts), briefing))
        out.kv("  workflows", "skills=%s  installed=%s"
               % (count(_skills_dir(scope), _count_skills), _on_off(st.get("installed"))))
        _say_extra_copies(scope, "  set aside")
    for block in locked:
        out.dim("  ? = not counted: %s is not searchable" % paths.tilde(block),
                wrap=True)
    out.dim("  project = %s" % _project_root())
    if not any(_get_scope_state(s).get("autopilot") for s in ("global", "project")):
        out.dim("  turn it on with `boost bmad on`", wrap=True)
    return 1 if locked or cs.unreadable() else 0


# -------------------------------------------------------------------- helpers

def _stale_matcher(scope) -> bool:
    """True when the installed briefing hook predates the current matcher.

    `_orient` forgets a session's last banner on `clear` and `compact`, and
    `compact` only reaches it if the hook was written with today's matcher.
    """
    rows = [r for r in cs.list_hooks(scope)
            if r["event"] == "SessionStart" and r["name"] == HOOK_NAME]
    return any(r.get("matcher") != HOOK_MATCHER for r in rows)


def _hosts_with(scope, event: str, name: str) -> list[str]:
    """Which hosts carry this boost hook, in report order.

    `--host gemini` makes a Claude-less autopilot reachable for the first time,
    and a report that asks only Claude called that install absent — `doctor`
    said `autopilot=off router=off` about a router that was about to run.
    """
    found = []
    for host in hookhost.hosts():
        target = hookhost.translate(host, event)
        if target is not None and cs.has_hook(scope, target, name, host=host):
            found.append(host)
    return found


def _where(hosts: list[str]) -> str:
    """``off``, ``on`` (Claude only) or ``on (gemini)`` — who has the hook."""
    if not hosts:
        return "off"
    if hosts == [hookhost.CLAUDE]:
        return "on"
    return "on (%s)" % ", ".join(hosts)


def _skills_dir(scope) -> Path:
    base = paths.home() if scope == "global" else Path.cwd()
    return base / ".claude" / "skills"


def _locked(directory: Path) -> Path | None:
    """The directory that keeps boost from looking in ``directory``: itself or
    one above it, when it may not be searched. None when boost can look."""
    here = paths.nearest_existing(directory)
    return here if paths.not_searchable(here) else None


def _count_skills(skills_dir: Path) -> int:
    if not skills_dir.exists():
        return 0
    return sum(1 for d in skills_dir.glob("bmad-*") if d.is_dir())


def _quarantine_dir(scope) -> Path:
    """Where ``disable`` sets this scope's skills aside.

    Keyed by the cwd, like the `_skills_dir` they come from.
    """
    key = ("global" if scope == "global"
           else _quarantine_name(str(Path.cwd().resolve())))
    return paths.state_dir() / "bmad-quarantine" / key


def _quarantine_folders(scope) -> list[Path]:
    """Every folder holding skills ``disable`` set aside here, newest first."""
    legacy, claimed = _legacy_quarantine(scope)
    return [*core.quarantine_folders(_quarantine_dir(scope)),
            *([legacy] if legacy and claimed else [])]


def _quarantined(scope) -> list[Path]:
    return [d for folder in _quarantine_folders(scope)
            for d in _bmad_entries(folder)]


def _replaceable(copy: Path, target: Path, scope) -> bool:
    """Whether ``enable`` puts ``copy`` over ``target``: only the newest one,
    and only over a symlink."""
    return copy.parent == _quarantine_dir(scope) and target.is_symlink()


def _extra_copies(scope) -> list[Path]:
    """The quarantined copies ``enable`` would leave: a newer one exists."""
    extra = []
    seen: set[str] = set()
    for d in _quarantined(scope):
        target = _skills_dir(scope) / d.name
        if d.name in seen or (os.path.lexists(target)
                              and not _replaceable(d, target, scope)
                              and not core.same_entry(d, target)):
            extra.append(d)
        seen.add(d.name)
    return extra


def _say_extra_copies(scope, key: str) -> None:
    """One line on the copies ``enable`` keeps in quarantine; none, no line."""
    extra = _extra_copies(scope)
    if extra:
        qdir = _quarantine_dir(scope)
        where = dict.fromkeys(paths.tilde(qdir if qdir in d.parents
                                          else d.parent) for d in extra)
        out.kv(key, "%d older %s in %s" % (
            len(extra), "copy" if len(extra) == 1 else "copies",
            ", ".join(where)))


def _quarantine_name(path: str) -> str:
    """A folder name no other project shares: its basename, then a path hash.

    The hash tells projects apart; the basename is for a person looking in
    the state directory. ASCII and short, so every filesystem takes it.
    """
    tail = re.split(r"[\\/]", path.rstrip("\\/"))[-1]
    readable = re.sub(r"[^A-Za-z0-9.]+", "-", tail)[:40].strip("-.")
    digest = hashlib.sha256(
        os.path.normcase(path).encode("utf-8", "surrogatepass")).hexdigest()
    return "%s-%s" % (readable or "project", digest[:16])


# Older boosts named the folder after the path with each separator turned into
# "__", so /x/foo/bar and /x/foo__bar shared one. Skills may still be in such a
# folder, and only bmad.json says whose they are.

def _legacy_slug(path: str) -> str:
    """The old folder name. Frozen: it has to find what older boosts wrote."""
    return path.replace(os.sep, "__").strip("_") or "root"


def _legacy_dir(path: str) -> Path:
    # On Windows the slug keeps its drive: the join drops it for the state
    # directory's own drive, and for another one it lands in the current
    # directory there. Joining the same way finds both.
    return Path(os.path.abspath(
        paths.state_dir() / "bmad-quarantine" / _legacy_slug(path)))


def _bmad_entries(folder: Path) -> list[Path]:
    # os.path.isdir, not Path.is_dir: a deep project's old name can be too
    # long for the filesystem, which Path.is_dir raises on before 3.14.
    if not os.path.isdir(folder):  # noqa: FURB146
        return []
    return sorted(folder.glob("bmad-*"))


def _legacy_disabled(state: dict) -> bool:
    """Whether an older boost disabled this project, so the old folder counts."""
    return bool(state.get("disabled")) and not state.get("own_quarantine")


def _legacy_quarantine(scope) -> tuple[Path | None, bool]:
    """``(old folder still holding skills or None, whether it is ours)``.

    Ours means the state says an older boost disabled this project and no
    other project it disabled could have used the same folder. State is keyed
    by repo root and the folder by cwd, so a rival may have run ``disable``
    in any directory below its root. Before that, state was keyed by the cwd
    too, so a record under either key is this project's.
    """
    if scope == "global":
        return None, False
    cwd = Path.cwd().resolve()
    folder = _legacy_dir(str(cwd))
    if not _bmad_entries(folder):
        return None, False
    slug = _legacy_slug(str(cwd)).casefold()
    mine = {os.path.normcase(_proj_key()), os.path.normcase(str(cwd))}
    claims = [key for key, state in _state_read()["projects"].items()
              if _legacy_disabled(state)]
    if slug == "global" or not any(os.path.normcase(k) in mine for k in claims):
        return folder, False
    for key in claims:
        if os.path.normcase(key) in mine:
            continue
        rival = _legacy_slug(key).casefold()
        # A repo that merely encloses this one is no rival: here, the nearer
        # root is the one the state was written under.
        if rival == slug or (slug.startswith(rival + "__")
                             and Path(key) not in cwd.parents):
            return folder, False
    return folder, True


def _legacy_claim_stands(scope) -> bool:
    """Whether this project must stay recorded as disabled by an older boost.

    That record is the only evidence of who owns an old folder. Dropping it
    while the folder still holds skills would leave a rival as the only
    claimant, and the rival's next ``enable`` would take them. It also stays
    while another directory of this project may have an old folder: each one
    is restored from where it was disabled.
    """
    if scope == "global" or not _legacy_disabled(_get_scope_state(scope)):
        return False
    if _bmad_entries(_legacy_dir(str(Path.cwd().resolve()))):
        return True
    top = _legacy_dir(_proj_key())
    if not os.path.isdir(top.parent):
        return False
    return any((d.name == top.name or d.name.startswith(top.name + "__"))
               and _bmad_entries(d) for d in top.parent.iterdir())


def _end_cwd_claim(scope) -> None:
    """End a claim recorded under the cwd once its old folder is empty.

    Nothing else reads or clears that record below a repo root, and left
    standing it would count as a rival for good.
    """
    cwd = str(Path.cwd().resolve())
    if scope == "global" or cwd == _proj_key() or _bmad_entries(_legacy_dir(cwd)):
        return
    d = _state_read()
    if _legacy_disabled(d["projects"].get(cwd, {})):
        d["projects"][cwd]["disabled"] = False
        _state_write(d)


def _name_unclaimed(folder: Path, dest: Path) -> None:
    out.warn("left %s alone — an older boost set it aside, maybe for another "
             "project" % paths.tilde(folder))
    out.dim("  if it is this project's, move its bmad-* entries to %s"
            % paths.tilde(dest))


# ---------------------------------------------------------------------- state

def _state_path() -> Path:
    return paths.state_dir() / "bmad.json"


def _state_load() -> tuple[dict, str | None]:
    """``(state, None)``, or ``(defaults, message)`` for an unusable file.

    The router hook reads this on every prompt, so a corrupt file degrades
    to "autopilot off" rather than raising; the message is for the writer,
    which quarantines the file instead of writing over it. ``[]``, non-UTF-8
    bytes or a ``"global"`` that is not an object used to crash `bmad status`
    at exit 70.
    """
    p = _state_path()
    d, err = jsonstate.read_object(p)
    if d is not None:
        bad = ("'global' is not an object"
               if not isinstance(d.get("global", {}), dict)
               else jsonstate.object_map_error(d, "projects"))
        err = None if bad is None else "%s: %s" % (p, bad)
    if d is None or err is not None:
        return {"global": {}, "projects": {}}, err
    d.setdefault("global", {})
    d.setdefault("projects", {})
    return d, None


def _state_read() -> dict:
    return _state_load()[0]


def _state_write(d: dict) -> None:
    p = _state_path()
    jsonstate.save(p, json.dumps(d, indent=2) + "\n",
                   corrupt=_state_load()[1] is not None)


SESSIONS_KEPT = 200
"""Session records kept; the oldest go first. A lost one costs one banner."""


def _sessions_path() -> Path:
    return paths.state_dir() / "bmad-sessions.json"


def _sessions_read() -> dict:
    """``{session_id: {track, root, at}}``; anything unreadable reads as empty."""
    try:
        data = json.loads(_sessions_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _sessions_write(sessions: dict) -> None:
    """Atomically, and bounded: every routed prompt in every session writes it."""
    def at(item):
        record = item[1]
        return str(record.get("at", "")) if isinstance(record, dict) else ""

    kept = dict(sorted(sessions.items(), key=at)[-SESSIONS_KEPT:])
    util.atomic_write_text(_sessions_path(), json.dumps(kept, indent=1) + "\n")


def _proj_key(project=None) -> str:
    return str(Path(project or _project_root()).resolve())


def _get_scope_state(scope, project=None) -> dict:
    d = _state_read()
    if scope == "global":
        return d["global"]
    return d["projects"].get(_proj_key(project), {})


def _autopilot_live(scope, root) -> bool:
    """Whether the router hook for ``scope`` may speak in a session at ``root``.

    Project state is keyed by the enclosing repo root, the key `_orient`, the
    hooks and the personas use, so a session in ``src/deep`` routes like one at
    the top. The nearest VCS marker decides, not the nearest parent that has
    state: a worktree nested under the repo has its own ``.git`` and answers
    for itself. A hook with no ``--scope`` (what older installs wrote) accepts
    either scope until the next `boost bmad on` rewrites it.
    """
    repo = _repo_of(root)
    return any(_get_scope_state(sc, repo).get("autopilot")
               for sc in ((scope,) if scope else ("global", "project")))


def _set_scope_state(scope, **patch) -> None:
    d = _state_read()
    if scope == "global":
        d["global"].update(patch)
    else:
        d["projects"].setdefault(_proj_key(), {}).update(patch)
    _state_write(d)


def _clear_scope_state(scope) -> None:
    """Forget ``scope``'s BMAD state, writing nothing when there is none.

    An uninstall on a machine BMAD never touched used to create
    ``bmad.json`` just to record that nothing was there. A corrupt file is
    still written through, which is what quarantines it.
    """
    d, err = _state_load()
    if scope == "global":
        held = bool(d["global"])
        d["global"] = {}
    else:
        held = d["projects"].pop(_proj_key(), None) is not None
    if held or err is not None:
        _state_write(d)
