# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Scope- and host-aware read/merge/write of a settings.json + hook management.

Claude Code reads hooks from a JSON `settings.json` at two scopes:
  global  -> ~/.claude/settings.json
  project -> <project>/.claude/settings.json

Gemini CLI reads the same shape from `~/.gemini/settings.json` and
`<project>/.gemini/settings.json`, and Codex CLI from `$CODEX_HOME/hooks.json`
and `<project>/.codex/hooks.json`. Every function here takes `host=` (default
`"claude"`, so nothing that predates the second host changed) and gets the
per-host facts — the dotdir, the *filename*, the event vocabulary, the timeout
units — from `core/hookhost.py`, which is a pure table. The units are the trap
worth naming twice: Claude's `timeout` is seconds and Gemini's is milliseconds,
so callers pass **seconds** and `hookhost.hook_entry` converts. Codex agrees
with Claude on seconds and disagrees on the filename.

Two things are Codex's alone and both are silent when wrong:

* **The user-scope root moves.** `$CODEX_HOME` relocates it, resolved through
  `mcphost.config_home` so the measured grammar (including that a *relative*
  value is honoured against the cwd) has exactly one copy. The **project** root
  does not move — it is the literal `<project>/.codex` whatever the variable
  says, the asymmetry `agents.project_dotdir` exists for. Because that root
  comes from the ambient environment rather than from boost's `HOME`,
  :func:`escaping_path` is the same guard `mcphost.escapes_home` is for
  `mcp add`: a run under a sandboxed `HOME` must not write the developer's
  real `~/.codex/hooks.json`. `force=` is the escape hatch for a genuinely
  relocated Codex.
* **Position is identity.** A Codex hook's trust key is
  `<sourcePath>:<snake_case_event>:<group_index>:<handler_index>`, so
  :func:`add_hook` replaces a same-named block *in place* rather than removing
  it and appending — the latter re-keys every later group and voids the user's
  trust grant on each (measured: an untouched neighbour moved `:0:0` ->
  `:1:0`). It is the right behaviour for the other hosts too; it was just
  never load-bearing before.

boost only ever touches hooks it created. Each managed hook's command carries a
trailing shell comment marker `# boost:<name>` so we can find and remove exactly
our own entries and never clobber the user's hooks. Every write first snapshots
the current file into ~/.boost/state/claude-settings-history/ (the restore net for
"the global install went bad").

A Claude SessionStart hook block looks like:
    "hooks": {
      "SessionStart": [
        {"matcher": "startup|resume|clear",
         "hooks": [{"type": "command", "command": "<cmd> # boost:bmad", "timeout": 10}]}
      ]
    }
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

from ..errors import BoostError
from . import hookhost, jsonstate, mcphost, output, paths, scopes, util

SCOPES = ("global", "project")
MARKER = "# boost:"
HISTORY_KEEP = 50

# Known Claude Code hook events (permissive — validated by callers that care).
# Kept as an alias so importers that predate the host table still work; the
# list itself lives in hookhost alongside Gemini's.
KNOWN_EVENTS = hookhost.CLAUDE_EVENTS


def settings_path(scope: str, project_dir: Path | None = None,
                  host: str = hookhost.CLAUDE) -> Path:
    """Absolute path to the hooks settings file for a scope, on a host.

    The filename is the host's (`settings.json`, or Codex's `hooks.json`), and
    for a host with a `movable_user_root` the **global** root comes from
    `mcphost.config_home` rather than `$HOME/<dotdir>`. Project scope is always
    `<base>/<dotdir>/<file>`: Codex reads `<project>/.codex` whatever
    `CODEX_HOME` says, so moving it here would put the file where the CLI never
    looks and still report success.

    Project scope resolves through :func:`project_base`, exactly as
    ``install --local`` does, and raises when there is no project — standing
    in ``$HOME``, where the "project" file would *be* the global one. That
    refusal is for writes and for the paths they print; :func:`load` answers
    ``{}`` for a project that is not there before it gets here, because
    ``bmad doctor`` and ``bmad status`` read project scope unasked and a read
    of nothing is empty, not an error. The global branch
    stays a pure path computation, deliberately: `bmad._hook_hosts` probes
    `settings_path(...).parent.is_dir()` to decide whether a host is in use,
    so the ``$CODEX_HOME`` refusal belongs at the write (see
    :func:`escaping_path`), not here.
    """
    dotdir = hookhost.settings_dir(host)
    fname = hookhost.settings_file(host)
    if scope == "global":
        if hookhost.movable_user_root(host):
            return Path(mcphost.config_home(
                host, os.environ, str(paths.home()))) / fname
        return paths.home() / dotdir / fname
    if scope == "project":
        base = project_base(project_dir)
        if base is None:
            raise BoostError(
                "there is no project here for a project-scope hook",
                hint="cd into a repo, or pass --scope global for your user")
        return base / dotdir / fname
    raise BoostError("unknown scope %r" % scope,
                     hint="use 'global' or 'project'")


