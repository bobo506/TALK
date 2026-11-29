# Project Progress

## Latest

Updated: 2026-11-29 17:44 (+08:00)
Role: Antigravity 会话（按用户明确授权执行切片 2 截图刷新、worktree 清理、文档收尾与 `main` fast-forward 对齐，搭配独立只读复核子代理）

**当前结论**：**切片 2（`README.md` 3 张亮色截图统一刷新 + 38 个失效 `prunable` worktree 清理 + 默认分支 `main` / `origin/main` 纯 fast-forward 对齐）已完成、独立只读复核 `APPROVED` 并同步推送至 `origin/codex/terminal-return-codex` 与 `origin/main`**。同时已正式记录切片 1（`a2507eb`，CDN 离线本地化 + `trusted` 同源校验）用户实机验收通过。

### 1) Current Progress
- **切片 2：README 亮色截图刷新 + 默认分支对齐（路线图 #12 + #8，已完成并独立复核 `APPROVED`）**：
  - 使用隔离沙箱演示库与离线无头 Chrome 158（`1440×900`）统一替换 `README.md` 引用的全部 3 张亮色截图：`live_main_daylight.png`、`live_tasks_daylight.png`、`live_roles_daylight.png`（右上角「退出服务」、含 `Antigravity` 绿色运行器提示条、`Antigravity` 角色 `Neon` 详情、全部 `-t` 终端身份过滤隐藏、零私有信息与元数据块）。
  - 执行 `git worktree prune` 清理 38 个已失效 `prunable` worktree 元数据（`git worktree list` 仅保留主工作区）。
  - 已核验 `main`（`8197ce9`）→ `origin/main`（`3fe93e0`）→ `codex/terminal-return-codex`（`a2507eb` + 本切片提交）为严格线性祖先链，以纯 fast-forward 对齐并推送 `codex/terminal-return-codex` 与 `main`。
- **已完成并人工验收通过**：
  - 切片 1（`a2507eb`）：前端 4 个 CDN 本地化至 `web/vendor/` + `trusted` 本机免密同源与 Host 绑定防护（#1 + #2）；
  - Antigravity 适配 A–D（`4954e36..e2601c9`）与桌面启动器体验修复（`10fe52f`，Chrome 托盘自动退出 + MCP 脱敏诊断日志 + 本机 `agent:antigravity-t`）。
- **历史 `v0.1.0` 发布状态（2026-11-18）**：保持不变（https://github.com/bobo506/TALK/releases/tag/v0.1.0 ，详见 `docs/PROGRESS_HISTORY.md`）。

### 2) Open Questions / Pending Confirmation
- **后续改进项授权**：`docs/spec/DEVELOPMENT_ROADMAP.md` 中其余 11 项待办（#3–#7、#9–#11、#13–#15）均未获开工授权，每次仅确认并串行推进 1 个依赖闭环。
- **维护提醒**：未来在 `/api/*` 新增不经 `X-API-Key` 鉴权的公开路由时，须同步登记至 `server/origin_guard.py` 的 `_NON_KEY_AUTH_EXACT_PATHS` / `_NON_KEY_AUTH_PREFIXES`。
- **已知遗留与保留项**：`scripts/talk_desktop.py` 历史 mojibake（未修）；本地历史分支及仓库根 5 个既有未跟踪目录（`.codex/`、`.kimi-code/`、`.talk/agents/agent_workbuddy/`、`.workbuddy/`、`Microsoft/`）保持不动。

### 3) Next Plan
1. 从 `docs/spec/DEVELOPMENT_ROADMAP.md` 剩余高性价比项中择 1 项确认目的、范围、不变项与验收标准后串行推进：
   - **选项 A（自动防回归基建，#9 + #10，推荐）**：补齐轻量 GitHub Actions CI（核心 `pytest` + `ruff`）+ `requirements.lock` + `build_portable.py` 升级 embeddable Python/SHA-256 校验与 `Dockerfile` 对齐；
   - **选项 B（核心入口文档瘦身，#11）**：将 `docs/PROJECT_BRIEF.md`（162 KB）与 `docs/spec/DEVELOPMENT_ROADMAP.md`（142 KB）历史流水账归档至 `docs/archive/`，入口压回约 100 行内；
   - **选项 C（底层健壮性/安全演进，#3 / #5 / #6 三选一）**：#3 API Key 库内哈希 + HTTP MCP 进程内直调、#5 `server/db.py` `PRAGMA user_version` 版本化迁移、或 #6 运行器能力探测移出 DB Session + SQLite `PRAGMA busy_timeout`。

### 4) Verification
- **截图自检**：3 张 PNG 均验证为合法 `1440×900` 图像并逐张视觉核查（无私有信息、无外网请求、UI 元素与当前源码一致）；临时沙箱目录已移入隔离区 `D:\agent-trash\20261129-1737-readme-screenshots`。
- **Git 与 worktree 核验**：`git worktree prune -v` 清理 38 项后仅剩主工作区；`git merge-base --is-ancestor main origin/main` 与 `origin/main HEAD` 均返回 `0`（`origin/main...HEAD` = `0  7`）。
- **独立只读复核（`41744b90-ed43-47f1-b9e6-bb7b472d2668`）**：**`APPROVED`**——核查 3 张 PNG（`1440×900`、零私有元数据块、无泄露、UI 一致）、`README.md` 3 处引用、变更仅限 6 文件、`.git/worktrees` 清空、`main → origin/main → HEAD` 纯 fast-forward 拓扑及文本 diff 密钥扫描（0 命中）。
- **未改/未验证**：本切片未改动任何产品源码与测试，未触碰生产 DB/Key/服务，未重建 `v0.1.0` 便携包。

### 5) Changed Files
- 本轮切片 2：`docs/mockups/live/live_main_daylight.png`、`docs/mockups/live/live_tasks_daylight.png`、`docs/mockups/live/live_roles_daylight.png`、`docs/spec/DEVELOPMENT_ROADMAP.md`、`docs/PROGRESS_HISTORY.md`、`docs/PROGRESS.md`。

## Recent Notes
- 完整历史见 `docs/PROGRESS_HISTORY.md`；后续改进明细见 `docs/spec/DEVELOPMENT_ROADMAP.md`；上下文交接见 `docs/HANDOFF_20261118.md`。
- 恢复：新窗口说「继续项目」，先读本文件与规则入口 `AGENTS.md`。
