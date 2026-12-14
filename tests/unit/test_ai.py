# Copyright the boost contributors.
# SPDX-License-Identifier: Apache-2.0
"""Unit tests: boost_cli/core/ai.py — every subprocess/urllib call monkeypatched."""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import urllib.error

import pytest

from boost_cli.core import ai, config, logs, mcphost

DEFAULT_MODEL = "claude-haiku-4-5-20251001"
AUTHOR_MODEL = "claude-sonnet-5"


class FakeProc:
    def __init__(self, rc=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = rc, stdout, stderr


class FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return json.dumps(self._payload).encode()


def _boom(*a, **k):
    raise AssertionError("must not be called")


@pytest.fixture()
def ai_on(sandbox, monkeypatch):
    """Sandbox with the BOOST_NO_AI kill-switch removed and no API key."""
    monkeypatch.delenv("BOOST_NO_AI")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return sandbox


def _with_cli(monkeypatch, rc=0, stdout="", stderr=""):
    calls = []

    def fake_run(cmd, input=None, timeout=None, **_kw):
        calls.append({"cmd": cmd, "input": input, "timeout": timeout})
        return FakeProc(rc, stdout, stderr)

    monkeypatch.setattr("boost_cli.core.ai.shutil.which",
                        lambda n: "/fake/bin/claude" if n == "claude" else None)
    monkeypatch.setattr("boost_cli.core.ai.subprocess.run", fake_run)
    return calls


def _without_cli(monkeypatch):
    monkeypatch.setattr("boost_cli.core.ai.shutil.which", lambda n: None)
    monkeypatch.setattr("boost_cli.core.ai.subprocess.run", _boom)


def _with_api(monkeypatch, payload):
    captured = {}

    def fake_urlopen(req, timeout=None):
        captured["req"] = req
        captured["timeout"] = timeout
        return FakeResp(payload)

    monkeypatch.setattr("boost_cli.core.nethttp.urlopen", fake_urlopen)
    return captured


class TestEnabled:
    def test_disabled_by_boost_no_ai_env(self, sandbox):
        assert ai.enabled() is False

    def test_enabled_by_default_without_env(self, ai_on):
        assert ai.enabled() is True

    def test_disabled_via_config(self, ai_on):
        config.set_value("ai.enabled", "false")
        assert ai.enabled() is False


class TestAvailable:
    def test_false_when_disabled_even_with_cli(self, sandbox, monkeypatch):
        monkeypatch.setattr("boost_cli.core.ai.shutil.which",
                            lambda n: "/fake/bin/claude")
        assert ai.available() is False

    def test_true_with_cli(self, ai_on, monkeypatch):
        monkeypatch.setattr("boost_cli.core.ai.shutil.which",
                            lambda n: "/fake/bin/claude")
        assert ai.available() is True

    def test_true_with_api_key_only(self, ai_on, monkeypatch):
        monkeypatch.setattr("boost_cli.core.ai.shutil.which", lambda n: None)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
        assert ai.available() is True

    def test_false_with_neither(self, ai_on, monkeypatch):
        monkeypatch.setattr("boost_cli.core.ai.shutil.which", lambda n: None)
        assert ai.available() is False

    def test_fallback_note_mentions_both_routes_when_no_backend(self, ai_on,
                                                                 monkeypatch):
        monkeypatch.setattr("boost_cli.core.ai.shutil.which", lambda n: None)
        note = ai.fallback_note()
        assert "claude" in note and "ANTHROPIC_API_KEY" in note


class TestUnavailableReason:
    """The cause-attribution this whole card exists for.

    `fallback_note()`/`_note_fallback()` used to print one static PATH/API-key
    message no matter which of three causes was true. These pin that the
    three are distinguishable and that a stale failure never survives past
    the `ask()` call that produced it.
    """

    def test_disabled_by_boost_no_ai_names_the_env_var(self, sandbox):
        assert "BOOST_NO_AI" in ai.unavailable_reason()

    def test_disabled_by_config_names_the_key(self, sandbox, monkeypatch):
        monkeypatch.delenv("BOOST_NO_AI")
        config.set_value("ai.enabled", "false")
        assert "ai.enabled" in ai.unavailable_reason()

    def test_no_backend_never_blames_a_backend_failure(self, ai_on, monkeypatch):
        monkeypatch.setattr("boost_cli.core.ai.shutil.which", lambda n: None)
        reason = ai.unavailable_reason()
        assert "claude" in reason and "ANTHROPIC_API_KEY" in reason
        assert "boost.log" not in reason

    def test_backend_failure_is_attributed_not_blamed_on_path(self, ai_on,
                                                               monkeypatch):
        """The exact bug: PATH/keys blamed while a CLI is right there and ran."""
        _with_cli(monkeypatch, rc=1, stderr="workspace has not been trusted")
        assert ai.ask("hi") is None
        reason = ai.unavailable_reason()
        assert "need one of" not in reason        # not a PATH/key problem
        assert "exit 1" in reason
        assert "workspace has not been trusted" in reason
        assert "boost.log" in reason
        note = ai.fallback_note()
        assert "exit 1" in note and "boost.log" in note

    def test_successful_ask_clears_a_previous_failure(self, ai_on, monkeypatch):
        _with_cli(monkeypatch, rc=1, stderr="boom")
        assert ai.ask("hi") is None
        assert "boom" in ai.unavailable_reason()
        _with_cli(monkeypatch, rc=0, stdout="ok")
        assert ai.ask("hi") == "ok"
        assert "boom" not in ai.unavailable_reason()

    def test_new_failure_replaces_the_old_one(self, ai_on, monkeypatch):
        _with_cli(monkeypatch, rc=1, stderr="first failure")
        assert ai.ask("hi") is None
        assert "first failure" in ai.unavailable_reason()
        _with_cli(monkeypatch, rc=1, stderr="second failure")
        assert ai.ask("hi") is None
        reason = ai.unavailable_reason()
        assert "second failure" in reason and "first failure" not in reason


class TestAskCli:
    def test_disabled_returns_none_without_calls(self, sandbox, monkeypatch):
        monkeypatch.setattr("boost_cli.core.ai.subprocess.run", _boom)
        monkeypatch.setattr("boost_cli.core.nethttp.urlopen", _boom)
        assert ai.ask("hi") is None

    def test_cli_command_shape_with_system(self, ai_on, monkeypatch):
        calls = _with_cli(monkeypatch, rc=0, stdout="  answer \n")
        monkeypatch.setattr("boost_cli.core.nethttp.urlopen", _boom)
        assert ai.ask("hi", system="sys prompt") == "answer"
        assert calls == [{
            "cmd": ["/fake/bin/claude", "-p", "--model", DEFAULT_MODEL,
                    "--output-format", "text",
                    "--no-session-persistence",
                    "--append-system-prompt", "sys prompt"],
            "input": "hi", "timeout": 120}]

    def test_cli_no_system_flag_when_omitted(self, ai_on, monkeypatch):
        calls = _with_cli(monkeypatch, rc=0, stdout="ok")
        assert ai.ask("hi") == "ok"
        assert "--append-system-prompt" not in calls[0]["cmd"]

    def test_cli_explicit_model_and_timeout(self, ai_on, monkeypatch):
        calls = _with_cli(monkeypatch, rc=0, stdout="ok")
        assert ai.ask("hi", model="m-x", timeout=9) == "ok"
        assert calls[0]["cmd"][2:4] == ["--model", "m-x"]
        assert calls[0]["timeout"] == 9

    def test_cli_failure_falls_through_to_api(self, ai_on, monkeypatch):
        calls = _with_cli(monkeypatch, rc=1, stdout="nope")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
        _with_api(monkeypatch, {"content": [{"type": "text", "text": "api says"}]})
        assert ai.ask("hi") == "api says"
        assert len(calls) == 1                     # CLI was attempted first

    def test_cli_failure_no_api_key_returns_none(self, ai_on, monkeypatch):
        _with_cli(monkeypatch, rc=1)
        monkeypatch.setattr("boost_cli.core.nethttp.urlopen", _boom)
        assert ai.ask("hi") is None

    def test_cli_empty_stdout_falls_through(self, ai_on, monkeypatch):
        _with_cli(monkeypatch, rc=0, stdout="   \n")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
        _with_api(monkeypatch, {"content": [{"type": "text", "text": "api"}]})
        assert ai.ask("hi") == "api"

    def test_cli_timeout_returns_none(self, ai_on, monkeypatch):
        monkeypatch.setattr("boost_cli.core.ai.shutil.which",
                            lambda n: "/fake/bin/claude")

        def boom(*a, **k):
            raise subprocess.TimeoutExpired(cmd="claude", timeout=1)
        monkeypatch.setattr("boost_cli.core.ai.subprocess.run", boom)
        assert ai.ask("hi") is None

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="Windows runs no #! stand-in found on PATH")
    def test_a_sandboxed_home_writes_no_session_into_the_real_config_home(
            self, ai_on, monkeypatch, tmp_path):
        """A one-shot call must not leave a transcript in an outside config home.

        The child inherits ``CLAUDE_CONFIG_DIR`` on purpose — it is how the
        CLI finds the user's credentials — so under ``HOME=<tempdir>`` its
        session record lands outside that HOME. The stand-in below behaves the
        way Claude Code's ``appendEntry`` does (2.0.63+): it writes a
        ``projects/<id>.jsonl`` unless ``--no-session-persistence`` is given.
        """
        real = tmp_path / "real-config-home"
        real.mkdir()
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(real))
        # The premise: this is exactly the escape mcphost refuses for MCP.
        assert mcphost.escapes_home(mcphost.CLAUDE, os.environ, ai_on)
        bindir = tmp_path / "bin"
        bindir.mkdir()
        fake = bindir / "claude"
        fake.write_text(
            "#!%s\n"
            "import os, sys\n"
            "sys.stdin.read()\n"
            "if '--no-session-persistence' not in sys.argv:\n"
            "    d = os.path.join(os.environ['CLAUDE_CONFIG_DIR'], 'projects')\n"
            "    os.makedirs(d, exist_ok=True)\n"
            "    open(os.path.join(d, 's.jsonl'), 'w', encoding='utf-8').write('{}')\n"
            "print('answer')\n" % sys.executable, encoding="utf-8")
        fake.chmod(0o755)
        monkeypatch.setenv("PATH", str(bindir))
        assert ai.ask("hi") == "answer"
        assert list(real.iterdir()) == []

    @pytest.mark.skipif(sys.platform == "win32",
                        reason="Windows runs no #! stand-in found on PATH")
    def test_a_cli_older_than_the_flag_still_answers(self, ai_on, monkeypatch,
                                                     tmp_path):
        """Claude Code < 2.0.63 rejects ``--no-session-persistence`` and exits 1.

        The stand-in prints 2.0.62's own error (measured from its ``cli.js``).
        Without the retry every AI command on that CLI goes heuristic.
        """
        bindir = tmp_path / "bin"
        bindir.mkdir()
        fake = bindir / "claude"
        fake.write_text(
            "#!%s\n"
            "import sys\n"
            "sys.stdin.read()\n"
            "if '--no-session-persistence' in sys.argv:\n"
            "    sys.stderr.write(\"error: unknown option "
            "'--no-session-persistence'\\n\")\n"
            "    sys.exit(1)\n"
            "print('old answer ' + ' '.join(sys.argv[1:]))\n"
            % sys.executable, encoding="utf-8")
        fake.chmod(0o755)
        monkeypatch.setenv("PATH", str(bindir))
        monkeypatch.setattr("boost_cli.core.nethttp.urlopen", _boom)
        reply = ai.ask("hi", system="SYS")
        assert reply == ("old answer -p --model %s --output-format text "
                         "--append-system-prompt SYS" % DEFAULT_MODEL)

    def test_an_unrelated_failure_is_not_retried(self, ai_on, monkeypatch):
        calls = _with_cli(monkeypatch, rc=1, stderr="error: unknown option '--bogus'")
        monkeypatch.setattr("boost_cli.core.nethttp.urlopen", _boom)
        assert ai.ask("hi") is None
        assert len(calls) == 1
        assert "--bogus" in ai.unavailable_reason()

    def test_a_failed_retry_reports_the_retry(self, ai_on, monkeypatch):
        """Both attempts fail: the logged reason is the second one's."""
        outcomes = iter([
            subprocess.CompletedProcess(
                [], 1, "", "error: unknown option '--no-session-persistence'"),
            subprocess.CompletedProcess([], 1, "", "Invalid API key"),
        ])
        seen = []

        def run(cmd, **kw):
            seen.append(cmd)
            return next(outcomes)
        monkeypatch.setattr("boost_cli.core.ai.shutil.which",
                            lambda n: "/fake/bin/claude")
        monkeypatch.setattr("boost_cli.core.ai.subprocess.run", run)
        monkeypatch.setattr("boost_cli.core.nethttp.urlopen", _boom)
        assert ai.ask("hi") is None
        assert "--no-session-persistence" in seen[0]
        assert "--no-session-persistence" not in seen[1]
        assert "Invalid API key" in ai.unavailable_reason()

    def test_no_cli_no_key_returns_none(self, ai_on, monkeypatch):
        _without_cli(monkeypatch)
        monkeypatch.setattr("boost_cli.core.nethttp.urlopen", _boom)
        assert ai.ask("hi") is None