def project_base(project_dir: Path | None = None) -> Path | None:
    """The directory project-scope hooks live under, or ``None`` for none.

    The same answer ``install --local`` gets, from :func:`scopes.resolve_base`:
    the enclosing repo root when there is one (run from ``src/deep`` a hook
    belongs to the repo, not to a stray ``.claude/`` three levels down), else
    the unmarked cwd — and never ``$HOME``. A project hook written from
    ``$HOME`` landed in ``~/.claude/settings.json``, the *global* file, while
    reporting "(project)"; ``hooks list`` then showed the one hook twice.
    """
    return scopes.resolve_base(scopes.SCOPE_PROJECT, project_dir)


def _readable_scopes(scope: str | None,
                     project_dir: Path | None) -> tuple[str, ...]:
    """The scopes a reader walks: the one asked for, or every one that exists.

    With no scope named, a missing project is simply not there to read and
    gets no row at all; an explicit ``project`` reads as empty through
    :func:`load`. Either way the global file is never read a second time
    under the project label, the double-listing this guards against.
    """
    if scope:
        return (scope,)
    if project_base(project_dir) is None:
        return tuple(s for s in SCOPES if s != "project")
    return SCOPES


def escaping_path(scope: str, host: str,
                  project_dir: Path | None = None) -> Path | None:
    """The file this write would touch, when it is **outside** boost's `$HOME`.

    `None` means contained, and is the answer for every host whose root is
    fixed at `$HOME` and for every project-scope write — `<project>/.codex` is
    the one scope no `$HOME` contains, so judging it here would vouch for a
    file nothing was going to write, the same reason `pkg._register_mcp_server`
    refuses a project scope outright rather than guessing.

    `scopes.contains` resolves both sides, which is what makes it right on
    macOS: a `$HOME` under `/var/folders` resolves to `/private/var/...`, and
    comparing one resolved path against one nominal path never matches.
    """
    if scope != "global" or not hookhost.movable_user_root(host):
        return None
    target = settings_path(scope, project_dir, host)
    home = paths.home()
    return None if scopes.contains(home, target) else target


def refuse_escape(scope: str, host: str, project_dir: Path | None = None,
                  force: bool = False) -> None:
    """Raise unless this write lands inside boost's `$HOME`, or `force`.

    Public because a caller that writes other things first has to refuse
    *before* them: `bmad on` installs personas and then hooks, so a refusal
    raised from `add_hook` left persona files on disk that no state record
    claimed. Rebuilding the message at that call site would be a second copy
    of the one sentence that has to name the right environment variable.
    """
    if force:
        return
    target = escaping_path(scope, host, project_dir)
    if target is None:
        return
    var = mcphost.config_home_env(host)
    raise BoostError(
        "%s would write %s, outside this $HOME (%s)"
        % (hookhost.label(host), target, paths.home()),
        hint="%s points there — unset it, or pass --force to write anyway"
             % var)


def _history_dir() -> Path:
    return paths.state_dir() / "claude-settings-history"


