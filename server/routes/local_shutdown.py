"""Local, no-key desktop shutdown control."""
import ipaddress
import os
import subprocess
import sys
import threading
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlmodel import Session, select

import server.db as db
from server import local_runtime
from server.auth import OPERATOR_ID, is_trusted_host, resolve_transport_member
from server.db import get_session
from server.models import AgentTask
from server.origin_guard import is_trusted_origin_allowed

router = APIRouter()


def _partition_shutdown_configs(configs: list[str]) -> tuple[list[str], list[str]]:
    """Stop external/attached runtimes before any owned-API runtime."""
    attached, owned = [], []
    for cfg_path in configs:
        mode = None
        candidate = Path(cfg_path)
        if candidate.is_file():
            try:
                from scripts.talk_runtime import load_config
                mode = local_runtime.runtime_api_mode(load_config(candidate))
            except Exception:
                mode = None
        if mode == 'owned':
            owned.append(cfg_path)
        else:
            attached.append(cfg_path)
    return attached, owned


def _reap_async(processes: list) -> None:
    if not processes:
        return

    def _reap():
        for proc in processes:
            try:
                proc.wait()
            except Exception:
                pass

    threading.Thread(target=_reap, daemon=True).start()


@router.post('/api/local/shutdown', status_code=202)
def shutdown(request: Request, session: Session = Depends(get_session)):
    host = request.client.host if request.client else None
    try:
        loopback = host == 'testclient' or ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    trusted_host = '127.0.0.1' if host == 'testclient' else host
    if (not loopback or db.AUTH_MODE != 'trusted' or not is_trusted_host(trusted_host)
            or 'x-api-key' in request.headers or not is_trusted_origin_allowed(request, allow_public_url=False)):
        raise HTTPException(403, 'forbidden')
    member = resolve_transport_member(None, trusted_host, session)
    if member is None or member.id != OPERATOR_ID or member.kind != 'human' or member.disabled_at is not None:
        raise HTTPException(403, 'forbidden')
    task_ids = session.exec(select(AgentTask.id).where(AgentTask.status == 'running').order_by(AgentTask.id).limit(10)).all()
    if task_ids:
        raise HTTPException(409, {'code': 'tasks_running', 'task_ids': task_ids,
                                  'message': '有任务执行中，请等待结束后再退出服务'})
    control = os.environ.get('TALK_API_CONTROL_FILE')
    if not control:
        raise HTTPException(409, 'shutdown_unavailable')
    configs = local_runtime.running_runtime_configs(
        session.get_bind(),
        fallback_config=os.environ.get('TALK_RUNTIME_CONFIG'),
    )
    if configs:
        options = {'creationflags': subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt' else {'start_new_session': True}
        repo_root = Path(__file__).resolve().parents[2]

        def spawn_stop(cfg_path: str):
            return subprocess.Popen(
                [sys.executable, '-B', '-X', 'utf8', '-m', 'scripts.talk_runtime',
                 'stop', '--config', cfg_path, '--apply', '--wait'],
                cwd=repo_root, close_fds=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)

        attached, owned = _partition_shutdown_configs(configs)
        first_wave_cfgs = attached if attached else owned
        second_wave_cfgs = owned if attached else []
        first_wave = []
        for cfg in first_wave_cfgs:
            try:
                first_wave.append(spawn_stop(cfg))
            except OSError:
                _reap_async(first_wave)
                raise HTTPException(409, 'shutdown_unavailable') from None

        def finish_shutdown():
            # Every running attached runtime must finish draining before owned runtimes or API stop.
            first_codes = [process.wait() for process in first_wave]
            if any(code != 0 for code in first_codes):
                return
            if second_wave_cfgs:
                second_wave = []
                for cfg in second_wave_cfgs:
                    try:
                        second_wave.append(spawn_stop(cfg))
                    except OSError:
                        _reap_async(second_wave)
                        return
                second_codes = [process.wait() for process in second_wave]
                if any(code != 0 for code in second_codes):
                    return
            try:
                Path(control).write_text('stop', encoding='utf-8')
            except OSError:
                pass

        threading.Thread(target=finish_shutdown, daemon=True).start()
        return {'status': 'stopping', 'runtime': True}
    try:
        Path(control).write_text('stop', encoding='utf-8')
    except OSError:
        raise HTTPException(409, 'shutdown_unavailable') from None
    return {'status': 'stopping', 'runtime': False}
