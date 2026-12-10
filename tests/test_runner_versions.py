import subprocess
import tempfile
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from server import runner_versions as versions
from server.auth import get_current_member
from server.db import get_session
from server.routes.runners import router


class VersionTests(unittest.TestCase):
    def setUp(self):
        versions.clear_cache()

    def test_parsing(self):
        for runtime, output, expected in [("codex", "codex-cli 0.164.0\n", "0.164.0"),
                                           ("codex", "codex-cli 0.174.0-alpha.17", "0.174.0-alpha.17"),
                                           ("kimi-code", "kimi version 2.0.2", "2.0.2"),
                                           ("dsh", "dsh 0.2.1-rc.5", "0.2.1-rc.5")]:
            self.assertEqual(versions.parse_version(runtime, output), expected)
        self.assertIsNone(versions.parse_version("codex", "codex 0.164.0"))
        self.assertIsNone(versions.parse_version("dsh", "1.2.3-beta.1"))

    def test_comparison(self):
        for detected, adapted, expected in [("0.165.0", "0.164.0", "newer"),
            ("0.163.0", "0.164.0", "older"), ("0.164.0", "0.164.0", "match"),
            ("0.2.1-rc.5", "0.2.1", "older"), ("0.2.1-rc.6", "0.2.1-rc.5", "newer"),
            ("invalid", "0.164.0", "unknown")]:
            self.assertEqual(versions.compare_versions(detected, adapted), expected)

    def test_probe_failures(self):
        with patch.object(versions, "codex_executable", return_value=None):
            result = versions.get_version("codex")
            self.assertEqual((result["status"], result["probe_status"]), ("unknown", "missing"))
        versions.clear_cache()
        with patch.object(versions, "codex_executable", return_value="codex"), patch.object(versions.subprocess, "run", side_effect=subprocess.TimeoutExpired("codex", 3)):
            result = versions.get_version("codex")
            self.assertEqual((result["status"], result["detail"]), ("unknown", "探测超时"))
            self.assertEqual(result["probe_status"], "error")
        versions.clear_cache()
        with patch.object(versions, "codex_executable", side_effect=OSError()):
            self.assertEqual(versions.get_version("codex")["probe_status"], "error")

    def test_cli_probe_outcomes(self):
        cases = [
            (subprocess.CompletedProcess([], 1, stdout=b"", stderr=b""), None, "unknown", "error"),
            (subprocess.CompletedProcess([], 0, stdout=b"no version", stderr=b""), None, "unknown", "error"),
            (subprocess.CompletedProcess([], 0, stdout=b"codex-cli 0.164.0", stderr=b""), "0.164.0", "match", "ok"),
        ]
        for outcome, detected, status, probe_status in cases:
            with self.subTest(probe_status=probe_status, outcome=outcome), patch.object(versions, "codex_executable", return_value="codex"), patch.object(versions.subprocess, "run", return_value=outcome):
                versions.clear_cache()
                result = versions.get_version("codex")
                self.assertEqual((result["detected_version"], result["status"], result["probe_status"]), (detected, status, probe_status))
        self.assertEqual(versions.get_version("unrecognized")["probe_status"], "error")

    def test_workbuddy_probe_success_and_isolated_config(self):
        observed = {}
        def run(args, **kwargs):
            env = kwargs["env"]
            config = Path(env["CODEBUDDY_CONFIG_DIR"])
            self.assertTrue(config.is_dir())
            self.assertEqual(config.parent, Path(tempfile.gettempdir()))
            self.assertEqual(env["WORKBUDDY_CONFIG_DIR"], str(config))
            for key in ("ELECTRON_RUN_AS_NODE", "CODEBUDDY_FORCE_LITE_WB_BUNDLE",
                        "DISABLE_AUTOUPDATER", "CODEBUDDY_REMOTE_CONFIG_DISABLED",
                        "CODEBUDDY_CODE_DISABLE_BACKGROUND_TASKS"):
                self.assertEqual(env[key], "1")
            self.assertEqual(args[-1], "--version")
            self.assertEqual(kwargs["timeout"], 5)
            observed["config"] = config
            return subprocess.CompletedProcess(args, 0, stdout=b"2.165.0\n", stderr=b"")
        with tempfile.TemporaryDirectory() as root:
            launcher = Path(root) / "WorkBuddy.exe"
            launcher.touch()
            exe = launcher.parent / "versions/5.12.3/WorkBuddy-app.exe"
            asar = exe.parent / "resources/app.asar"
            asar.parent.mkdir(parents=True)
            exe.touch()
            asar.touch()
            with patch.object(versions, "workbuddy_launcher", return_value=launcher), patch.object(versions.subprocess, "run", side_effect=run) as process, patch.object(versions, "_probe_workbuddy_desktop", return_value=("5.8.3", "")):
                result = versions.get_version("workbuddy")
            self.assertEqual(Path(process.call_args.args[0][0]), exe)
            self.assertEqual(Path(process.call_args.args[0][1]), asar / "cli/bin/codebuddy")
        self.assertEqual((result["detected_version"], result["status"], result["adapted_version"]),
                         ("2.165.0", "match", "2.165.0"))
        self.assertFalse(observed["config"].exists())

    def test_desktop_versions_and_warning(self):
        for detected, detail, status in [("5.8.3", "", "match"), ("5.9.3", "", "newer"),
                                          ("5.7.9", "", "older"), (None, "未找到桌面程序", "unknown")]:
            with self.subTest(status=status):
                versions.clear_cache()
                with patch.object(versions, "_probe", return_value=("2.165.0", "", "ok")), \
                     patch.object(versions, "_probe_workbuddy_desktop", return_value=(detected, detail)) as probe:
                    result = versions.get_version("workbuddy")
                    versions.get_version("workbuddy")
                self.assertEqual(probe.call_count, 1)
                self.assertEqual((result["detected_version"], result["adapted_version"], result["status"]),
                                 ("2.165.0", "2.165.0", "match"))
                self.assertEqual((result["desktop_version"], result["desktop_adapted_version"], result["desktop_status"]),
                                 (detected, "5.8.3", status))
                if status == "match":
                    self.assertIsNone(result["adapter_warning"])
                else:
                    self.assertIn(detected or "未知", result["adapter_warning"])
                    self.assertIn("5.8.3", result["adapter_warning"])
                if detail:
                    self.assertIn(detail, result["detail"])
        versions.clear_cache()
        with patch.object(versions, "_probe", return_value=(None, "", "error")):
            self.assertNotIn("adapter_warning", versions.get_version("codex"))

    def test_desktop_missing_file(self):
        with patch.dict(versions.os.environ, {"LOCALAPPDATA": "missing-root"}), patch.object(Path, "is_file", return_value=False):
            version, detail = versions._probe_workbuddy_desktop()
            self.assertIsNone(version)
            self.assertTrue(detail)

    def test_workbuddy_probe_failures(self):
        with patch.object(versions, "workbuddy_launcher", return_value=None):
            self.assertEqual(versions._probe_workbuddy(), (None, "未找到 WorkBuddy", "missing"))
        with patch.object(versions, "workbuddy_launcher", return_value=Path("missing/WorkBuddy.exe")):
            self.assertEqual(versions._probe_workbuddy(), (None, "未找到 WorkBuddy 内置 CLI", "error"))
        cases = [
            (subprocess.TimeoutExpired("workbuddy", 5), "探测超时"),
            (subprocess.CompletedProcess([], 1, stdout=b"", stderr=b""), "版本命令执行失败"),
            (subprocess.CompletedProcess([], 0, stdout=b"no version", stderr=b""), "无法解析版本"),
        ]
        for outcome, detail in cases:
            exe = Path(tempfile.gettempdir()) / "WorkBuddy.exe"
            with self.subTest(detail=detail), patch.object(versions, "workbuddy_launcher", return_value=exe), patch.object(Path, "is_file", return_value=True):
                options = {"side_effect": outcome} if isinstance(outcome, Exception) else {"return_value": outcome}
                with patch.object(versions.subprocess, "run", **options):
                    self.assertEqual(versions._probe_workbuddy(), (None, detail, "error"))
        with patch.dict(versions.os.environ, {}, clear=True):
            self.assertEqual(versions._probe_workbuddy()[2], "missing")

    def test_cache_and_clear(self):
        with patch.object(versions, "_probe", return_value=("0.164.0", "", "ok")) as probe:
            self.assertEqual(versions.get_version("codex")["status"], "match")
            self.assertEqual(versions.get_version("codex")["probe_status"], "ok")
            self.assertEqual(probe.call_count, 1)
            versions.clear_cache()
            versions.get_version("codex")
            self.assertEqual(probe.call_count, 2)

    def test_authenticated_read_only_endpoint(self):
        app = FastAPI()
        app.include_router(router)
        class Session:
            def exec(self, query):
                return SimpleNamespace(all=lambda: [SimpleNamespace(runtime="codex", display_name="Codex"), SimpleNamespace(runtime="codex", display_name="Other"), SimpleNamespace(runtime="workbuddy", display_name="WorkBuddy")])
        app.dependency_overrides[get_session] = lambda: Session()
        client = TestClient(app)
        self.assertIn(client.get("/api/runners/versions").status_code, (401, 403, 422))
        app.dependency_overrides[get_current_member] = lambda: SimpleNamespace(kind="agent")
        with patch.object(versions, "_probe", return_value=("0.164.0", "", "ok")):
            response = client.get("/api/runners/versions")
        self.assertEqual(response.status_code, 200)
        self.assertEqual([r["runtime"] for r in response.json()], ["codex", "kimi-code", "dsh", "workbuddy", "antigravity"])
        self.assertEqual(response.json()[0]["display_name"], "Codex")
        self.assertEqual(response.json()[0]["probe_status"], "ok")
        self.assertEqual(client.post("/api/runners/versions").status_code, 405)
        # /{runner_id} PATCH remains the existing registry contract, not a versions writer.
        self.assertNotIn("patch", app.openapi()["paths"]["/api/runners/versions"])


    def test_canonical_and_extra_runtimes(self):
        app = FastAPI()
        app.include_router(router)
        rows = []
        class Session:
            def exec(self, query):
                return SimpleNamespace(all=lambda: rows)
        app.dependency_overrides[get_session] = lambda: Session()
        app.dependency_overrides[get_current_member] = lambda: SimpleNamespace(kind="agent")
        client = TestClient(app)
        with patch.object(versions, "_probe", return_value=(None, "", "error")):
            result = client.get("/api/runners/versions").json()
            self.assertEqual([(r["runtime"], r["display_name"]) for r in result], [
                ("codex", "Codex CLI"), ("kimi-code", "Kimi Code"),
                ("dsh", "DeepSeek Harness"), ("workbuddy", "WorkBuddy"),
                ("antigravity", "Antigravity CLI"),
            ])
            rows.extend([SimpleNamespace(runtime="codex", display_name="Registered Codex"),
                         SimpleNamespace(runtime="codex", display_name="Later Codex"),
                         SimpleNamespace(runtime="custom-x", display_name="Custom")])
            result = client.get("/api/runners/versions").json()
        self.assertEqual([r["runtime"] for r in result],
                         ["codex", "kimi-code", "dsh", "workbuddy", "antigravity", "custom-x"])
        self.assertEqual(result[0]["display_name"], "Registered Codex")
        self.assertEqual(result[-1]["display_name"], "Custom")
        for row in result:
            self.assertTrue({"adapted_version", "adapted_source", "detected_version", "status", "detail", "probe_status"} <= row.keys())

    def test_html_requires_revalidation_without_changing_static_resources(self):
        from server.main import app
        client = TestClient(app)
        response = client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("cache-control"), "no-cache")
        js = client.get("/workspace.js")
        self.assertEqual(js.status_code, 200)
        self.assertNotIn("no-cache", js.headers.get("cache-control", "").lower())
        conditional = client.get("/", headers={"If-None-Match": response.headers["etag"]})
        self.assertEqual(conditional.status_code, 304)

    def test_antigravity_probe_and_windows_fallback_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "agy" / "bin" / "agy.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"binary")
            with patch.object(versions.shutil, "which", return_value=None), \
                 patch.dict(versions.os.environ, {"LOCALAPPDATA": tmp}, clear=False), \
                 patch.object(
                     versions.subprocess,
                     "run",
                     return_value=subprocess.CompletedProcess([], 0, stdout=b"1.5.16\n", stderr=b""),
                 ) as proc:
                result = versions.get_version("antigravity")
        self.assertEqual(Path(proc.call_args.args[0][0]), exe)
        self.assertEqual(result["detected_version"], "1.5.16")
        self.assertEqual(result["adapted_version"], "1.5.16")
        self.assertEqual(result["status"], "match")
        self.assertEqual(result["probe_status"], "ok")

        versions.clear_cache()
        with patch.object(versions.shutil, "which", return_value=None), \
             patch.dict(
                 versions.os.environ,
                 {"LOCALAPPDATA": "nonexistent-root", "USERPROFILE": "nonexistent-root"},
                 clear=False,
             ):
            missing = versions.get_version("antigravity")
        self.assertEqual((missing["status"], missing["probe_status"]), ("unknown", "missing"))


if __name__ == "__main__":
    unittest.main()