def load(scope: str, project_dir: Path | None = None,
         host: str = hookhost.CLAUDE, quiet: bool = False) -> dict:
    """Parse a scope's settings.json ({} if missing or corrupt).

    A file that exists but fails to parse is warned about by name: it stays
    on disk untouched by this read, but `save` treats an empty `{}` as this
    scope's *whole* settings from here on, so silently swallowing the error
    is how a hooks-only settings.json used to eat the user's `permissions`
    and `model` keys on the next `hooks add`.

    ``quiet`` drops that warning, for a reader that only looks and is not
    about to write: :func:`elsewhere` reads every host's files to point a
    missed remove at the right one, and "the next write here replaces its
    contents" said of a file that command never writes is false.

    Project scope with no project (standing in ``$HOME``) reads as ``{}``
    rather than raising from :func:`settings_path`: the only file there is the
    global one, and reading it under the project label is how one hook was
    listed twice. A write still refuses — ``add_hook`` asks
    :func:`settings_path` itself.

    A file boost may not read is empty here too, and its warning promises
    nothing about a next write: every writer refuses it
    (:func:`_load_to_write`).
    """
    if scope == "project" and project_base(project_dir) is None:
        return {}
    p = settings_path(scope, project_dir, host)
    data, err = jsonstate.read_object(p, jsonc=hookhost.jsonc(host))
    if isinstance(err, jsonstate.Unreadable):
        if not quiet:
            _warn_unreadable(host, err)
        return {}
    if err and not quiet:
        output.warn(
            "%s — reading as empty; the file is left on disk but the next "
            "write here replaces its contents (a snapshot lands in %s "
            "first)" % (err, _history_dir()), stream=sys.stderr)
    return data if data is not None else {}


#: Files :func:`_warn_unreadable` has named. One report reads a host several
#: times (`bmad doctor` once per hook), and once is enough.
_WARNED_UNREADABLE: set[str] = set()


def _warn_unreadable(host: str, err: jsonstate.Unreadable) -> None:
    """Say once, on stderr, that ``host``'s hooks could not be looked at."""
    if str(err.path) in _WARNED_UNREADABLE:
        return
    _WARNED_UNREADABLE.add(str(err.path))
    output.warn("%s's hooks are unknown: %s cannot be read (%s) — %s"
                % (hookhost.label(host), paths.tilde(err.path), err.reason,
                   jsonstate.read_remedy(err, paths.tilde)),
                stream=sys.stderr, wrap=True)


def _load_to_write(scope: str, project_dir: Path | None, host: str) -> dict:
    """:func:`load` for a caller about to change the file: a file boost may
    not read is refused, never read as empty.

    A remove that read it as empty found none of boost's hooks, and `bmad
    off` then said they were gone while all of them were still there. A
    directory on the name holds no hooks, so it stays :func:`load`'s.
    """
    if scope != "project" or project_base(project_dir) is not None:
        p = settings_path(scope, project_dir, host)
        err = jsonstate.read_object(p)[1]
        if (isinstance(err, jsonstate.Unreadable)
                and not os.path.isdir(p)):  # noqa: FURB146
            refusal = paths.save_refused(p, OSError(err.errno, err.reason))
            refusal.hint = refusal.hint or (
                "%s, then re-run" % jsonstate.read_remedy(err, paths.tilde))
            raise refusal
    return load(scope, project_dir, host)


def save(scope: str, data: dict, project_dir: Path | None = None,
        host: str = hookhost.CLAUDE) -> Path | None:
    """Write a scope's settings.json, snapshotting the prior version first.

    Snapshots are named ``<host prefix><scope>-<stamp>.json``. Claude's prefix
    is empty, so its history filenames are exactly what they always were and a
    Gemini write cannot land on top of one.

    Returns the snapshot path, or None when there was no prior file to
    snapshot — callers that just replaced a scope's settings (`hooks add`)
    use this to tell the user where the previous version went. A write whose
    serialised bytes are identical to what is already on disk also returns
    None and touches nothing: a no-op ``boost bmad on`` used to snapshot and
    rewrite an unchanged file on every host it wrote to, burning
    :data:`HISTORY_KEEP` slots (2 hosts x 2 hooks = 4 per run) on nothing a
    restore would ever need.

    The file keeps what it had that ``json.dumps`` does not choose: a leading
    UTF-8 byte-order mark is written back, and a CRLF file stays CRLF, so an
    ``add`` then ``remove`` returns the user's bytes. The write is atomic and
    lands on a symlink's *target* with its permission bits kept
    (:func:`util.write_user_file`), and a write that cannot happen is a
    :class:`BoostError` naming the file and the fix — raised before the
    snapshot, or with the snapshot removed, so the history never holds a
    "previous version" of a change that was not made.
    """
    p = settings_path(scope, project_dir, host)
    target = util.user_file_target(p)
    _refuse_dangling(p, target)
    try:
        prior = target.read_bytes() if target.exists() else None
    except OSError as e:
        raise paths.save_refused(target, e) from e
    bom = prior is not None and prior.startswith(_BOM)
    text = prior.decode("utf-8-sig", "replace") if prior is not None else ""
    payload = _render(data, _indent_of(text))
    if prior is not None and text.replace("\r\n", "\n") == payload:
        return None
    _refuse_lossy(p, text, host)
    _refuse_read_only(target)
    if "\r\n" in text:
        payload = payload.replace("\n", "\r\n")
    if bom:
        payload = "\ufeff" + payload
    dest = None
    if prior is not None:
        try:
            dest = _snapshot(target, prior, scope, host)
        except OSError as e:
            raise paths.save_refused(_history_dir(), e) from e
    try:
        util.write_user_file(target, payload)
    except OSError as e:
        if dest is not None:
            with contextlib.suppress(OSError):
                dest.unlink()
        raise paths.save_refused(target, e) from e
    if dest is not None:
        _prune_history()
    return dest


