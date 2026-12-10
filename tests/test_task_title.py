"""N1 统一任务标题“编号-任务名称”的定向测试。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import server.db as db
from server.models import AgentTask, Group, GroupMember, Project
from server.routes.tasks import _normalize_task_title
from tests.test_support import RouteTestCase


class NormalizeTaskTitleUnitTests(RouteTestCase):
    """纯函数级规则：幂等、空白回退、数字/连字符/中文保留。"""

    def test_plain_title_gets_real_id_prefix(self):
        self.assertEqual(_normalize_task_title(58, "主控模式切换"), "58-主控模式切换")

    def test_already_normalized_title_is_idempotent(self):
        normalized = _normalize_task_title(58, "主控模式切换")
        self.assertEqual(_normalize_task_title(58, normalized), normalized)

    def test_blank_title_uses_named_fallback(self):
        self.assertEqual(_normalize_task_title(61, "   "), "61-未命名任务")

    def test_missing_title_uses_named_fallback(self):
        self.assertEqual(_normalize_task_title(7, None), "7-未命名任务")

    def test_digits_hyphens_and_chinese_in_name_are_preserved(self):
        self.assertEqual(_normalize_task_title(61, "v2-修复3-5天耗时"), "61-v2-修复3-5天耗时")

    def test_pure_numeric_title_matching_id_is_preserved(self):
        # 纯数字名称即使恰好等于真实编号也是合法名称，必须保留（原实现会吞掉）。
        self.assertEqual(_normalize_task_title(60, "60"), "60-60")

    def test_pure_numeric_title_with_whitespace_is_preserved(self):
        self.assertEqual(_normalize_task_title(60, "  60  "), "60-60")


class TaskTitleApiTests(RouteTestCase):
    def setUp(self):
        super().setUp()
        self.add_member("human:bobo", api_key="bobo-key", display_name="Bobo")
        self.add_member("agent:codex", api_key="codex-key", display_name="Codex")
        with self.session() as session:
            session.add_all([
                Project(project_id="prj_talk", display_name="TALK", maintainer_member_id="human:bobo"),
                Project(project_id="prj_mind", display_name="mind", maintainer_member_id="human:bobo"),
            ])
            session.commit()

    def _add_legacy_task(self, task_id, project_id):
        title = f"{task_id}-旧任务"
        group_id = f"group:legacy-{task_id}"
        with self.session() as session:
            session.add(Group(id=group_id, name=title, type="task", project_id=project_id, created_by="human:bobo"))
            session.add(GroupMember(group_id=group_id, member_id="human:bobo", role="owner"))
            session.add(AgentTask(id=task_id, root_task_id=task_id, project_id=project_id, hall_group_id=group_id,
                                  target_member_id="agent:codex", created_by="human:bobo", title=title, content="历史正文"))
            session.commit()

    def _create_task(self, client, **overrides):
        payload = {
            "project_id": "prj_mind",
            "target_member_id": "agent:codex",
            "content": "默认正文",
        }
        payload.update(overrides)
        response = client.post("/api/tasks", headers={"X-API-Key": "bobo-key"}, json=payload)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_created_task_title_uses_project_number_and_hall_reuses_it(self):
        client = self.make_client()
        self._add_legacy_task(19, "prj_talk")
        created = self._create_task(client, title="统一任务标题", content="正文")
        self.assertEqual(created["project_task_number"], 1)
        self.assertNotEqual(created["id"], created["project_task_number"])
        expected = "1-统一任务标题"
        self.assertEqual(created["title"], expected)

        detail = client.get(f"/api/tasks/{created['id']}", headers={"X-API-Key": "bobo-key"})
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["title"], expected)

        listed = client.get("/api/tasks", headers={"X-API-Key": "bobo-key"})
        self.assertEqual(listed.status_code, 200)
        titles = {task["id"]: task["title"] for task in listed.json()}
        self.assertEqual(titles[created["id"]], expected)

        hall = client.get(
            f"/api/groups/{created['hall_group_id']}",
            headers={"X-API-Key": "bobo-key"},
        )
        self.assertEqual(hall.status_code, 200)
        self.assertEqual(hall.json()["name"], expected)

    def test_created_task_with_title_matching_its_real_id_is_preserved(self):
        # 定向回归：实际创建取得的真实分配 ID 与同值纯数字标题，标题必须保留为“编号-编号”。
        client = self.make_client()
        probe = self._create_task(client, title="探针", content="正文")
        expected_id = probe["id"] + 1  # 测试库自增 ID 连续分配
        created = self._create_task(client, title=str(expected_id), content="正文")
        self.assertEqual(created["id"], expected_id)
        self.assertEqual(created["title"], f"{created['id']}-{created['id']}")

        hall = client.get(
            f"/api/groups/{created['hall_group_id']}",
            headers={"X-API-Key": "bobo-key"},
        )
        self.assertEqual(hall.status_code, 200)
        self.assertEqual(hall.json()["name"], f"{created['id']}-{created['id']}")

    def test_created_task_without_title_uses_named_fallback(self):
        client = self.make_client()
        created = self._create_task(client, content="第一行内容\n第二行")
        self.assertEqual(created["title"], f"{created['id']}-未命名任务")
        self.assertNotIn("null", created["title"].lower())
        self.assertNotIn("undefined", created["title"].lower())

    def test_schedule_materialization_assigns_each_task_its_own_number(self):
        client = self.make_client()
        past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        for _ in range(2):
            response = client.post(
                "/api/tasks/schedules",
                headers={"X-API-Key": "bobo-key"},
                json={
                    "target_member_id": "agent:codex",
                    "project_id": "prj_mind",
                    "content": "周报正文",
                    "title": "周报",
                    "run_at": past,
                },
            )
            self.assertEqual(response.status_code, 201, response.text)

        due = client.post("/api/tasks/schedules/run-due", headers={"X-API-Key": "bobo-key"})
        self.assertEqual(due.status_code, 200, due.text)
        created_tasks = due.json()["created_tasks"]
        self.assertEqual(len(created_tasks), 2)
        for task in created_tasks:
            self.assertEqual(task["title"], f"{task['project_task_number']}-周报")
        prefixes = {task["title"].split("-", 1)[0] for task in created_tasks}
        self.assertEqual(len(prefixes), 2, "两次物化必须各自使用新任务编号，不能残留旧编号")

    def test_new_sequences_skip_reserved_numbers_and_preserve_existing_titles(self):
        self._add_legacy_task(1, "prj_talk")
        for task_id in (3, 4):
            self._add_legacy_task(task_id, "prj_mind")
        client = self.make_client()
        headers = {"X-API-Key": "bobo-key"}
        mind_tasks = [self._create_task(client, title="新任务") for _ in range(3)]
        self.assertEqual([task["project_task_number"] for task in mind_tasks], [1, 2, 5])
        self.assertEqual([task["title"] for task in mind_tasks], ["1-新任务", "2-新任务", "5-新任务"])
        self.assertEqual(self._create_task(client, project_id="prj_talk")["project_task_number"], 2)
        project = client.post("/api/projects", headers=headers,
                              json={"project_id": "prj_later", "display_name": "Later"})
        self.assertEqual(project.status_code, 201, project.text)
        self.assertEqual(self._create_task(client, project_id="prj_later")["project_task_number"], 1)

        for task_id in (1, 3, 4):
            legacy = client.get(f"/api/tasks/{task_id}", headers=headers).json()
            self.assertEqual(legacy["id"], task_id)
            self.assertIsNone(legacy["project_task_number"])
            self.assertEqual(legacy["title"], f"{task_id}-旧任务")
            hall = client.get(f"/api/groups/{legacy['hall_group_id']}", headers=headers)
            self.assertEqual(hall.json()["name"], legacy["title"])

    def test_concurrent_creation_does_not_duplicate_project_numbers(self):
        projects = ["prj_talk", "prj_mind"] * 3
        barrier = Barrier(len(projects), timeout=10)

        def create(project_id):
            client = self.make_client()
            try:
                barrier.wait()
                return self._create_task(client, project_id=project_id)
            finally:
                client.close()

        with ThreadPoolExecutor(max_workers=len(projects)) as pool:
            tasks = list(pool.map(create, projects))
        self.assertEqual(len({task["id"] for task in tasks}), len(projects))
        for project_id in set(projects):
            self.assertEqual(sorted(task["project_task_number"] for task in tasks if task["project_id"] == project_id),
                             [1, 2, 3])

    def test_legacy_schema_upgrade_is_idempotent_and_leaves_legacy_rows_unchanged(self):
        self._add_legacy_task(24, "prj_mind")
        with self.engine.begin() as conn:
            conn.exec_driver_sql("DROP INDEX uq_agent_tasks_project_task_number")
            conn.exec_driver_sql("ALTER TABLE agent_tasks DROP COLUMN project_task_number")
        db.init_db()
        client = self.make_client()
        created = self._create_task(client, title="升级后首个任务")
        db.init_db()
        with self.session() as session:
            legacy = session.get(AgentTask, 24)
            current = session.get(AgentTask, created["id"])
            self.assertIsNone(legacy.project_task_number)
            self.assertEqual(legacy.title, "24-旧任务")
            self.assertEqual(legacy.hall_group_id, "group:legacy-24")
            self.assertEqual(current.project_task_number, 1)
        self.assertEqual(self._create_task(client)["project_task_number"], 2)

    def test_legacy_task_without_title_still_readable(self):
        client = self.make_client()
        created = self._create_task(client, title="旧任务")
        with self.session() as session:
            task = session.get(AgentTask, created["id"])
            task.title = None  # 模拟归一化之前的历史数据
            task.project_task_number = None
            session.add(task)
            session.commit()

        detail = client.get(f"/api/tasks/{created['id']}", headers={"X-API-Key": "bobo-key"})
        self.assertEqual(detail.status_code, 200)
        self.assertIsNone(detail.json()["title"])
        listed = client.get("/api/tasks", headers={"X-API-Key": "bobo-key"})
        self.assertEqual(listed.status_code, 200)
