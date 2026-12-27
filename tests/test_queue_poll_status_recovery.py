"""真实bridge查询断连后的状态恢复；隔离假客户端，不调用模型/生产API。"""
import asyncio
import contextlib
import io
import os
import tempfile
import unittest
import httpx
from pathlib import Path
from unittest.mock import patch

from bridges import cli_bridge
from bridges import runtime_diagnostics as runtime_diag


class QueuePollStatusRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def scenario(self, *, managed=True, query_failure=True, fail_error=False,
                       fail_recovery=False, heartbeat_interval=60, worker=None, log_root=None, query_exception=None, query_failures=1):
        reports, attempts, clients = [], [], []
        finished = asyncio.Event()
        error_seen = False
        error_failed = False
        recovery_failed = False

        class Client:
            def __init__(self, *args, **kwargs):
                self.calls = 0
                self.closed = False
                clients.append(self)

            async def register(self, *args, **kwargs):
                pass

            def on_message(self, callback):
                return callback

            async def emit(self, payload):
                nonlocal error_seen, error_failed, recovery_failed
                attempts.append(dict(payload))
                if payload['status'] == 'error':
                    error_seen = True
                    if fail_error and not error_failed:
                        error_failed = True
                        raise OSError('private report failure fixture')
                if payload['status'] == 'idle' and error_seen and fail_recovery and not recovery_failed:
                    recovery_failed = True
                    raise OSError('private recovery failure fixture')
                reports.append(dict(payload))

            async def _request_json(self, method, path, *, json_body):
                assert (method, path) == ('PUT', '/api/instances/ins-status-test')
                await self.emit(json_body)

            async def report_instance_status(self, instance_id, **kwargs):
                await self.emit(kwargs)

            async def requeue_expired_tasks(self):
                return []

            async def list_tasks(self, **kwargs):
                self.calls += 1
                if query_failure and self.calls <= query_failures:
                    raise query_exception or ValueError('private query failure fixture')
                if self.calls >= query_failures+3:
                    finished.set()
                return []

            async def run(self):
                await asyncio.wait_for(finished.wait(), timeout=1)
                await asyncio.sleep(.035)

            async def close(self):
                self.closed = True

        async def controlled_worker(**kwargs):
            await worker(**kwargs)
            finished.set()
            await asyncio.Event().wait()

        args = cli_bridge.build_parser().parse_args([
            '--key', 'fixture-key', '--command', 'unused-fixture-command',
            '--name', 'status-fixture', '--instance-id', 'ins-status-test',
            '--task-poll-interval', '.005',
            *(['--disable-runtime-logs'] if log_root is None else ['--runtime-log-dir', str(log_root)]),
            *(['--launch-id', 'launch-status-test', '--project-id', 'prj-status-test'] if managed else []),
        ])
        output = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ))
            stack.enter_context(patch('TALK.client.TalkClient', Client))
            stack.enter_context(patch.object(cli_bridge, 'MANAGED_INSTANCE_HEARTBEAT_INTERVAL', heartbeat_interval))
            stack.enter_context(contextlib.redirect_stdout(output))
            stack.enter_context(contextlib.redirect_stderr(output))
            if worker:
                stack.enter_context(patch.object(cli_bridge, 'run_task_queue_worker', controlled_worker))
            await cli_bridge.run_bridge(args)
            count = len(attempts)
            await asyncio.sleep(.015)
            self.assertEqual(len(attempts), count, '退出后不得继续上报旧状态')
        self.assertTrue(clients[0].closed)
        self.assertEqual(reports[-1]['status'], 'offline')
        self.assertNotIn('private report failure fixture', output.getvalue())
        self.assertNotIn('private recovery failure fixture', output.getvalue())
        return reports, attempts

    async def test_managed_real_query_recovery_clears_error_and_heartbeat_stays_idle(self):
        reports, _ = await self.scenario(heartbeat_interval=.005)
        states = [row['status'] for row in reports]
        error = states.index('error')
        self.assertTrue(all(state == 'idle' for state in states[error + 1:-1]), states)
        self.assertIn('idle', states[error + 1:-1])
        for row in reports[error + 1:-1]:
            self.assertIsNone(row['current_task_id'])
            self.assertIsNone(row['last_error'])
            self.assertEqual((row['project_id'], row['launch_id']), ('prj-status-test', 'launch-status-test'))

    async def test_unmanaged_real_query_recovery_keeps_event_only_reporting(self):
        reports, _ = await self.scenario(managed=False)
        self.assertEqual([row['status'] for row in reports], ['idle', 'error', 'idle', 'offline'])

    async def test_deepseek_observed_read_timeout_recovers_without_exiting_worker(self):
        reports,_=await self.scenario(query_exception=httpx.ReadTimeout('fixture read timeout'))
        self.assertEqual([row['status'] for row in reports],['idle','offline'])

    async def test_three_consecutive_transport_failures_report_then_clear_error(self):
        reports,_=await self.scenario(query_exception=httpx.ReadTimeout('fixture read timeout'),query_failures=3)
        self.assertEqual([row['status'] for row in reports],['idle','error','idle','offline'])
        self.assertIn('ReadTimeout',reports[1]['last_error'])
        self.assertIsNone(reports[2]['last_error'])

    async def test_unmanaged_transport_failure_keeps_immediate_error(self):
        reports,_=await self.scenario(managed=False,query_exception=ConnectionError('fixture offline'))
        self.assertEqual([row['status'] for row in reports],['idle','error','idle','offline'])

    async def test_query_error_report_failure_does_not_kill_recovery_without_logs(self):
        reports, attempts = await self.scenario(fail_error=True)
        self.assertIn('error', [row['status'] for row in attempts])
        self.assertEqual([row['status'] for row in reports], ['idle', 'idle', 'offline'])

    async def test_recovery_report_failure_retries_on_next_successful_query(self):
        reports, attempts = await self.scenario(fail_recovery=True)
        self.assertEqual([row['status'] for row in attempts], ['idle', 'error', 'idle', 'idle', 'offline'])
        self.assertEqual([row['status'] for row in reports], ['idle', 'error', 'idle', 'offline'])

    async def test_successful_idle_polls_do_not_add_status_requests(self):
        reports, _ = await self.scenario(query_failure=False)
        self.assertEqual([row['status'] for row in reports], ['idle', 'offline'])

    async def test_query_failure_does_not_overwrite_busy_task(self):
        async def worker(*, run_lock, report_status, report_query_error, recover_query_error, **kwargs):
            async with run_lock:
                await report_status('busy', current_task_id='42')
                await report_query_error('query disconnected')
                await recover_query_error()
        reports, _ = await self.scenario(worker=worker)
        self.assertEqual([row['status'] for row in reports], ['idle', 'busy', 'offline'])
        self.assertEqual(reports[1]['current_task_id'], '42')

    async def test_query_success_cannot_clear_execution_error_without_task_id(self):
        async def worker(*, report_status, report_query_error, recover_query_error, **kwargs):
            await report_status('error', last_error='execution failed')
            await report_query_error('query disconnected')
            await recover_query_error()
        reports, _ = await self.scenario(worker=worker)
        self.assertEqual([row['status'] for row in reports], ['idle', 'error', 'offline'])
        self.assertEqual(reports[1]['last_error'], 'execution failed')

    async def test_later_task_status_invalidates_pending_query_recovery(self):
        async def worker(*, report_status, report_query_error, recover_query_error, **kwargs):
            await report_query_error('query disconnected')
            await report_status('busy', current_task_id='42')
            self.assertTrue(await recover_query_error())
        reports, _ = await self.scenario(worker=worker)
        self.assertEqual([row['status'] for row in reports], ['idle', 'error', 'busy', 'offline'])

    async def test_recovery_waits_for_lock_holder_before_reporting_idle(self):
        async def worker(*, run_lock, report_query_error, recover_query_error, **kwargs):
            await report_query_error('query disconnected')
            async with run_lock:
                self.assertFalse(await recover_query_error())
            self.assertTrue(await recover_query_error())
            self.assertTrue(await recover_query_error())
        reports, _ = await self.scenario(worker=worker)
        self.assertEqual([row['status'] for row in reports], ['idle', 'error', 'idle', 'offline'])

    async def test_matching_error_text_from_another_report_keeps_its_error(self):
        async def worker(*, report_status, report_query_error, recover_query_error, **kwargs):
            await report_query_error('same error text')
            await report_status('error', last_error='same error text')
            self.assertTrue(await recover_query_error())
        reports, _ = await self.scenario(worker=worker)
        self.assertEqual([row['status'] for row in reports], ['idle', 'error', 'error', 'offline'])
        self.assertEqual(reports[2]['last_error'], 'same error text')

    async def test_repeated_query_errors_update_then_recover_once(self):
        async def worker(*, report_query_error, recover_query_error, **kwargs):
            await report_query_error('first failure')
            await report_query_error('second failure')
            self.assertTrue(await recover_query_error())
            self.assertTrue(await recover_query_error())
        reports, _ = await self.scenario(worker=worker)
        self.assertEqual([row['status'] for row in reports], ['idle', 'error', 'error', 'idle', 'offline'])
        self.assertEqual(reports[2]['last_error'], 'second failure')

    async def test_offline_report_invalidates_pending_query_recovery(self):
        async def worker(*, report_status, report_query_error, recover_query_error, **kwargs):
            await report_query_error('query disconnected')
            await report_status('offline')
            self.assertTrue(await recover_query_error())
        reports, _ = await self.scenario(worker=worker)
        self.assertEqual([row['status'] for row in reports], ['idle', 'error', 'offline', 'offline'])

    async def test_canceled_recovery_releases_lock_and_cannot_revive_offline(self):
        async def worker(*, client, report_status, report_query_error, recover_query_error, **kwargs):
            await report_query_error('query disconnected')
            original = client._request_json
            entered = asyncio.Event()
            async def block(method, path, *, json_body):
                entered.set()
                await asyncio.Event().wait()
            client._request_json = block
            recovery = asyncio.create_task(recover_query_error())
            await asyncio.wait_for(entered.wait(), timeout=1)
            recovery.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await recovery
            client._request_json = original
            await report_status('offline')
            self.assertTrue(await recover_query_error())
        reports, _ = await self.scenario(worker=worker)
        self.assertEqual([row['status'] for row in reports], ['idle', 'error', 'offline', 'offline'])

    async def test_failed_recovery_status_is_not_another_query_failure(self):
        with tempfile.TemporaryDirectory(prefix='queue-status-recovery-') as directory:
            root = Path(directory) / 'runtime'
            await self.scenario(fail_recovery=True, log_root=root)
            records = runtime_diag.query_records(root, limit=200)['records']
            recovered = [row for row in records if row['event'] == 'queue_poll_recovered']
            self.assertEqual(len(recovered), 1)
            self.assertEqual(recovered[0]['extra']['queue_poll']['recovered_failures'], 1)
            self.assertEqual(sum(row['event'] == 'queue_worker_exception' for row in records), 1)
            self.assertEqual(sum(row['stage'] == 'queue_poll_status_recovery' for row in records), 1)