_BOM = b"\xef\xbb\xbf"


def _refuse_dangling(p: Path, target: Path) -> None:
    """Raise when ``p`` is a symlink into a directory that does not exist.

    Writing through it would create that directory — somewhere in a dotfiles
    checkout, say — and report success; reading through it already answered
    "no file". The link is the user's, so it is named rather than replaced.
    """
    if p.is_symlink() and not target.parent.is_dir():
        raise BoostError(
            "%s is a symlink to %s, whose directory does not exist"
            % (paths.tilde(p), paths.tilde(target)),
            hint="create %s, or remove the link, then re-run"
                 % paths.tilde(target.parent))


def _refuse_read_only(target: Path) -> None:
    """Raise when ``target`` exists and refuses writes.

    The atomic write replaces the file through its *directory*, so it would
    succeed over a ``chmod 444`` settings.json — the one signal the user left
    that the file is not to be changed. :func:`paths.save_refused` names a
    refusing directory; a refusing file is this one's to name.
    """
    if target.exists() and not os.access(target, os.W_OK):
        raise BoostError(
            "could not save %s (it is read-only)" % paths.tilde(target),
            hint="chmod u+w %s, then re-run" % paths.tilde(target))


def _render(data: dict, indent: int | str) -> str:
    """``data`` as the settings text :func:`save` writes, non-ASCII verbatim.

    Falls back to ``\\u`` escapes when the text cannot be encoded as UTF-8 —
    a lone surrogate, which JSON's ``"\\ud83d"`` parses to. Writing it raw
    raises *after* ``write_text`` has truncated the file, which empties the
    user's settings; the escaped form is what the file already held.
    """
    payload = json.dumps(data, indent=indent, ensure_ascii=False) + "\n"
    try:
        payload.encode("utf-8")
    except UnicodeEncodeError:
        payload = json.dumps(data, indent=indent) + "\n"
    return payload


def _indent_of(text: str) -> int | str:
    """The indent ``text``'s first nested line uses, else 2.

    A tab-indented or 4-space settings file stays that way through a ``hooks
    add``: re-indenting every line boost does not own is a noisy diff in a
    committed project file, for a change of one key.
    """
    m = re.search(r"^\{[ \t]*\r?\n([ \t]+)\S", text)
    if not m:
        return 2
    ws = m.group(1)
    return ws if "\t" in ws else len(ws)


def _refuse_lossy(p: Path, text: str, host: str) -> None:
    """Raise rather than rewrite a commented settings file.

    A JSONC host (Gemini CLI) reads comments, so boost reads them too — but
    :func:`json.dumps` cannot put them back, and writing the parsed data would
    delete every one. Leaving the file untouched and saying so is the only
    lossless answer; the user can drop the comments or edit the file by hand.
    """
    if not hookhost.jsonc(host) or jsonstate.strip_comments(text) == text:
        return
    raise BoostError(
        "%s has comments, which %s reads but boost cannot write back — "
        "rewriting it would drop them, so it was left unchanged"
        % (p, hookhost.label(host)),
        hint="remove the comments from %s and run this again, or make the "
             "change by hand" % p)


def _snapshot(p: Path, prior: bytes, scope: str, host: str) -> Path:
    """Copy ``p``'s current bytes into the history dir; return the copy.

    A settings file routinely holds secrets under ``env``, so the copy keeps
    the source's permission bits — created ``0600`` and then set to the
    source's mode, never widened by the umask — in a ``0700`` directory. A
    snapshot of a private file used to be world-readable, fifty times over.
    """
    hist = _history_dir()
    hist.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(hist, 0o700)
    stamp = util.now_iso().replace(":", "").replace("-", "")
    pre = hookhost.history_prefix(host)
    dest = hist / ("%s%s-%s.json" % (pre, scope, stamp))
    n = 2
    while dest.exists():
        dest = hist / ("%s%s-%s-%d.json" % (pre, scope, stamp, n))
        n += 1
    # O_BINARY: a Windows fd opens in text mode and would turn \n into \r\n.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(dest, flags, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(prior)
    os.chmod(dest, p.stat().st_mode & 0o777)
    return dest


