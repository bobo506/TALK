# Project Progress

## Latest

Updated: 2026-12-27 (+08:00)
Role: Antigravity 会话（用户明确授权直接开发自测 + 独立只读对抗复核子代理）

**当前结论**：**受管执行端 `status="error"` 永久残留与前端待核实提示区分修复**已完成开发、全套回归验证（bridge/诊断 209 项 + `antigravity`/`codex` 44 项 + `role_services` 保活 7 项 + 前端 UI 182 项全绿）并通过 2 轮独立只读对抗复核 **`APPROVED`**。本次修复根治任务预检重试失败、非查询队列异常与受管单条消息失败将存活执行端永久锁死在 `error` 进而误报“无法确认执行端仍在运行”的问题，并补齐任务执行期 `busy → idle` 与 `instance_unavailable` 提示区分。现网 `Helium` 未主动重启，待用户空闲时对角色「关闭→启动」并强刷页面生效。

### 1) Current Progress
- **受管执行端 `status="error"` 永久残留与前端提示区分（2026-12-27，独立复核 `APPROVED`）**：
  - `bridges/cli_bridge.py`：任务领取执行双路径（`execution_session` 与普通 CLI）补齐 `busy → idle` 上报与 `heartbeat_task` 清理；新增 `report_worker_error` / `recover_worker_error` 对称归属与 `run_lock` 守卫，覆盖预检重试成功、毒任务达限、任务消失及非查询队列异常后的自动恢复；`handle_incoming_message` 异常不再残留 `current_task_id`，`handle_message` `finally` 对 `busy` PUT 失败无条件回退 `idle`、对受管单条消息失败恢复 `idle` 并保留 `last_error`。
  - `web/workspace.js` & `web/index.html`：区分 `instance_heartbeat_expired`、`instance_unavailable` 与 `instance_identity_mismatch` 提示文案（保留原有启动门控与轮询），缓存标签更新为 `?v=20261227-instance-error-hint`。
  - `tests/test_queue_poll_status_recovery.py` & `tests/workspace_role_services.test.cjs`：补齐 8 组状态恢复/归属隔离/锁守卫与前端提示区分测试。
- **Kimi Code / Codex 官方授权自动轮询与详情同步（2026-12-27，`e8ee2e1`，独立复核 `APPROVED`）**：
  - 修复 `web/role-creation.js` 中 `schedule()` 仅轮询本会话新建 `codex` 导致 Kimi Code / 跨会话 Codex 授权在 `starting` / `awaiting_authorization` / `finalizing` 永不轮询的缺陷；空闲 Kimi `required` 态仍不空转。
  - 修复 `mutateNativeSetup()` 释放 `nativeBusy` 后未重绘角色详情导致的按钮永久禁用，并无条件释放原 `nativeBusy` 集合。
  - 调整 `refresh()` 先读未归档角色的 `native-setup` 再执行单次 `deps.refreshRoster(readyMembers)`；新增 `ready` 态延迟至名册刷新成功后落盘，失败时保留重试面板与准确错误提示；同步在 `roleRequestApp.refreshRoster()` 清理陈旧未授权 `roleServiceUI.overlay/errors`（保留其他已就绪运行中角色并在 `pollBusy` 时触发补刷）。
  - `web/index.html` 缓存标签更新为 `?v=20261227-native-setup-poll`；`tests/workspace_role_creation.test.cjs` 补齐异步轮询、防双击、跨会话终止边界、名册刷新失败恢复、过期响应及覆盖层失效 5 组单测。
- **多项目按需激活与退服全停（2026-12-27，`da23258`，独立复核 `APPROVED`，用户实机验收通过）**：
  - 根治新增本地工作区项目（`memory`、`mind` 及后续新项目）在服务重启后宿主未启动导致的「等待宿主」与历史运行角色卡在「无法确认执行端仍在运行」问题。
  - 后端新增 `POST /api/local/workspaces/{project_id}/activate`（人类专用幂等激活）、`/join` 与角色请求/删除写入口兜底激活、`workspace-v1` 启动前有界短等 `capability.json` 就绪、非变更式 Win32 共享锁探测 `is_runtime_running()`、并发重复派生去重、跨 DB 严密隔离以及 `attached` 先于 `owned` 的全项目优雅退服。
  - 前端 `web/app.js` 在恢复当前项目与切换项目时按需触发 `/activate`（切走不中断原项目，刚拉起时短时刷新状态，Agent 不触发，登出/换号/切项清理定时器）。
  - 同步更新 `docs/guides/USER_MANUAL.md`；隔离 6 阶段实机多进程 E2E 与全套后端/前端回归全绿；待收取任务核对为 0。
