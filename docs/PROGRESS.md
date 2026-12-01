# Project Progress

## Latest

Updated: 2026-12-01 21:50 (+08:00)
Role: Antigravity 会话（按用户明确授权执行主动模式切片 B 探针、编码自测与隔离实机唤醒验证，搭配独立只读复核子代理）

**当前结论**：**主动模式切片 B（Codex 桌面 App 0-token 脱离后台等待 + `codex queue` 自动唤醒适配）已完成、2 轮独立对抗复核 `APPROVED` 并同步推送至 `origin/codex/terminal-return-codex` 与 `origin/main`**。至此用户日常使用的三大发起端（**DSH 桌面端 + Antigravity 桌面应用 + Codex 桌面 App**）均已具备主动模式 0-token 唤醒闭环。

### 1) Current Progress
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
- **当前无待办开工项**：本片收尾推送后，DSH / Antigravity / Codex 三大桌面端主动模式均已齐备；Codex CLI 纯终端、`agy` CLI、KimiCode、WorkBuddy 暂不外推，按被动模式保持。
- **使用提醒**：Codex 桌面 App 默认 `workspace` 沙箱启用了 `CODEX_SANDBOX_NETWORK_DISABLED=1`，派发后首次执行 `--notify-codex --detach` 命令需放行本机回环网络/非沙箱权限；若未放行会立刻报 `sandbox_network_disabled` 且不留孤儿进程。
- **已知遗留与保留项**：`scripts/talk_desktop.py` 历史 mojibake（未修）；本地历史分支及仓库根 5 个既有未跟踪目录（`.codex/`、`.kimi-code/`、`.talk/agents/agent_workbuddy/`、`.workbuddy/`、`Microsoft/`）保持不动。

### 3) Next Plan
- 本轮全部目标（Antigravity CLI 全链路适配、Chrome 托盘自动退出、CDN 离线化与 `trusted` 同源防护、README 截图与 `main` 对齐、核心入口文档瘦身、以及 DSH / Antigravity / Codex 三大桌面端主动模式 0-token 唤醒）已全部收尾；后续进入稳定自用状态，有新需求时再新开会话按需确认。

### 4) Verification
- **独立对抗复核（`1fd0a51c-142f-490a-a305-cb12575b8ad4`）**：首审 2×P1 + 2×P2 + 1×Minor → 集中返修后第 2 轮定向复验 **`APPROVED`**（独立复跑 `test_talk_wait_task` + `ControllerModeToolTests` + `test_talk_task_tools` **75 passed, 59 subtests passed**，21/21 对抗探针通过）。
- **Codex 桌面 App 实机探针 + 隔离脱离唤醒 E2E**：探针实测空闲会话自动唤醒回复 `OK`；隔离沙箱 E2E 脱离启动 `0.27s` 返回，翻终态后自动唤醒并干净退出。
- **未改/未验证**：未改动任务状态机/数据库/权限；未碰生产服务/DB/Key；未验证 Codex CLI 纯终端与 `agy` CLI。

### 5) Changed Files
- 本轮切片 B：`scripts/talk_wait_task.py`、`bridges/talk_task_tools.py`、`tests/test_talk_wait_task.py`、`tests/test_project_controller_mode.py`、`AGENTS.md`、`docs/guides/TERMINAL_MCP.md`、`docs/guides/USER_MANUAL.md`、`README.md`、`docs/spec/DEVELOPMENT_ROADMAP.md`、`docs/PROGRESS_HISTORY.md`、`docs/PROGRESS.md`。

## Recent Notes
- 完整历史见 `docs/PROGRESS_HISTORY.md`；精简架构与模块索引见 `docs/PROJECT_BRIEF.md`；后续备忘与边界见 `docs/spec/DEVELOPMENT_ROADMAP.md`；上下文交接见 `docs/HANDOFF_20261118.md`。
- 恢复：新窗口说「继续项目」，先读本文件与规则入口 `AGENTS.md`。