def _prune_history() -> None:
    snaps = util.sorted_history(_history_dir().glob("*.json"))
    for old in snaps[:-HISTORY_KEEP]:
        with contextlib.suppress(OSError):
            old.unlink()


# --------------------------------------------------------------- marker helpers

def _tag(command: str, name: str) -> str:
    return "%s %s%s" % (command, MARKER, name)


def clean_name(name: str | None) -> str:
    """``name`` as it is stored and compared: trimmed, and checked.

    :func:`_hook_name` reads a stored name back trimmed, so a name that was
    not trimmed on the way in never matched itself — ``hooks add -n 'x '``
    twice appended a duplicate (the hook then ran twice per event) and
    ``hooks remove -n 'x '`` could not find what ``list`` showed. Trimming
    once, here, makes the written and the compared value the same string.

    A line break is refused rather than trimmed: the name is a shell comment
    appended to the command, and a newline would end the comment and run the
    rest as a second command. The marker itself is refused because the name
    is read back from the *last* marker in the command.

    Only a write validates. The removers and :func:`has_hook` just trim: a
    name nothing could have stored matches nothing, and "not found" is the
    honest answer to it rather than an error.
    """
    cleaned = (name or "").strip()
    if not cleaned:
        raise BoostError("a hook needs a non-empty name",
                         hint="pass --name <name>; it is how the hook is "
                              "found and removed later")
    if "\n" in cleaned or "\r" in cleaned or MARKER in cleaned:
        raise BoostError("hook name %r cannot contain a line break or %r"
                         % (cleaned, MARKER),
                         hint="the name is written into the hook's command as "
                              "a trailing shell comment")
    return cleaned


def _event_map(data: dict) -> dict:
    """``data["hooks"]`` when it is the event -> blocks object, else ``{}``.

    Another writer's malformed shape is not boost's to fix or to crash on.
    """
    hooks = data.get("hooks")
    return hooks if isinstance(hooks, dict) else {}


def _blocks(data: dict):
    """``(event, block)`` for every dict block under a list-valued event."""
    for event, blocks in _event_map(data).items():
        if not isinstance(blocks, list):
            continue
        for block in blocks:
            if isinstance(block, dict):
                yield event, block


def _entries(block: dict) -> list[dict]:
    """A block's inner hook entries that are objects; anything else skipped."""
    inner = block.get("hooks")
    if not isinstance(inner, list):
        return []
    return [h for h in inner if isinstance(h, dict)]


def _owned(h, name: str) -> bool:
    """Whether inner entry ``h`` is boost's hook named ``name``."""
    return (isinstance(h, dict)
            and _hook_name(str(h.get("command", ""))) == name)


def _event_list(data: dict, event: str, p: Path) -> list:
    """The list ``add_hook`` writes into, created if absent, refused if odd.

    An existing ``hooks`` that is not an object, or an event whose value is
    not a list, is refused by name rather than overwritten: it is someone's
    data, and ``setdefault`` on it used to crash with a bare AttributeError.
    """
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise BoostError("%s: 'hooks' must be an object of event -> list, "
                         "not %s" % (p, type(hooks).__name__),
                         hint="fix or remove that key; boost leaves it as is")
    blocks = hooks.setdefault(event, [])
    if not isinstance(blocks, list):
        raise BoostError("%s: hooks.%s must be a list of hook blocks, not %s"
                         % (p, event, type(blocks).__name__),
                         hint="fix or remove that key; boost leaves it as is")
    return blocks


def _hook_name(command: str) -> str | None:
    """The boost name embedded in a command string, or None if unmanaged.

    Split on the *last* marker: boost's own tag is always the one it just
    appended in :func:`_tag`, and a user command can legitimately contain the
    literal text ``# boost:...`` earlier in the string (e.g. quoting another
    hook's command). Splitting on the first marker would read that embedded
    text as the name instead of boost's own tag.
    """
    if MARKER not in command:
        return None
    return command.rsplit(MARKER, 1)[1].strip() or None


# ------------------------------------------------------------------ hook CRUD