- **Gemini Helium 与 Kimi K3.2 Flash**：`98d9c7a`、`764c649` 已完成两款模型接入。本机目录仅新增这两款，原有六条记录保留。隔离浏览器和接口验证通过，最终回归 190 项和 35 子测试通过。用户确认本次免独立复核，已推送并核实 GitHub 默认分支 `main` 为 `764c649`。TALK 接口不可达，待收取任务未能核对。
- **新工作区运行器**：已修正新建工作区时遗漏 Antigravity 路径与登记的问题。隔离页面验证五种运行器可选，三个 Gemini 4 模型可见。当前共享目录和 Memory 配置已补齐，Memory 独立后台已重启且初始化完成。新工作区初始化修复随下次 TALK 服务加载生效。复核任务 #889 因 K2.8 缺少登录凭据而失败。用户确认本次免复核推送，GitHub 默认分支 `main` 已核实为 `c7847ff`。
- **Codex GPT‑6.2**：便携默认目录和已有安装登记入口已实现。本地 89 项测试及 5 项子测试通过，隔离实机任务 #1 和 #3 均成功收取，隔离实例已关闭。现网目录回读及健康检查通过。源码变更待独立复核与 Git 收尾。
- **主动模式切片 B：Codex 桌面 App 适配（路线图 `#14` 子片 2，已完成并独立复核 `APPROVED`）**：
  - 实机探针确认 Codex 桌面 App（`0.171.0-alpha.13.2`）注入 `CODEX_THREAD_ID` 与 `CODEX_APP_RUNTIME_CLI_PATH`，外部调用 `<codex.exe> queue --thread <id> --message ...`（不传 `--resume`）可立即唤醒空闲桌面会话并触发新一轮回复。
  - `scripts/talk_wait_task.py` 新增 `--notify-codex` / `--notify-codex-thread` / `--codex-bin` / `--detach`（含绝对路径与前置白名单基名校验、严格 `PATH` 隔离、`.cmd` 元字符清洗、禁网沙箱 `CODEX_SANDBOX_NETWORK_DISABLED=1` 预检、`--key-file ""` 拒绝、已终态免派生直返、Windows breakaway 回退与无黑窗脱离、有限正数参数校验）；`bridges/talk_task_tools.py` 对 `agent:codex-t` 自动生成带 `--notify-codex --detach` 的等待命令。
  - 隔离沙箱实机 E2E：`talk_delegate_task` → `0.27s` 脱离返回 → 6s 后翻终态 → 脱离轮询进程自动唤醒 Codex 测试对话并在 4s 内干净退出（0 残留进程），临时沙箱已移入 `D:\agent-trash\20261201-codex-active-e2e`。
- **近期已完成并同步 `main`（均已独立复核 `APPROVED`）**：
  - 主动模式切片 A（`f8846be`）：Antigravity 桌面应用 0-token 后台自动唤醒 + `talk_wait_task` `--member-id` / `TALK_BASE_URL` 通用化（`#14` 子片 1）；
  - 切片 3（`2f847e3`）：核心入口文档瘦身归档（`#11`）；
  - 切片 2（`7d4d12d`）：`README.md` 3 张亮色截图刷新 + 38 个失效 worktree 清理 + `main` 对齐（`#12 + #8`）；
  - 切片 1（`a2507eb`）：前端 4 个 CDN 本地化至 `web/vendor/` + `trusted` 同源与 Host 绑定防护（`#1 + #2`，用户验收通过）；
  - Antigravity 适配 A–D（`4954e36..e2601c9`）与桌面启动器体验修复（`10fe52f`，用户实机验收通过）。