class WorkerAndMessageStatusRecoveryTests(unittest.IsolatedAsyncioTestCase):
    """覆盖任务预检重试、毒任务达限、任务消失、非查询异常、执行会话与受管单条消息失败的状态恢复。"""

    async def _run_managed_bridge(
        self,
        *,
        client_factory,
        extra_args=(),
        heartbeat_interval=0.005,
        patches=(),
    ):
        args = cli_bridge.build_parser().parse_args([
            '--key', 'fixture-key',
            '--command', 'unused-fixture-command',
            '--name', 'helium-fixture',
            '--instance-id', 'ins-helium-test',
            '--task-poll-interval', '.005',
            '--task-preflight-max-attempts', '3',
            '--disable-runtime-logs',
            '--launch-id', 'launch-helium-test',
            '--project-id', 'prj-helium-test',
            *extra_args,
        ])
        output = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ))
            stack.enter_context(patch('TALK.client.TalkClient', client_factory))
            stack.enter_context(patch.object(cli_bridge, 'MANAGED_INSTANCE_HEARTBEAT_INTERVAL', heartbeat_interval))
            stack.enter_context(contextlib.redirect_stdout(output))
            stack.enter_context(contextlib.redirect_stderr(output))
            for cm in patches:
                stack.enter_context(cm)
            await cli_bridge.run_bridge(args)
        return output.getvalue()

    async def test_preflight_attempt_failure_then_real_claim_execution_and_idle_heartbeats(self):
        """复现 Helium #895：第 1 次预检失败报 error，第 2 次真实领取执行立即切 busy，完成后切 idle 并持续心跳。"""
        reports = []
        finished = asyncio.Event()
        completed = []
        sent = []
        preflight_calls = 0

        class Client:
            def __init__(self, *args, **kwargs):
                self.polls = 0
                self.closed = False

            async def register(self, *args, **kwargs):
                pass

            def on_message(self, callback):
                return callback

            async def _request_json(self, method, path, *, json_body):
                assert (method, path) == ('PUT', '/api/instances/ins-helium-test')
                reports.append(dict(json_body))
                if completed and sum(r['status'] == 'idle' for r in reports[1:]) >= 2:
                    finished.set()

            async def requeue_expired_tasks(self):
                return []

            async def list_tasks(self, **kwargs):
                self.polls += 1
                if completed:
                    return []
                return [{'id': 895, 'workflow_status': 'assigned', 'created_by': 'human:bobo', 'hall_group_id': 'group:task-895', 'content': 'fix bug'}]

            async def claim_task(self, task_id, *, instance_id=None, lease_seconds=120):
                return {'id': task_id, 'created_by': 'human:bobo', 'hall_group_id': 'group:task-895', 'content': 'fix bug', 'claim_token': 'lease-895'}

            async def heartbeat_task(self, *args, **kwargs):
                return {}

            async def send_text(self, text, to=None, group_id=None):
                sent.append(text)
                return {'id': 901}

            async def complete_task(self, task_id, **kwargs):
                completed.append((task_id, kwargs))
                return {'id': task_id, 'status': kwargs['status']}

            async def run(self):
                await asyncio.wait_for(finished.wait(), timeout=2)

            async def close(self):
                self.closed = True

        async def fake_prepare(task, **kwargs):
            nonlocal preflight_calls
            preflight_calls += 1
            if preflight_calls == 1:
                raise cli_bridge.TaskPreflightError('task preflight did not return a valid TALK_TASK_PREFLIGHT decision')
            return task, None, False

        async def fake_run_cli(command, prompt, *, cwd, timeout, prompt_transport='stdin'):
            await asyncio.sleep(0.015)
            return cli_bridge.CliRunResult(returncode=0, stdout='done', stderr='')

        await self._run_managed_bridge(
            client_factory=Client,
            patches=(
                patch.object(cli_bridge, '_prepare_task_before_claim', fake_prepare),
                patch.object(cli_bridge, 'run_cli_command', fake_run_cli),
            ),
        )
        statuses = [row['status'] for row in reports]
        self.assertEqual(statuses[0], 'idle')
        err_idx = statuses.index('error')
        self.assertIn('task 895 preflight attempt 1/3 failed', reports[err_idx]['last_error'])
        busy_idx = statuses.index('busy', err_idx + 1)
        self.assertEqual(reports[busy_idx]['current_task_id'], '895')
        self.assertIsNone(reports[busy_idx]['last_error'])
        post_busy = reports[busy_idx + 1:-1]
        self.assertTrue(any(row['status'] == 'idle' for row in post_busy), statuses)
        self.assertFalse(any(row['status'] == 'error' for row in post_busy), statuses)
        for row in post_busy:
            if row['status'] == 'idle':
                self.assertIsNone(row['current_task_id'])
                self.assertIsNone(row['last_error'])
        self.assertEqual(statuses[-1], 'offline')

    async def test_preflight_failure_recovers_on_non_claiming_success_poison_limit_and_disappeared_task(self):
        """覆盖预检失败后的 3 类非领取收敛路径：澄清/非领取返回、毒任务达限失败、任务中途消失。"""
        for mode in ('non_claiming', 'poison_limit', 'disappeared'):
            with self.subTest(mode=mode):
                reports = []
                finished = asyncio.Event()
                completed = []
                calls = 0

                class Client:
                    def __init__(self, *args, **kwargs):
                        self.polls = 0

                    async def register(self, *args, **kwargs):
                        pass

                    def on_message(self, callback):
                        return callback

                    async def _request_json(self, method, path, *, json_body):
                        reports.append(dict(json_body))
                        statuses = [r['status'] for r in reports]
                        if 'error' in statuses:
                            after_err = statuses[statuses.index('error') + 1:]
                            if after_err.count('idle') >= 2:
                                finished.set()

                    async def requeue_expired_tasks(self):
                        return []

                    async def list_tasks(self, **kwargs):
                        self.polls += 1
                        if mode == 'disappeared' and self.polls >= 2:
                            return []
                        if completed or (mode == 'non_claiming' and calls >= 2):
                            return []
                        return [{'id': 77, 'workflow_status': 'assigned', 'created_by': 'human:bobo', 'hall_group_id': 'group:task-77'}]

                    async def accept_task(self, task_id):
                        return {'id': task_id, 'workflow_status': 'accepted'}

                    async def claim_task(self, task_id, *, instance_id=None, lease_seconds=120):
                        return {'id': task_id, 'claim_token': 'lease-77', 'created_by': 'human:bobo', 'hall_group_id': 'group:task-77'}

                    async def send_text(self, text, to=None, group_id=None):
                        return {'id': 78}

                    async def complete_task(self, task_id, **kwargs):
                        completed.append((task_id, kwargs))
                        return {'id': task_id, 'status': kwargs['status']}

                    async def run(self):
                        await asyncio.wait_for(finished.wait(), timeout=2)

                    async def close(self):
                        pass

                async def fake_handle(task, **kwargs):
                    nonlocal calls
                    calls += 1
                    if mode == 'non_claiming' and calls >= 2:
                        return False
                    raise cli_bridge.TaskPreflightError(f'bad preflight #{calls}')

                await self._run_managed_bridge(
                    client_factory=Client,
                    patches=(patch.object(cli_bridge, 'handle_queued_task', fake_handle),),
                )
                statuses = [row['status'] for row in reports]
                self.assertIn('error', statuses)
                last_err_idx = len(statuses) - 1 - statuses[::-1].index('error')
                after = reports[last_err_idx + 1:-1]
                self.assertGreaterEqual(len(after), 2)
                self.assertTrue(all(r['status'] == 'idle' and r['last_error'] is None for r in after), after)
                self.assertEqual(statuses[-1], 'offline')
                if mode == 'poison_limit':
                    self.assertEqual(len(completed), 1)
                    self.assertEqual(completed[0][1]['status'], 'failed')

    async def test_non_query_worker_exception_recovers_including_failed_error_and_recovery_puts(self):
        """非查询任务队列异常（如 claim/complete 瞬时失败）须在下一轮健康轮询恢复 idle，且能容忍状态上报瞬时失败。"""
        for fail_error, fail_recovery in ((False, False), (True, False), (False, True)):
            with self.subTest(fail_error=fail_error, fail_recovery=fail_recovery):
                reports = []
                attempts = []
                finished = asyncio.Event()
                error_seen = False
                failed_err_once = False
                failed_rec_once = False
                calls = 0

                class Client:
                    def __init__(self, *args, **kwargs):
                        self.polls = 0

                    async def register(self, *args, **kwargs):
                        pass

                    def on_message(self, callback):
                        return callback

                    async def _request_json(self, method, path, *, json_body):
                        nonlocal error_seen, failed_err_once, failed_rec_once
                        attempts.append(dict(json_body))
                        if json_body['status'] == 'error':
                            error_seen = True
                            if fail_error and not failed_err_once:
                                failed_err_once = True
                                raise OSError('transient worker error put failure')
                        if json_body['status'] == 'idle' and error_seen and fail_recovery and not failed_rec_once:
                            failed_rec_once = True
                            raise OSError('transient worker recovery put failure')
                        reports.append(dict(json_body))
                        if error_seen and any(r['status'] == 'idle' for r in reports[1:]):
                            finished.set()

                    async def requeue_expired_tasks(self):
                        return []

                    async def list_tasks(self, **kwargs):
                        self.polls += 1
                        if calls >= 1:
                            return []
                        return [{'id': 88, 'workflow_status': 'assigned'}]

                    async def run(self):
                        await asyncio.wait_for(finished.wait(), timeout=2)

                    async def close(self):
                        pass

                async def boom_once(task, **kwargs):
                    nonlocal calls
                    calls += 1
                    raise RuntimeError('transient claim 503')

                # 使用 60s 长心跳间隔，确保 fail_recovery 真正由 worker 下一轮轮询重试而非短心跳掩盖。
                await self._run_managed_bridge(
                    client_factory=Client,
                    heartbeat_interval=60,
                    patches=(patch.object(cli_bridge, 'handle_queued_task', boom_once),),
                )
                attempt_states = [row['status'] for row in attempts]
                report_states = [row['status'] for row in reports]
                if fail_error:
                    self.assertEqual(attempt_states, ['idle', 'error', 'idle', 'offline'])
                    self.assertEqual(report_states, ['idle', 'idle', 'offline'])
                elif fail_recovery:
                    self.assertEqual(attempt_states, ['idle', 'error', 'idle', 'idle', 'offline'])
                    self.assertEqual(report_states, ['idle', 'error', 'idle', 'offline'])
                else:
                    self.assertEqual(attempt_states, ['idle', 'error', 'idle', 'offline'])
                    self.assertEqual(report_states, ['idle', 'error', 'idle', 'offline'])
                self.assertIsNone(reports[-2]['last_error'])

    async def test_managed_chat_message_failure_returns_idle_preserving_last_error_until_next_success(self):
        """受管 bridge 单条聊天消息失败（非 0 退出与未捕获异常）不把角色永久锁死在 error，保留 last_error 直至下次成功清空。"""
        for mode in ('cli_nonzero', 'raised_exception'):
            with self.subTest(mode=mode):
                reports = []
                msg1_done = False
                msg2_started = False
                post_msg1_heartbeats = []
                post_msg1_ready = asyncio.Event()
                msg2_done = False
                post_msg2_ready = asyncio.Event()
                msg_calls = 0
                raised_in_msg1 = False

                class Client:
                    def __init__(self, *args, **kwargs):
                        self.callback = None
                        self.replies = []

                    async def register(self, *args, **kwargs):
                        pass

                    def on_message(self, callback):
                        self.callback = callback
                        return callback

                    async def _request_json(self, method, path, *, json_body):
                        row = dict(json_body)
                        reports.append(row)
                        if msg1_done and not msg2_started:
                            post_msg1_heartbeats.append(row)
                            if len(post_msg1_heartbeats) >= 2:
                                post_msg1_ready.set()
                        elif msg2_done and row['status'] == 'idle' and row['last_error'] is None:
                            post_msg2_ready.set()

                    async def reply(self, message_id, *, text, to=None, group_id=None):
                        self.replies.append((message_id, text))
                        return {'id': message_id + 100}

                    async def get_group(self, group_id):
                        return {'members': [{'member_id': 'human:bobo'}, {'member_id': 'agent:helium-fixture'}]}

                    async def run(self):
                        nonlocal msg1_done, msg2_started, msg2_done, raised_in_msg1
                        msg1 = {'id': 501, 'from': 'human:bobo', 'to': ['agent:helium-fixture'], 'group_id': 'group:lab', 'type': 'text', 'content': '@agent:helium-fixture hi'}
                        if mode == 'raised_exception':
                            try:
                                await self.callback(msg1)
                            except RuntimeError:
                                raised_in_msg1 = True
                        else:
                            await self.callback(msg1)
                        msg1_done = True
                        await asyncio.wait_for(post_msg1_ready.wait(), timeout=2)
                        msg2_started = True
                        msg2 = {'id': 502, 'from': 'human:bobo', 'to': ['agent:helium-fixture'], 'group_id': 'group:lab', 'type': 'text', 'content': '@agent:helium-fixture ok'}
                        await self.callback(msg2)
                        msg2_done = True
                        await asyncio.wait_for(post_msg2_ready.wait(), timeout=2)

                    async def close(self):
                        pass

                async def fake_cli(command, prompt, *, cwd, timeout, prompt_transport='stdin'):
                    nonlocal msg_calls
                    msg_calls += 1
                    if msg_calls == 1:
                        if mode == 'raised_exception':
                            raise RuntimeError('transient cli crash')
                        return cli_bridge.CliRunResult(returncode=1, stdout='', stderr='transient stderr')
                    return cli_bridge.CliRunResult(returncode=0, stdout='recovered ok', stderr='')

                await self._run_managed_bridge(
                    client_factory=Client,
                    extra_args=('--disable-task-queue',),
                    patches=(patch.object(cli_bridge, 'run_cli_command', fake_cli),),
                )
                if mode == 'raised_exception':
                    self.assertTrue(raised_in_msg1, '异常分支必须真实抛出 RuntimeError')
                err_rows = [r for r in reports if r['status'] == 'error']
                self.assertTrue(err_rows)
                self.assertTrue(all(r['current_task_id'] is None for r in err_rows), '消息异常后不得残留 current_task_id')
                # msg1 结束后连续心跳必须均为 idle、无 current_task_id 且保留 last_error。
                self.assertGreaterEqual(len(post_msg1_heartbeats), 2)
                for hb in post_msg1_heartbeats:
                    self.assertEqual(hb['status'], 'idle')
                    self.assertIsNone(hb['current_task_id'])
                    self.assertTrue(hb['last_error'])
                # 第二条消息成功后清空 last_error。
                self.assertEqual(reports[-2]['status'], 'idle')
                self.assertIsNone(reports[-2]['last_error'])
                self.assertEqual(reports[-1]['status'], 'offline')

    async def test_managed_and_unmanaged_message_busy_put_failure_unwinds_to_idle(self):
        """handle_incoming_message 报 busy 的 PUT 瞬时失败后，finally 须立刻回退 idle 清空 current_task_id，不锁死人工停止或后续上报。"""
        for managed in (True, False):
            with self.subTest(managed=managed):
                reports = []
                attempts = []
                msg_done = False
                post_idle = asyncio.Event()
                busy_failed = False

                class Client:
                    def __init__(self, *args, **kwargs):
                        self.callback = None

                    async def register(self, *args, **kwargs):
                        pass

                    def on_message(self, callback):
                        self.callback = callback
                        return callback

                    async def emit(self, payload):
                        nonlocal busy_failed
                        row = dict(payload)
                        attempts.append(row)
                        if row['status'] == 'busy' and not busy_failed:
                            busy_failed = True
                            raise OSError('transient busy put failure')
                        reports.append(row)
                        if msg_done and row['status'] == 'idle' and row['current_task_id'] is None:
                            post_idle.set()

                    async def _request_json(self, method, path, *, json_body):
                        await self.emit(json_body)

                    async def report_instance_status(self, instance_id, **kwargs):
                        await self.emit(kwargs)

                    async def run(self):
                        nonlocal msg_done
                        msg = {'id': 601, 'from': 'human:bobo', 'to': ['agent:helium-fixture'], 'group_id': 'group:lab', 'type': 'text', 'content': '@agent:helium-fixture ping'}
                        raised = False
                        try:
                            await self.callback(msg)
                        except OSError:
                            raised = True
                        assert raised, 'busy PUT 失败应向上抛出'
                        msg_done = True
                        if managed:
                            await asyncio.wait_for(post_idle.wait(), timeout=2)

                    async def close(self):
                        pass

                args = cli_bridge.build_parser().parse_args([
                    '--key', 'fixture-key', '--command', 'unused-fixture-command',
                    '--name', 'helium-fixture', '--instance-id', 'ins-helium-test',
                    '--disable-task-queue', '--disable-runtime-logs',
                    *(['--launch-id', 'launch-helium-test', '--project-id', 'prj-helium-test'] if managed else []),
                ])
                with contextlib.ExitStack() as stack:
                    stack.enter_context(patch.dict(os.environ))
                    stack.enter_context(patch('TALK.client.TalkClient', Client))
                    stack.enter_context(patch.object(cli_bridge, 'MANAGED_INSTANCE_HEARTBEAT_INTERVAL', 0.005))
                    stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
                    stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
                    await cli_bridge.run_bridge(args)
                self.assertEqual([a['status'] for a in attempts[:3]], ['idle', 'busy', 'idle'])
                self.assertEqual(attempts[1]['current_task_id'], '601')
                self.assertIsNone(attempts[2]['current_task_id'])
                self.assertEqual(reports[-2]['status'], 'idle')
                self.assertIsNone(reports[-2]['current_task_id'])
                self.assertEqual(reports[-1]['status'], 'offline')

    async def test_managed_message_recovery_put_failure_converges_on_next_heartbeat(self):
        """handle_message finally 恢复 idle 的 PUT 瞬时失败时，current_managed_payload 已切回 idle 并在下次受管心跳收敛。"""
        reports = []
        attempts = []
        recovery_failed = False
        converged = asyncio.Event()
        err_seen = False

        class Client:
            def __init__(self, *args, **kwargs):
                self.callback = None

            async def register(self, *args, **kwargs):
                pass

            def on_message(self, callback):
                self.callback = callback
                return callback

            async def _request_json(self, method, path, *, json_body):
                nonlocal recovery_failed, err_seen
                row = dict(json_body)
                attempts.append(row)
                if row['status'] == 'error':
                    err_seen = True
                if err_seen and row['status'] == 'idle' and not recovery_failed:
                    recovery_failed = True
                    raise OSError('transient recovery put failure')
                reports.append(row)
                if recovery_failed and row['status'] == 'idle':
                    converged.set()

            async def reply(self, message_id, *, text, to=None, group_id=None):
                return {'id': 701}

            async def get_group(self, group_id):
                return {'members': [{'member_id': 'human:bobo'}, {'member_id': 'agent:helium-fixture'}]}

            async def run(self):
                msg = {'id': 700, 'from': 'human:bobo', 'to': ['agent:helium-fixture'], 'group_id': 'group:lab', 'type': 'text', 'content': '@agent:helium-fixture hi'}
                await self.callback(msg)
                await asyncio.wait_for(converged.wait(), timeout=2)

            async def close(self):
                pass

        async def fail_cli(*args, **kwargs):
            return cli_bridge.CliRunResult(returncode=1, stdout='', stderr='boom')

        await self._run_managed_bridge(
            client_factory=Client,
            extra_args=('--disable-task-queue',),
            patches=(patch.object(cli_bridge, 'run_cli_command', fail_cli),),
        )
        self.assertTrue(recovery_failed)
        self.assertEqual(reports[-2]['status'], 'idle')
        self.assertTrue(reports[-2]['last_error'])
        self.assertEqual(reports[-1]['status'], 'offline')

    async def test_execution_session_claimed_task_reports_busy_then_idle_and_stops_heartbeat(self):
        """execution_session 与普通路径：验证 busy/idle、异常与 TaskLeaseLostError 均清理 heartbeat_task 与 idle，取消不抢报 idle。"""
        statuses = []
        created_heartbeats = []
        real_start = cli_bridge._start_task_heartbeat

        def spy_start(**kwargs):
            task = real_start(**kwargs)
            created_heartbeats.append(task)
            return task

        async def report_status(status, **kwargs):
            statuses.append((status, kwargs))

        class Client:
            async def claim_task(self, task_id, *, instance_id=None, lease_seconds=120):
                return {'id': task_id, 'claim_token': f'lease-{task_id}', 'execution_session': {'session_id': 's1'}, 'created_by': 'human:bobo', 'hall_group_id': 'group:t'}

            async def heartbeat_task(self, *args, **kwargs):
                return {}

        async def fake_prepare(task, **kwargs):
            return task, None, False

        async def fake_session_ok(*args, **kwargs):
            return True

        async def fake_session_boom(*args, **kwargs):
            raise RuntimeError('early parse failure before inner try')

        async def fake_session_cancel(*args, **kwargs):
            raise asyncio.CancelledError

        # 1) execution_session 正常完成：busy -> idle 且停止 heartbeat_task。
        with patch.object(cli_bridge, '_start_task_heartbeat', spy_start), \
                patch.object(cli_bridge, '_prepare_task_before_claim', fake_prepare), \
                patch.object(cli_bridge, '_handle_execution_session_claimed', fake_session_ok), \
                patch('bridges.dsh_execution_channel._load_base_contract', return_value={'text': 'base'}):
            handled = await cli_bridge.handle_queued_task(
                {'id': 9, 'workflow_status': 'assigned', 'execution_session': {'session_id': 's1'}},
                client=Client(), member_id='agent:helium', workdir=Path.cwd(), instance_id='ins-9',
                command='agy', timeout=5, max_reply_chars=100, runtime='antigravity',
                execution_context={'project_id': 'p1', 'launch_id': 'l1'}, report_status=report_status,
            )
        self.assertTrue(handled)
        self.assertEqual([s[0] for s in statuses], ['busy', 'idle'])
        self.assertEqual(statuses[0][1]['current_task_id'], '9')
        self.assertTrue(created_heartbeats[-1].done(), 'execution_session 退出必须停止 heartbeat_task')

        # 2) execution_session 提前异常：仍须停止 heartbeat_task 并恢复 idle。
        statuses.clear()
        with patch.object(cli_bridge, '_start_task_heartbeat', spy_start), \
                patch.object(cli_bridge, '_prepare_task_before_claim', fake_prepare), \
                patch.object(cli_bridge, '_handle_execution_session_claimed', fake_session_boom), \
                patch('bridges.dsh_execution_channel._load_base_contract', return_value={'text': 'base'}):
            with self.assertRaisesRegex(RuntimeError, 'early parse failure'):
                await cli_bridge.handle_queued_task(
                    {'id': 11, 'workflow_status': 'assigned', 'execution_session': {'session_id': 's1'}},
                    client=Client(), member_id='agent:helium', workdir=Path.cwd(), instance_id='ins-11',
                    command='agy', timeout=5, max_reply_chars=100, runtime='antigravity',
                    execution_context={'project_id': 'p1', 'launch_id': 'l1'}, report_status=report_status,
                )
        self.assertEqual([s[0] for s in statuses], ['busy', 'idle'])
        self.assertTrue(created_heartbeats[-1].done(), 'execution_session 异常退出不得泄漏 heartbeat_task')

        # 3) execution_session 取消：停止 heartbeat_task 且不抢报 idle。
        statuses.clear()
        with patch.object(cli_bridge, '_start_task_heartbeat', spy_start), \
                patch.object(cli_bridge, '_prepare_task_before_claim', fake_prepare), \
                patch.object(cli_bridge, '_handle_execution_session_claimed', fake_session_cancel), \
                patch('bridges.dsh_execution_channel._load_base_contract', return_value={'text': 'base'}):
            with self.assertRaises(asyncio.CancelledError):
                await cli_bridge.handle_queued_task(
                    {'id': 10, 'workflow_status': 'assigned', 'execution_session': {'session_id': 's2'}},
                    client=Client(), member_id='agent:helium', workdir=Path.cwd(), instance_id='ins-10',
                    command='agy', timeout=5, max_reply_chars=100, runtime='antigravity',
                    execution_context={'project_id': 'p1', 'launch_id': 'l1'}, report_status=report_status,
                )
        self.assertEqual([s[0] for s in statuses], ['busy'])
        self.assertTrue(created_heartbeats[-1].done())

        # 4) 普通路径 _mark_task_busy PUT 瞬时失败 + TaskLeaseLostError：均仍须在 finally 恢复 idle。
        statuses.clear()
        busy_throws = True

        async def flaky_busy_report(status, **kwargs):
            nonlocal busy_throws
            statuses.append((status, kwargs))
            if status == 'busy' and busy_throws:
                busy_throws = False
                raise OSError('transient busy put error')

        async def ok_cli(*args, **kwargs):
            return cli_bridge.CliRunResult(returncode=0, stdout='done', stderr='')

        async def lease_lost_raise(*args, **kwargs):
            raise cli_bridge.TaskLeaseLostError('lease expired')

        with patch.object(cli_bridge, '_start_task_heartbeat', spy_start), \
                patch.object(cli_bridge, '_prepare_task_before_claim', fake_prepare), \
                patch.object(cli_bridge, 'run_cli_command', ok_cli), \
                patch.object(cli_bridge, '_raise_if_task_lease_lost', lease_lost_raise):
            handled = await cli_bridge.handle_queued_task(
                {'id': 12, 'workflow_status': 'assigned'},
                client=Client(), member_id='agent:helium', workdir=Path.cwd(), instance_id='ins-12',
                command='agy', timeout=5, max_reply_chars=100, runtime='antigravity',
                report_status=flaky_busy_report,
            )
        self.assertFalse(handled)
        self.assertEqual([s[0] for s in statuses], ['busy', 'idle'])
        self.assertTrue(created_heartbeats[-1].done())

    async def test_multi_task_preflight_fail_then_second_task_claimed_converges_cleanly(self):
        """队列含 [Task A 预检失败 1/3, Task B 正常领取完成] 后 Task A 消失，状态平稳收敛至 idle。"""
        reports = []
        finished = asyncio.Event()
        completed = []
        polls = 0

        class Client:
            def __init__(self, *args, **kwargs):
                pass

            async def register(self, *args, **kwargs):
                pass

            def on_message(self, callback):
                return callback

            async def _request_json(self, method, path, *, json_body):
                reports.append(dict(json_body))

            async def requeue_expired_tasks(self):
                return []

            async def list_tasks(self, **kwargs):
                nonlocal polls
                polls += 1
                if polls == 1:
                    return [
                        {'id': 201, 'workflow_status': 'assigned', 'created_by': 'human:bobo', 'hall_group_id': 'group:201'},
                        {'id': 202, 'workflow_status': 'assigned', 'created_by': 'human:bobo', 'hall_group_id': 'group:202'},
                    ]
                if polls >= 3:
                    finished.set()
                return []

            async def claim_task(self, task_id, *, instance_id=None, lease_seconds=120):
                return {'id': task_id, 'created_by': 'human:bobo', 'hall_group_id': f'group:{task_id}', 'claim_token': f'lease-{task_id}', 'content': 'work'}

            async def heartbeat_task(self, *args, **kwargs):
                return {}

            async def send_text(self, text, to=None, group_id=None):
                return {'id': 999}

            async def complete_task(self, task_id, **kwargs):
                completed.append(task_id)
                return {'id': task_id, 'status': kwargs['status']}

            async def run(self):
                await asyncio.wait_for(finished.wait(), timeout=2)

            async def close(self):
                pass

        async def prepare(task, **kwargs):
            if int(task['id']) == 201:
                raise cli_bridge.TaskPreflightError('201 preflight bad')
            return task, None, False

        async def ok_cli(*args, **kwargs):
            return cli_bridge.CliRunResult(returncode=0, stdout='ok', stderr='')

        await self._run_managed_bridge(
            client_factory=Client,
            heartbeat_interval=60,
            patches=(
                patch.object(cli_bridge, '_prepare_task_before_claim', prepare),
                patch.object(cli_bridge, 'run_cli_command', ok_cli),
            ),
        )
        self.assertEqual(completed, [202])
        self.assertEqual([r['status'] for r in reports], ['idle', 'error', 'busy', 'idle', 'offline'])
        self.assertEqual(reports[2]['current_task_id'], '202')
        self.assertIsNone(reports[3]['last_error'])

    async def test_worker_and_query_error_ownership_and_run_lock_guards(self):
        """worker/query 归属严格隔离：run_lock 持有且非 holds_run_lock 时不抢写、不覆盖非 worker 错误、早退消息不改写 worker/query 错误。"""
        reports = []
        finished = asyncio.Event()

        class Client:
            def __init__(self, *args, **kwargs):
                self.callback = None

            async def register(self, *args, **kwargs):
                pass

            def on_message(self, callback):
                self.callback = callback
                return callback

            async def _request_json(self, method, path, *, json_body):
                reports.append(dict(json_body))

            async def run(self):
                await asyncio.wait_for(finished.wait(), timeout=2)

            async def close(self):
                pass

        async def worker(*, client, run_lock, report_status, report_query_error, recover_query_error, report_worker_error, recover_worker_error, **kwargs):
            # 1) 持有 run_lock 且 holds_run_lock=False 时，report_worker_error 不得抢写。
            async with run_lock:
                await report_worker_error('should be ignored while lock held')
                self.assertEqual(reports[-1]['status'], 'idle')
                # holds_run_lock=True（预检失败在锁内）允许写入。
                await report_worker_error('preflight failed inside lock', holds_run_lock=True)
                self.assertEqual(reports[-1]['status'], 'error')
                self.assertFalse(await recover_worker_error())
            # 2) 无 from 的早退消息触发 handle_message finally，不得改写或清除 worker 错误。
            await client.callback({'id': 801, 'type': 'text', 'to': ['agent:helium-fixture'], 'content': '@agent:helium-fixture hi'})
            self.assertEqual(reports[-1]['status'], 'error')
            # 3) query 恢复不得清除 worker 错误；worker 恢复成功清除。
            self.assertTrue(await recover_query_error())
            self.assertEqual(reports[-1]['status'], 'error')
            self.assertTrue(await recover_worker_error())
            self.assertEqual(reports[-1]['status'], 'idle')
            # 4) query 错误不得被 report_worker_error 覆盖或被 recover_worker_error 清除。
            await report_query_error('query down')
            await report_worker_error('must not clobber query error')
            self.assertEqual(reports[-1]['last_error'], 'query down')
            self.assertTrue(await recover_worker_error())
            self.assertEqual(reports[-1]['status'], 'error')
            # 5) 普通 report_status('error') 不得被 report_worker_error 抢占归属。
            await report_status('error', last_error='external execution error')
            await report_worker_error('must not steal external error')
            self.assertEqual(reports[-1]['last_error'], 'external execution error')
            self.assertTrue(await recover_worker_error())
            self.assertEqual(reports[-1]['status'], 'error')
            await report_status('offline')
            self.assertTrue(await recover_query_error())
            finished.set()
            await asyncio.Event().wait()

        await self._run_managed_bridge(
            client_factory=Client,
            heartbeat_interval=60,
            patches=(patch.object(cli_bridge, 'run_task_queue_worker', worker),),
        )
        self.assertEqual([r['status'] for r in reports], ['idle', 'error', 'idle', 'error', 'error', 'offline', 'offline'])
