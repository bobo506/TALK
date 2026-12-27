"""Isolated tests for first-time local workspace registration."""
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import yaml
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select

import server.db as db
from tests.test_auth_trusted import main
from server.auth import ensure_local_operator
from server import local_runtime
from scripts.portable_bootstrap import KIMI_RUNNER_ID
from server.models import (Member, Project, ProjectAgent, ProjectRole, RoleProvisionHostConfig,
                           RunnerModelChoice, RunnerRegistry)


class LocalWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="workspace-617-")
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.root = self.base / "demo"
        self.root.mkdir()
        self.engine = create_engine("sqlite:///" + str(self.base / "test.db"), connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        self.template = {"schema":"talk-runtime-1", "project_id":"template", "project_root":str(self.base),
                         "base_url":"http://127.0.0.1:8000", "host":"testhost", "operator_key_file":"/reference-only",
                         "api_argv":[], "kimi":{}, "codex":{}, "dsh":{}, "workbuddy":{}}
        patches = [patch.object(db, "engine", self.engine), patch.object(main, "engine", self.engine),
                   patch.object(db, "AUTH_MODE", "trusted"), patch.object(db, "TRUSTED_NETWORKS", ("loopback", "private")),
                   patch.object(Path, "home", return_value=self.home),
                   patch.object(local_runtime, "configured_runtime", return_value=(self.base / "template.json", self.template)),
                   patch.object(local_runtime, "ensure_local_runtime", return_value="requested")]
        for item in patches:
            value = item.start()
            self.addCleanup(item.stop)
        self.ensure = value
        with Session(self.engine) as session:
            session.add(Member(id="agent:test", kind="agent", display_name="Agent", api_key="agent-test-key"))
            session.commit()
            ensure_local_operator(session)

    def call(self, root=None, host="127.0.0.1", headers=None):
        client = TestClient(main.app, client=(host, 50000))
        return client.post("/api/local/workspaces/ensure", json={"project_root":str(root or self.root)}, headers=headers or {})

    def test_create_repeat_and_no_roles(self):
        response = self.call()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["runtime_state"], "requested")
        self.assertTrue(data["needs_role"])
        project_id = data["project_id"]
        marker = yaml.safe_load((self.root / ".talk/project.yaml").read_text(encoding="utf-8"))
        pointer = json.loads((self.root / ".talk/runtime.local.json").read_text(encoding="utf-8"))
        runtime = json.loads(Path(pointer["config_file"]).read_text(encoding="utf-8"))
        self.assertEqual(marker["project_id"], project_id)
        self.assertEqual(pointer["database_file"], str((self.base / "test.db").resolve()))
        self.assertEqual(runtime["project_id"], project_id)
        self.assertEqual(runtime["state_dir"], str(self.home / ".talk/role-service-host/projects" / project_id))
        self.assertEqual(runtime["key_root"], str(self.home / ".talk/keys" / project_id))
        self.assertEqual(runtime["hosts"], [])
        self.assertTrue(runtime["provision_worker"])
        self.assertEqual(runtime["operator_key_file"], "/reference-only")
        self.assertEqual(self.call().json()["project_id"], project_id)
        self.assertEqual(self.ensure.call_count, 2)
        with Session(self.engine) as session:
            self.assertEqual(len(session.exec(select(Project)).all()), 1)
            self.assertEqual(session.get(RoleProvisionHostConfig, project_id).enabled, 1)
            self.assertEqual(session.exec(select(ProjectRole)).all(), [])
        self.assertFalse((self.home / ".talk/keys").exists())

    def test_fresh_workspace_discovers_five_runners_and_creates_antigravity_role(self):
        import sys
        from scripts.talk_runtime import load_config
        self.template.update(schema="talk-runtime-config-1", version=1, api_argv=[sys.executable, "{control_file}"],
                             operator_key_file=str(self.home / "operator.key"))
        for key in ("kimi", "dsh", "codex", "workbuddy"):
            self.template.pop(key)
        agy = self.base / "agy.exe"
        agy.touch()
        with (patch("scripts.antigravity_role_setup.find_antigravity_executable", return_value=str(agy)),
              patch("scripts.portable_bootstrap.codex_recipe", return_value={
                  "enabled": True, "executable": str(self.base / "codex.exe")}),
              patch("scripts.portable_bootstrap.workbuddy_recipe", return_value={
                  "executable": str(self.base / "WorkBuddy.exe"), "models_home": str(self.home)}),
              patch("scripts.runner_installations.dsh_desktop_cli", return_value="dsh.cmd"),
              patch("shutil.which", return_value="kimi")):
            result = self.call()
        self.assertEqual(result.status_code, 200, result.text)
        project = result.json()["project_id"]
        config = load_config(self.home / ".talk/runtimes" / project / "runtime.json")
        self.assertEqual(config["antigravity"]["executable"], str(agy.resolve()))
        self.assertTrue(all(config.get(k) for k in ("kimi", "dsh", "codex", "workbuddy")))
        client = TestClient(main.app, client=("127.0.0.1", 50000))
        runners = client.get("/api/runners").json()
        self.assertCountEqual([r["runtime"] for r in runners if r["adapter_status"] != "retired"],
                              ["antigravity", "kimi-code", "codex", "dsh", "workbuddy"])
        for runner in runners:
            self.assertEqual(runner["control_kind"], "managed_cli")
            self.assertTrue(client.get(f"/api/runners/{runner['runner_id']}/model-choices").json())
        choices = client.get("/api/runners/runner:antigravity-local/model-choices").json()
        self.assertCountEqual([c["model_id"] for c in choices],
                              ["gemini-4-neon", "gemini-4-carbon", "gemini-4-hydrogen", "gemini-helium"])
        helium = next(c for c in choices if c["model_id"] == "gemini-helium")
        response = client.post(f"/api/projects/{project}/roles", json={
            "operation_key": "op-new-agy-001", "role_name": "Gemini",
            "runner_id": "runner:antigravity-local", "choice_id": helium["choice_id"]})
        self.assertEqual(response.status_code, 201, response.text)
        member = response.json()["role"]["member_id"]
        binding = client.get(f"/api/projects/{project}/agents/{member}/binding").json()["binding"]
        self.assertEqual(binding["model_id"], "gemini-helium")
        self.assertEqual(binding["effective_effort"], "high")
        self.assertEqual(binding["effort_options"], ["low", "medium", "high", "xhigh"])
        for effort in ("low", "medium", "high", "xhigh"):
            changed = client.put(f"/api/projects/{project}/roles/{member}/binding/effort",
                                 json={"effort": effort})
            self.assertEqual(changed.status_code, 200, changed.text)
            self.assertEqual(changed.json()["binding"]["effective_effort"], effort)

    def test_kimi_flash_on_fresh_workspace_and_existing_runner(self):
        self.template["kimi"] = {"enabled": True, "task_profiles": {}}
        with patch("shutil.which", return_value="kimi"):
            project = self.call().json()["project_id"]
        client = TestClient(main.app, client=("127.0.0.1", 50000))
        path = f"/api/runners/{KIMI_RUNNER_ID}/model-choices"
        choices = client.get(path).json()
        self.assertCountEqual([c["model_id"] for c in choices], ["kimi-for-coding", "k3", "k3.1-pro", "k3.2-flash"])
        flash = next(c for c in choices if c["model_id"] == "k3.2-flash")
        self.assertEqual(flash["model_display_name"], "K3.2 Flash")
        response = client.post(f"/api/projects/{project}/roles", json={
            "operation_key": "op-kimi-flash-001", "role_name": "Flash",
            "runner_id": KIMI_RUNNER_ID, "choice_id": flash["choice_id"]})
        self.assertEqual(response.status_code, 201, response.text)
        member = response.json()["role"]["member_id"]
        binding = client.get(f"/api/projects/{project}/agents/{member}/binding").json()["binding"]
        self.assertEqual(binding["model_id"], "k3.2-flash")
        self.assertEqual(binding["model_alias"], "kimi-code/k3.2-flash")
        self.assertEqual(binding["provider_id"], "managed:kimi-code")
        self.assertEqual(binding["connection_ref"], "native-kimi-code-managed-login")

    def test_kimi_upgrade_only_adds_flash_and_respects_retirement(self):
        from datetime import datetime, timezone
        self.template["kimi"] = {"enabled": True}
        with Session(self.engine) as session:
            session.add(RunnerRegistry(runner_id=KIMI_RUNNER_ID, runtime="kimi-code", display_name="Custom",
                                       control_kind="managed_cli", created_by="human:operator"))
            session.commit()
        with patch("shutil.which", return_value="kimi"):
            self.assertEqual(self.call().status_code, 200)
        query = select(RunnerModelChoice).where(RunnerModelChoice.runner_id == KIMI_RUNNER_ID)
        with Session(self.engine) as session:
            flash = session.exec(query).one()
            self.assertEqual(flash.model_id, "k3.2-flash")
            flash.retired_at = datetime.now(timezone.utc)
            session.commit()
        other = self.base / "another"
        other.mkdir()
        with patch("shutil.which", return_value="kimi"):
            self.assertEqual(self.call(other).status_code, 200)
        with Session(self.engine) as session:
            self.assertIsNotNone(session.exec(query).one().retired_at)
            self.assertEqual(session.get(RunnerRegistry, KIMI_RUNNER_ID).display_name, "Custom")

    def test_antigravity_missing_disabled_and_custom_template(self):
        with patch("scripts.antigravity_role_setup.detect_executable", return_value=None):
            result = self.call()
        path = self.home / ".talk/runtimes" / result.json()["project_id"] / "runtime.json"
        self.assertNotIn("antigravity", json.loads(path.read_text(encoding="utf-8")))
        with patch("scripts.antigravity_role_setup.detect_executable", return_value=str(self.base / "agy.exe")):
            for enabled in (False, True):
                custom = {"enabled": enabled, "executable": str(self.base / "custom/agy.exe"),
                          "task_profiles": {"agent:existing": "review"}}
                self.template["antigravity"] = custom
                root = self.base / f"custom-{enabled}"
                root.mkdir()
                project = self.call(root).json()["project_id"]
                runtime = self.home / ".talk/runtimes" / project / "runtime.json"
                self.assertEqual(json.loads(runtime.read_text(encoding="utf-8"))["antigravity"], custom)
                with Session(self.engine) as session:
                    self.assertEqual(session.get(RunnerRegistry, "runner:antigravity-local") is not None, enabled)

    def test_workspace_preserves_retired_models_and_runners(self):
        from datetime import datetime, timezone
        self.template["antigravity"] = {"enabled": True, "executable": str(self.base / "agy.exe")}
        self.assertEqual(self.call().status_code, 200)
        with Session(self.engine) as session:
            row = session.exec(select(RunnerModelChoice).where(
                RunnerModelChoice.runner_id == "runner:antigravity-local")).first()
            row.retired_at = datetime.now(timezone.utc)
            row.model_display_name = "Custom label"
            session.commit()
        other = self.base / "other"
        other.mkdir()
        self.assertEqual(self.call(other).status_code, 200)
        with Session(self.engine) as session:
            choices = session.exec(select(RunnerModelChoice).where(
                RunnerModelChoice.runner_id == "runner:antigravity-local")).all()
            self.assertEqual(len(choices), 4)
            self.assertEqual([c.model_display_name for c in choices if c.retired_at], ["Custom label"])
            runner = session.get(RunnerRegistry, "runner:antigravity-local")
            runner.adapter_status = "retired"
            session.commit()
        third = self.base / "third"
        third.mkdir()
        self.assertEqual(self.call(third).status_code, 200)
        with Session(self.engine) as session:
            self.assertEqual(session.get(RunnerRegistry, "runner:antigravity-local").adapter_status, "retired")

    def test_conflicts_and_invalid_roots(self):
        talk = self.root / ".talk"
        talk.mkdir()
        (talk / "project.yaml").write_text("project_id: other\n", encoding="utf-8")
        self.assertEqual(self.call().status_code, 409)
        for path in (self.base / "missing", self.base / "test.db", Path(self.root.anchor), self.home):
            self.assertEqual(self.call(path).status_code, 422, str(path))
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(Project)).all(), [])

    def test_auth(self):
        self.assertEqual(self.call(headers={"X-API-Key":"agent-test-key"}).status_code, 403)
        self.assertEqual(self.call(host="8.8.8.8").status_code, 401)
        with patch.object(db, "AUTH_MODE", "key"):
            self.assertIn(self.call().status_code, (401, 422))

    def test_file_failure_rolls_back_project_and_host(self):
        self.template["antigravity"] = {"enabled": True, "executable": str(self.base / "agy.exe")}
        (self.root / ".talk").write_text("not a directory", encoding="utf-8")
        response = self.call()
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()["detail"], "workspace_write_failed")
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(Project)).all(), [])
            self.assertEqual(session.exec(select(RoleProvisionHostConfig)).all(), [])
            self.assertEqual(session.exec(select(RunnerRegistry)).all(), [])
            self.assertEqual(session.exec(select(RunnerModelChoice)).all(), [])
        self.assertEqual(list((self.home / ".talk/runtimes").rglob("runtime.json")), [])

    def test_missing_template_and_human_key(self):
        with patch.object(local_runtime, "configured_runtime", return_value=None):
            response = self.call()
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()["detail"], "runtime_template_unavailable")
        with Session(self.engine) as session:
            session.add(Member(id="human:test", kind="human", display_name="Human", api_key="human-test-key"))
            session.commit()
        with patch.object(db, "AUTH_MODE", "key"):
            response = self.call(headers={"X-API-Key": "human-test-key"})
            self.assertEqual(response.status_code, 200, response.text)

    def test_runtime_failure_reports_persisted_project(self):
        self.ensure.side_effect = RuntimeError("failure")
        response = self.call()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"]["runtime_state"], "disabled")
        with Session(self.engine) as session:
            self.assertEqual(len(session.exec(select(Project)).all()), 1)
        self.assertTrue((self.root / ".talk/project.yaml").is_file())

    def test_generated_binding_loads_with_real_runtime_loader(self):
        import sys
        from scripts.talk_runtime import load_config
        self.template.update(schema="talk-runtime-config-1", version=1, api_argv=[sys.executable, "{control_file}"],
                             operator_key_file=str(self.home / "operator.key"))
        for recipe in ("kimi", "codex", "dsh", "workbuddy"):
            self.template.pop(recipe, None)
        response = self.call()
        self.assertEqual(response.status_code, 200, response.text)
        pointer = json.loads((self.root / ".talk/runtime.local.json").read_text(encoding="utf-8"))
        self.assertEqual(load_config(pointer["config_file"])["project_id"], response.json()["project_id"])

    def test_concurrent_calls(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.call(), range(4)))
        self.assertTrue(all(x.status_code == 200 for x in results))
        self.assertEqual(len({x.json()["project_id"] for x in results}), 1)

    def test_join_authorization_and_idempotence(self):
        project_id = self.call().json()["project_id"]
        with Session(self.engine) as session:
            session.add(Member(id="human:test", kind="human", display_name="Human", api_key="human-test-key"))
            session.commit()
            operator_key = session.get(Member, "human:operator").api_key
        def join(key=None, host="127.0.0.1", project=project_id):
            headers = {"X-API-Key": key} if key else {}
            return TestClient(main.app, client=(host, 50000)).post(
                "/api/local/workspaces/join", json={"project_id": project}, headers=headers)
        for key in (None, "human-test-key", operator_key):
            response = join(key)
            self.assertEqual((response.status_code, response.json()["detail"]), (403, "join_requires_agent"))
        self.assertEqual(join("agent-test-key", host="8.8.8.8").status_code, 401)
        response = join("agent-test-key", project="prj_missing")
        self.assertEqual((response.status_code, response.json()["detail"]), (404, "project_not_found"))
        self.assertEqual(join("agent-test-key").json(), {"project_id": project_id, "member_id": "agent:test", "joined": True, "already": False})
        with Session(self.engine) as session:
            row = session.get(ProjectAgent, (project_id, "agent:test"))
            row.business_role = "dev"
            session.add(row)
            session.commit()
        self.assertTrue(join("agent-test-key").json()["already"])
        self.assertGreaterEqual(self.ensure.call_count, 3)
        self.assertEqual(self.ensure.call_args.args[1], project_id)
        # Best-effort activation failure must not fail agent join.
        self.ensure.side_effect = RuntimeError("runtime down")
        self.assertEqual(join("agent-test-key").status_code, 200)
        self.ensure.side_effect = None
        with Session(self.engine) as session:
            rows = session.exec(select(ProjectAgent)).all()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].business_role, "dev")
            self.assertEqual(session.exec(select(ProjectRole)).all(), [])
        self.assertFalse((self.home / ".talk/keys").exists())

    def test_activate_workspace_authorization_and_idempotence(self):
        project_id = self.call().json()["project_id"]
        self.ensure.reset_mock()
        client = TestClient(main.app, client=("127.0.0.1", 50000))
        self.assertEqual(
            client.post(f"/api/local/workspaces/{project_id}/activate",
                        headers={"X-API-Key": "agent-test-key"}).status_code,
            403,
        )
        self.assertEqual(client.post("/api/local/workspaces/prj_missing/activate").status_code, 404)
        self.ensure.side_effect = ["requested", "already_running", "disabled"]
        for expected in ("requested", "already_running", "disabled"):
            resp = client.post(f"/api/local/workspaces/{project_id}/activate")
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertEqual(resp.json(), {"project_id": project_id, "runtime_state": expected})
        self.assertEqual(self.ensure.call_count, 3)
        self.ensure.side_effect = RuntimeError("spawn failed")
        resp = client.post(f"/api/local/workspaces/{project_id}/activate")
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.json()["detail"], "local_runtime_unavailable")

    def test_role_requests_and_deletion_activate_project_runtime_on_demand(self):
        self.template["kimi"] = {"enabled": True, "task_profiles": {}}
        with patch("shutil.which", return_value="kimi"):
            project_id = self.call().json()["project_id"]
        self.ensure.reset_mock()
        client = TestClient(main.app, client=("127.0.0.1", 50000))
        choices = client.get(f"/api/runners/{KIMI_RUNNER_ID}/model-choices").json()
        choice_id = choices[0]["choice_id"]
        # 1) Create role request triggers on-demand ensure_local_runtime(engine, project_id).
        req_resp = client.post(f"/api/projects/{project_id}/role-requests", json={
            "request_key": "req-activate-001", "kind": "create", "confirm": True,
            "role_name": "K3", "runner_id": KIMI_RUNNER_ID, "choice_id": choice_id,
        })
        self.assertEqual(req_resp.status_code, 201, req_resp.text)
        self.assertEqual(self.ensure.call_count, 1)
        self.assertEqual(self.ensure.call_args.args[1], project_id)
        # 2) Enable provision host triggers on-demand activation.
        host = client.get(f"/api/projects/{project_id}/role-provision-host").json()
        client.post(f"/api/projects/{project_id}/role-provision-host/disable",
                    json={"expected_version": host["config_version"]})
        host = client.get(f"/api/projects/{project_id}/role-provision-host").json()
        en_resp = client.post(f"/api/projects/{project_id}/role-provision-host/enable",
                              json={"host_label": "local", "expected_version": host["config_version"]})
        self.assertEqual(en_resp.status_code, 200, en_resp.text)
        self.assertEqual(self.ensure.call_count, 2)
        self.assertEqual(self.ensure.call_args.args[1], project_id)
        # 3) Resume failed request triggers on-demand activation.
        claim_resp = client.post(f"/api/projects/{project_id}/role-requests/req-activate-001/claim", json={
            "host": "local", "expected_revision": req_resp.json()["revision"],
        })
        self.assertEqual(claim_resp.status_code, 200, claim_resp.text)
        claimed = claim_resp.json()
        rep_resp = client.post(f"/api/projects/{project_id}/role-requests/req-activate-001/report", json={
            "lease_token": claimed["lease_token"], "expected_revision": claimed["revision"],
            "outcome": "failed", "error_code": "preflight_failed",
        })
        self.assertEqual(rep_resp.status_code, 200, rep_resp.text)
        res_resp = client.post(f"/api/projects/{project_id}/role-requests/req-activate-001/resume", json={
            "expected_revision": rep_resp.json()["revision"], "confirm": True,
        })
        self.assertEqual(res_resp.status_code, 200, res_resp.text)
        self.assertEqual(self.ensure.call_count, 3)
        self.assertEqual(self.ensure.call_args.args[1], project_id)
        # 4) Role deletion triggers on-demand activation for local cleanup.
        created = client.post(f"/api/projects/{project_id}/roles", json={
            "operation_key": "op-del-act-001", "role_name": "ToDelete",
            "runner_id": KIMI_RUNNER_ID, "choice_id": choice_id,
        })
        self.assertEqual(created.status_code, 201, created.text)
        member_id = created.json()["role"]["member_id"]
        from urllib.parse import quote
        del_resp = client.post(f"/api/projects/{project_id}/roles/{quote(member_id, safe='')}/delete",
                               json={"confirm_member_id": member_id})
        self.assertEqual(del_resp.status_code, 200, del_resp.text)
        self.assertEqual(self.ensure.call_count, 4)
        self.assertEqual(self.ensure.call_args.args[1], project_id)

    def test_read_only_gets_and_server_lifespan_never_spawn_runtime(self):
        project_id = self.call().json()["project_id"]
        self.ensure.reset_mock()
        with TestClient(main.app, client=("127.0.0.1", 50000)) as client:
            for path in (
                "/api/projects",
                f"/api/projects/{project_id}/roles",
                f"/api/projects/{project_id}/role-services",
                f"/api/projects/{project_id}/role-requests",
                f"/api/projects/{project_id}/role-provision-host",
                f"/api/projects/{project_id}/workspace-diagnostics",
            ):
                self.assertEqual(client.get(path).status_code, 200, path)
        self.ensure.assert_not_called()

    def test_join_concurrent(self):
        project_id = self.call().json()["project_id"]
        def join(_):
            return TestClient(main.app, client=("127.0.0.1", 50000)).post(
                "/api/local/workspaces/join", json={"project_id": project_id},
                headers={"X-API-Key": "agent-test-key"})
        with ThreadPoolExecutor(max_workers=6) as pool:
            responses = list(pool.map(join, range(6)))
        self.assertTrue(all(response.status_code == 200 for response in responses))
        self.assertEqual(sum(not response.json()["already"] for response in responses), 1)
        with Session(self.engine) as session:
            self.assertEqual(len(session.exec(select(ProjectAgent)).all()), 1)
            self.assertEqual(session.exec(select(ProjectRole)).all(), [])