class Hook(NamedTuple):
    """One hook for :func:`add_hooks`; the fields are :func:`add_hook`'s."""

    event: str
    name: str
    command: str
    matcher: str | None = None
    timeout: int = 10


def add_hook(scope: str, event: str, name: str, command: str,
             matcher: str | None = None, timeout: int = 10,
             project_dir: Path | None = None,
             host: str = hookhost.CLAUDE, force: bool = False) -> Path | None:
    """Idempotently install a boost-managed hook (replaces same-named entry).

    ``timeout`` is in **seconds** whatever the host; ``hookhost.hook_entry``
    converts it to the units that host's settings file is read in. ``event``
    must already be spelled the way ``host`` spells it — translating is the
    command layer's job, because an event with no counterpart on ``host`` has
    to be refused out loud rather than silently dropped here.

    The replacement is **in place**: the new block goes where the old one was,
    and only a genuinely new hook is appended. Codex keys a hook's trust grant
    by its index (``…:<group_index>:<handler_index>``), so remove-then-append
    re-keyed every group after ours and made the user re-trust hooks they had
    already trusted and boost had not touched.

    ``force`` waves through a write outside boost's ``$HOME`` — see
    :func:`escaping_path`.

    Returns `save`'s snapshot path (or None) so the caller can tell the user
    where the pre-edit settings went.
    """
    return add_hooks(scope, [Hook(event, name, command, matcher, timeout)],
                     project_dir, host, force)


def add_hooks(scope: str, hooks: Iterable[Hook],
              project_dir: Path | None = None,
              host: str = hookhost.CLAUDE, force: bool = False) -> Path | None:
    """:func:`add_hook` for several hooks in one write: all of them, or none.

    ``boost bmad on`` needs both of its hooks on a host. Written one at a
    time, a file that refused the second kept the first, which briefed every
    session about a router that was not there.
    """
    hooks = [h._replace(name=clean_name(h.name)) for h in hooks]
    refuse_escape(scope, host, project_dir, force)
    data = _load_to_write(scope, project_dir, host)
    path = settings_path(scope, project_dir, host)
    for h in hooks:
        event_list = _event_list(data, h.event, path)
        block: dict = {}
        if h.matcher:
            block["matcher"] = h.matcher
        block["hooks"] = [hookhost.hook_entry(
            host, _tag(h.command, h.name), h.timeout, name=h.name)]
        _strip(event_list, h.name, insert=block)
    return save(scope, data, project_dir, host)


def remove_hook(scope: str, event: str, name: str,
                project_dir: Path | None = None,
                host: str = hookhost.CLAUDE, force: bool = False) -> int:
    """Remove boost-managed hooks matching name; return how many were removed.

    The escape guard runs before the read: ``bmad off`` must not reach the file
    ``bmad on`` was stopped from reaching, and a no-op read-modify-write still
    rewrites it.
    """
    name = name.strip()
    refuse_escape(scope, host, project_dir, force)
    data = _load_to_write(scope, project_dir, host)
    hooks = data.get("hooks")
    if not isinstance(hooks, dict) or not isinstance(hooks.get(event), list):
        return 0
    removed = _strip(hooks[event], name)
    if not removed:
        return 0
    if not hooks[event]:
        del hooks[event]
    if not hooks:
        del data["hooks"]
    save(scope, data, project_dir, host)
    return removed


def remove_hook_by_name(scope: str, name: str, event: str | None = None,
                        project_dir: Path | None = None,
                        host: str = hookhost.CLAUDE,
                        force: bool = False) -> int:
    """Remove boost-managed hooks named ``name``; return how many were removed.

    With ``event`` given, scoped to just that event, like :func:`remove_hook`.
    With ``event=None``, scans the events actually present in the settings
    file rather than a fixed known-event table: ``add_hook``'s caller accepts
    (with a warning) an event name outside that table, and such a hook would
    otherwise be unremovable by name alone — only by naming its event
    positionally too.

    ``force`` as in :func:`remove_hook`, and the guard runs **here** as well,
    before the read that decides ``events``: with no ``event`` the loop below
    may run zero times, so delegating the refusal to ``remove_hook`` would let
    an escaping path be read and reported as "no such hook" rather than
    refused.
    """
    name = name.strip()
    refuse_escape(scope, host, project_dir, force)
    if event is not None:
        events: tuple[str, ...] = (event,)
    else:
        present = _load_to_write(scope, project_dir, host).get("hooks")
        events = tuple(present) if isinstance(present, dict) else ()
    return sum(remove_hook(scope, ev, name, project_dir, host, force=True)
               for ev in events)