### 2) Open Questions / Pending Confirmation
- 生产新建 `6.2 sol` 曾在 `0.164.0` 返回 `native_selected_model_unavailable`。经用户授权，受管 CLI 已切至隔离实机验证过的 `0.174.0-alpha.17`。后台已正常重载，原 Web API 持续在线，Terra 与 K2.8 已就绪。现有 `6.2 sol` 正等待用户完成新的 OpenAI 设备授权。
- 现有受管 `astra` 的换模需处理创建选择映射及原生配置。生产下架 GPT‑6 Astra 前需另行确认角色迁移范围。
- DSH / Antigravity / Codex 三大桌面端主动模式均已齐备。Codex CLI 纯终端、`agy` CLI、KimiCode、WorkBuddy 按已验证边界保持被动。
- **使用提醒**：Codex 桌面 App 默认 `workspace` 沙箱启用了 `CODEX_SANDBOX_NETWORK_DISABLED=1`，派发后首次执行 `--notify-codex --detach` 命令需放行本机回环网络/非沙箱权限；若未放行会立刻报 `sandbox_network_disabled` 且不留孤儿进程。
- **已知遗留与保留项**：`scripts/talk_desktop.py` 历史 mojibake（未修）；本地历史分支及仓库根 5 个既有未跟踪目录（`.codex/`、`.kimi-code/`、`.talk/agents/agent_workbuddy/`、`.workbuddy/`、`Microsoft/`）保持不动。

### 3) Next Plan
- 用户空闲时对 `memory` 下的 `Helium`（及其他需加载新版 bridge 的运行中角色）执行一次普通「关闭 → 启动」，并按 `Ctrl+F5` 强刷 TALK 页面（加载 `workspace.js?v=20261227-instance-error-hint`）：① `Helium` 立即恢复绿色「启动成功」，且今后单次预检重试/任务执行/单条聊天失败不再把存活执行端锁死在「运行状态待核实」；② 若确实出现实例异常，前端准确提示实例不可用/刚发生异常而非误报宿主失联。
- 当前 Codex 新建目录提供 GPT‑6.2 Astra、GPT‑6.2 Sol、GPT‑6.1 Terra 和兼容现有角色的 GPT‑6 Astra。既有角色迁移经确认后再推进。

### 4) Verification
- **受管执行端 `status="error"` 永久残留与前端提示区分（2026-12-27）**：
  - **独立只读对抗复核（`ffba5d91-7e15-4985-9967-747b4e08038e`）**：首审 1×P1 + 3×P2 + 5×Minor → 集中返修后第 2 轮定向复验 **`APPROVED`**（并收口 1 处测试夹具字段）。
  - **自动化测试与检查**：`.venv` 下 bridge/状态恢复/诊断 7 套件 **209 tests OK**、`test_role_services` 保活子集 **7 tests OK**；`pytest` 下 `test_antigravity_bridge` + `test_codex_bridge` **44 passed, 8 subtests passed**；`node --check web/workspace.js` 与 `git diff --check` 通过；前端 Node UI 7 套件 **182 pass, 0 fail**。
- **Kimi Code / Codex 官方授权自动轮询与详情同步（2026-12-27，`e8ee2e1`）**：
  - **独立只读对抗复核（`d3f161ef-dd44-47fb-8ab1-06ad52ae412b`）**：首审 1×P1 + 3×P2 + 3×Minor → 集中返修并补全对抗测试后第 2 轮定向复验 **`APPROVED`**（独立复跑 4 组角色创建测试 85/85 通过）。
  - **自动化测试与检查**：`node --check web/role-creation.js` 与 `git diff --check` 通过；7 组前端 Node UI 套件（`workspace_role_creation` / `workspace_role_creation_integration` / `workspace_role_catalog` / `workspace_project_switch` / `workspace_role_services` / `workspace_ui` / `conversation_observer_ui`）**181 pass, 0 fail**。