class TerminalConfigureTests(unittest.TestCase):
    def test_first_start_and_marker_reuse(self):
        import argparse
        import os
        from bridges import talk_terminal_mcp as terminal
        with tempfile.TemporaryDirectory(prefix="terminal-617-") as directory:
            root = Path(directory)
            args = argparse.Namespace(project_root=root, project=None, server="http://127.0.0.1:8000", wait_stats_file=None)
            class Response:
                status = 200
                def __enter__(self): return self
                def __exit__(self, *args): pass
                def read(self): return b'{"project_id":"prj_test"}'
            with patch.dict(os.environ, {"TALK_WORKSPACE_AUTO_ENSURE": "1"}, clear=True), patch.object(terminal, "urlopen", return_value=Response()) as call:
                self.assertEqual(terminal.configure(args)[1], "prj_test")
                self.assertEqual(os.environ["TALK_API_KEY"], "")
                request = call.call_args.args[0]
                self.assertEqual(json.loads(request.data)["project_root"], str(root.resolve()))
                self.assertIsNone(request.get_header("X-api-key"))
                (root / ".talk").mkdir()
                (root / ".talk/project.yaml").write_text("project_id: prj_test\n", encoding="utf-8")
                os.environ.pop("TALK_PROJECT_ID")
                os.environ["TALK_API_KEY"] = "test-human"
                terminal.configure(args)
                self.assertEqual(call.call_count, 2)
                self.assertTrue(call.call_args.args[0].full_url.endswith("/join"))

    def test_first_start_without_key_reports_auth_failures(self):
        import argparse
        import io
        import os
        from urllib.error import HTTPError
        from bridges import talk_terminal_mcp as terminal
        with tempfile.TemporaryDirectory(prefix="terminal-619-") as directory:
            args = argparse.Namespace(project_root=Path(directory), project=None, server="http://127.0.0.1:8000", wait_stats_file=None)
            for status in (401, 403):
                error = HTTPError(args.server, status, "forbidden", {}, io.BytesIO(b'{}'))
                with self.subTest(status=status), patch.dict(os.environ, {"TALK_WORKSPACE_AUTO_ENSURE": "1"}, clear=True), patch.object(terminal, "urlopen", side_effect=error) as call:
                    with self.assertRaisesRegex(terminal.TalkToolError, "\u672c\u5730\u4fe1\u4efb\u6a21\u5f0f"):
                        terminal.configure(args)
                    self.assertIsNone(call.call_args.args[0].get_header("X-api-key"))

    def test_human_key_and_auth_failure(self):
        import argparse
        import io
        import os
        from urllib.error import HTTPError
        from bridges import talk_terminal_mcp as terminal
        with tempfile.TemporaryDirectory(prefix="terminal-617-") as directory:
            args = argparse.Namespace(project_root=Path(directory), project=None, server="http://127.0.0.1:8000", wait_stats_file=None)
            error = HTTPError(args.server, 403, "forbidden", {}, io.BytesIO(b'{}'))
            with patch.dict(os.environ, {"TALK_API_KEY":"test-human", "TALK_WORKSPACE_AUTO_ENSURE":"1"}, clear=True), patch.object(terminal, "urlopen", side_effect=error) as call:
                with self.assertRaisesRegex(terminal.TalkToolError, "操作者权限"):
                    terminal.configure(args)
                self.assertEqual(call.call_args.args[0].get_header("X-api-key"), "test-human")