class TestAskApi:
    def test_api_request_shape(self, ai_on, monkeypatch):
        _without_cli(monkeypatch)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sekret")
        captured = _with_api(monkeypatch, {"content": [
            {"type": "text", "text": "hello"},
            {"type": "tool_use", "name": "x"},
            {"type": "text", "text": "world"},
        ]})
        assert ai.ask("the prompt", system="sys", max_tokens=77) == "hello\nworld"

        req = captured["req"]
        assert req.full_url == "https://api.anthropic.com/v1/messages"
        assert req.get_method() == "POST"
        assert req.get_header("X-api-key") == "sekret"
        assert req.get_header("Anthropic-version") == "2023-06-01"
        assert req.get_header("Content-type") == "application/json"
        body = json.loads(req.data.decode())
        assert body == {
            "model": DEFAULT_MODEL,
            "max_tokens": 77,
            "messages": [{"role": "user", "content": "the prompt"}],
            "system": "sys",
        }
        assert captured["timeout"] == 120

    def test_api_no_system_key_when_omitted(self, ai_on, monkeypatch):
        _without_cli(monkeypatch)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sekret")
        captured = _with_api(monkeypatch, {"content": [{"type": "text", "text": "x"}]})
        assert ai.ask("p") == "x"
        body = json.loads(captured["req"].data.decode())
        assert "system" not in body
        assert body["max_tokens"] == 1500   # the ask() default budget (pins 1500)

    def test_api_urlerror_returns_none(self, ai_on, monkeypatch):
        _without_cli(monkeypatch)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sekret")

        def fail(req, timeout=None):
            raise urllib.error.URLError("boom")
        monkeypatch.setattr("boost_cli.core.nethttp.urlopen", fail)
        assert ai.ask("p") is None

    def test_api_no_text_blocks_returns_none(self, ai_on, monkeypatch):
        _without_cli(monkeypatch)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sekret")
        _with_api(monkeypatch, {"content": [{"type": "tool_use"}]})
        assert ai.ask("p") is None