def _strip(event_list: list, name: str, insert: dict | None = None) -> int:
    """Drop inner hook entries owned by `name`; prune emptied blocks. In place.

    Only a block this call emptied is pruned: one whose list was already empty
    is someone else's, and dropping it also moved every Codex group after it.

    With ``insert``, that block takes the place of the *first* one we owned an
    entry in — the vacated slot when the block empties, immediately after it
    when another writer's entries keep it alive — and is appended when we owned
    nothing. The slot is counted against the survivors as they are collected
    rather than read off the input, because a block dropped ahead of ours
    shifts every later index.

    Position is a Codex hook's identity (``…:<group_index>:<handler_index>``),
    so a re-add that removed our block and appended a new one re-keyed every
    group after it and voided the user's trust grant on each. Right for the
    other hosts too — shuffling a file boost does not own was never a feature,
    only never load-bearing.
    """
    removed = 0
    survivors: list = []
    at: int | None = None
    for block in event_list:
        inner = block.get("hooks") if isinstance(block, dict) else None
        if not isinstance(inner, list):
            survivors.append(block)
            continue
        # A non-object entry is someone else's and is kept as it is.
        kept = [h for h in inner if not _owned(h, name)]
        if len(kept) == len(inner):
            # Nothing of boost's in it, so it is not boost's to drop, even
            # when its list was empty already.
            survivors.append(block)
            continue
        removed += len(inner) - len(kept)
        if at is None:
            at = len(survivors) + (1 if kept else 0)
        if kept:
            block["hooks"] = kept
            survivors.append(block)
        # else: whole block owned by us and now empty -> drop it
    if insert is not None:
        survivors.insert(len(survivors) if at is None else at, insert)
    event_list[:] = survivors
    return removed


def has_hook(scope: str, event: str, name: str,
             project_dir: Path | None = None,
             host: str = hookhost.CLAUDE) -> bool:
    name = name.strip()
    data = load(scope, project_dir, host)
    return any(_owned(h, name)
               for ev, block in _blocks(data) if ev == event
               for h in _entries(block))


def foreign_hooks(scope: str | None = None,
                  project_dir: Path | None = None,
                  host: str = hookhost.CLAUDE) -> list[dict]:
    """Hooks in this host's settings that boost does not own.

    The complement of :func:`list_hooks`, which skips every entry without the
    `# boost:` marker — so boost could write this file for years and never be
    able to say who else was writing it. That matters now that a settings.json
    routinely has more than one writer: `garrytan/gstack`'s `./setup` registers
    its own Stop hooks here and prunes "dead gstack entries" on every run, and
    boost prunes its own by marker. The two namespaces are disjoint and
    `tests/unit/test_gstack_coexistence.py` pins that they stay that way.

    This exists so `boost doctor` can *report* the other tenant rather than
    discover it by deleting something. Nothing here writes: a foreign hook is
    not a boost problem to fix, it is context for a user reading a health
    check — which is why doctor counts it with `out.info` rather than raising
    the issue count.
    """
    rows: list[dict] = []
    for sc in _readable_scopes(scope, project_dir):
        for event, block in _blocks(load(sc, project_dir, host)):
            for h in _entries(block):
                raw = str(h.get("command", ""))
                if _hook_name(raw) is not None:
                    continue        # ours
                rows.append({"scope": sc, "event": event, "command": raw,
                             "matcher": block.get("matcher", "")})
    return rows


def list_hooks(scope: str | None = None,
               project_dir: Path | None = None,
               host: str = hookhost.CLAUDE) -> list[dict]:
    """One host's boost-managed hooks.

    Rows are ``{scope, event, name, command, matcher, timeout}``, with
    ``timeout`` normalized to seconds whatever the host stores.
    """
    rows: list[dict] = []
    for sc in _readable_scopes(scope, project_dir):
        for event, block in _blocks(load(sc, project_dir, host)):
            for h in _entries(block):
                raw = str(h.get("command", ""))
                nm = _hook_name(raw)
                if nm is None:
                    continue
                rows.append({
                    "scope": sc,
                    "event": event,
                    "name": nm,
                    "command": raw.rsplit(MARKER, 1)[0].strip(),
                    "matcher": block.get("matcher", ""),
                    # Normalized to seconds. The stored number is in the
                    # host's own units — Claude seconds, Gemini
                    # milliseconds — so reporting it raw would show the
                    # same `--timeout 10` as 10 on one host and 10000 on
                    # the other.
                    "timeout": hookhost.timeout_seconds(
                        host, h.get("timeout")),
                })
    return rows