- **多项目按需激活与退服全停（2026-12-27，`da23258`）**：
  - **独立只读对抗复核（`3cd987e1-4018-47ef-aaa3-95d28e336461`）**：首审 5×P1 + 4×P2 + 2×Minor → 集中返修后第 2 轮定向复验 **`APPROVED`**。
  - **自动化测试**：`test_local_runtime` + `test_local_workspaces` + `test_local_shutdown` + `test_talk_desktop` + `test_origin_guard` **115 passed, 102 subtests passed**；`test_role_provision_requests` + `test_role_deletion` + `test_project_startup_runtime` + `test_workspace_diagnostics_api` **106 passed, 1 skipped, 107 subtests passed**；`.venv` 下 `test_role_services`（93 passed）与 `test_workspace_relink_api` + 便携停启 E2E（25 passed）全绿；前端 Node UI 5 套件 **161 pass, 0 fail**。
  - **隔离实机 6 阶段 E2E**：独立源码副本/DB/端口/密钥下验证 0 预拉启动、按需激活 `memory` 自动冷恢复模拟 `neon` 与领取请求、切 `TALK` 不中断 `memory` 且 `mind` 休眠、MCP `join` 激活 `mind`、退服 3 项目全停零残留、空闲退服直接退出。
- **独立对抗复核（`1fd0a51c-142f-490a-a305-cb12575b8ad4`）**：首审 2×P1 + 2×P2 + 1×Minor → 集中返修后第 2 轮定向复验 **`APPROVED`**（独立复跑 `test_talk_wait_task` + `ControllerModeToolTests` + `test_talk_task_tools` **75 passed, 59 subtests passed**，21/21 对抗探针通过）。
- **Codex 桌面 App 实机探针 + 隔离脱离唤醒 E2E**：探针实测空闲会话自动唤醒回复 `OK`；隔离沙箱 E2E 脱离启动 `0.27s` 返回，翻终态后自动唤醒并干净退出。
- **本轮生产核对**：模型目录正常回读，`astra` 与 `terra` 原绑定保持，API、数据库与存储健康。两款 GPT‑6.2 的真实任务验证在隔离环境完成。

### 5) Changed Files
- 受管执行端错误残留与提示区分：`bridges/cli_bridge.py`、`web/workspace.js`、`web/index.html`、`tests/test_queue_poll_status_recovery.py`、`tests/workspace_role_services.test.cjs`、`docs/PROGRESS_HISTORY.md`、`docs/PROGRESS.md`。
- 官方授权自动轮询与详情同步（`e8ee2e1`）：`web/role-creation.js`、`web/index.html`、`tests/workspace_role_creation.test.cjs`、`docs/PROGRESS_HISTORY.md`、`docs/PROGRESS.md`。
- 多项目按需激活与退服全停（`da23258`）：`server/local_runtime.py`、`server/main.py`、`server/routes/local_workspaces.py`、`server/routes/local_shutdown.py`、`server/routes/role_requests.py`、`server/routes/role_deletions.py`、`server/routes/role_services.py`、`scripts/talk_desktop.py`、`scripts/talk_runtime.py`、`web/app.js`、`web/index.html`、`tests/test_local_runtime.py`、`tests/test_local_workspaces.py`、`tests/test_local_shutdown.py`、`tests/test_talk_desktop.py`、`tests/workspace_project_switch.test.cjs`、`tests/conversation_observer_ui.test.cjs`、`docs/guides/USER_MANUAL.md`、`docs/PROGRESS_HISTORY.md`、`docs/PROGRESS.md`。
- GPT‑6.2 模型目录：`scripts/portable_bootstrap.py`、`scripts/codex_model_catalog.py`、`bridges/codex_execution_native.py`、`tests/test_runner_model_choices.py`、`tests/test_codex_version_support.py`、`docs/guides/USER_MANUAL.md`。
- 本轮切片 B：`scripts/talk_wait_task.py`、`bridges/talk_task_tools.py`、`tests/test_talk_wait_task.py`、`tests/test_project_controller_mode.py`、`AGENTS.md`、`docs/guides/TERMINAL_MCP.md`、`docs/guides/USER_MANUAL.md`、`README.md`、`docs/spec/DEVELOPMENT_ROADMAP.md`、`docs/PROGRESS_HISTORY.md`、`docs/PROGRESS.md`。

## Recent Notes
- 完整历史见 `docs/PROGRESS_HISTORY.md`；精简架构与模块索引见 `docs/PROJECT_BRIEF.md`；后续备忘与边界见 `docs/spec/DEVELOPMENT_ROADMAP.md`；上下文交接见 `docs/HANDOFF_20261118.md`。
- 恢复：新窗口说「继续项目」，先读本文件与规则入口 `AGENTS.md`。