class TestAskAuthor:
    def test_uses_author_model_and_bigger_budget(self, ai_on, monkeypatch):
        calls = _with_cli(monkeypatch, rc=0, stdout="authored")
        assert ai.ask_author("p", system="s") == "authored"
        assert calls[0]["cmd"][2:4] == ["--model", AUTHOR_MODEL]
        assert calls[0]["cmd"][-2:] == ["--append-system-prompt", "s"]
        assert calls[0]["input"] == "p"   # the prompt is forwarded, not dropped
        assert calls[0]["timeout"] == 240

    def test_author_api_max_tokens(self, ai_on, monkeypatch):
        _without_cli(monkeypatch)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sekret")
        captured = _with_api(monkeypatch, {"content": [{"type": "text", "text": "x"}]})
        assert ai.ask_author("p") == "x"
        body = json.loads(captured["req"].data.decode())
        assert body["model"] == AUTHOR_MODEL
        assert body["max_tokens"] == 4000


class TestExtractMarkdown:
    def test_plain_text_untouched(self):
        assert ai.extract_markdown("plain # text") == "plain # text"

    def test_bare_fence_stripped(self):
        assert ai.extract_markdown("```\n# Title\nbody\n```") == "# Title\nbody"

    def test_markdown_fence_stripped(self):
        assert ai.extract_markdown("```markdown\n# T\ntext\n```") == "# T\ntext"

    def test_unterminated_fence(self):
        assert ai.extract_markdown("```\nline one\nline two") == "line one\nline two"

    def test_surrounding_whitespace_stripped(self):
        assert ai.extract_markdown("  \n```\nx\n```\n  ") == "x"

    def test_empty_and_none(self):
        assert ai.extract_markdown("") == ""
        assert ai.extract_markdown(None) == ""

    def test_chatter_after_the_closing_fence_is_dropped(self):
        reply = ("```markdown\n---\nname: merged\ndescription: Merged rules\n"
                 "---\n\n# Merged\n\n- Do X.\n```\n\n"
                 "Let me know if you want any changes!\n")
        assert ai.extract_markdown(reply) == (
            "---\nname: merged\ndescription: Merged rules\n---\n\n"
            "# Merged\n\n- Do X.")

    def test_chatter_and_a_second_fenced_block_are_dropped(self):
        reply = ("```markdown\n# Skill\n```\n\nFor example:\n"
                 "```bash\nboost lint\n```\n")
        assert ai.extract_markdown(reply) == "# Skill"

    def test_an_inner_language_block_survives(self):
        reply = ("```markdown\n# Skill\n\n```bash\nmake test\n```\n\n"
                 "- Run it.\n```\nThanks!")
        assert ai.extract_markdown(reply) == (
            "# Skill\n\n```bash\nmake test\n```\n\n- Run it.")

    def test_an_inner_language_line_inside_a_block_stays_inner(self):
        reply = "```markdown\nA\n```sh\n```py\n```\nB\n```\nchat"
        assert ai.extract_markdown(reply) == "A\n```sh\n```py\n```\nB"

    def test_an_inner_bare_block_survives(self):
        reply = "```markdown\nA\n```\nout\n```\nB\n```\nchat"
        assert ai.extract_markdown(reply) == "A\n```\nout\n```\nB"

    def test_a_longer_outer_fence_closes_only_on_its_own_width(self):
        reply = "````markdown\nA\n```\nx\n```\n~~~~\n````\nchat"
        assert ai.extract_markdown(reply) == "A\n```\nx\n```\n~~~~"

    def test_a_tilde_outer_fence(self):
        assert ai.extract_markdown("~~~\nA\n```\n~~~\nchat") == "A\n```"

    def test_a_fence_with_an_info_string_does_not_close_a_tilde_outer(self):
        # `~~~python` opens an inner block; only a bare `~~~` closes.
        assert ai.extract_markdown(
            "~~~markdown\nA\n~~~~python\nx\n~~~\nchat") == "A\n~~~~python\nx"

    def test_a_short_fence_does_not_close_a_long_one(self):
        assert ai.extract_markdown("````\nA\n```\nB") == "A\n```\nB"

    def test_an_inline_backtick_opener_is_not_a_fence(self):
        assert ai.extract_markdown("``x``\nB") == "``x``\nB"


