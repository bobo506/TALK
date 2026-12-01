#!/usr/bin/env python3
"""等待 TALK 任务进入终态的程序轮询小工具（不调用模型）。

用途：
- 在原生支持“后台任务完成通知”的终端（DSH 桌面端、Antigravity 桌面应用）里由后台 job 运行；
- 在 Codex 桌面 App 里配合 ``--notify-codex --detach`` 脱离当前回合，后台轮询到终态/澄清/检查点后通过 ``codex queue --thread <CODEX_THREAD_ID>`` 唤醒原空闲会话（不传 ``--resume``，不复活已关闭会话）。

任务进入终态或需要人工动作时本进程退出并触发终端通知；仅终态可进入取件、核验。
等待期间不产生任何模型调用。

边界：
- 只读 ``GET /api/tasks/{id}``，不领取、不完成、不取消、不写任务；
- 身份来自显式 ``--key-file``、``--member-id``（按 ``TALK_KEYS_DIR`` / ``TALK_HOME/data/keys`` / ``~/.talk/keys`` 安全查找，拒绝符号链接与目录联接），或环境变量 ``TALK_API_KEY`` / ``TALK_WAIT_KEY_FILE``；Key 不写命令行、不打印、不落日志；
- 默认每 15 秒查一次、单次 job 最长 1 小时；到时退出不是任务失败，而是**检查点**：发起者应核对任务与执行进程的实际活动，有活动则重启 job 继续等，无活动则停止并请示；到点或出错都输出单行可读结果。

退出码：0=任务已进入终态或已成功脱离后台等待（看输出前缀）；1=等待超时；
2=等待错误（Key/任务/Codex 唤醒配置不可用等）；3=需要人工动作；64=用法错误。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib import error, parse, request

DEFAULT_BASE_URL = "http://127.0.0.1:8000"
DEFAULT_INTERVAL = 15.0
DEFAULT_TIMEOUT = 3600.0
DEFAULT_REQUEST_TIMEOUT = 10.0
DEFAULT_CODEX_NOTIFY_TIMEOUT = 30.0
MIN_INTERVAL = 5.0

TERMINAL_STATUS = frozenset(("succeeded", "failed", "canceled"))
TERMINAL_WORKFLOW = frozenset(("submitted", "completed", "failed", "canceled"))
KEY_ENV_NAMES = ("TALK_API_KEY", "TALK_WAIT_KEY_FILE")
_MEMBER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._-]{0,127}$")
_CODEX_THREAD_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_CODEX_BIN_NAMES = frozenset(("codex", "codex.exe", "codex.cmd"))
_CMD_UNSAFE_RE = re.compile(r'[\r\n\t\x00-\x1f\x7f&|<>^%!"`()]')


class WaitError(RuntimeError):
    """等待过程的可预期错误；消息不含 Key。"""

    def __init__(self, message: str, *, code: str = "wait_error") -> None:
        super().__init__(message)
        self.code = code


class WaitTimeout(WaitError):
    """等待到达总时长上限。"""

    def __init__(self, *, task_id: int, elapsed: float, last: dict | None) -> None:
        super().__init__(f"任务 {task_id} 在 {int(elapsed)} 秒内未进入终态", code="timeout")
        self.task_id = task_id
        self.elapsed = elapsed
        self.last = last


def is_terminal(task: dict) -> bool:
    """任务处于任一终态即为可停止等待。"""

    return (
        str(task.get("status") or "") in TERMINAL_STATUS
        or str(task.get("workflow_status") or "") in TERMINAL_WORKFLOW
    )


def attention_reason(task: dict) -> str | None:
    """返回需要发起者处理的原因；此状态不是交付终态。"""
    return {"clarification_requested": "clarification", "needs_decision": "decision"}.get(
        task.get("workflow_status")
    )


def wait_for_task(
    task_id: int,
    fetch,
    *,
    interval: float = DEFAULT_INTERVAL,
    timeout: float = DEFAULT_TIMEOUT,
    clock=time.monotonic,
    sleep=time.sleep,
) -> tuple[dict, float]:
    """轮询直到终态或需要人工动作；返回 ``(task, elapsed_seconds)``，超时抛 ``WaitTimeout``。

    ``fetch`` 接受 task_id 并返回任务字典；可预期的致命错误抛 ``WaitError``，
    其它 ``OSError`` 视为瞬时网络错误继续重试直到总时长上限。
    """

    if not math.isfinite(interval) or interval < MIN_INTERVAL:
        raise WaitError(f"轮询间隔不得小于 {int(MIN_INTERVAL)} 秒", code="invalid_interval")
    if not math.isfinite(timeout) or timeout <= 0:
        raise WaitError("timeout 必须是有限正数", code="invalid_timeout")
    started = clock()
    last: dict | None = None
    while True:
        try:
            task = fetch(task_id)
        except WaitError:
            raise
        except OSError:
            task = None
        if isinstance(task, dict):
            last = task
            if is_terminal(task):
                return task, clock() - started
            if attention_reason(task):
                return task, clock() - started
        elapsed = clock() - started
        if elapsed >= timeout:
            raise WaitTimeout(task_id=task_id, elapsed=elapsed, last=last)
        sleep(interval)


def resolve_base_url(base_url: str | None, environ: dict | None = None) -> str:
    """解析 TALK 服务地址：显式参数 > 环境变量 TALK_BASE_URL > 默认本机地址。"""

    env = os.environ if environ is None else environ
    if base_url is not None:
        raw = str(base_url)
    else:
        raw = (env.get("TALK_BASE_URL") or "").strip() or DEFAULT_BASE_URL
    cleaned = raw.strip().rstrip("/")
    if not cleaned or any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise WaitError("base_url 必须是合法且不含空白或控制字符的 http/https 地址", code="invalid_base_url")
    try:
        parsed = parse.urlsplit(cleaned)
        port = parsed.port
    except ValueError:
        raise WaitError("base_url 必须是合法的 http 或 https 地址", code="invalid_base_url") from None
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.netloc.endswith(":")
        or parsed.query
        or parsed.fragment
        or (port is not None and not (1 <= port <= 65535))
    ):
        raise WaitError("base_url 必须是合法的 http 或 https 地址", code="invalid_base_url")
    if parsed.username is not None or parsed.password is not None:
        raise WaitError("base_url 不得包含用户凭据", code="invalid_base_url")
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")


def _is_reparse_link(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _validate_member_id(member_id: str) -> str:
    cleaned = member_id.strip()
    if (
        not cleaned
        or not _MEMBER_ID_RE.fullmatch(cleaned)
        or ".." in cleaned
        or cleaned.endswith((".", ":"))
    ):
        raise WaitError(
            "无效成员 ID（仅允许 ASCII 字母/数字及 :._-，且不得包含路径段）",
            code="invalid_member_id",
        )
    return cleaned


def _member_key_dirs(env: dict) -> list[Path]:
    """返回成员密钥查找目录列表。

    显式设置 ``TALK_KEYS_DIR`` 时严格锁定该目录，不回退到用户主目录，
    避免测试或隔离实例误读生产 Key。
    """

    explicit = (env.get("TALK_KEYS_DIR") or "").strip()
    if explicit:
        return [Path(explicit).expanduser()]
    dirs: list[Path] = []
    talk_home = (env.get("TALK_HOME") or "").strip()
    if talk_home:
        dirs.append(Path(talk_home).expanduser() / "data" / "keys")
    user_home = (env.get("USERPROFILE") or env.get("HOME") or "").strip()
    base_home = Path(user_home).expanduser() if user_home else Path.home()
    dirs.append(base_home / ".talk" / "keys")
    deduped: list[Path] = []
    seen: set[Path] = set()
    for directory in dirs:
        try:
            key = directory.resolve()
        except OSError:
            key = directory
        if key not in seen:
            seen.add(key)
            deduped.append(directory)
    return deduped


def _member_key_filenames(member_id: str) -> list[str]:
    stem = member_id.replace(":", "_")
    names = [f"{stem}.key"]
    underscored = stem.replace("-", "_")
    if underscored != stem:
        names.append(f"{underscored}.key")
    if member_id == "human:operator":
        names.append("operator.key")
    return names


def _read_key_text(path: Path, *, missing_msg: str) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except UnicodeDecodeError:
        raise WaitError("密钥必须是单行可打印 ASCII，检查 BOM/空白/换行", code="key_invalid") from None
    except OSError as exc:
        raise WaitError(f"{missing_msg}（{exc.strerror or exc}）", code="key_missing") from None


def _read_member_key_file(member_id: str, env: dict) -> tuple[str, str]:
    cleaned = _validate_member_id(member_id)
    filenames = _member_key_filenames(cleaned)
    for key_dir in _member_key_dirs(env):
        if _is_reparse_link(key_dir) or (
            key_dir.parent.name in (".talk", "data") and _is_reparse_link(key_dir.parent)
        ):
            raise WaitError(f"拒绝通过符号链接或目录联接读取成员密钥：{cleaned}", code="key_unsafe")
        if not key_dir.is_dir():
            continue
        try:
            resolved_dir = key_dir.resolve()
        except OSError:
            continue
        for name in filenames:
            candidate = key_dir / name
            if _is_reparse_link(candidate):
                raise WaitError(f"拒绝通过符号链接或目录联接读取成员密钥：{cleaned}", code="key_unsafe")
            if not candidate.exists():
                continue
            if not candidate.is_file():
                continue
            try:
                resolved_candidate = candidate.resolve(strict=True)
            except OSError as exc:
                raise WaitError(
                    f"成员密钥文件不可读：{cleaned}（{exc.strerror or exc}）",
                    code="key_missing",
                ) from None
            if not resolved_candidate.is_relative_to(resolved_dir):
                raise WaitError(f"拒绝越界读取成员密钥：{cleaned}", code="key_unsafe")
            key = _read_key_text(resolved_candidate, missing_msg=f"成员密钥文件不可读：{cleaned}")
            return key, f"成员密钥文件（{cleaned}）"
    raise WaitError(
        f"未找到成员 {cleaned} 的密钥文件（请检查 TALK_KEYS_DIR / ~/.talk/keys/ 或显式传 --key-file）",
        code="key_missing",
    )


def fetch_task(
    base_url: str,
    key: str,
    task_id: int,
    *,
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
) -> dict:
    """只读任务；401/403/404 视为不可恢复错误，其余错误交给重试。"""

    clean_base = resolve_base_url(base_url)
    url = f"{clean_base}/api/tasks/{int(task_id)}"
    req = request.Request(url, headers={"X-API-Key": key}, method="GET")
    try:
        with request.urlopen(req, timeout=request_timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except error.HTTPError as exc:
        if exc.code in (401, 403, 404):
            raise WaitError(
                f"HTTP {exc.code}：任务不存在或当前 Key 无权读取", code="task_unavailable"
            ) from None
        raise OSError(f"HTTP {exc.code}") from None
    except error.URLError as exc:
        raise OSError(str(exc.reason)) from None
    except (ValueError, UnicodeDecodeError) as exc:
        raise OSError(f"响应不是合法 JSON: {exc}") from None
    if not isinstance(payload, dict):
        raise WaitError("任务响应不是对象", code="invalid_response")
    return payload


def resolve_key(
    key_file: str | None,
    environ: dict | None = None,
    *,
    member_id: str | None = None,
) -> tuple[str, str]:
    """返回 ``(key, source)``；source 只含来源说明，不含 Key 正文。"""

    env = os.environ if environ is None else environ
    if key_file is not None and member_id is not None:
        raise WaitError("--key-file 与 --member-id 不能同时指定", code="invalid_key_args")
    if key_file is not None:
        cleaned_key_file = str(key_file).strip()
        if not cleaned_key_file:
            raise WaitError("密钥文件路径不能为空", code="key_missing")
        path = Path(cleaned_key_file).expanduser()
        key = _read_key_text(path, missing_msg=f"密钥文件不可读：{path}")
        source = f"密钥文件 {path}"
    elif member_id is not None:
        key, source = _read_member_key_file(member_id, env)
    else:
        direct = (env.get("TALK_API_KEY") or "").strip()
        if direct:
            key, source = direct, "环境变量 TALK_API_KEY"
        else:
            env_file = (env.get("TALK_WAIT_KEY_FILE") or "").strip()
            if not env_file:
                raise WaitError(
                    "缺少密钥来源：请传 --key-file / --member-id，或设置 TALK_API_KEY / TALK_WAIT_KEY_FILE",
                    code="key_missing",
                )
            path = Path(env_file).expanduser()
            key = _read_key_text(path, missing_msg=f"密钥文件不可读：{path}")
            source = f"密钥文件 {path}"
    if not key:
        raise WaitError("密钥为空", code="key_empty")
    if any(ord(ch) < 0x21 or ord(ch) > 0x7E for ch in key):
        raise WaitError("密钥必须是单行可打印 ASCII，检查 BOM/空白/换行", code="key_invalid")
    return key, source


def resolve_codex_thread(
    notify_codex: bool,
    notify_codex_thread: str | None,
    environ: dict | None = None,
) -> str | None:
    """解析 Codex 唤醒目标线程 ID；仅在显式启用 Codex 唤醒时校验并返回。"""

    if not notify_codex and notify_codex_thread is None:
        return None
    env = os.environ if environ is None else environ
    raw = notify_codex_thread if notify_codex_thread is not None else (env.get("CODEX_THREAD_ID") or "")
    cleaned = str(raw).strip()
    if not cleaned:
        raise WaitError(
            "未检测到 CODEX_THREAD_ID：请在 Codex 会话内运行或显式传 --notify-codex-thread，否则按被动模式处理",
            code="codex_thread_missing",
        )
    if not _CODEX_THREAD_RE.fullmatch(cleaned) or ".." in cleaned:
        raise WaitError(
            "无效 Codex 线程 ID（仅允许 ASCII 字母/数字及 ._-，且不得以连字符开头或含路径段）",
            code="invalid_codex_thread",
        )
    return cleaned


def resolve_codex_bin(codex_bin: str | None, environ: dict | None = None) -> str:
    """解析受信任的 codex 可执行文件路径：--codex-bin > CODEX_APP_RUNTIME_CLI_PATH > PATH。"""

    env = os.environ if environ is None else environ
    if codex_bin is not None:
        raw = codex_bin
    else:
        raw = (env.get("CODEX_APP_RUNTIME_CLI_PATH") or "").strip()
        if not raw:
            env_path = next((str(v).strip() for k, v in env.items() if k.upper() == "PATH" and str(v).strip()), "")
            raw = (shutil.which("codex", path=env_path) or "") if env_path else ""
    cleaned = str(raw).strip()
    if not cleaned:
        raise WaitError(
            "未找到 codex 可执行文件（已检查 --codex-bin / CODEX_APP_RUNTIME_CLI_PATH / PATH）",
            code="codex_bin_missing",
        )
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise WaitError("无效 codex 可执行文件路径", code="codex_bin_unsafe")
    path = Path(cleaned).expanduser()
    if not path.is_absolute():
        raise WaitError("codex 可执行文件必须是绝对路径", code="codex_bin_unsafe")
    if path.name.lower() not in _CODEX_BIN_NAMES:
        raise WaitError("仅允许执行名为 codex / codex.exe / codex.cmd 的官方入口", code="codex_bin_unsafe")
    if _is_reparse_link(path):
        raise WaitError("拒绝通过符号链接或目录联接执行 codex", code="codex_bin_unsafe")
    if not path.is_file():
        raise WaitError(f"codex 可执行文件不存在：{path.name}", code="codex_bin_missing")
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise WaitError(f"无法解析 codex 可执行文件路径（{exc.strerror or exc}）", code="codex_bin_missing") from None
    if resolved.name.lower() not in _CODEX_BIN_NAMES:
        raise WaitError("codex 解析目标名称不在白名单内", code="codex_bin_unsafe")
    return str(resolved)


def format_codex_wakeup_message(event: str, task_id: int, summary_line: str) -> str:
    """构造单行脱敏 Codex 唤醒消息（不含密钥，并剔除 Windows .cmd 元字符）。"""

    clean_line = _CMD_UNSAFE_RE.sub(" ", summary_line).strip()
    clean_line = re.sub(r"\s+", " ", clean_line)
    hints = {
        "done": "请读取交付摘要、核验并收取结果",
        "attention": "请读取任务与 Hall 问题；能答复时提交澄清答复并重启等待，否则请示用户",
        "timeout": "检查点到期不是任务失败；请核对任务状态与执行进程实际活动，有活动则重启等待",
        "error": "等待出错，请手动检查任务状态",
    }
    hint = hints.get(event, "请检查任务状态")
    text = f"[TALK 主动等待通知] {clean_line}（{hint}）"
    return text[:420]


def notify_codex_queue(
    codex_bin: str,
    thread_id: str,
    message: str,
    *,
    timeout: float = DEFAULT_CODEX_NOTIFY_TIMEOUT,
) -> tuple[bool, str]:
    """向仍在运行的 Codex 会话投递单条唤醒消息（绝不传 --resume，不复活已关闭会话）。"""

    argv = [codex_bin, "queue", "--thread", thread_id, "--message", message]
    kwargs: dict = {
        "shell": False,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = subprocess.run(argv, **kwargs)
    except subprocess.TimeoutExpired:
        return False, "codex_queue_timeout"
    except OSError as exc:
        return False, f"codex_queue_os_error:{type(exc).__name__}"
    if completed.returncode != 0:
        return False, f"codex_queue_exit_{completed.returncode}"
    return True, ""


def _build_detached_argv(
    args: argparse.Namespace,
    *,
    base_url: str,
    codex_thread: str | None,
    codex_bin: str | None,
) -> list[str]:
    argv = [
        sys.executable,
        "-B",
        "-X",
        "utf8",
        "-m",
        "scripts.talk_wait_task",
        "--task-id",
        str(int(args.task_id)),
        "--base-url",
        base_url,
        "--interval",
        str(args.interval),
        "--timeout",
        str(args.timeout),
        "--request-timeout",
        str(args.request_timeout),
    ]
    if args.key_file and str(args.key_file).strip():
        argv.extend(["--key-file", str(Path(str(args.key_file).strip()).expanduser().resolve())])
    elif args.member_id is not None:
        argv.extend(["--member-id", _validate_member_id(args.member_id)])
    if codex_thread is not None:
        argv.extend(["--notify-codex-thread", codex_thread])
    if codex_bin is not None:
        argv.extend(["--codex-bin", codex_bin])
    return argv


def spawn_detached_waiter(argv: list[str], *, cwd: Path | None = None) -> int:
    """脱离当前回合启动后台轮询进程（Windows 支持 breakaway 回退，绝不弹出黑窗）。"""

    workdir = str(cwd or Path(__file__).resolve().parents[1])
    base_kwargs: dict = {
        "cwd": workdir,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        flags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
        try:
            proc = subprocess.Popen(argv, creationflags=flags | breakaway, **base_kwargs)
        except PermissionError:
            proc = subprocess.Popen(argv, creationflags=flags, **base_kwargs)
    else:
        proc = subprocess.Popen(argv, start_new_session=True, **base_kwargs)
    return int(proc.pid)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="等待 TALK 任务进入终态（程序轮询，不调用模型）",
        allow_abbrev=False,
    )
    parser.add_argument("--task-id", type=int, required=True)
    parser.add_argument("--base-url", default=None)
    key_group = parser.add_mutually_exclusive_group()
    key_group.add_argument("--key-file", default=None)
    key_group.add_argument("--member-id", default=None)
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    parser.add_argument("--request-timeout", type=float, default=DEFAULT_REQUEST_TIMEOUT)
    parser.add_argument("--notify-codex", action="store_true", help="等待结束时通过 codex queue 唤醒当前 Codex 会话")
    parser.add_argument("--notify-codex-thread", default=None, help="显式指定 codex queue 目标会话 UUID/名称（默认读 CODEX_THREAD_ID）")
    parser.add_argument("--codex-bin", default=None, help="显式指定 codex 可执行文件路径（默认读 CODEX_APP_RUNTIME_CLI_PATH 或 PATH）")
    parser.add_argument("--detach", action="store_true", help="预检通过后脱离当前回合在后台轮询并立即返回（需配合 --notify-codex）")
    parser.add_argument("--json", action="store_true", help="输出单行 JSON")
    return parser


def _summary(task: dict, elapsed: float) -> dict:
    return {
        "task_id": task.get("id"),
        "status": task.get("status"),
        "workflow_status": task.get("workflow_status"),
        "result_message_id": task.get("result_message_id"),
        "last_error": task.get("last_error"),
        "elapsed_seconds": int(elapsed),
    }


def _format_outcome_line(payload: dict) -> str:
    if payload["reason"]:
        return (
            f"TALK_TASK_ATTENTION task={payload['task_id']} status={payload['status']} "
            f"workflow={payload['workflow_status']} reason={payload['reason']} "
            f"elapsed={payload['elapsed_seconds']}s"
        )
    return (
        "TALK_TASK_DONE task={0} status={1} workflow={2} result={3} elapsed={4}s".format(
            payload["task_id"],
            payload["status"],
            payload["workflow_status"],
            payload["result_message_id"],
            payload["elapsed_seconds"],
        )
    )


def _emit_task_outcome(
    task: dict,
    elapsed: float,
    *,
    as_json: bool,
    codex_target: tuple[str, str] | None = None,
) -> int:
    payload = _summary(task, elapsed)
    reason = None if is_terminal(task) else attention_reason(task)
    payload["event"] = "attention" if reason else "done"
    payload["outcome"] = payload["event"]
    payload["reason"] = reason
    line = _format_outcome_line(payload)
    if as_json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(line)
    if codex_target is not None:
        codex_bin, thread_id = codex_target
        ok, err = notify_codex_queue(
            codex_bin,
            thread_id,
            format_codex_wakeup_message(payload["event"], int(payload["task_id"] or 0), line),
        )
        if not ok:
            print(f"TALK_CODEX_NOTIFY_FAILED reason={err}", file=sys.stderr)
    return 3 if reason else 0


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:  # argparse 用法错误
        return 0 if exc.code == 0 else 64

    codex_target: tuple[str, str] | None = None
    try:
        if args.task_id <= 0:
            raise WaitError("task_id 必须是正整数", code="invalid_task_id")
        if not math.isfinite(args.interval) or args.interval < MIN_INTERVAL:
            raise WaitError(f"轮询间隔不得小于 {int(MIN_INTERVAL)} 秒", code="invalid_interval")
        if not math.isfinite(args.timeout) or args.timeout <= 0:
            raise WaitError("timeout 必须是有限正数", code="invalid_timeout")
        if not math.isfinite(args.request_timeout) or args.request_timeout <= 0:
            raise WaitError("request_timeout 必须是有限正数", code="invalid_request_timeout")
        base_url = resolve_base_url(args.base_url)
        key, _source = resolve_key(args.key_file, member_id=args.member_id)
        codex_thread = resolve_codex_thread(args.notify_codex, args.notify_codex_thread)
        codex_bin = resolve_codex_bin(args.codex_bin) if codex_thread is not None else None
        if codex_thread is not None and codex_bin is not None:
            codex_target = (codex_bin, codex_thread)
        if args.detach:
            if codex_target is None:
                raise WaitError(
                    "使用 --detach 时必须指定唤醒通道（如 --notify-codex 或 --notify-codex-thread）",
                    code="detach_requires_notify",
                )
            try:
                preflight = fetch_task(base_url, key, args.task_id, request_timeout=args.request_timeout)
            except OSError as exc:
                if (os.environ.get("CODEX_SANDBOX_NETWORK_DISABLED") or "").strip() == "1":
                    raise WaitError(
                        "当前处于禁用网络的沙箱（CODEX_SANDBOX_NETWORK_DISABLED=1），无法访问本地 TALK API；请在放行网络/非沙箱模式下启动等待",
                        code="sandbox_network_disabled",
                    ) from None
                raise WaitError(f"预检访问 TALK API 失败：{exc}", code="api_unreachable") from None
            if is_terminal(preflight) or attention_reason(preflight):
                # 预检瞬间已就绪：当前回合直接拿结果，无需派生后台进程或重复投递队列。
                return _emit_task_outcome(preflight, 0.0, as_json=args.json, codex_target=None)
            child_argv = _build_detached_argv(
                args,
                base_url=base_url,
                codex_thread=codex_thread,
                codex_bin=codex_bin,
            )
            try:
                pid = spawn_detached_waiter(child_argv)
            except OSError as exc:
                raise WaitError(f"无法启动后台等待进程：{exc.strerror or exc}", code="detach_failed") from None
            if args.json:
                print(
                    json.dumps(
                        {
                            "event": "detached",
                            "outcome": "detached",
                            "task_id": args.task_id,
                            "pid": pid,
                            "notify": "codex",
                            "thread": codex_thread,
                            "reason": None,
                        },
                        ensure_ascii=False,
                    )
                )
            else:
                print(f"TALK_WAIT_DETACHED task={args.task_id} pid={pid} notify=codex thread={codex_thread}")
            return 0
    except WaitError as exc:
        if args.json:
            print(
                json.dumps(
                    {"event": "error", "code": exc.code, "message": str(exc), "outcome": "error", "reason": None},
                    ensure_ascii=False,
                )
            )
        else:
            print(f"TALK_TASK_ERROR code={exc.code} message={exc}")
        return 2

    try:
        task, elapsed = wait_for_task(
            args.task_id,
            lambda task_id: fetch_task(
                base_url, key, task_id, request_timeout=args.request_timeout
            ),
            interval=args.interval,
            timeout=args.timeout,
        )
    except WaitTimeout as exc:
        line = f"TALK_TASK_TIMEOUT task={exc.task_id} elapsed={int(exc.elapsed)}s"
        if args.json:
            print(json.dumps({"event": "timeout", "task_id": exc.task_id,
                              "elapsed_seconds": int(exc.elapsed), "outcome": "timeout", "reason": None}, ensure_ascii=False))
        else:
            print(line)
        if codex_target is not None:
            ok, err = notify_codex_queue(
                codex_target[0],
                codex_target[1],
                format_codex_wakeup_message("timeout", exc.task_id, line),
            )
            if not ok:
                print(f"TALK_CODEX_NOTIFY_FAILED reason={err}", file=sys.stderr)
        return 1
    except WaitError as exc:
        line = f"TALK_TASK_ERROR code={exc.code} message={exc}"
        if args.json:
            print(json.dumps({"event": "error", "code": exc.code, "message": str(exc),
                              "outcome": "error", "reason": None},
                             ensure_ascii=False))
        else:
            print(line)
        if codex_target is not None:
            ok, err = notify_codex_queue(
                codex_target[0],
                codex_target[1],
                format_codex_wakeup_message("error", args.task_id, line),
            )
            if not ok:
                print(f"TALK_CODEX_NOTIFY_FAILED reason={err}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("TALK_TASK_CANCELED", file=sys.stderr)
        return 130

    return _emit_task_outcome(task, elapsed, as_json=args.json, codex_target=codex_target)


if __name__ == "__main__":
    sys.exit(main())
