"""``scripts.talk_wait_task`` 的单元测试（不联网、不调用模型）。"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from scripts import talk_wait_task as waiter


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def task(status: str = "running", workflow: str = "in_progress", **extra) -> dict:
    payload = {
        "id": 417,
        "status": status,
        "workflow_status": workflow,
        "result_message_id": None,
        "last_error": None,
    }
    payload.update(extra)
    return payload


class DefaultBudgetTests(unittest.TestCase):
    """单次等待默认 1 小时检查点；超时由发起者核对活动后决定重启或停止。"""

    def test_default_wait_budget_is_one_hour_checkpoint(self) -> None:
        self.assertEqual(waiter.DEFAULT_TIMEOUT, 3600.0)
        args = waiter.build_parser().parse_args(["--task-id", "1"])
        self.assertEqual(args.timeout, 3600.0)


class TerminalTests(unittest.TestCase):
    def test_terminal_status(self) -> None:
        for status in ("succeeded", "failed", "canceled"):
            self.assertTrue(waiter.is_terminal(task(status=status)), status)

    def test_terminal_workflow(self) -> None:
        for workflow in ("submitted", "completed", "failed", "canceled"):
            self.assertTrue(waiter.is_terminal(task(workflow=workflow)), workflow)

    def test_non_terminal(self) -> None:
        self.assertFalse(waiter.is_terminal(task()))
        self.assertFalse(waiter.is_terminal({}))


class WaitTests(unittest.TestCase):
    def test_returns_immediately_when_terminal(self) -> None:
        clock = FakeClock()
        seen = []

        def fetch(task_id):
            seen.append(task_id)
            return task(status="succeeded", workflow="submitted", result_message_id=3193)

        result, elapsed = waiter.wait_for_task(
            417, fetch, interval=15, timeout=60, clock=clock, sleep=clock.sleep
        )
        self.assertEqual(seen, [417])
        self.assertEqual(result["result_message_id"], 3193)
        self.assertEqual(elapsed, 0)

    def test_polls_until_terminal(self) -> None:
        clock = FakeClock()
        responses = [task(), task(), task(status="failed", workflow="failed")]

        def fetch(_task_id):
            return responses.pop(0)

        result, elapsed = waiter.wait_for_task(
            417, fetch, interval=10, timeout=60, clock=clock, sleep=clock.sleep
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(elapsed, 20)

    def test_transient_network_error_is_retried(self) -> None:
        clock = FakeClock()
        attempts = {"n": 0}

        def fetch(_task_id):
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise OSError("connection reset")
            return task(status="succeeded")

        result, _elapsed = waiter.wait_for_task(
            417, fetch, interval=5, timeout=60, clock=clock, sleep=clock.sleep
        )
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(attempts["n"], 3)

    def test_timeout_reports_last_seen(self) -> None:
        clock = FakeClock()

        def fetch(_task_id):
            return task(status="running", workflow="in_progress")

        with self.assertRaises(waiter.WaitTimeout) as ctx:
            waiter.wait_for_task(
                417, fetch, interval=10, timeout=25, clock=clock, sleep=clock.sleep
            )
        self.assertEqual(ctx.exception.last["status"], "running")
        self.assertGreaterEqual(ctx.exception.elapsed, 25)

    def test_fatal_error_propagates_without_sleeping(self) -> None:
        clock = FakeClock()

        def fetch(_task_id):
            raise waiter.WaitError("任务不存在", code="task_unavailable")

        with self.assertRaises(waiter.WaitError) as ctx:
            waiter.wait_for_task(
                417, fetch, interval=10, timeout=60, clock=clock, sleep=clock.sleep
            )
        self.assertEqual(ctx.exception.code, "task_unavailable")
        self.assertEqual(clock.now, 0)

    def test_interval_floor(self) -> None:
        with self.assertRaises(waiter.WaitError):
            waiter.wait_for_task(417, lambda _t: task(status="succeeded"), interval=1)


class KeyTests(unittest.TestCase):
    def test_key_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "agent.key"
            path.write_text("abc123\n", encoding="utf-8")
            key, source = waiter.resolve_key(str(path), environ={})
        self.assertEqual(key, "abc123")
        self.assertIn("密钥文件", source)

    def test_environment_direct_key_wins(self) -> None:
        key, source = waiter.resolve_key(None, environ={"TALK_API_KEY": "k-1"})
        self.assertEqual(key, "k-1")
        self.assertEqual(source, "环境变量 TALK_API_KEY")

    def test_environment_key_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "agent.key"
            path.write_text("k-2", encoding="utf-8")
            key, _source = waiter.resolve_key(
                None, environ={"TALK_WAIT_KEY_FILE": str(path)}
            )
        self.assertEqual(key, "k-2")

    def test_missing_source(self) -> None:
        with self.assertRaises(waiter.WaitError) as ctx:
            waiter.resolve_key(None, environ={})
        self.assertEqual(ctx.exception.code, "key_missing")

    def test_rejects_non_ascii_or_empty(self) -> None:
        with self.assertRaises(waiter.WaitError):
            waiter.resolve_key(None, environ={"TALK_API_KEY": "中文"})
        with self.assertRaises(waiter.WaitError):
            waiter.resolve_key(None, environ={"TALK_API_KEY": "   "})


class FetchTests(unittest.TestCase):
    class _Response:
        def __init__(self, payload: dict) -> None:
            self._body = json.dumps(payload).encode("utf-8")

        def read(self) -> bytes:
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            return None

    def test_fetch_sends_api_key_and_parses(self) -> None:
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["key"] = req.get_header("X-api-key")
            captured["timeout"] = timeout
            return self._Response({"id": 417, "status": "queued"})

        with mock.patch.object(waiter.request, "urlopen", fake_urlopen):
            payload = waiter.fetch_task("http://127.0.0.1:8000/", "secret", 417)

        self.assertEqual(payload["status"], "queued")
        self.assertEqual(captured["url"], "http://127.0.0.1:8000/api/tasks/417")
        self.assertEqual(captured["key"], "secret")

    def test_fetch_404_is_fatal(self) -> None:
        def fake_urlopen(req, timeout=None):
            raise waiter.error.HTTPError(req.full_url, 404, "not found", None, io.BytesIO(b""))

        with mock.patch.object(waiter.request, "urlopen", fake_urlopen):
            with self.assertRaises(waiter.WaitError) as ctx:
                waiter.fetch_task("http://127.0.0.1:8000", "secret", 417)
        self.assertEqual(ctx.exception.code, "task_unavailable")

    def test_fetch_500_is_retryable(self) -> None:
        def fake_urlopen(req, timeout=None):
            raise waiter.error.HTTPError(req.full_url, 500, "boom", None, io.BytesIO(b""))

        with mock.patch.object(waiter.request, "urlopen", fake_urlopen):
            with self.assertRaises(OSError):
                waiter.fetch_task("http://127.0.0.1:8000", "secret", 417)


class MainTests(unittest.TestCase):
    def _run(self, argv, *, patched_fetch, timeout_error=None):
        output = io.StringIO()
        with mock.patch.object(waiter, "resolve_key", return_value=("SECRET_KEY_VALUE", "test")), \
                mock.patch.object(waiter, "fetch_task", patched_fetch), \
                redirect_stdout(output):
            code = waiter.main(argv)
        return code, output.getvalue()

    def test_done_output(self) -> None:
        code, text = self._run(
            ["--task-id", "417"],
            patched_fetch=lambda *a, **k: task(status="succeeded", workflow="submitted"),
        )
        self.assertEqual(code, 0)
        self.assertIn("TALK_TASK_DONE task=417", text)
        self.assertNotIn("SECRET_KEY_VALUE", text)

    def test_error_output(self) -> None:
        def boom(*_a, **_k):
            raise waiter.WaitError("no task", code="task_unavailable")

        code, text = self._run(["--task-id", "417"], patched_fetch=boom)
        self.assertEqual(code, 2)
        self.assertIn("TALK_TASK_ERROR", text)
        self.assertIn("task_unavailable", text)


class AttentionTests(unittest.TestCase):
    def test_second_poll_and_main_output(self):
        clock = FakeClock()
        responses = iter([task(), task(workflow="clarification_requested")])
        real_wait = waiter.wait_for_task
        def fake_wait(task_id, fetch, **kwargs):
            return real_wait(task_id, fetch, interval=5, timeout=60,
                             clock=clock, sleep=clock.sleep)
        output = io.StringIO()
        with mock.patch.object(waiter, "resolve_key", return_value=("key", "test")), \
             mock.patch.object(waiter, "fetch_task", side_effect=lambda *a, **k: next(responses)) as fetch, \
             mock.patch.object(waiter, "wait_for_task", side_effect=fake_wait), redirect_stdout(output):
            code = waiter.main(["--task-id", "417"])
        self.assertEqual(code, 3)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(output.getvalue(), "TALK_TASK_ATTENTION task=417 status=running workflow=clarification_requested reason=clarification elapsed=5s\n")

    def test_json_outcomes_and_terminal_priority(self):
        cases = [(task(workflow="clarification_requested"), 3, "attention", "clarification"),
                 (task(workflow="needs_decision"), 3, "attention", "decision"),
                 (task(status="succeeded", workflow="needs_decision"), 0, "done", None)]
        for response, expected, outcome, reason in cases:
            with self.subTest(outcome=outcome, reason=reason):
                out = io.StringIO()
                with mock.patch.object(waiter, "resolve_key", return_value=("key", "test")), \
                     mock.patch.object(waiter, "fetch_task", return_value=response), redirect_stdout(out):
                    code = waiter.main(["--task-id", "417", "--json"])
                payload = json.loads(out.getvalue())
                self.assertEqual((code, payload["outcome"], payload["reason"]), (expected, outcome, reason))
                self.assertEqual(payload["event"], outcome)

    def test_timeout_and_error_json(self):
        for exc, code, outcome in [(waiter.WaitTimeout(task_id=417, elapsed=5, last=None), 1, "timeout"),
                                    (waiter.WaitError("error"), 2, "error")]:
            out = io.StringIO()
            with mock.patch.object(waiter, "resolve_key", return_value=("key", "test")), \
                 mock.patch.object(waiter, "wait_for_task", side_effect=exc), redirect_stdout(out):
                self.assertEqual(waiter.main(["--task-id", "417", "--json"]), code)
            payload = json.loads(out.getvalue())
            self.assertEqual((payload["outcome"], payload["reason"]), (outcome, None))

    def test_usage_and_key_errors(self):
        with mock.patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(waiter.main([]), 64)
            self.assertEqual(
                waiter.main(["--task-id", "417", "--key-file", "a.key", "--member-id", "agent:antigravity-t"]),
                64,
            )
        with mock.patch.object(waiter, "resolve_key", side_effect=waiter.WaitError("missing", code="key_missing")), \
             redirect_stdout(io.StringIO()):
            self.assertEqual(waiter.main(["--task-id", "417"]), 2)


class MemberKeyAndBaseUrlTests(unittest.TestCase):
    def test_member_id_resolves_from_user_home_keys_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            keys_dir = Path(tmp) / ".talk" / "keys"
            keys_dir.mkdir(parents=True)
            (keys_dir / "agent_antigravity-t.key").write_text("agy-secret-key\n", encoding="utf-8")
            key, source = waiter.resolve_key(
                None,
                environ={"USERPROFILE": tmp},
                member_id="agent:antigravity-t",
            )
        self.assertEqual(key, "agy-secret-key")
        self.assertIn("agent:antigravity-t", source)
        self.assertNotIn("agy-secret-key", source)

    def test_member_id_falls_back_to_underscored_filename_and_talk_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            portable_home = Path(tmp) / "portable"
            portable_keys = portable_home / "data" / "keys"
            portable_keys.mkdir(parents=True)
            (portable_keys / "agent_codex_t.key").write_text("codex-portable-key", encoding="utf-8")
            user_home = Path(tmp) / "user"
            user_keys = user_home / ".talk" / "keys"
            user_keys.mkdir(parents=True)
            (user_keys / "agent_codex-t.key").write_text("codex-home-key", encoding="utf-8")
            key, _source = waiter.resolve_key(
                None,
                environ={"TALK_HOME": str(portable_home), "USERPROFILE": str(user_home)},
                member_id="agent:codex-t",
            )
        self.assertEqual(key, "codex-portable-key")

    def test_talk_keys_dir_strictly_isolates_from_user_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            isolated = Path(tmp) / "isolated-keys"
            isolated.mkdir()
            user_home = Path(tmp) / "user"
            user_keys = user_home / ".talk" / "keys"
            user_keys.mkdir(parents=True)
            (user_keys / "agent_antigravity-t.key").write_text("prod-key", encoding="utf-8")
            with self.assertRaises(waiter.WaitError) as ctx:
                waiter.resolve_key(
                    None,
                    environ={"TALK_KEYS_DIR": str(isolated), "USERPROFILE": str(user_home)},
                    member_id="agent:antigravity-t",
                )
        self.assertEqual(ctx.exception.code, "key_missing")

    def test_member_id_precedes_ambient_talk_api_key_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            keys_dir = Path(tmp) / "keys"
            keys_dir.mkdir()
            (keys_dir / "agent_antigravity-t.key").write_text("member-specific-key", encoding="utf-8")
            key, _source = waiter.resolve_key(
                None,
                environ={"TALK_KEYS_DIR": str(keys_dir), "TALK_API_KEY": "ambient-other-key"},
                member_id="agent:antigravity-t",
            )
        self.assertEqual(key, "member-specific-key")

    def test_rejects_both_key_file_and_member_id(self) -> None:
        for member in ("agent:antigravity-t", ""):
            with self.subTest(member=member):
                with self.assertRaises(waiter.WaitError) as ctx:
                    waiter.resolve_key("a.key", environ={}, member_id=member)
                self.assertEqual(ctx.exception.code, "invalid_key_args")

    def test_rejects_non_utf8_key_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.key"
            path.write_bytes(b"\xff\xfe\x00key")
            with self.assertRaises(waiter.WaitError) as ctx:
                waiter.resolve_key(str(path), environ={})
            self.assertEqual(ctx.exception.code, "key_invalid")

    def test_rejects_windows_directory_junction_keys_dir(self) -> None:
        import os
        import subprocess

        if os.name != "nt":
            self.skipTest("Windows NTFS junction guard test")
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "outside"
            outside.mkdir()
            (outside / "agent_antigravity-t.key").write_text("leaked-key", encoding="utf-8")
            junction = Path(tmp) / "keys-junction"
            res = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                self.skipTest(f"mklink /J unavailable: {res.stderr}")
            try:
                with self.assertRaises(waiter.WaitError) as ctx:
                    waiter.resolve_key(
                        None,
                        environ={"TALK_KEYS_DIR": str(junction)},
                        member_id="agent:antigravity-t",
                    )
                self.assertEqual(ctx.exception.code, "key_unsafe")
            finally:
                subprocess.run(["cmd", "/c", "rmdir", str(junction)], capture_output=True)

    def test_rejects_invalid_or_traversal_member_ids(self) -> None:
        for bad in ("", " ", "../secret", "agent:../x", "agent:a/b", "agent:a\\b", "agent:foo.", "agent:foo:", "agent:中文"):
            with self.subTest(bad=bad):
                with self.assertRaises(waiter.WaitError) as ctx:
                    waiter.resolve_key(None, environ={}, member_id=bad)
                self.assertEqual(ctx.exception.code, "invalid_member_id")

    def test_rejects_symlink_member_key_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            keys_dir = Path(tmp) / "keys"
            keys_dir.mkdir()
            target = Path(tmp) / "outside.key"
            target.write_text("leaked-key", encoding="utf-8")
            link = keys_dir / "agent_antigravity-t.key"
            try:
                link.symlink_to(target)
            except OSError:
                self.skipTest("symlink creation requires elevated privilege on this host")
            with self.assertRaises(waiter.WaitError) as ctx:
                waiter.resolve_key(None, environ={"TALK_KEYS_DIR": str(keys_dir)}, member_id="agent:antigravity-t")
        self.assertEqual(ctx.exception.code, "key_unsafe")

    def test_resolve_base_url_env_and_validation(self) -> None:
        self.assertEqual(waiter.resolve_base_url(None, environ={}), waiter.DEFAULT_BASE_URL)
        self.assertEqual(waiter.resolve_base_url(None, environ={"TALK_BASE_URL": "   "}), waiter.DEFAULT_BASE_URL)
        self.assertEqual(
            waiter.resolve_base_url(None, environ={"TALK_BASE_URL": "http://127.0.0.1:9001/"}),
            "http://127.0.0.1:9001",
        )
        self.assertEqual(
            waiter.resolve_base_url("HTTP://127.0.0.1:18080/", environ={}),
            "http://127.0.0.1:18080",
        )
        self.assertEqual(
            waiter.resolve_base_url("https://talk.local:8443/", environ={"TALK_BASE_URL": "http://127.0.0.1:9001"}),
            "https://talk.local:8443",
        )
        for bad in (
            "   ",
            "file:///etc/passwd",
            "ftp://127.0.0.1:8000",
            "http://user:pass@127.0.0.1:8000",
            "not-a-url",
            "http://[::1",
            "http://a]b:8000",
            "http://127.0.0.1:8000?a=1",
            "http://127.0.0.1:8000#frag",
            "http://127.0.0.1:8000/a\r\nX-Hdr: 1",
            "http://127.0.0.1:8000/a\tb",
            "http://127.0.0.1:8000/a b",
            "http://127.0.0.1:abc",
            "http://127.0.0.1:99999",
            "http://127.0.0.1:0",
            "http://127.0.0.1:",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(waiter.WaitError) as ctx:
                    waiter.resolve_base_url(bad, environ={})
                self.assertEqual(ctx.exception.code, "invalid_base_url")
        out = io.StringIO()
        with redirect_stdout(out):
            code = waiter.main(["--task-id", "417", "--base-url", "http://[::1"])
        self.assertEqual(code, 2)
        self.assertIn("invalid_base_url", out.getvalue())


class CodexWakeupAndDetachTests(unittest.TestCase):
    def test_resolve_codex_thread_validation_and_precedence(self) -> None:
        self.assertIsNone(waiter.resolve_codex_thread(False, None, environ={"CODEX_THREAD_ID": "abc"}))
        self.assertEqual(
            waiter.resolve_codex_thread(True, None, environ={"CODEX_THREAD_ID": "00000000-0000-7000-8000-000000000001"}),
            "00000000-0000-7000-8000-000000000001",
        )
        self.assertEqual(
            waiter.resolve_codex_thread(True, "explicit-thread", environ={"CODEX_THREAD_ID": "env-thread"}),
            "explicit-thread",
        )
        with self.assertRaises(waiter.WaitError) as ctx:
            waiter.resolve_codex_thread(True, None, environ={})
        self.assertEqual(ctx.exception.code, "codex_thread_missing")
        for bad in ("--remote=evil", "-x", "a b", "a..b", "a/b", "a\nb", "中文"):
            with self.subTest(bad=bad):
                with self.assertRaises(waiter.WaitError) as ctx:
                    waiter.resolve_codex_thread(True, bad, environ={})
                self.assertEqual(ctx.exception.code, "invalid_codex_thread")

    def test_resolve_codex_bin_precedence_and_safety(self) -> None:
        with self.assertRaises(waiter.WaitError) as ctx:
            waiter.resolve_codex_bin(None, environ={})
        self.assertEqual(ctx.exception.code, "codex_bin_missing")
        with tempfile.TemporaryDirectory() as tmp:
            desk = Path(tmp) / "codex.exe"
            desk.write_bytes(b"stub")
            bad_name = Path(tmp) / "cmd.exe"
            bad_name.write_bytes(b"stub")
            self.assertEqual(
                waiter.resolve_codex_bin(None, environ={"CODEX_APP_RUNTIME_CLI_PATH": str(desk)}),
                str(desk.resolve()),
            )
            self.assertEqual(
                waiter.resolve_codex_bin(None, environ={"PATH": tmp}),
                str(desk.resolve()),
            )
            self.assertEqual(
                waiter.resolve_codex_bin(str(desk), environ={"CODEX_APP_RUNTIME_CLI_PATH": str(bad_name)}),
                str(desk.resolve()),
            )
            with self.assertRaises(waiter.WaitError) as ctx:
                waiter.resolve_codex_bin("codex.exe", environ={})
            self.assertEqual(ctx.exception.code, "codex_bin_unsafe")
            with self.assertRaises(waiter.WaitError) as ctx:
                waiter.resolve_codex_bin(str(bad_name), environ={})
            self.assertEqual(ctx.exception.code, "codex_bin_unsafe")
            # Non-existent disallowed basename must reject as unsafe before touching filesystem
            with self.assertRaises(waiter.WaitError) as ctx:
                waiter.resolve_codex_bin(str(Path(tmp) / "missing" / "evil.exe"), environ={})
            self.assertEqual(ctx.exception.code, "codex_bin_unsafe")
            with self.assertRaises(waiter.WaitError) as ctx:
                waiter.resolve_codex_bin(str(Path(tmp) / "missing" / "codex.exe"), environ={})
            self.assertEqual(ctx.exception.code, "codex_bin_missing")
            link = Path(tmp) / "symlink-dir"
            link.mkdir()
            sym = link / "codex.exe"
            try:
                sym.symlink_to(desk)
            except OSError:
                sym = None
            if sym is not None:
                with self.assertRaises(waiter.WaitError) as ctx:
                    waiter.resolve_codex_bin(str(sym), environ={})
                self.assertEqual(ctx.exception.code, "codex_bin_unsafe")

    def test_format_codex_wakeup_message_sanitizes_cmd_metachars(self) -> None:
        msg = waiter.format_codex_wakeup_message(
            "done",
            417,
            'TALK_TASK_DONE task=417 status=succeeded &|<>^%!"()\r\nnext',
        )
        for forbidden in ("&", "|", "<", ">", "^", "%", "!", '"', "(", ")", "\r", "\n"):
            self.assertNotIn(forbidden, msg)
        self.assertIn("TALK_TASK_DONE task=417", msg)
        self.assertLessEqual(len(msg), 420)

    def test_notify_codex_queue_never_passes_resume_and_handles_failures(self) -> None:
        captured = {}

        def fake_run(argv, **kwargs):
            captured["argv"] = argv
            captured["kwargs"] = kwargs
            return mock.Mock(returncode=0)

        with mock.patch.object(waiter.subprocess, "run", side_effect=fake_run):
            ok, err = waiter.notify_codex_queue("C:/codex.exe", "thr-1", "hello")
        self.assertTrue(ok)
        self.assertEqual(err, "")
        self.assertEqual(captured["argv"], ["C:/codex.exe", "queue", "--thread", "thr-1", "--message", "hello"])
        self.assertNotIn("--resume", captured["argv"])
        self.assertFalse(captured["kwargs"]["shell"])

        with mock.patch.object(waiter.subprocess, "run", return_value=mock.Mock(returncode=1)):
            ok, err = waiter.notify_codex_queue("C:/codex.exe", "thr-1", "hello")
        self.assertEqual((ok, err), (False, "codex_queue_exit_1"))

        with mock.patch.object(waiter.subprocess, "run", side_effect=waiter.subprocess.TimeoutExpired(["codex"], 5)):
            ok, err = waiter.notify_codex_queue("C:/codex.exe", "thr-1", "hello")
        self.assertEqual((ok, err), (False, "codex_queue_timeout"))

    def test_main_notifies_codex_on_done_attention_timeout_and_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            codex_bin = Path(tmp) / "codex.exe"
            codex_bin.write_bytes(b"stub")
            cases = [
                ("done", lambda *a, **k: (task(status="succeeded", workflow="submitted"), 5.0), 0),
                ("attention", lambda *a, **k: (task(workflow="clarification_requested"), 5.0), 3),
                ("timeout", mock.Mock(side_effect=waiter.WaitTimeout(task_id=417, elapsed=60, last=None)), 1),
                ("error", mock.Mock(side_effect=waiter.WaitError("gone", code="task_unavailable")), 2),
            ]
            for label, wait_effect, expected_code in cases:
                with self.subTest(label=label):
                    out = io.StringIO()
                    with mock.patch.object(waiter, "resolve_key", return_value=("SECRET_KEY", "test")), \
                         mock.patch.object(waiter, "wait_for_task", side_effect=wait_effect), \
                         mock.patch.object(waiter, "notify_codex_queue", return_value=(True, "")) as notify, \
                         redirect_stdout(out):
                        code = waiter.main([
                            "--task-id", "417",
                            "--notify-codex-thread", "thr-123",
                            "--codex-bin", str(codex_bin),
                        ])
                    self.assertEqual(code, expected_code)
                    notify.assert_called_once()
                    called_bin, called_thread, called_msg = notify.call_args.args
                    self.assertEqual(called_bin, str(codex_bin.resolve()))
                    self.assertEqual(called_thread, "thr-123")
                    self.assertNotIn("SECRET_KEY", called_msg)

    def test_detach_requires_notify_and_checks_sandbox_and_preflight(self) -> None:
        out = io.StringIO()
        with mock.patch.object(waiter, "resolve_key", return_value=("SECRET_KEY", "test")), redirect_stdout(out):
            code = waiter.main(["--task-id", "417", "--detach"])
        self.assertEqual(code, 2)
        self.assertIn("detach_requires_notify", out.getvalue())

        with tempfile.TemporaryDirectory() as tmp:
            codex_bin = Path(tmp) / "codex.exe"
            codex_bin.write_bytes(b"stub")

            # 1) Sandbox network disabled detected before spawning detached child
            out = io.StringIO()
            with mock.patch.dict("os.environ", {"CODEX_SANDBOX_NETWORK_DISABLED": "1"}, clear=False), \
                 mock.patch.object(waiter, "resolve_key", return_value=("SECRET_KEY", "test")), \
                 mock.patch.object(waiter, "fetch_task", side_effect=OSError("WinError 10013")), \
                 mock.patch.object(waiter, "spawn_detached_waiter") as spawn, \
                 redirect_stdout(out):
                code = waiter.main([
                    "--task-id", "417", "--detach",
                    "--notify-codex-thread", "thr-123", "--codex-bin", str(codex_bin),
                ])
            self.assertEqual(code, 2)
            self.assertIn("sandbox_network_disabled", out.getvalue())
            spawn.assert_not_called()

            # 2) Already terminal during preflight: returns immediately without spawning or duplicate queue push
            out = io.StringIO()
            with mock.patch.object(waiter, "resolve_key", return_value=("SECRET_KEY", "test")), \
                 mock.patch.object(waiter, "fetch_task", return_value=task(status="succeeded", workflow="submitted")), \
                 mock.patch.object(waiter, "spawn_detached_waiter") as spawn, \
                 mock.patch.object(waiter, "notify_codex_queue") as notify, \
                 redirect_stdout(out):
                code = waiter.main([
                    "--task-id", "417", "--detach",
                    "--notify-codex-thread", "thr-123", "--codex-bin", str(codex_bin),
                ])
            self.assertEqual(code, 0)
            self.assertIn("TALK_TASK_DONE task=417", out.getvalue())
            spawn.assert_not_called()
            notify.assert_not_called()

            # 3) Running task spawns detached watcher without --detach and without leaking key in argv
            out = io.StringIO()
            with mock.patch.object(waiter, "resolve_key", return_value=("SECRET_KEY", "test")), \
                 mock.patch.object(waiter, "fetch_task", return_value=task(status="running", workflow="in_progress")), \
                 mock.patch.object(waiter, "spawn_detached_waiter", return_value=54321) as spawn, \
                 redirect_stdout(out):
                code = waiter.main([
                    "--task-id", "417", "--detach", "--json",
                    "--member-id", "agent:codex-t",
                    "--notify-codex-thread", "thr-123", "--codex-bin", str(codex_bin),
                ])
            self.assertEqual(code, 0)
            payload = json.loads(out.getvalue())
            self.assertEqual((payload["outcome"], payload["pid"], payload["thread"]), ("detached", 54321, "thr-123"))
            child_argv = spawn.call_args.args[0]
            self.assertNotIn("--detach", child_argv)
            self.assertIn("--notify-codex-thread", child_argv)
            self.assertIn("--member-id", child_argv)
            self.assertNotIn("SECRET_KEY", " ".join(child_argv))

    def test_empty_key_file_does_not_fallback_or_detach_with_cwd(self) -> None:
        with self.assertRaises(waiter.WaitError) as ctx:
            waiter.resolve_key("", environ={"TALK_API_KEY": "env-key"})
        self.assertEqual(ctx.exception.code, "key_missing")
        with tempfile.TemporaryDirectory() as tmp:
            codex_bin = Path(tmp) / "codex.exe"
            codex_bin.write_bytes(b"stub")
            out = io.StringIO()
            with mock.patch.dict("os.environ", {"TALK_API_KEY": "env-key"}, clear=False), \
                 mock.patch.object(waiter, "spawn_detached_waiter") as spawn, \
                 redirect_stdout(out):
                rc = waiter.main([
                    "--task-id", "417", "--key-file", "", "--detach",
                    "--notify-codex-thread", "thr-123", "--codex-bin", str(codex_bin),
                ])
        self.assertEqual(rc, 2)
        self.assertIn("key_missing", out.getvalue())
        spawn.assert_not_called()

    def test_numeric_argument_validation(self) -> None:
        for bad_args, code_name in (
            (["--task-id", "0"], "invalid_task_id"),
            (["--task-id", "1", "--interval", "1"], "invalid_interval"),
            (["--task-id", "1", "--timeout", "0"], "invalid_timeout"),
            (["--task-id", "1", "--timeout", "nan"], "invalid_timeout"),
            (["--task-id", "1", "--request-timeout", "-1"], "invalid_request_timeout"),
        ):
            with self.subTest(bad_args=bad_args):
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = waiter.main(bad_args)
                self.assertEqual(rc, 2)
                self.assertIn(code_name, out.getvalue())
        with self.assertRaises(waiter.WaitError) as ctx:
            waiter.wait_for_task(1, lambda _t: task(), interval=float("nan"))
        self.assertEqual(ctx.exception.code, "invalid_interval")
        with self.assertRaises(waiter.WaitError) as ctx:
            waiter.wait_for_task(1, lambda _t: task(), timeout=float("nan"))
        self.assertEqual(ctx.exception.code, "invalid_timeout")


if __name__ == "__main__":
    unittest.main()