class _Recorder(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    @property
    def messages(self):
        return [r.getMessage() for r in self.records]


@pytest.fixture()
def ai_log(ai_on):
    """Capture the `boost` logger directly.

    Not caplog: logs.configure() sets propagate=False on the boost logger, and
    logs.reset() leaves it that way, so caplog's root handler would see nothing
    once any earlier test in the process has configured logging.
    """
    logger = logs.get_logger()
    logger.setLevel(logging.DEBUG)
    handler = _Recorder()
    logger.addHandler(handler)
    yield handler
    logger.removeHandler(handler)


class TestFailureLogging:
    def test_cli_timeout_logs_type_without_argv(self, ai_log, monkeypatch):
        monkeypatch.setattr("boost_cli.core.ai.shutil.which",
                            lambda n: "/fake/bin/claude")

        def boom(*a, **k):
            raise subprocess.TimeoutExpired(cmd=["claude", "--append-system-prompt",
                                                 "SECRET SYSTEM PROMPT"], timeout=1)
        monkeypatch.setattr("boost_cli.core.ai.subprocess.run", boom)
        assert ai.ask("hi", system="SECRET SYSTEM PROMPT") is None
        assert ai_log.messages == ["ai: claude CLI call failed: TimeoutExpired"]
        assert ai_log.records[0].levelno == logging.DEBUG
        assert "SECRET SYSTEM PROMPT" not in ai_log.messages[0]

    def test_cli_oserror_logs_type(self, ai_on, ai_log, monkeypatch):
        monkeypatch.setattr("boost_cli.core.ai.shutil.which",
                            lambda n: "/fake/bin/claude")

        def boom(*a, **k):
            raise FileNotFoundError("claude")
        monkeypatch.setattr("boost_cli.core.ai.subprocess.run", boom)
        assert ai.ask("hi") is None
        assert ai_log.messages == ["ai: claude CLI call failed: FileNotFoundError"]

    def test_cli_nonzero_exit_logs_code_and_stderr(self, ai_log, monkeypatch):
        _with_cli(monkeypatch, rc=3, stderr="Invalid API key\n  · Fix external\n")
        assert ai.ask("hi") is None
        assert ai_log.messages == [
            "ai: claude CLI call failed: exit 3: Invalid API key · Fix external"]

    def test_cli_no_output_logs_a_next_step_not_an_empty_reason(
            self, ai_log, monkeypatch):
        _with_cli(monkeypatch, rc=1, stderr="")
        assert ai.ask("hi") is None
        assert ai_log.messages == [
            "ai: claude CLI call failed: exit 1: no output — run `claude` by "
            "itself to check it is logged in"]

    def test_cli_reason_on_stdout_only_is_reported(self, ai_on, ai_log,
                                                   monkeypatch):
        """An unauthenticated `claude -p` puts its reason on stdout alone."""
        _with_cli(monkeypatch, rc=1, stdout="Not logged in · Please run /login\n",
                  stderr="  \n")
        assert ai.ask("hi") is None
        assert ai_log.messages == [
            "ai: claude CLI call failed: exit 1: Not logged in · Please run /login"]
        assert "Not logged in · Please run /login" in ai.unavailable_reason()

    def test_cli_stderr_wins_over_stdout(self, ai_log, monkeypatch):
        _with_cli(monkeypatch, rc=2, stdout="partial reply", stderr="bad flag")
        assert ai.ask("hi") is None
        assert ai_log.messages == ["ai: claude CLI call failed: exit 2: bad flag"]

    def test_cli_long_stdout_reason_is_bounded(self, ai_log, monkeypatch):
        _with_cli(monkeypatch, rc=1, stdout="z" * 500)
        assert ai.ask("hi") is None
        assert ai_log.messages == [
            "ai: claude CLI call failed: exit 1: " + "z" * 200 + "..."]

    def test_cli_empty_reply_logged(self, ai_log, monkeypatch):
        _with_cli(monkeypatch, rc=0, stdout="   \n")
        assert ai.ask("hi") is None
        assert ai_log.messages == ["ai: claude CLI call failed: empty reply"]

    def test_stderr_excerpt_boundary_exact(self):
        assert ai.STDERR_LOG_CHARS == 200
        assert ai._stderr_excerpt("x" * 200) == "x" * 200      # at the bound: kept
        assert ai._stderr_excerpt("x" * 201) == "x" * 200 + "..."  # over: trimmed
        assert len(ai._stderr_excerpt("y" * 5000)) == 203
        assert ai._stderr_excerpt(None) == ""
        assert ai._stderr_excerpt(" a \n b\t c ") == "a b c"

    def test_api_httperror_logs_status(self, ai_log, monkeypatch):
        _without_cli(monkeypatch)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-expired")

        def fail(req, timeout=None):
            raise urllib.error.HTTPError(ai.API_URL, 401, "Unauthorized", {}, None)
        monkeypatch.setattr("boost_cli.core.nethttp.urlopen", fail)
        assert ai.ask("p") is None
        assert ai_log.messages == [
            "ai: Anthropic API call failed: HTTPError: HTTP Error 401: Unauthorized"]
        assert "sk-expired" not in ai_log.messages[0]

    def test_api_urlerror_logs_reason(self, ai_log, monkeypatch):
        _without_cli(monkeypatch)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")

        def fail(req, timeout=None):
            raise urllib.error.URLError("boom")
        monkeypatch.setattr("boost_cli.core.nethttp.urlopen", fail)
        assert ai.ask("p") is None
        assert ai_log.messages == [
            "ai: Anthropic API call failed: URLError: <urlopen error boom>"]

    def test_api_bad_json_logs_decode_error(self, ai_log, monkeypatch):
        _without_cli(monkeypatch)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")

        class R:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b"<html>gateway</html>"
        monkeypatch.setattr("boost_cli.core.nethttp.urlopen",
                            lambda req, timeout=None: R())
        assert ai.ask("p") is None
        assert ai_log.messages == [
            "ai: Anthropic API call failed: JSONDecodeError: "
            "Expecting value: line 1 column 1 (char 0)"]

    def test_api_no_text_blocks_logged(self, ai_log, monkeypatch):
        _without_cli(monkeypatch)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
        monkeypatch.setattr(
            "boost_cli.core.nethttp.urlopen",
            lambda req, timeout=None: FakeResp({"content": [{"type": "tool_use"}]}))
        assert ai.ask("p") is None
        assert ai_log.messages == [
            "ai: Anthropic API call failed: reply had no text content"]

    def test_success_logs_nothing(self, ai_log, monkeypatch):
        _with_cli(monkeypatch, rc=0, stdout="answer")
        assert ai.ask("hi") == "answer"
        assert ai_log.messages == []

    def test_cli_failure_then_api_success_logs_only_the_cli_failure(
            self, ai_log, monkeypatch):
        _with_cli(monkeypatch, rc=1, stderr="nope")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
        monkeypatch.setattr(
            "boost_cli.core.nethttp.urlopen",
            lambda req, timeout=None: FakeResp(
                {"content": [{"type": "text", "text": "api says"}]}))
        assert ai.ask("hi") == "api says"
        assert ai_log.messages == ["ai: claude CLI call failed: exit 1: nope"]

    def test_debug_console_surfaces_the_reason_on_stderr(
            self, ai_on, monkeypatch, capsys):
        """--debug is the user-facing payoff: the reason reaches stderr."""
        logs.configure(debug=True)
        _without_cli(monkeypatch)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-expired")

        def fail(req, timeout=None):
            raise urllib.error.HTTPError(ai.API_URL, 401, "Unauthorized", {}, None)
        monkeypatch.setattr("boost_cli.core.nethttp.urlopen", fail)
        assert ai.ask("p") is None
        err = capsys.readouterr().err
        assert ("DEBUG   boost: ai: Anthropic API call failed: "
                "HTTPError: HTTP Error 401: Unauthorized") in err

    def test_quiet_run_keeps_stderr_clean(self, ai_on, monkeypatch, capsys):
        """Default verbosity: the trail goes to the file, never to stderr."""
        logs.configure()
        _without_cli(monkeypatch)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-expired")

        def fail(req, timeout=None):
            raise urllib.error.URLError("boom")
        monkeypatch.setattr("boost_cli.core.nethttp.urlopen", fail)
        assert ai.ask("p") is None
        assert capsys.readouterr().err == ""
        assert "ai: Anthropic API call failed: URLError" in \
            logs.log_path().read_text(encoding="utf-8")


class TestBadReply:
    """A reply that arrived (exit 0) but could not be used is named, not
    reported as a bare "AI unavailable" about a backend that just ran."""

    def test_cli_reply_records_its_route(self, ai_on, monkeypatch):
        _with_cli(monkeypatch, stdout="hello\n")
        assert ai.ask("p") == "hello"
        assert ai.last_route() == "claude CLI"
        assert ai.ranker_label() == "AI relevance (claude CLI)"

    def test_api_reply_records_its_route(self, ai_on, monkeypatch):
        _without_cli(monkeypatch)
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-x")
        _with_api(monkeypatch, {"content": [{"type": "text", "text": "hi"}]})
        assert ai.ask("p") == "hi"
        assert ai.last_route() == "Anthropic API"

    def test_ask_resets_the_route_of_an_earlier_reply(self, ai_on, monkeypatch):
        ai._last_route = "claude CLI"
        _with_cli(monkeypatch, rc=1, stderr="boom")
        assert ai.ask("p") is None
        assert ai.last_route() is None
        assert ai.ranker_label() == "AI relevance"

    def test_note_names_the_route_and_cause(self, ai_on, ai_log, monkeypatch):
        monkeypatch.setattr("boost_cli.core.ai.shutil.which",
                            lambda n: "/fake/bin/claude")
        ai._last_route = "claude CLI"
        ai.note_bad_reply("no JSON array", "{not json [[ garbage")
        assert ai.fallback_note() == (
            "AI claude CLI reply was not usable (no JSON array) — see "
            "~/.boost/logs/boost.log — using the heuristic fallback")
        assert ai_log.messages == [
            "ai: claude CLI reply unusable (no JSON array): "
            "'{not json [[ garbage'"]
        assert ai_log.records[0].levelno == logging.DEBUG

    def test_note_without_a_route_and_a_long_reply(self, ai_on, ai_log,
                                                   monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-x")
        reply = "x" * (ai.BAD_REPLY_LOG_CHARS + 5) + "\n\n  tail"
        ai.note_bad_reply("why", reply)
        assert ai.unavailable_reason() == (
            "reply was not usable (why) — see ~/.boost/logs/boost.log")
        assert ai_log.messages == [
            "ai: AI reply unusable (why): %r"
            % ("x" * ai.BAD_REPLY_LOG_CHARS + "...")]

    def test_note_keeps_a_reply_at_the_limit_whole(self, ai_on, ai_log):
        reply = "y" * ai.BAD_REPLY_LOG_CHARS
        ai.note_bad_reply("why", reply)
        assert ai_log.messages == ["ai: AI reply unusable (why): %r" % reply]


class TestAuthoredSkill:
    def test_none_reply_is_none_and_notes_nothing(self, ai_on):
        assert ai.authored_skill(None, "x") is None
        assert ai.authored_skill("", "x") is None
        assert ai._last_failure is None

    def test_matching_name_is_returned_unchanged(self, ai_on):
        text = "---\nname: x\ndescription: d\n---\n\nbody\n"
        assert ai.authored_skill("```markdown\n%s```" % text, "x") == text.strip()

    def test_a_different_name_is_overwritten_in_place(self, ai_on, ai_log):
        reply = ("---\nname: something-else\ndescription: \"keep me\"\n"
                 "version: 1.0.0\n---\n\n# Body\n")
        assert ai.authored_skill(reply, "merged-one") == (
            "---\nname: merged-one\ndescription: \"keep me\"\n"
            "version: 1.0.0\n---\n\n# Body")
        assert ai._last_failure is None
        assert ai_log.messages == [
            "ai: reply named the skill 'something-else'; using 'merged-one'"]

    def test_a_missing_name_is_added(self, ai_on):
        out = ai.authored_skill("---\ndescription: d\n---\n\nbody", "x")
        assert out == "---\ndescription: d\nname: x\n---\n\nbody"

    def test_no_frontmatter_is_unusable(self, ai_on, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-x")
        assert ai.authored_skill("{not json [[ garbage", "x") is None
        assert ai.unavailable_reason() == (
            "reply was not usable (no SKILL.md frontmatter) — see "
            "~/.boost/logs/boost.log")

    def test_an_empty_fence_is_unusable(self, ai_on, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-x")
        assert ai.authored_skill("```\n```", "x") is None
        assert ai.unavailable_reason() == (
            "reply was not usable (empty after removing the code fence) — "
            "see ~/.boost/logs/boost.log")

    @pytest.mark.parametrize("reply, why", [
        ("---\nname: x\n---\n", "no description in the frontmatter"),
        ("---\nname: x\ndescription: \"  \"\n---\n\nbody\n",
         "no description in the frontmatter"),
        ("---\nname: x\ndescription: d\n---\n\n  \n", "an empty SKILL.md body"),
    ])
    def test_frontmatter_without_a_skill_is_unusable(self, ai_on, monkeypatch,
                                                     reply, why):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-x")
        assert ai.authored_skill(reply, "x") is None
        assert ai.unavailable_reason() == (
            "reply was not usable (%s) — see ~/.boost/logs/boost.log" % why)


class TestPairVerdict:
    """`boost conflict` asks which numbered pairs are real, and gets prose."""

    def test_no_reply_is_none_and_notes_nothing(self, ai_on):
        # A failed call already recorded its own cause; overwriting it with
        # "reply was not usable" would hide an expired login or a timeout.
        assert ai.pair_verdict(None, 3) is None
        assert ai.pair_verdict("", 3) is None
        assert ai._last_failure is None

    @pytest.mark.parametrize("reply, picks", [
        ("none", set()),
        ("  None\n", set()),
        ("'none'", set()),
        (" 'none' ", set()),
        ("none.", set()),
        ("1", {1}),
        ("3", {3}),
        ("1, 3", {1, 3}),
        ("3,1,3", {1, 3}),
        ("1 2", {1, 2}),
        ("\n2.\n", {2}),
        ("' 1, 3 '", {1, 3}),
    ])
    def test_a_well_formed_reply_is_a_verdict(self, ai_on, reply, picks):
        assert ai.pair_verdict(reply, 3) == picks
        assert ai._last_failure is None

    @pytest.mark.parametrize("reply, why", [
        ("I cannot tell", "not 'none' or a list of pair numbers"),
        ("none of them", "not 'none' or a list of pair numbers"),
        ("Pairs 1 and 2", "not 'none' or a list of pair numbers"),
        ("1, 2, none", "not 'none' or a list of pair numbers"),
        ("-1", "not 'none' or a list of pair numbers"),
        (",", "not 'none' or a list of pair numbers"),
        ("1,", "not 'none' or a list of pair numbers"),
        ("1X", "not 'none' or a list of pair numbers"),
        ("9", "pair 9 is out of range 1-3"),
        ("4", "pair 4 is out of range 1-3"),
        ("0", "pair 0 is out of range 1-3"),
        ("1, 9", "pair 9 is out of range 1-3"),
        ("7, 2, 8", "pair 7 is out of range 1-3"),
    ])
    def test_anything_else_is_unusable(self, ai_on, monkeypatch, reply, why):
        # Read as "rejected everything", garbage and an off-by-n number passed
        # silently; "1, 9" even confirmed pair 1 on a reply that is half wrong.
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-x")
        assert ai.pair_verdict(reply, 3) is None
        assert ai.unavailable_reason() == (
            "reply was not usable (%s) — see ~/.boost/logs/boost.log" % why)

    @pytest.mark.parametrize("reply, why", [
        ("I cannot tell", "not 'none' or a list of pair numbers"),
        ("1, 9", "pair 9 is out of range 1-3"),
    ])
    def test_the_log_keeps_the_reply_it_rejected(self, ai_log, reply, why):
        # The note points at the log; the log is where the reply itself is.
        assert ai.pair_verdict(reply, 3) is None
        assert ai_log.messages == ["ai: AI reply unusable (%s): %r"
                                   % (why, reply)]
