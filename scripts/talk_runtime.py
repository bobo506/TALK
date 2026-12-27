"""TALK统一启动入口：持有API/宿主Popen，配置worker随同就绪，角色仍按页面意图启停。"""
from __future__ import annotations
import argparse
import contextlib
import http.client
import json
import math
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts import role_service_host as rsh
from scripts.role_provision import key_file_path
from scripts.role_provision_worker import RoleProvisionWorker
from scripts.role_service_recovery import (recorded_process_state, process_inventory, process_argv,
                                           terminate_orphan, _identity_values)
from bridges.backend_error_codes import HOST_ERROR_CODES, RUNTIME_ERROR_CODES
from bridges.stop_blockers import BUSY_STOP_CODE, safe_stop_blockers
from server import workspace_paths as wp
from server.role_host_resolution import workspace_runtime_enabled
from urllib.parse import quote


class RuntimeErrorCode(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def utcnow():
    return datetime.now(timezone.utc).isoformat()


SHUTDOWN_PHASES = {"idle", "waiting_startup", "waiting_worker", "stopping_roles",
                   "draining_hosts", "stopping_api", "complete"}
EXITED_PROCESS_STATES = {"absent", "exited", "previous_boot", "pid_reused"}
SHUTDOWN_ERROR_CODES = RUNTIME_ERROR_CODES | HOST_ERROR_CODES | frozenset({
    "runtime_startup_stop_timeout", "runtime_attached_stop_failed", "OSError", "HostError", "ValueError",
})


def _service_is_serving(service):
    return (service.get("desired") == "running" or
            service.get("observed") in ("running", "starting", "stopping") or
            service.get("readiness_service") in ("ready", "starting"))


def _needs_host(role):
    if not isinstance(role, dict) or role.get("archived") or role.get("deletion"):
        return False
    service = role.get("service")
    if not isinstance(service, dict):
        return False
    launch = service.get("current_launch")
    return (_service_is_serving(service) or
            (isinstance(launch, dict) and launch.get("action") == "start" and
             launch.get("state") in ("pending", "claimed")))


def _open_orphan_process(pid):
    return rsh._kernel32.OpenProcess(0x0001 | 0x1000, False, pid)


def _orphan_handle_creation_time(handle):
    creation, exit_time, kernel, user = (rsh._FileTime() for _ in range(4))
    if not rsh._kernel32.GetProcessTimes(handle, rsh._ctypes.byref(creation),
            rsh._ctypes.byref(exit_time), rsh._ctypes.byref(kernel), rsh._ctypes.byref(user)):
        return None
    return ((creation.high << 32) | creation.low) / 10_000_000.0 - 11_644_473_600.0


def _terminate_orphan_handle(handle):
    # The default ctypes return type is BOOL; declare arguments to preserve 64-bit handles.
    from ctypes import wintypes
    function = rsh._kernel32.TerminateProcess
    function.argtypes = [wintypes.HANDLE, wintypes.UINT]
    function.restype = wintypes.BOOL
    if not function(handle, 1):
        raise OSError("TerminateProcess failed")


def _close_orphan_handle(handle):
    rsh._kernel32.CloseHandle(handle)


_ORPHAN_WINDOWS = os.name == "nt"


def _host_command_entry(argv):
    """Extract a Python host entry without treating arguments as executable code."""
    if not argv or not re.fullmatch(r"python(?:w|[0-9.]*)?(?:\.exe)?", Path(str(argv[0]).replace("\\", "/")).name, re.I):
        return None
    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg in ("-B", "-u", "-E", "-s", "-S", "-I", "-O", "-OO"):
            i += 1
        elif arg in ("-X", "-W") and i + 1 < len(argv):
            i += 2
        elif arg == "-m" and i + 1 < len(argv):
            module = argv[i + 1]
            return module if re.fullmatch(r"scripts\.[a-zA-Z0-9_]*role_host", module) else None
        else:
            path = str(arg).replace("\\", "/")
            match = re.search(r"(?:^|/)scripts/([a-zA-Z0-9_]*role_host)\.py$", path)
            return "scripts." + match.group(1) if match else None
    return None


def _orphan_host_matches(pid, expected_argv, project, member):
    """Check host executable and unambiguous project/member in memory only."""
    expected = _host_command_entry(expected_argv)
    if not expected:
        return False
    rows = [row for row in process_inventory() if row.get("ProcessId") == pid]
    if len(rows) != 1 or not isinstance(rows[0].get("CommandLine"), str):
        return False
    argv = process_argv(rows[0]["CommandLine"])
    projects, bad_project = _identity_values(argv, ("--project",))
    members, bad_member = _identity_values(argv, ("--member",))
    return (_host_command_entry(argv) == expected and not bad_project and not bad_member
            and projects == [project] and members == [member])


def _configured_host_matches(pid, expected_argv, project, member, health):
    """Verify the complete configured command and health identity in memory."""
    if (not isinstance(expected_argv, list) or not expected_argv or
            not all(isinstance(token, str) for token in expected_argv) or
            not isinstance(health, dict) or health.get("project_id") != project or
            health.get("member_id") != member):
        return False
    rows = [row for row in process_inventory() if row.get("ProcessId") == pid]
    if len(rows) != 1 or not isinstance(rows[0].get("CommandLine"), str):
        return False
    argv = process_argv(rows[0]["CommandLine"])
    if (not isinstance(argv, list) or len(argv) != len(expected_argv) or
            not all(isinstance(token, str) for token in argv)):
        return False
    for actual, expected in zip(argv, expected_argv):
        if any(char in actual or char in expected for char in ("/", "\\")):
            actual = actual.strip('"').replace("\\", "/").casefold()
            expected = expected.strip('"').replace("\\", "/").casefold()
        if actual != expected:
            return False
    projects, bad_project = _identity_values(argv, ("--project", "--project-id"))
    members, bad_member = _identity_values(argv, ("--member",))
    return (not bad_project and not bad_member and
            all(value == project for value in projects) and
            all(value == member for value in members))


def _runtime_identity(health):
    if not isinstance(health, dict):
        raise RuntimeErrorCode("runtime_stop_health_invalid")
    pid = health.get("pid")
    started = health.get("started_at")
    if (type(pid) is not int or pid <= 0 or not isinstance(started, str)
            or rsh._parse_iso(started) is None or not isinstance(health.get("project_id"), str)
            or not health["project_id"]):
        raise RuntimeErrorCode("runtime_stop_health_invalid")
    activation = health.get("activation_id")
    if activation is not None and (not isinstance(activation, str) or not activation):
        raise RuntimeErrorCode("runtime_stop_health_invalid")
    return health["project_id"], pid, started, activation


def wait_for_stop(private, expected, seconds, *, clock=time.monotonic, sleeper=time.sleep):
    """Observe one original runtime; a timeout never changes process ownership."""
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or not 0 < seconds <= 900:
        raise RuntimeErrorCode("runtime_stop_wait_budget_invalid")
    identity = _runtime_identity(expected)
    deadline = clock() + seconds
    phase, detail, blockers = "unknown", None, None

    def result(status, code=None):
        value = {"action": "stop", "stop_status": status, "error_code": code,
                "pid": identity[1],
                "shutdown": {"phase": phase, "error_code": detail}}
        if detail == BUSY_STOP_CODE and blockers is not None:
            value["shutdown"]["blocking_tasks"] = blockers
        return value

    while True:
        try:
            current = json.loads((Path(private) / "health.json").read_text(encoding="utf-8"))
            current_identity = _runtime_identity(current)
        except (OSError, ValueError, RuntimeErrorCode):
            return result("unverified", "runtime_stop_health_unverified")
        if current_identity != identity:
            return result("generation_changed", "runtime_stop_generation_changed")
        shutdown = current.get("shutdown")
        shutdown = shutdown if isinstance(shutdown, dict) else {}
        raw_phase = shutdown.get("phase")
        phase = raw_phase if isinstance(raw_phase, str) and raw_phase in SHUTDOWN_PHASES else "unknown"
        detail = shutdown.get("error_code")
        detail = detail if isinstance(detail, str) and detail in SHUTDOWN_ERROR_CODES else None
        blockers = safe_stop_blockers(shutdown.get("blocking_tasks")) if detail == BUSY_STOP_CODE else None
        state = recorded_process_state(current["pid"], current.get("seen_at"))
        if current.get("state") == "stopped" and state in EXITED_PROCESS_STATES:
            return result("stopped")
        if state in EXITED_PROCESS_STATES:
            return result("incomplete", "runtime_stop_incomplete")
        if current.get("state") == "stop_blocked":
            return result("blocked", "runtime_stop_blocked")
        remaining = deadline - clock()
        if remaining <= 0:
            return result("timeout", "runtime_stop_wait_timeout")
        sleeper(min(.2, remaining))


# Windows 进程快照绑定：进程内只初始化一次（背景见
# docs/spec/MEMORY_LEAK_DIAGNOSIS_20261031.md）。早先在每次调用里现场定义
# Structure 类并重新 WinDLL，类型对象被 ctypes 引用住、GC 不回收，按调用次数增长。
if os.name == "nt":  # pragma: no cover - 平台分支
    import ctypes as _ctypes
    from ctypes import wintypes as _wt

    _kernel32 = _ctypes.WinDLL("kernel32", use_last_error=True)

    class _ProcessEntry(_ctypes.Structure):
        _fields_ = [
            ("dwSize", _wt.DWORD),
            ("cntUsage", _wt.DWORD),
            ("pid", _wt.DWORD),
            ("heap", _ctypes.c_size_t),
            ("module", _wt.DWORD),
            ("threads", _wt.DWORD),
            ("parent", _wt.DWORD),
            ("priority", _wt.LONG),
            ("flags", _wt.DWORD),
            ("exe", _wt.WCHAR * 260),
        ]

    _kernel32.CreateToolhelp32Snapshot.argtypes = [_wt.DWORD, _wt.DWORD]
    _kernel32.CreateToolhelp32Snapshot.restype = _wt.HANDLE
    _kernel32.Process32FirstW.argtypes = [
        _wt.HANDLE,
        _ctypes.POINTER(_ProcessEntry),
    ]
    _kernel32.Process32FirstW.restype = _wt.BOOL
    _kernel32.Process32NextW.argtypes = [
        _wt.HANDLE,
        _ctypes.POINTER(_ProcessEntry),
    ]
    _kernel32.Process32NextW.restype = _wt.BOOL
    _kernel32.CloseHandle.argtypes = [_wt.HANDLE]
    _kernel32.CloseHandle.restype = _wt.BOOL


def process_parents():
    """Read only PID ancestry (never command lines or credentials)."""
    if os.name!="nt":
        return {}
    handle=_kernel32.CreateToolhelp32Snapshot(2,0)
    if handle==_ctypes.c_void_p(-1).value:
        return {}
    try:
        row=_ProcessEntry();row.dwSize=_ctypes.sizeof(row);parents={}
        more=_kernel32.Process32FirstW(handle,_ctypes.byref(row))
        while more:
            parents[row.pid]=row.parent
            more=_kernel32.Process32NextW(handle,_ctypes.byref(row))
        return parents
    finally:
        _kernel32.CloseHandle(handle)


def is_owned_descendant(original_pid, reported_pid, parents):
    """Windows venv redirectors have a separate interpreter PID; retain original Popen."""
    seen=set()
    while isinstance(reported_pid,int) and reported_pid>0 and reported_pid not in seen:
        if reported_pid==original_pid:return True
        seen.add(reported_pid);reported_pid=parents.get(reported_pid)
    return False


def load_config(path):
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(config,dict) or config.get("schema") != "talk-runtime-config-1" or config.get("version") != 1 or not isinstance(config.get("project_id"),str) or not config["project_id"].strip():
        raise RuntimeErrorCode("runtime_config_invalid")
    url = urlparse(config.get("base_url", ""))
    if url.scheme != "http" or url.hostname not in ("127.0.0.1", "localhost") or url.username or url.password or url.query or url.fragment or url.path not in ("","/"):
        raise RuntimeErrorCode("runtime_loopback_required")
    for key in ("project_root", "operator_key_file", "key_root", "state_dir"):
        if not isinstance(config.get(key), str) or not Path(config[key]).is_absolute():
            raise RuntimeErrorCode("runtime_path_invalid")
    if not Path(config["project_root"]).is_dir():
        raise RuntimeErrorCode("runtime_project_missing")
    if any(Path(config[k]).resolve().is_relative_to(Path(config["project_root"]).resolve()) for k in ("key_root","operator_key_file")):
        raise RuntimeErrorCode("runtime_key_root_inside_project")
    specs = config.get("hosts", [])
    if not isinstance(specs, list) or any(not isinstance(s,dict) or not isinstance(s.get("member_id"),str) or not s["member_id"].strip() for s in specs) or len({s.get("member_id") for s in specs}) != len(specs):
        raise RuntimeErrorCode("runtime_host_config_invalid")
    commands = [config.get("api_argv")] + [s.get("argv") for s in specs]
    for argv in commands:
        if not isinstance(argv, list) or not argv or any(not isinstance(v, str) or not v for v in argv):
            raise RuntimeErrorCode("runtime_argv_invalid")
        if not Path(argv[0]).is_absolute() or not Path(argv[0]).is_file() or any(v.split("=",1)[0] in ("--key", "--api-key", "--operator-key") for v in argv):
            raise RuntimeErrorCode("runtime_argv_invalid")
    for spec in specs:
        if not spec.get("member_id") or not all(Path(spec.get(k, "")).is_absolute() for k in ("health_file", "drain_file")):
            raise RuntimeErrorCode("runtime_host_config_invalid")
        if not all(Path(spec[k]).resolve().is_relative_to(Path(config["state_dir"]).resolve()) for k in ("health_file", "drain_file")):
            raise RuntimeErrorCode("runtime_host_path_escape")
    if "{control_file}" not in config["api_argv"]:
        raise RuntimeErrorCode("runtime_api_control_required")
    kimi_recipe = config.get("kimi")
    if kimi_recipe is not None:
        if (not isinstance(kimi_recipe, dict) or type(kimi_recipe.get("enabled")) is not bool
                or not isinstance(kimi_recipe.get("task_profiles", {}), dict)
                or any(not isinstance(member, str) or not member or profile not in ("review", "tools")
                    for member, profile in kimi_recipe.get("task_profiles", {}).items())):
            raise RuntimeErrorCode("runtime_host_config_invalid")
    codex_recipe = config.get("codex")
    if codex_recipe is not None:
        if (not isinstance(codex_recipe, dict) or type(codex_recipe.get("enabled")) is not bool
                or not isinstance(codex_recipe.get("executable"), str)
                or not Path(codex_recipe["executable"]).is_absolute()
                or type(codex_recipe.get("auto_discover", False)) is not bool
                or not isinstance(codex_recipe.get("task_profiles", {}), dict)
                or any(not isinstance(member, str) or not member or profile not in ("review", "tools")
                    for member, profile in codex_recipe.get("task_profiles", {}).items())):
            raise RuntimeErrorCode("runtime_host_config_invalid")
    antigravity_recipe = config.get("antigravity")
    if antigravity_recipe is not None:
        if (not isinstance(antigravity_recipe, dict) or type(antigravity_recipe.get("enabled")) is not bool
                or not isinstance(antigravity_recipe.get("executable"), str)
                or not Path(antigravity_recipe["executable"]).is_absolute()
                or Path(antigravity_recipe["executable"]).name.lower() not in ("agy.exe", "agy")
                or not isinstance(antigravity_recipe.get("task_profiles", {}), dict)
                or any(not isinstance(member, str) or not member or profile not in ("review", "tools")
                    for member, profile in antigravity_recipe.get("task_profiles", {}).items())):
            raise RuntimeErrorCode("runtime_host_config_invalid")
    recipe=config.get("workbuddy")
    if recipe is not None and (not isinstance(recipe,dict) or any(not isinstance(recipe.get(k),str) or not Path(recipe[k]).is_absolute() for k in ("executable","models_home")) or not isinstance(recipe.get("key_files",{}),dict)):
        raise RuntimeErrorCode("runtime_workbuddy_config_invalid")
    if config.get("dsh") is not None:
        from scripts.dsh_connections import ConnectionSetupError, validate_dsh_config
        try:
            validate_dsh_config(config)
        except ConnectionSetupError as exc:
            raise RuntimeErrorCode(exc.code) from None
    return config


@contextlib.contextmanager
def launcher_lock(private):
    """OS锁随原进程退出释放；不依赖健康文件PID，也不接管其它进程。"""
    handle=(private/"launcher.lock").open("a+b")
    try:
        handle.seek(0,2)
        if handle.tell()==0:
            handle.write(b"0");handle.flush()
        handle.seek(0)
        try:
            if os.name=="nt":
                import msvcrt
                msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeErrorCode("runtime_already_running") from exc
        yield
    finally:
        handle.close()


class TalkRuntime:
    def __init__(self, config, *, client=None, spawn=None, clock=time.monotonic, sleeper=time.sleep, attach_api=False, diagnostics=None, config_path=None):
        self.config = config
        self.config_path = Path(config_path) if config_path else None
        self.project = config["project_id"]
        self.project_root = Path(config["project_root"])
        self.private = Path(config["state_dir"]) / "runtime"
        self.client = client
        self.spawn_override = spawn
        self.clock, self.sleep = clock, sleeper
        self.api = None
        self.attach_api = attach_api
        self.api_control_file = None
        self.hosts = {}
        self.statuses = {}
        self.worker = None
        self.worker_thread = None
        self.worker_error = None
        self.worker_completed_at = None
        self.effort_refreshed = False
        self.activation_id = uuid.uuid4().hex
        self.startup_client = client
        self.startup_probe_client = client
        self.startup_support = None
        self.startup_thread = None
        self.startup_state = "pending"
        self.startup_attempts = 0
        self.startup_next = 0.0
        self.startup_error = None
        self.stopping = False
        self.started_at = utcnow()
        self.operator = None
        self.failures = {}
        self.diagnostics = diagnostics or {}
        self._backend_state = None
        self._backend_seen = 0.0
        self.shutdown_phase = "idle"
        self.shutdown_pending = []
        self.shutdown_started_at = None
        self.shutdown_completed_at = None
        self.shutdown_error = None
        self.shutdown_blockers = None
        self._shutdown_seen = 0.0

    def event(self, event, *, context=None, exc=None, component="runtime"):
        journal = self.diagnostics.get(component)
        if journal:
            journal.emit(event, context=context, exc=exc)

    def request(self, method, path, body=None):
        return self.client.request(method, path, body)

    def roles(self):
        result = self.request("GET", f"/api/projects/{self.project}/roles")
        rows = result.get("data", []) if isinstance(result, dict) else result
        # 独立只读查询避免改变既有 roles 公共投影的精确键集合。
        layouts = self.request("GET", f"/api/projects/{self.project}/role-storage-layouts")
        layout_rows = layouts.get("data", []) if isinstance(layouts, dict) else layouts
        by_member = {row.get("member_id"): row.get("storage_layout")
                     for row in layout_rows if isinstance(row, dict)}
        for role in rows:
            if role.get("member_id") in by_member:
                role["storage_layout"] = by_member[role["member_id"]]
        return rows

    def spawn(self, label, argv):
        if self.spawn_override:
            return self.spawn_override(label, argv)
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        if label == "api" and self.config_path:
            env["TALK_RUNTIME_CONFIG"] = str(self.config_path.resolve())
        with (self.private / (label + ".out")).open("ab") as stdout, (self.private / (label + ".err")).open("ab") as stderr:
            return subprocess.Popen(argv, cwd=self.project_root, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, env=env,
                startupinfo=rsh._hidden_startupinfo(), **({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}))

    def health(self, state="running"):
        if self._backend_state != state or time.monotonic()-self._backend_seen >= 30:
            event = "backend_stopped" if state == "stopped" else "backend_heartbeat"
            self.event(event, context={"stage": "serve", "state": state})
            self._backend_state, self._backend_seen = state, time.monotonic()
        value = {"schema":"talk-runtime-health-1", "pid":os.getpid(), "started_at":self.started_at,
            "project_id":self.project, "activation_id":self.activation_id,
            "startup_state":self.startup_state, "startup_attempts":self.startup_attempts,
            "startup_error":self.startup_error,
            "seen_at":utcnow(), "state":state, "stopping":self.stopping,
            "child_pid":self.api.pid if self.api else None,
            "owns_original_popen":self.api is not None, "automatic_restart":False,
            "api_mode":"external" if self.attach_api else "owned",
            "hosts":self.statuses, "worker_in_flight":bool((self.worker_thread and self.worker_thread.is_alive())
                or (self.startup_thread and self.startup_thread.is_alive())),
            "worker_error":self.worker_error}
        value["shutdown"] = {"phase": self.shutdown_phase, "pending_members": self.shutdown_pending,
            "started_at": self.shutdown_started_at, "completed_at": self.shutdown_completed_at,
            "error_code": self.shutdown_error}
        blockers = safe_stop_blockers(self.shutdown_blockers)
        if self.shutdown_error == BUSY_STOP_CODE and blockers is not None:
            value["shutdown"]["blocking_tasks"] = blockers
        value["worker_completed_at"]=self.worker_completed_at
        try:
            rsh._publish_private_bytes(self.private / "health.json", json.dumps(value).encode())
        except (OSError, rsh.HostError):
            print("runtime_health_write_failed",file=sys.stderr)
        if self.api:
            compatibility = {"launcher_pid":os.getpid(),"child_pid":self.api.pid,
                "child_created_epoch":rsh.process_creation_time(self.api.pid),"state":state,
                "at_utc":utcnow(),"owns_original_popen":True,"automatic_restart":False}
            try:
                rsh._publish_private_bytes(Path(self.config["state_dir"]) / "api-service" / "health.json", json.dumps(compatibility).encode())
            except (OSError, rsh.HostError):
                print("runtime_api_health_write_failed",file=sys.stderr)

    def publish_capability(self):
        value = {"schema": "talk-runtime-capability-1", "runtime_protocol": "talk-runtime-1",
                 "manager_protocol": "talk-manager-1",
                 "supported_layouts": ["legacy", "workspace-v1"], "pid": os.getpid(),
                 "started_at": self.started_at, "written_at": utcnow()}
        try:
            rsh._publish_private_bytes(self.private / "capability.json", json.dumps(value).encode("utf-8"))
        except Exception:
            print("runtime_capability_write_failed", file=sys.stderr)

    def start_api(self):
        parsed = urlparse(self.config["base_url"])
        with socket.socket() as s:
            s.settimeout(.2)
            if s.connect_ex((parsed.hostname, parsed.port or 80)) == 0:
                raise RuntimeErrorCode("runtime_api_already_running")
        self.api_control_file = self.private / ("api-"+uuid.uuid4().hex+".stop")
        self.api = self.spawn("api", [str(self.api_control_file) if a=="{control_file}" else a for a in self.config["api_argv"]])

    def wait_api(self, seconds=30):
        deadline = self.clock() + seconds
        while self.clock() < deadline:
            if self.api is not None and self.api.poll() is not None:
                raise RuntimeErrorCode("runtime_api_exited")
            try:
                me = self.request("GET", "/api/members/me")
                if me.get("kind") != "human":
                    raise RuntimeErrorCode("runtime_operator_not_human")
                return
            except rsh.HostError:
                self.sleep(.25)
        raise RuntimeErrorCode("runtime_api_not_ready")

    def worker_tick(self):
        if self.stopping or self.worker is None or (self.worker_thread and self.worker_thread.is_alive()):
            return
        def run():
            try:
                self.worker.run_round()
                self.worker_error = None
                self.worker_completed_at = utcnow()
            except Exception as exc:
                # Only type/code goes into health; no HTTP body/Key/exception text.
                self.worker_error = getattr(exc, "code", None) or type(exc).__name__
                self.event("worker_exception", component="provision_worker", context={"stage": "serve", "error_code": self.worker_error}, exc=exc)
        self.worker_thread = threading.Thread(target=run, name="talk-provision", daemon=True)
        self.worker_thread.start()

    def startup_tick(self):
        """One bounded HTTP round off the health loop; never replay a completed boot."""
        if (self.stopping or self.startup_state in ("complete","failed","unsupported")
                or (self.startup_thread and self.startup_thread.is_alive()) or self.clock()<self.startup_next):
            return
        if self.startup_attempts>=8:
            self.startup_state="failed"
            self.startup_error=self.startup_error or "startup_round_limit"
            return
        self.startup_state="processing"
        def run():
            delay=5
            try:
                if self.startup_support is None:
                    try:
                        schema=self.startup_probe_client.request("GET","/openapi.json")
                    except Exception:
                        schema=None
                    # An ordinary 404 is not capability proof. Require a
                    # recognizable document plus the existing roles API.
                    if (isinstance(schema,dict) and isinstance(schema.get("openapi"),str)
                            and re.fullmatch(r"3\.\d+\.\d+",schema["openapi"])
                            and isinstance(schema.get("paths"),dict)):
                        paths=schema["paths"]
                        roles=paths.get("/api/projects/{project_id}/roles")
                        startup_path="/api/projects/{project_id}/role-services/startup"
                        target=paths.get(startup_path)
                        if isinstance(target,dict) and isinstance(target.get("post"),dict):
                            self.startup_support="supported"
                        elif (isinstance(roles,dict) and isinstance(roles.get("get"),dict)
                              and startup_path not in paths):
                            # A present Reference or unknown path item is not
                            # proof of absence; retain POST/retry and host gating.
                            self.startup_support="unsupported"
                if self.startup_support=="unsupported":
                    self.startup_state="unsupported"
                    self.startup_error="startup_api_unsupported"
                    return
                self.startup_attempts+=1
                result=self.startup_client.request("POST",f"/api/projects/{self.project}/role-services/startup",
                    {"activation_id":self.activation_id,"workspace_runtime_guard":True})
                if isinstance(result,dict):
                    for row in result.get("results") or []:
                        if (isinstance(row,dict)
                                and row.get("error_code")==rsh.WORKSPACE_RUNTIME_NOT_READY):
                            self.statuses[str(row.get("member_id"))]=rsh.workspace_runtime_not_ready_status()
                if (isinstance(result,dict) and result.get("activation_id")==self.activation_id
                        and result.get("complete") is True):
                    self.startup_state="complete";self.startup_error=None
                else:
                    self.startup_state="pending"
                    retry=result.get("retry_after_seconds") if isinstance(result,dict) else None
                    if type(retry) is int:delay=max(5,min(120,retry))
            except Exception as exc:
                self.startup_state="pending"
                # HostError codes are local stable codes; never copy an HTTP body.
                self.startup_error=type(exc).__name__
                delay=min(30,5*2**min(self.startup_attempts-1,3))
            finally:
                self.startup_next=self.clock()+delay
        self.startup_thread=threading.Thread(target=run,name="talk-project-startup",daemon=True)
        self.startup_thread.start()

    def workspace_role_context(self, role):
        """Build a fail-closed snapshot from the project and role authority APIs."""
        member = role.get("member_id")
        if not isinstance(member, str) or not member:
            raise ValueError("workspace_member_invalid")
        project_url = f"/api/projects/{quote(self.project, safe='')}"
        project = self.request("GET", project_url)
        roles = self.request("GET", project_url + "/roles")
        layouts = self.request("GET", project_url + "/role-storage-layouts")
        roles = roles.get("data") if isinstance(roles, dict) else roles
        layouts = layouts.get("data") if isinstance(layouts, dict) else layouts
        if not isinstance(project, dict) or not isinstance(roles, list) or not isinstance(layouts, list):
            raise ValueError("workspace_authority_invalid")
        matched_roles = [r for r in roles if isinstance(r, dict) and r.get("member_id") == member]
        matched_layouts = [r for r in layouts if isinstance(r, dict) and r.get("member_id") == member]
        if (len(matched_roles) != 1 or len(matched_layouts) != 1
                or matched_layouts[0].get("storage_layout") != "workspace-v1"
                or role.get("storage_layout") != "workspace-v1"
                or role.get("project_id", self.project) != self.project
                or matched_roles[0].get("project_id", self.project) != self.project
                or any(matched_roles[0].get(field) != role.get(field)
                       for field in ("runner", "model", "service", "binding_state", "archived"))):
            raise ValueError("workspace_authority_mismatch")
        registered = project.get("project_root_path")
        if not isinstance(registered, str) or not Path(registered).is_absolute() or Path(registered).resolve() != self.project_root.resolve():
            raise ValueError("workspace_project_root_mismatch")
        runner = (role.get("runner") or {}).get("runtime")
        runner_dir = {"codex": "codex", "kimi-code": "kimi", "dsh": "dsh", "workbuddy": "workbuddy", "antigravity": "antigravity"}.get(runner)
        if runner_dir is None:
            raise ValueError("workspace_runner_invalid")
        data_root = ROOT
        args = (data_root, self.project, member)
        context = {"data_root": str(data_root), "project_root": str(self.project_root.resolve()),
                   "project_id": self.project, "member_id": member, "layout": "workspace-v1",
                   "key": str(wp.key_path(*args, git_key_root=Path(self.config["key_root"]))),
                   "home": str(wp.native_home_dir(*args)),
                   "session": str(wp.execution_session_store_path(*args)),
                   "state": {"records": str(wp.records_dir(*args)), "control": str(wp.control_dir(*args)),
                             "manager": str(wp.manager_dir(*args, runner_dir))},
                   "logs": str(wp.logs_dir(*args)), "runner": runner}
        recipe = self.config.get(runner_dir) or {}
        for source in (self.config, recipe):
            for field, target in (("role_key_file", "key"), ("native_home", "home"),
                                  ("home", "home"), ("session_store", "session"),
                                  ("session_store_path", "session")):
                if field in source and (not isinstance(source[field], str) or not Path(source[field]).is_absolute()
                                        or wp._checked(Path(source[field])) != wp._checked(Path(context[target]))):
                    raise ValueError("workspace_override_mismatch")
            for field, target in (("key_files", "key"), ("native_homes", "home"), ("session_stores", "session")):
                values = source.get(field, {})
                if not isinstance(values, dict):
                    raise ValueError("workspace_override_invalid")
                if member in values and (not isinstance(values[member], str) or not Path(values[member]).is_absolute()
                                         or wp._checked(Path(values[member])) != wp._checked(Path(context[target]))):
                    raise ValueError("workspace_override_mismatch")
        return context

    def workspace_spec(self, role, host_spec=None):
        context = self.workspace_role_context(role)
        member, runner = context["member_id"], context["runner"]
        if runner == "workbuddy":
            if role.get("archived") or role.get("binding_state") != "bound":
                return None
            from scripts.runner_installations import workbuddy_recipe
            recipe = self.config.get("workbuddy") or workbuddy_recipe()
            if not recipe:
                return None
            spec = None
        else:
            spec = host_spec(self.config, role)
            if spec is None:
                return None
        key = Path(context["key"])
        if not key.is_file():
            self.statuses[member] = {"state": "key_not_configured"}
            return None
        identity = self.client.request("GET", "/api/members/me", key=key.read_text(encoding="utf-8").strip())
        if identity.get("id") != member or identity.get("kind") != "agent":
            self.statuses[member] = {"state": "identity_mismatch"}
            return None
        if runner == "workbuddy":
            argv = [sys.executable, "-B", "-X", "utf8", "-m", "scripts.workbuddy_role_host", "serve",
                    "--project", self.project, "--member", member, "--state-dir", self.config["state_dir"],
                    "--project-root", context["project_root"], "--base-url", self.config["base_url"],
                    "--workbuddy-executable", recipe["executable"], "--workbuddy-models-home", recipe["models_home"],
                    "--workbuddy-display-name", identity["display_name"], "--role-key-file", context["key"],
                    "--operator-key-file", self.config["operator_key_file"], "--runtime-verified", "workbuddy", "--apply"]
            spec = {"member_id": member, "argv": argv}
        else:
            spec["argv"][spec["argv"].index("--role-key-file") + 1] = context["key"]
        spec["argv"].extend(["--workspace-context", json.dumps(context, ensure_ascii=False, separators=(",", ":")),
                             "--key-root", str(self.config["key_root"])])
        private = Path(context["state"]["manager"])
        spec.update(health_file=str(private / "manager-health.json"), drain_file=str(private / "drain.request"),
                    workspace_context=context)
        return spec

    def workbuddy_spec(self, role):
        if role.get("archived") or role.get("binding_state") != "bound" or role.get("runner", {}).get("runtime") != "workbuddy":
            return None
        if rsh.is_workspace_v1(role):
            return self.workspace_spec(role)
        from scripts.runner_installations import workbuddy_recipe
        recipe = self.config.get("workbuddy") or workbuddy_recipe()
        if not recipe:
            return None
        member = role["member_id"]
        key = Path(recipe.get("key_files", {}).get(member) or key_file_path(Path(self.config["key_root"]), member))
        if not key.is_file():
            self.statuses[member] = {"state":"key_not_configured"}
            return None
        identity = self.client.request("GET", "/api/members/me", key=key.read_text(encoding="utf-8").strip())
        if identity.get("id") != member or identity.get("kind") != "agent":
            self.statuses[member] = {"state":"identity_mismatch"}
            return None
        private = Path(self.config["state_dir"]) / "workbuddy-native" / rsh._sanitize_token(self.project) / rsh._sanitize_token(member)
        argv = [sys.executable,"-B","-X","utf8","-m","scripts.workbuddy_role_host","serve",
            "--project",self.project,"--member",member,"--state-dir",self.config["state_dir"],
            "--project-root",str(self.project_root),"--base-url",self.config["base_url"],
            "--workbuddy-executable",recipe["executable"],"--workbuddy-models-home",recipe["models_home"],
            "--workbuddy-display-name",identity["display_name"],"--role-key-file",str(key),
            "--operator-key-file",self.config["operator_key_file"],"--runtime-verified","workbuddy","--apply"]
        return {"member_id":member,"argv":argv,"health_file":str(private/"manager-health.json"),"drain_file":str(private/"drain.request")}

    def kimi_spec(self, role):
        from scripts.kimi_role_host import host_spec
        if rsh.is_workspace_v1(role) and (role.get("runner") or {}).get("runtime") == "kimi-code":
            return self.workspace_spec(role, host_spec)
        spec = host_spec(self.config, role)
        if spec is None:
            return None
        member = spec["member_id"]
        key = key_file_path(Path(self.config["key_root"]), member)
        if not key.is_file():
            self.statuses[member] = {"state": "key_not_configured"}
            return None
        identity = self.client.request("GET", "/api/members/me", key=key.read_text(encoding="utf-8").strip())
        if identity.get("id") != member or identity.get("kind") != "agent":
            self.statuses[member] = {"state": "identity_mismatch"}
            return None
        return spec

    def codex_spec(self, role):
        from scripts.codex_role_host import host_spec
        if rsh.is_workspace_v1(role) and (role.get("runner") or {}).get("runtime") == "codex":
            return self.workspace_spec(role, host_spec)
        spec = host_spec(self.config, role)
        if spec is None:
            return None
        member = spec["member_id"]
        key = key_file_path(Path(self.config["key_root"]), member)
        if not key.is_file():
            self.statuses[member] = {"state": "key_not_configured"}
            return None
        identity = self.client.request("GET", "/api/members/me", key=key.read_text(encoding="utf-8").strip())
        if identity.get("id") != member or identity.get("kind") != "agent":
            self.statuses[member] = {"state": "identity_mismatch"}
            return None
        return spec

    def dsh_spec(self, role):
        from scripts.dsh_role_host import host_spec
        if rsh.is_workspace_v1(role) and (role.get("runner") or {}).get("runtime") == "dsh":
            return self.workspace_spec(role, host_spec)
        spec = host_spec(self.config, role)
        if spec is None:
            return None
        member = spec["member_id"]
        key = key_file_path(Path(self.config["key_root"]), member)
        if not key.is_file():
            self.statuses[member] = {"state": "key_not_configured"}
            return None
        identity = self.client.request("GET", "/api/members/me", key=key.read_text(encoding="utf-8").strip())
        if identity.get("id") != member or identity.get("kind") != "agent":
            self.statuses[member] = {"state": "identity_mismatch"}
            return None
        return spec

    def antigravity_spec(self, role):
        from scripts.antigravity_role_host import host_spec
        if rsh.is_workspace_v1(role) and (role.get("runner") or {}).get("runtime") == "antigravity":
            return self.workspace_spec(role, host_spec)
        spec = host_spec(self.config, role)
        if spec is None:
            return None
        member = spec["member_id"]
        key = key_file_path(Path(self.config["key_root"]), member)
        if not key.is_file():
            self.statuses[member] = {"state": "key_not_configured"}
            return None
        identity = self.client.request("GET", "/api/members/me", key=key.read_text(encoding="utf-8").strip())
        if identity.get("id") != member or identity.get("kind") != "agent":
            self.statuses[member] = {"state": "identity_mismatch"}
            return None
        return spec

    def _terminate_orphan_bridge(self, member, spec):
        """Stop only an idle local instance whose process identity is verifiable."""
        if self.stopping:
            return False
        pid = None
        try:
            health = Path(spec["health_file"])
            if not health.is_file():
                return False
            manager = json.loads(health.read_text(encoding="utf-8"))
            manager_pid = manager.get("pid")
            if (type(manager_pid) is not int or manager_pid <= 0
                    or recorded_process_state(manager_pid, manager.get("seen_at")) not in EXITED_PROCESS_STATES):
                return False
            path = f"/api/instances?member_id={quote(member, safe='')}"

            def instances():
                payload = self.request("GET", path)
                rows = payload.get("data", []) if isinstance(payload, dict) else payload
                if not isinstance(rows, list):
                    raise ValueError("invalid instance response")
                return rows

            terminated = False
            for row in instances():
                if not isinstance(row, dict):
                    continue
                candidate = row.get("pid")
                instance_id = row.get("id")
                if (instance_id is None or isinstance(instance_id, bool)
                        or row.get("member_id") != member or row.get("project_id") != self.project
                        or row.get("host") != (self.config.get("host") or socket.gethostname())
                        or row.get("status") != "idle"
                        or "current_task_id" not in row or row["current_task_id"] is not None
                        or isinstance(candidate, bool) or not isinstance(candidate, int) or candidate <= 0):
                    continue
                started = rsh._parse_iso(row.get("process_started_at"))
                if started is None:
                    continue
                # On platforms without a pinned handle, retain the existing process-state guard.
                if not _ORPHAN_WINDOWS and recorded_process_state(candidate, row.get("process_started_at")) != "present":
                    continue
                handle = None
                try:
                    if _ORPHAN_WINDOWS:
                        handle = _open_orphan_process(candidate)
                        if not handle:
                            continue
                        created = _orphan_handle_creation_time(handle)
                    else:
                        created = rsh.process_creation_time(candidate)
                    # A recorded start may precede actual creation by up to 5s;
                    # a larger difference is treated as PID reuse.
                    if created is None or abs(created - started.timestamp()) > 5:
                        continue
                    matches = [item for item in instances() if isinstance(item, dict) and item.get("id") == instance_id]
                    if len(matches) != 1:
                        continue
                    current = matches[0]
                    if (current.get("pid") != candidate or current.get("status") != "idle"
                            or "current_task_id" not in current or current["current_task_id"] is not None
                            or current.get("member_id") != member or current.get("project_id") != self.project
                            or current.get("host") != row.get("host")
                            or current.get("process_started_at") != row.get("process_started_at")):
                        continue
                    # The server has no atomic idle fence: this does not guarantee a busy role
                    # cannot be killed; only local orphans idle in both queries are handled.
                    pid = candidate
                    if _ORPHAN_WINDOWS:
                        _terminate_orphan_handle(handle)
                    else:
                        os.kill(pid, signal.SIGTERM)
                finally:
                    if handle:
                        _close_orphan_handle(handle)
                deadline = time.monotonic() + 5
                while True:
                    state = recorded_process_state(pid, row.get("process_started_at"))
                    if state in EXITED_PROCESS_STATES:
                        terminated = True
                        outcome = "terminated"
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        outcome = "timeout"
                        break
                    self.sleep(min(0.1, remaining))
                self.event("orphan_bridge_terminated", context={"member_id": member, "pid": pid, "outcome": outcome})
                pid = None
            return terminated
        except Exception:
            self.event("orphan_bridge_terminated", context={"member_id": member, "pid": pid, "outcome": "failed"})
            return False

    def reconcile_hosts(self, roles):
        parents=process_parents()
        by_id = {r["member_id"]:r for r in roles}
        specs = {s["member_id"]:dict(s) for s in self.config.get("hosts", [])}
        workspace_roles = {r["member_id"] for r in roles if rsh.is_workspace_v1(r)}
        workspace_enabled = workspace_runtime_enabled()
        for member in workspace_roles:
            # A fixed legacy recipe must never receive a workspace role.
            specs.pop(member, None)
            if not workspace_enabled:
                self.statuses[member] = rsh.workspace_runtime_not_ready_status()
        configured_members = set(specs)
        for role in roles:
            if role["member_id"] in workspace_roles and not workspace_enabled:
                continue
            if role["member_id"] not in specs:
                try:
                    spec = (
                        self.workbuddy_spec(role)
                        or self.kimi_spec(role)
                        or self.codex_spec(role)
                        or self.dsh_spec(role)
                        or self.antigravity_spec(role)
                    )
                except (rsh.HostError,OSError,ValueError):
                    self.statuses[role["member_id"]]={"state":"identity_check_failed"}
                    continue
                if spec:
                    specs[spec["member_id"]] = spec
        for member, spec in specs.items():
            role = by_id.get(member)
            if role is not None and (role.get("archived") or role.get("deletion")):
                continue
            if member in workspace_roles and not workspace_enabled:
                continue
            owned = self.hosts.get(member)
            needs_host = _needs_host(role)
            if role is None and owned:
                continue
            if owned:
                if owned["process"].poll() is None:
                    state="starting"
                    try:
                        facts=json.loads(Path(spec["health_file"]).read_text(encoding="utf-8"))
                        seen=rsh._parse_iso(facts.get("seen_at"))
                        if is_owned_descendant(owned["process"].pid,facts.get("pid"),parents) and facts.get("state")=="serving" and seen and (datetime.now(timezone.utc)-seen).total_seconds()<30:
                            state="serving"
                        else:
                            state="manager_unverified"
                    except (OSError,ValueError):
                        pass
                    self.statuses[member] = {"state":state,"pid":owned["process"].pid}
                    if state=="serving":self.statuses[member]["interpreter_pid"]=facts["pid"]
                    continue
                # An exited manager never grants adoption of its previous native children.
                self.event("host_exited", context={"member_id": member, "returncode": owned["process"].poll(), "outcome": "failed"})
                self.hosts.pop(member)
                if needs_host:
                    prior = self.failures.get(member,{"count":0})
                    self.failures[member] = {"count":prior["count"]+1,"generation":(role.get("service") or {}).get("generation"),"retry_at":self.clock()+min(30,2**(prior["count"]+1))}
                else:
                    self.failures.pop(member, None)
            service_value = role.get("service") if role is not None else None
            service = service_value if isinstance(service_value, dict) else {}
            failures = self.failures.get(member)
            if failures and failures["generation"] != service.get("generation"):
                self.failures.pop(member); failures = None
            if not needs_host:
                self.failures.pop(member, None)
            if needs_host and failures and (failures["count"]>=3 or self.clock()<failures["retry_at"]):
                self.statuses[member] = {"state":"manager_failed","attempts":failures["count"]}
                continue
            existing = None
            health = Path(spec["health_file"])
            if health.is_file():
                try:
                    existing = json.loads(health.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    self.statuses[member] = {"state":"health_unreadable"}
                    continue
            if existing:
                process_state=recorded_process_state(existing.get("pid"), existing.get("seen_at"))
                if process_state not in ("absent","exited","previous_boot","pid_reused"):
                    pid = existing.get("pid")
                    if process_state != "present" or (existing.get("activation_id") and existing.get("activation_id") == self.activation_id):
                        reason = "orphan_host_unverified" if process_state != "present" else "orphan_host_current_activation"
                        self.statuses[member] = {"state":"recovery_required", "pid":pid, "reason":reason}
                        continue
                    handle = None
                    outcome = "failed"
                    verified = False
                    try:
                        # Pin the PID before reading argv, including when creation time is unavailable.
                        if not _ORPHAN_WINDOWS or type(pid) is not int or pid <= 0:
                            raise ValueError("orphan_host_unverified")
                        handle = _open_orphan_process(pid)
                        if not handle:
                            raise OSError("orphan_host_open_failed")
                        created = _orphan_handle_creation_time(handle)
                        if not (_orphan_host_matches(pid, spec["argv"], self.project, member) or
                                (member in configured_members and
                                 _configured_host_matches(pid, spec["argv"], self.project, member, existing))):
                            self.statuses[member] = {"state":"recovery_required", "pid":pid, "reason":"orphan_host_unverified"}
                            continue
                        verified = True
                        observed = service.get("observed")
                        readiness = service.get("readiness_service")
                        desired = service.get("desired")
                        if _service_is_serving(service):
                            self.statuses[member] = {"state":"external_manager", "pid":pid, "reason":"orphan_host_serving"}
                            continue
                        if (not isinstance(service_value, dict) or
                                observed not in ("stopped", "failed", "unknown", "not_started") or
                                readiness not in ("pending", "failed", "unknown") or desired != "stopped"):
                            self.statuses[member] = {"state":"external_manager", "pid":pid, "reason":"orphan_host_unknown"}
                            continue
                        if created is not None:
                            result = terminate_orphan(pid, created)
                            if not result.get("exit_confirmed"):
                                raise OSError("orphan_host_exit_unconfirmed")
                            outcome = "already_exited" if result.get("already_exited") else "terminated"
                        else:
                            # The open handle pins the verified process even without creation time.
                            from ctypes import wintypes
                            code = wintypes.DWORD()
                            get_exit = rsh._kernel32.GetExitCodeProcess
                            get_exit.argtypes = [wintypes.HANDLE, rsh._ctypes.POINTER(wintypes.DWORD)]
                            get_exit.restype = wintypes.BOOL
                            if not get_exit(handle, rsh._ctypes.byref(code)):
                                raise OSError("orphan_host_exit_unverified")
                            if code.value != 259:
                                outcome = "already_exited"
                            else:
                                _terminate_orphan_handle(handle)
                                deadline = time.monotonic() + 5
                                while time.monotonic() < deadline:
                                    if not get_exit(handle, rsh._ctypes.byref(code)):
                                        raise OSError("orphan_host_exit_unverified")
                                    if code.value != 259:
                                        outcome = "terminated"
                                        break
                                    time.sleep(0.05)
                                if outcome == "failed":
                                    raise OSError("orphan_host_exit_unconfirmed")
                    except (OSError, ValueError, rsh.HostError, subprocess.SubprocessError):
                        if recorded_process_state(pid, existing.get("seen_at")) in ("absent", "exited"):
                            outcome = "already_exited"
                        else:
                            self.statuses[member] = {"state":"recovery_required", "pid":pid, "reason":"orphan_host_termination_failed" if verified else "orphan_host_unverified"}
                    finally:
                        if handle:
                            _close_orphan_handle(handle)
                    self.event("orphan_host_terminated", context={"member_id":member, "pid":pid, "outcome":outcome})
                    if outcome == "failed":
                        continue
            if role is None:
                continue
            if service.get("ownership_held"):
                self._terminate_orphan_bridge(member, spec)
                self.statuses[member] = {"state":"recovery_required"}
                continue
            if not needs_host:
                self.statuses[member] = {"state":"stopped"}
                continue
            if Path(spec["drain_file"]).exists():
                self.statuses[member] = {"state":"drain_marker_present"}
                continue
            try:
                process = self.spawn("host-"+rsh._sanitize_token(member), spec["argv"])
            except OSError as exc:
                self.event("host_start_failed", context={"member_id": member, "stage": "startup"}, exc=exc)
                count=self.failures.get(member,{"count":0})["count"]+1
                self.failures[member]={"count":count,"generation":service.get("generation"),"retry_at":self.clock()+min(30,2**count)}
                self.statuses[member]={"state":"manager_failed","attempts":count}
                continue
            self.hosts[member] = {"process":process,"spec":spec}
            self.statuses[member] = {"state":"starting","pid":process.pid}
            self.event("host_started", context={"member_id": member, "child_pid": process.pid, "stage": "startup"})

    def reconcile_tick(self):
        # Run every loop once startup recovery has finished. Provisioning may
        # finish on any tick; never defer new managers to a long timer.
        self.worker_tick()
        roles = self.roles()
        self.reconcile_deletions(roles)
        self.reconcile_hosts(roles)
        if not self.effort_refreshed:
            self.effort_refreshed = True
            threading.Thread(target=self.refresh_dsh_efforts, args=(roles,),
                             name="talk-effort-refresh", daemon=True).start()

    def _dsh_reasoning_effort(self, member):
        """读取 DSH 角色 patch 里的 reasoningEffort；没有就返回 None（不猜）。"""
        import re
        from pathlib import Path
        root = Path(self.config["state_dir"]) / "native" / self.project / rsh._sanitize_token(member)
        if not root.is_dir():
            return None
        for path in sorted(root.glob("model-*.patch.yml")):
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            match = re.search(r"^\s*reasoningEffort:\s*([A-Za-z]+)\s*$", text, re.MULTILINE)
            if match:
                return match.group(1).strip().lower()
        return None

    def refresh_dsh_efforts(self, roles):
        """启动时一次性把 DSH 角色的 patch 强度回填到绑定（尽力而为，失败只记事件）。"""
        from urllib.parse import quote
        for role in roles:
            if (role.get("runner") or {}).get("runtime") != "dsh":
                continue
            member = role.get("member_id")
            if not member:
                continue
            effort = self._dsh_reasoning_effort(member)
            if not effort:
                continue
            try:
                self.request(
                    "POST",
                    f"/api/projects/{quote(self.project, safe='')}/roles/{quote(member, safe='')}/binding/default-effort",
                    {"default_effort": effort},
                )
            except Exception as exc:  # noqa: BLE001 - 刷新失败不影响宿主/服务
                self.event("dsh_effort_refresh_failed", context={"member_id": member}, exc=exc)

    def reconcile_deletions(self, roles):
        from scripts.role_delete import cleanup
        from urllib.parse import quote
        for role in roles:
            deletion = role.get("deletion") or {}
            if deletion.get("status") not in ("pending", "cleaning"):
                continue
            expiry = rsh._parse_iso(deletion.get("lease_expires_at"))
            if deletion.get("status") == "cleaning" and expiry and expiry > datetime.now(timezone.utc):
                continue
            member = role["member_id"]
            base = f"/api/projects/{quote(self.project,safe='')}/roles/{quote(member,safe='')}/deletion"
            receipt = self.request("POST", base+"/claim", {"revision":deletion["revision"]})
            project = self.request("GET", f"/api/projects/{quote(self.project,safe='')}")
            registered = project.get("project_root_path")
            import hashlib
            digest = hashlib.sha256(json.dumps(self.config,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()
            if not registered or Path(registered).resolve() != self.project_root.resolve() or receipt.get("cleanup_config_digest") != digest:
                from scripts.role_delete import STEPS
                result = {"outcome":"failed", "steps":{step:"failed" if step=="manager" else "pending" for step in STEPS},
                          "error_code":"local_runtime_required" if not receipt.get("cleanup_config_digest") else "runtime_config_changed"}
            else:
                result = cleanup(self, member, receipt, role) if role.get("storage_layout") == "workspace-v1" else cleanup(self, member, receipt)
            self.request("POST", base+"/report", {"lease_token":receipt["lease_token"],
                "revision":receipt["revision"], **result})
            break  # One bounded cleanup per tick; roles/API/worker remain responsive.

    def reload_api(self):
        if self.api is None:
            raise RuntimeErrorCode("runtime_api_not_owned")
        try:
            self._stop_api()
        except RuntimeErrorCode as exc:
            if getattr(exc, "code", None) != "runtime_api_stop_timeout":
                raise
            # 2026-10-30 实测：宿主长期保持 WebSocket，uvicorn 的优雅关闭会一直等连接，
            # 旧 API 不退出就永远起不了新的（reload 标记反复重试）。reload 是受控重启，
            # 超时后按进程结束旧子进程，API 无本地状态，客户端重连即可。
            self._force_stop_api()
        self.start_api()
        self.wait_api()
        # Existing hosts/Popen owners deliberately remain untouched.

    def _force_stop_api(self):
        if self.api is None or self.api.poll() is not None:
            return
        try:
            self.api.terminate()
            self.api.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            try:
                self.api.kill()
                self.api.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                raise RuntimeErrorCode("runtime_api_stop_timeout") from None
        if self.api_control_file is not None and self.api_control_file.exists():
            self.api_control_file.unlink()

    def _normalized_loopback_url(self, value):
        parsed = urlparse(str(value or ""))
        host = (parsed.hostname or "").lower()
        if host == "localhost":
            host = "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        return (parsed.scheme.lower(), host, port)

    def _own_database_path(self):
        try:
            own_pointer = json.loads((self.project_root / ".talk" / "runtime.local.json").read_text(encoding="utf-8"))
            if (isinstance(own_pointer, dict) and own_pointer.get("schema") == "talk-local-runtime-1"
                    and isinstance(own_pointer.get("database_file"), str)
                    and Path(own_pointer["database_file"]).is_absolute()):
                return Path(own_pointer["database_file"]).resolve()
        except (OSError, ValueError):
            pass
        try:
            import tomllib
            cfg_path = Path(os.environ.get("TALK_CONFIG") or ROOT / "config.toml")
            with cfg_path.open("rb") as stream:
                db_raw = tomllib.load(stream)["storage"]["db_path"]
            db_path = Path(db_raw)
            if not db_path.is_absolute():
                db_path = Path(os.environ.get("TALK_HOME") or ROOT) / db_path
            return db_path.resolve()
        except Exception:
            return None

    def _stop_attached_runtimes(self):
        """Stop running sibling workspace runtimes before shutting down an owned API."""
        if self.api is None:
            return
        if self.api.poll() is not None:
            return
        from server.local_runtime import is_runtime_running
        own_db = self._own_database_path()
        if own_db is None:
            return
        try:
            payload = self.request("GET", "/api/projects")
        except Exception:
            if self.api.poll() is None:
                raise RuntimeErrorCode("runtime_attached_stop_failed") from None
            return
        rows = payload.get("data") if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            return
        own_url = self._normalized_loopback_url(self.config.get("base_url"))
        targets = []
        seen_configs = set()
        if self.config_path is not None:
            try:
                seen_configs.add(os.path.normcase(str(self.config_path.resolve())))
            except (OSError, ValueError):
                pass
        seen_states = set()
        try:
            seen_states.add(os.path.normcase(str(Path(self.config["state_dir"]).resolve())))
        except (OSError, ValueError):
            pass
        for row in rows:
            if not isinstance(row, dict):
                continue
            pid = row.get("project_id")
            root_raw = row.get("project_root_path")
            if not isinstance(pid, str) or not pid or pid == self.project or not isinstance(root_raw, str):
                continue
            root = Path(root_raw)
            if not root.is_absolute():
                continue
            try:
                pointer = json.loads((root / ".talk" / "runtime.local.json").read_text(encoding="utf-8"))
                if not isinstance(pointer, dict) or pointer.get("schema") != "talk-local-runtime-1":
                    continue
                db_raw = pointer.get("database_file")
                if not isinstance(db_raw, str) or not Path(db_raw).is_absolute() or Path(db_raw).resolve() != own_db:
                    continue
                cfg_raw = pointer.get("config_file")
                if not isinstance(cfg_raw, str) or not Path(cfg_raw).is_absolute():
                    continue
                cfg_path = Path(cfg_raw).resolve()
                cfg_key = os.path.normcase(str(cfg_path))
                if cfg_key in seen_configs or not cfg_path.is_file():
                    continue
                cfg = load_config(cfg_path)
                state_key = os.path.normcase(str(Path(cfg["state_dir"]).resolve()))
                if (state_key in seen_states
                        or cfg.get("project_id") != pid
                        or Path(cfg["project_root"]).resolve() != root.resolve()
                        or self._normalized_loopback_url(cfg.get("base_url")) != own_url):
                    continue
                if is_runtime_running(cfg):
                    seen_configs.add(cfg_key)
                    seen_states.add(state_key)
                    targets.append(str(cfg_path))
            except Exception:
                continue
        if not targets:
            return
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        processes = []
        try:
            for cfg_path in targets:
                processes.append(subprocess.Popen(
                    [sys.executable, "-B", "-X", "utf8", "-m", "scripts.talk_runtime",
                     "stop", "--config", cfg_path, "--apply", "--wait", "--wait-seconds", "90"],
                    cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    **({"creationflags": flags, "startupinfo": rsh._hidden_startupinfo()} if os.name == "nt" else {}),
                ))
        except OSError:
            for proc in processes:
                try:
                    proc.wait(timeout=5)
                except Exception:
                    pass
            raise RuntimeErrorCode("runtime_attached_stop_failed") from None
        deadline = self.clock() + 100
        while True:
            pending = [proc for proc in processes if proc.poll() is None]
            if not pending:
                break
            remaining = deadline - self.clock()
            if remaining <= 0:
                for proc in pending:
                    try:
                        proc.terminate()
                        proc.wait(timeout=2)
                    except Exception:
                        pass
                raise RuntimeErrorCode("runtime_attached_stop_failed")
            self._shutdown_progress("stopping_api")
            self.sleep(min(1.0, remaining))
        codes = [proc.returncode for proc in processes]
        if any(code != 0 for code in codes):
            raise RuntimeErrorCode("runtime_attached_stop_failed")

    def _stop_api(self):
        if self.api and self.api.poll() is None:
            if self.api_control_file is None:
                raise RuntimeErrorCode("runtime_api_control_missing")
            self.api_control_file.write_text("talk-runtime-stop\n",encoding="utf-8")
            try:
                self.api.wait(timeout=30)
            except subprocess.TimeoutExpired as exc:
                raise RuntimeErrorCode("runtime_api_stop_timeout") from exc
            if self.api_control_file.read_text(encoding="utf-8")=="talk-runtime-stop\n":
                self.api_control_file.unlink()

    def _shutdown_progress(self, phase, pending=()):
        pending = list(pending)
        changed = phase != self.shutdown_phase or pending != self.shutdown_pending
        self.shutdown_phase, self.shutdown_pending = phase, pending
        if changed or self.clock() - self._shutdown_seen >= 2:
            self.health("stopping")
            self._shutdown_seen = self.clock()

    def _shutdown_join(self, thread, seconds, error):
        deadline = self.clock() + seconds
        while thread and thread.is_alive():
            remaining = deadline - self.clock()
            if remaining <= 0:
                raise RuntimeErrorCode(error)
            thread.join(timeout=min(2, remaining))
            self._shutdown_progress(self.shutdown_phase, self.shutdown_pending)

    def _shutdown_roles(self):
        try:
            return {r["member_id"]:r for r in self.roles()}
        except rsh.HostError as exc:
            if exc.code == "project not found":
                return {}
            raise

    def stop(self):
        self.stopping = True
        self.shutdown_started_at = self.shutdown_started_at or utcnow()
        previous_shutdown_error = self.shutdown_error
        self.shutdown_error = None
        self.shutdown_blockers = None
        self._shutdown_progress("waiting_startup")  # Invalidates startup before awaiting its writer.
        self.event("backend_stopping", context={"stage": "shutdown"})
        self._shutdown_join(self.startup_thread, 70, "runtime_startup_stop_timeout")
        self._shutdown_progress("waiting_worker")
        if self.worker:
            self.worker.request_stop()
        self._shutdown_join(self.worker_thread, 130, "runtime_worker_stop_timeout")
        self._shutdown_progress("stopping_roles", self.hosts)
        for member, owned in self.hosts.items():
            if owned["process"].poll() is None:
                # Human-authenticated ordinary stop; the original manager verifies its Popen.
                roles = self._shutdown_roles()
                service = roles.get(member, {}).get("service") or {}
                if service.get("can_stop"):
                    try:
                        self.request("POST", f"/api/projects/{self.project}/roles/{member}/service/stop")
                    except rsh.HostError as exc:
                        if exc.code == BUSY_STOP_CODE:
                            self.shutdown_blockers = safe_stop_blockers(getattr(exc, "stop_blockers", None))
                        raise
        deadline = self.clock() + 90
        while self.clock() < deadline:
            roles = self._shutdown_roles()
            waiting = [member for member in self.hosts if roles.get(member, {}).get("service", {}).get("ownership_held")]
            self._shutdown_progress("stopping_roles", waiting)
            if not waiting:
                break
            self.sleep(.5)
        else:
            raise RuntimeErrorCode("runtime_role_stop_timeout")
        pending = [m for m, h in self.hosts.items() if h["process"].poll() is None]
        self._shutdown_progress("draining_hosts", pending)
        for member, owned in self.hosts.items():
            if owned["process"].poll() is not None:
                marker=Path(owned["spec"]["drain_file"])
                if owned.get("drain_marker_written") and marker.is_file() and marker.read_text(encoding="utf-8")=="talk-runtime-stop\n":
                    marker.unlink()
                self.statuses.setdefault(member, {})["state"] = "stopped"
                continue
            health = json.loads(Path(owned["spec"]["health_file"]).read_text(encoding="utf-8"))
            if health.get("owned_launches"):
                deadline = self.clock() + 10
                while health.get("owned_launches") and self.clock() < deadline:
                    self.sleep(.25)
                    self._shutdown_progress("draining_hosts", pending)
                    health = json.loads(Path(owned["spec"]["health_file"]).read_text(encoding="utf-8"))
                if health.get("owned_launches"):
                    raise RuntimeErrorCode("runtime_manager_not_drained")
            marker = Path(owned["spec"]["drain_file"])
            if marker.exists() and not owned.get("drain_marker_written"):
                raise RuntimeErrorCode("runtime_existing_drain_marker")
            if not owned.get("drain_marker_written"):
                marker.write_text("talk-runtime-stop\n",encoding="utf-8")
                owned["drain_marker_written"]=True
            deadline = self.clock() + 25
            while owned["process"].poll() is None:
                remaining = deadline - self.clock()
                if remaining <= 0:
                    raise RuntimeErrorCode("runtime_host_stop_timeout")
                try:
                    owned["process"].wait(timeout=min(2, remaining))
                except subprocess.TimeoutExpired:
                    self._shutdown_progress("draining_hosts", pending)
            self.statuses.setdefault(member, {})["state"] = "stopped"
            pending.remove(member)
            self._shutdown_progress("draining_hosts", pending)
            if marker.read_text(encoding="utf-8") == "talk-runtime-stop\n":
                marker.unlink()
        self._shutdown_progress("stopping_api")
        self._stop_attached_runtimes()
        self._stop_api()
        self.shutdown_phase = "complete"
        self.shutdown_pending = []
        self.shutdown_completed_at = utcnow()
        if previous_shutdown_error is not None and self.worker_error == previous_shutdown_error:
            self.worker_error = None
        self.health("stopped")

    def serve(self):
        if not self.diagnostics:
            from bridges.backend_diagnostics import runtime_journals
            self.diagnostics = runtime_journals(self.project_root, self.project)
        self.event("backend_starting", context={"stage": "startup"})
        try:
            self._serve()
        except BaseException as exc:
            self.event("backend_failed", context={"stage": "shutdown" if self.stopping else "startup",
                "error_code": getattr(exc, "code", None)}, exc=exc)
            raise
        finally:
            for journal in self.diagnostics.values():
                journal.close()

    def _serve(self):
        rsh.ensure_private_dir(self.private)
        if os.name == "nt":
            for label, directory in (("state_dir", Path(self.config["state_dir"])), ("runtime", self.private)):
                ok, detail = rsh._windows_verify_private_acl(directory)
                if not ok:
                    print(f"state_dir_insecure: {label} ACL check failed: {detail}; inspect directory ACL and inheritance", file=sys.stderr, flush=True)
        rsh.ensure_private_dir(Path(self.config["state_dir"])/"api-service")
        self.operator = Path(self.config["operator_key_file"]).read_text(encoding="utf-8").strip()
        for journal in self.diagnostics.values():
            journal.secrets = (*journal.secrets, self.operator)
        self.client = self.client or rsh.TalkHostClient(self.config["base_url"],self.operator,timeout=5)
        self.startup_client = self.startup_client or rsh.TalkHostClient(self.config["base_url"],self.operator,timeout=65)
        self.startup_probe_client = self.startup_probe_client or rsh.TalkHostClient(self.config["base_url"],self.operator,timeout=3)
        try:
            if not self.attach_api:
                self.start_api()
            self.health("waiting_api")
            self.wait_api()
            if self.config.get("provision_worker", True):
                self.event("backend_starting", component="provision_worker", context={"stage": "startup"})
                self.worker = RoleProvisionWorker(project_id=self.project,host_label=self.config.get("host") or socket.gethostname(),
                    project_root=self.project_root,key_root=Path(self.config["key_root"]),operator_key=self.operator,
                    base_url=self.config["base_url"],enabled=True,apply=True,timeout_seconds=5,io_budget_seconds=120,
                    cli_executable=self.config.get("provision_cli_executable"), diagnostics=self.diagnostics.get("provision_worker"))
                self.event("backend_ready", component="provision_worker", context={"stage": "startup"})
            self.event("backend_ready", context={"stage": "startup"})
        except Exception as exc:
            self.event("backend_failed", context={"stage": "startup", "error_code": getattr(exc, "code", None)}, exc=exc)
            # Startup has not created a manager yet; close only our API child.
            self._stop_api()
            self.health("startup_failed")
            raise
        self.publish_capability()
        while not self.stopping:
            if (self.private/"stop.request").exists():
                break
            reload_file = self.private/"reload-api.request"
            if reload_file.exists():
                try:
                    self.reload_api()
                    reload_file.unlink()
                except (RuntimeErrorCode,rsh.HostError,OSError) as exc:
                    self.worker_error=getattr(exc,"code",None) or type(exc).__name__
                    self.event("runtime_exception", context={"stage": "serve", "error_code": self.worker_error}, exc=exc)
            if self.api is not None and self.api.poll() is not None:
                # Keep every original host Popen alive. A user reload can restore API;
                # this is deliberately not unbounded role/API auto-restart.
                self.health("api_exited")
                self.sleep(2)
                continue
            try:
                self.health()
                self.startup_tick()
                # Keep the old manager evidence intact until cold-boot recovery
                # has finished. Provisioning can also create replacement hosts.
                self.health()
                if self.startup_state not in ("complete","failed","unsupported") or (self.startup_thread and self.startup_thread.is_alive()):
                    self.sleep(2)
                    continue
                self.reconcile_tick()
            except (rsh.HostError, OSError, ValueError) as exc:
                self.worker_error = getattr(exc, "code", None) or type(exc).__name__
                self.event("runtime_exception", context={"stage": "serve", "error_code": self.worker_error}, exc=exc)
            self.health()
            self.sleep(2)
        self.health("stopping")
        while True:
            try:
                if self.api is not None and self.api.poll() is not None:
                    self.reload_api()
                self.stop()
                break
            except (RuntimeErrorCode,rsh.HostError,OSError,ValueError) as exc:
                # A failed shutdown must never abandon the original owners.
                self.worker_error=getattr(exc,"code",None) or type(exc).__name__
                self.shutdown_error = self.worker_error
                self.event("runtime_exception", context={"stage": "shutdown", "error_code": self.worker_error}, exc=exc)
                self.health("stop_blocked")
                self.sleep(2)
        self.event("backend_stopped", component="provision_worker", context={"stage": "shutdown"})


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["serve","stop","reload-api","status"],nargs="?",default="serve")
    parser.add_argument("--config",required=True)
    parser.add_argument("--apply",action="store_true")
    parser.add_argument("--detach",action="store_true")
    parser.add_argument("--attach-api",action="store_true",help="只运行本机宿主/worker，观察已由其它入口启动的API，不接管或关闭API")
    parser.add_argument("--wait", action="store_true", help="stop请求后等待本代后台实际退出；不强制终止")
    parser.add_argument("--wait-seconds", type=float, default=None, help="stop --wait的等待秒数，默认300，范围(0,900]")
    args=parser.parse_args(argv)
    if (args.wait or args.wait_seconds is not None) and args.action != "stop":
        parser.error("--wait/--wait-seconds only support stop")
    if args.wait_seconds is not None and (not args.wait or not math.isfinite(args.wait_seconds) or not 0 < args.wait_seconds <= 900):
        parser.error("--wait-seconds requires --wait and a finite value in (0,900]")
    config=load_config(args.config)
    private=Path(config["state_dir"])/"runtime"
    if args.action=="status":
        value=json.loads((private/"health.json").read_text(encoding="utf-8"))
        value["process_state"]=recorded_process_state(value["pid"],value.get("seen_at"))
        value["process_present"]=value["process_state"]=="present"
        print(json.dumps(value,ensure_ascii=False));return 0
    if not args.apply:
        print(json.dumps({"mode":"dry_run","action":args.action,"project_id":config["project_id"],"configured_hosts":len(config.get("hosts",[])),"workbuddy_dynamic":bool(config.get("workbuddy"))}));return 0
    rsh.ensure_private_dir(private)
    if args.action in ("stop","reload-api"):
        try:
            health=json.loads((private/"health.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            if args.wait:
                raise RuntimeErrorCode("runtime_stop_health_unverified") from None
            raise
        if args.wait:
            if _runtime_identity(health)[0] != config["project_id"]:
                raise RuntimeErrorCode("runtime_stop_project_mismatch")
        process_state = recorded_process_state(health["pid"],health.get("seen_at"))
        if process_state != "present" and not (args.wait and process_state in EXITED_PROCESS_STATES):
            raise RuntimeErrorCode("runtime_not_running")
        if args.action=="reload-api" and health.get("api_mode")=="external":raise RuntimeErrorCode("runtime_api_not_owned")
        if process_state == "present" and (not args.wait or health.get("state") not in ("stopping", "stop_blocked", "stopped")):
            (private/("stop.request" if args.action=="stop" else "reload-api.request")).write_text(utcnow(),encoding="utf-8")
        if args.wait:
            result = wait_for_stop(private, health, args.wait_seconds if args.wait_seconds is not None else 300)
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result["stop_status"] == "stopped" else 1
        return 0
    health_file=private/"health.json"
    # PID可能在电脑重启后复用；单实例由下方OS锁证明，旧健康PID不能阻止恢复。
    stop_file=private/"stop.request"
    if args.detach:
        if stop_file.exists():
            if not health_file.exists() or json.loads(health_file.read_text(encoding="utf-8")).get("state")!="stopped":raise RuntimeErrorCode("runtime_stop_marker_requires_review")
            stop_file.unlink(missing_ok=True)
        command=[sys.executable,"-B","-X","utf8","-m","scripts.talk_runtime","serve","--config",str(Path(args.config).resolve()),"--apply"]
        if args.attach_api:command.append("--attach-api")
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW | subprocess.CREATE_BREAKAWAY_FROM_JOB if os.name=="nt" else 0
        with (private/"launcher.out").open("ab") as out,(private/"launcher.err").open("ab") as err:
            options = {"creationflags": flags, "startupinfo": rsh._hidden_startupinfo()} if os.name == "nt" else {"start_new_session": True}
            try:
                child = subprocess.Popen(command, cwd=config["project_root"], stdin=subprocess.DEVNULL, stdout=out, stderr=err, **options)
            except PermissionError as exc:
                if os.name != "nt" or not flags & subprocess.CREATE_BREAKAWAY_FROM_JOB:
                    raise RuntimeErrorCode("runtime_detach_permission_denied") from exc
                err.write(b"detach: breakaway denied; retrying without CREATE_BREAKAWAY_FROM_JOB\n")
                err.flush()
                options["creationflags"] = flags & ~subprocess.CREATE_BREAKAWAY_FROM_JOB
                try:
                    child = subprocess.Popen(command, cwd=config["project_root"], stdin=subprocess.DEVNULL, stdout=out, stderr=err, **options)
                except OSError as retry_exc:
                    err.write(b"detach: retry without breakaway failed\n")
                    err.flush()
                    raise RuntimeErrorCode("runtime_detach_retry_failed") from retry_exc
        print(json.dumps({"started_launcher_pid":child.pid,"note":"Check status for actual readiness."}));return 0
    from server.local_runtime import bind_local_runtime
    runtime=TalkRuntime(config,attach_api=args.attach_api,config_path=Path(args.config).resolve())
    def stopping(*_):runtime.stopping=True
    signal.signal(signal.SIGINT,stopping)
    if hasattr(signal,"SIGBREAK"):signal.signal(signal.SIGBREAK,stopping)
    with launcher_lock(private):
        if stop_file.exists():
            if not health_file.exists() or json.loads(health_file.read_text(encoding="utf-8")).get("state")!="stopped":raise RuntimeErrorCode("runtime_stop_marker_requires_review")
            stop_file.unlink(missing_ok=True)
        bind_local_runtime(args.config, config)
        runtime.serve()
    return 0


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except (RuntimeErrorCode,rsh.HostError) as exc:
        print(json.dumps({"ok":False,"error_code":getattr(exc,"code",None) or str(exc)}))
        raise SystemExit(1)