def list_all_hooks(scope: str | None = None,
                   project_dir: Path | None = None,
                   host: str | None = None) -> list[dict]:
    """:func:`list_hooks` across hosts, each row tagged with the host it is in.

    ``host=None`` means every known host, which is what ``boost hooks list``
    wants: a hook boost installed into a CLI the user has since stopped naming
    is exactly the one they need shown. Kept separate from :func:`list_hooks`
    rather than folded into it because that function's row shape is what
    callers already destructure.
    """
    return [{"host": hs} | row
            for hs in hookhost.resolve(host)
            for row in list_hooks(scope, project_dir, hs)]


def unreadable(scope: str | None = None,
               project_dir: Path | None = None,
               host: str | None = None) -> list[dict]:
    """The settings files :func:`list_all_hooks` would skip, asked for the
    same scope and host: there, but not readable.

    Rows are ``{host, scope, path, error}``. An absent file holds no hooks and
    a corrupt one was read, so neither is here. Never prints: :func:`load`
    has warned about each.
    """
    rows: list[dict] = []
    for hs in hookhost.resolve(host):
        for sc in _readable_scopes(scope, project_dir):
            if sc == "project" and project_base(project_dir) is None:
                continue
            err = jsonstate.read_object(settings_path(sc, project_dir, hs),
                                        jsonc=hookhost.jsonc(hs))[1]
            if isinstance(err, jsonstate.Unreadable):
                rows.append({"host": hs, "scope": sc, "path": str(err.path),
                             "error": err.reason})
    return rows


class Place(NamedTuple):
    """One place :func:`elsewhere` points a missed by-name remove at."""

    host: str
    scope: str
    #: ``None`` when re-running with the same EVENT (or none) and this
    #: place's ``--host``/``--scope`` finds the hook; otherwise the event it
    #: is under, which the re-run has to name instead.
    event: str | None
    #: The file is outside boost's ``$HOME`` (:func:`escaping_path`), where a
    #: remove is refused unless it passes ``--force``.
    force: bool


def elsewhere(name: str, host: str, scope: str, event: str | None = None,
              project_dir: Path | None = None) -> list[Place]:
    """Where a by-name remove that missed in ``host``/``scope`` should look.

    ``hooks remove -n NAME`` searches one host and one scope, and a miss used
    to say only "no boost hook named …" while ``hooks list`` showed the hook
    under another host. This is every place holding a boost hook named
    ``name``, in :func:`list_all_hooks` order.

    ``event`` is the EVENT the user typed, if any. The re-run sends it again,
    and each host spells it its own way, so a place where ``translate`` turns
    it into an event holding the hook is one :class:`Place` with ``event``
    ``None``. A place holding the name only under *other* events gets one
    :class:`Place` per such event, naming it — the same place just searched
    included, since a remove given an EVENT looked under nothing else there.
    Such an event counts only if its host spells it back as itself (a
    hand-written Codex ``Notification`` hook is reachable by no ``hooks
    remove EVENT``), because the hint built from it must be a command that
    works.

    With no ``event`` the searched place is not read at all: the remove that
    missed just read it and found the name under no event, and reading it
    again repeated any warning that read printed. Every read here is quiet
    (:func:`load`): it only looks, and a file another host owns is not one
    this command is about to replace.
    """
    name = name.strip()
    found: list[Place] = []
    readable = _readable_scopes(None, project_dir)
    for hs in hookhost.hosts():
        for sc in readable:
            searched = (hs, sc) == (host, scope)
            if searched and event is None:
                continue
            held = list(dict.fromkeys(
                ev for ev, block in _blocks(load(sc, project_dir, hs,
                                                 quiet=True))
                if any(_owned(h, name) for h in _entries(block))))
            if not held:
                continue
            force = escaping_path(sc, hs, project_dir) is not None
            want = None if event is None else hookhost.translate(hs, event)
            if not searched and (event is None or want in held):
                found.append(Place(hs, sc, None, force))
                continue
            found.extend(Place(hs, sc, ev, force) for ev in held
                         if ev != want and hookhost.translate(hs, ev) == ev)
    return found
