# Project Progress

## Latest

Updated: 2026-12-01 21:05 (+08:00)
Role: Antigravity 会话（按用户明确授权执行主动模式切片 A 编码自测与实机唤醒验证，搭配独立只读复核子代理）

**当前结论**：**主动模式切片 A（Antigravity 桌面应用 0-token 后台自动唤醒适配 + `talk_wait_task` `--member-id` 通用化）已完成、2 轮独立对抗复核 `APPROVED` 并同步推送至 `origin/codex/terminal-return-codex` 与 `origin/main`**。下一步进入切片 B（Codex 桌面 App 唤醒探针与适配）。

### 1) Current Progress
- **主动模式切片 A：Antigravity 桌面应用适配（路线图 `#14` 子片 1，已完成并独立复核 `APPROVED`）**：
  - `scripts/talk_wait_task.py` 新增 `--member-id` 安全查 Key（`TALK_KEYS_DIR` 隔离锁定 / `TALK_HOME/data/keys` / `~/.talk/keys`，拒绝符号链接、Windows NTFS 目录联接 `is_junction()` 与路径穿越，容错非 UTF-8 密钥）与 `resolve_base_url()`（`--base-url` > `TALK_BASE_URL` > 默认回环，严格校验 scheme/端口/控制字符/畸形 IPv6/凭据）。
  - `bridges/talk_task_tools.py` 的 `initiator_wait_plan()` 针对 `agent:*` 发起者输出可直接执行的 `--member-id`（及非默认端口 `--base-url`）命令模板，并保持旧契约兼容。
  - 在当前 Antigravity 桌面会话 + 隔离沙箱完成 3 路并发 0-token 自动唤醒实测（终态 `TALK_TASK_DONE`、待澄清 `TALK_TASK_ATTENTION`、检查点 `TALK_TASK_TIMEOUT`），并实测定位与登记了 Windows PowerShell 5.1 折叠非零退出码 `3→1` 边界。
  - 已同步更新 `AGENTS.md`、`docs/guides/TERMINAL_MCP.md`、`docs/guides/USER_MANUAL.md`、`README.md` 与路线图。
- **近期已完成并同步 `main`（均已独立复核 `APPROVED`）**：
  - 切片 3（`2f847e3`）：核心入口文档瘦身归档（`#11`）；
  - 切片 2（`7d4d12d`）：`README.md` 3 张亮色截图刷新 + 38 个失效 worktree 清理 + `main` 对齐（`#12 + #8`）；
  - 切片 1（`a2507eb`）：前端 4 个 CDN 本地化至 `web/vendor/` + `trusted` 同源与 Host 绑定防护（`#1 + #2`，用户验收通过）；
  - Antigravity 适配 A–D（`4954e36..e2601c9`）与桌面启动器体验修复（`10fe52f`，用户实机验收通过）。

### 2) Open Questions / Pending Confirmation
- **切片 B（Codex 桌面 App 主动模式适配）**：待本切片收尾提交推送后，先对本机 Codex 桌面 App + `codex-cli 0.164.0` 的 `CODEX_THREAD_ID` 与 `codex queue --thread` 唤醒能力做最小只读/隔离探针确认，再给出明确范围/不变项/验收标准供确认。
- **未外推范围**：Antigravity CLI（`agy 1.5.17`）、KimiCode、WorkBuddy 仍保持被动模式。
- **已知遗留与保留项**：`scripts/talk_desktop.py` 历史 mojibake（未修）；本地历史分支及仓库根 5 个既有未跟踪目录（`.codex/`、`.kimi-code/`、`.talk/agents/agent_workbuddy/`、`.workbuddy/`、`Microsoft/`）保持不动。

### 3) Next Plan
1. 推进主动模式切片 B：**Codex 桌面 App** `CODEX_THREAD_ID` 与 `codex queue` 唤醒机制实机探针 → 方案确认 → 编码自测、实机验证与独立复核。

### 4) Verification
- **独立对抗复核（`10eba970-7d94-4aa1-bd8b-d1cca390f5e1`）**：首审 3×P1 + 1×P2 + 1×Minor → 集中返修并补齐真实 Windows `mklink /J` 联接与 36 项畸形 URL 对抗回归 → 第 2 轮定向复验 **`APPROVED`**（独立复跑 `test_talk_wait_task` + `ControllerModeToolTests` + `test_talk_task_tools` **67 passed, 43 subtests passed**；5 套件累计 **136 passed, 78 subtests passed**）。
- **Antigravity 桌面应用隔离实机 E2E**：3 路后台轮询在会话结束空闲后 0-token 自动唤醒（终态 `0` / 澄清 `TALK_TASK_ATTENTION` / 超时 `1`），临时沙箱已移入 `D:\agent-trash\20261201-agy-active-e2e`。
- **未改/未验证**：未改动任务状态机/数据库/权限；未碰生产服务/DB/Key；未验证 `agy` CLI 与 Codex 桌面 App。

### 5) Changed Files
- 本轮切片 A：`scripts/talk_wait_task.py`、`bridges/talk_task_tools.py`、`tests/test_talk_wait_task.py`、`tests/test_project_controller_mode.py`、`AGENTS.md`、`docs/guides/TERMINAL_MCP.md`、`docs/guides/USER_MANUAL.md`、`README.md`、`docs/spec/DEVELOPMENT_ROADMAP.md`、`docs/PROGRESS_HISTORY.md`、`docs/PROGRESS.md`。

## Recent Notes
- 完整历史见 `docs/PROGRESS_HISTORY.md`；精简架构与模块索引见 `docs/PROJECT_BRIEF.md`；后续备忘与边界见 `docs/spec/DEVELOPMENT_ROADMAP.md`；上下文交接见 `docs/HANDOFF_20261118.md`。
- 恢复：新窗口说「继续项目」，先读本文件与规则入口 `AGENTS.md`。
